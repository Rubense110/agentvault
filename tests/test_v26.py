"""Portable regressions for the December production audit."""
import json
import sqlite3

from test_agentvault import AgentVaultBaseTest


class RecallTests(AgentVaultBaseTest):
    def session(self, n, rows):
        uid = f"abcdef01-0000-4000-8000-{n:012d}"
        path = self.codex_dir / "sessions" / f"rollout-{uid}.jsonl"
        meta = {"type": "session_meta", "payload": {"id": uid, "cwd": str(self.repo_alpha)}}
        path.write_text("\n".join(json.dumps(r) for r in [meta] + rows))
        return uid

    def msg(self, text):
        return {"type": "event_msg", "payload": {"type": "agent_message", "message": text}}

    def index(self):
        r = self.run_cli(["index", "--quiet"])
        self.assertEqual(r.returncode, 0, r.stderr)

    def recall(self, term, *args):
        r = self.run_cli(["recall", term, "--json", "--no-refresh", *args])
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["results"]

    def test_collisions(self):
        ids = [self.session(n, [self.msg(f"COLLISION{n}")]) for n in range(3)]
        self.index()
        r = self.run_cli(["show", "codex:abcdef01"])
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("COLLISION", r.stdout)
        for n, uid in enumerate(ids):
            ref = self.recall(f"COLLISION{n}")[0]["ref"]
            self.assertIn(uid, ref)
            self.assertIn(f"COLLISION{n}", self.run_cli(["show", ref]).stdout)
            self.assertFalse(self.recall(f"COLLISION{n}", "--exclude-session", uid))

    def test_fork(self):
        uid = self.session(1, [{"type":"session_meta","payload":{"id":"older-parent"}},
                               self.msg("INHERITED"), {"type":"event_msg","payload":{"type":"thread_settings_applied"}},
                               self.msg("OWNMARKER")])
        self.index()
        self.assertFalse(self.recall("INHERITED"))
        self.assertIn(uid, self.recall("OWNMARKER")[0]["ref"])

    def test_segment_scope(self):
        self.session(1, [self.msg("ONLYALPHA"), {"type":"turn_context","payload":{"cwd":str(self.repo_beta)}},
                         self.msg("ONLYBETA"), {"type":"turn_context","payload":{"cwd":str(self.repo_alpha)}},
                         self.msg("BACKHOME")])
        self.index()
        item = self.recall("ONLYBETA", "--project", "beta", "--strict-project")[0]
        self.assertFalse(self.recall("ONLYALPHA", "--project", "beta"))
        self.assertFalse(self.recall("ONLYBETA", "--project", "alpha"))
        self.assertNotIn("ONLYALPHA", str(item))
        self.assertNotEqual(self.run_cli(["show", item["ref"], "--project", "alpha"]).returncode, 0)
        self.assertTrue(self.recall("BACKHOME", "--project", "alpha"))

    def test_archive(self):
        (self.vault/"wiki/systems/old.md").write_text("---\nproject: alpha\nstatus: archived\n---\n# OLDWIKI")
        self.index()
        self.assertFalse(self.recall("OLDWIKI"))
        self.assertEqual(self.recall("OLDWIKI", "--include-archived")[0]["status"], "archived")
        self.assertNotIn("OLDWIKI", self.run_cli(["query","OLDWIKI","--zone","wiki"]).stdout)

    def test_stats_do_not_refresh(self):
        self.index()
        before = self.idx_db.stat().st_mtime_ns
        result = json.loads(self.run_cli(["index", "--stats", "--json"]).stdout)
        self.assertEqual(result["schema_version"], "3")
        self.assertEqual(result["integrity"], "ok")
        self.assertEqual(result["duplicate_refs"], 0)
        self.assertEqual(self.idx_db.stat().st_mtime_ns, before)

    def test_scope_and_redaction_in_antigravity(self):
        f = next(self.ag_dir.rglob("logs")) / "transcript.jsonl"
        events = [
            {"type": "SYSTEM_MESSAGE", "content": "[AgentVault] Project `alpha` active"},
            {"type": "USER_INPUT", "content": "ALPHASTART"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"args": {"Path": str(self.repo_beta / "TOOLONLY")}}]},
            {"type": "PLANNER_RESPONSE", "content": "BETARESULT"},
            {"type": "USER_INPUT", "content": "NEXTALPHA"},
            {"type": "PLANNER_RESPONSE", "content": f"{self.repo_alpha}/a {self.repo_beta}/b BOTHRESULT"},
        ]
        f.write_text("\n".join(map(json.dumps, events)))
        self.index()
        self.assertFalse(self.recall("TOOLONLY"))
        self.assertFalse(self.recall("NEXTALPHA", "--project", "beta"))
        for project in ("alpha", "beta"):
            ref = self.recall("BOTHRESULT", "--project", project)[0]["ref"]
            self.assertIn("BOTHRESULT", self.run_cli(["show", ref, "--project", project]).stdout)
            self.assertFalse(self.recall("BOTHRESULT", "--project", project, "--strict-project"))
        self.assertFalse(self.recall("BOTHRESULT", "--project", "app"))
        self.assertTrue(self.recall("BETARESULT", "--project", "beta"))
        f.write_text(json.dumps({"type":"PLANNER_RESPONSE","thinking":"INTERNALFIXTURE"}))
        self.index()
        self.assertFalse(self.recall("INTERNALFIXTURE"))

    def test_no_silent_replacement(self):
        uid = self.session(1, [self.msg("EARLIERBODY")])
        self.index()
        ref = self.recall("EARLIERBODY")[0]["ref"]
        self.session(1, [self.msg("REPLACEMENTBODY")])
        self.index()
        self.assertNotEqual(self.run_cli(["show", ref]).returncode, 0)
        self.assertTrue(self.recall("REPLACEMENTBODY"))
        self.assertTrue(uid in ref)

    def test_failed_migration_preserves_old_index(self):
        self.index()
        with sqlite3.connect(self.idx_db) as db:
            db.execute("UPDATE schema_meta SET value='2' WHERE key='schema_version'")
        first = self.session(2, [self.msg("DUPLICATE")])
        f = next(self.codex_dir.rglob(f"*{first}.jsonl"))
        (f.parent/"copy.jsonl").write_bytes(f.read_bytes())
        before = self.idx_db.read_bytes()
        self.assertNotEqual(self.run_cli(["index"]).returncode, 0)
        self.assertEqual(self.idx_db.read_bytes(), before)
        (f.parent/"copy.jsonl").unlink()
        self.index()
        self.assertTrue(self.recall("DUPLICATE"))

    def test_rebuild_uses_original_sample_positions(self):
        self.session(1, [self.msg("X"*450+f" PART{n}") for n in range(10)])
        env = {"AGENTVAULT_INDEX_CHUNK_CHARS":"500", "AGENTVAULT_INDEX_MAX_SESSION_CHUNKS":"3"}
        self.assertEqual(self.run_cli(["index"],env_extra=env).returncode,0)
        self.assertIn("#c10-",self.recall("PART9")[0]["ref"])
        self.assertFalse(self.recall("PART2"))

    def test_query_zone_isolation(self):
        (self.vault/"wiki/systems/hidden.md").write_text("---\nproject: beta\n---\nBETAPRIVATE")
        self.assertNotIn("BETAPRIVATE", self.run_cli(["query","BETAPRIVATE","--project","alpha","--zone","wiki"]).stdout)

    def test_fork_with_parent_session_id(self):
        uid = self.session(4, [self.msg("CHILDRECORD")])
        f = next(self.codex_dir.rglob(f"*{uid}.jsonl"))
        data = f.read_text().splitlines()
        meta = json.loads(data[0])
        meta["payload"]["session_id"] = "parent-id"
        f.write_text(json.dumps(meta)+"\n"+data[1])
        self.index()
        self.assertIn(uid,self.recall("CHILDRECORD")[0]["ref"])


