#!/usr/bin/env python3
"""Grade memory_search hits for the private recall cases.

Imports search_fts5. Does not spawn memory_search.py and does not append
to AGENT_LEARNINGS.jsonl.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
CASES = Path(__file__).resolve().parent / "cases"
RESULTS = Path(__file__).resolve().parent / "results"
TOP_K = 5


def load_search():
    """Load and return the repository memory search function."""
    path = ROOT / ".agent" / "memory" / "memory_search.py"
    spec = importlib.util.spec_from_file_location("memory_search", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.search_fts5


def parse_expected(text: str) -> dict[str, str]:
    """Parse colon-separated expected criteria from text."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()
    return fields


def load_expected(case_dir: Path) -> tuple[dict[str, str], str]:
    """Read expected.md once; return its criteria and the SHA-256 of those same bytes."""
    snapshot = (case_dir / "expected.md").read_bytes()
    return parse_expected(snapshot.decode("utf-8")), hashlib.sha256(snapshot).hexdigest()


def read_expected(path: Path) -> dict[str, str]:
    """Read and parse expected criteria from a UTF-8 file."""
    return parse_expected(path.read_bytes().decode("utf-8"))


def expected_digest(case_dir: Path) -> str:
    """SHA-256 of the case's expected.md bytes: the grading criterion a receipt used."""
    return load_expected(case_dir)[1]


HIGHLIGHT_MARKERS = (">>>", "<<<")  # memory_search's FTS snippet() match delimiters


def plain(snippet: str) -> str:
    """Drop search highlight markers so criteria match the underlying text."""
    for marker in HIGHLIGHT_MARKERS:
        snippet = snippet.replace(marker, "")
    return snippet


def judge(hits: list[tuple[str, str]], expected: dict[str, str], top_k: int = TOP_K) -> dict:
    """Return a pass/fail record for one case.

    A case passes when the expected path is in the first rows, the current
    fact appears there, and any stale wording is absent. Stale wording that
    sits below the current fact and carries a superseded or retracted label
    still passes.
    """
    top = list(hits)[:top_k]
    paths = [filename for filename, _snippet in top]
    fact = expected.get("fact", "")
    stale = expected.get("stale", "")
    path_ok = expected.get("path", "") in paths
    fact_ok = False
    stale_seen = False
    stale_ok = True
    for _, snippet in top:
        for line in plain(snippet).splitlines():
            fact_at = line.find(fact) if fact else -1
            stale_at = line.find(stale) if stale else -1
            if stale_at >= 0:
                stale_seen = True
                labeled = line.startswith(("[SUPERSEDED] ", "[RETRACTED] "))
                follows_fact = fact_ok or 0 <= fact_at < stale_at
                stale_ok = stale_ok and labeled and follows_fact
            fact_ok = fact_ok or fact_at >= 0
    return {
        "pass": path_ok and fact_ok and stale_ok,
        "paths": paths,
        "path_ok": path_ok,
        "fact_ok": fact_ok,
        "stale_seen": stale_seen,
        "stale_ok": stale_ok,
    }


def grade_case(search, case_dir: Path) -> dict:
    """Search one case and return its verdict, criteria digest, and latency."""
    expected, digest = load_expected(case_dir)
    query = (case_dir / "input.md").read_text(encoding="utf-8").strip()
    started = time.perf_counter()
    hits = search(query)
    latency_ms = int((time.perf_counter() - started) * 1000)
    verdict = judge(hits, expected)
    verdict.update(
        {
            "case": case_dir.name,
            "expected_sha256": digest,
            "query": query,
            "held_out": expected.get("held_out", "no") == "yes",
            "stale_defined": bool(expected.get("stale")),
            "latency_ms": latency_ms,
        }
    )
    return verdict


