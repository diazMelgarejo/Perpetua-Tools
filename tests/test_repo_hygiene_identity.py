"""Forbidden identity tokens, topology exemptions, owner-email redaction and private verboten literals.

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

import os
from pathlib import Path

from repo_hygiene_lib import (
    load_repo_hygiene,
)


# ---------------------------------------------------------------------------
# scan_forbidden_identity
# ---------------------------------------------------------------------------
def test_forbidden_identity_token_is_blocked(tmp_path):
    """A tracked file holding a forbidden identity token is reported by name."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "notes.md"
    # Build token at runtime to avoid triggering the hygiene scan on THIS file.
    token = "Lawrence " + "Melgarejo"
    doc.write_text(f"Author: {token}\n", encoding="utf-8")

    errors = repo_hygiene.scan_forbidden_identity(tmp_path, ["notes.md"])

    assert len(errors) == 1
    assert "notes.md" in errors[0]


def test_forbidden_identity_exception_is_exempt(tmp_path):
    """A forbidden identity token inside .mailmap is not reported."""
    repo_hygiene = load_repo_hygiene()
    mailmap = tmp_path / ".mailmap"
    token = "Lawrence " + "Melgarejo"
    mailmap.write_text(f"{token} <old@email.com>\n", encoding="utf-8")

    errors = repo_hygiene.scan_forbidden_identity(tmp_path, [".mailmap"])

    assert errors == []


