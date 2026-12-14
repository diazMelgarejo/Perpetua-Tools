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
    """Render both original and replacement with supersession annotations."""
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
    """Escape plain text, render repeatedly without drift, and recover fallback claims."""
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


def test_escaped_backticks_do_not_open_code_spans():
    """Only an unescaped opening delimiter protects Markdown text."""
    assert render_lessons.md_escape(r"\`<tag>`") == r"\`&lt;tag&gt;`"
    assert render_lessons.md_escape(r"\\`<tag>`") == r"\\`<tag>`"
    assert render_lessons.md_escape(r"`a\` <tag>") == r"`a\` &lt;tag&gt;"


def test_preupgrade_raw_entities_do_not_duplicate_in_render_or_recall(tmp_path, monkeypatch):
    """Old literal entities match before decoding, including when recall runs first."""
    semantic = tmp_path / "semantic"
    semantic.mkdir()
    claim = "Keep &lt;tag&gt; literal."
    md = semantic / "LESSONS.md"
    md.write_text("# Lessons\n\n## Auto-promoted entries will be appended below\n- " + claim + "\n")
    jsonl = semantic / "lessons.jsonl"
    jsonl.write_text(json.dumps({"id": "lesson_old", "claim": claim, "status": "accepted"}) + "\n")
    sys.path.insert(0, str(REPO_ROOT / ".agent" / "tools"))
    import recall
    monkeypatch.setattr(recall, "LESSONS_MD", str(md))
    monkeypatch.setattr(recall, "LESSONS_JSONL", str(jsonl))
    assert len(recall._merge_sources()[0]) == 1
    render_lessons.render_lessons_as_text(str(semantic))
    assert len(render_lessons.load_lessons(str(semantic))) == 1
    assert len(recall._merge_sources()[0]) == 1


def test_legacy_bullet_without_structured_twin_keeps_raw_spelling(tmp_path: Path) -> None:
    """Unversioned bullets with no lessons.jsonl twin keep their original text."""
    semantic = tmp_path / "semantic"
    semantic.mkdir()
    raw_claim = "Keep &lt;tag&gt; literal."
    md = semantic / "LESSONS.md"
    md.write_text(
        "# Lessons\n\n## Auto-promoted entries will be appended below\n"
        f"- {raw_claim}\n",
        encoding="utf-8",
    )
    (semantic / "lessons.jsonl").write_text("", encoding="utf-8")

    migrated = render_lessons.migrate_legacy_bullets(str(semantic))
    lessons = render_lessons.load_lessons(str(semantic))

    assert migrated == 1
    assert len(lessons) == 1
    assert lessons[0]["claim"] == raw_claim
    assert lessons[0]["status"] == "legacy"


@pytest.mark.parametrize("claims", [
    ["Keep &lt;tag&gt; literal.", "Keep <tag> literal."],
    ["Keep <tag> literal.", "Keep &lt;tag&gt; literal."],
])
def test_legacy_raw_entities_have_distinct_identity_and_stable_render(tmp_path: Path, claims: list[str]) -> None:
    """Keep distinct literal spellings and avoid re-importing generated bullets."""
    semantic = tmp_path / "semantic"
    semantic.mkdir()
    (semantic / "LESSONS.md").write_text(
        render_lessons.SENTINEL + "\n\n" + "".join(f"- {c}\n" for c in claims),
        encoding="utf-8",
    )
    first = render_lessons.render_lessons_as_text(str(semantic))
    rows = render_lessons.load_lessons(str(semantic))
    assert [r["claim"] for r in rows] == claims
    assert len({r["id"] for r in rows}) == 2
    assert all(f'id={r["id"]}' in first for r in rows)
    assert render_lessons.render_lessons_as_text(str(semantic)) == first
    assert render_lessons.load_lessons(str(semantic)) == rows

def test_unbacked_render_annotation_cannot_discard_a_bullet(tmp_path: Path) -> None:
    """An annotation without a corresponding ledger row does not prove the claim is stored."""
    (tmp_path / "LESSONS.md").write_text(
        render_lessons.SENTINEL + "\n\n- Retain this lesson.  <!-- status=accepted confidence=0.8 evidence=1 id=lesson_missing -->\n",
        encoding="utf-8",
    )
    assert render_lessons.migrate_legacy_bullets(str(tmp_path)) == 1
    assert render_lessons.load_lessons(str(tmp_path))[0]["claim"] == "Retain this lesson."
