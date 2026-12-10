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
    (repo / ".agent" / "plain.md").write_text(f"host {STEM}\n", encoding="utf-8")
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "fixture")
    return repo


def test_tracked_finding_withholds_a_matching_path(leaking_repo):
    """A tracked-file finding on a path matching the registry is withheld; an ordinary path stays."""
    hygiene = _load_hygiene()
    files = [f"dir/{STEM}-notes.md", "dir/plain.md"]

    errors = hygiene.scan_private_verboten_literals(leaking_repo, files)

    assert len(errors) == 2
    joined = "\n".join(errors)
    assert STEM not in joined
    assert "<withheld-path-1>:1" in joined
    assert "dir/plain.md:1" in joined


def test_agent_surface_finding_withholds_a_matching_path(leaking_repo):
    """An .agent finding on a matching path is withheld whole; an ordinary .agent path stays visible."""
    hygiene = _load_hygiene()

    errors = hygiene.scan_agent_private_surface(
        leaking_repo, [f".agent/{STEM}-memo.md", ".agent/plain.md"]
    )

    assert len(errors) == 2
    joined = "\n".join(errors)
    assert STEM not in joined
    assert "<withheld-path-1>:1" in joined
    assert ".agent/plain.md:1" in joined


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


# ---------------------------------------------------------------------------
# Hermetic fixture: an inherited index must never be touched
# ---------------------------------------------------------------------------

def test_fixture_git_never_touches_an_inherited_external_index(
    tmp_path_factory, monkeypatch, request
):
    """With GIT_INDEX_FILE exported before setup, the external index is byte-identical afterward."""
    other = tmp_path_factory.mktemp("other-repo")
    clean_env = {k: v for k, v in os.environ.items() if k not in _local_env_vars()}
    for args in (("init", "-q"), ("config", "user.name", "t"), ("config", "user.email", "t@e.invalid")):
        subprocess.run(["git", "-C", str(other), *args], check=True, capture_output=True, env=clean_env)
    (other / "sentinel.txt").write_text("sentinel\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(other), "add", "sentinel.txt"], check=True,
                   capture_output=True, env=clean_env)
    external = tmp_path_factory.mktemp("external") / "index"
    external.write_bytes((other / ".git" / "index").read_bytes())
    before = external.read_bytes()
    entries_before = subprocess.run(
        ["git", "ls-files", "--stage"], check=True, capture_output=True, text=True,
        env={**clean_env, "GIT_INDEX_FILE": str(external), "GIT_DIR": str(other / ".git")},
    ).stdout
    monkeypatch.setenv("GIT_INDEX_FILE", str(external))

    request.getfixturevalue("leaking_repo")  # init, config, add and commit run under the poisoned env

    assert external.read_bytes() == before
    entries_after = subprocess.run(
        ["git", "ls-files", "--stage"], check=True, capture_output=True, text=True,
        env={**clean_env, "GIT_INDEX_FILE": str(external), "GIT_DIR": str(other / ".git")},
    ).stdout
    assert entries_after == entries_before
    assert "sentinel.txt" in entries_after


# ---------------------------------------------------------------------------
# One registry snapshot per invocation
# ---------------------------------------------------------------------------

def _run_main(hygiene: ModuleType, repo: Path, monkeypatch, capsys) -> tuple[int, str]:
    """Run ``hygiene.main()`` on ``repo`` and return (exit code, stdout + stderr)."""
    monkeypatch.setattr(sys, "argv", ["repo_hygiene.py", str(repo)])
    code = hygiene.main()
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def test_main_loads_the_registry_once_per_invocation(leaking_repo, monkeypatch, capsys):
    """main() parses the registry exactly once; validation, both scans and redaction share it."""
    hygiene = _load_hygiene()
    calls: list[object] = []
    real = hygiene.private_literal_gate.load_registry

    def counting(root=None):
        """Count each registry parse and delegate."""
        calls.append(root)
        return real(root)

    monkeypatch.setattr(hygiene.private_literal_gate, "load_registry", counting)

    code, out = _run_main(hygiene, leaking_repo, monkeypatch, capsys)

    assert code == 1, out
    assert len(calls) == 1, calls
    assert "dir/plain.md:1" in out and ".agent/plain.md:1" in out


def test_registry_rewritten_after_validation_does_not_change_matching_or_reporting(
    leaking_repo, isolated, monkeypatch, capsys
):
    """A registry rewritten between validation and the scans is ignored: the first snapshot rules."""
    hygiene = _load_hygiene()
    registry_file = isolated / "registry.local"
    real = hygiene.private_literal_gate.registry_decision

    def decide_then_rewrite(*args, **kwargs):
        """Validate against the snapshot, then replace the file on disk with an unrelated registry."""
        result = real(*args, **kwargs)
        registry_file.write_text("forbidden_attribution=zzunrelated\n", encoding="utf-8")
        return result

    monkeypatch.setattr(hygiene.private_literal_gate, "registry_decision", decide_then_rewrite)

    code, out = _run_main(hygiene, leaking_repo, monkeypatch, capsys)

    assert code == 1, out
    assert STEM not in out
    assert "<withheld-path-" in out  # redaction still follows the first snapshot
    assert "dir/plain.md:1" in out and ".agent/plain.md:1" in out  # matching too