def test_path_hygiene_source_exempt_from_own_topology_pattern(tmp_path, monkeypatch):
    """Regression: .agent/memory/path_hygiene.py's own source (comment and
    regex definition) legitimately contains the literal /tmp/ pattern it
    exists to redact elsewhere -- it must not trip its own scanner. This
    exact self-reference broke CI after adding /tmp/ coverage to the
    sanitizer."""
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / "verboten.local"
    literals.write_text("local_path_fragment=/tmp/\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(literals))

    real_source = Path(".agent/memory/path_hygiene.py").resolve()
    agent_dir = tmp_path / ".agent" / "memory"
    agent_dir.mkdir(parents=True)
    target = agent_dir / "path_hygiene.py"
    target.write_text(real_source.read_text(encoding="utf-8"), encoding="utf-8")

    errors = repo_hygiene.scan_agent_private_surface(
        tmp_path, [".agent/memory/path_hygiene.py"]
    )

    assert errors == []


def test_topology_token_exemption_does_not_hide_real_leaks(tmp_path, monkeypatch):
    """Regression: the self-exemption must be scoped to the specific
    documenting files only -- an actual /tmp/ leak in an unrelated tracked
    .agent file must still be caught."""
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / "verboten.local"
    literals.write_text("local_path_fragment=/tmp/\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(literals))

    agent_dir = tmp_path / ".agent" / "memory" / "semantic"
    agent_dir.mkdir(parents=True)
    lessons = agent_dir / "lessons.jsonl"
    lessons.write_text(
        '{"claim": "described in /tmp/some-real-leak.md"}\n', encoding="utf-8"
    )

    errors = repo_hygiene.scan_agent_private_surface(
        tmp_path, [".agent/memory/semantic/lessons.jsonl"]
    )

    assert len(errors) == 1


def test_agent_memory_owner_gmail_identity_is_blocked(tmp_path, monkeypatch):
    """A registered owner email in an .agent memory file is reported as a private verboten literal.

    """
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / "verboten.local"
    private_email = "private.owner@example.invalid"
    literals.write_text(
        f"owner_gmail={private_email}\nowner_name=Private.Owner\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(literals))
    memory = tmp_path / ".agent" / "memory" / "episodic" / "AGENT_LEARNINGS.jsonl"
    memory.parent.mkdir(parents=True)
    memory.write_text(f'{{"author":"{private_email}"}}\n', encoding="utf-8")

    errors = repo_hygiene.scan_private_verboten_literals(
        tmp_path, [".agent/memory/episodic/AGENT_LEARNINGS.jsonl"]
    )

    assert len(errors) == 1
    assert "private verboten literal in tracked file" in errors[0]


def test_private_verboten_literals_are_blocked_case_insensitively(tmp_path, monkeypatch):
    """Registered email, name and attribution literals are matched case-insensitively across tracked
    files.
    """
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / "verboten.local"
    private_email = "private.owner@example.invalid"
    private_name = "Private.Owner"
    forbidden_attr = "Blocked.Attribution@example.invalid"
    literals.write_text(
        f"owner_gmail={private_email}\n"
        f"owner_name={private_name}\n"
        f"forbidden_attribution={forbidden_attr}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(literals))
    contributing = tmp_path / "CONTRIBUTING.md"
    contributing.write_text(f"Use {private_email.upper()}\n", encoding="utf-8")
    template = tmp_path / ".github" / "pull_request_template.md"
    template.parent.mkdir()
    template.write_text(
        f"Do not use {private_name.lower()} or {forbidden_attr.upper()}\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_private_verboten_literals(
        tmp_path, ["CONTRIBUTING.md", ".github/pull_request_template.md"]
    )

    assert len(errors) == 2
    assert any("CONTRIBUTING.md" in error for error in errors)
    assert any(".github/pull_request_template.md" in error for error in errors)


def test_owner_gmail_redaction_rule_allows_mechanical_allowlists(tmp_path, monkeypatch):
    """Only the exact owner line in AUTHORIZED_CONTRIBUTORS.md is exempt; the email elsewhere is
    reported.
    """
    repo_hygiene = load_repo_hygiene()
    private_email = "private.owner@example.invalid"
    literals = tmp_path / ".cursor-private-literals"
    literals.write_text(f"owner_gmail={private_email}\n", encoding="utf-8")

    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(literals))
    # The approved mechanical format: AUTHORIZED_CONTRIBUTORS.md's own
    # canonical identity line. Must be exempt.
    allowlisted = tmp_path / ".github" / "AUTHORIZED_CONTRIBUTORS.md"
    allowlisted.parent.mkdir(parents=True)
    allowlisted.write_text(f"cyre <{private_email}>\n", encoding="utf-8")

    # An ordinary occurrence elsewhere must still be blocked -- this is
    # the assertion that was missing before, which is what let the prior
    # version of this test pass vacuously (tokens was always empty).
    ordinary = tmp_path / "NOTES.md"
    ordinary.write_text(f"contact: {private_email}\n", encoding="utf-8")

    allowlisted_errors = repo_hygiene.scan_private_verboten_literals(
        tmp_path, [".github/AUTHORIZED_CONTRIBUTORS.md"]
    )
    ordinary_errors = repo_hygiene.scan_private_verboten_literals(
        tmp_path, ["NOTES.md"]
    )

    assert allowlisted_errors == []
    assert len(ordinary_errors) == 1


def test_private_literal_values_preserves_internal_whitespace(tmp_path):
    """Regression: a spaced owner name like 'Private Owner' must survive
    parsing intact, not get collapsed to 'PrivateOwner' -- only leading/
    trailing whitespace should be trimmed."""
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / ".verboten-literals.local"
    literals.write_text("owner_name =  Private Owner Name  \n", encoding="utf-8")

    old = os.environ.get("OPENCLAW_VERBOTEN_LITERALS")
    os.environ["OPENCLAW_VERBOTEN_LITERALS"] = str(literals)
    try:
        values = repo_hygiene.private_literal_values(tmp_path, "owner_name")
    finally:
        if old is None:
            os.environ.pop("OPENCLAW_VERBOTEN_LITERALS", None)
        else:
            os.environ["OPENCLAW_VERBOTEN_LITERALS"] = old

    assert values == ["Private Owner Name"]


def test_allowlist_scoped_to_owner_gmail_only_not_owner_name(tmp_path):
    """Regression: the AUTHORIZED_CONTRIBUTORS.md mechanical allowlist must
    exempt only the owner_gmail token, never owner_name or
    forbidden_attribution, even inside that same allowlisted file."""
    repo_hygiene = load_repo_hygiene()
    private_email = "private.owner@example.invalid"
    private_name = "Private Owner Name"
    literals = tmp_path / ".verboten-literals.local"
    literals.write_text(
        f"owner_gmail={private_email}\nowner_name={private_name}\n", encoding="utf-8"
    )

    old = os.environ.get("OPENCLAW_VERBOTEN_LITERALS")
    os.environ["OPENCLAW_VERBOTEN_LITERALS"] = str(literals)
    try:
        allowlisted = tmp_path / ".github" / "AUTHORIZED_CONTRIBUTORS.md"
        allowlisted.parent.mkdir(parents=True)
        # Canonical exempt line, plus the owner name elsewhere in the SAME
        # allowlisted file -- the name occurrence must still error.
        allowlisted.write_text(
            f"cyre <{private_email}>\nReviewed by {private_name}.\n", encoding="utf-8"
        )
        errors = repo_hygiene.scan_private_verboten_literals(
            tmp_path, [".github/AUTHORIZED_CONTRIBUTORS.md"]
        )
    finally:
        if old is None:
            os.environ.pop("OPENCLAW_VERBOTEN_LITERALS", None)
        else:
            os.environ["OPENCLAW_VERBOTEN_LITERALS"] = old

    assert len(errors) == 1


def test_allowlist_requires_exact_full_line_not_embedded(tmp_path):
    """Regression: the same email embedded in a longer line (not a standalone
    exact 'cyre <email>' line) must still error -- substring matching alone
    is not sufficient to grant the exemption."""
    repo_hygiene = load_repo_hygiene()
    private_email = "private.owner@example.invalid"
    literals = tmp_path / ".verboten-literals.local"
    literals.write_text(f"owner_gmail={private_email}\n", encoding="utf-8")

    old = os.environ.get("OPENCLAW_VERBOTEN_LITERALS")
    os.environ["OPENCLAW_VERBOTEN_LITERALS"] = str(literals)
    try:
        allowlisted = tmp_path / ".github" / "AUTHORIZED_CONTRIBUTORS.md"
        allowlisted.parent.mkdir(parents=True)
        allowlisted.write_text(
            f"Contact cyre <{private_email}> for questions.\n", encoding="utf-8"
        )
        errors = repo_hygiene.scan_private_verboten_literals(
            tmp_path, [".github/AUTHORIZED_CONTRIBUTORS.md"]
        )
    finally:
        if old is None:
            os.environ.pop("OPENCLAW_VERBOTEN_LITERALS", None)
        else:
            os.environ["OPENCLAW_VERBOTEN_LITERALS"] = old

    assert len(errors) == 1
