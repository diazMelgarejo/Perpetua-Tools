"""One registry snapshot per invocation: main() and the standalone scans never reload it.

Split from the former tests/test_repo_hygiene_registry_decision.py; helpers are in
repo_hygiene_registry_decision_lib.py.
"""
from __future__ import annotations


import pytest
from repo_hygiene_registry_decision_lib import (  # noqa: F401  (fixtures are imported by name)
    STEM,
    _load_hygiene,
    _run_main,
    isolated,
    leaking_repo,
)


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
