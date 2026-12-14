"""PT integration tests for the canonical private-literal gate (orama-system owned).

Only synthetic sentinels are used (zzsample); no real private value appears here.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "git" / "private_literal_gate.py"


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
    """Run ``private_literal_gate.py --status`` in a fresh git repo and return the process."""
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return subprocess.run(
        [sys.executable, str(GATE), "--status", "--repo", str(repo)],
        capture_output=True, text=True, check=False, env=_env(tmp_path, registry, **extra),
    )


def test_status_configured(tmp_path):
    """A registry with two keys reports 'configured (2 keys)' and never echoes a value."""
    registry = tmp_path / "reg"
    registry.write_text("forbidden_attribution=zzsample\nverboten_word=zzsample\n", encoding="utf-8")
    result = _status(tmp_path, registry)
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: configured (2 keys)" in result.stderr
    assert "zzsample" not in result.stderr + result.stdout


def test_status_missing(tmp_path):
    """An absent registry reports 'missing' and exits 0 when not required."""
    result = _status(tmp_path, tmp_path / "absent")
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: missing" in result.stderr


def test_status_empty(tmp_path):
    """A registry holding only comments and blanks reports 'empty'."""
    registry = tmp_path / "reg"
    registry.write_text("# only a comment\n\n", encoding="utf-8")
    result = _status(tmp_path, registry)
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: empty" in result.stderr


def test_status_not_provisioned_in_ci(tmp_path):
    """In GitHub Actions a missing registry reports 'not provisioned (CI)' and exits 0."""
    result = _status(tmp_path, tmp_path / "absent", GITHUB_ACTIONS="true")
    assert result.returncode == 0, result.stderr
    assert "private-literal registry: not provisioned (CI)" in result.stderr


def test_required_mode_with_missing_registry_fails(tmp_path):
    """With the required env marker set, a missing registry exits 1 with an error."""
    result = _status(tmp_path, tmp_path / "absent", OPENCLAW_PRIVATE_LITERALS_REQUIRED="1")
    assert result.returncode == 1
    assert "private-literal registry: missing" in result.stderr
    assert "private literal registry missing or incomplete" in result.stderr


def test_required_mode_with_global_git_marker_fails(tmp_path):
    """The global git config marker alone makes a missing registry exit 1."""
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
    """Without a required marker a missing registry passes and prints no error."""
    result = _status(tmp_path, tmp_path / "absent")
    assert result.returncode == 0
    assert "private-literal registry: missing" in result.stderr
    assert "error:" not in result.stderr


def test_hygiene_entrypoint_prints_registry_status_and_fails_closed_when_required(tmp_path):
    """repo_hygiene.py prints the registry status and exits 1 when the registry is required but
    missing.
    """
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
