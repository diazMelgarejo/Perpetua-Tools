"""PT integration tests for the canonical private-literal gate (orama-system owned).

Only synthetic sentinels are used (zzsample, zzmachinestem); no real private value appears here.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "git" / "private_literal_gate.py"
STEM = "zzmachinestem"


def _env(tmp_path: Path, registry: Path | None, **extra: str) -> dict[str, str]:
    """Isolated environment: no operator marker, no global git config, explicit registry."""
    env = {k: v for k, v in os.environ.items()
           if k not in {"OPENCLAW_PRIVATE_LITERALS_REQUIRED", "OPENCLAW_VERBOTEN_LITERALS",
                        "OPENCLAW_ROOT", "GITHUB_ACTIONS"}}
    empty_global = tmp_path / "global.gitconfig"
    empty_global.touch()
    env["GIT_CONFIG_GLOBAL"] = str(empty_global)
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    env["HOME"] = str(tmp_path)
    if registry is not None:
        env["OPENCLAW_VERBOTEN_LITERALS"] = str(registry)
    env.update(extra)
    return env


def _status(tmp_path: Path, registry: Path | None, **extra: str) -> subprocess.CompletedProcess[str]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return subprocess.run(
        [sys.executable, str(GATE), "--status", "--repo", str(repo)],
        capture_output=True, text=True, check=False, env=_env(tmp_path, registry, **extra),
    )


def test_status_configured(tmp_path):
    registry = tmp_path / "reg"
    registry.write_text("forbidden_attribution=zzsample\nverboten_word=zzsample\n", encoding="utf-8")
    result = _status(tmp_path, registry)
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: configured (2 keys)" in result.stderr
    assert "zzsample" not in result.stderr + result.stdout


def test_status_missing(tmp_path):
    result = _status(tmp_path, tmp_path / "absent")
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: missing" in result.stderr


def test_status_empty(tmp_path):
    registry = tmp_path / "reg"
    registry.write_text("# only a comment\n\n", encoding="utf-8")
    result = _status(tmp_path, registry)
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: empty" in result.stderr


def test_status_not_provisioned_in_ci(tmp_path):
    result = _status(tmp_path, tmp_path / "absent", GITHUB_ACTIONS="true")
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: not provisioned (CI)" in result.stderr


def test_required_mode_with_missing_registry_fails(tmp_path):
    result = _status(tmp_path, tmp_path / "absent", OPENCLAW_PRIVATE_LITERALS_REQUIRED="1")
    assert result.returncode == 1
    assert "private-literal registry: missing" in result.stderr
    assert "private literal registry missing or incomplete" in result.stderr


def test_required_mode_with_global_git_marker_fails(tmp_path):
    env = _env(tmp_path, tmp_path / "absent")
    subprocess.run(["git", "config", "--global", "openclaw.privateLiteralsRequired", "true"],
                   check=True, env=env)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    result = subprocess.run([sys.executable, str(GATE), "--status", "--repo", str(repo)],
                            capture_output=True, text=True, check=False, env=env)
    assert result.returncode == 1


def test_not_required_with_missing_registry_passes_with_status_missing(tmp_path):
    result = _status(tmp_path, tmp_path / "absent")
    assert result.returncode == 0
    assert "private-literal registry: missing" in result.stderr
    assert "error:" not in result.stderr


def test_hygiene_entrypoint_prints_registry_status_and_fails_closed_when_required(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    hygiene = ROOT / "scripts" / "review" / "repo_hygiene.py"
    absent = tmp_path / "absent"
    plain = subprocess.run([sys.executable, str(hygiene), str(repo)], capture_output=True, text=True,
                           check=False, env=_env(tmp_path, absent))
    assert "private-literal registry: missing" in plain.stderr
    required = subprocess.run([sys.executable, str(hygiene), str(repo)], capture_output=True, text=True,
                              check=False, env=_env(tmp_path, absent, OPENCLAW_PRIVATE_LITERALS_REQUIRED="1"))
    assert required.returncode == 1
    assert "private literal registry missing or incomplete" in required.stderr


def _git(repo: Path, env: dict[str, str], *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=check, env=env)


def test_pre_commit_refuses_staged_literal_removed_from_worktree(tmp_path):
    """The ordinary commit path scans staged blobs, so a worktree edit cannot hide a literal."""
    registry = tmp_path / "reg"
    registry.write_text(f"forbidden_attribution=zzsample\nverboten_word={STEM}\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copytree(ROOT / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / ".githooks", repo / ".githooks")
    env = _env(tmp_path, registry)
    _git(repo, env, "init", "-q")
    _git(repo, env, "config", "user.name", "Claude")
    _git(repo, env, "config", "user.email", "noreply@anthropic.com")
    _git(repo, env, "config", "commit.gpgsign", "false")
    _git(repo, env, "add", "scripts", ".githooks")
    _git(repo, env, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "base")
    _git(repo, env, "config", "core.hooksPath", ".githooks")

    note = repo / "note.txt"
    note.write_text(f"safe\nmachine {STEM}\n", encoding="utf-8")
    _git(repo, env, "add", "note.txt")
    note.write_text("safe\n", encoding="utf-8")  # worktree now clean; the index still holds it

    refused = _git(repo, env, "commit", "-m", "should be refused", check=False)

    output = refused.stdout + refused.stderr
    assert refused.returncode != 0
    assert "FAIL: private-literals" in output
    assert "private verboten literal in note.txt:2" in output
    assert STEM not in output
    assert _git(repo, env, "rev-list", "--count", "HEAD").stdout.strip() == "1"

    # Control: with the literal unstaged the same gate passes.
    _git(repo, env, "add", "note.txt")
    ok = _git(repo, env, "commit", "-m", "clean", check=False)
    assert "PASS: private-literals" in ok.stdout + ok.stderr