def test_scans_given_a_registry_never_reload_it(leaking_repo, monkeypatch):
    """A scan handed a Registry snapshot uses it and never re-reads the file."""
    hygiene = _load_hygiene()
    snapshot = hygiene.private_literal_gate.load_registry(leaking_repo)
    monkeypatch.setattr(
        hygiene.private_literal_gate, "load_registry",
        lambda root=None: pytest.fail("registry reloaded"),
    )
    monkeypatch.setattr(
        hygiene.private_literal_gate, "private_literal_values",
        lambda key, root=None: pytest.fail("registry reloaded"),
    )

    repo_wide = hygiene.scan_private_verboten_literals(leaking_repo, ["dir/plain.md"], registry=snapshot)
    agent = hygiene.scan_agent_private_surface(leaking_repo, [".agent/plain.md"], registry=snapshot)

    assert repo_wide and agent


def test_standalone_scans_load_the_registry_once_each(leaking_repo, monkeypatch):
    """Called without a snapshot, each scan loads the registry exactly once at entry."""
    hygiene = _load_hygiene()
    calls: list[object] = []
    real = hygiene.private_literal_gate.load_registry

    def counting(root=None):
        """Count each registry parse and delegate."""
        calls.append(root)
        return real(root)

    monkeypatch.setattr(hygiene.private_literal_gate, "load_registry", counting)

    hygiene.scan_private_verboten_literals(leaking_repo, ["dir/plain.md", f"dir/{STEM}-notes.md"])
    assert len(calls) == 1
    hygiene.scan_agent_private_surface(leaking_repo, [".agent/plain.md", f".agent/{STEM}-memo.md"])
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# NUL-safe tracked paths
# ---------------------------------------------------------------------------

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


def test_tracked_files_are_raw_nul_split_paths(isolated, monkeypatch):
    """tracked_files returns the true on-disk names, not Git's quoted display form."""
    repo, _ = _odd_name_repo(isolated, monkeypatch)
    hygiene = _load_hygiene()

    files = hygiene.tracked_files(repo)

    assert f'dir/{STEM}"q.md' in files
    assert "dir/nl\nplain.md" in files
    assert os.fsdecode(b"dir/bad\xffplain.md") in files
    assert all((repo / rel).is_file() for rel in files)


def test_tracked_files_fails_closed_when_git_cannot_enumerate(tmp_path, monkeypatch):
    """A directory git cannot enumerate raises instead of yielding a clean (empty) scan."""
    for name in _local_env_vars():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    hygiene = _load_hygiene()

    with pytest.raises(RuntimeError):
        hygiene.tracked_files(tmp_path)


def test_odd_filenames_are_detected_and_displayed_safely(isolated, monkeypatch):
    """The hygiene entry point finds literals inside files named with a quote, newline, bad byte."""
    repo, expected = _odd_name_repo(isolated, monkeypatch)

    result = subprocess.run(
        [sys.executable, str(HYGIENE_PATH), str(repo)],
        capture_output=True, check=False, env=os.environ,
    )
    out = (result.stdout + result.stderr).decode("utf-8", errors="strict")

    assert result.returncode == 1, out
    assert STEM not in out
    assert "<withheld-path-1>:1" in out  # the sensitive quoted name is withheld whole
    for fragment in expected:
        assert fragment in out, (fragment, out)
    assert "\nplain.md" not in out.replace("\\nplain.md", "")  # no raw newline inside a name
    assert b"\xff" not in (result.stdout + result.stderr)  # no raw undecodable byte printed


# ---------------------------------------------------------------------------
# Withheld paths in every non-private-literal message
# ---------------------------------------------------------------------------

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


def test_every_path_message_withholds_a_matching_path(hostile_repo, monkeypatch, capsys):
    """Through main(): personal-path, BiDi, mojibake, secret, address and status lines withhold the stem."""
    code, out = _run_main(_load_hygiene(), hostile_repo, monkeypatch, capsys)

    assert code == 1, out
    assert STEM not in out
    for message in (
        "personal absolute path in tracked file",
        "BiDi control char in tracked file",
        "UTF-8 mojibake in tracked file",
        "tracked secret pattern",
        "prohibited private-range literal",
    ):
        withheld = [line for line in out.splitlines() if message in line and "<withheld-path-" in line]
        plain = [line for line in out.splitlines() if message in line and "dir/plain.md" in line]
        assert withheld, f"{message}: {out}"
        if message != "prohibited private-range literal":
            assert plain, f"{message}: {out}"
    assert any(line.startswith("INFO:") or "<withheld-path-" in line for line in out.splitlines())


def test_hostile_run_through_the_real_entry_point_never_prints_the_stem(hostile_repo):
    """The command line entry point withholds the path from every message, status included."""
    result = subprocess.run(
        [sys.executable, str(HYGIENE_PATH), str(hostile_repo)],
        capture_output=True, text=True, check=False, env=os.environ,
    )
    out = result.stdout + result.stderr

    assert result.returncode == 1, out
    assert STEM not in out
    assert "<withheld-path-" in out
    assert "dir/plain.md:1" in out


def test_standalone_scans_build_their_own_redactor(hostile_repo):
    """Each path-printing scan called without a redactor still withholds a registered path."""
    hygiene = _load_hygiene()
    files = [f"dir/{STEM}-notes.md", "dir/plain.md"]

    for scan in (
        hygiene.scan_personal_paths,
        hygiene.scan_bidi_controls,
        hygiene.scan_mojibake,
        hygiene.scan_tracked_secrets,
    ):
        errors = scan(hostile_repo, files)
        assert len(errors) == 2, scan.__name__
        joined = "\n".join(errors)
        assert STEM not in joined, scan.__name__
        assert "<withheld-path-1>:" in joined, scan.__name__
        assert "dir/plain.md:" in joined, scan.__name__

    staged = hygiene.scan_staged_prohibited_address_literals(hostile_repo)
    assert staged and STEM not in "\n".join(staged)
    assert "<withheld-path-" in staged[0]
    status = "\n".join(hygiene.report_status(hostile_repo))
    assert STEM not in status
    assert "<withheld-path-" in status
