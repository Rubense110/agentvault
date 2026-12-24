#!/usr/bin/env python3
"""Portable, self-contained deterministic test suite for AgentVault (stdlib unittest only).

Runs exclusively inside temporary directories with synthetic fixtures and synthetic
credentials. Zero dependency on ~/agentvault, livesync-cli, jq, systemd, or personal repos.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
CLI = str(REPO_DIR / "bin" / "agentvault")
HOOK_SCRIPT = str(REPO_DIR / "scripts" / "session-start-hook.py")
BACKUP_SCRIPT = str(REPO_DIR / "scripts" / "backup-vault.sh")


def git_run(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


class AgentVaultBaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="av-unit-")
        self.root = Path(self._tmp.name)
        self.vault = self.root / "vault"
        self.locks = self.root / "locks"
        self.idx_db = self.root / "index" / "episodic.db"
        self.codex_dir = self.root / "codex"
        self.ag_dir = self.root / "ag"
        self.backup_dir = self.root / "backups"
        self.repo_alpha = self.root / "repos" / "alpha"
        self.repo_beta = self.root / "repos" / "beta"

        for d in (
            self.vault / "_meta",
            self.vault / "global",
            self.vault / "projects" / "alpha" / "decisions",
            self.vault / "projects" / "beta" / "decisions",
            self.vault / "projects" / "app" / "decisions",
            self.vault / "projects" / "my-app-v2" / "decisions",
            self.vault / "wiki" / "systems",
            self.vault / "wiki" / "concepts",
            self.vault / "wiki" / "playbooks",
            self.vault / "handoffs",
            self.codex_dir / "sessions" / "2026" / "12" / "05",
            self.ag_dir / "prof1" / "antigravity-acp" / "brain" / "aabbccdd-1111-2222-3333-444455556666" / ".system_generated" / "logs",
            self.repo_alpha,
            self.repo_beta,
        ):
            d.mkdir(parents=True, exist_ok=True)

        # Initialize alpha & beta git repos with origin remote for alpha
        self.origin_alpha = self.root / "origin-alpha.git"
        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(self.origin_alpha)], check=True)
        for repo, name in ((self.repo_alpha, "alpha"), (self.repo_beta, "beta")):
            git_run(repo, "init", "-q", "-b", "main")
            git_run(repo, "config", "user.email", "test@example.invalid")
            git_run(repo, "config", "user.name", "Unit Test")
            (repo / "README.md").write_text(f"# {name}\n", encoding="utf-8")
            git_run(repo, "add", "README.md")
            git_run(repo, "commit", "-q", "-m", f"init {name}")
        git_run(self.repo_alpha, "remote", "add", "origin", str(self.origin_alpha))
        git_run(self.repo_alpha, "push", "-q", "-u", "origin", "main")

        # Seed minimal valid vault files
        (self.vault / "_meta" / "INDEX.md").write_text(
            "---\ntype: index\n---\n# Index\n"
            "| Project | Workspace | Status | Entry |\n"
            "| --- | --- | --- | --- |\n"
            f"| `alpha` | `{self.repo_alpha}` | active | [[projects/alpha/NOW]] |\n"
            f"| `beta` | `{self.repo_beta}` | active | [[projects/beta/NOW]] |\n"
            f"| `app` | `{self.root}/repos/app` | active | [[projects/app/NOW]] |\n"
            f"| `my-app-v2` | `{self.root}/repos/my-app-v2` | active | [[projects/my-app-v2/NOW]] |\n",
            encoding="utf-8",
        )
        (self.vault / "wiki" / "INDEX.md").write_text("---\ntype: index\n---\n# Wiki Index\n", encoding="utf-8")
        (self.vault / "global" / "infrastructure.md").write_text(
            "---\ntype: global\nproject: global\nupdated_at: 2026-12-05\n---\n# Global Infra\n"
            "Host runbook with GLOBAL_INFRA_TOKEN.\n",
            encoding="utf-8",
        )

        for slug, ws in (
            ("alpha", self.repo_alpha),
            ("beta", self.repo_beta),
            ("app", self.root / "repos" / "app"),
            ("my-app-v2", self.root / "repos" / "my-app-v2"),
        ):
            (self.vault / "projects" / slug / "INVARIANTS.md").write_text(
                f"---\ntype: invariants\nproject: {slug}\nstatus: active\nupdated_at: 2026-12-05\nworkspace: {ws}\n---\n"
                f"# Invariants: {slug}\n- Enduring rule for {slug} ({slug.upper()}_INV_CANARY).\n",
                encoding="utf-8",
            )
            (self.vault / "projects" / slug / "NOW.md").write_text(
                f"---\ntype: now\nproject: {slug}\nstatus: active\nupdated_at: 2026-12-05\nworkspace: {ws}\n---\n"
                f"# Current Focus\n- Active work on {slug}.\n",
                encoding="utf-8",
            )

        self.env = dict(os.environ)
        self.env.pop("AGENTVAULT_REPO", None)
        self.env.update(
            {
                "AGENTVAULT_DIR": str(self.vault),
                "AGENTVAULT_LOCKS_DIR": str(self.locks),
                "AGENTVAULT_INDEX_DB": str(self.idx_db),
                "AGENTVAULT_CODEX_DIR": str(self.codex_dir),
                "AGENTVAULT_AG_DIR": str(self.ag_dir),
                "AGENTVAULT_BACKUP_DIR": str(self.backup_dir),
                "AGENTVAULT_T3_STATE_DB": "",
            }
        )

    def tearDown(self) -> None:
        # Ensure any read-only test dirs/files are writable before cleanup
        for p in self.root.rglob("*"):
            try:
                if p.is_dir():
                    os.chmod(p, 0o700)
                elif not p.is_symlink():
                    os.chmod(p, 0o600)
            except OSError:
                pass
        self._tmp.cleanup()

    def run_cli(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        stdin_text: str | None = None,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, CLI, *args],
            env=env,
            cwd=str(cwd) if cwd else str(self.root),
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )


class TestFix01PathContainment(AgentVaultBaseTest):
    def test_rejects_traversal_and_external_symlinks(self) -> None:
        outside = self.root / "outside_canary.md"
        outside.write_text("OUTSIDE_SECRET_CANARY_999\n", encoding="utf-8")
        (self.vault / "wiki" / "systems" / "legit.md").write_text(
            "---\ntype: wiki\nproject: global\nstatus: active\n---\n# Legit\nLEGIT_OK\n",
            encoding="utf-8",
        )
        (self.vault / "wiki" / "evil_link.md").symlink_to(outside)

        # Legitimate note works
        ok = self.run_cli(["show", "wiki/systems/legit"])
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("LEGIT_OK", ok.stdout)

        # Path traversal outside vault & across zones rejected
        for bad in (
            "wiki/../../outside_canary",
            "wiki/../projects/beta/INVARIANTS",
            "projects/alpha/../../outside_canary",
            "global/../projects/beta/INVARIANTS",
            "handoff/../outside_canary",
        ):
            r = self.run_cli(["show", bad])
            self.assertNotEqual(r.returncode, 0, f"Expected failure for {bad}")
            self.assertNotIn("OUTSIDE_SECRET_CANARY_999", r.stdout)
            self.assertNotIn("BETA_INV_CANARY", r.stdout)

        # Symlink escaping vault rejected by show, query, index, verify, and backup
        r_sym = self.run_cli(["show", "wiki/evil_link"])
        self.assertNotEqual(r_sym.returncode, 0)
        self.assertNotIn("OUTSIDE_SECRET_CANARY_999", r_sym.stdout)

        r_q = self.run_cli(["query", "OUTSIDE_SECRET_CANARY_999"])
        self.assertNotIn("OUTSIDE_SECRET_CANARY_999", r_q.stdout)

        r_idx = self.run_cli(["index", "--rebuild", "--quiet"])
        self.assertEqual(r_idx.returncode, 0, r_idx.stderr)
        r_rec = self.run_cli(["recall", "OUTSIDE_SECRET_CANARY_999", "--no-refresh", "--json"])
        self.assertEqual(json.loads(r_rec.stdout)["total"], 0)

        r_ver = self.run_cli(["verify", "--json"])
        self.assertEqual(r_ver.returncode, 1)
        ver_data = json.loads(r_ver.stdout)
        self.assertGreaterEqual(ver_data["counts_by_code"].get("SYMLINK_ESCAPE", 0), 1)

        # Backup script must not dereference escaping symlinks
        b_res = subprocess.run(
            ["bash", BACKUP_SCRIPT],
            env={**self.env, "AGENTVAULT_INDEX_DB": "disabled"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(b_res.returncode, 0, b_res.stderr)
        self.assertFalse((self.backup_dir / "repo" / "wiki" / "evil_link.md").exists())

    def test_rejects_external_symlink_zone_base_dirs_for_reads_and_writes(self) -> None:
        import shutil

        ext_dir = self.root / "external_zone_target"
        ext_dir.mkdir(parents=True, exist_ok=True)
        (ext_dir / "stolen.md").write_text("---\ntype: wiki\n---\n# Stolen\nEXT_BASE_SYMLINK_CANARY\n", encoding="utf-8")
        (ext_dir / "2026-12-05-1200-alpha-codex-ext999.md").write_text(
            "---\ntype: handoff\nproject: alpha\n---\n# ExtHO\nEXT_HO_CANARY\n",
            encoding="utf-8",
        )
        (ext_dir / "NOW.md").write_text("---\ntype: now\nproject: beta\n---\n# ExtNow\nEXT_PROJ_CANARY\n", encoding="utf-8")

        # 1. Replace wiki/, global/, handoffs/, projects/beta with external symlinks
        shutil.rmtree(self.vault / "wiki")
        (self.vault / "wiki").symlink_to(ext_dir)
        shutil.rmtree(self.vault / "global")
        (self.vault / "global").symlink_to(ext_dir)
        shutil.rmtree(self.vault / "handoffs")
        (self.vault / "handoffs").symlink_to(ext_dir)
        shutil.rmtree(self.vault / "projects" / "beta")
        (self.vault / "projects" / "beta").symlink_to(ext_dir)

        # Reads via show and query --zone must reject external base-dir symlinks
        for cmd in (
            ["show", "wiki/stolen"],
            ["show", "global/stolen"],
            ["show", "handoff/ext999", "--project", "alpha"],
            ["show", "projects/beta/NOW.md", "--project", "beta"],
            ["query", "EXT_BASE_SYMLINK_CANARY", "--zone", "wiki"],
            ["query", "EXT_BASE_SYMLINK_CANARY", "--zone", "global"],
            ["query", "EXT_HO_CANARY", "--zone", "handoffs"],
            ["query", "EXT_PROJ_CANARY", "--zone", "projects", "--project", "beta"],
        ):
            r = self.run_cli(cmd)
            self.assertNotEqual(r.returncode, 0, f"Expected failure for {cmd}")
            self.assertNotIn("EXT_BASE_SYMLINK_CANARY", r.stdout)
            self.assertNotIn("EXT_HO_CANARY", r.stdout)
            self.assertNotIn("EXT_PROJ_CANARY", r.stdout)

        # Index must ignore external base-dir symlinks
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)
        r_rec = json.loads(self.run_cli(["recall", "EXT_BASE_SYMLINK_CANARY", "--no-refresh", "--json"]).stdout)
        self.assertEqual(r_rec["total"], 0)

        # Writes via handoff and now set must refuse to write into external symlink base dirs
        before_files = set(p.name for p in ext_dir.iterdir())
        r_ho_w = self.run_cli(
            ["handoff", "--project", "alpha", "--agent", "codex", "--title", "Should fail"],
            stdin_text="Body text\n",
        )
        self.assertEqual(r_ho_w.returncode, 1)
        r_now_w = self.run_cli(
            ["now", "set", "--project", "beta", "--agent", "codex"],
            stdin_text="- Should not overwrite external NOW.md\n",
        )
        self.assertEqual(r_now_w.returncode, 1)
        self.assertEqual(set(p.name for p in ext_dir.iterdir()), before_files)
        self.assertIn("EXT_PROJ_CANARY", (ext_dir / "NOW.md").read_text(encoding="utf-8"))

        # Replace _meta with external symlink -> log and init-project must refuse to write
        shutil.rmtree(self.vault / "_meta")
        (self.vault / "_meta").symlink_to(ext_dir)
        r_log_w = self.run_cli(["log", "--agent", "codex", "--action", "test", "--target", "x.md", "--summary", "nope"])
        self.assertEqual(r_log_w.returncode, 1)
        self.assertFalse((ext_dir / "LOG.md").exists())
        r_init_w = self.run_cli(["init-project", "gamma", "--goal", "test", "--workspace", str(self.root)])
        self.assertEqual(r_init_w.returncode, 1)
        self.assertFalse((ext_dir / "INDEX.md").exists())

        # Replace projects/ itself with external symlink -> init-project must refuse
        (self.vault / "_meta").unlink()
        (self.vault / "_meta").mkdir()
        shutil.rmtree(self.vault / "projects")
        (self.vault / "projects").symlink_to(ext_dir)
        r_init_p = self.run_cli(["init-project", "delta", "--goal", "test", "--workspace", str(self.root)])
        self.assertEqual(r_init_p.returncode, 1)
        self.assertFalse((ext_dir / "delta").exists())

    def test_brief_containment_for_invariants_now_state_and_meta_index(self) -> None:
        ext_file = self.root / "outside_brief_secret.md"
        ext_file.write_text("# Outside\nOUTSIDE_BRIEF_CANARY_777\n", encoding="utf-8")

        # Replace INVARIANTS.md, NOW.md, and legacy STATE.md with escaping symlinks
        (self.vault / "projects" / "beta" / "INVARIANTS.md").unlink()
        (self.vault / "projects" / "beta" / "INVARIANTS.md").symlink_to(ext_file)
        (self.vault / "projects" / "beta" / "NOW.md").unlink()
        (self.vault / "projects" / "beta" / "NOW.md").symlink_to(ext_file)
        (self.vault / "projects" / "beta" / "STATE.md").symlink_to(ext_file)

        r_br = self.run_cli(["brief", "beta"])
        self.assertEqual(r_br.returncode, 0, r_br.stderr)
        self.assertNotIn("OUTSIDE_BRIEF_CANARY_777", r_br.stdout)

        # Replace _meta/INDEX.md with escaping symlink and run `brief` with no project
        (self.vault / "_meta" / "INDEX.md").unlink()
        (self.vault / "_meta" / "INDEX.md").symlink_to(ext_file)
        r_br_none = self.run_cli(["brief"])
        self.assertEqual(r_br_none.returncode, 0, r_br_none.stderr)
        self.assertNotIn("OUTSIDE_BRIEF_CANARY_777", r_br_none.stdout)
        self.assertIn("missing or unauthorized", r_br_none.stdout)


class TestFix02SecretValidation(AgentVaultBaseTest):
    def test_cli_writes_reject_secrets_without_echoing_value(self) -> None:
        synth_tokens = [
            "sk-SYNTHETICUNITTESTKEY1234567890abcd",
            "ghp_SYNTHETICUNITTESTTOKEN1234567890ab",
            "gho_SYNTHETICUNITTESTTOKEN1234567890ab",
            "AKIA1234567890ABCDEF",
            "Authorization: Bearer SYNTHETICBEARERVALUE1234567890",
            "obsidian://setuplivesync?settings=SYNTHETICSETTINGSVALUE1234567890",
        ]
        for tok in synth_tokens:
            r_now = self.run_cli(
                ["now", "set", "--project", "alpha", "--agent", "codex"],
                stdin_text=f"- Update with {tok}\n",
            )
            self.assertEqual(r_now.returncode, 1, f"now set should reject {tok}")
            self.assertNotIn(tok, r_now.stderr)
            self.assertNotIn(tok, r_now.stdout)

            r_ho = self.run_cli(
                ["handoff", "--project", "alpha", "--agent", "codex", "--title", "Secret test"],
                stdin_text=f"Body with {tok}\n",
            )
            self.assertEqual(r_ho.returncode, 1, f"handoff should reject {tok}")
            self.assertNotIn(tok, r_ho.stderr)

            r_log = self.run_cli(
                ["log", "--agent", "codex", "--action", "test", "--target", "x.md", "--summary", f"val {tok}"],
            )
            self.assertEqual(r_log.returncode, 1, f"log should reject {tok}")
            self.assertNotIn(tok, r_log.stderr)

        r_init = self.run_cli(
            ["init-project", "gamma", "--goal", "Use sk-SYNTHETICUNITTESTKEY1234567890abcd", "--workspace", str(self.root)]
        )
        self.assertEqual(r_init.returncode, 1)
        self.assertNotIn("sk-SYNTHETICUNITTESTKEY1234567890abcd", r_init.stderr)

    def test_full_pem_block_redacted_in_index_and_innocuous_docs_allowed(self) -> None:
        pem_block = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIESYNTHETICBODYLINEONE111111111111111111111111111111111111\n"
            "SYNTHETICBODYLINETWO2222222222222222222222222222222222222222\n"
            "-----END RSA PRIVATE KEY-----\n"
        )
        # Put PEM in a synthetic Codex session and verify index redacts the ENTIRE block
        cfile = self.codex_dir / "sessions" / "2026" / "12" / "05" / "rollout-pem-11111111-2222-3333-4444-555566667777.jsonl"
        cfile.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "11111111-2222-3333-4444-555566667777", "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Key dump:\n" + pem_block + "PEM_SESSION_SENTINEL"}]}}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)
        conn = sqlite3.connect(str(self.idx_db))
        bodies = [r[0] for r in conn.execute("SELECT body FROM docs WHERE body LIKE '%PEM_SESSION_SENTINEL%'").fetchall()]
        conn.close()
        self.assertEqual(len(bodies), 1)
        self.assertIn("[REDACTED]", bodies[0])
        self.assertNotIn("SYNTHETICBODYLINEONE", bodies[0])
        self.assertNotIn("SYNTHETICBODYLINETWO", bodies[0])
        self.assertNotIn("END RSA PRIVATE KEY", bodies[0])

        # Innocuous documentation of env var names, formats, and placeholders MUST be allowed
        innocuous = (
            "- Documented `COUCHDB_PASSWORD`, `api_key: <your-key>`, `Authorization: Bearer <token>`, "
            "`api_key = \"[REDACTED]\"`, and formats `sk-*`, `ghp_*`, `gho_*`.\n"
        )
        r_ok = self.run_cli(["now", "set", "--project", "alpha", "--agent", "codex"], stdin_text=innocuous)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)

    def test_pre_chunk_redaction_across_chunk_boundary_and_truncated_title(self) -> None:
        # Multi-line PEM block positioned right across chunk boundary in BOTH Codex session and long vault doc
        pem_lines = [
            "-----BEGIN RSA PRIVATE KEY-----",
            "SYNTHETICBOUNDARYCHUNKLINE0001AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            "SYNTHETICBOUNDARYCHUNKLINE0002BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
            "SYNTHETICBOUNDARYCHUNKLINE0003CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC",
            "SYNTHETICBOUNDARYCHUNKLINE0004DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD",
            "-----END RSA PRIVATE KEY-----",
        ]
        pem_block = "\n".join(pem_lines)

        # 1. Codex session: token straddling 80-char title truncation + PEM straddling 500-char chunk boundary
        title_token = "sk-" + "TITLETRUNCATIONSECRET1234567890abcdef"
        first_msg = ("A" * 68) + " " + title_token + " tail\n" + ("filler words " * 32) + "\n" + pem_block + "\nBOUNDARY_CODEX_SENTINEL"
        cfile = self.codex_dir / "sessions" / "2026" / "12" / "05" / "rollout-bnd-33445566-1111-2222-3333-444455556666.jsonl"
        cfile.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "33445566-1111-2222-3333-444455556666", "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": first_msg}]}}) + "\n",
            encoding="utf-8",
        )

        # 2. Long headingless vault doc (>20 KB) with PEM straddling 1000-char chunk boundary
        long_doc = self.vault / "wiki" / "concepts" / "alpha-boundary.md"
        long_doc.write_text(
            "---\ntype: wiki\ntopic: concepts\nproject: alpha\nstatus: active\n---\n"
            "# Boundary Test\n\n"
            + ("prefix paragraph text " * 42)
            + "\n\n"
            + pem_block
            + "\n\n"
            + ("suffix paragraph text " * 450)
            + "\nBOUNDARY_VAULT_SENTINEL\n",
            encoding="utf-8",
        )

        r_idx = self.run_cli(
            ["index", "--rebuild", "--quiet"],
            env_extra={"AGENTVAULT_INDEX_CHUNK_CHARS": "500", "AGENTVAULT_INDEX_DOC_CHUNK_CHARS": "1000"},
        )
        self.assertEqual(r_idx.returncode, 0, r_idx.stderr)

        conn = sqlite3.connect(str(self.idx_db))
        all_rows = conn.execute("SELECT title, body FROM docs WHERE ref LIKE 'codex:33445566%' OR ref LIKE '%alpha-boundary.md%'").fetchall()
        conn.close()
        self.assertGreaterEqual(len(all_rows), 3)
        for title, body in all_rows:
            self.assertNotIn("TITLETRUNCATIONSECRET", title)
            self.assertNotIn("sk-TITLE", title)
            self.assertNotIn("SYNTHETICBOUNDARYCHUNKLINE", body)
            self.assertNotIn("END RSA PRIVATE KEY", body)


class TestFix03TrustSemantics(AgentVaultBaseTest):
    def test_json_outputs_declare_untrusted_data(self) -> None:
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)
        r_rec = self.run_cli(["recall", "ALPHA_INV_CANARY", "--project", "alpha", "--no-refresh", "--json"])
        self.assertEqual(r_rec.returncode, 0, r_rec.stderr)
        data = json.loads(r_rec.stdout)
        self.assertIs(data["untrusted_data"], True)
        self.assertIn("UNTRUSTED", data["trust_notice"])

        r_ver = self.run_cli(["verify", "alpha", "--json"])
        self.assertEqual(r_ver.returncode, 0, r_ver.stderr)
        vdata = json.loads(r_ver.stdout)
        self.assertIs(vdata["untrusted_data"], True)
        self.assertIn("UNTRUSTED", vdata["trust_notice"])


class TestFix04SelectiveShow(AgentVaultBaseTest):
    def test_section_retrieval_repeated_headings_and_episodic_expansion(self) -> None:
        pb = self.vault / "wiki" / "playbooks" / "2026-12-05-alpha-sections.md"
        big_sec = ("BIG_SEC_PART1 " + ("paragraph filler words here. " * 320) + "\n\nBIG_SEC_PART2 " + ("more paragraph text. " * 320))
        pb.write_text(
            "---\ntype: wiki\ntopic: playbooks\nproject: alpha\nstatus: active\n---\n"
            "# Section Playbook\n\n"
            "## First\nONLY_IN_FIRST\n" + ("filler\n" * 200) + "\n"
            "## Target\nONLY_IN_TARGET\n\n"
            "## Notes\nREPEATED_NOTES_FIRST\n\n"
            "## Notes\nREPEATED_NOTES_SECOND\n\n"
            f"## Huge Section\n{big_sec}\n",
            encoding="utf-8",
        )
        (self.vault / "projects" / "alpha" / "EXPERIMENTS.md").write_text(
            "---\ntype: experiment\nproject: alpha\n---\n# Experiments\n\n"
            "## EXP-001: Alpha Exp\nEXP_ONE_MARKER\n",
            encoding="utf-8",
        )
        (self.vault / "projects" / "alpha" / "decisions" / "ADR-001-core.md").write_text(
            "---\ntype: adr\nid: ADR-001\nproject: alpha\nstatus: accepted\nartifacts:\n  - README.md\n---\n"
            "# ADR-001: Core\n\n## Decision\nADR_DECISION_ONLY\n\n## Consequences\nADR_CONSEQ_ONLY\n",
            encoding="utf-8",
        )

        # Selective wiki section returns ONLY requested section
        r_t = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-sections#target", "--project", "alpha"])
        self.assertEqual(r_t.returncode, 0, r_t.stderr)
        self.assertIn("ONLY_IN_TARGET", r_t.stdout)
        self.assertNotIn("ONLY_IN_FIRST", r_t.stdout)
        self.assertNotIn("REPEATED_NOTES_FIRST", r_t.stdout)

        # Repeated headings resolve independently (#notes vs #notes-2)
        r_n1 = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-sections#notes"])
        r_n2 = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-sections#notes-2"])
        self.assertEqual(r_n1.returncode, 0)
        self.assertEqual(r_n2.returncode, 0)
        self.assertIn("REPEATED_NOTES_FIRST", r_n1.stdout)
        self.assertNotIn("REPEATED_NOTES_SECOND", r_n1.stdout)
        self.assertIn("REPEATED_NOTES_SECOND", r_n2.stdout)
        self.assertNotIn("REPEATED_NOTES_FIRST", r_n2.stdout)

        # Long section sub-chunking (#huge-section vs #huge-section-p2)
        r_h2 = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-sections#huge-section-p2"])
        self.assertEqual(r_h2.returncode, 0, r_h2.stderr)
        self.assertIn("BIG_SEC_PART2", r_h2.stdout)
        self.assertNotIn("BIG_SEC_PART1", r_h2.stdout)

        # Invalid fragment MUST fail explicitly, never dump whole doc
        r_bad = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-sections#missing-sec"])
        self.assertEqual(r_bad.returncode, 1)
        self.assertNotIn("ONLY_IN_FIRST", r_bad.stdout)
        self.assertIn("Available:", r_bad.stderr)

        # FTS5-emitted refs resolve directly in show
        r_exp = self.run_cli(["show", "projects/alpha/EXPERIMENTS.md#EXP-001", "--project", "alpha"])
        self.assertEqual(r_exp.returncode, 0, r_exp.stderr)
        self.assertIn("EXP_ONE_MARKER", r_exp.stdout)

        r_adr_sec = self.run_cli(["show", "projects/alpha/decisions/ADR-001-core.md#decision", "--project", "alpha"])
        self.assertEqual(r_adr_sec.returncode, 0, r_adr_sec.stderr)
        self.assertIn("ADR_DECISION_ONLY", r_adr_sec.stdout)
        self.assertNotIn("ADR_CONSEQ_ONLY", r_adr_sec.stdout)

        r_glob = self.run_cli(["show", "global/infrastructure.md"])
        self.assertEqual(r_glob.returncode, 0, r_glob.stderr)
        self.assertIn("GLOBAL_INFRA_TOKEN", r_glob.stdout)

        # Selective episodic expansion via show
        cfile = self.codex_dir / "sessions" / "2026" / "12" / "05" / "rollout-exp-99887766-1111-2222-3333-444455556666.jsonl"
        cfile.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "99887766-1111-2222-3333-444455556666", "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "EPISODIC_EXPAND_DETAIL_XYZ"}]}}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)
        r_ep = self.run_cli(["show", "codex:99887766", "--project", "alpha"])
        self.assertEqual(r_ep.returncode, 0, r_ep.stderr)
        self.assertIn("EPISODIC_EXPAND_DETAIL_XYZ", r_ep.stdout)
        self.assertIn("BEGIN UNTRUSTED VAULT DATA", r_ep.stdout)

    def test_selective_intro_part1_refs_and_repeated_heading_collision(self) -> None:
        # 1. Long wiki note with intro + H2 sections + colliding heading names (`Notes`, `Notes 2`, `Notes`)
        col_wiki = self.vault / "wiki" / "playbooks" / "2026-12-05-alpha-collisions.md"
        col_wiki.write_text(
            "---\ntype: wiki\ntopic: playbooks\nproject: alpha\nstatus: active\n---\n"
            "# Collision Guide\nINTRO_UNIQUE_MARKER\n\n"
            "## Notes\nFIRST_NOTES_BODY\n" + ("alpha padding text. " * 450) + "\n\n"
            "## Notes 2\nEXPLICIT_NOTES_TWO_BODY\n\n"
            "## Notes\nSECOND_REPEATED_NOTES_BODY\n",
            encoding="utf-8",
        )
        # 2. Long headingless wiki doc (>9 KB) -> split into #part-1, #part-2
        no_h2 = self.vault / "wiki" / "concepts" / "alpha-no-h2.md"
        no_h2.write_text(
            "---\ntype: wiki\ntopic: concepts\nproject: alpha\nstatus: active\n---\n"
            "PART_ONE_ONLY_MARKER\n\n"
            + ("headingless filler text. " * 250)
            + "\n\nPART_TWO_ONLY_MARKER\n\n"
            + ("more headingless filler text. " * 250)
            + "\n",
            encoding="utf-8",
        )
        self.assertEqual(
            self.run_cli(["index", "--rebuild", "--quiet"], env_extra={"AGENTVAULT_INDEX_DOC_CHUNK_CHARS": "4000"}).returncode,
            0,
        )

        # FTS5 ref for intro must include #intro so show returns ONLY intro
        r_intro_rec = json.loads(self.run_cli(["recall", "INTRO_UNIQUE_MARKER", "--project", "alpha", "--no-refresh", "--json"]).stdout)
        self.assertGreater(r_intro_rec["total"], 0)
        intro_ref = r_intro_rec["results"][0]["ref"]
        self.assertTrue(intro_ref.endswith("#intro"), f"Expected #intro ref, got {intro_ref}")
        r_intro_sh = self.run_cli(["show", intro_ref, "--project", "alpha"])
        self.assertEqual(r_intro_sh.returncode, 0, r_intro_sh.stderr)
        self.assertIn("INTRO_UNIQUE_MARKER", r_intro_sh.stdout)
        self.assertNotIn("FIRST_NOTES_BODY", r_intro_sh.stdout)

        # FTS5 ref for part 1 of headingless doc must include #part-1 so show returns ONLY part 1
        r_p1_rec = json.loads(self.run_cli(["recall", "PART_ONE_ONLY_MARKER", "--project", "alpha", "--no-refresh", "--json"]).stdout)
        self.assertGreater(r_p1_rec["total"], 0)
        p1_ref = r_p1_rec["results"][0]["ref"]
        self.assertTrue(p1_ref.endswith("#part-1"), f"Expected #part-1 ref, got {p1_ref}")
        r_p1_sh = self.run_cli(["show", p1_ref, "--project", "alpha"], env_extra={"AGENTVAULT_INDEX_DOC_CHUNK_CHARS": "4000"})
        self.assertEqual(r_p1_sh.returncode, 0, r_p1_sh.stderr)
        self.assertIn("PART_ONE_ONLY_MARKER", r_p1_sh.stdout)
        self.assertNotIn("PART_TWO_ONLY_MARKER", r_p1_sh.stdout)

        # Colliding headings `Notes`, `Notes 2`, `Notes` must all remain distinct (#notes, #notes-2, #notes-3)
        s1 = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-collisions#notes"])
        s2 = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-collisions#notes-2"])
        s3 = self.run_cli(["show", "wiki/playbooks/2026-12-05-alpha-collisions#notes-3"])
        self.assertIn("FIRST_NOTES_BODY", s1.stdout)
        self.assertIn("EXPLICIT_NOTES_TWO_BODY", s2.stdout)
        self.assertIn("SECOND_REPEATED_NOTES_BODY", s3.stdout)
        self.assertNotIn("SECOND_REPEATED_NOTES_BODY", s2.stdout)

    def test_index_show_chunk_parity_with_redacted_block_and_extractor_version_invalidation(self) -> None:
        # Large multi-line PEM block (>2,200 chars) inside a section whose unredacted size exceeds chunk_chars
        # (1000) while redacted size fits in 1 chunk — verifies 1:1 chunk-boundary parity between index & show.
        big_pem = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            + ("MIIESYNTHETICPARITYLINE1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZ12345\n" * 40)
            + "-----END RSA PRIVATE KEY-----"
        )
        parity_doc = self.vault / "wiki" / "playbooks" / "2026-12-05-alpha-parity.md"
        parity_doc.write_text(
            "---\ntype: wiki\ntopic: playbooks\nproject: alpha\nstatus: active\n---\n"
            "# Parity Doc\n\n"
            "## Lead Pad\n" + ("lead filler sentence. " * 420) + "\n\n"
            "## Secret Section\n"
            f"{big_pem}\n\n"
            "PARITY_PART1_MARKER " + ("part one words " * 45) + "\n\n"
            "PARITY_PART2_MARKER " + ("part two words " * 45) + "\n",
            encoding="utf-8",
        )
        env_chunk = {"AGENTVAULT_INDEX_DOC_CHUNK_CHARS": "1000"}
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"], env_extra=env_chunk).returncode, 0)

        rec = json.loads(
            self.run_cli(["recall", "PARITY_PART2_MARKER", "--project", "alpha", "--no-refresh", "--json"]).stdout
        )
        self.assertGreater(rec["total"], 0)
        emitted_ref = rec["results"][0]["ref"]
        sh = self.run_cli(["show", emitted_ref, "--project", "alpha"], env_extra=env_chunk)
        self.assertEqual(sh.returncode, 0, sh.stderr)
        self.assertIn("PARITY_PART2_MARKER", sh.stdout)
        self.assertNotIn("SYNTHETICPARITYLINE", sh.stdout)

        # Simulate an older extractor version in schema_meta -> next incremental `index` MUST auto-rebuild
        conn = sqlite3.connect(str(self.idx_db))
        conn.execute("UPDATE schema_meta SET value = '1' WHERE key = 'extractor_version'")
        conn.commit()
        conn.close()

        r_auto = self.run_cli(["index"])
        self.assertEqual(r_auto.returncode, 0, r_auto.stderr)
        self.assertNotIn("Indexed/updated 0 sources", r_auto.stdout)
        conn = sqlite3.connect(str(self.idx_db))
        ext_ver = conn.execute("SELECT value FROM schema_meta WHERE key = 'extractor_version'").fetchone()[0]
        conn.close()
        self.assertEqual(ext_ver, "5")


class TestFix05EpisodicCoverage(AgentVaultBaseTest):
    def test_start_middle_end_markers_recovered_and_caps_observable(self) -> None:
        # Long experiment (>24 KB)
        (self.vault / "projects" / "alpha" / "EXPERIMENTS.md").write_text(
            "---\ntype: experiment\nproject: alpha\n---\n# Experiments\n\n"
            "## EXP-009: Very Long Study\n"
            "EXP_START_COV\n\n" + ("alpha study prose " * 700) + "\n\nEXP_MID_COV\n\n" + ("alpha study prose " * 700) + "\n\nEXP_END_COV\n",
            encoding="utf-8",
        )
        # Long Codex message + 22 turns
        cfile = self.codex_dir / "sessions" / "2026" / "12" / "05" / "rollout-cov-22223333-1111-2222-3333-444455556666.jsonl"
        long_msg = "MSG_START_COV " + ("detail " * 500) + " MSG_MID_COV " + ("detail " * 500) + " MSG_END_COV"
        lines = [
            json.dumps({"type": "session_meta", "payload": {"id": "22223333-1111-2222-3333-444455556666", "cwd": str(self.repo_alpha)}}),
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions\nBOILERPLATE_SHOULD_SKIP"}]}}),
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": long_msg}]}}),
        ]
        for i in range(1, 23):
            mk = "SESS_MID_COV" if i == 11 else ("SESS_END_COV" if i == 22 else f"t{i}")
            lines.append(
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": f"Turn {i} {mk} " + ("talk " * 140)}]}})
            )
        cfile.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Long Antigravity session
        ag_file = self.ag_dir / "prof1" / "antigravity-acp" / "brain" / "aabbccdd-1111-2222-3333-444455556666" / ".system_generated" / "logs" / "transcript.jsonl"
        ag_lines = [
            json.dumps({"type": "SYSTEM_MESSAGE", "created_at": "2026-12-05T01:00:00Z", "content": "[AgentVault] Project `alpha` active in /tmp/v."}),
            json.dumps({"type": "USER_INPUT", "created_at": "2026-12-05T01:00:01Z", "content": "<USER_REQUEST><t3_code_instructions>skip</t3_code_instructions><user_request>AG_START_COV</user_request></USER_REQUEST>"}),
        ]
        for i in range(1, 19):
            mk = "AG_MID_COV" if i == 9 else ("AG_END_COV" if i == 18 else f"ag{i}")
            ag_lines.append(
                json.dumps({"type": "PLANNER_RESPONSE", "created_at": f"2026-12-05T01:{i:02d}:00Z", "content": f"Reply {i} {mk} " + ("notes " * 140)})
            )
        ag_file.write_text("\n".join(ag_lines) + "\n", encoding="utf-8")

        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)
        for token in ("EXP_START_COV", "EXP_MID_COV", "EXP_END_COV", "MSG_START_COV", "MSG_MID_COV", "MSG_END_COV", "SESS_MID_COV", "SESS_END_COV", "AG_START_COV", "AG_MID_COV", "AG_END_COV"):
            r = self.run_cli(["recall", token, "--project", "alpha", "--no-refresh", "--json"])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertGreater(json.loads(r.stdout)["total"], 0, f"Marker {token} was not recovered")

        # Boilerplate still excluded
        r_bp = self.run_cli(["recall", "BOILERPLATE_SHOULD_SKIP", "--project", "alpha", "--no-refresh", "--json"])
        self.assertEqual(json.loads(r_bp.stdout)["total"], 0)

        # Configurable cap produces observable cumulative truncation (chunks + msgs) even after no-op incremental run
        r_cap = self.run_cli(
            ["index", "--rebuild"],
            env_extra={
                "AGENTVAULT_INDEX_CHUNK_CHARS": "500",
                "AGENTVAULT_INDEX_MAX_SESSION_CHUNKS": "3",
                "AGENTVAULT_INDEX_MAX_MSG_CHARS": "200",
            },
        )
        self.assertEqual(r_cap.returncode, 0, r_cap.stderr)
        self.assertIn("chunks omitted", r_cap.stdout)
        self.assertIn("msgs truncated", r_cap.stdout)

        # No-op incremental run MUST still surface persisted cumulative partial coverage
        r_noop = self.run_cli(["index"])
        self.assertEqual(r_noop.returncode, 0, r_noop.stderr)
        self.assertIn("Indexed/updated 0 sources", r_noop.stdout)
        self.assertIn("partial coverage:", r_noop.stdout)

        # status and hygiene-report surface cumulative partial coverage; brief does not bloat with it
        r_stat = self.run_cli(["status"])
        self.assertIn("partial coverage:", r_stat.stdout)
        r_hyg = self.run_cli(["hygiene-report", "alpha"])
        self.assertIn("Partial coverage (cumulative):", r_hyg.stdout)
        r_br = self.run_cli(["brief", "alpha"])
        self.assertNotIn("partial coverage", r_br.stdout.lower())


class TestFix06GlobalAndSharedRecall(AgentVaultBaseTest):
    def test_global_and_shared_prioritized_below_project_and_strict_mode(self) -> None:
        (self.vault / "wiki" / "systems" / "shared-ab.md").write_text(
            "---\ntype: wiki\ntopic: systems\nprojects: [alpha, beta]\nstatus: active\n---\n"
            "# Shared AB\nSHARED_AB_MARKER and COMMON_RANK_TERM\n",
            encoding="utf-8",
        )
        (self.vault / "global" / "procedures.md").write_text(
            "---\ntype: global\nproject: global\n---\n# Global\nCOMMON_RANK_TERM global procedure\n",
            encoding="utf-8",
        )
        (self.vault / "projects" / "alpha" / "NOW.md").write_text(
            f"---\ntype: now\nproject: alpha\nupdated_at: 2026-12-05\nworkspace: {self.repo_alpha}\n---\n"
            "# Now\nCOMMON_RANK_TERM alpha local focus\n",
            encoding="utf-8",
        )
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)

        # Global & shared visible to alpha and beta, hidden from app
        self.assertGreater(
            json.loads(self.run_cli(["recall", "GLOBAL_INFRA_TOKEN", "--project", "alpha", "--no-refresh", "--json"]).stdout)["total"],
            0,
        )
        self.assertGreater(
            json.loads(self.run_cli(["recall", "SHARED_AB_MARKER", "--project", "alpha", "--no-refresh", "--json"]).stdout)["total"],
            0,
        )
        self.assertGreater(
            json.loads(self.run_cli(["recall", "SHARED_AB_MARKER", "--project", "beta", "--no-refresh", "--json"]).stdout)["total"],
            0,
        )
        self.assertEqual(
            json.loads(self.run_cli(["recall", "SHARED_AB_MARKER", "--project", "app", "--no-refresh", "--json"]).stdout)["total"],
            0,
        )

        # Project-owned docs rank ahead of global/shared docs
        r_rank = json.loads(
            self.run_cli(["recall", "COMMON_RANK_TERM", "--project", "alpha", "--no-refresh", "--json"]).stdout
        )
        self.assertGreaterEqual(r_rank["total"], 3)
        self.assertEqual(r_rank["results"][0]["project"], "alpha")

        # --strict-project excludes global & shared
        r_strict = json.loads(
            self.run_cli(["recall", "GLOBAL_INFRA_TOKEN", "--project", "alpha", "--strict-project", "--no-refresh", "--json"]).stdout
        )
        self.assertEqual(r_strict["total"], 0)
        self.assertIs(r_strict["strict_project"], True)


class TestFix07ExplicitRecallErrors(AgentVaultBaseTest):
    def test_distinguishes_empty_missing_corrupt_locked_schema_query_and_stale(self) -> None:
        # 1. Missing DB
        missing = self.root / "missing" / "episodic.db"
        r_miss = self.run_cli(["recall", "alpha", "--no-refresh", "--json"], env_extra={"AGENTVAULT_INDEX_DB": str(missing)})
        self.assertEqual(r_miss.returncode, 1)
        self.assertEqual(json.loads(r_miss.stdout)["status"], "index_missing")

        # 2. Valid empty query (0 matches -> exit 0, status ok)
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)
        r_zero = self.run_cli(["recall", "zzzznotfound99999", "--no-refresh", "--json"])
        self.assertEqual(r_zero.returncode, 0)
        self.assertEqual(json.loads(r_zero.stdout)["status"], "ok")
        self.assertEqual(json.loads(r_zero.stdout)["total"], 0)

        # 3. Query error (no alphanumeric terms)
        r_qerr = self.run_cli(["recall", "???!!!", "--no-refresh", "--json"])
        self.assertEqual(r_qerr.returncode, 2)
        self.assertEqual(json.loads(r_qerr.stdout)["status"], "query_error")

        # 4. Corrupt DB (no traceback)
        corrupt = self.root / "corrupt.db"
        corrupt.write_text("NOT A SQLITE FILE", encoding="utf-8")
        r_cor = self.run_cli(["recall", "alpha", "--no-refresh", "--json"], env_extra={"AGENTVAULT_INDEX_DB": str(corrupt)})
        self.assertEqual(r_cor.returncode, 1)
        self.assertNotIn("Traceback", r_cor.stderr)
        self.assertEqual(json.loads(r_cor.stdout)["status"], "db_corrupt")

        # 5. Incomplete schema (empty sqlite DB)
        empty_db = self.root / "empty.db"
        sqlite3.connect(str(empty_db)).close()
        r_sch = self.run_cli(["recall", "alpha", "--no-refresh", "--json"], env_extra={"AGENTVAULT_INDEX_DB": str(empty_db)})
        self.assertEqual(r_sch.returncode, 1)
        self.assertEqual(json.loads(r_sch.stdout)["status"], "db_error")

        # 6. Locked DB (hold EXCLUSIVE lock in another connection)
        lock_conn = sqlite3.connect(str(self.idx_db))
        try:
            lock_conn.execute("BEGIN EXCLUSIVE")
            # Override sqlite timeout via read? Wait: connect timeout is 5s, so this tests real lock handling
            # Use a separate tiny DB so test doesn't wait unnecessarily? Wait 5s is acceptable once.
            r_lock = self.run_cli(["recall", "alpha", "--no-refresh", "--json"])
        finally:
            lock_conn.rollback()
            lock_conn.close()
        self.assertEqual(r_lock.returncode, 1)
        self.assertNotIn("Traceback", r_lock.stderr)
        self.assertEqual(json.loads(r_lock.stdout)["status"], "db_locked")

        # 7. Stale index fallback when auto-refresh fails (read-only locks dir blocks refresh)
        old_t = time.time() - 600
        os.utime(self.idx_db, (old_t, old_t))
        ro_locks = self.root / "ro-locks"
        ro_locks.mkdir()
        os.chmod(ro_locks, stat.S_IRUSR | stat.S_IXUSR)
        try:
            r_stale = self.run_cli(
                ["recall", "ALPHA_INV_CANARY", "--project", "alpha", "--json"],
                env_extra={"AGENTVAULT_LOCKS_DIR": str(ro_locks)},
            )
        finally:
            os.chmod(ro_locks, 0o700)
        self.assertEqual(r_stale.returncode, 0, r_stale.stderr)
        sdata = json.loads(r_stale.stdout)
        self.assertEqual(sdata["status"], "stale_index_fallback")
        self.assertIs(sdata["stale_index"], True)
        self.assertIn("warning", sdata)
        self.assertGreater(sdata["total"], 0)


class TestFix08GitWorktrees(AgentVaultBaseTest):
    def test_worktrees_show_actual_branch_and_head_without_mutating_git(self) -> None:
        wt1 = self.root / "worktrees" / "wt-feat-one"
        wt2 = self.root / "worktrees" / "wt-feat-two"
        git_run(self.repo_alpha, "worktree", "add", "-q", "-b", "feat/one", str(wt1), "main")
        (wt1 / "one.txt").write_text("one\n", encoding="utf-8")
        git_run(wt1, "add", "one.txt")
        git_run(wt1, "commit", "-q", "-m", "commit on feat one")
        sha_wt1 = git_run(wt1, "rev-parse", "--short=7", "HEAD")

        git_run(self.repo_alpha, "worktree", "add", "-q", "-b", "feat/two", str(wt2), "main")
        (wt2 / "two.txt").write_text("two\n", encoding="utf-8")
        git_run(wt2, "add", "two.txt")
        git_run(wt2, "commit", "-q", "-m", "commit on feat two")
        sha_wt2 = git_run(wt2, "rev-parse", "--short=7", "HEAD")
        sha_main = git_run(self.repo_alpha, "rev-parse", "--short=7", "HEAD")

        # Main repo
        b_main = self.run_cli(["brief", "alpha"], cwd=self.repo_alpha)
        self.assertIn(f"**HEAD:** `main`@`{sha_main}`", b_main.stdout)
        self.assertIn("ancestry vs local `origin/main`", b_main.stdout)

        # Worktree 1 (explicit project AND auto-detected without .agents/memory.json in worktree!)
        for args in (["brief", "alpha"], ["brief"]):
            b_wt1 = self.run_cli(args, cwd=wt1)
            self.assertEqual(b_wt1.returncode, 0, b_wt1.stderr)
            self.assertIn("AgentVault v2 Brief: `alpha`", b_wt1.stdout)
            self.assertIn(f"**HEAD:** `feat/one`@`{sha_wt1}`", b_wt1.stdout)
            self.assertIn("worktree `wt-feat-one` of `alpha`", b_wt1.stdout)
            self.assertIn("**merged_into_main:** `no` (ancestry vs local `origin/main`)", b_wt1.stdout)

        # Worktree 2
        for args in (["brief", "alpha"], ["brief"]):
            b_wt2 = self.run_cli(args, cwd=wt2)
            self.assertIn(f"**HEAD:** `feat/two`@`{sha_wt2}`", b_wt2.stdout)

        # SessionStart hook detects project `alpha` from linked worktree too
        h_res = subprocess.run(
            [sys.executable, HOOK_SCRIPT],
            input=json.dumps({"cwd": str(wt1)}),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(h_res.returncode, 0)
        self.assertIn("agentvault brief alpha", h_res.stdout)


class TestFix09ProjectIsolation(AgentVaultBaseTest):
    def test_explicit_project_isolation_across_handoffs_wiki_show_query_and_sessions(self) -> None:
        # Handoffs for similar slugs `app` vs `my-app-v2` and unrelated `beta`
        (self.vault / "handoffs" / "2026-12-05-1000-my-app-v2-codex-aaa111.md").write_text(
            "---\ntype: handoff\nproject: my-app-v2\nagent: codex\n---\n# MyAppV2\nMYAPPV2_HO_SECRET\n",
            encoding="utf-8",
        )
        (self.vault / "handoffs" / "2026-12-05-1100-beta-codex-bbb222.md").write_text(
            "---\ntype: handoff\nproject: beta\nagent: codex\n---\n# Beta HO\nBETA_HO_SECRET\n",
            encoding="utf-8",
        )
        (self.vault / "wiki" / "systems" / "beta-private.md").write_text(
            "---\ntype: wiki\ntopic: systems\nproject: beta\nstatus: active\n---\n# Beta Private\nBETA_WIKI_PRIVATE\n",
            encoding="utf-8",
        )

        # `show handoff/... --project app` must NOT return my-app-v2 or beta handoffs
        r_ho1 = self.run_cli(["show", "handoff/aaa111", "--project", "app"])
        self.assertEqual(r_ho1.returncode, 1)
        self.assertNotIn("MYAPPV2_HO_SECRET", r_ho1.stdout)

        r_ho2 = self.run_cli(["show", "handoff/bbb222", "--project", "alpha"])
        self.assertEqual(r_ho2.returncode, 1)
        self.assertNotIn("BETA_HO_SECRET", r_ho2.stdout)

        # `show wiki/... --project alpha` blocks beta-private wiki note
        r_wp = self.run_cli(["show", "wiki/systems/beta-private", "--project", "alpha"])
        self.assertEqual(r_wp.returncode, 1)
        self.assertNotIn("BETA_WIKI_PRIVATE", r_wp.stdout)

        # `show projects/beta/... --project alpha` blocked
        r_pb = self.run_cli(["show", "projects/beta/INVARIANTS.md", "--project", "alpha"])
        self.assertEqual(r_pb.returncode, 1)
        self.assertNotIn("BETA_INV_CANARY", r_pb.stdout)

        # `query --project alpha` does not leak beta-private wiki or beta handoffs
        r_q1 = self.run_cli(["query", "BETA_WIKI_PRIVATE", "--project", "alpha"])
        self.assertNotIn("BETA_WIKI_PRIVATE", r_q1.stdout)
        r_q2 = self.run_cli(["query", "MYAPPV2_HO_SECRET", "--project", "app"])
        self.assertNotIn("MYAPPV2_HO_SECRET", r_q2.stdout)

        # Ambiguous session mentioning word "alpha" in unrelated CWD MUST NOT be assigned to alpha
        ambig_file = self.codex_dir / "sessions" / "2026" / "12" / "05" / "rollout-ambig-55556666-1111-2222-3333-444455556666.jsonl"
        ambig_file.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "55556666-1111-2222-3333-444455556666", "cwd": "/tmp/physics-lab"}}) + "\n"
            + json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Discussing alpha decay AMBIG_PHYSICS_MARKER"}]}}) + "\n",
            encoding="utf-8",
        )
        # Beta session
        beta_sess = self.codex_dir / "sessions" / "2026" / "12" / "05" / "rollout-beta-77778888-1111-2222-3333-444455556666.jsonl"
        beta_sess.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "77778888-1111-2222-3333-444455556666", "cwd": str(self.repo_beta)}}) + "\n"
            + json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "BETA_SESSION_SECRET_MARKER"}]}}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(self.run_cli(["index", "--rebuild", "--quiet"]).returncode, 0)

        r_amb_a = json.loads(self.run_cli(["recall", "AMBIG_PHYSICS_MARKER", "--project", "alpha", "--no-refresh", "--json"]).stdout)
        self.assertEqual(r_amb_a["total"], 0)
        # Still discoverable without --project filter as `unassigned`
        r_amb_all = json.loads(self.run_cli(["recall", "AMBIG_PHYSICS_MARKER", "--no-refresh", "--json"]).stdout)
        self.assertEqual(r_amb_all["total"], 1)
        self.assertEqual(r_amb_all["results"][0]["project"], "unassigned")

        # Beta session cannot be expanded via `show --project alpha`
        r_ep_cross = self.run_cli(["show", "codex:77778888", "--project", "alpha"])
        self.assertEqual(r_ep_cross.returncode, 1)
        self.assertNotIn("BETA_SESSION_SECRET_MARKER", r_ep_cross.stdout)


class TestFix11BenchmarkHarness(unittest.TestCase):
    def test_run_measured_avoids_pipe_deadlock_and_propagates_failures(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("benchmark_resources", str(REPO_DIR / "scripts" / "benchmark_resources.py"))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Child writes >128 KB to BOTH stderr and stdout (would deadlock sequential pipe reads)
        py_code = "import sys; sys.stderr.write('E' * 150000); sys.stdout.write('O' * 150000)"
        res = mod.run_measured([sys.executable, "-c", py_code], dict(os.environ))
        self.assertEqual(res["rc"], 0)
        self.assertEqual(res["stdout_bytes"], 150000)
        self.assertEqual(res["stderr_bytes"], 150000)
        self.assertGreater(res["peak_rss_kb"], 0)

        # Error propagation across repeated runs
        rep = mod.repeat_measured([sys.executable, "-c", "raise SystemExit(3)"], dict(os.environ), runs=2)
        self.assertEqual(rep["rc"], 3)
        self.assertEqual(rep["failed_runs"], 2)
        self.assertEqual(rep["rcs"], [3, 3])


if __name__ == "__main__":
    unittest.main()
