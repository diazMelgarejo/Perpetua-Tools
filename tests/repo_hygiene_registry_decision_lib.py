"""Shared helpers and fixtures for tests/test_repo_hygiene_registry_decision_*.py (synthetic values only).

The fixtures are plain (not autouse); each suite imports the ones it needs explicitly.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
HYGIENE_PATH = ROOT / "scripts" / "review" / "repo_hygiene.py"
STEM = "zzmachinestem"
WORD = "zzsample"


def _load_hygiene():
    """Import scripts/review/repo_hygiene.py as a fresh module."""
    spec = importlib.util.spec_from_file_location("repo_hygiene_registry_decision", HYGIENE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _local_env_vars() -> list[str]:
    """Names of every repository-local Git variable (`git rev-parse --local-env-vars`)."""
    out = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"], check=True, capture_output=True, text=True
    ).stdout
    return out.split()


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No operator marker, no repo-local git variables, no global git config or registry.

    Clears every repository-local Git variable before any fixture git call (an inherited
    GIT_DIR or GIT_INDEX_FILE would otherwise redirect init/add/commit to the caller's repo).
    Returns tmp_path.
    """
    for name in _local_env_vars():
        monkeypatch.delenv(name, raising=False)
    for name in ("OPENCLAW_PRIVATE_LITERALS_REQUIRED", "OPENCLAW_VERBOTEN_LITERALS", "OPENCLAW_ROOT",
                 "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    empty = tmp_path / "global.gitconfig"
    empty.touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _git(repo: Path, *args: str) -> None:
    """Run ``git -C repo args`` and raise on failure."""
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def leaking_repo(isolated, monkeypatch) -> Path:
    """A committed repo whose tracked paths carry the registered machine stem and the literal."""
    registry = isolated / "registry.local"
    registry.write_text(f"forbidden_attribution={STEM}\nverboten_word={WORD}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    repo = isolated / "repo"
    (repo / "dir").mkdir(parents=True)
    (repo / "dir" / f"{STEM}-notes.md").write_text(f"host {STEM}\n", encoding="utf-8")
    (repo / "dir" / "plain.md").write_text(f"host {STEM}\n", encoding="utf-8")
    (repo / ".agent").mkdir()
    (repo / ".agent" / f"{STEM}-memo.md").write_text(f"host {STEM}\n", encoding="utf-8")
    (repo / ".agent" / "plain.md").write_text(f"host {STEM}\n", encoding="utf-8")
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "fixture")
    return repo


def _run_main(hygiene: ModuleType, repo: Path, monkeypatch, capsys) -> tuple[int, str]:
    """Run ``hygiene.main()`` on ``repo`` and return (exit code, stdout + stderr)."""
    monkeypatch.setattr(sys, "argv", ["repo_hygiene.py", str(repo)])
    code = hygiene.main()
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def _odd_name_repo(isolated: Path, monkeypatch) -> tuple[Path, list[str]]:
    """Build a repo whose tracked names hold a quote, a newline and a non-UTF-8 byte.

    Returns (repo, escaped display fragments the ordinary names must show as).
    """
    registry = isolated / "registry.local"
    registry.write_text(f"forbidden_attribution={STEM}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    repo = isolated / "odd"
    (repo / "dir").mkdir(parents=True)
    names: list[bytes] = [
        f'dir/{STEM}"q.md'.encode(), b'dir/pl"ain.md', b"dir/nl\nplain.md", b"dir/bad\xffplain.md",
    ]
    for raw in names:
        try:
            (repo / os.fsdecode(raw)).write_text(f"host {STEM}\n", encoding="utf-8")
        except OSError:
            pytest.skip("filesystem cannot hold this tracked filename")
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "fixture")
    return repo, ['dir/pl"ain.md:1', "dir/nl\\nplain.md:1", "dir/bad\\xffplain.md:1"]


def _hostile_content() -> str:
    """Lines that trip several non-private-literal checks (built at runtime, never literal here)."""
    return "\n".join([
        "see " + "/ho" + "me/" + "realperson" + "/project",
        "key AI" + "za" + "A" * 24,
        "bidi " + chr(0x202E) + " end",
        "mojibake " + chr(0xC3) + chr(0xA9),
        "",
    ])


@pytest.fixture
def hostile_repo(isolated, monkeypatch) -> Path:
    """A repo whose registered-stem file and ordinary file both carry non-private-literal findings."""
    registry = isolated / "registry.local"
    registry.write_text(f"forbidden_attribution={STEM}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    repo = isolated / "repo"
    (repo / "dir").mkdir(parents=True)
    for name in (f"{STEM}-notes.md", "plain.md"):
        (repo / "dir" / name).write_text(_hostile_content(), encoding="utf-8")
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "fixture")
    # A staged private-range address (prohibited-address scan) and an untracked stem file (status).
    (repo / "dir" / f"{STEM}-notes.md").write_text(
        _hostile_content() + "host " + ".".join(["10", "1", "2", "3"]) + "\n", encoding="utf-8"
    )
    _git(repo, "add", f"dir/{STEM}-notes.md")
    (repo / "dir" / f"{STEM}-untracked.txt").write_text("x\n", encoding="utf-8")
    return repo
