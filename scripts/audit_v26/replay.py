"""Optional T3 read-only audit. Replay only search terms, never execute logged commands."""
import argparse
from collections import Counter
import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import statistics

PREFIX = "orchestration_v2_projection_"


def audit(store, start, end, cli, index):
    os.environ["AGENTVAULT_INDEX_DB"] = str(index)
    api = runpy.run_path(str(cli))
    parser = api["build_parser"]()
    database = sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True)
    database.execute("pragma query_only=ON")
    lengths = [row[0] for row in database.execute(f"""
        SELECT length(cast(json_extract(payload_json,'$.prompt') as blob))
        FROM {PREFIX}subagents WHERE started_at>=? AND started_at<?""", (start, end)) if row[0]]
    queries = []
    calls = Counter()
    seen = set()
    rows = database.execute(f"""
        SELECT json_extract(i.payload_json,'$.startedAt'), json_extract(i.payload_json,'$.input'),
               json_extract(p.payload_json,'$.nativeThreadRef.nativeId')
        FROM {PREFIX}turn_items i JOIN {PREFIX}provider_threads p USING(provider_thread_id)
        WHERE i.type='command_execution' AND i.updated_at>=? AND i.updated_at<?
          AND i.payload_json LIKE '%agentvault %'""", (start, end))
    for ts, command, native in rows:
        if not native or not command:
            continue
        # T3 can mirror a native child call on the parent with millisecond rounding.
        key = ((ts or "")[:19], command)
        if key in seen:
            continue
        seen.add(key)
        for match in re.finditer(r"(?<![\w-])agentvault\s+(brief|recall|query|show|verify|handoff|now|index|init-project|hygiene-report)\b", command):
            sub = match[1]
            tail = re.split("[;&|\n]", command[match.end():].lstrip())[0]
            if "--help" in tail:
                continue
            calls[sub] += 1
            if sub != "recall":
                continue
            try:
                parts = shlex.split(tail)
            except ValueError:
                # A quoted progress banner mentions "agentvault recall" without calling it.
                continue
            project = None
            words = []
            it = iter(parts)
            for part in it:
                if part == "--project":
                    project = next(it, None)
                elif part in ("--limit", "--source"):
                    next(it, None)
                elif not part.startswith(("--", "2>")):
                    words.append(part)
            if len(words) == 1 and not api["detect_secrets"](words[0]):
                queries.append((project, words[0]))
    database.close()
    results = Counter()
    for project, term in queries:
        args = ["recall", "--no-refresh", "--json"]
        if project:
            args += ["--project", project]
        ns = parser.parse_args(args + ["--", term])
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            code = ns.func(ns)
        if code:
            raise RuntimeError("Search replay failed")
        report = json.loads(out.getvalue())
        results[report["mode"] if report["total"] else "empty"] += 1
    return {"command_mentions": calls, "queries": len(queries), "unique": len(set(queries)), "results": results,
            "delegations": len(lengths), "mean_bytes": round(statistics.mean(lengths)) if lengths else 0,
            "median_bytes": statistics.median(lengths) if lengths else 0}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("index", type=Path)
    p.add_argument("--store", type=Path, default=Path.home()/".t3/userdata/statev2.sqlite")
    p.add_argument("--cli", type=Path, default=Path(__file__).resolve().parents[2]/"bin/agentvault")
    p.add_argument("--start", default="2026-12-06")
    p.add_argument("--end", default="2026-12-20")
    args = p.parse_args()
    print(json.dumps(audit(args.store, args.start, args.end, args.cli, args.index), indent=2))