class OutputTests(AgentVaultBaseTest):
    def test_outline(self):
        (self.vault/"wiki/systems/page.md").write_text("# Page\n## Notes\nINTERNAL_BODY\n## Notes\nOther")
        r = self.run_cli(["show","wiki/systems/page","--outline"])
        self.assertIn("#notes-2", r.stdout)
        self.assertNotIn("INTERNAL_BODY", r.stdout)

    def test_utf8_paging(self):
        data = "😺💾"*520
        (self.vault/"wiki/systems/page.md").write_text("# Page\n"+data)
        args = ["show","wiki/systems/page","--max-bytes","1024"]
        combined = ""
        for n in range(1,20):
            r = self.run_cli(args + ["--page",str(n)])
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertLessEqual(len(r.stdout.encode()),1024)
            self.assertIn("END UNTRUSTED",r.stdout)
            combined += "".join(c for c in r.stdout if c in "😺💾")
            if "continue with" not in r.stdout:
                break
        self.assertEqual(combined,data)
        self.assertIn(data, self.run_cli(args+["--full"]).stdout)
        self.assertNotEqual(self.run_cli(args+["--page","1000"]).returncode,0)

    def test_unknown_options_never_echo_body(self):
        r = self.run_cli(["now","set","--project","alpha","--agent","test","--content","PRIVATE_CANARY"])
        self.assertNotEqual(r.returncode,0)
        self.assertNotIn("PRIVATE_CANARY", r.stdout+r.stderr)

    def test_now_dry_run_and_budget(self):
        target = self.vault/"projects/alpha/NOW.md"
        before = target.read_bytes()
        args = ["now","set","--project","alpha","--agent","test"]
        r = self.run_cli(args+["--dry-run"],stdin_text="work")
        self.assertEqual(r.returncode,0)
        self.assertIn("remaining=",r.stdout)
        self.assertEqual(target.read_bytes(),before)
        r = self.run_cli(args+["--verify"],stdin_text="á"*760)
        self.assertNotEqual(r.returncode,0)
        self.assertNotIn("Scanned",r.stdout)
        self.assertEqual(target.read_bytes(),before)

    def test_now_compare_and_swap(self):
        import re
        path = "projects/alpha/NOW.md"
        rev = re.search("revision=([0-9a-f]+)", self.run_cli(["show",path]).stdout)[1]
        args = ["now","set","--project","alpha","--agent","test","--verify","--if-match",rev]
        ok = self.run_cli(args,stdin_text="first")
        self.assertEqual(ok.returncode,0,ok.stdout+ok.stderr)
        self.assertEqual(self.run_cli(args,stdin_text="second").returncode,4)
        self.assertIn("first",(self.vault/path).read_text())

    def test_fast_check_preserves_security(self):
        (self.vault/"projects/beta/EXPERIMENTS.md").write_text("-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----")
        r = self.run_cli(["verify","alpha","--hop1-only","--json"])
        self.assertNotEqual(r.returncode,0)
        self.assertIn("SECRET_LEAK",r.stdout)


