"""Rendered lessons preserve append-only historical records."""

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MEMORY = REPO_ROOT / ".agent" / "memory"
sys.path.insert(0, str(MEMORY))

import render_lessons  # noqa: E402


pytestmark = pytest.mark.unit


def test_render_keeps_superseded_and_replacement_records_visible(
    tmp_path: Path,
) -> None:
    semantic = tmp_path / "semantic"
    semantic.mkdir()
    old_id = "lesson_original"
    replacement_id = "lesson_replacement"
    old_claim = "Original historical claim remains visible"
    replacement_claim = "Corrected claim supersedes the original"
    (semantic / "LESSONS.md").write_text(
        "# Lessons\n\n"
        "## Auto-promoted entries will be appended below\n",
        encoding="utf-8",
    )
    rows = [
        {
            "id": old_id,
            "claim": old_claim,
            "status": "accepted",
            "supersedes": None,
            "accepted_at": "2026-08-01T00:00:00+00:00",
        },
        {
            "id": replacement_id,
            "claim": replacement_claim,
            "status": "accepted",
            "supersedes": old_id,
            "accepted_at": "2026-08-02T00:00:00+00:00",
        },
    ]
    (semantic / "lessons.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n",
        encoding="utf-8",
    )

    rendered = render_lessons.render_lessons_as_text(str(semantic))

    assert f"~~{old_claim}~~" in rendered
    assert replacement_claim in rendered
    assert f"id={old_id}" in rendered
    assert f"id={replacement_id}" in rendered
    assert f"superseded_by={replacement_id}" in rendered


def test_render_escapes_angle_brackets_outside_code_spans_and_round_trips(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    semantic = tmp_path / "semantic"
    semantic.mkdir()
    (semantic / "LESSONS.md").write_text(
        "# Lessons\n\n"
        "## Auto-promoted entries will be appended below\n",
        encoding="utf-8",
    )
    claim = "Use <SHA> and A & B outside code, keep `<x> & y` literal, and preserve &lt;tag&gt;."
    row = {
        "id": "lesson_escape_roundtrip",
        "claim": claim,
        "status": "accepted",
        "supersedes": None,
        "accepted_at": "2026-12-12T00:00:00+00:00",
    }
    jsonl = semantic / "lessons.jsonl"
    jsonl.write_text(json.dumps(row) + "\n", encoding="utf-8")

    first = render_lessons.render_lessons_as_text(str(semantic))
    assert "&lt;SHA&gt; and A &amp; B outside code" in first
    assert "`<x> & y`" in first
    assert "&amp;lt;tag&amp;gt;" in first

    # Rendering a second time must not re-migrate any bullet into lessons.jsonl
    second = render_lessons.render_lessons_as_text(str(semantic))
    assert second == first
    assert len(render_lessons.load_lessons(str(semantic))) == 1

    # Round-trip inverse holds for md_escape / md_unescape
    assert render_lessons.md_unescape(render_lessons.md_escape(claim)) == claim

    # recall._load_markdown_fallback also restores the original unescaped claim
    sys.path.insert(0, str(REPO_ROOT / ".agent" / "tools"))
    import recall  # noqa: E402

    monkeypatch.setattr(recall, "LESSONS_MD", str(semantic / "LESSONS.md"))
    fallback_rows = recall._load_markdown_fallback()
    assert len(fallback_rows) == 1
    assert fallback_rows[0]["claim"] == claim
