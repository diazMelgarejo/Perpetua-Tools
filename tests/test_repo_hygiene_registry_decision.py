"""PT hygiene adapters over the canonical private-literal gate (synthetic values only).

Covers the shared registry decision (a malformed supplied registry fails even in optional
mode, one parse per decision) and the withheld-path rendering of every private-literal
finding in scripts/review/repo_hygiene_core.py.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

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


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No operator marker, no global git config, no inherited registry: returns tmp_path."""
    for name in ("OPENCLAW_PRIVATE_LITERALS_REQUIRED", "OPENCLAW_VERBOTEN_LITERALS", "OPENCLAW_ROOT",
                 "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    empty = tmp_path / "global.gitconfig"
    empty.touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_malformed_supplied_registry_is_an_error_in_optional_mode(isolated, monkeypatch):
    """A syntax error in a supplied registry fails the hygiene run even when not required."""
    registry = isolated / "registry.local"
    registry.write_text('forbidden_attribution="abc"x\n', encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    hygiene = _load_hygiene()

    errors = hygiene.private_literal_registry_errors(isolated)

    assert len(errors) == 1
    assert "syntax" in errors[0]
    assert "abc" not in errors[0]


def test_absent_registry_is_no_error_in_optional_mode(isolated, monkeypatch):
    """An absent registry stays a non-error when the gate is not required."""
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(isolated / "absent.local"))
    assert _load_hygiene().private_literal_registry_errors(isolated) == []


def test_empty_registry_is_no_error_in_optional_mode(isolated, monkeypatch):
    """A registry with only comments stays a non-error when the gate is not required."""
    registry = isolated / "registry.local"
    registry.write_text("# nothing yet\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    assert _load_hygiene().private_literal_registry_errors(isolated) == []


def test_unprovisioned_fork_ci_is_no_error(isolated, monkeypatch):
    """A missing registry in GitHub Actions (fork CI) is not an error when not required."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert _load_hygiene().private_literal_registry_errors(isolated) == []


def test_required_mode_still_fails_on_an_absent_registry(isolated, monkeypatch):
    """The required marker keeps failing closed on an absent registry."""
    monkeypatch.setenv("OPENCLAW_PRIVATE_LITERALS_REQUIRED", "1")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(isolated / "absent.local"))
    assert len(_load_hygiene().private_literal_registry_errors(isolated)) == 1


def test_one_registry_parse_per_decision(isolated, monkeypatch):
    """The decision parses the registry exactly once."""
    registry = isolated / "registry.local"
    registry.write_text(f"forbidden_attribution={STEM}\nverboten_word={WORD}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    hygiene = _load_hygiene()
    calls: list[Path | None] = []
    real = hygiene.private_literal_gate.load_registry

    def counting(root=None):
        """Count each registry parse and delegate."""
        calls.append(root)
        return real(root)

    monkeypatch.setattr(hygiene.private_literal_gate, "load_registry", counting)

    assert hygiene.private_literal_registry_errors(isolated) == []
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Withheld paths
# ---------------------------------------------------------------------------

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
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "fixture")
    return repo


def test_tracked_finding_withholds_a_matching_path(leaking_repo):
    """A tracked-file finding on a path that matches the registry is withheld whole."""
    hygiene = _load_hygiene()
    files = [f"dir/{STEM}-notes.md", "dir/plain.md"]

    errors = hygiene.scan_private_verboten_literals(leaking_repo, files)

    assert len(errors) == 2
    joined = "\n".join(errors)
    assert STEM not in joined
    assert "<withheld-path-1>:1" in errors[0]
    assert "dir/plain.md" not in joined or "dir/plain.md:1" in errors[1]


def test_agent_surface_finding_withholds_a_matching_path(leaking_repo):
    """An .agent finding on a path that matches the registry is withheld whole."""
    hygiene = _load_hygiene()

    errors = hygiene.scan_agent_private_surface(leaking_repo, [f".agent/{STEM}-memo.md"])

    assert len(errors) == 1
    assert STEM not in errors[0]
    assert "<withheld-path-" in errors[0]


def test_one_redactor_per_invocation_gives_stable_labels(leaking_repo):
    """The same withheld path keeps the same label across the two scans of one run."""
    hygiene = _load_hygiene()
    redactor = hygiene.private_literal_gate.PathRedactor(
        hygiene.private_literal_gate.load_registry(leaking_repo)
    )
    path = f"dir/{STEM}-notes.md"

    first = hygiene.scan_private_verboten_literals(leaking_repo, [path], redactor=redactor)
    second = hygiene.scan_private_verboten_literals(leaking_repo, [path], redactor=redactor)

    assert first == second
    assert "<withheld-path-1>" in first[0]


def test_full_hygiene_run_never_prints_the_machine_stem(leaking_repo):
    """End to end: scripts/review/repo_hygiene.py withholds the path and never prints the stem."""
    result = subprocess.run(
        [sys.executable, str(HYGIENE_PATH), str(leaking_repo)],
        capture_output=True, text=True, check=False, env=os.environ,
    )
    out = result.stdout + result.stderr

    assert result.returncode == 1, out
    assert "<withheld-path-" in out
    assert STEM not in out
    assert "dir/plain.md:1" in out
