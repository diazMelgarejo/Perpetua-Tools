"""Behavioral tests for the ordinary .githooks/pre-commit path (fake values only).

The hook must scan the staged blob (what commit-tree records), check the episodic
log through --index, and use the same base rule as scripts/git/commit-clean.sh:
merge-base with origin/main, else HEAD with a stderr warning, else skip only the
episodic gate with a warning.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parents[1]
STEM = "zzmachinestem"
WORD = "zzsample"
OWNER = "zzowner-identity"
LOG = ".agent/memory/episodic/AGENT_LEARNINGS.jsonl"
COPIED = (
    ".githooks/pre-commit",
    "scripts/hooks/run_gates.sh",
    "scripts/review/check_episodic_append_only.py",
    "scripts/git/private_literal_gate.py",
    "scripts/git/check_bash32_compat.py",
    "scripts/review/identity_exempt_paths.txt",
)
STUB_MEMORY_RECORDS = "import sys\nsys.exit(0)\n"


def _git(repo: Path, *args: str) -> str:
    """Run ``git -C repo args`` and return its stripped stdout; raise on failure."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _local_env_vars() -> list[str]:
    """Names of every repository-local Git variable (what `git rev-parse --local-env-vars` prints)."""
    out = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"], check=True, capture_output=True, text=True
    ).stdout
    return out.split()


def _git_init(path: Path, object_format: str) -> subprocess.CompletedProcess[str]:
    """Run ``git init`` for ``object_format`` in ``path`` and return the completed process."""
    return subprocess.run(
        ["git", "-C", str(path), "init", "-q", f"--object-format={object_format}"],
        capture_output=True, text=True, check=False, env={**os.environ, "LC_ALL": "C"},
    )


def _format_unsupported(stderr: str, object_format: str) -> bool:
    """Recognize Git's primary C-locale diagnostic for the requested hash or init option."""
    first_line = stderr.partition("\n")[0]
    option = f"object-format={object_format}"
    return first_line in {
        f"error: unknown option `{option}'",
        f"error: unknown option '{option}'",
        f"fatal: unknown hash algorithm '{object_format}'",
        f"fatal: invalid value for '--object-format': '{object_format}'",
    }


