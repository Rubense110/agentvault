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
