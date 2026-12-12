"""Withheld-path rendering of private-literal and non-private-literal findings, plus hermetic fixture git.

Split from the former tests/test_repo_hygiene_registry_decision.py; helpers are in
repo_hygiene_registry_decision_lib.py.
"""
from __future__ import annotations

import os
import subprocess
import sys

from repo_hygiene_registry_decision_lib import (  # noqa: F401  (fixtures are imported by name)
    HYGIENE_PATH,
    STEM,
    _load_hygiene,
    _local_env_vars,
    _run_main,
    hostile_repo,
    isolated,
    leaking_repo,
)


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
