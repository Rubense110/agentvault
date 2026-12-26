#!/usr/bin/env python3
"""Fast, read-only AI provider quota & hung-subagent guard (<30ms, fail-open).

Used in three places:
1. Antigravity `PreToolUse` hook on `mcp_t3-code_delegate_task` / `mcp_t3-code_tool_call`
   to block delegating to an exhausted or pre-start-hung provider BEFORE T3 Code hangs.
2. Imported by `scripts/session-start-hook.py` to emit a 1-line `[Quota]` warning at
   session start ONLY when a provider is exhausted, >=95% used, or has a hung subagent.
3. Standalone CLI (`python3 scripts/quota_guard.py --status`) for quick local diagnostics.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HOME = Path.home().resolve()
DEFAULT_T3_DB = HOME / ".t3" / "userdata" / "statev2.sqlite"
DEFAULT_BOOT_LOG = HOME / ".t3" / "userdata" / "logs" / "boot-service.log"
DEFAULT_QUOTA_CACHE = HOME / ".local" / "state" / "rcmdr" / "quota-status.json"
DEFAULT_CODEX_GLOBS = (
    str(HOME / ".codex" / "sessions" / "*" / "*" / "*" / "*.jsonl"),
    str(HOME / ".codex" / "archived_sessions" / "*.jsonl"),
)

CACHE_MAX_AGE_SECONDS = 25 * 60
ERROR_GRACE_SECONDS = 15 * 60
HUNG_SUBAGENT_SECONDS = 90
WARN_USED_PERCENT = 95.0

_CLAUDE_MODEL_RE = re.compile(r"(claude|opus|sonnet|haiku)", re.I)
_CODEX_MODEL_RE = re.compile(r"(^gpt|^o[134]\b|codex|astra|luna|sol)", re.I)
_GEMINI_MODEL_RE = re.compile(r"(gemini|neon|hydrogen|carbon|helium|flash)", re.I)
_BOOT_USAGE_RE = re.compile(
    r"ERROR:\s+You[\u2019']ve hit your usage limit\..*?try again at\s+([A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?,\s+\d{4}\s+\d{1,2}:\d{2}\s+[AP]M)",
    re.I,
)
_ORDINAL_SUFFIX_RE = re.compile(r"(\d+)(?:st|nd|rd|th)\b", re.I)


def parse_iso_epoch(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def format_reset_local(epoch: float | None) -> str:
    if epoch is None:
        return "unknown"
    try:
        dt = datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M %Z")
    except Exception:
        return str(int(epoch))


def resolve_provider_bucket(
    provider: str | None = None,
    model: str | None = None,
    default_provider: str = "antigravity",
) -> str:
    prov = (provider or "").strip().lower()
    mod = (model or "").strip().lower()

    if prov in ("codex", "openai"):
        return "codex"
    if prov in ("antigravity-claude",):
        return "antigravity-claude"
    if prov in ("antigravity", "gemini"):
        if mod and _CLAUDE_MODEL_RE.search(mod):
            return "antigravity-claude"
        return "antigravity"
    if prov in ("claude", "anthropic"):
        return "antigravity-claude"

    if mod:
        if _CODEX_MODEL_RE.search(mod):
            return "codex"
        if _CLAUDE_MODEL_RE.search(mod):
            return "antigravity-claude"
        if _GEMINI_MODEL_RE.search(mod):
            return "antigravity"

    return default_provider


def _read_quota_cache(cache_path: Path, now: float) -> dict[str, dict[str, Any]]:
    """Read local quota-status.json written by rcmdr-collector (if fresh)."""
    out: dict[str, dict[str, Any]] = {}
    if not cache_path.is_file():
        return out
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        updated_at = parse_iso_epoch(data.get("updated_at"))
        if updated_at is None:
            updated_at = cache_path.stat().st_mtime
        if (now - updated_at) > CACHE_MAX_AGE_SECONDS:
            return out
        for row in data.get("quotas") or []:
            if not isinstance(row, dict):
                continue
            prov = str(row.get("provider") or "").strip().lower()
            if prov:
                entry = dict(row)
                entry["_updated_at"] = updated_at
                out[prov] = entry
    except Exception:
        return {}
    return out


def _read_codex_rollout_quota(
    codex_globs: tuple[str, ...],
    now: float,
    max_files: int = 10,
) -> dict[str, Any] | None:
    files: list[str] = []
    for pattern in codex_globs:
        files.extend(glob.glob(pattern))
    if not files:
        return None
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)

    best_key: tuple[int, float] | None = None
    best_rl: dict[str, Any] | None = None
    best_ts: float | None = None

    for path in files[:max_files]:
        try:
            fallback_ts = os.path.getmtime(path)
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if '"rate_limits"' not in line or '"token_count"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    rl = (obj.get("payload") or {}).get("rate_limits")
                    if not isinstance(rl, dict) or not (rl.get("primary") or rl.get("secondary")):
                        continue
                    limit_id = str(rl.get("limit_id") or "").strip().lower()
                    is_main = 1 if limit_id in ("", "codex") else 0
                    ev_ts = parse_iso_epoch(obj.get("timestamp")) or fallback_ts
                    key = (is_main, ev_ts)
                    if best_key is None or key >= best_key:
                        best_key = key
                        best_rl = rl
                        best_ts = ev_ts
        except OSError:
            continue

    if not best_rl:
        return None

    prim = best_rl.get("primary") or {}
    sec = best_rl.get("secondary") or {}
    p_reset = prim.get("resets_at")
    p_used = prim.get("used_percent")
    if p_reset and float(p_reset) <= now:
        p_used = 0.0
        p_reset = None
    s_reset = sec.get("resets_at")
    s_used = sec.get("used_percent")
    if s_reset and float(s_reset) <= now:
        s_used = 0.0
        s_reset = None

    return {
        "provider": "codex",
        "primary_used_percent": float(p_used) if p_used is not None else None,
        "primary_resets_at": float(p_reset) if p_reset is not None else None,
        "secondary_used_percent": float(s_used) if s_used is not None else None,
        "secondary_resets_at": float(s_reset) if s_reset is not None else None,
        "_updated_at": best_ts or now,
    }


def _scan_t3_sqlite(
    db_path: Path,
    now: float,
    hung_threshold_s: int = HUNG_SUBAGENT_SECONDS,
) -> dict[str, Any]:
    """Read-only scan of T3 statev2.sqlite for active usage_limit errors,
    last successful run per provider bucket, and pre-start hung subagents."""
    result: dict[str, Any] = {
        "usage_limits": {},
        "last_completed": {},
        "hung_subagents": [],
        "running_counts": {},
    }
    if not db_path.is_file():
        return result

    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
        con.row_factory = sqlite3.Row
        cur = con.cursor()

        # 1. Latest completed run timestamp per provider bucket (last 14 days)
        for row in cur.execute(
            """
            SELECT provider_instance_id, completed_at, payload_json
            FROM orchestration_v2_projection_runs
            WHERE status = 'completed' AND completed_at IS NOT NULL
            ORDER BY completed_at DESC
            LIMIT 120
            """
        ).fetchall():
            ts = parse_iso_epoch(row["completed_at"])
            if ts is None:
                continue
            model = ""
            if row["payload_json"]:
                try:
                    ms = json.loads(row["payload_json"]).get("modelSelection") or {}
                    model = str(ms.get("model") or "")
                except Exception:
                    pass
            bucket = resolve_provider_bucket(row["provider_instance_id"], model)
            prev = result["last_completed"].get(bucket)
            if prev is None or ts > prev:
                result["last_completed"][bucket] = ts

        # 2. Recent usage_limit errors: start from failed runs (tiny set) and join via indexed run_id
        failed_runs = cur.execute(
            """
            SELECT run_id, provider_instance_id, payload_json
            FROM orchestration_v2_projection_runs
            WHERE status = 'failed'
            ORDER BY requested_at DESC
            LIMIT 40
            """
        ).fetchall()
        for fr in failed_runs:
            ti_rows = cur.execute(
                """
                SELECT updated_at, payload_json
                FROM orchestration_v2_projection_turn_items
                WHERE run_id = ? AND type = 'error'
                ORDER BY ordinal DESC
                LIMIT 3
                """,
                (fr["run_id"],),
            ).fetchall()
            for ti in ti_rows:
                raw_tp = ti["payload_json"] or ""
                if (
                    "usage_limit" not in raw_tp
                    and "usageLimitExceeded" not in raw_tp
                    and "RESOURCE_EXHAUSTED" not in raw_tp
                ):
                    continue
                try:
                    tp = json.loads(raw_tp)
                except Exception:
                    continue
                failure = tp.get("failure") or {}
                f_class = str(failure.get("class") or "").lower()
                f_code = str(failure.get("code") or "")
                f_msg = str(failure.get("message") or tp.get("title") or "")
                if f_class != "usage_limit" and f_code not in ("usageLimitExceeded", "RESOURCE_EXHAUSTED"):
                    continue

                model = ""
                if fr["payload_json"]:
                    try:
                        ms = json.loads(fr["payload_json"]).get("modelSelection") or {}
                        model = str(ms.get("model") or "")
                    except Exception:
                        pass
                prov = fr["provider_instance_id"] or ""
                if prov == "antigravity" and "third-party quota" in f_msg.lower():
                    bucket = "antigravity-claude"
                else:
                    bucket = resolve_provider_bucket(prov, model)

                err_ts = parse_iso_epoch(tp.get("startedAt") or ti["updated_at"])
                if err_ts is None:
                    continue
                reset_ts = parse_iso_epoch(failure.get("resetAt"))
                existing = result["usage_limits"].get(bucket)
                if existing is None or err_ts > existing["error_at"]:
                    result["usage_limits"][bucket] = {
                        "error_at": err_ts,
                        "reset_at": reset_ts,
                        "code": f_code or f_class,
                        "message": f_msg[:200],
                    }

        # 3. Running app_owned subagents & pre-start hangs (startedAt IS NULL >= threshold)
        running_rows = cur.execute(
            """
            SELECT s.subagent_id, s.thread_id AS parent_thread_id, s.child_thread_id,
                   s.provider_instance_id, s.started_at,
                   pt.title AS parent_title, ct.title AS child_title
            FROM orchestration_v2_projection_subagents s
            LEFT JOIN orchestration_v2_projection_threads pt ON pt.thread_id = s.thread_id
            LEFT JOIN orchestration_v2_projection_threads ct ON ct.thread_id = s.child_thread_id
            WHERE s.origin = 'app_owned' AND s.status = 'running'
            """
        ).fetchall()

        for s in running_rows:
            prov = str(s["provider_instance_id"] or "").lower()
            if prov:
                result["running_counts"][prov] = result["running_counts"].get(prov, 0) + 1
            started_epoch = parse_iso_epoch(s["started_at"])
            if started_epoch is None:
                continue
            elapsed = now - started_epoch
            if elapsed < hung_threshold_s:
                continue
            att = cur.execute(
                """
                SELECT payload_json FROM orchestration_v2_projection_run_attempts
                WHERE thread_id = ?
                ORDER BY attempt_ordinal DESC LIMIT 1
                """,
                (s["child_thread_id"],),
            ).fetchone()
            att_started = None
            if att and att["payload_json"]:
                try:
                    att_started = json.loads(att["payload_json"]).get("startedAt")
                except Exception:
                    pass
            if att_started is None:
                result["hung_subagents"].append(
                    {
                        "subagent_id": s["subagent_id"],
                        "parent_thread_id": s["parent_thread_id"],
                        "child_thread_id": s["child_thread_id"],
                        "provider": prov,
                        "parent_title": str(s["parent_title"] or ""),
                        "child_title": str(s["child_title"] or ""),
                        "elapsed_seconds": int(elapsed),
                        "started_at": s["started_at"],
                    }
                )
    except Exception:
        return result
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return result


def _scan_boot_log_codex_limit(boot_log: Path, now: float) -> dict[str, Any] | None:
    """Fallback scan of tail(128KB) of T3 boot-service.log for Codex usage limits
    with explicit future reset dates (catches title-gen failures when no chat ran)."""
    if not boot_log.is_file():
        return None
    try:
        st = boot_log.stat()
        with open(boot_log, "rb") as fh:
            size = st.st_size
            if size > 131072:
                fh.seek(size - 131072)
            tail = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return None

    matches = list(_BOOT_USAGE_RE.finditer(tail))
    if not matches:
        return None
    raw_date = _ORDINAL_SUFFIX_RE.sub(r"\1", matches[-1].group(1))
    try:
        dt_naive = datetime.strptime(raw_date, "%b %d, %Y %I:%M %p")
        local_tz = datetime.now().astimezone().tzinfo
        reset_ts = dt_naive.replace(tzinfo=local_tz).timestamp()
    except ValueError:
        return None
    if reset_ts <= now:
        return None
    return {
        "reset_at": reset_ts,
        "log_mtime": st.st_mtime,
    }


def _default_t3_db() -> Path:
    return Path(os.environ.get("AGENTVAULT_T3_STATE_DB", str(DEFAULT_T3_DB)))


def _default_boot_log() -> Path:
    return Path(os.environ.get("AGENTVAULT_T3_BOOT_LOG", str(DEFAULT_BOOT_LOG)))


def _default_quota_cache() -> Path:
    return Path(os.environ.get("AGENTVAULT_QUOTA_CACHE", str(DEFAULT_QUOTA_CACHE)))


def _default_codex_globs() -> tuple[str, ...]:
    codex_dir = os.environ.get("AGENTVAULT_CODEX_DIR")
    if codex_dir:
        base = Path(codex_dir)
        return (
            str(base / "sessions" / "*" / "*" / "*" / "*.jsonl"),
            str(base / "sessions" / "*.jsonl"),
            str(base / "archived_sessions" / "*.jsonl"),
        )
    return DEFAULT_CODEX_GLOBS


def evaluate_all_providers(
    *,
    now: float | None = None,
    t3_db: Path | None = None,
    boot_log: Path | None = None,
    quota_cache: Path | None = None,
    codex_globs: tuple[str, ...] | None = None,
    hung_threshold_s: int = HUNG_SUBAGENT_SECONDS,
) -> dict[str, Any]:
    ts_now = time.time() if now is None else float(now)
    db_path = _default_t3_db() if t3_db is None else t3_db
    log_path = _default_boot_log() if boot_log is None else boot_log
    cache_path = _default_quota_cache() if quota_cache is None else quota_cache
    globs = _default_codex_globs() if codex_globs is None else codex_globs
    cache = _read_quota_cache(cache_path, ts_now)
    codex_rollout = _read_codex_rollout_quota(globs, ts_now, max_files=5)
    sqlite_state = _scan_t3_sqlite(db_path, ts_now, hung_threshold_s=hung_threshold_s)
    boot_codex = _scan_boot_log_codex_limit(log_path, ts_now)

    providers: dict[str, dict[str, Any]] = {}
    for bucket in ("codex", "antigravity", "antigravity-claude"):
        status = "ok"
        reasons: list[str] = []
        reset_at: float | None = None
        primary_used: float | None = None
        secondary_used: float | None = None
        source = "none"

        # 1. Start from collector cache if fresh
        c_row = cache.get(bucket)
        c_ts = float(c_row.get("_updated_at", 0.0)) if c_row else 0.0
        if c_row:
            source = "collector_cache"
            p_u = c_row.get("primary_used_percent")
            p_r = parse_iso_epoch(c_row.get("primary_resets_at"))
            if p_r is not None and p_r <= ts_now:
                p_u, p_r = 0.0, None
            s_u = c_row.get("secondary_used_percent")
            s_r = parse_iso_epoch(c_row.get("secondary_resets_at"))
            if s_r is not None and s_r <= ts_now:
                s_u, s_r = 0.0, None
            primary_used = float(p_u) if p_u is not None else None
            secondary_used = float(s_u) if s_u is not None else None
            if primary_used is not None and primary_used >= 100.0:
                status = "exhausted"
                reset_at = p_r
                reasons.append(f"primary quota 100% used (resets {format_reset_local(p_r)})")
            if secondary_used is not None and secondary_used >= 100.0:
                status = "exhausted"
                if reset_at is None or (s_r is not None and s_r > reset_at):
                    reset_at = s_r
                reasons.append(f"weekly quota 100% used (resets {format_reset_local(s_r)})")

        # 2. Override Codex with direct rollout rate_limits if newer than cache
        rollout_ts = 0.0
        if bucket == "codex" and codex_rollout:
            rollout_ts = float(codex_rollout.get("_updated_at", 0.0))
            if rollout_ts >= c_ts:
                source = "codex_rollout"
                status = "ok"
                reasons = []
                reset_at = None
                primary_used = codex_rollout.get("primary_used_percent")
                secondary_used = codex_rollout.get("secondary_used_percent")
                p_r = codex_rollout.get("primary_resets_at")
                s_r = codex_rollout.get("secondary_resets_at")
                if primary_used is not None and primary_used >= 100.0:
                    status = "exhausted"
                    reset_at = p_r
                    reasons.append(f"5h quota 100% used (resets {format_reset_local(p_r)})")
                if secondary_used is not None and secondary_used >= 100.0:
                    status = "exhausted"
                    if reset_at is None or (s_r is not None and s_r > reset_at):
                        reset_at = s_r
                    reasons.append(f"weekly quota 100% used (resets {format_reset_local(s_r)})")

        # 3. Check T3 sqlite usage_limit error (cleared if a newer completed run or fresher <100% rollout exists)
        last_ok_ts = sqlite_state["last_completed"].get(bucket, 0.0)
        ul = sqlite_state["usage_limits"].get(bucket)
        if ul:
            err_at = ul["error_at"]
            ul_reset = ul["reset_at"]
            still_window = (
                (ul_reset is not None and ul_reset > ts_now)
                or (ul_reset is None and (ts_now - err_at) <= ERROR_GRACE_SECONDS)
            )
            cleared_by_success = last_ok_ts > err_at
            cleared_by_rollout = (
                bucket == "codex"
                and rollout_ts > err_at
                and (primary_used is None or primary_used < 100.0)
                and (secondary_used is None or secondary_used < 100.0)
            )
            if still_window and not cleared_by_success and not cleared_by_rollout:
                status = "exhausted"
                source = "t3_sqlite_error"
                if ul_reset is not None and (reset_at is None or ul_reset > reset_at):
                    reset_at = ul_reset
                reasons.append(f"recent {ul['code']} in T3 (resets {format_reset_local(ul_reset)})")

        # 4. Fallback boot-service.log check for Codex (e.g. title-gen failure with future date)
        if bucket == "codex" and status != "exhausted" and boot_codex:
            # Only trust boot-service.log if no Codex run completed after the log was written
            # and no fresh rollout shows <100% after log_mtime.
            if last_ok_ts < boot_codex["log_mtime"] and rollout_ts < boot_codex["log_mtime"]:
                # Guard against stale boot-service.log entries that precede a recent reset/top-up:
                # only apply if no Codex run succeeded in the last 10 minutes.
                if (ts_now - last_ok_ts) > 600:
                    status = "exhausted"
                    source = "boot_service_log"
                    reset_at = boot_codex["reset_at"]
                    reasons.append(
                        f"Codex usage limit in T3 service log (resets {format_reset_local(reset_at)})"
                    )

        # 5. Check active pre-start hung subagents on this provider
        base_prov = "antigravity" if bucket.startswith("antigravity") else bucket
        hung_here = [h for h in sqlite_state["hung_subagents"] if h["provider"] == base_prov]
        if hung_here and status == "ok":
            status = "hung"
            h0 = hung_here[0]
            reasons.append(
                f"{len(hung_here)} active subagent(s) hung pre-start on {base_prov} "
                f"(startedAt=null for {h0['elapsed_seconds']}s: {h0['child_title'][:45]})"
            )

        # 6. Warning threshold (>= 95% used) when still ok
        if status == "ok":
            max_u = max(
                [u for u in (primary_used, secondary_used) if u is not None],
                default=None,
            )
            if max_u is not None and max_u >= WARN_USED_PERCENT:
                status = "low"
                reasons.append(f"quota near limit ({max_u:.0f}% used)")

        providers[bucket] = {
            "provider": bucket,
            "status": status,  # ok | low | hung | exhausted
            "primary_used_percent": primary_used,
            "secondary_used_percent": secondary_used,
            "reset_at": reset_at,
            "reset_local": format_reset_local(reset_at) if reset_at else None,
            "reasons": reasons,
            "source": source,
            "hung_count": len(hung_here),
            "running_count": sqlite_state["running_counts"].get(base_prov, 0),
        }

    return {
        "checked_at": datetime.fromtimestamp(ts_now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "providers": providers,
        "hung_subagents": sqlite_state["hung_subagents"],
    }


def _pick_failover(blocked_bucket: str, providers: dict[str, dict[str, Any]]) -> tuple[str, str] | None:
    candidates = (
        [("antigravity", "gemini-4-neon (low)")]
        if blocked_bucket == "codex"
        else [("codex", "gpt-6.3-astra (low)"), ("antigravity", "gemini-4-neon (low)")]
    )
    for cand, rec_model in candidates:
        if cand == blocked_bucket:
            continue
        st = (providers.get(cand) or {}).get("status", "ok")
        if st in ("ok", "low"):
            return cand, rec_model
    return None


def _extract_delegate_target(payload: dict[str, Any]) -> tuple[bool, str | None, str | None]:
    """Return (is_delegate_task, provider_hint, model_hint) from PreToolUse stdin payload."""
    tc = payload.get("toolCall")
    if not isinstance(tc, dict):
        return False, None, None
    name = str(tc.get("name") or "")
    args = tc.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {}
    if not isinstance(args, dict):
        return False, None, None

    if name in ("mcp_t3-code_delegate_task", "delegate_task"):
        call_args = args
    elif name in ("mcp_t3-code_tool_call", "tool_call") and args.get("name") == "delegate_task":
        call_args = args.get("arguments") or {}
        if isinstance(call_args, str):
            try:
                call_args = json.loads(call_args)
            except Exception:
                call_args = {}
    else:
        return False, None, None

    target = call_args.get("target") if isinstance(call_args, dict) else None
    if not isinstance(target, dict):
        return True, None, None
    prov = target.get("providerInstanceId") or target.get("driverKind")
    model = target.get("model")
    return True, (str(prov) if prov else None), (str(model) if model else None)


def handle_pre_tool_use(
    payload: dict[str, Any],
    **eval_kwargs: Any,
) -> dict[str, Any]:
    is_delegate, prov_hint, model_hint = _extract_delegate_target(payload)
    if not is_delegate:
        return {}

    bucket = resolve_provider_bucket(prov_hint, model_hint, default_provider="antigravity")
    snapshot = evaluate_all_providers(**eval_kwargs)
    info = snapshot["providers"].get(bucket) or {}
    st = info.get("status", "ok")
    if st not in ("exhausted", "hung"):
        return {}

    detail = "; ".join(info.get("reasons") or [st])
    failover = _pick_failover(bucket, snapshot["providers"])
    if st == "exhausted":
        if failover:
            alt_prov, alt_model = failover
            action = (
                f"FAILOVER AUTHORIZED: switch to `{alt_prov}` (`{alt_model}`) or handle directly, "
                "and post a 1-line status update to the user (unless this task is a model-specific "
                "benchmark, in which case stop and report)."
            )
        else:
            action = (
                "ALL PROVIDERS EXHAUSTED/UNAVAILABLE: do NOT launch more subagents; cancel pending "
                "siblings, stop, and report the reset times to the user."
            )
        reason = f"[QuotaGuard] Blocked delegate_task to `{bucket}`: {detail}. {action}"
    else:
        if failover:
            alt_prov, alt_model = failover
            action = (
                f"Cancel the hung subagent with `task_cancel`, inform the user in 1 line, and "
                f"failover to `{alt_prov}` (`{alt_model}`) or handle directly."
            )
        else:
            action = "Cancel the hung subagent with `task_cancel`, stop, and report the stall to the user."
        reason = f"[QuotaGuard] Blocked delegate_task to `{bucket}`: {detail}. {action}"

    return {"decision": "deny", "reason": reason}


def build_session_start_warning(**eval_kwargs: Any) -> str | None:
    """Return a concise 1-line warning ONLY if any provider is exhausted, hung, or >=95% used."""
    snapshot = evaluate_all_providers(**eval_kwargs)
    alerts: list[str] = []
    for bucket in ("codex", "antigravity", "antigravity-claude"):
        info = snapshot["providers"].get(bucket) or {}
        st = info.get("status")
        if st == "exhausted":
            rst = f" until {info['reset_local']}" if info.get("reset_local") else ""
            alerts.append(f"`{bucket}` EXHAUSTED{rst}")
        elif st == "hung":
            alerts.append(f"`{bucket}` HUNG ({info.get('hung_count', 1)} pre-start stall >90s)")
        elif st == "low":
            max_u = max(
                [u for u in (info.get("primary_used_percent"), info.get("secondary_used_percent")) if u is not None],
                default=95.0,
            )
            alerts.append(f"`{bucket}` LOW ({max_u:.0f}% used)")
    if not alerts:
        return None
    return (
        f"[Quota] {', '.join(alerts)} — avoid delegating to exhausted/hung providers; "
        "failover to a healthy provider or stop and report."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI provider quota & hung-subagent guard")
    parser.add_argument("--status", action="store_true", help="Print JSON quota/health snapshot")
    parser.add_argument("--warning", action="store_true", help="Print SessionStart warning if any")
    args = parser.parse_args(argv)

    if args.status:
        print(json.dumps(evaluate_all_providers(), indent=2))
        return 0
    if args.warning:
        warn = build_session_start_warning()
        if warn:
            print(warn)
        return 0

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        out = handle_pre_tool_use(payload)
        print(json.dumps(out))
    except Exception:
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