def _init_repo(work: Path, object_format: str) -> None:
    """Initialize the fixture repository; a failure is a test failure, never a skip.

    The one exception: a non-default format (SHA-256) whose ``git init`` stderr says Git does not
    support that format. Disk, permission and configuration errors fail the test.
    """
    init = _git_init(work, object_format)
    if init.returncode == 0:
        return
    if object_format != "sha1" and _format_unsupported(init.stderr, object_format):
        pytest.skip(f"this git does not support the {object_format} object format")
    pytest.fail(f"git init ({object_format}) failed: {init.stderr.strip()}")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Path:
    """Fixture: an isolated git repo holding copies of the hook scripts and a fake literal registry.

    """
    # Before the first git command: an inherited GIT_DIR/GIT_INDEX_FILE (pytest run from a hook)
    # would otherwise point the fixture's git calls, and the hook subprocess, at the caller's repo.
    for name in _local_env_vars():
        monkeypatch.delenv(name, raising=False)
    for name in ("OPENCLAW_PRIVATE_LITERALS_REQUIRED", "OPENCLAW_ROOT", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    registry = tmp_path / "registry.local"
    registry.write_text(f"forbidden_attribution={STEM}\nverboten_word={WORD}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    work = tmp_path / "repo"
    work.mkdir()
    object_format = getattr(request, "param", "sha1")  # indirect parametrization selects sha256
    _init_repo(work, object_format)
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
    """Stage everything in ``repo`` and commit it as the baseline."""
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "fixture")


def _pre_commit(repo: Path) -> subprocess.CompletedProcess[str]:
    """Run the repo's .githooks/pre-commit with bash and return the completed process."""
    return subprocess.run(
        ["bash", str(repo / ".githooks/pre-commit")],
        cwd=repo, capture_output=True, text=True, env=os.environ, check=False,
    )


def test_staged_literal_removed_from_worktree_is_still_refused(repo: Path) -> None:
    """The hook scans the staged blob, so a literal deleted only from the worktree still fails."""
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
    """An episodic log rewrite that is staged but restored on disk is still refused."""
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
    """Without origin/main the episodic gate uses HEAD as base, warns on stderr, and passes."""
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
    """With no commit yet only the episodic gate is skipped; the literal gate still passes."""
    _git(repo, "add", "--all")  # nothing committed yet
    result = _pre_commit(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "skipping episodic append-only gate" in result.stderr
    assert "episodic-append-only" not in result.stdout
    assert "PASS: private-literal" in result.stdout


def test_hook_is_executable_in_the_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git records .githooks/pre-commit as executable (a Windows filesystem has no execute bit)."""
    # An inherited GIT_DIR (pytest run from a hook) would read another repository's index.
    for name in _local_env_vars():
        monkeypatch.delenv(name, raising=False)
    entry = _git(ROOT, "ls-files", "--stage", "--", ".githooks/pre-commit")
    assert entry.split()[0] == "100755", entry


def test_a_staged_bash4_line_is_refused(repo: Path) -> None:
    """A staged shell script using a bash 4 expansion fails the bash32 gate with file and line."""
    _commit_all(repo)
    (repo / "tool.sh").write_text('#!/usr/bin/env bash\nx="${1,,}"\n', encoding="utf-8")
    _git(repo, "add", "tool.sh")
    result = _pre_commit(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAIL: bash32" in result.stderr
    assert "tool.sh:2" in result.stderr


class Foreign(NamedTuple):
    """A foreign repository and its state captured before any other fixture ran."""

    path: Path
    baseline: tuple[bytes, bytes, str]


def _snapshot(other: Path) -> tuple[bytes, bytes, str]:
    """Capture the foreign repo's config, index and branch names to detect any change to it."""
    git_dir = other / ".git"
    return (
        (git_dir / "config").read_bytes(),
        (git_dir / "index").read_bytes() if (git_dir / "index").exists() else b"",
        "".join(sorted(p.name for p in (git_dir / "refs" / "heads").iterdir())),
    )


@pytest.fixture
def foreign_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Foreign:
    """A different repository that an inherited GIT_DIR points at, with its baseline snapshot.

    The baseline is taken here, before ``repo`` runs ``git init`` or ``git config``.
    """
    other = tmp_path / "foreign"
    other.mkdir()
    clean = {k: v for k, v in os.environ.items() if k not in _local_env_vars()}
    subprocess.run(["git", "-C", str(other), "init", "-q"], check=True, env=clean)
    baseline = _snapshot(other)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    return Foreign(other, baseline)


@pytest.fixture
def repo_under_foreign_git_dir(foreign_repo: Foreign, request: pytest.FixtureRequest) -> Path:
    """``repo`` set up strictly after ``foreign_repo``.

    Listing both as parameters would make them sibling fixtures, whose order pytest does not
    guarantee. Requesting ``repo`` in the body runs it only once ``foreign_repo`` (and its
    inherited GIT_DIR and baseline) already exists.
    """
    del foreign_repo  # requested only so that it is set up first
    return request.getfixturevalue("repo")


def test_inherited_git_dir_does_not_leak_into_the_fixture_or_hook(
    foreign_repo: Foreign, repo_under_foreign_git_dir: Path
) -> None:
    """An inherited GIT_DIR is not used by the fixture or hook and leaves the foreign repo
    unchanged from its pre-setup baseline.
    """
    repo = repo_under_foreign_git_dir
    _commit_all(repo)
    (repo / "notes.md").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "notes.md")
    result = _pre_commit(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "GIT_DIR" not in os.environ
    assert _snapshot(foreign_repo.path) == foreign_repo.baseline
    assert Path(_git(repo, "rev-parse", "--show-toplevel")).resolve() == repo.resolve()


# --- owner identity runs against the frozen staged blobs (needs canonical sync) ---------------


def _add_identity_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point the gate at a registry that also holds an invented ``owner_name``."""
    registry = tmp_path / "identity-registry.local"
    registry.write_text(
        f"forbidden_attribution={STEM}\nverboten_word={WORD}\nowner_name={OWNER}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))


def test_staged_owner_identity_removed_from_worktree_is_refused(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """NEEDS CANONICAL SYNC: a non-exempt blob holding the owner identity is refused although
    the worktree copy is clean.
    """
    _add_identity_registry(monkeypatch, tmp_path)
    _commit_all(repo)
    notes = repo / "notes.md"
    notes.write_text(f"clean\nby {OWNER}\n", encoding="utf-8")
    _git(repo, "add", "notes.md")
    notes.write_text("clean\n", encoding="utf-8")
    result = _pre_commit(repo)
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "FAIL: private-literal" in out
    assert "notes.md:2" in out
    assert OWNER not in out


def test_staged_owner_identity_in_an_exempt_path_passes(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """NEEDS CANONICAL SYNC: the same identity staged in an exempt path (.mailmap) is accepted."""
    _add_identity_registry(monkeypatch, tmp_path)
    _commit_all(repo)
    (repo / ".mailmap").write_text(f"{OWNER}\n", encoding="utf-8")
    _git(repo, "add", ".mailmap")
    result = _pre_commit(repo)
    assert result.returncode == 0, result.stdout + result.stderr


def _run_private_literal_route(repo: Path, trace: Path) -> subprocess.CompletedProcess[str]:
    """Drive the real dispatcher route (run_gates.sh private-literal) and trace every git call."""
    return subprocess.run(
        ["bash", str(repo / "scripts/hooks/run_gates.sh"), "private-literal"],
        cwd=repo, capture_output=True, text=True, check=False,
        env={**os.environ, "GIT_TRACE": str(trace)},
    )


def _stage_index_only(repo: Path, name: str, text: str, blob: Path) -> None:
    """Stage ``text`` as ``name`` without creating that file, via the scratch file ``blob``."""
    blob.write_bytes(text.encode("utf-8"))
    oid = _git(repo, "hash-object", "-w", str(blob))
    # Git for Windows refuses such names unless protectNTFS is off for this one command.
    _git(repo, "-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo", f"100644,{oid},{name}")


@pytest.mark.parametrize("repo", ["sha1", "sha256"], indirect=True)
def test_owner_identity_route_reads_staged_bytes_by_full_id_under_short_abbrev(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_gates.sh private-literal reads the staged exemption list and blobs by full object id.

    core.abbrev=4, a staged exemption list that differs from the worktree one, and unusual
    names (leading dash, space, newline): the staged list governs, staged bytes are scanned
    (the worktree copies are clean), output escapes the newline, and every ``cat-file blob``
    argument is a full-width id for the repository's object format (40 hex for SHA-1, 64 for SHA-256).
    """
    registry = tmp_path / "owner-registry.local"
    registry.write_text(
        f"forbidden_attribution={STEM}\nverboten_word={WORD}\nowner_name={OWNER}\n", encoding="utf-8"
    )
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    _commit_all(repo)
    _git(repo, "config", "core.abbrev", "4")
    exempt_list = repo / "scripts/review/identity_exempt_paths.txt"
    original_list = exempt_list.read_bytes()
    exempt_list.write_bytes(original_list + b"-lead.md\nsp ace.md\n")
    _git(repo, "add", "scripts/review/identity_exempt_paths.txt")
    exempt_list.write_bytes(original_list)  # worktree list exempts nothing; the staged one governs
    for name in ("-lead.md", "sp ace.md"):
        (repo / name).write_text(f"owner {OWNER}\n", encoding="utf-8")
        _git(repo, "add", "--", name)
        (repo / name).write_text("clean\n", encoding="utf-8")

    trace = tmp_path / "trace.log"
    clean = _run_private_literal_route(repo, trace)
    assert clean.returncode == 0, clean.stdout + clean.stderr

    odd = "nl\nname.md"
    _stage_index_only(repo, odd, f"owner {OWNER}\n", tmp_path / "odd-blob")
    try:
        (repo / odd).write_text("clean\n", encoding="utf-8")
    except OSError:
        pass  # Windows cannot hold this name on disk; the index entry is what the gate reads
    trace.write_text("", encoding="utf-8")
    refused = _run_private_literal_route(repo, trace)
    out = refused.stdout + refused.stderr
    assert refused.returncode == 1, out
    assert "nl\\nname.md:1" in out
    assert "\nname.md" not in out
    assert OWNER not in out and "-lead.md:" not in out and "sp ace.md:" not in out

    blob_ids = [
        line.split()[-1] for line in trace.read_text(encoding="utf-8").splitlines()
        if " cat-file blob " in line
    ]
    assert len(blob_ids) >= 4, blob_ids  # exemption list plus the three staged blobs
    width = len(_git(repo, "rev-parse", "HEAD"))  # the real full-ID width of this repo's format
    assert width == {"sha1": 40, "sha256": 64}[_git(repo, "rev-parse", "--show-object-format")]
    assert all(len(blob_id) == width for blob_id in blob_ids), blob_ids


def test_failed_sha1_init_is_a_failure_not_a_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken ``git init`` for the default SHA-1 fixture fails the test instead of skipping it."""
    broken = subprocess.CompletedProcess([], 128, stdout="", stderr="fatal: simulated failure")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: broken)
    with pytest.raises(pytest.fail.Exception, match="simulated failure"):
        _init_repo(tmp_path, "sha1")


@pytest.mark.parametrize("stderr", [
    "error: unknown option `object-format=sha256'",
    "fatal: unknown hash algorithm 'sha256'",
    "fatal: invalid value for '--object-format': 'sha256'",
])
def test_sha256_is_skipped_when_git_reports_the_format_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    """SHA-256 skips only when ``git init`` itself says the object format is unsupported."""
    unsupported = subprocess.CompletedProcess([], 129, stdout="", stderr=stderr)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: unsupported)
    with pytest.raises(pytest.skip.Exception):
        _init_repo(tmp_path, "sha256")


@pytest.mark.parametrize("stderr", [
    "fatal: cannot mkdir /no/such/dir: Permission denied",
    "fatal: could not create work tree dir 'repo': No space left on device",
    "fatal: bad config line 1 in file /tmp/empty-gitconfig",
    "error: unknown option `unrelated'\nusage: git init [--object-format=<format>]",
    "fatal: unknown hash algorithm 'sha999'",
])
def test_sha256_io_and_config_errors_fail_instead_of_skipping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    """A disk, permission or configuration error during SHA-256 init fails the test."""
    broken = subprocess.CompletedProcess([], 128, stdout="", stderr=stderr)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: broken)
    with pytest.raises(pytest.fail.Exception, match="git init \\(sha256\\) failed"):
        _init_repo(tmp_path, "sha256")


def test_unsupported_format_message_never_excuses_sha1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default SHA-1 fixture fails even when Git's message looks like an unsupported format."""
    odd = subprocess.CompletedProcess([], 128, stdout="", stderr="fatal: unknown hash algorithm 'sha1'")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: odd)
    with pytest.raises(pytest.fail.Exception):
        _init_repo(tmp_path, "sha1")


def test_sha256_init_reports_bad_config_in_object_format_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real configuration failure retains its diagnostic even when its path names the option."""
    for name in _local_env_vars():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    directory = tmp_path / "object-format"
    directory.mkdir()
    config = directory / "broken.config"
    config.write_text("[unterminated\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    with pytest.raises(pytest.fail.Exception, match="bad config line"):
        _init_repo(directory, "sha256")
