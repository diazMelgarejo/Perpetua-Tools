"""check_memory_records validates staged (index) bytes, not worktree copies (invented records only).

Every case drives the real entry point, ``bash scripts/hooks/run_gates.sh memory-records``,
inside a scratch repository that holds the minimum fixture layout the checker needs.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COPIED = (
    "scripts/hooks/run_gates.sh",
    "scripts/hooks/check_memory_records.py",
    "scripts/hooks/memory_id_allowlist.json",
    ".agent/memory/cluster.py",
    ".agent/harness/text.py",
    ".agent/harness/salience.py",
)
SEMANTIC = ".agent/memory/semantic/lessons.jsonl"
CANDIDATE = ".agent/memory/candidates/rec.json"


def _git(repo: Path, *args: str, env: dict | None = None) -> str:
    """Run ``git -C repo args`` (optionally with extra env) and return stripped stdout."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
        env={**os.environ, **(env or {})},
    ).stdout.strip()


def _record(claim: str, **extra: object) -> str:
    """Return JSON text of an invented candidate whose id is sha256(claim)[:12]."""
    record = {
        "id": hashlib.sha256(claim.encode("utf-8")).hexdigest()[:12],
        "key": "k", "name": "n", "claim": claim, "status": "staged", "decisions": [],
    }
    record.update(extra)
    return json.dumps(record)


def _bad(claim: str) -> str:
    """Return JSON text of an invented candidate whose id is not a derivation of its claim."""
    return _record(claim, id="deadbeef0000")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch repo holding the checker, its imports and an empty candidates directory."""
    for name in subprocess.run(
        ["git", "rev-parse", "--local-env-vars"], check=True, capture_output=True, text=True
    ).stdout.split():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    work = tmp_path / "repo"
    work.mkdir()
    _git(work, "init", "-q")
    _git(work, "config", "user.name", "t")
    _git(work, "config", "user.email", "t@example.invalid")
    for rel in COPIED:
        dest = work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dest)
    (work / ".agent/memory/candidates").mkdir(parents=True, exist_ok=True)
    return work


def _gate(repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run the memory-records gate through run_gates.sh in ``repo``."""
    return subprocess.run(
        ["bash", "scripts/hooks/run_gates.sh", "memory-records"],
        cwd=repo, capture_output=True, text=True, check=False, env={**os.environ, **env},
    )


def _stage(repo: Path, rel: str, text: str, **env: str) -> Path:
    """Write ``text`` at ``rel`` in the worktree and stage it (into the ``env`` index when given)."""
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", rel, env=env)
    return path


def test_malformed_staged_record_corrected_only_in_worktree_is_refused(repo: Path) -> None:
    """A staged record with an invented id is refused even though the worktree copy is valid."""
    path = _stage(repo, CANDIDATE, _bad("Invented claim one."))
    path.write_text(_record("Invented claim one."), encoding="utf-8")
    result = _gate(repo)
    assert result.returncode == 1, result.stderr
    assert "not a memory-tooling derivation" in result.stderr


def test_valid_staged_record_broken_in_worktree_is_accepted(repo: Path) -> None:
    """A valid staged record passes although the worktree copy was since broken."""
    path = _stage(repo, CANDIDATE, _record("Invented claim two."))
    path.write_text("{ not json", encoding="utf-8")
    result = _gate(repo)
    assert result.returncode == 0, result.stderr


def test_malformed_staged_jsonl_fixed_only_in_worktree_is_refused(repo: Path) -> None:
    """A staged JSONL line that is not strict JSON is refused although the worktree is fixed."""
    path = _stage(repo, SEMANTIC, '{"a": 1, "a": 2}\n')
    path.write_text('{"a": 1}\n', encoding="utf-8")
    result = _gate(repo)
    assert result.returncode == 1, result.stderr
    assert "duplicate JSON key" in result.stderr


def test_alternate_index_bytes_are_the_ones_checked(repo: Path, tmp_path: Path) -> None:
    """With GIT_INDEX_FILE set, the alternate index (not the default one) decides the result."""
    alt = str(tmp_path / "alt-index")
    _stage(repo, CANDIDATE, _record("Invented claim three."))  # default index: valid
    _stage(repo, CANDIDATE, _bad("Invented claim three."), GIT_INDEX_FILE=alt)  # alternate: bad
    (repo / CANDIDATE).write_text(_record("Invented claim three."), encoding="utf-8")
    assert _gate(repo).returncode == 0
    refused = _gate(repo, GIT_INDEX_FILE=alt)
    assert refused.returncode == 1, refused.stderr
    assert "not a memory-tooling derivation" in refused.stderr


def test_alternate_index_valid_while_default_index_is_malformed(repo: Path, tmp_path: Path) -> None:
    """The inverse: a malformed default index is ignored when the alternate index is valid."""
    alt = str(tmp_path / "alt-index")
    _stage(repo, CANDIDATE, _bad("Invented claim four."))
    _stage(repo, CANDIDATE, _record("Invented claim four."), GIT_INDEX_FILE=alt)
    assert _gate(repo).returncode == 1
    assert _gate(repo, GIT_INDEX_FILE=alt).returncode == 0


def test_supersedes_target_is_resolved_from_index_blobs(repo: Path) -> None:
    """The validation corpus comes from the index: a superseded record deleted from disk still counts."""
    old = json.loads(_record("Invented old claim."))
    _stage(repo, ".agent/memory/candidates/old.json", json.dumps(old))
    _stage(repo, ".agent/memory/candidates/new.json",
           _record("Invented new claim.", supersedes=old["id"]))
    (repo / ".agent/memory/candidates/old.json").unlink()
    result = _gate(repo)
    assert result.returncode == 0, result.stderr



def test_path_selection_uses_gits_slashes_whatever_the_path_flavour(repo: Path) -> None:
    """With a Windows-style memory root the gate must still select files, never check nothing."""
    _stage(repo, CANDIDATE, _record("Invented claim for path selection."))
    code = (
        "import pathlib, sys; sys.path.insert(0, 'scripts/hooks'); import check_memory_records as c; "
        "c.MEMORY_ROOT = pathlib.PureWindowsPath(c.MEMORY_ROOT.as_posix()); "
        "print([p.as_posix() for p in c.staged_files()], len(c._indexed_candidate_oids()))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=repo, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == f"['{CANDIDATE}'] 1"
