#!/usr/bin/env python3
"""Deterministic resource benchmark for AgentVault (stdlib-only, zero LLM calls).

Measures:
  - brief latency & output bytes
  - recall hot latency & output bytes
  - recall stale-refresh latency & output bytes
  - show latency & output bytes (whole doc & #section)
  - full index rebuild time, incremental no-op time, incremental changed time
  - SQLite DB size in bytes
  - Peak RSS (KB) via os.wait4 ru_maxrss for each operation
  - Fixture recall coverage (start, middle, end of long messages, sessions, and documents)
  - Optional safe aggregate benchmark on an isolated temp DB of the real corpus (no real text published)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_DIR = Path(__file__).resolve().parent.parent


def run_measured(
    cmd: list[str],
    env: dict[str, str],
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Run `cmd` without pipe-deadlock risk while capturing exact wait4 peak RSS and CPU time."""
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            cmd,
            env=env,
            cwd=str(cwd) if cwd else None,
            stdout=out_f,
            stderr=err_f,
        )
        _, status, rusage = os.wait4(proc.pid, 0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if os.WIFEXITED(status):
            rc = os.WEXITSTATUS(status)
        elif os.WIFSIGNALED(status):
            rc = -os.WTERMSIG(status)
        else:
            rc = 1
        proc.returncode = rc
        out_f.seek(0)
        err_f.seek(0)
        stdout_bytes = out_f.read()
        stderr_bytes = err_f.read()
    return {
        "rc": rc,
        "elapsed_ms": round(elapsed_ms, 2),
        "peak_rss_kb": int(rusage.ru_maxrss),
        "user_cpu_ms": round(rusage.ru_utime * 1000.0, 2),
        "sys_cpu_ms": round(rusage.ru_stime * 1000.0, 2),
        "stdout_bytes": len(stdout_bytes),
        "stderr_bytes": len(stderr_bytes),
        "stdout": stdout_bytes.decode("utf-8", errors="replace"),
        "stderr": stderr_bytes.decode("utf-8", errors="replace"),
    }


def repeat_measured(
    cmd: list[str],
    env: dict[str, str],
    runs: int = 5,
    cwd: Path | None = None,
) -> dict[str, Any]:
    samples = [run_measured(cmd, env, cwd=cwd) for _ in range(runs)]
    times = [s["elapsed_ms"] for s in samples]
    rss = [s["peak_rss_kb"] for s in samples]
    rcs = [s["rc"] for s in samples]
    failed_runs = sum(1 for r in rcs if r != 0)
    first_err_rc = next((r for r in rcs if r != 0), 0)
    return {
        "runs": runs,
        "rc": first_err_rc,
        "failed_runs": failed_runs,
        "rcs": rcs,
        "median_ms": round(statistics.median(times), 2),
        "p95_ms": sorted(times)[math.ceil(len(times)*.95)-1],
        "min_ms": round(min(times), 2),
        "max_ms": round(max(times), 2),
        "peak_rss_kb_max": max(rss),
        "stdout_bytes": samples[-1]["stdout_bytes"],
    }


def git_run(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)


def build_synthetic_corpus(root: Path) -> tuple[dict[str, str], Path, dict[str, Any]]:
    vault = root / "vault"
    locks = root / "locks"
    idx_db = root / "index" / "episodic.db"
    codex_dir = root / "codex"
    ag_dir = root / "ag"
    repo_alpha = root / "repos" / "alpha"
    repo_beta = root / "repos" / "beta"

    for d in [
        vault / "_meta",
        vault / "global",
        vault / "projects" / "alpha" / "decisions",
        vault / "projects" / "beta" / "decisions",
        vault / "wiki" / "systems",
        vault / "wiki" / "concepts",
        vault / "wiki" / "playbooks",
        vault / "handoffs",
        codex_dir / "sessions" / "2026" / "12" / "05",
        ag_dir / "prof1" / "antigravity-acp" / "brain" / "aabbccdd-1111-2222-3333-444455556666" / ".system_generated" / "logs",
        repo_alpha,
        repo_beta,
    ]:
        d.mkdir(parents=True, exist_ok=True)

    for r, pname, n_commits in ((repo_alpha, "alpha", 30), (repo_beta, "beta", 10)):
        git_run(r, "init", "-q", "-b", "main")
        git_run(r, "config", "user.email", "bench@example.invalid")
        git_run(r, "config", "user.name", "Bench")
        for i in range(1, n_commits + 1):
            (r / "history.txt").write_text(f"{pname} commit {i}\n", encoding="utf-8")
            git_run(r, "add", "history.txt")
            git_run(r, "commit", "-q", "-m", f"{pname}: deterministic commit {i} bench_commit_{pname}_{i}")

    (vault / "_meta" / "INDEX.md").write_text(
        f"---\ntype: index\n---\n| Project | Workspace | Status | Entry |\n| --- | --- | --- | --- |\n"
        f"| `alpha` | `{repo_alpha}` | active | [[projects/alpha/NOW]] |\n"
        f"| `beta` | `{repo_beta}` | active | [[projects/beta/NOW]] |\n",
        encoding="utf-8",
    )
    (vault / "global" / "infrastructure.md").write_text(
        "---\ntype: global\nproject: global\nupdated_at: 2026-12-05\n---\n# Global Infra\n"
        "Shared host config with GLOBAL_BENCH_MARKER_INFRA.\n",
        encoding="utf-8",
    )
    (vault / "projects" / "alpha" / "INVARIANTS.md").write_text(
        f"---\ntype: invariants\nproject: alpha\nupdated_at: 2026-12-05\nworkspace: {repo_alpha}\n---\n"
        "# Enduring Invariants: `alpha`\n- Never violate deterministic invariant BENCH_INV_ALPHA.\n",
        encoding="utf-8",
    )
    (vault / "projects" / "alpha" / "NOW.md").write_text(
        f"---\ntype: now\nproject: alpha\nupdated_at: 2026-12-05\nworkspace: {repo_alpha}\n---\n"
        "# Current Focus\n- Active benchmark fixture focus.\n",
        encoding="utf-8",
    )
    (vault / "projects" / "beta" / "INVARIANTS.md").write_text(
        f"---\ntype: invariants\nproject: beta\nupdated_at: 2026-12-05\nworkspace: {repo_beta}\n---\n"
        "# Enduring Invariants: `beta`\n- Beta isolated invariant BETA_ONLY_BENCH_MARKER.\n",
        encoding="utf-8",
    )
    (vault / "projects" / "beta" / "NOW.md").write_text(
        f"---\ntype: now\nproject: beta\nupdated_at: 2026-12-05\nworkspace: {repo_beta}\n---\n"
        "# Current Focus\n- Beta focus.\n",
        encoding="utf-8",
    )

    for i in range(1, 9):
        sup = "supersedes: [ADR-001]\n" if i == 6 else ("supersedes: [ADR-002]\n" if i == 7 else "")
        (vault / "projects" / "alpha" / "decisions" / f"ADR-{i:03d}-decision-{i}.md").write_text(
            f"---\ntype: adr\nid: ADR-{i:03d}\nproject: alpha\nstatus: accepted\ncreated_at: 2026-12-01\n{sup}artifacts:\n  - history.txt\n---\n"
            f"# ADR-{i:03d}: Synthetic Decision {i}\nDetails for decision {i} with BENCH_ADR_{i:03d}.\n",
            encoding="utf-8",
        )

    exp_long_body = (
        "EXP_START_MARKER\n"
        + ("Synthetic experiment measurement paragraph with steady text. " * 220)
        + "\nEXP_MIDDLE_MARKER\n"
        + ("More synthetic experiment analysis and notes for middle section. " * 220)
        + "\nEXP_END_MARKER\n"
    )
    (vault / "projects" / "alpha" / "EXPERIMENTS.md").write_text(
        "---\ntype: experiment\nproject: alpha\nupdated_at: 2026-12-05\n---\n# Experiments\n\n"
        "## EXP-001: Short Experiment\nShort summary.\n\n"
        f"## EXP-002: Long Experiment Coverage\n{exp_long_body}\n",
        encoding="utf-8",
    )

    wiki_pb = vault / "wiki" / "playbooks" / "2026-12-05-alpha-long-playbook.md"
    wiki_pb.write_text(
        "---\ntype: wiki\ntopic: playbooks\nproject: alpha\nstatus: active\nupdated_at: 2026-12-05\n"
        "summary: \"Long synthetic playbook for section & coverage benchmark\"\n---\n"
        "# Long Synthetic Playbook\n\n"
        "## Opening Context\nWIKI_DOC_START_MARKER\n"
        + ("Opening background prose for synthetic benchmark coverage. " * 250)
        + "\n\n## Middle Deep Dive\nWIKI_DOC_MIDDLE_MARKER\n"
        + ("Middle technical prose for synthetic benchmark coverage. " * 250)
        + "\n\n## Closing Findings\nWIKI_DOC_END_MARKER\n"
        + ("Closing verification summary for synthetic benchmark coverage. " * 100)
        + "\n",
        encoding="utf-8",
    )
    (vault / "wiki" / "systems" / "shared-tool.md").write_text(
        "---\ntype: wiki\ntopic: systems\nprojects: [alpha, beta]\nstatus: active\nupdated_at: 2026-12-05\n"
        "summary: \"Shared tool guide\"\n---\n# Shared Tool\nSHARED_WIKI_BENCH_MARKER\n",
        encoding="utf-8",
    )
    (vault / "wiki" / "INDEX.md").write_text(
        "---\ntype: index\n---\n# Wiki Index\n"
        "- [[wiki/playbooks/2026-12-05-alpha-long-playbook]]\n"
        "- [[wiki/systems/shared-tool]]\n",
        encoding="utf-8",
    )

    for i in range(1, 11):
        (vault / "handoffs" / f"2026-12-05-{i:04d}-alpha-codex-aa{i:04d}.md").write_text(
            f"---\ntype: handoff\nproject: alpha\nagent: codex\ncreated_at: 2026-12-05T00:{i:02d}:00Z\n---\n"
            f"# Handoff: Milestone {i}\nCompleted milestone {i} BENCH_HANDOFF_{i}.\n",
            encoding="utf-8",
        )

    for s in range(1, 7):
        sid = f"cc{s:06d}-1111-2222-3333-444455556666"
        cfile = codex_dir / "sessions" / "2026" / "12" / "05" / f"rollout-2026-12-05T0{s}-00-00-{sid}.jsonl"
        recs = [
            json.dumps({"type": "session_meta", "payload": {"id": sid, "timestamp": f"2026-12-05T0{s}:00:00Z", "cwd": str(repo_alpha)}}),
        ]
        if s == 1:
            long_msg = (
                "CODEX_LONGMSG_START_MARKER "
                + ("alpha discussion detail " * 320)
                + " CODEX_LONGMSG_MIDDLE_MARKER "
                + ("alpha implementation note " * 320)
                + " CODEX_LONGMSG_END_MARKER"
            )
            recs.append(
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": long_msg}]}})
            )
            for turn in range(1, 25):
                tag = (
                    "CODEX_SESS_START_MARKER" if turn == 1
                    else ("CODEX_SESS_MIDDLE_MARKER" if turn == 12 else ("CODEX_SESS_END_MARKER" if turn == 24 else f"turn_{turn}"))
                )
                txt = f"Codex turn {turn} marker {tag} " + ("episodic dialogue text " * 110)
                recs.append(
                    json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": txt}]}})
                )
        else:
            for turn in range(1, 7):
                recs.append(
                    json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user" if turn % 2 else "assistant", "content": [{"type": "input_text", "text": f"Session {s} turn {turn} routine work " + ("content " * 60)}]}})
                )
        cfile.write_text("\n".join(recs) + "\n", encoding="utf-8")

    ag_file = ag_dir / "prof1" / "antigravity-acp" / "brain" / "aabbccdd-1111-2222-3333-444455556666" / ".system_generated" / "logs" / "transcript.jsonl"
    ag_recs = [
        json.dumps({"type": "SYSTEM_MESSAGE", "created_at": "2026-12-05T10:00:00Z", "content": "[AgentVault] Project `alpha` active in /tmp/vault."}),
        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-05T10:00:01Z", "content": "<USER_REQUEST><t3_code_instructions>ignore</t3_code_instructions><user_request>Analyze alpha AG_SESS_START_MARKER</user_request></USER_REQUEST>"}),
    ]
    for turn in range(1, 21):
        tag = "AG_SESS_MIDDLE_MARKER" if turn == 10 else ("AG_SESS_END_MARKER" if turn == 20 else f"ag_turn_{turn}")
        extra = ""
        if turn == 5:
            extra = " AG_LONGMSG_START_MARKER " + ("planner explanation " * 280) + " AG_LONGMSG_END_MARKER"
        ag_recs.append(
            json.dumps({"type": "PLANNER_RESPONSE", "created_at": f"2026-12-05T10:{turn:02d}:00Z", "content": f"Planner response {turn} {tag}{extra} " + ("analysis text " * 110)})
        )
    ag_file.write_text("\n".join(ag_recs) + "\n", encoding="utf-8")

    env = dict(os.environ)
    env.pop("AGENTVAULT_REPO", None)
    env.update(
        {
            "AGENTVAULT_DIR": str(vault),
            "AGENTVAULT_LOCKS_DIR": str(locks),
            "AGENTVAULT_INDEX_DB": str(idx_db),
            "AGENTVAULT_CODEX_DIR": str(codex_dir),
            "AGENTVAULT_AG_DIR": str(ag_dir),
        }
    )

    md_files = list(vault.rglob("*.md"))
    corpus_stats = {
        "vault_md_files": len(md_files),
        "vault_md_bytes": sum(p.stat().st_size for p in md_files),
        "codex_jsonl_files": len(list(codex_dir.rglob("*.jsonl"))),
        "codex_jsonl_bytes": sum(p.stat().st_size for p in codex_dir.rglob("*.jsonl")),
        "ag_jsonl_files": len(list(ag_dir.rglob("transcript.jsonl"))),
        "ag_jsonl_bytes": sum(p.stat().st_size for p in ag_dir.rglob("transcript.jsonl")),
        "git_commits_total": 40,
    }
    return env, repo_alpha, corpus_stats


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic resource benchmark for AgentVault (zero LLM calls)")
    ap.add_argument("--cli", default=str(REPO_DIR / "bin" / "agentvault"))
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument(
        "--include-real-isolated",
        action="store_true",
        help="Benchmark real corpus into an isolated temp DB (read-only on real vault/sessions; aggregate counts only)",
    )
    ap.add_argument("--out", help="Write JSON output to file path")
    args = ap.parse_args()

    cli = [sys.executable, str(Path(args.cli).resolve())]
    report: dict[str, Any] = {
        "hardware": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "cpu_count": os.cpu_count(),
        },
        "cli": str(Path(args.cli).resolve()),
    }

    with tempfile.TemporaryDirectory(prefix="av-bench-") as tmp_s:
        tmp = Path(tmp_s)
        env, repo_alpha, corpus_stats = build_synthetic_corpus(tmp)
        idx_db = Path(env["AGENTVAULT_INDEX_DB"])
        vault = Path(env["AGENTVAULT_DIR"])

        idx_full = run_measured([*cli, "index", "--rebuild", "--quiet"], env)
        db_bytes_after_full = idx_db.stat().st_size if idx_db.is_file() else 0
        idx_noop = repeat_measured([*cli, "index", "--quiet"], env, runs=args.runs)

        inc_changed_samples = []
        for i in range(args.runs):
            (vault / "projects" / "alpha" / "NOW.md").write_text(
                f"---\ntype: now\nproject: alpha\nupdated_at: 2026-12-05\nworkspace: {repo_alpha}\n---\n"
                f"# Current Focus\n- Incremental update iteration {i}\n",
                encoding="utf-8",
            )
            inc_changed_samples.append(run_measured([*cli, "index", "--quiet"], env))
        idx_changed_rcs = [s["rc"] for s in inc_changed_samples]
        idx_changed = {
            "runs": args.runs,
            "rc": next((r for r in idx_changed_rcs if r != 0), 0),
            "failed_runs": sum(1 for r in idx_changed_rcs if r != 0),
            "rcs": idx_changed_rcs,
            "median_ms": round(statistics.median(s["elapsed_ms"] for s in inc_changed_samples), 2),
            "min_ms": round(min(s["elapsed_ms"] for s in inc_changed_samples), 2),
            "max_ms": round(max(s["elapsed_ms"] for s in inc_changed_samples), 2),
            "peak_rss_kb_max": max(s["peak_rss_kb"] for s in inc_changed_samples),
        }

        long_session = next(Path(env["AGENTVAULT_CODEX_DIR"]).rglob("*cc000001*.jsonl"))
        with long_session.open("a", encoding="utf-8") as f:
            f.write("\n"+json.dumps({"type":"event_msg","payload":{"type":"agent_message",
                                                       "message":"LONG_UPDATE " + "more " * 1000}})+"\n")
        changed = run_measured([*cli, "index", "--quiet"], env)
        brief_m = repeat_measured([*cli, "brief", "alpha"], env, runs=args.runs, cwd=repo_alpha)
        recall_hot = repeat_measured([*cli, "recall", "WIKI_DOC_MIDDLE_MARKER", "--project", "alpha", "--no-refresh"], env, runs=args.runs)

        stale_samples = []
        for _ in range(args.runs):
            old_t = time.time() - 600
            os.utime(idx_db, (old_t, old_t))
            stale_samples.append(run_measured([*cli, "recall", "WIKI_DOC_MIDDLE_MARKER", "--project", "alpha"], env))
        stale_rcs = [s["rc"] for s in stale_samples]
        recall_stale = {
            "runs": args.runs,
            "rc": next((r for r in stale_rcs if r != 0), 0),
            "failed_runs": sum(1 for r in stale_rcs if r != 0),
            "rcs": stale_rcs,
            "median_ms": round(statistics.median(s["elapsed_ms"] for s in stale_samples), 2),
            "min_ms": round(min(s["elapsed_ms"] for s in stale_samples), 2),
            "max_ms": round(max(s["elapsed_ms"] for s in stale_samples), 2),
            "peak_rss_kb_max": max(s["peak_rss_kb"] for s in stale_samples),
            "stdout_bytes": stale_samples[-1]["stdout_bytes"],
        }

        show_adr = repeat_measured([*cli, "show", "ADR-005", "--project", "alpha"], env, runs=args.runs)
        show_wiki_sec = repeat_measured(
            [*cli, "show", "wiki/playbooks/2026-12-05-alpha-long-playbook#middle-deep-dive", "--project", "alpha"],
            env,
            runs=args.runs,
        )

        markers = [
            ("exp_start", "EXP_START_MARKER", "alpha"),
            ("exp_middle", "EXP_MIDDLE_MARKER", "alpha"),
            ("exp_end", "EXP_END_MARKER", "alpha"),
            ("wiki_start", "WIKI_DOC_START_MARKER", "alpha"),
            ("wiki_middle", "WIKI_DOC_MIDDLE_MARKER", "alpha"),
            ("wiki_end", "WIKI_DOC_END_MARKER", "alpha"),
            ("codex_longmsg_start", "CODEX_LONGMSG_START_MARKER", "alpha"),
            ("codex_longmsg_middle", "CODEX_LONGMSG_MIDDLE_MARKER", "alpha"),
            ("codex_longmsg_end", "CODEX_LONGMSG_END_MARKER", "alpha"),
            ("codex_sess_start", "CODEX_SESS_START_MARKER", "alpha"),
            ("codex_sess_middle", "CODEX_SESS_MIDDLE_MARKER", "alpha"),
            ("codex_sess_end", "CODEX_SESS_END_MARKER", "alpha"),
            ("ag_sess_start", "AG_SESS_START_MARKER", "alpha"),
            ("ag_sess_middle", "AG_SESS_MIDDLE_MARKER", "alpha"),
            ("ag_sess_end", "AG_SESS_END_MARKER", "alpha"),
            ("ag_longmsg_start", "AG_LONGMSG_START_MARKER", "alpha"),
            ("ag_longmsg_end", "AG_LONGMSG_END_MARKER", "alpha"),
            ("global_under_alpha", "GLOBAL_BENCH_MARKER_INFRA", "alpha"),
            ("shared_under_alpha", "SHARED_WIKI_BENCH_MARKER", "alpha"),
            ("shared_under_beta", "SHARED_WIKI_BENCH_MARKER", "beta"),
        ]
        coverage: dict[str, bool] = {}
        for name, token, proj in markers:
            r = run_measured([*cli, "recall", token, "--project", proj, "--no-refresh", "--json"], env)
            found = False
            if r["rc"] == 0:
                try:
                    data = json.loads(r["stdout"])
                    found = int(data.get("total", 0)) > 0
                except Exception:
                    found = False
            coverage[name] = found

        report["synthetic"] = {
            "corpus": corpus_stats,
            "db_bytes": db_bytes_after_full,
            "index_full": {
                "rc": idx_full["rc"],
                "elapsed_ms": idx_full["elapsed_ms"],
                "peak_rss_kb": idx_full["peak_rss_kb"],
                "user_cpu_ms": idx_full["user_cpu_ms"],
                "sys_cpu_ms": idx_full["sys_cpu_ms"],
            },
            "index_incremental_noop": idx_noop,
            "index_incremental_changed": idx_changed,
            "index_long_session": {k: changed[k] for k in ("rc","elapsed_ms","peak_rss_kb")},
            "startup": repeat_measured([*cli, "--help"], env, runs=args.runs),
            "brief": brief_m,
            "verify_hop1": repeat_measured([*cli, "verify", "alpha", "--hop1-only"], env, runs=args.runs),
            "verify_full": repeat_measured([*cli, "verify", "alpha"], env, runs=args.runs),
            "recall_hot": recall_hot,
            "recall_stale_refresh": recall_stale,
            "show_adr": show_adr,
            "show_wiki_section": show_wiki_sec,
            "coverage": coverage,
            "coverage_passed": sum(1 for v in coverage.values() if v),
            "coverage_total": len(coverage),
        }

        if args.include_real_isolated and (Path.home() / "agentvault").is_dir():
            real_idx_db = tmp / "real-isolated" / "episodic.db"
            real_locks = tmp / "real-locks"
            real_env = dict(os.environ)
            real_env["AGENTVAULT_INDEX_DB"] = str(real_idx_db)
            real_env["AGENTVAULT_LOCKS_DIR"] = str(real_locks)
            r_full = run_measured([*cli, "index", "--rebuild", "--quiet"], real_env)
            r_noop = repeat_measured([*cli, "index", "--quiet"], real_env, runs=args.runs)
            r_brief = repeat_measured([*cli, "brief", "knowledge"], real_env, runs=args.runs)
            r_rec = repeat_measured([*cli, "recall", "LiveSync", "--project", "knowledge", "--no-refresh"], real_env, runs=args.runs)
            conn = sqlite3.connect(str(real_idx_db))
            docs_total = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
            docs_by_source = dict(conn.execute("SELECT source_type, COUNT(*) FROM docs GROUP BY source_type").fetchall())
            docs_by_project = dict(conn.execute("SELECT project, COUNT(*) FROM docs GROUP BY project").fetchall())
            sources_total = conn.execute("SELECT COUNT(*) FROM indexed_sources").fetchone()[0]
            conn.close()
            report["real_corpus_isolated"] = {
                "sources_total": sources_total,
                "docs_total": docs_total,
                "docs_by_source": docs_by_source,
                "docs_by_project": docs_by_project,
                "db_bytes": real_idx_db.stat().st_size,
                "index_full": {
                    "rc": r_full["rc"],
                    "elapsed_ms": r_full["elapsed_ms"],
                    "peak_rss_kb": r_full["peak_rss_kb"],
                    "user_cpu_ms": r_full["user_cpu_ms"],
                    "sys_cpu_ms": r_full["sys_cpu_ms"],
                },
                "index_incremental_noop": r_noop,
                "brief_knowledge": r_brief,
                "show_knowledge": repeat_measured([*cli, "show", "ADR-005", "--project", "knowledge"],
                                                  real_env, runs=args.runs),
                "verify_hop1": repeat_measured([*cli, "verify", "knowledge", "--hop1-only"],
                                               real_env, runs=args.runs),
                "verify_full": repeat_measured([*cli, "verify", "knowledge"], real_env, runs=args.runs),
                "recall_hot_knowledge": r_rec,
            }

    failed_ops: list[str] = []
    syn = report["synthetic"]
    for op_name in (
        "index_full",
        "index_incremental_noop",
        "index_incremental_changed",
        "startup", "index_long_session", "verify_hop1", "verify_full",
        "brief",
        "recall_hot",
        "recall_stale_refresh",
        "show_adr",
        "show_wiki_section",
    ):
        if int(syn[op_name].get("rc", 0)) != 0:
            failed_ops.append(f"synthetic.{op_name}")
    if "real_corpus_isolated" in report:
        rcorp = report["real_corpus_isolated"]
        for op_name in ("index_full", "index_incremental_noop", "brief_knowledge", "show_knowledge",
                        "verify_hop1", "verify_full", "recall_hot_knowledge"):
            if int(rcorp[op_name].get("rc", 0)) != 0:
                failed_ops.append(f"real_corpus_isolated.{op_name}")
    if syn["coverage_passed"] != syn["coverage_total"]:
        failed_ops.append("synthetic.coverage")
    report["all_ok"] = len(failed_ops) == 0
    report["failed_operations"] = failed_ops

    out_str = json.dumps(report, indent=2)
    if args.out:
        Path(args.out).write_text(out_str + "\n", encoding="utf-8")
    print(out_str)
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
