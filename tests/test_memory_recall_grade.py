"""Binary checks for the private memory-recall grader."""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest


def _grade():
    """Load the recall grading module for testing."""
    path = Path(__file__).resolve().parents[1] / "evals" / "memory-recall" / "grade.py"
    spec = importlib.util.spec_from_file_location("memory_recall_grade", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_pass_when_path_and_fact_are_in_the_top_rows():
    """Verify pass when path and fact are in the top rows."""
    grade = _grade()
    verdict = grade.judge(
        [("semantic/DECISIONS.md", "live_cycle refuses with launcher-output-bound-unsupported")],
        {
            "path": "semantic/DECISIONS.md",
            "fact": "launcher-output-bound-unsupported",
            "stale": "already launches Cline",
        },
    )
    assert verdict["pass"] is True
    assert verdict["stale_ok"] is True


def test_fail_when_stale_wording_outranks_the_current_fact():
    """Verify fail when stale wording outranks the current fact."""
    grade = _grade()
    verdict = grade.judge(
        [("semantic/DECISIONS.md", "already launches Cline. later launcher-output-bound-unsupported")],
        {
            "path": "semantic/DECISIONS.md",
            "fact": "launcher-output-bound-unsupported",
            "stale": "already launches Cline",
        },
    )
    assert verdict["pass"] is False


def test_labeled_superseded_row_below_the_fact_passes():
    """Verify labeled superseded row below the fact passes."""
    grade = _grade()
    blob_hits = [
        (
            "semantic/LESSONS.md",
            "[ACCEPTED] launcher-output-bound-unsupported\n[SUPERSEDED] already launches Cline",
        )
    ]
    verdict = grade.judge(
        blob_hits,
        {
            "path": "semantic/LESSONS.md",
            "fact": "launcher-output-bound-unsupported",
            "stale": "already launches Cline",
        },
    )
    assert verdict["pass"] is True


def test_utilization_off_cannot_carry_a_required_fact():
    """Verify utilization off cannot carry a required fact."""
    grade = _grade()
    rows = grade.utilization_rows(
        lambda _query: [("semantic/DECISIONS.md", "launcher-output-bound-unsupported")],
        [],
    )
    assert rows == []


def test_utilization_top1_uses_only_the_first_hit(tmp_path):
    """Verify utilization top1 uses only the first hit."""
    grade = _grade()
    case = tmp_path / "001-sample"
    case.mkdir()
    (case / "input.md").write_text("launcher-output-bound-unsupported\n", encoding="utf-8")
    (case / "expected.md").write_text(
        "path: semantic/DECISIONS.md\n"
        "fact: launcher-output-bound-unsupported\n"
        "stale: already launches Cline\n"
        "held_out: no\n",
        encoding="utf-8",
    )

    def search(_query):
        """Return controlled search hits for the utilization test."""
        return [
            ("semantic/DECISIONS.md", "already launches Cline"),
            ("semantic/DECISIONS.md", "launcher-output-bound-unsupported"),
        ]

    rows = grade.utilization_rows(search, [case])
    by_arm = {row["arm"]: row for row in rows}
    assert by_arm["off"]["passed"] is False
    assert by_arm["top1"]["passed"] is False
    assert by_arm["top1"]["stale_hit"] is True


def test_missing_path_fails():
    """Verify missing path fails."""
    grade = _grade()
    verdict = grade.judge(
        [("episodic/AGENT_LEARNINGS.jsonl", "launcher-output-bound-unsupported")],
        {"path": "semantic/DECISIONS.md", "fact": "launcher-output-bound-unsupported", "stale": ""},
    )
    assert verdict["pass"] is False
    assert verdict["path_ok"] is False


def test_each_stale_line_needs_its_own_label() -> None:
    """A labeled occurrence cannot excuse a later unlabeled occurrence."""
    grade = _grade()
    expected = {"path": "a", "fact": "current", "stale": "old"}
    hits = [("a", "current"), ("b", "[RETRACTED] old")]
    assert grade.judge(hits, expected)["pass"]
    for extra in ("[ACCEPTED] old", "unrelated [SUPERSEDED] old"):
        verdict = grade.judge([*hits, ("b", extra)], expected)
        assert verdict["stale_seen"]
        assert not verdict["stale_ok"]
        assert not verdict["pass"]
    assert not grade.judge(hits[:1], expected)["stale_seen"]


def test_repeated_runs_preserve_receipts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Same-second runs retain both records and refuse baseline replacement."""
    grade = _grade()
    cases = tmp_path / "cases"
    case = cases / "fixture"
    case.mkdir(parents=True)
    (case / "expected.md").write_text("path: a\nfact: current\nstale: old\n")
    (case / "input.md").write_text("query")
    results = tmp_path / "results"
    monkeypatch.setattr(grade, "CASES", cases)
    monkeypatch.setattr(grade, "RESULTS", results)
    clock = Mock()
    clock.now.return_value = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(grade, "datetime", clock)
    hits = [("a", "old")]
    monkeypatch.setattr(grade, "load_search", lambda: lambda query: hits)

    assert grade.main(["--baseline"]) == 0
    baseline = results / "baseline.jsonl"
    original = baseline.read_bytes()
    assert grade.main([]) == 0
    hits[:] = [("a", "current")]
    assert grade.main(["--baseline"]) == 1
    assert baseline.read_bytes() == original
    assert grade.main([]) == 0
    records = [json.loads(path.read_text()) for path in results.glob("2*.jsonl")]
    assert sorted((row["pass"], row["stale_seen"]) for row in records) == [
        (False, True),
        (True, False),
    ]


def test_summary_reports_tuned_held_out_staleness_and_median_latency():
    """Verify summary reports tuned held out staleness and median latency."""
    grade = _grade()
    rows = [
        {"pass": True, "held_out": False, "stale_defined": True, "stale_seen": False, "stale_ok": True, "latency_ms": 10},
        {"pass": False, "held_out": False, "stale_defined": True, "stale_seen": True, "stale_ok": False, "latency_ms": 30},
        {"pass": False, "held_out": False, "stale_defined": False, "stale_seen": False, "stale_ok": True, "latency_ms": 20},
        {"pass": True, "held_out": True, "stale_defined": True, "stale_seen": True, "stale_ok": True, "latency_ms": 40},
    ]
    assert grade.summarize(rows) == (
        "tuned pass 1/3, held-out pass 1/1, invalid stale rate 0.33 (1/3), "
        "stale presence 2/3, median latency 25 ms"
    )


def test_rows_carry_expected_digest(tmp_path: Path) -> None:
    """Receipts name the grading criterion they were scored against."""
    import hashlib

    grade = _grade()
    case = tmp_path / "001-fixture"
    case.mkdir()
    body = "path: a\nfact: current\nstale: old\n"
    (case / "expected.md").write_bytes(body.encode())  # the digest is over file bytes
    (case / "input.md").write_text("query")
    digest = hashlib.sha256(body.encode()).hexdigest()
    search = lambda query: [("a", "current")]
    assert grade.grade_case(search, case)["expected_sha256"] == digest
    rows = grade.utilization_rows(search, [case])
    assert rows and all(row["expected_sha256"] == digest for row in rows)
    (case / "expected.md").write_bytes((body + "held_out: no\n").encode())
    assert grade.grade_case(search, case)["expected_sha256"] != digest


def test_digest_and_criteria_come_from_one_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A concurrent rewrite of expected.md cannot split the criteria from its digest."""
    import hashlib

    grade = _grade()
    case = tmp_path / "001-fixture"
    case.mkdir()
    first = b"path: a\nfact: current\nstale: old\n"
    second = b"path: a\nfact: other\nstale: old\n"
    (case / "expected.md").write_bytes(first)
    (case / "input.md").write_text("query")
    real_read_bytes = Path.read_bytes
    reads = []

    def racing_read_bytes(self):
        """Simulate a criteria file changing between reads."""
        data = real_read_bytes(self)
        if self.name == "expected.md":
            reads.append(self)
            self.write_bytes(second)
        return data

    monkeypatch.setattr(Path, "read_bytes", racing_read_bytes)
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (
        (_ for _ in ()).throw(AssertionError("expected.md re-read as text"))
        if self.name == "expected.md" else real_read_bytes(self).decode()
    ))
    search = lambda query: [("a", "current")]
    verdict = grade.grade_case(search, case)
    assert len(reads) == 1
    assert verdict["expected_sha256"] == hashlib.sha256(first).hexdigest()
    assert verdict["pass"]