def summarize(rows: list[dict]) -> str:
    """One-line reading: tuned and held-out pass, stale metrics, median latency."""
    def tally(held: bool) -> str:
        """Format passed and total counts for the selected case group."""
        group = [r for r in rows if r.get("held_out") is held]
        return f"{sum(1 for r in group if r['pass'])}/{len(group)}"

    stale_rows = [r for r in rows if r.get("stale_defined")]
    stale_bad = sum(1 for r in stale_rows if r["stale_seen"] and not r["stale_ok"])
    stale = f"{stale_bad}/{len(stale_rows)}"
    present = f"{sum(1 for r in stale_rows if r['stale_seen'])}/{len(stale_rows)}"
    rate = f"{stale_bad / len(stale_rows):.2f}" if stale_rows else "n/a"
    latencies = sorted(r["latency_ms"] for r in rows)
    median = f"{statistics.median(latencies):g}" if latencies else "n/a"
    return (
        f"tuned pass {tally(False)}, held-out pass {tally(True)}, "
        f"invalid stale rate {rate} ({stale}), stale presence {present}, "
        f"median latency {median} ms"
    )


def utilization_rows(search, case_dirs: list[Path]) -> list[dict]:
    """Score tuned cases with no snippet and with only the first hit.

    The off arm has no retrieved text, so a required fact cannot pass.
    The top1 arm passes only when that single hit satisfies the same judge.
    """
    rows = []
    for case_dir in case_dirs:
        expected, digest = load_expected(case_dir)
        query = (case_dir / "input.md").read_text(encoding="utf-8").strip()
        started = time.perf_counter()
        hits = list(search(query))
        latency_ms = int((time.perf_counter() - started) * 1000)
        top_path = hits[0][0] if hits else ""
        stale = expected.get("stale", "")
        stale_hit = bool(stale) and bool(hits) and stale in plain(hits[0][1])
        arms = (("off", []), ("top1", hits[:1]))
        for arm, arm_hits in arms:
            verdict = judge(arm_hits, expected)
            rows.append({
                "case_id": case_dir.name,
                "expected_sha256": digest,
                "arm": arm,
                "passed": verdict["pass"],
                "latency_ms": latency_ms,
                "top_path": top_path,
                "stale_hit": stale_hit,
            })
    return rows


def publish_receipt(rows: list[dict], name: str, stem: str, replaceable: bool = True) -> Path | None:
    """Publish a complete receipt under `name`, or `stem-N.jsonl` when taken.

    A hard link claims the name atomically, even when two graders finish in the
    same second. Returns None when `replaceable` is False and `name` exists.
    """
    with TemporaryDirectory(dir=RESULTS) as scratch:
        staged = Path(scratch) / "receipt"
        with staged.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        destination = RESULTS / name
        suffix = 0
        while True:
            try:
                os.link(staged, destination)
                return destination
            except FileExistsError:
                if not replaceable:
                    return None
                suffix += 1
                destination = RESULTS / f"{stem}-{suffix}.jsonl"


def main(argv: list[str]) -> int:
    """Run the requested grading mode and return its exit status."""
    search = load_search()
    RESULTS.mkdir(parents=True, exist_ok=True)
    if "--utilization" in argv:
        chosen = [
            path for path in sorted(CASES.iterdir())
            if path.is_dir() and path.name[:3] in {"001", "002", "003"}
        ]
        rows = utilization_rows(search, chosen)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        stem = f"utilization-{stamp}"
        destination = publish_receipt(rows, f"{stem}.jsonl", stem)
        off = sum(1 for row in rows if row["arm"] == "off" and row["passed"])
        top = sum(1 for row in rows if row["arm"] == "top1" and row["passed"])
        print(f"utilization off {off}/{len(chosen)} top1 {top}/{len(chosen)} -> {destination}")
        return 0
    rows = [grade_case(search, path) for path in sorted(CASES.iterdir()) if path.is_dir()]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    baseline = "--baseline" in argv
    destination = publish_receipt(
        rows, "baseline.jsonl" if baseline else f"{stamp}.jsonl", stamp, replaceable=not baseline
    )
    if destination is None:
        print(f"baseline already exists: {RESULTS / 'baseline.jsonl'}", file=sys.stderr)
        return 1
    passed = sum(1 for row in rows if row["pass"])
    print(f"{passed}/{len(rows)} passed -> {destination}")
    print(summarize(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
