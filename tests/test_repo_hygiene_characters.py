"""BiDi control character and mojibake scans of scripts/review/repo_hygiene.py.

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

from repo_hygiene_lib import (
    load_repo_hygiene,
)


# ---------------------------------------------------------------------------
# scan_bidi_controls
# ---------------------------------------------------------------------------

# Actual BiDi control characters used as test fixtures (permitted in this file
# because "tests/test_repo_hygiene.py" is in BIDI_CONTROL_EXCEPTIONS).
_LRE = "‪"  # Left-to-Right Embedding


_RLO = "‮"  # Right-to-Left Override


_LRI = "⁦"  # Left-to-Right Isolate


_PDI = "⁩"  # Pop Directional Isolate


def test_bidi_lre_is_blocked(tmp_path):
    """A left-to-right embedding control is reported with its code point and name."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "orchestrator" / "agent.py"
    src.parent.mkdir()
    src.write_text(f"# {_LRE}access_level = 'user'\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["orchestrator/agent.py"])

    assert len(errors) == 1
    assert "U+202A" in errors[0]
    assert "LRE" in errors[0]


def test_bidi_rlo_is_blocked(tmp_path):
    """A right-to-left override control is reported with its code point and name."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "config.py"
    src.write_text(f"key = {_RLO}value\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["config.py"])

    assert len(errors) == 1
    assert "U+202E" in errors[0]
    assert "RLO" in errors[0]


def test_bidi_multiple_chars_report_first_per_file(tmp_path):
    """Only first BiDi char per file is reported (break-after-first logic)."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "evil.py"
    src.write_text(
        f"line1 = {_LRE}ok\n"
        f"line2 = {_RLO}bad\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["evil.py"])

    assert len(errors) == 1  # only first char/line triggers, then breaks


def test_bidi_clean_file_passes(tmp_path):
    """A file without BiDi control characters produces no errors."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "clean.py"
    src.write_text("def hello():\n    return 'world'\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["clean.py"])

    assert errors == []


# ---------------------------------------------------------------------------
# scan_mojibake
# ---------------------------------------------------------------------------
def test_mojibake_is_blocked(tmp_path):
    """A mis-decoded 3-byte UTF-8 sequence is reported with file and line."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "notes.md"
    doc.parent.mkdir()
    mojibake_emdash = chr(0x00E2) + chr(0x20AC) + chr(0x201D)
    doc.write_text(f"broken {mojibake_emdash} dash\n", encoding="utf-8")

    errors = repo_hygiene.scan_mojibake(tmp_path, ["docs/notes.md"])

    assert len(errors) == 1
    assert "UTF-8 mojibake" in errors[0]
    assert "docs/notes.md:1" in errors[0]


def test_valid_utf8_punctuation_passes_mojibake_scan(tmp_path):
    """Correctly encoded UTF-8 punctuation such as an em dash is not reported."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "notes.md"
    doc.parent.mkdir()
    doc.write_text("valid UTF-8 punctuation - em dash: \u2014\n", encoding="utf-8")

    errors = repo_hygiene.scan_mojibake(tmp_path, ["docs/notes.md"])

    assert errors == []


def test_four_byte_utf8_mojibake_is_blocked(tmp_path):
    """A mis-decoded 4-byte (emoji) UTF-8 sequence is reported with file and line."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "notes.md"
    doc.parent.mkdir()
    # UTF-8 emoji bytes mis-decoded as latin-1 (supplementary-plane mojibake).
    mojibake_emoji = chr(0x00F0) + chr(0x0178) + chr(0x02DC) + chr(0x20AC)
    doc.write_text(f"broken {mojibake_emoji}\n", encoding="utf-8")

    errors = repo_hygiene.scan_mojibake(tmp_path, ["docs/notes.md"])

    assert len(errors) == 1
    assert "UTF-8 mojibake" in errors[0]
    assert "docs/notes.md:1" in errors[0]
