"""Exemption-list contract: the hygiene test files themselves are exempt from path and BiDi scans.

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

from repo_hygiene_lib import (
    load_repo_hygiene,
)
from test_repo_hygiene_characters import _LRE


def test_personal_path_test_file_is_exempt(tmp_path):
    """The test file itself is exempt (it uses fixture personal paths)."""
    repo_hygiene = load_repo_hygiene()
    test_file = tmp_path / "tests" / "test_repo_hygiene.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("/Users/realuser/fixture\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(
        tmp_path, ["tests/test_repo_hygiene.py"]
    )

    assert errors == []


def test_bidi_exceptions_are_exempt(tmp_path):
    """The hygiene script and test file are exempt from BiDi scanning."""
    repo_hygiene = load_repo_hygiene()
    script = tmp_path / "scripts" / "review" / "repo_hygiene.py"
    script.parent.mkdir(parents=True)
    script.write_text(f"BIDI_LRE = '{_LRE}'\n", encoding="utf-8")

    test_file = tmp_path / "tests" / "test_repo_hygiene.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(f"_LRE = '{_LRE}'\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(
        tmp_path,
        ["scripts/review/repo_hygiene.py", "tests/test_repo_hygiene.py"],
    )

    assert errors == []
