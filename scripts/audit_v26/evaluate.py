"""Read-only reference round trips and known-target ranking. Emit aggregates only."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import statistics
import time


TARGET = re.compile(r"/decisions/(ADR-\d+)|EXPERIMENTS.md#(EXP-\d+)$|^handoffs/.*-([0-9a-f]{6})\.md$|^git:.*@([0-9a-f]+)$")


def evaluate(cli, database, baseline=None):
    os.environ["AGENTVAULT_INDEX_DB"] = str(database)
    api = runpy.run_path(str(cli))
    parser = api["build_parser"]()

    def call(*args):
        ns = parser.parse_args(args)
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            rc = ns.func(ns)
        return rc, out.getvalue()

    conn = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    stats = dict(documents=0, wrong_identity=0, missing_body=0, blocked=0,
                 targets=0, top1=0, top5=0, duplicates=0)
    expected = set()
    if baseline:
        with contextlib.closing(sqlite3.connect(baseline.resolve().as_uri() + "?mode=ro", uri=True)) as old:
            expected = {(project, ref) for project, ref in old.execute("SELECT project,ref FROM docs")
                        if TARGET.search(ref)}
        stats.update(baseline_targets=len(expected), baseline_top1=0, baseline_top5=0)
    timings = []
    stats["duplicates"] = conn.execute(
        "SELECT count(*)-count(DISTINCT ref) FROM docs").fetchone()[0]
    for num, kind, project, ref, body in conn.execute(
            "SELECT id,source_type,project,ref,body FROM docs"):
        stats["documents"] += 1
        args = ["show", ref, "--project", project]
        rc, output = call(*args)
        if rc:
            stats["blocked"] += 1
        elif kind != "vault" and f"| doc:{num} |" not in output:
            stats["wrong_identity"] += 1
        if not rc and body.strip() not in output:
            stats["missing_body"] += 1
        match = TARGET.search(ref)
        if not match:
            continue
        key = next(x for x in match.groups() if x)
        t = time.monotonic()
        rc, out = call("recall", key, "--project", project, "--json", "--no-refresh")
        timings.append((time.monotonic() - t) * 1000)
        if rc:
            raise RuntimeError("Recall failed")
        refs = [row["ref"] for row in json.loads(out)["results"]]
        if (project, ref) in expected:
            stats["baseline_top1"] += ref in refs[:1]
            stats["baseline_top5"] += ref in refs[:5]
        stats["targets"] += 1
        stats["top1"] += ref in refs[:1]
        stats["top5"] += ref in refs[:5]
    conn.close()
    if timings:
        stats["median_ms"] = round(statistics.median(timings), 2)
        stats["p95_ms"] = round(sorted(timings)[int(.95 * len(timings))], 2)
    return stats


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("database", type=Path)
    p.add_argument("--cli", type=Path, default=Path(__file__).resolve().parents[2] / "bin/agentvault")
    p.add_argument("--baseline", type=Path)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    result = evaluate(args.cli, args.database, args.baseline)
    print(json.dumps(result, indent=2))
    if args.check and (not result["targets"] or result["targets"] != result["top5"]
                       or (args.baseline and (not result["baseline_targets"] or result["baseline_top5"] != result["baseline_targets"]))
                       or any(result[k] for k in ("duplicates", "wrong_identity", "missing_body", "blocked"))):
        raise SystemExit(1)
