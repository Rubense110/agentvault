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
