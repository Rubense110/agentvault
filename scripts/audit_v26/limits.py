"""Measure isolated real-corpus extraction caps. Only derived temporary indexes are written."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from benchmark_resources import run_measured


def compare(cli):
    rows = []
    with tempfile.TemporaryDirectory(prefix="av-limits-") as work:
        for cap in (64,128,256):
            db = Path(work)/str(cap)/"episodic.db"
            env = dict(os.environ, AGENTVAULT_INDEX_DB=str(db), AGENTVAULT_LOCKS_DIR=work,
                       AGENTVAULT_INDEX_MAX_SESSION_CHUNKS=str(cap))
            full = run_measured([cli,"index","--rebuild","--quiet"],env)
            inc = run_measured([cli,"index","--quiet"],env)
            read = run_measured([cli,"index","--stats","--json"],env)
            if any(s["rc"] for s in (full,inc,read)):
                raise RuntimeError("Index measurement failed")
            stats = json.loads(read["stdout"])
            rows.append(dict(cap=cap,full_ms=full["elapsed_ms"],incremental_ms=inc["elapsed_ms"],
                             peak_rss_kb=full["peak_rss_kb"],db_bytes=stats["db_bytes"],
                             docs=stats["total_docs"],omitted=stats["omitted_chunks_total"]))
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cli", type=Path, default=Path(__file__).resolve().parents[2] / "bin/agentvault")
    print(json.dumps(compare(p.parse_args().cli), indent=2))
