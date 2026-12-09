"""Tests for scripts/git/check_bash32_compat.py (canonical, synced to Perpetua-Tools).

macOS ships bash 3.2 as /bin/bash and git hooks run under it. The checker refuses
bash-4-only constructs on lines a commit adds to shell scripts; untouched legacy lines
are not re-flagged. Rules: bin/orama-system/skills/git-history-surgery/references/
bash-32-git-script-portability.md.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "git" / "check_bash32_compat.py"
spec = importlib.util.spec_from_file_location("check_bash32_compat_under_test", CHECKER)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

BAD = [
    'x="${y,,}"',
    'x="${y^^}"',
    'x="${y^}"',
    'x="${1,,}"',
    'printf "%s" "${@^^}"',
    'echo "${1@Q}"',
    'echo "${y@Q}"',
    "declare -A seen=()",
    "local -n ref=$1",
    "mapfile -t rows < f",
    "readarray -t rows < f",
    "cmd &>> log",
    "cmd |& tee log",
    'echo "${arr[-1]}"',
    "shopt -s globstar",
    "wait -n",
    "coproc worker { cat; }",
]
GOOD = [
    "x=\"$(printf '%s' \"$y\" | tr '[:upper:]' '[:lower:]')\"",
    'while IFS= read -r line; do rows+=("$line"); done < f',
    'for p in ${parents[@]+"${parents[@]}"}; do :; done',
    'echo "${#arr[@]}" "${arr[${#arr[@]}-1]}" "${!arr[@]}"',
    "# mapfile is bash 4; do not use it",
    "cmd >>log 2>&1",
    'echo "${y,,}"  # bash32: ok (Linux-only cloud bootstrap)',
]


@pytest.mark.parametrize("line", BAD)
def test_bash4_constructs_are_flagged(line: str) -> None:
    assert mod.line_problems(line), line


@pytest.mark.parametrize("line", GOOD)
def test_portable_lines_pass(line: str) -> None:
    assert mod.line_problems(line) == [], line


def test_shell_detection() -> None:
    assert mod.is_shell_path("scripts/git/x.sh", b"")
    assert mod.is_shell_path(".githooks/pre-commit", b"")
    assert mod.is_shell_path("bin/tool", b"#!/usr/bin/env bash\n")
    assert mod.is_shell_path("bin/tool", b"#!/bin/sh\n")
    assert not mod.is_shell_path("bin/tool.py", b"#!/usr/bin/env python3\n")
    assert not mod.is_shell_path("docs/x.md", b"")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    _git(work, "init", "-q")
    _git(work, "config", "user.name", "t")
    _git(work, "config", "user.email", "t@example.invalid")
    script = work / "legacy.sh"
    script.write_text("#!/usr/bin/env bash\nmapfile -t a < f\n", encoding="utf-8")
    _git(work, "add", "legacy.sh")
    _git(work, "commit", "-qm", "legacy")
    return work


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--repo", str(repo), *args],
        capture_output=True, text=True, check=False,
    )


def test_staged_flags_only_added_lines(repo: Path) -> None:
    script = repo / "legacy.sh"
    script.write_text(script.read_text() + "echo ok\n", encoding="utf-8")
    _git(repo, "add", "legacy.sh")
    assert _run(repo, "--staged").returncode == 0  # legacy mapfile line untouched
    script.write_text(script.read_text() + 'x="${y,,}"\n', encoding="utf-8")
    _git(repo, "add", "legacy.sh")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "legacy.sh:4" in result.stderr


def test_staged_reads_the_index_not_the_worktree(repo: Path) -> None:
    script = repo / "new.sh"
    script.write_text("declare -A seen=()\n", encoding="utf-8")
    _git(repo, "add", "new.sh")
    script.write_text("echo clean\n", encoding="utf-8")
    assert _run(repo, "--staged").returncode == 1


def test_range_mode_for_ci(repo: Path) -> None:
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (repo / "hook").write_text("#!/bin/bash\ncmd |& tee log\n", encoding="utf-8")
    _git(repo, "add", "hook")
    _git(repo, "commit", "-qm", "hook")
    result = _run(repo, "--range", base, "HEAD")
    assert result.returncode == 1
    assert "hook:2" in result.stderr
    assert _run(repo, "--range", "HEAD", "HEAD").returncode == 0


def test_non_shell_files_are_ignored(repo: Path) -> None:
    (repo / "notes.md").write_text('Use `${y,,}` only in bash 4.\n', encoding="utf-8")
    _git(repo, "add", "notes.md")
    assert _run(repo, "--staged").returncode == 0
