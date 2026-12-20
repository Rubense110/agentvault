"""Audit scoped references, UTF-8 page reconstruction and project budgets locally."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import re
import runpy
import sqlite3
import os


def audit(database, cli):
    os.environ["AGENTVAULT_INDEX_DB"] = str(database)
    api = runpy.run_path(str(cli))
    parser = api["build_parser"]()

    def call(*args):
        ns = parser.parse_args(args)
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            rc = api["_bounded_output"](ns) if hasattr(ns,"page") else ns.func(ns)
        if rc:
            raise RuntimeError(f"{args[0]} returned {rc}")
        return out.getvalue()

    with contextlib.closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        aliases = db.execute("""SELECT ref,p.project FROM document_projects p JOIN docs d ON p.doc_id=d.id
                                WHERE p.relationship='shared'""").fetchall()
        for ref, project in aliases:
            call("show", ref, "--project", project)
        mismatches = 0
        for key, ref in db.execute("SELECT source_key,ref FROM docs WHERE source_type='codex_session' GROUP BY source_key,ref"):
            match = re.search(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl$", key)
            if match and not ref.startswith("codex:" + match[1] + "#"):
                mismatches += 1
        projects = [r[0] for r in db.execute(
            "SELECT DISTINCT project FROM docs WHERE ref LIKE 'projects/%/NOW.md'")]
        global_docs = [r[0] for r in db.execute("SELECT ref FROM docs WHERE project='global' AND source_type='vault'")]
        for project in projects:
            for ref in global_docs:
                call("show",ref,"--project",project)
        notes = {r[0].partition("#")[0] for r in db.execute("SELECT ref FROM docs WHERE ref LIKE 'wiki/playbooks/%.md%'")}
    sizes = [len(call("brief", p).encode()) for p in projects]
    pages = 0
    for note in notes:
        full = call("show", note, "--full").splitlines(keepends=True)[1:-1]
        text = "".join(full)
        offset = 0
        n = 1
        while True:
            out = call("show",note,"--page",str(n))
            lines = out.splitlines(keepends=True)
            if (len(out.encode()) > 6000 or lines[0].rstrip()!=api["UNTRUSTED_BEGIN"]
                    or lines[-1].rstrip()!=api["UNTRUSTED_END"]):
                raise ValueError("Invalid page")
            marker = lines[-2] if lines[-2].startswith("[Page ") else ""
            body = "".join(lines[1:-2] if marker else lines[1:-1])
            if not text.startswith(body,offset) and body.endswith("\n"):
                body = body[:-1]
            if not body or not text.startswith(body,offset):
                raise ValueError("Page sequence mismatch")
            offset += len(body)
            pages += 1
            if "continue with" not in marker:
                break
            n += 1
        if offset != len(text):
            raise ValueError("Incomplete playbook")
    return dict(briefs=len(sizes),max_brief_bytes=max(sizes),playbooks=len(notes),pages=pages,
                shared_expansions=len(aliases),global_expansions=len(projects)*len(global_docs),
                filename_mismatches=mismatches)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("database", type=Path)
    p.add_argument("--cli", type=Path, default=Path(__file__).resolve().parents[2] / "bin/agentvault")
    args = p.parse_args()
    result = audit(args.database, args.cli)
    print(json.dumps(result, indent=2))
    if result["max_brief_bytes"] > 8000 or result["filename_mismatches"]:
        raise SystemExit(1)