def test_utilization_arms_share_one_expected_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify utilization arms share one expected read."""
    grade = _grade()
    case = tmp_path / "001-fixture"
    case.mkdir()
    (case / "expected.md").write_text("path: a\nfact: current\n")
    (case / "input.md").write_text("query")
    real_read_bytes = Path.read_bytes
    reads = []

    def counting(self):
        """Count reads while returning the original file bytes."""
        if self.name == "expected.md":
            reads.append(self)
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    rows = grade.utilization_rows(lambda query: [("a", "current")], [case])
    assert len(reads) == 1
    assert len({row["expected_sha256"] for row in rows}) == 1


def test_same_second_utilization_receipts_both_survive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify same second utilization receipts both survive."""
    grade = _grade()
    cases = tmp_path / "cases"
    for name in ("001-a", "002-b", "003-c"):
        case = cases / name
        case.mkdir(parents=True)
        (case / "expected.md").write_text("path: a\nfact: current\n")
        (case / "input.md").write_text("query")
    results = tmp_path / "results"
    monkeypatch.setattr(grade, "CASES", cases)
    monkeypatch.setattr(grade, "RESULTS", results)
    clock = Mock()
    clock.now.return_value = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(grade, "datetime", clock)
    monkeypatch.setattr(grade, "load_search", lambda: lambda query: [("a", "current")])
    assert grade.main(["--utilization"]) == 0
    assert grade.main(["--utilization"]) == 0
    assert len(list(results.glob("utilization-*.jsonl"))) == 2


def test_highlight_markers_do_not_hide_stale_wording(tmp_path: Path) -> None:
    """FTS snippets mark matches with >>> and <<<; criteria are matched on the plain text."""
    grade = _grade()
    expected = {
        "path": "semantic/DECISIONS.md",
        "fact": "launcher-output-bound-unsupported",
        "stale": "already launches Cline",
    }
    hits = [("semantic/DECISIONS.md",
             ">>>launcher-output-bound-unsupported<<< but it already launches >>>Cline<<<")]
    verdict = grade.judge(hits, expected)
    assert verdict["stale_seen"] is True
    assert verdict["pass"] is False

    case = tmp_path / "001-sample"
    case.mkdir()
    (case / "input.md").write_text("Cline\n", encoding="utf-8")
    (case / "expected.md").write_text(
        "path: semantic/DECISIONS.md\nfact: launcher-output-bound-unsupported\n"
        "stale: already launches Cline\nheld_out: no\n", encoding="utf-8")
    rows = grade.utilization_rows(lambda _q: hits, [case])
    assert all(row["stale_hit"] is True for row in rows)
