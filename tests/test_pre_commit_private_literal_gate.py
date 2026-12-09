"""Behavioral tests for the ordinary .githooks/pre-commit path (fake values only).

The hook must scan the staged blob (what commit-tree records), check the episodic
log through --index, and use the same base rule as scripts/git/commit-clean.sh:
merge-base with origin/main, else HEAD with a stderr warning, else skip only the
episodic gate with a warning.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STEM = "zzmachinestem"
WORD = "zzsample"
LOG = ".agent/memory/episodic/AGENT_LEARNINGS.jsonl"
COPIED = (
    ".githooks/pre-commit",
    "scripts/hooks/run_gates.sh",
    "scripts/review/check_episodic_append_only.py",
    "scripts/git/private_literal_gate.py",
    "scripts/git/check_bash32_compat.py",
)
STUB_MEMORY_RECORDS = "import sys\nsys.exit(0)\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("OPENCLAW_PRIVATE_LITERALS_REQUIRED", "OPENCLAW_ROOT", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty-gitconfig"))
    registry = tmp_path / "registry.local"
    registry.write_text(f"forbidden_attribution={STEM}\nverboten_word={WORD}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    work = tmp_path / "repo"
    work.mkdir()
    _git(work, "init", "-q")
    _git(work, "config", "user.name", "test")
    _git(work, "config", "user.email", "test@example.invalid")
    _git(work, "config", "core.hooksPath", "/dev/null")
    for rel in COPIED:
        dest = work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dest)
    stub = work / "scripts/hooks/check_memory_records.py"
    stub.write_text(STUB_MEMORY_RECORDS, encoding="utf-8")
    log = work / LOG
    log.parent.mkdir(parents=True)
    log.write_bytes(b'{"id":1}\n{"id":2}\n')
    return work


def _commit_all(repo: Path) -> None:
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "fixture")


def _pre_commit(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(repo / ".githooks/pre-commit")],
        cwd=repo, capture_output=True, text=True, env=os.environ, check=False,
    )


def test_staged_literal_removed_from_worktree_is_still_refused(repo: Path) -> None:
    _commit_all(repo)
    notes = repo / "notes.md"
    notes.write_text(f"clean\nhost {STEM}\n", encoding="utf-8")
    _git(repo, "add", "notes.md")
    notes.write_text("clean\n", encoding="utf-8")  # the staged blob still holds the literal
    result = _pre_commit(repo)
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "FAIL: private-literal" in out
    assert "notes.md:2" in out
    assert STEM not in out and WORD not in out


def test_staged_episodic_rewrite_restored_on_disk_is_refused(repo: Path) -> None:
    _commit_all(repo)
    log = repo / LOG
    original = log.read_bytes()
    log.write_bytes(original.replace(b'"id":2', b'"id":9'))
    _git(repo, "add", LOG)
    log.write_bytes(original)
    result = _pre_commit(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAIL: episodic-append-only" in result.stderr


def test_without_origin_main_the_base_is_head_with_a_warning(repo: Path) -> None:
    _commit_all(repo)
    log = repo / LOG
    log.write_bytes(log.read_bytes() + b'{"id":3}\n')
    _git(repo, "add", LOG)
    result = _pre_commit(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS: episodic-append-only" in result.stdout
    assert (
        "warning: origin/main unavailable; episodic append-only base is HEAD "
        "(CI re-checks against the merge base)"
    ) in result.stderr


def test_without_head_only_the_episodic_gate_is_skipped(repo: Path) -> None:
    _git(repo, "add", "--all")  # nothing committed yet
    result = _pre_commit(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "skipping episodic append-only gate" in result.stderr
    assert "episodic-append-only" not in result.stdout
    assert "PASS: private-literal" in result.stdout


def test_hook_is_executable_in_the_repo() -> None:
    mode = (ROOT / ".githooks/pre-commit").stat().st_mode
    assert mode & stat.S_IXUSR


def test_a_staged_bash4_line_is_refused(repo: Path) -> None:
    _commit_all(repo)
    (repo / "tool.sh").write_text('#!/usr/bin/env bash\nx="${1,,}"\n', encoding="utf-8")
    _git(repo, "add", "tool.sh")
    result = _pre_commit(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAIL: bash32" in result.stderr
    assert "tool.sh:2" in result.stderr
