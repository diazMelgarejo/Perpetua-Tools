"""Hygiene adapters over the shared private-literal gate (synthetic values only).

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

from pathlib import Path

from repo_hygiene_lib import (
    ROOT,
    load_repo_hygiene,
    _load_hygiene_core,
    _WORD,
    _STEM,
    _gate_registry,
    _scan,
)


def test_verboten_word_is_whole_word_and_case_insensitive(tmp_path, monkeypatch):
    """The verboten word matches as a whole word in any case but not inside a longer word."""
    _gate_registry(tmp_path, monkeypatch)
    assert _scan(tmp_path, "a.md", f"ok\nuser {_WORD} here\n") == [
        "private verboten literal in tracked file: a.md:2"
    ]
    assert len(_scan(tmp_path, "b.md", f"{_WORD.upper()}\n")) == 1
    assert _scan(tmp_path, "c.md", f"{_WORD}extra and pre{_WORD}\n") == []
    assert len(_scan(tmp_path, "d.md", f"acct {_WORD}/{_WORD} form\n")) == 1


def test_machine_stem_is_a_substring_rule_and_reports_omit_values(tmp_path, monkeypatch):
    """The attribution stem matches as a case-insensitive substring and reports never echo values.

    """
    _gate_registry(tmp_path, monkeypatch)
    errors = _scan(tmp_path, "docs/x.md", f"line\nhost-{_STEM.upper()}-01\n")
    assert errors == ["private verboten literal in tracked file: docs/x.md:2"]
    assert not any(_WORD in e or _STEM in e for e in errors)


def test_registry_value_with_hash_is_matched_whole(tmp_path, monkeypatch):
    """A quoted registry value containing '#' is kept whole and matched only in full."""
    _gate_registry(tmp_path, monkeypatch, 'forbidden_attribution="zz#tail"\n')
    repo_hygiene = load_repo_hygiene()
    assert repo_hygiene.private_literal_values(tmp_path, "forbidden_attribution") == ["zz#tail"]
    assert _scan(tmp_path, "a.md", "only zz# here\n") == []
    assert len(_scan(tmp_path, "b.md", "see zz#tail here\n")) == 1


def test_git_bash_drive_example_still_passes(tmp_path, monkeypatch):
    """A Git Bash drive-conversion example trips neither the literal nor the personal-path scan."""
    _gate_registry(tmp_path, monkeypatch)
    repo_hygiene = load_repo_hygiene()
    text = "MSYS path conversion turns C:\\ into C:\\c\\ in Git Bash.\n"
    assert _scan(tmp_path, "docs/msys.md", text) == []
    assert repo_hygiene.scan_personal_paths(tmp_path, ["docs/msys.md"]) == []


def test_hygiene_delegates_registry_loading_to_the_shared_gate():
    """The core module uses the shared private_literal_gate and its registry file name."""
    core = _load_hygiene_core()
    assert core.private_literal_gate.__name__ == "private_literal_gate"
    assert core.VERBOTEN_LITERALS_FILE == core.private_literal_gate.VERBOTEN_LITERALS_FILE


def test_tracked_scan_leaves_agent_path_fragments_to_the_agent_surface(tmp_path, monkeypatch):
    """Path fragments are owned by scan_agent_private_surface, which carries PT's
    TOPOLOGY_TOKEN_EXCEPTIONS; the tracked-file scan must not re-flag the redactor's
    own source, while the agent surface still flags a real leak."""
    _gate_registry(tmp_path, monkeypatch, "local_path_fragment=/tmp/\n")
    real_source = (ROOT / ".agent" / "memory" / "path_hygiene.py").read_text(encoding="utf-8")
    assert _scan(tmp_path, ".agent/memory/path_hygiene.py", real_source) == []
    repo_hygiene = load_repo_hygiene()
    leak = tmp_path / ".agent" / "notes.md"
    leak.write_text("left in /tmp/zz-leak\n", encoding="utf-8")
    assert repo_hygiene.scan_agent_private_surface(tmp_path, [".agent/notes.md"])


def test_agent_surface_reports_private_literal_line_without_value(tmp_path, monkeypatch):
    """The direct agent-surface scan reports the one-based line, never the matched value."""
    hygiene = load_repo_hygiene()
    _gate_registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    note = tmp_path / ".agent" / "note.md"
    note.parent.mkdir()
    note.write_text("ok\nhas zzsample here\n", encoding="utf-8")

    errors = hygiene.scan_agent_private_surface(tmp_path, [".agent/note.md"])

    assert errors == ["private verboten literal in .agent file: .agent/note.md:2"]


def test_agent_surface_reports_every_matching_line_sorted_without_value(tmp_path, monkeypatch):
    """Two matching lines give two sorted entries; a case-varied sentinel never appears."""
    hygiene = load_repo_hygiene()
    _gate_registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    note = tmp_path / ".agent" / "note.md"
    note.parent.mkdir()
    note.write_text("ZzSample first\nclean\nzzSAMPLE zzsample twice\n", encoding="utf-8")

    errors = hygiene.scan_agent_private_surface(tmp_path, [".agent/note.md"])

    assert errors == [
        "private verboten literal in .agent file: .agent/note.md:1",
        "private verboten literal in .agent file: .agent/note.md:3",
    ]
    assert "zzsample" not in " ".join(errors).casefold()
