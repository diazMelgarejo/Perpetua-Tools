"""Shared fixtures and helpers for tests/test_repo_hygiene_paths*.py (synthetic markers only)."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parent.parent
HYGIENE_PATH = ROOT / "scripts" / "review" / "repo_hygiene.py"
# Assembled at run time so the tracked-address gate sees no literal in this file.
_LOOPBACK = ".".join(("127", "0", "0", "1"))
_ADDR_LINE = f"host {_LOOPBACK}\n"
BAD_WORKSPACE = "~zzsamplenouser/w"  # a ``~user`` that cannot exist: expanduser() raises RuntimeError


def _load() -> ModuleType:
    """Load scripts/review/repo_hygiene.py as a fresh module by file path."""
    spec = importlib.util.spec_from_file_location("repo_hygiene_paths_under_test", HYGIENE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def hygiene() -> ModuleType:
    """A fresh repo_hygiene module."""
    return _load()


@pytest.fixture
def git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Isolate Git config (quotePath on, fixed identity) and return the child environment."""
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = Codex\n\temail = codex@openai.com\n[core]\n\tquotePath = true\n",
        encoding="utf-8",
    )
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    for name in ("OPENCLAW_ROOT", "OPENCLAW_VERBOTEN_LITERALS", "GITHUB_ACTIONS",
                 "OPENCLAW_PRIVATE_LITERALS_REQUIRED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return dict(os.environ)


def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """Point the private-literal registry at ``text``."""
    registry = tmp_path / "registry.local"
    registry.write_text(text, encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))


def _git(repo: Path, *args: str) -> None:
    """Run ``git -C repo args`` and fail loudly."""
    subprocess.run(["git", "-C", str(repo), *args], check=True, stdout=subprocess.DEVNULL)


def _repo(tmp_path: Path) -> Path:
    """Create an empty repository under ``tmp_path``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    return repo


def _write(repo: Path, name: str, text: str = "x\n") -> None:
    """Write ``text`` to ``name`` under ``repo``, creating parents."""
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _commit_all(repo: Path) -> None:
    """Stage and commit everything (test repos only)."""
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")


def _status_text(hygiene: ModuleType, repo: Path, **kwargs: object) -> str:
    """Return the status summary lines joined."""
    return "\n".join(hygiene.report_status(repo, **kwargs))


def _seeded_redactor(hygiene: ModuleType, repo: Path) -> object:
    """A redactor that has already issued label 1 to an unrelated registered name.

    A scan that really uses it renders the next registered path as ``<withheld-path-2>``; a scan
    that quietly builds a fresh redactor would render ``<withheld-path-1>``.
    """
    gate = hygiene.private_literal_gate
    redactor = gate.PathRedactor(gate.load_registry(repo))
    assert redactor.show("zzsample-seed-first.txt") == "<withheld-path-1>"
    return redactor


def _run_cli(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the real script on ``repo`` capturing both streams."""
    return subprocess.run(
        [sys.executable, str(HYGIENE_PATH), str(repo)],
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _seeded_repo(tmp_path: Path) -> Path:
    """A throwaway repo holding one tracked file and no ancestor OpenClaw workspace."""
    repo = _repo(tmp_path)
    _write(repo, "doc.md", "ok\n")
    _git(repo, "add", "-A")
    return repo
