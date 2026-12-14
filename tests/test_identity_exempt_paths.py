"""The identity-exempt list is one file read by hygiene and the staged gate (invented paths only)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "scripts" / "review" / "identity_exempt_paths.txt"
OLD_CONSTANT = {
    ".mailmap",
    "scripts/git/audit_attribution.sh",
    "scripts/git/audit_engine.py",
    "scripts/git/check_identity.sh",
    "scripts/git/identity-policy.json",
    "scripts/git/identity-policy.schema.json",
    "tests/test_audit_engine.py",
}


def _core():
    """Import scripts/review/repo_hygiene_core.py as a fresh module."""
    sys.path.insert(0, str(ROOT / "scripts" / "git"))
    spec = importlib.util.spec_from_file_location(
        "repo_hygiene_core_under_test", ROOT / "scripts" / "review" / "repo_hygiene_core.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_constant_is_byte_equivalent_to_the_previous_inline_set() -> None:
    """IDENTITY_DOC_EXCEPTIONS loaded from the file equals the set it replaced."""
    assert _core().IDENTITY_DOC_EXCEPTIONS == OLD_CONSTANT


def test_comments_and_blank_lines_are_ignored(tmp_path: Path) -> None:
    """Only non-comment, non-blank lines are paths, whitespace trimmed."""
    listing = tmp_path / "list.txt"
    listing.write_text("# header\n\n  a/b.txt  \n#c/d.txt\ne.txt\n", encoding="utf-8")
    assert _core().load_identity_exempt_paths(listing) == {"a/b.txt", "e.txt"}


def test_a_missing_list_fails_closed(tmp_path: Path) -> None:
    """A missing list raises SystemExit naming the file; it never yields an empty exemption set."""
    with pytest.raises(SystemExit) as info:
        _core().load_identity_exempt_paths(tmp_path / "absent.txt")
    assert "identity exempt list unreadable" in str(info.value)


def test_the_list_file_is_present_in_the_repo() -> None:
    """The shared list exists next to the hygiene scripts."""
    assert LIST.is_file()
