"""Registry decision: optional vs required mode, malformed registries and one parse per decision.

Split from the former tests/test_repo_hygiene_registry_decision.py; helpers are in
repo_hygiene_registry_decision_lib.py.
"""
from __future__ import annotations

from pathlib import Path

from repo_hygiene_registry_decision_lib import (  # noqa: F401  (fixtures are imported by name)
    STEM,
    WORD,
    _load_hygiene,
    isolated,
)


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
