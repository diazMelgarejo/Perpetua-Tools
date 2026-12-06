"""Binary checks for the private memory-recall grader."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _grade():
    path = Path(__file__).resolve().parents[1] / "evals" / "memory-recall" / "grade.py"
    spec = importlib.util.spec_from_file_location("memory_recall_grade", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_pass_when_path_and_fact_are_in_the_top_rows():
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


def test_missing_path_fails():
    grade = _grade()
    verdict = grade.judge(
        [("episodic/AGENT_LEARNINGS.jsonl", "launcher-output-bound-unsupported")],
        {"path": "semantic/DECISIONS.md", "fact": "launcher-output-bound-unsupported", "stale": ""},
    )
    assert verdict["pass"] is False
    assert verdict["path_ok"] is False
