#!/usr/bin/env python3
"""Grade memory_search hits for the private recall cases.

Imports search_fts5. Does not spawn memory_search.py and does not append
to AGENT_LEARNINGS.jsonl.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CASES = Path(__file__).resolve().parent / "cases"
RESULTS = Path(__file__).resolve().parent / "results"
TOP_K = 5


def load_search():
    path = ROOT / ".agent" / "memory" / "memory_search.py"
    spec = importlib.util.spec_from_file_location("memory_search", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.search_fts5


def read_expected(path: Path) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()
    return fields


def judge(hits: list[tuple[str, str]], expected: dict[str, str], top_k: int = TOP_K) -> dict:
    """Return a pass/fail record for one case.

    A case passes when the expected path is in the first rows, the current
    fact appears there, and any stale wording is absent. Stale wording that
    sits below the current fact and carries a superseded or retracted label
    still passes.
    """
    top = list(hits)[:top_k]
    paths = [filename for filename, _snippet in top]
    blob = "\n".join(snippet for _filename, snippet in top)
    fact = expected.get("fact", "")
    stale = expected.get("stale", "")
    path_ok = expected.get("path", "") in paths
    fact_at = blob.find(fact) if fact else -1
    fact_ok = fact_at != -1
    if not stale or stale not in blob:
        stale_ok = True
    else:
        stale_at = blob.find(stale)
        labeled = "[SUPERSEDED]" in blob or "[RETRACTED]" in blob
        stale_ok = fact_ok and stale_at > fact_at and labeled
    return {
        "pass": path_ok and fact_ok and stale_ok,
        "paths": paths,
        "path_ok": path_ok,
        "fact_ok": fact_ok,
        "stale_ok": stale_ok,
    }


def grade_case(search, case_dir: Path) -> dict:
    expected = read_expected(case_dir / "expected.md")
    query = (case_dir / "input.md").read_text(encoding="utf-8").strip()
    started = time.perf_counter()
    hits = search(query)
    latency_ms = int((time.perf_counter() - started) * 1000)
    verdict = judge(hits, expected)
    verdict.update(
        {
            "case": case_dir.name,
            "query": query,
            "held_out": expected.get("held_out", "no") == "yes",
            "latency_ms": latency_ms,
        }
    )
    return verdict


def main(argv: list[str]) -> int:
    search = load_search()
    RESULTS.mkdir(parents=True, exist_ok=True)
    rows = [grade_case(search, path) for path in sorted(CASES.iterdir()) if path.is_dir()]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = RESULTS / ("baseline.jsonl" if "--baseline" in argv else f"{stamp}.jsonl")
    with destination.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    passed = sum(1 for row in rows if row["pass"])
    print(f"{passed}/{len(rows)} passed -> {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
