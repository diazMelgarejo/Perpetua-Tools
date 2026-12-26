"""Real entry point and invalid-workspace behaviour of scripts/review/repo_hygiene.py.

Companion to test_repo_hygiene_paths.py; fixtures use only ``zzsample`` and ``zzmachinestem``.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from repo_hygiene_paths_lib import (  # noqa: F401  (git_env and hygiene are fixtures)
    _ADDR_LINE,
    BAD_WORKSPACE,
    _commit_all,
    _git,
    _index_only,
    _registry,
    _repo,
    _run_cli,
    _run_cli_without_ancestor_workspace,
    _seeded_repo,
    _write,
    git_env,
    hygiene,
)


# --- real entry point ----------------------------------------------------------------------


def test_cli_never_prints_marker_filename_on_either_stream(
    git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Marker-bearing names (plain, arrow, Unicode, rename) are absent from stdout and stderr."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzmachinestem\n")
    repo = _repo(tmp_path)
    _write(repo, "zzmachinestem-old.md", "seed\n")
    _commit_all(repo)
    _git(repo, "mv", "zzmachinestem-old.md", "renamed.md")
    _write(repo, "zzmachinestem é.md", _ADDR_LINE)
    _write(repo, "dir/plain.md", _ADDR_LINE)
    _git(repo, "add", "-A")
    _git(repo, "mv", "renamed.md", "zzmachinestem-final.md")
    # After ``add -A``, which would stage the deletion of an entry with no worktree file.
    _index_only(repo, "left -> zzmachinestem.md", _ADDR_LINE)

    result = _run_cli(repo, dict(os.environ))

    assert result.returncode != 0
    for stream in (result.stdout, result.stderr):
        assert "zzmachinestem" not in stream
        assert "\\303\\251" not in stream
    assert "<withheld-path-" in result.stdout + result.stderr
    assert "dir/plain.md:1" in result.stderr


def test_cli_outside_a_repository_is_not_clean(
    git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed ``git ls-files`` enumeration exits non-zero and never prints OK."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    plain = tmp_path / "plain"
    plain.mkdir()

    result = _run_cli(plain, {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path)})

    assert result.returncode != 0
    assert "OK: repo hygiene" not in result.stdout
    assert "Traceback" not in result.stderr


def test_cli_status_failure_is_not_clean(
    git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If only ``git status`` fails, the run still ends non-zero rather than clean."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    repo = _repo(tmp_path)
    _write(repo, "dir/plain.md", "ok\n")
    _git(repo, "add", "-A")
    # Only ``git status`` reads this setting, so every other git call still works.
    _git(repo, "config", "status.showUntrackedFiles", "zzbogus")

    result = _run_cli(repo, dict(os.environ))

    assert result.returncode != 0
    assert "OK: repo hygiene" not in result.stdout
    assert "git status failed" in result.stderr


def test_cli_survives_names_the_output_encoding_or_filesystem_cannot_hold(
    git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-UTF-8 and non-cp1252 names are printed escaped, never a traceback."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    repo = _repo(tmp_path)
    _write(repo, "doc.md", "ok\n")
    _git(repo, "add", "-A")
    oid = subprocess.check_output(["git", "-C", str(repo), "rev-parse", ":doc.md"]).strip()
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--index-info"],
        input=b"100644 " + oid + b"\tzz\xff.md\n100644 " + oid + b"\t\xe6\x97\xa5.md\n",
        check=True,
    )

    result = _run_cli(repo, {**os.environ, "PYTHONIOENCODING": "cp1252"})

    assert "Traceback" not in result.stderr
    assert r"zz\xff.md" in result.stdout
    assert r"\u65e5.md" in result.stdout
    if sys.getfilesystemencodeerrors() == "surrogateescape":
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "content cannot be scanned" in result.stderr


# --- invalid OPENCLAW_ROOT -----------------------------------------------------------------


def test_cli_invalid_workspace_fails_without_traceback_or_path(
    git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unexpandable OPENCLAW_ROOT exits non-zero, with no traceback and without the setting."""
    monkeypatch.setenv("OPENCLAW_ROOT", BAD_WORKSPACE)
    repo = _seeded_repo(tmp_path)

    result = _run_cli_without_ancestor_workspace(repo, dict(os.environ))

    assert result.returncode != 0
    assert "OK: repo hygiene" not in result.stdout
    assert "invalid workspace setting" in result.stderr
    for stream in (result.stdout, result.stderr):
        assert "Traceback" not in stream
        assert "zzsamplenouser" not in stream


def test_guessed_home_of_an_unknown_user_is_refused(
    hygiene: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows expands an unknown ``~user`` to a sibling path instead of failing; refuse it."""
    gate = hygiene.private_literal_gate
    guessed = tmp_path / "no-such-profile"

    def guess(path: Path) -> Path:
        """Expand ``~name`` the way Windows does: no lookup, no error."""
        parts = path.parts
        return guessed.joinpath(*parts[1:]) if parts and parts[0].startswith("~") else path

    is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda path: path.name != "orama-system" and is_dir(path))
    monkeypatch.setattr(Path, "expanduser", guess)
    monkeypatch.setenv("OPENCLAW_ROOT", BAD_WORKSPACE)

    with pytest.raises(gate.WorkspaceSettingError):
        gate.openclaw_workspace_root(tmp_path)


def test_hygiene_drops_the_dead_workspace_wrapper(hygiene: ModuleType) -> None:
    """``openclaw_workspace_root`` had no caller; the gate module is the single implementation."""
    assert not hasattr(hygiene, "openclaw_workspace_root")


@pytest.mark.parametrize("failure", [RuntimeError("zzsamplenouser"), ValueError("zzsamplenouser")])
def test_standalone_private_literal_values_never_raises_for_a_bad_workspace(
    hygiene: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """A workspace failure (raw or the gate's content-free one) yields no values, not a traceback."""
    gate = hygiene.private_literal_gate

    def failing(key: str, root: Path | None = None) -> list[str]:
        """Stand in for a gate lookup that cannot locate the registry."""
        raise failure

    monkeypatch.setattr(gate, "private_literal_values", failing)
    assert hygiene.private_literal_values(tmp_path, "owner_name") == []


def test_standalone_private_literal_values_with_a_bad_workspace_setting(
    hygiene: ModuleType, git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a real unexpandable OPENCLAW_ROOT the helper returns nothing instead of raising."""
    monkeypatch.setenv("OPENCLAW_ROOT", BAD_WORKSPACE)
    assert hygiene.private_literal_values(_seeded_repo(tmp_path), "owner_name") == []


@pytest.fixture
def exported_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An operator shell that exports a literal registry before the git_env fixture runs."""
    registry = tmp_path / "exported-registry.local"
    registry.write_text("owner_name=exported\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))


def test_git_env_drops_an_exported_registry(exported_registry: None, git_env: dict[str, str]) -> None:
    """git_env removes an exported registry, so workspace tests reach workspace discovery."""
    assert "OPENCLAW_VERBOTEN_LITERALS" not in git_env
    assert "OPENCLAW_VERBOTEN_LITERALS" not in os.environ
