#!/usr/bin/env python3
"""Unit tests for scripts/quota_guard.py and SessionStart/PreToolUse quota integration."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import quota_guard as qg  # noqa: E402


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _init_t3_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.execute(
        """
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT PRIMARY KEY,
            title TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE orchestration_v2_projection_runs (
            run_id TEXT PRIMARY KEY,
            thread_id TEXT,
            ordinal INTEGER,
            provider_instance_id TEXT,
            status TEXT,
            requested_at TEXT,
            completed_at TEXT,
            payload_json TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE orchestration_v2_projection_turn_items (
            turn_item_id TEXT PRIMARY KEY,
            thread_id TEXT,
            run_id TEXT,
            ordinal INTEGER,
            type TEXT,
            status TEXT,
            updated_at TEXT,
            payload_json TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE orchestration_v2_projection_subagents (
            subagent_id TEXT PRIMARY KEY,
            thread_id TEXT,
            child_thread_id TEXT,
            provider_instance_id TEXT,
            origin TEXT,
            status TEXT,
            started_at TEXT,
            completed_at TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE orchestration_v2_projection_run_attempts (
            attempt_id TEXT PRIMARY KEY,
            thread_id TEXT,
            run_id TEXT,
            attempt_ordinal INTEGER,
            status TEXT,
            payload_json TEXT
        )
        """
    )
    con.commit()
    return con


class QuotaGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "statev2.sqlite"
        self.boot_log = self.root / "boot-service.log"
        self.cache_path = self.root / "quota-status.json"
        self.codex_dir = self.root / "codex"
        (self.codex_dir / "sessions").mkdir(parents=True)
        self.codex_globs = (str(self.codex_dir / "sessions" / "*.jsonl"),)
        self.now = 1_800_000_000.0
        _init_t3_db(self.db_path).close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _eval_kwargs(self) -> dict:
        return dict(
            now=self.now,
            t3_db=self.db_path,
            boot_log=self.boot_log,
            quota_cache=self.cache_path,
            codex_globs=self.codex_globs,
        )

    def test_blocks_codex_when_t3_sqlite_has_active_usage_limit(self) -> None:
        con = sqlite3.connect(self.db_path)
        err_at = _iso(self.now - 300)
        reset_at = _iso(self.now + 7200)
        con.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?,?)",
            ("run-1", "t1", 1, "codex", "failed", err_at, err_at, json.dumps({"modelSelection": {"model": "gpt-6.3-astra"}})),
        )
        con.execute(
            "INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?,?,?,?)",
            (
                "ti-1",
                "t1",
                "run-1",
                10,
                "error",
                "failed",
                err_at,
                json.dumps(
                    {
                        "startedAt": err_at,
                        "failure": {
                            "class": "usage_limit",
                            "code": "usageLimitExceeded",
                            "message": "You've hit your usage limit.",
                            "resetAt": reset_at,
                        },
                    }
                ),
            ),
        )
        con.commit()
        con.close()

        payload = {
            "toolCall": {
                "id": "call_1",
                "name": "mcp_t3-code_delegate_task",
                "args": {"task": "do x", "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra"}},
            }
        }
        res = qg.handle_pre_tool_use(payload, **self._eval_kwargs())
        self.assertEqual(res.get("decision"), "deny")
        self.assertIn("codex", res.get("reason", ""))
        self.assertIn("antigravity", res.get("reason", ""))
        self.assertIn("FAILOVER AUTHORIZED", res.get("reason", ""))

        # Delegating to Antigravity must still be allowed
        agy_payload = {
            "toolCall": {
                "id": "call_2",
                "name": "mcp_t3-code_delegate_task",
                "args": {"task": "do x", "target": {"providerInstanceId": "antigravity", "model": "gemini-4-neon"}},
            }
        }
        self.assertEqual(qg.handle_pre_tool_use(agy_payload, **self._eval_kwargs()), {})

    def test_newer_completed_run_clears_usage_limit(self) -> None:
        con = sqlite3.connect(self.db_path)
        err_at = _iso(self.now - 3600)
        ok_at = _iso(self.now - 60)
        reset_at = _iso(self.now + 7200)
        con.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?,?)",
            ("run-1", "t1", 1, "codex", "failed", err_at, err_at, "{}"),
        )
        con.execute(
            "INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?,?,?,?)",
            (
                "ti-1",
                "t1",
                "run-1",
                10,
                "error",
                "failed",
                err_at,
                json.dumps({"startedAt": err_at, "failure": {"class": "usage_limit", "code": "usageLimitExceeded", "resetAt": reset_at}}),
            ),
        )
        con.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?,?)",
            ("run-2", "t2", 1, "codex", "completed", ok_at, ok_at, "{}"),
        )
        con.commit()
        con.close()

        payload = {
            "toolCall": {
                "name": "mcp_t3-code_delegate_task",
                "args": {"target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra"}},
            }
        }
        self.assertEqual(qg.handle_pre_tool_use(payload, **self._eval_kwargs()), {})

    def test_blocks_when_codex_rollout_shows_100_percent(self) -> None:
        rollout = self.codex_dir / "sessions" / "rollout-1.jsonl"
        rollout.write_text(
            json.dumps(
                {
                    "timestamp": _iso(self.now - 30),
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "rate_limits": {
                            "limit_id": "codex",
                            "primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": int(self.now + 3600)},
                            "secondary": {"used_percent": 50.0, "window_minutes": 10080, "resets_at": int(self.now + 86400)},
                        },
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        payload = {
            "toolCall": {
                "name": "mcp_t3-code_tool_call",
                "args": {"name": "delegate_task", "arguments": {"target": {"model": "gpt-6.3-astra"}}},
            }
        }
        res = qg.handle_pre_tool_use(payload, **self._eval_kwargs())
        self.assertEqual(res.get("decision"), "deny")
        self.assertIn("5h quota 100% used", res.get("reason", ""))

    def test_blocks_antigravity_from_collector_cache_and_reports_all_exhausted(self) -> None:
        self.cache_path.write_text(
            json.dumps(
                {
                    "updated_at": _iso(self.now - 120),
                    "quotas": [
                        {
                            "provider": "antigravity",
                            "primary_used_percent": 100.0,
                            "primary_resets_at": int(self.now + 3600),
                        },
                        {
                            "provider": "codex",
                            "primary_used_percent": 100.0,
                            "primary_resets_at": int(self.now + 3600),
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        payload = {
            "toolCall": {
                "name": "mcp_t3-code_delegate_task",
                "args": {"target": {"providerInstanceId": "antigravity", "model": "gemini-4-neon"}},
            }
        }
        res = qg.handle_pre_tool_use(payload, **self._eval_kwargs())
        self.assertEqual(res.get("decision"), "deny")
        self.assertIn("ALL PROVIDERS EXHAUSTED", res.get("reason", ""))

    def test_blocks_when_provider_already_has_hung_prestart_subagent(self) -> None:
        con = sqlite3.connect(self.db_path)
        started = _iso(self.now - 180)
        con.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('parent-1', 'Parent Thread')")
        con.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('child-1', 'Stuck Backend Task')")
        con.execute(
            "INSERT INTO orchestration_v2_projection_subagents VALUES (?,?,?,?,?,?,?,?)",
            ("sub-1", "parent-1", "child-1", "codex", "app_owned", "running", started, None),
        )
        con.execute(
            "INSERT INTO orchestration_v2_projection_run_attempts VALUES (?,?,?,?,?,?)",
            ("att-1", "child-1", "run-c1", 1, "running", json.dumps({"startedAt": None})),
        )
        con.commit()
        con.close()

        payload = {
            "toolCall": {
                "name": "mcp_t3-code_delegate_task",
                "args": {"target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra"}},
            }
        }
        res = qg.handle_pre_tool_use(payload, **self._eval_kwargs())
        self.assertEqual(res.get("decision"), "deny")
        self.assertIn("hung pre-start", res.get("reason", ""))
        self.assertIn("task_cancel", res.get("reason", ""))

        warn = qg.build_session_start_warning(**self._eval_kwargs())
        self.assertIsNotNone(warn)
        self.assertIn("`codex` HUNG", warn or "")

    def test_non_delegate_tool_passes_through(self) -> None:
        payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": "echo hi"}}}
        self.assertEqual(qg.handle_pre_tool_use(payload, **self._eval_kwargs()), {})

    def test_session_start_hook_emits_quota_warning_when_exhausted(self) -> None:
        self.cache_path.write_text(
            json.dumps(
                {
                    "updated_at": _iso(time.time() - 30),
                    "quotas": [
                        {
                            "provider": "codex",
                            "primary_used_percent": 100.0,
                            "primary_resets_at": int(time.time() + 3600),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        ws = self.root / "demo-proj"
        ws.mkdir()
        subprocess.run(["git", "-C", str(ws), "init", "-b", "main"], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(ws), "remote", "add", "origin", "https://github.com/example/demo.git"],
            check=True,
            capture_output=True,
        )
        env = dict(os.environ)
        env["AGENTVAULT_T3_STATE_DB"] = str(self.db_path)
        env["AGENTVAULT_T3_BOOT_LOG"] = str(self.boot_log)
        env["AGENTVAULT_QUOTA_CACHE"] = str(self.cache_path)
        env["AGENTVAULT_CODEX_DIR"] = str(self.codex_dir)
        out = subprocess.run(
            ["python3", str(REPO_ROOT / "scripts" / "session-start-hook.py")],
            input=json.dumps({"cwd": str(ws)}),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        ).stdout
        self.assertIn("[Quota] `codex` EXHAUSTED", out)


if __name__ == "__main__":
    unittest.main()
