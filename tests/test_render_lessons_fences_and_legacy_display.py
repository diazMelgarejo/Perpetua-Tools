"""Legacy migration fence scanning and provenance-selected entity display."""

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MEMORY = REPO_ROOT / ".agent" / "memory"
sys.path.insert(0, str(MEMORY))

import render_lessons  # noqa: E402

pytestmark = pytest.mark.unit

SENT = render_lessons.SENTINEL


def _semantic(tmp_path: Path, body: str, ledger: str = "") -> Path:
    """Build a semantic dir whose LESSONS.md holds ``body`` below the sentinel."""
    sem = tmp_path / "semantic"
    sem.mkdir()
    (sem / "LESSONS.md").write_text(f"# Lessons\n\n{SENT}\n{body}", encoding="utf-8")
    (sem / "lessons.jsonl").write_bytes(ledger.encode("utf-8"))  # exact bytes, no CRLF
    return sem


def _claims(sem: Path) -> list[str]:
    """Return imported claims in ledger order."""
    return [r["claim"] for r in render_lessons.load_lessons(str(sem))]


FENCE_CASES = [
    pytest.param(
        "- Before.\n`` `not a fence`\n```inline `code` info\n- Real lesson.\n",
        ["Before.", "Real lesson."],
        id="b1-invalid-backtick-opener",
    ),
    pytest.param(
        "```\n- Example inside.\n```bash\n- Still inside.\n```\n- Real lesson.\n",
        ["Real lesson."],
        id="b2-language-suffixed-line-is-content",
    ),
    pytest.param(
        "   ```py\n- Hidden.\n   ```\n- Shown.\n",
        ["Shown."],
        id="indented-valid-fence",
    ),
    pytest.param(
        "~~~\n```\n- Hidden.\n```\n~~~\n- Shown.\n",
        ["Shown."],
        id="different-delimiter-chars",
    ),
    pytest.param(
        "````\n```\n- Hidden.\n```\n````\n- Shown.\n",
        ["Shown."],
        id="longer-opener-needs-long-closer",
    ),
    pytest.param(
        "```\n- Hidden.\n`````\n- Shown.\n",
        ["Shown."],
        id="longer-closer-ok",
    ),
    pytest.param(
        "```\n- Hidden.\n```  \t\n- Shown.\n",
        ["Shown."],
        id="trailing-whitespace-closer",
    ),
    pytest.param(
        "- Kept.\n```\n- Hidden to EOF.\n- Also hidden.\n",
        ["Kept."],
        id="fence-to-end-of-input",
    ),
    pytest.param(
        "~~~ info `with` ticks\n- Hidden.\n~~~\n- Shown.\n",
        ["Shown."],
        id="tilde-info-may-contain-backticks",
    ),
    pytest.param(
        "    ```\n- Shown outside.\n",
        ["Shown outside."],
        id="four-space-indent-is-not-a-fence",
    ),
]


@pytest.mark.parametrize(("body", "expected"), FENCE_CASES)
def test_fence_scanner_imports_exact_claims_and_stabilizes(
    tmp_path: Path, body: str, expected: list[str]
) -> None:
    """Import only non-fenced bullets, with deterministic IDs and stable bytes."""
    sem = _semantic(tmp_path, body)
    first_md = render_lessons.render_lessons_as_text(str(sem))
    ledger = (sem / "lessons.jsonl").read_bytes()
    rows = render_lessons.load_lessons(str(sem))
    assert [r["claim"] for r in rows] == expected
    for row in rows:
        assert row["id"].startswith("lesson_legacy_")
        assert f"id={row['id']}" in first_md
    second_md = render_lessons.render_lessons_as_text(str(sem))
    assert second_md == first_md
    assert (sem / "lessons.jsonl").read_bytes() == ledger


def test_fence_step_state_machine() -> None:
    """Openers, closers and content lines transition as CommonMark specifies."""
    step = render_lessons._fence_step
    none = render_lessons._NO_FENCE_LINE
    assert step("```bash", None) == ("`", 3)
    assert step("```bash", ("`", 3)) is none
    assert step("```", ("`", 3)) is None
    assert step("~~~", ("`", 3)) is none
    assert step("``` `x`", None) is none
    assert step("````", ("`", 3)) is None
    assert step("```", ("`", 4)) is none


LEGACY_MATRIX = [
    "Keep &lt;tag&gt; literal.",
    "Keep <tag> literal.",
    "Numeric &#60;a&#x3c; and named &amp; &copy; refs.",
    "Raw <b>bold</b> and a & b and AT&T; plus &bogus; text.",
    "Code `<x> & &lt;` stays, outside &lt; <y>.",
]