class OperationalTests(AgentVaultBaseTest):
    def test_feature_history_preserves_head_window(self):
        from test_agentvault import git_run
        r = self.repo_alpha
        git_run(r, "switch", "-c", "extra")
        git_run(r, "commit", "--allow-empty", "-m", "BRANCHFIXTURE")
        git_run(r, "switch", "main")
        git_run(r, "commit", "--allow-empty", "-m", "HEADFIXTURE")
        opts = {"AGENTVAULT_INDEX_GIT_COMMITS":"1"}
        self.assertEqual(self.run_cli(["index"],env_extra=opts).returncode,0)
        with sqlite3.connect(self.idx_db) as db:
            titles = {r[0] for r in db.execute("SELECT title FROM docs WHERE project='alpha' AND source_type='git_commit'")}
        self.assertEqual(titles, {"BRANCHFIXTURE","HEADFIXTURE"})
        opts["AGENTVAULT_INDEX_BRANCH_COMMITS"] = "0"
        self.assertEqual(self.run_cli(["index"],env_extra=opts).returncode,0)
        self.assertNotIn("BRANCHFIXTURE",self.run_cli(["recall","BRANCHFIXTURE","--no-refresh"]).stdout)

    def test_concurrent_now_updates(self):
        from concurrent.futures import ThreadPoolExecutor
        import re
        rev = re.search("revision=([0-9a-f]+)", self.run_cli(["show","projects/alpha/NOW.md"]).stdout)[1]
        args = ["now","set","--project","alpha","--agent","test","--if-match",rev]
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda text:self.run_cli(args,stdin_text=text).returncode, ("ONE", "TWO")))
        self.assertEqual(sorted(codes), [0,4])

    def test_backup_survives_failed_refresh(self):
        import subprocess
        from test_agentvault import BACKUP_SCRIPT
        out = subprocess.run(["bash", BACKUP_SCRIPT],env={**self.env,"AGENTVAULT_CLI":"/bin/false"},
                             capture_output=True,text=True)
        self.assertEqual(out.returncode,0,out.stderr)
        self.assertIn("Backup completed but index refresh failed",out.stderr)
        self.assertIn("Created daily archive",out.stdout)

    def test_legacy_migration(self):
        uid = "ffffffff-0000-4000-8000-000000000001"
        path = self.codex_dir/"sessions"/f"rollout-{uid}.jsonl"
        path.write_text(json.dumps({"type":"session_meta","payload":{"id":uid}})+"\n"+
                        json.dumps({"type":"event_msg","payload":{"type":"agent_message","message":"LEGACYBODY"}}))
        self.assertEqual(self.run_cli(["index"]).returncode,0)
        ref = "codex:ffffffff#c1"
        with sqlite3.connect(self.idx_db) as db:
            db.execute("DROP TABLE legacy_chunks")
            db.execute("UPDATE schema_meta SET value='2' WHERE key='schema_version'")
            db.execute("UPDATE docs SET ref=? WHERE source_type='codex_session'",(ref,))
        self.assertEqual(self.run_cli(["index"]).returncode,0)
        self.assertIn("LEGACYBODY",self.run_cli(["show",ref]).stdout)
        path.write_text(path.read_text().replace("LEGACYBODY","REPLACED"))
        self.assertEqual(self.run_cli(["index","--rebuild"]).returncode,0)
        self.assertNotEqual(self.run_cli(["show",ref]).returncode,0)

    def test_read_only_stats_missing_index(self):
        r = self.run_cli(["index","--stats","--json"])
        self.assertNotEqual(r.returncode,0)
        self.assertFalse(self.idx_db.exists())

    def test_archive_move_codex_session_incremental(self):
        uid = "abcdef01-0000-4000-8000-000000000007"
        p = self.codex_dir / "sessions" / f"rollout-{uid}.jsonl"
        p.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": uid, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "ARCHIVEMOVE_OK"}})
        )
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)
        (self.codex_dir / "archived_sessions").mkdir(exist_ok=True)
        p.rename(self.codex_dir / "archived_sessions" / p.name)
        r1 = self.run_cli(["index", "--quiet"])
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2 = self.run_cli(["index", "--quiet"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        res = json.loads(self.run_cli(["recall", "ARCHIVEMOVE_OK", "--json", "--no-refresh"]).stdout)["results"]
        self.assertEqual(len(res), 1)
        self.assertIn(uid, res[0]["ref"])

    def test_duplicate_uuid_different_content_rejected(self):
        uid = "abcdef01-0000-4000-8000-000000000008"
        p1 = self.codex_dir / "sessions" / f"rollout-{uid}.jsonl"
        p1.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": uid, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "FIRST_CONTENT"}})
        )
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)
        before = self.idx_db.read_bytes()
        (self.codex_dir / "archived_sessions").mkdir(exist_ok=True)
        p2 = self.codex_dir / "archived_sessions" / f"rollout-{uid}.jsonl"
        p2.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": uid, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "DIFFERENT_CONTENT"}})
        )
        r_dup = self.run_cli(["index", "--quiet"])
        self.assertNotEqual(r_dup.returncode, 0)
        self.assertIn("Duplicate session identifier", r_dup.stderr)
        p2.unlink()
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)
        # Ensure original content remained intact
        self.assertIn("FIRST_CONTENT", self.run_cli(["recall", "FIRST_CONTENT", "--no-refresh"]).stdout)
        self.assertNotIn("DIFFERENT_CONTENT", self.run_cli(["recall", "DIFFERENT_CONTENT", "--no-refresh"]).stdout)
        self.assertTrue(len(before) > 0)

    def test_temporary_missing_source_root_preserved_on_incremental(self):
        uid = "abcdef01-0000-4000-8000-000000000009"
        p = self.codex_dir / "sessions" / f"rollout-{uid}.jsonl"
        p.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": uid, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "MISSINGROOT_CODEX"}})
        )
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)
        # Temporarily move CODEX_DIR away
        parked = self.root / "parked_codex"
        self.codex_dir.rename(parked)
        try:
            r_inc = self.run_cli(["index", "--quiet"])
            self.assertEqual(r_inc.returncode, 0, r_inc.stderr)
            self.assertIn("MISSINGROOT_CODEX", self.run_cli(["recall", "MISSINGROOT_CODEX", "--no-refresh"]).stdout)
            # Explicit --rebuild reflects currently mounted roots
            r_reb = self.run_cli(["index", "--rebuild", "--quiet"])
            self.assertEqual(r_reb.returncode, 0, r_reb.stderr)
            self.assertNotIn("MISSINGROOT_CODEX", self.run_cli(["recall", "MISSINGROOT_CODEX", "--no-refresh"]).stdout)
        finally:
            parked.rename(self.codex_dir)
        # Restoring CODEX_DIR recovers everything incrementally
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)
        self.assertIn("MISSINGROOT_CODEX", self.run_cli(["recall", "MISSINGROOT_CODEX", "--no-refresh"]).stdout)

    def test_legacy_bare_ambiguous_and_unique_refs(self):
        # Simulate v2.5.2 DB with:
        # 1) ambiguous bare ref `codex:deadbeef` shared by parent and child fork (child gets new UUID in v2.6)
        # 2) unique bare ref `codex:cafebabe` matching uniquely in v2.6
        parent_uid = "deadbeef-0000-4000-8000-000000000001"
        child_uid = "11223344-0000-4000-8000-000000000002"
        uniq_uid = "cafebabe-0000-4000-8000-000000000003"
        p_parent = self.codex_dir / "sessions" / f"rollout-{parent_uid}.jsonl"
        p_child = self.codex_dir / "sessions" / f"rollout-{child_uid}.jsonl"
        p_uniq = self.codex_dir / "sessions" / f"rollout-{uniq_uid}.jsonl"
        p_parent.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": parent_uid, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "PARENT_ONLY_TEXT"}})
        )
        p_child.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": child_uid, "session_id": parent_uid, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "CHILD_ONLY_TEXT"}})
        )
        p_uniq.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": uniq_uid, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "UNIQUE_BARE_TEXT"}})
        )
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)
        # Rewrite index DB to mimic v2.5.2 schema=2 where parent & child shared bare `codex:deadbeef`
        with sqlite3.connect(self.idx_db) as db:
            db.execute("DROP INDEX idx_docs_ref")
            db.execute("DROP TABLE legacy_chunks")
            db.execute("UPDATE schema_meta SET value='2' WHERE key='schema_version'")
            db.execute("UPDATE docs SET ref='codex:deadbeef' WHERE source_key LIKE ?", (f"%{parent_uid}.jsonl",))
            db.execute("UPDATE docs SET ref='codex:deadbeef' WHERE source_key LIKE ?", (f"%{child_uid}.jsonl",))
            db.execute("UPDATE docs SET ref='codex:cafebabe' WHERE source_key LIKE ?", (f"%{uniq_uid}.jsonl",))
        # Migrate from v2 -> v3
        r_mig = self.run_cli(["index", "--quiet"])
        self.assertEqual(r_mig.returncode, 0, r_mig.stderr)
        # Ambiguous bare ref MUST be rejected (rc=3), never silently open parent!
        r_amb = self.run_cli(["show", "codex:deadbeef"])
        self.assertEqual(r_amb.returncode, 3, r_amb.stdout + r_amb.stderr)
        self.assertNotIn("PARENT_ONLY_TEXT", r_amb.stdout)
        # Unique bare ref MUST open the exact matching session
        r_ok = self.run_cli(["show", "codex:cafebabe"])
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertIn("UNIQUE_BARE_TEXT", r_ok.stdout)

    def test_v261_isolation_dedup_if_match_and_archived_parity(self):
        # 1. Repeated identical message across different projects in Codex is not deduplicated away
        uid = "abcdef01-0000-4000-8000-000000000010"
        p = self.codex_dir / "sessions" / f"rollout-{uid}.jsonl"
        rows = [
            {"type": "session_meta", "payload": {"id": uid, "cwd": str(self.repo_alpha)}},
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "REPEATED_TOKEN"}},
            {"type": "turn_context", "payload": {"cwd": str(self.repo_beta)}},
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "REPEATED_TOKEN"}},
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "BETA_SECOND"}},
        ]
        p.write_text("\n".join(json.dumps(r) for r in rows))
        # 2. Antigravity project reassignment isolates earlier alpha messages from beta
        ag = next(self.ag_dir.rglob("logs")) / "transcript.jsonl"
        ag_rows = [
            {"type": "SYSTEM_MESSAGE", "content": "[AgentVault] Project `alpha` active"},
            {"type": "USER_INPUT", "content": "AG_ALPHA_ONLY"},
            {"type": "SYSTEM_MESSAGE", "content": "[AgentVault] Project `beta` active"},
            {"type": "USER_INPUT", "content": "AG_BETA_ONLY"},
        ]
        ag.write_text("\n".join(json.dumps(r) for r in ag_rows))
        # 3. Wiki with long frontmatter (>2048 bytes) still enforces project: beta
        long_page = self.vault / "wiki/systems/alpha-long-fm.md"
        long_page.write_text("---\nproject: beta\nsummary: " + "x" * 2200 + "\n---\n# LONG_FM_BETA_ONLY\n")
        # 4. Wiki with mixed-case status: Archived hidden consistently by query and recall
        arch_page = self.vault / "wiki/systems/mixed-arch.md"
        arch_page.write_text("---\nproject: alpha\nstatus: Archived\n---\n# MIXED_ARCHIVED_TOKEN\n")
        # 5. Prefix project handoff (app-v2 must never leak to app)
        (self.vault / "projects/app").mkdir(exist_ok=True)
        (self.vault / "projects/app-v2").mkdir(exist_ok=True)
        (self.vault / "handoffs/2026-12-01-1200-app-v2-codex-abcdef.md").write_text("APPV2_SECRET_HANDOFF\n")
        # 6. Wiki page for live doc:<id> re-scope check
        live_page = self.vault / "wiki/systems/alpha-rescope.md"
        live_page.write_text("---\nproject: alpha\n---\n# RESCOPE_OLD_BODY\n")

        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)

        # Check 1: Codex repeated message appears in both alpha and beta
        rep = json.loads(self.run_cli(["recall", "REPEATED_TOKEN", "--json", "--no-refresh"]).stdout)["results"]
        self.assertEqual({x["project"] for x in rep}, {"alpha", "beta"})

        # Check 2: Antigravity reassignment isolation
        self.assertEqual(json.loads(self.run_cli(["recall", "AG_ALPHA_ONLY", "--project", "beta", "--strict-project", "--json", "--no-refresh"]).stdout)["total"], 0)
        self.assertEqual(json.loads(self.run_cli(["recall", "AG_ALPHA_ONLY", "--project", "alpha", "--strict-project", "--json", "--no-refresh"]).stdout)["total"], 1)
        self.assertEqual(json.loads(self.run_cli(["recall", "AG_BETA_ONLY", "--project", "alpha", "--strict-project", "--json", "--no-refresh"]).stdout)["total"], 0)
        self.assertEqual(json.loads(self.run_cli(["recall", "AG_BETA_ONLY", "--project", "beta", "--strict-project", "--json", "--no-refresh"]).stdout)["total"], 1)

        # Check 3: Long frontmatter isolation in show and query
        self.assertNotEqual(self.run_cli(["show", "wiki/systems/alpha-long-fm", "--project", "alpha"]).returncode, 0)
        self.assertEqual(self.run_cli(["show", "wiki/systems/alpha-long-fm", "--project", "beta"]).returncode, 0)
        self.assertNotIn("LONG_FM_BETA_ONLY", self.run_cli(["query", "LONG_FM_BETA_ONLY", "--project", "alpha"]).stdout)
        self.assertIn("LONG_FM_BETA_ONLY", self.run_cli(["query", "LONG_FM_BETA_ONLY", "--project", "beta"]).stdout)

        # Check 4: Case-insensitive status: Archived parity across query, recall, show
        self.assertEqual(json.loads(self.run_cli(["recall", "MIXED_ARCHIVED_TOKEN", "--json", "--no-refresh"]).stdout)["total"], 0)
        self.assertNotIn("MIXED_ARCHIVED_TOKEN", self.run_cli(["query", "MIXED_ARCHIVED_TOKEN", "--zone", "wiki"]).stdout)
        self.assertIn("MIXED_ARCHIVED_TOKEN", self.run_cli(["query", "MIXED_ARCHIVED_TOKEN", "--zone", "wiki", "--include-archived"]).stdout)
        self.assertIn("ARCHIVED", self.run_cli(["show", "wiki/systems/mixed-arch"]).stdout)

        # Check 5: Prefix project handoff isolation
        r_ho_app = self.run_cli(["show", "handoff/abcdef", "--project", "app"])
        self.assertNotEqual(r_ho_app.returncode, 0)
        self.assertNotIn("APPV2_SECRET_HANDOFF", r_ho_app.stdout)
        r_ho_v2 = self.run_cli(["show", "handoff/abcdef", "--project", "app-v2"])
        self.assertEqual(r_ho_v2.returncode, 0)
        self.assertIn("APPV2_SECRET_HANDOFF", r_ho_v2.stdout)

        # Check 6: doc:<id> checks live disk scope (never serves stale cached alpha body after moving to beta)
        with sqlite3.connect(self.idx_db) as db:
            docid = db.execute("SELECT id FROM docs WHERE ref LIKE '%alpha-rescope.md'").fetchone()[0]
        live_page.write_text("---\nproject: beta\n---\n# RESCOPE_NEW_BODY\n")
        r_doc_a = self.run_cli(["show", f"doc:{docid}", "--project", "alpha"])
        self.assertNotEqual(r_doc_a.returncode, 0)
        self.assertNotIn("RESCOPE_OLD_BODY", r_doc_a.stdout)
        r_doc_b = self.run_cli(["show", f"doc:{docid}", "--project", "beta"])
        self.assertEqual(r_doc_b.returncode, 0)
        self.assertIn("RESCOPE_NEW_BODY", r_doc_b.stdout)

        # Check 7: --if-match "" must fail with revision conflict (rc=4)
        r_empty_match = self.run_cli(["now", "set", "--project", "alpha", "--agent", "test", "--if-match", ""], stdin_text="should fail")
        self.assertEqual(r_empty_match.returncode, 4)

        # Check 8: --exclude-session "#foo" must not hide vault documents
        r_exc = json.loads(self.run_cli(["recall", "RESCOPE_OLD_BODY", "--exclude-session", "#foo", "--json", "--no-refresh"]).stdout)
        self.assertGreaterEqual(r_exc["total"], 1)

    def test_v262_auto_exclude_active_session_also_and_hint(self):
        # 1. Active session auto-excluded via CODEX_THREAD_ID / ANTIGRAVITY_CONVERSATION_ID unless --include-current
        uid_cur = "abcdef01-0000-4000-8000-000000000021"
        uid_old = "abcdef01-0000-4000-8000-000000000022"
        (self.codex_dir / "sessions" / f"rollout-{uid_cur}.jsonl").write_text(
            json.dumps({"type": "session_meta", "payload": {"id": uid_cur, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "SELF_ECHO_CURRENT_ONLY SHARED_MULTI_ALPHA"}})
        )
        (self.codex_dir / "sessions" / f"rollout-{uid_old}.jsonl").write_text(
            json.dumps({"type": "session_meta", "payload": {"id": uid_old, "cwd": str(self.repo_alpha)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "PAST_SESSION_ONLY SHARED_MULTI_ALPHA"}})
        )
        (self.codex_dir / "sessions" / "rollout-abcdef01-0000-4000-8000-000000000023.jsonl").write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "abcdef01-0000-4000-8000-000000000023", "cwd": str(self.repo_beta)}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "BETA_ONLY_OUTSIDE_HINT_TOKEN"}})
        )
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)

        env_cur = {"CODEX_THREAD_ID": uid_cur}
        r_auto = json.loads(self.run_cli(["recall", "SELF_ECHO_CURRENT_ONLY", "--json", "--no-refresh"], env_extra=env_cur).stdout)
        self.assertEqual(r_auto["total"], 0)
        self.assertIn(uid_cur, r_auto.get("excluded_sessions", []))

        r_inc = json.loads(self.run_cli(["recall", "SELF_ECHO_CURRENT_ONLY", "--include-current", "--json", "--no-refresh"], env_extra=env_cur).stdout)
        self.assertEqual(r_inc["total"], 1)
        self.assertIn(uid_cur, r_inc["results"][0]["ref"])

        # 2. Multi-query --also merges & deduplicates in one bounded call
        r_also = json.loads(
            self.run_cli(["recall", "PAST_SESSION_ONLY", "--also", "SHARED_MULTI_ALPHA", "--project", "alpha", "--json", "--no-refresh"], env_extra=env_cur).stdout
        )
        refs = [x["ref"] for x in r_also["results"]]
        self.assertEqual(len(refs), len(set(refs)))
        self.assertEqual(len(refs), 1)
        self.assertIn(uid_old, refs[0])

        # 3. Zero-leak out-of-scope count hint when --project yields 0 hits (never leaks content)
        r_hint_json = json.loads(self.run_cli(["recall", "BETA_ONLY_OUTSIDE_HINT_TOKEN", "--project", "alpha", "--json", "--no-refresh"]).stdout)
        self.assertEqual(r_hint_json["total"], 0)
        self.assertEqual(r_hint_json["results"], [])
        self.assertEqual(r_hint_json.get("other_project_matches"), 1)
        r_hint_txt = self.run_cli(["recall", "BETA_ONLY_OUTSIDE_HINT_TOKEN", "--project", "alpha", "--no-refresh"]).stdout
        self.assertIn("1 match(es) exist in unassigned/other projects", r_hint_txt)
        self.assertNotIn("BETA_ONLY_OUTSIDE_HINT_TOKEN", r_hint_txt)
        r_strict = json.loads(self.run_cli(["recall", "BETA_ONLY_OUTSIDE_HINT_TOKEN", "--project", "alpha", "--strict-project", "--json", "--no-refresh"]).stdout)
        self.assertNotIn("other_project_matches", r_strict)

    def test_v262_brief_stale_now_older_handoff_and_adr_cap(self):
        from test_agentvault import git_run
        # Set NOW.md updated_at to an old date before HEAD commit
        now_path = self.vault / "projects/alpha/NOW.md"
        now_path.write_text("---\ntype: now\nproject: alpha\nstatus: active\nupdated_at: 2020-01-01\n---\n# Current Focus\n- Old focus.\n")
        git_run(self.repo_alpha, "commit", "--allow-empty", "-m", "newer commit after NOW")
        # Create an even older handoff (2019-12-31) to verify older-than-NOW snippet suppression
        (self.vault / "handoffs/2019-12-31-1000-alpha-codex-112233.md").write_text(
            "---\ntype: handoff\nproject: alpha\nagent: codex\ncreated_at: 2019-12-31T10:00:00Z\n---\n# Old Handoff\nSTALE_HANDOFF_SNIPPET_CANARY\n"
        )
        # Create 12 active ADRs to verify default 10-ADR cap
        dec_dir = self.vault / "projects/alpha/decisions"
        dec_dir.mkdir(exist_ok=True)
        for i in range(1, 13):
            (dec_dir / f"ADR-{i:03d}-decision-{i}.md").write_text(
                f"---\ntype: adr\nid: ADR-{i:03d}\nproject: alpha\nstatus: accepted\n---\n# ADR-{i:03d}: Decision Number {i}\n"
            )
        br = self.run_cli(["brief", "alpha"]).stdout
        self.assertIn("[STALE:", br)
        self.assertIn("older than NOW", br)
        self.assertNotIn("STALE_HANDOFF_SNIPPET_CANARY", br)
        self.assertIn("omitted 2 middle active ADRs", br)
        self.assertIn("ADR-001", br)
        self.assertIn("ADR-012", br)
        # --all-decisions still shows all 12
        br_all = self.run_cli(["brief", "alpha", "--all-decisions"]).stdout
        self.assertIn("ADR-005", br_all)

    def test_v262_root_session_excl_body_flag_same_day_stale_t3_fallback_and_hook_ignore(self):
        import datetime as dt_mod
        import os
        import subprocess
        from test_agentvault import git_run

        # 1. ANTIGRAVITY_ROOT_CONVERSATION_ID auto-excluded when subagent runs recall
        ag_file = next(self.ag_dir.rglob("logs")) / "transcript.jsonl"
        ag_uid = ag_file.parents[2].name
        ag_file.write_text(
            json.dumps({"type": "SYSTEM_MESSAGE", "content": "[AgentVault] Project `alpha` active"}) + "\n"
            + json.dumps({"type": "USER_INPUT", "content": "ROOT_PARENT_ONLY_CANARY"}) + "\n"
        )
        self.assertEqual(self.run_cli(["index", "--quiet"]).returncode, 0)
        r_root_excl = json.loads(
            self.run_cli(
                ["recall", "ROOT_PARENT_ONLY_CANARY", "--json", "--no-refresh"],
                env_extra={"ANTIGRAVITY_CONVERSATION_ID": "child-conv-0000-0000", "ANTIGRAVITY_ROOT_CONVERSATION_ID": ag_uid},
            ).stdout
        )
        self.assertEqual(r_root_excl["total"], 0)
        self.assertIn(ag_uid, r_root_excl.get("excluded_sessions", []))

        # 2. --body / --text inline body support on now set & handoff (plus secret rejection)
        r_now_body = self.run_cli(["now", "set", "--project", "alpha", "--agent", "test", "--body", "- Inline focus check."])
        self.assertEqual(r_now_body.returncode, 0, r_now_body.stderr)
        self.assertIn("Inline focus check.", (self.vault / "projects/alpha/NOW.md").read_text())
        r_ho_text = self.run_cli(["handoff", "--project", "alpha", "--agent", "test", "--title", "Inline Handoff", "--text", "- Inline handoff body."])
        self.assertEqual(r_ho_text.returncode, 0, r_ho_text.stderr)
        self.assertIn("Inline handoff body.", (self.vault / "handoffs" / r_ho_text.stdout.strip().split("/")[-1]).read_text())
        r_sec = self.run_cli(["now", "set", "--project", "alpha", "--agent", "test", "--body", "sk-FAKEINLINE1234567890abcdefghij"])
        self.assertNotEqual(r_sec.returncode, 0)

        # 3. Same-day [STALE] detection when a git commit occurs after NOW.md's mtime on the same day
        now_path = self.vault / "projects/alpha/NOW.md"
        today_utc = dt_mod.datetime.now(dt_mod.timezone.utc)
        now_path.write_text(f"---\ntype: now\nproject: alpha\nstatus: active\nupdated_at: {today_utc.strftime('%Y-%m-%d')}\n---\n# Current Focus\n- Morning focus.\n")
        earlier = today_utc.timestamp() - 120
        os.utime(now_path, (earlier, earlier))
        git_run(self.repo_alpha, "commit", "--allow-empty", "-m", "same day commit after NOW")
        br_same = self.run_cli(["brief", "alpha"]).stdout
        self.assertIn("[STALE:", br_same)
        self.assertIn("newer commit(s) on HEAD", br_same)
        # Updating NOW.md after the commit clears [STALE] on the same day
        future = today_utc.timestamp() + 5
        os.utime(now_path, (future, future))
        self.assertNotIn("[STALE:", self.run_cli(["brief", "alpha"]).stdout)

        # 4. Read-only AGENTVAULT_T3_STATE_DB fallback rescues unassigned session into its project
        unassigned_uid = "deadbeef-1111-4000-8000-000000000099"
        (self.codex_dir / "sessions" / f"rollout-{unassigned_uid}.jsonl").write_text(
            json.dumps({"type": "session_meta", "payload": {"id": unassigned_uid}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "T3_RESCUED_SESSION_MARKER"}})
        )
        t3_db = self.root / "t3_state.sqlite"
        with sqlite3.connect(t3_db) as c:
            c.execute("CREATE TABLE projection_projects (project_id TEXT, workspace_root TEXT)")
            c.execute("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, project_id TEXT)")
            c.execute("CREATE TABLE orchestration_v2_projection_provider_threads (provider_session_id TEXT, thread_id TEXT, payload_json TEXT)")
            c.execute("INSERT INTO projection_projects VALUES ('p1', ?)", (str(self.repo_beta),))
            c.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t1', 'p1')")
            c.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, 't1', '{}')", (unassigned_uid,))
        self.assertEqual(self.run_cli(["index", "--quiet"], env_extra={"AGENTVAULT_T3_STATE_DB": str(t3_db)}).returncode, 0)
        res_t3 = json.loads(
            self.run_cli(["recall", "T3_RESCUED_SESSION_MARKER", "--project", "beta", "--strict-project", "--json", "--no-refresh"]).stdout
        )["results"]
        self.assertEqual(len(res_t3), 1)
        self.assertEqual(res_t3[0]["project"], "beta")

        # 5. session-start-hook.py respects {"ignore": true} in .agents/memory.json
        from test_agentvault import HOOK_SCRIPT
        ignored_ws = self.root / "ignored-mirror"
        (ignored_ws / ".agents").mkdir(parents=True)
        (ignored_ws / ".agents/memory.json").write_text('{"ignore": true}\n')
        h_out = subprocess.run(
            ["python3", HOOK_SCRIPT],
            input=json.dumps({"cwd": str(ignored_ws)}),
            text=True,
            capture_output=True,
            env=self.env,
            check=True,
        ).stdout.strip()
        self.assertEqual(h_out, "{}")

        # 6. session-start-hook.py warns when a Git repo lacks a remote and clears once configured
        local_only = self.root / "local-only-proj"
        local_only.mkdir()
        subprocess.run(["git", "-C", str(local_only), "init", "-b", "main"], check=True, capture_output=True)
        h_no_rem = subprocess.run(
            ["python3", HOOK_SCRIPT],
            input=json.dumps({"cwd": str(local_only)}),
            text=True,
            capture_output=True,
            env=self.env,
            check=True,
        ).stdout
        self.assertIn("[Git] No remote configured for `local-only-proj`", h_no_rem)
        subprocess.run(
            ["git", "-C", str(local_only), "remote", "add", "origin", "https://github.com/example/local-only-proj.git"],
            check=True,
            capture_output=True,
        )
        h_with_rem = subprocess.run(
            ["python3", HOOK_SCRIPT],
            input=json.dumps({"cwd": str(local_only)}),
            text=True,
            capture_output=True,
            env=self.env,
            check=True,
        ).stdout
        self.assertNotIn("[Git] No remote configured", h_with_rem)
