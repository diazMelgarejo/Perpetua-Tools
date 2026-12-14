"""NUL-safe tracked paths: quotes, newlines and non-UTF-8 bytes in tracked file names.

Split from the former tests/test_repo_hygiene_registry_decision.py; helpers are in
repo_hygiene_registry_decision_lib.py.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest
from repo_hygiene_registry_decision_lib import (  # noqa: F401  (fixtures are imported by name)
    HYGIENE_PATH,
    STEM,
    _load_hygiene,
    _local_env_vars,
    _odd_name_repo,
    isolated,
)


def test_tracked_files_are_raw_nul_split_paths(isolated, monkeypatch):
    """tracked_files returns the true on-disk names, not Git's quoted display form."""
    repo, _ = _odd_name_repo(isolated, monkeypatch)
    hygiene = _load_hygiene()

    files = hygiene.tracked_files(repo)

    assert f'dir/{STEM}"q.md' in files
    assert "dir/nl\nplain.md" in files
    assert os.fsdecode(b"dir/bad\xffplain.md") in files
    assert all((repo / rel).is_file() for rel in files)


def test_tracked_files_fails_closed_when_git_cannot_enumerate(tmp_path, monkeypatch):
    """A directory git cannot enumerate raises instead of yielding a clean (empty) scan."""
    for name in _local_env_vars():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    hygiene = _load_hygiene()

    with pytest.raises(RuntimeError):
        hygiene.tracked_files(tmp_path)


def test_odd_filenames_are_detected_and_displayed_safely(isolated, monkeypatch):
    """The hygiene entry point finds literals inside files named with a quote, newline, bad byte."""
    repo, expected = _odd_name_repo(isolated, monkeypatch)

    result = subprocess.run(
        [sys.executable, str(HYGIENE_PATH), str(repo)],
        capture_output=True, check=False, env=os.environ,
    )
    out = (result.stdout + result.stderr).decode("utf-8", errors="strict")

    assert result.returncode == 1, out
    assert STEM not in out
    assert "<withheld-path-1>:1" in out  # the sensitive quoted name is withheld whole
    for fragment in expected:
        assert fragment in out, (fragment, out)
    assert "\nplain.md" not in out.replace("\\nplain.md", "")  # no raw newline inside a name
    assert b"\xff" not in (result.stdout + result.stderr)  # no raw undecodable byte printed