def test_append_accepts_an_existing_crlf_ledger(tmp_path: Path) -> None:
    """Ledgers already written with CRLF still load, and new rows end in LF."""
    sem = _semantic(tmp_path, "", '{"id": "a", "claim": "old"}\r\n')
    render_lessons.append_lesson({"id": "b", "claim": "new"}, str(sem))
    assert _claims(sem) == ["old", "new"]
    assert (sem / "lessons.jsonl").read_bytes().endswith(b'"new"}\n')


def test_legacy_display_matrix_by_provenance(tmp_path: Path) -> None:
    """Legacy rows keep entities; a structured twin with the same text stays escaped."""
    structured = {
        "id": "lesson_structured_entity", "claim": "Keep &lt;tag&gt; literal.",
        "status": "accepted", "accepted_at": "2026-08-01T00:00:00+00:00",
    }
    prefix = json.dumps(structured) + "\n"
    sem = _semantic(tmp_path, "".join(f"- {c}\n" for c in LEGACY_MATRIX), prefix)
    # Structured twin shares the first legacy claim; legacy identity key is the raw
    # claim, so it is deduplicated against it. Use the distinct spelling check below.
    md = render_lessons.render_lessons_as_text(str(sem))
    ledger = (sem / "lessons.jsonl").read_bytes()
    assert ledger.startswith(prefix.encode())
    assert b"\r" not in ledger
    assert b"\r" not in (sem / "LESSONS.md").read_bytes()
    rows = render_lessons.load_lessons(str(sem))
    by_claim = {r["claim"]: r for r in rows}
    assert list(by_claim) == ["Keep &lt;tag&gt; literal."] + LEGACY_MATRIX[1:]
    assert len({r["id"] for r in rows}) == len(rows)

    def line(claim):
        """Return the rendered bullet line for a stored claim."""
        rid = by_claim[claim]["id"]
        return next(ln for ln in md.splitlines() if f"id={rid} " in ln)

    # Structured row: existing literal-text contract (entity text is escaped).
    assert "- Keep &amp;lt;tag&amp;gt; literal.  <!--" in line("Keep &lt;tag&gt; literal.")
    legacy = [c for c in LEGACY_MATRIX[1:]]
    assert line(legacy[0]).startswith("- Keep &lt;tag&gt; literal.  <!--")
    assert line(legacy[1]).startswith("- Numeric &#60;a&#x3c; and named &amp; &copy; refs.  <!--")
    assert line(legacy[2]).startswith(
        "- Raw &lt;b&gt;bold&lt;/b&gt; and a &amp; b and AT&amp;T; plus &amp;bogus; text.  <!--")
    assert line(legacy[3]).startswith(
        "- Code `<x> & &lt;` stays, outside &lt; &lt;y&gt;.  <!--")
    assert md == render_lessons.render_lessons_as_text(str(sem))
    assert (sem / "lessons.jsonl").read_bytes() == ledger


def test_legacy_entity_and_angle_spellings_stay_distinct(tmp_path: Path) -> None:
    """With no structured twin, both spellings import, render and stay stable."""
    claims = ["Keep &lt;tag&gt; literal.", "Keep <tag> literal."]
    sem = _semantic(tmp_path, "".join(f"- {c}\n" for c in claims))
    md1 = render_lessons.render_lessons_as_text(str(sem))
    ledger = (sem / "lessons.jsonl").read_bytes()
    rows = render_lessons.load_lessons(str(sem))
    assert [r["claim"] for r in rows] == claims
    assert len({r["id"] for r in rows}) == 2
    bullets = [ln for ln in md1.splitlines() if ln.startswith("- Keep")]
    assert len(bullets) == 2
    assert all(b.startswith("- Keep &lt;tag&gt; literal.  <!--") for b in bullets)
    assert "&amp;lt;" not in md1
    assert render_lessons.render_lessons_as_text(str(sem)) == md1
    assert (sem / "lessons.jsonl").read_bytes() == ledger


def test_corrected_legacy_row_uses_structured_display(tmp_path: Path) -> None:
    """A row whose reviewer is no longer the migration marker is not legacy."""
    row = {"id": "lesson_legacy_abc", "claim": "Keep &lt;tag&gt; literal.",
           "status": "accepted", "reviewer": "host-agent",
           "accepted_at": "2026-08-01T00:00:00+00:00"}
    sem = _semantic(tmp_path, "", json.dumps(row) + "\n")
    md = render_lessons.render_lessons_as_text(str(sem))
    assert "Keep &amp;lt;tag&amp;gt; literal." in md
