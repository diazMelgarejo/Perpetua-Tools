"""Tests for scripts/review/repo_hygiene.py — Perpetua-Tools hygiene gate.

Mirrors orama-system/tests/test_repo_hygiene.py with PT-specific adaptations.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).parent.parent
HYGIENE_PATH = ROOT / "scripts" / "review" / "repo_hygiene.py"


def load_repo_hygiene():
    """Import scripts/review/repo_hygiene.py as a fresh module."""
    spec = importlib.util.spec_from_file_location("repo_hygiene", HYGIENE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# scan_personal_paths
# ---------------------------------------------------------------------------

def test_personal_path_real_username_is_blocked(tmp_path):
    """A Unix home path with a real username is reported with file, line and path."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "README.md"
    doc.write_text("Run: /Users/johndoe/projects/pt/start.sh\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["README.md"])

    assert len(errors) == 1
    assert "README.md:1" in errors[0]
    assert "/Users/johndoe/" in errors[0]


def test_personal_path_home_is_blocked(tmp_path):
    """A Linux home-directory path is reported as a personal path."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "setup.md"
    doc.parent.mkdir()
    doc.write_text("cd /home/johndoe/code/pt\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["docs/setup.md"])

    assert len(errors) == 1
    assert "/home/johndoe/" in errors[0]


def test_personal_path_windows_path_is_blocked(tmp_path):
    """A Windows user-profile path with a real username is reported."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "notes.md"
    win = "C:" + "\\Users\\johndoe\\Downloads\\SKILLS.md\\ultrathink"
    doc.write_text(f"Canonical: {win}\n", encoding="utf-8")
    errors = repo_hygiene.scan_personal_paths(tmp_path, ["notes.md"])
    assert len(errors) == 1
    assert "johndoe" in errors[0] or "Users" in errors[0]


def test_personal_path_placeholder_usernames_are_allowed(tmp_path):
    """Placeholder usernames (you, user, username, example) in paths are not reported."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "install.md"
    doc.parent.mkdir()
    doc.write_text(
        "Example: /Users/you/projects/pt\n"
        "Or: /home/user/code\n"
        "Or: /Users/username/pt\n"
        "Or: /Users/example/dir\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["docs/install.md"])

    assert errors == [], f"Placeholder usernames should be allowed: {errors}"


def test_personal_path_script_self_is_exempt(tmp_path):
    """The hygiene script itself is exempt (it names the pattern for documentation)."""
    repo_hygiene = load_repo_hygiene()
    script = tmp_path / "scripts" / "review" / "repo_hygiene.py"
    script.parent.mkdir(parents=True)
    script.write_text("/Users/realuser/something\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(
        tmp_path, ["scripts/review/repo_hygiene.py"]
    )

    assert errors == []


def test_personal_path_test_file_is_exempt(tmp_path):
    """The test file itself is exempt (it uses fixture personal paths)."""
    repo_hygiene = load_repo_hygiene()
    test_file = tmp_path / "tests" / "test_repo_hygiene.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("/Users/realuser/fixture\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(
        tmp_path, ["tests/test_repo_hygiene.py"]
    )

    assert errors == []


def test_personal_path_clean_file_passes(tmp_path):
    """Portable path forms (tilde, REPO_ROOT) produce no personal-path errors."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "README.md"
    doc.write_text(
        "Run from: ~/projects/pt\n"
        "Or set REPO_ROOT and use $REPO_ROOT/start.sh\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["README.md"])

    assert errors == []


# ---------------------------------------------------------------------------
# scan_bidi_controls
# ---------------------------------------------------------------------------

# Actual BiDi control characters used as test fixtures (permitted in this file
# because "tests/test_repo_hygiene.py" is in BIDI_CONTROL_EXCEPTIONS).
_LRE = "‪"  # Left-to-Right Embedding
_RLO = "‮"  # Right-to-Left Override
_LRI = "⁦"  # Left-to-Right Isolate
_PDI = "⁩"  # Pop Directional Isolate


def test_bidi_lre_is_blocked(tmp_path):
    """A left-to-right embedding control is reported with its code point and name."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "orchestrator" / "agent.py"
    src.parent.mkdir()
    src.write_text(f"# {_LRE}access_level = 'user'\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["orchestrator/agent.py"])

    assert len(errors) == 1
    assert "U+202A" in errors[0]
    assert "LRE" in errors[0]


def test_bidi_rlo_is_blocked(tmp_path):
    """A right-to-left override control is reported with its code point and name."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "config.py"
    src.write_text(f"key = {_RLO}value\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["config.py"])

    assert len(errors) == 1
    assert "U+202E" in errors[0]
    assert "RLO" in errors[0]


def test_bidi_multiple_chars_report_first_per_file(tmp_path):
    """Only first BiDi char per file is reported (break-after-first logic)."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "evil.py"
    src.write_text(
        f"line1 = {_LRE}ok\n"
        f"line2 = {_RLO}bad\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["evil.py"])

    assert len(errors) == 1  # only first char/line triggers, then breaks


def test_bidi_clean_file_passes(tmp_path):
    """A file without BiDi control characters produces no errors."""
    repo_hygiene = load_repo_hygiene()
    src = tmp_path / "clean.py"
    src.write_text("def hello():\n    return 'world'\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(tmp_path, ["clean.py"])

    assert errors == []


def test_bidi_exceptions_are_exempt(tmp_path):
    """The hygiene script and test file are exempt from BiDi scanning."""
    repo_hygiene = load_repo_hygiene()
    script = tmp_path / "scripts" / "review" / "repo_hygiene.py"
    script.parent.mkdir(parents=True)
    script.write_text(f"BIDI_LRE = '{_LRE}'\n", encoding="utf-8")

    test_file = tmp_path / "tests" / "test_repo_hygiene.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(f"_LRE = '{_LRE}'\n", encoding="utf-8")

    errors = repo_hygiene.scan_bidi_controls(
        tmp_path,
        ["scripts/review/repo_hygiene.py", "tests/test_repo_hygiene.py"],
    )

    assert errors == []


# ---------------------------------------------------------------------------
# scan_mojibake
# ---------------------------------------------------------------------------

def test_mojibake_is_blocked(tmp_path):
    """A mis-decoded 3-byte UTF-8 sequence is reported with file and line."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "notes.md"
    doc.parent.mkdir()
    mojibake_emdash = chr(0x00E2) + chr(0x20AC) + chr(0x201D)
    doc.write_text(f"broken {mojibake_emdash} dash\n", encoding="utf-8")

    errors = repo_hygiene.scan_mojibake(tmp_path, ["docs/notes.md"])

    assert len(errors) == 1
    assert "UTF-8 mojibake" in errors[0]
    assert "docs/notes.md:1" in errors[0]


def test_valid_utf8_punctuation_passes_mojibake_scan(tmp_path):
    """Correctly encoded UTF-8 punctuation such as an em dash is not reported."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "notes.md"
    doc.parent.mkdir()
    doc.write_text("valid UTF-8 punctuation - em dash: \u2014\n", encoding="utf-8")

    errors = repo_hygiene.scan_mojibake(tmp_path, ["docs/notes.md"])

    assert errors == []


def test_four_byte_utf8_mojibake_is_blocked(tmp_path):
    """A mis-decoded 4-byte (emoji) UTF-8 sequence is reported with file and line."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "notes.md"
    doc.parent.mkdir()
    # UTF-8 emoji bytes mis-decoded as latin-1 (supplementary-plane mojibake).
    mojibake_emoji = chr(0x00F0) + chr(0x0178) + chr(0x02DC) + chr(0x20AC)
    doc.write_text(f"broken {mojibake_emoji}\n", encoding="utf-8")

    errors = repo_hygiene.scan_mojibake(tmp_path, ["docs/notes.md"])

    assert len(errors) == 1
    assert "UTF-8 mojibake" in errors[0]
    assert "docs/notes.md:1" in errors[0]


# ---------------------------------------------------------------------------
# generated artifact tracking
# ---------------------------------------------------------------------------

def test_generated_artifact_patterns_are_blocked():
    """Tracked .DS_Store, bytecode and built wheel paths are reported; README.md is not."""
    repo_hygiene = load_repo_hygiene()
    errors = repo_hygiene.check_generated_artifact_tracking(
        [
            ".DS_Store",
            "orchestrator/__pycache__/contracts.cpython-312.pyc",
            "dist/perpetua_tools-0.9.9.9.whl",
            "README.md",
        ]
    )

    assert "generated artifact is tracked: .DS_Store" in errors
    assert "generated artifact is tracked: orchestrator/__pycache__/contracts.cpython-312.pyc" in errors
    assert "generated artifact is tracked: dist/perpetua_tools-0.9.9.9.whl" in errors
    assert not any("README.md" in e for e in errors)


# ---------------------------------------------------------------------------
# private generated config
# ---------------------------------------------------------------------------

def test_private_generated_configs_are_blocked():
    """Tracked .env and .env.local files are reported; README.md is not."""
    repo_hygiene = load_repo_hygiene()
    errors = repo_hygiene.check_private_generated_tracking(
        [".env", ".env.local", ".paths", "README.md"]
    )

    assert "private/generated config is tracked: .env" in errors
    assert "private/generated config is tracked: .env.local" in errors
    assert not any("README.md" in e for e in errors)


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


# ---------------------------------------------------------------------------
# scan_agent_private_surface
# ---------------------------------------------------------------------------

def test_agent_private_surface_blocks_unclassified_email_literal(tmp_path):
    """An unclassified email in an .agent file is reported without echoing the address."""
    repo_hygiene = load_repo_hygiene()
    memory = tmp_path / ".agent" / "memory" / "semantic" / "lessons.jsonl"
    memory.parent.mkdir(parents=True)
    memory.write_text(
        '{"claim":"contact synthetic.owner@private-mail.test"}\n',
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_agent_private_surface(
        tmp_path, [".agent/memory/semantic/lessons.jsonl"]
    )

    assert len(errors) == 1
    assert "private/unclassified email literal in .agent file" in errors[0]
    assert "synthetic.owner@private-mail.test" not in errors[0]


def test_agent_private_surface_allows_public_bot_and_synthetic_email_domains(tmp_path):
    """Public bot and reserved-invalid email domains in .agent files are not reported."""
    repo_hygiene = load_repo_hygiene()
    memory = tmp_path / ".agent" / "memory" / "semantic" / "lessons.jsonl"
    memory.parent.mkdir(parents=True)
    memory.write_text(
        '{"claim":"Codex <codex@openai.com>; fixture <agent@example.invalid>"}\n',
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_agent_private_surface(
        tmp_path, [".agent/memory/semantic/lessons.jsonl"]
    )

    assert errors == []


def test_agent_private_surface_blocks_configured_verboten_literals(tmp_path):
    """A registered verboten literal in an .agent file is reported without echoing its value."""
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / ".verboten-literals.local"
    literals.write_text(
        "owner_name=Private Owner Name\n"
        "forbidden_attribution=blocked-handle\n",
        encoding="utf-8",
    )
    old = os.environ.get("OPENCLAW_VERBOTEN_LITERALS")
    os.environ["OPENCLAW_VERBOTEN_LITERALS"] = str(literals)
    try:
        memory = tmp_path / ".agent" / "memory" / "working" / "note.md"
        memory.parent.mkdir(parents=True)
        memory.write_text("Reviewed by Private Owner Name.\n", encoding="utf-8")
        errors = repo_hygiene.scan_agent_private_surface(
            tmp_path, [".agent/memory/working/note.md"]
        )
    finally:
        if old is None:
            os.environ.pop("OPENCLAW_VERBOTEN_LITERALS", None)
        else:
            os.environ["OPENCLAW_VERBOTEN_LITERALS"] = old

    assert len(errors) == 1
    assert "private verboten literal in .agent file" in errors[0]
    assert "Private Owner Name" not in errors[0]


def test_agent_private_surface_blocks_local_temp_and_workspace_paths(tmp_path):
    """Registered local temp and workspace fragments in an .agent file give one error that omits
    them.
    """
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / ".verboten-literals.local"
    literals.write_text(
        "local_path_fragment=LOCAL_TEMP_MARKER\n"
        "local_workspace_fragment=LOCAL_WORKSPACE_MARKER\n",
        encoding="utf-8",
    )
    old = os.environ.get("OPENCLAW_VERBOTEN_LITERALS")
    os.environ["OPENCLAW_VERBOTEN_LITERALS"] = str(literals)
    memory = tmp_path / ".agent" / "memory" / "working" / "note.md"
    memory.parent.mkdir(parents=True)
    memory.write_text(
        "Use LOCAL_TEMP_MARKER/session/out.log and LOCAL_WORKSPACE_MARKER/cache.\n",
        encoding="utf-8",
    )

    try:
        errors = repo_hygiene.scan_agent_private_surface(
            tmp_path, [".agent/memory/working/note.md"]
        )
    finally:
        if old is None:
            os.environ.pop("OPENCLAW_VERBOTEN_LITERALS", None)
        else:
            os.environ["OPENCLAW_VERBOTEN_LITERALS"] = old

    assert len(errors) == 1
    assert "local/workspace path form in .agent file" in errors[0]
    assert "LOCAL_TEMP_MARKER" not in errors[0]


def test_agent_private_surface_loads_topology_fragments_from_local_registry(tmp_path):
    """A workspace fragment from the local registry is flagged in an .agent file without echoing it.

    """
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / ".verboten-literals.local"
    literals.write_text("local_workspace_fragment=LOCAL_WORKSPACE_MARKER\n", encoding="utf-8")
    old = os.environ.get("OPENCLAW_VERBOTEN_LITERALS")
    os.environ["OPENCLAW_VERBOTEN_LITERALS"] = str(literals)
    memory = tmp_path / ".agent" / "memory" / "working" / "note.md"
    memory.parent.mkdir(parents=True)
    memory.write_text(
        "Do not pin LOCAL_WORKSPACE_MARKER as a canonical root.\n", encoding="utf-8"
    )

    try:
        errors = repo_hygiene.scan_agent_private_surface(
            tmp_path, [".agent/memory/working/note.md"]
        )
    finally:
        if old is None:
            os.environ.pop("OPENCLAW_VERBOTEN_LITERALS", None)
        else:
            os.environ["OPENCLAW_VERBOTEN_LITERALS"] = old

    assert len(errors) == 1
    assert "local/workspace path form in .agent file" in errors[0]
    assert "LOCAL_WORKSPACE_MARKER" not in errors[0]


def test_agent_private_surface_blocks_placeholder_path_forms(tmp_path):
    """A registered placeholder path fragment in .agent protocol docs is reported."""
    repo_hygiene = load_repo_hygiene()
    literals = tmp_path / ".verboten-literals.local"
    literals.write_text("verboten_path_fragment=LOCAL_PLACEHOLDER_MARKER\n", encoding="utf-8")
    old = os.environ.get("OPENCLAW_VERBOTEN_LITERALS")
    os.environ["OPENCLAW_VERBOTEN_LITERALS"] = str(literals)
    memory = tmp_path / ".agent" / "protocols" / "path-hygiene.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("Avoid examples like LOCAL_PLACEHOLDER_MARKER.\n", encoding="utf-8")

    try:
        errors = repo_hygiene.scan_agent_private_surface(
            tmp_path, [".agent/protocols/path-hygiene.md"]
        )
    finally:
        if old is None:
            os.environ.pop("OPENCLAW_VERBOTEN_LITERALS", None)
        else:
            os.environ["OPENCLAW_VERBOTEN_LITERALS"] = old

    assert len(errors) == 1
    assert "local/workspace path form in .agent file" in errors[0]


def test_agent_private_surface_blocks_secret_patterns(tmp_path):
    """An API-key-shaped value in an .agent file is reported as a secret pattern without echoing it.

    """
    repo_hygiene = load_repo_hygiene()
    memory = tmp_path / ".agent" / "memory" / "working" / "note.md"
    memory.parent.mkdir(parents=True)
    memory.write_text(
        "CLINE_API_KEY=" + "s" + "k-" + ("AbCdEf1234567890GhIjKlMn") + "\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_agent_private_surface(
        tmp_path, [".agent/memory/working/note.md"]
    )

    assert len(errors) == 1
    assert "secret pattern" in errors[0]
    assert "sk-" not in errors[0]


# ---------------------------------------------------------------------------
# CLAUDE.md — portable-paths rule (§ 6 Git Hygiene, lockstep w/ orama)
#
# Additive coverage (does not replace scripts/review/repo_hygiene.py checks):
#   a) CLAUDE.md is NOT in PERSONAL_PATH_EXCEPTIONS — navigation doc stays scanned
#   b) The live CLAUDE.md on main passes scan_personal_paths (portable tokens only)
#   c) Synthetic CLAUDE.md fixtures prove concrete home-directory path leaks
#      are still blocked — enforcement is independent of how § 6 prose is worded
# Canonical rule: ../orama-system/docs/wiki/08-git-hygiene-and-branching.md
# ---------------------------------------------------------------------------

def test_claude_md_is_not_in_personal_path_exceptions():
    """CLAUDE.md must not appear in PERSONAL_PATH_EXCEPTIONS — it stays scanned."""
    repo_hygiene = load_repo_hygiene()
    assert "CLAUDE.md" not in repo_hygiene.PERSONAL_PATH_EXCEPTIONS


def test_claude_md_passes_personal_path_scan():
    """The live CLAUDE.md must contain no real workstation paths."""
    repo_hygiene = load_repo_hygiene()
    claude_md = ROOT / "CLAUDE.md"
    assert claude_md.exists(), "CLAUDE.md not found at repo root"

    errors = repo_hygiene.scan_personal_paths(ROOT, ["CLAUDE.md"])

    assert errors == [], (
        "CLAUDE.md contains a personal/workstation path — "
        "use ~, $REPO_ROOT, or $OPENCLAW_ROOT instead:\n" + "\n".join(errors)
    )


def test_claude_md_with_workstation_path_is_blocked(tmp_path):
    """scan_personal_paths blocks a CLAUDE.md that leaks a real developer path.

    Regression guard: hygiene enforcement on CLAUDE.md is unchanged regardless of
    how § 6 documents the rule (bullet text may evolve; the scanner does not).
    """
    repo_hygiene = load_repo_hygiene()
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "## Setup\n"
        "Run `bash /Users/johndoe/projects/perpetua-tools/scripts/setup.sh`\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["CLAUDE.md"])

    assert len(errors) == 1
    assert "CLAUDE.md:2" in errors[0]
    assert "/Users/johndoe/" in errors[0]


def test_claude_md_with_home_path_is_blocked(tmp_path):
    """Concrete Linux home-directory paths in CLAUDE.md are blocked."""
    repo_hygiene = load_repo_hygiene()
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "cd /home/devuser/code/perpetua-tools && npm install\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["CLAUDE.md"])

    assert len(errors) == 1
    assert "/home/devuser/" in errors[0]


def test_claude_md_with_portable_paths_passes(tmp_path):
    """CLAUDE.md using portable path tokens must pass the scan cleanly."""
    repo_hygiene = load_repo_hygiene()
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "## Setup\n"
        "Run from `$OPENCLAW_ROOT` or `$REPO_ROOT`.\n"
        "Shorthand: `~/projects/perpetua-tools`.\n"
        "Example path: /Users/you/projects is fine (placeholder username).\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["CLAUDE.md"])

    assert errors == [], f"Portable-path CLAUDE.md should pass: {errors}"


# ---------------------------------------------------------------------------
# full script smoke test
# ---------------------------------------------------------------------------

def test_repo_hygiene_script_runs_clean():
    """Running repo_hygiene.py on this repository exits 0."""
    result = subprocess.run(
        [sys.executable, "scripts/review/repo_hygiene.py", "."],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_personal_path_windows_placeholder_not_flagged(tmp_path):
    """Windows C:\\Users\\username placeholder must NOT be flagged — bug was group(2)=None."""
    f = tmp_path / "README.md"
    f.write_text("Copy files to C:\\Users\\username\\AppData\\Local\\hermes\n")
    mod = load_repo_hygiene()
    errors = mod.scan_personal_paths(tmp_path, ["README.md"])
    assert errors == [], f"placeholder path incorrectly flagged: {errors}"


def test_personal_path_windows_real_username_flagged(tmp_path):
    """Windows C:\\Users\\realname (non-placeholder) MUST be flagged."""
    f = tmp_path / "README.md"
    f.write_text("See C:\\Users\\alice\\Downloads\\repo\n")
    mod = load_repo_hygiene()
    errors = mod.scan_personal_paths(tmp_path, ["README.md"])
    assert any("alice" in e for e in errors), f"real username not flagged: {errors}"


def _load_hygiene_core():
    """Import scripts/review/repo_hygiene_core.py as a fresh module."""
    path = ROOT / "scripts" / "review" / "repo_hygiene_core.py"
    spec = importlib.util.spec_from_file_location("repo_hygiene_core", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_staged_rfc1918_literal_blocks_and_public_docs_address_does_not(tmp_path, monkeypatch):
    """A staged private-range literal blocks; a documentation address does not."""
    core = _load_hygiene_core()
    diff = (
        "diff --git a/config/example.yml b/config/example.yml\n"
        "--- a/config/example.yml\n"
        "+++ b/config/example.yml\n"
        "@@ -1,0 +1,2 @@\n"
        "+lan_ip: \"192.168.0.1\"\n"
        "+docs: \"192.0.2.1\"\n"
        "+++ 10.1.2.3\n"
        "+ula: fd12:3456::1:2\n"
        "+bind: 192.168.1.9:8080\n"
    )

    def fake_run_git_bytes(root, *args):
        """Stand-in for run_git_bytes returning the canned staged diff; asserts a cached diff is
        requested.
        """
        assert args[:2] == ("diff", "--cached")
        return subprocess.CompletedProcess(
            args=["git", *args], returncode=0, stdout=diff.encode(), stderr=b""
        )

    monkeypatch.setattr(core, "run_git_bytes", fake_run_git_bytes)
    errors = core.scan_staged_prohibited_address_literals(tmp_path)
    assert len(errors) == 4
    assert "config/example.yml:1" in errors[0]
    assert any("rfc1918" in error and "config/example.yml:3" in error for error in errors)
    assert any("ula" in error and "config/example.yml:4" in error for error in errors)
    assert any("rfc1918" in error and "config/example.yml:5" in error for error in errors)
    joined = "\n".join(errors)
    assert "192.168.0.1" not in joined
    assert "192.0.2.1" not in joined
    assert "10.1.2.3" not in joined
    assert "fd12:3456::1:2" not in joined


def test_placeholder_does_not_hide_another_value_on_the_line(tmp_path):
    """An env placeholder on a line does not excuse a phone number placed on the same line."""
    hygiene = load_repo_hygiene()
    placeholder = '{"apiKey":"${env:PROVIDER_KEY}"}'
    path = tmp_path / "settings.json"
    path.write_text(placeholder, encoding="utf-8")
    assert hygiene.scan_tracked_secrets(tmp_path, [path.name]) == []
    phone = "44" + "7700" + "900123"
    path.write_text(placeholder[:-1] + ',"allowFrom":["+' + phone + '"]}', encoding="utf-8")
    errors = hygiene.scan_tracked_secrets(tmp_path, [path.name])
    assert len(errors) == 1 and "phone_number" in errors[0]


def test_scan_tracked_secrets_blocks_real_looking_phone_numbers(tmp_path):
    """Numbers are assembled here so that this file never holds a literal one."""
    repo_hygiene = load_repo_hygiene()
    digits = "44" + "7700" + "900123"
    blocked = {
        "date_prefix.md": "tel:+" + "2011-12-31" + "1234",
        "channel.json": '{"allowFrom": ["whatsapp:+' + digits + '"]}',
        "bare_channel.md": "owner is tel:" + digits,
        "plus.md": "Your number (+" + digits + ") is the owner.",
        "spaced.md": "Call +" + " ".join(["44", "770", "090", "0123"]) + " today.",
        "grouped.md": "Call +" + " ".join(["44", "7700", "900123"]) + " today.",
        "pairs.md": "tel +" + " ".join(["33", "1", "99", "00", "12", "34"]),
        "trunk.md": "+" + "44 (0)" + " ".join(["7700", "900123"]),
        "channel_spaced.md": "whatsapp:+" + "-".join(["44", "7700", "900123"]),
        "joined.md": "Call +" + "447700" + " " + "900123",
        "channel_joined.md": "whatsapp:+" + "447700" + " " + "900123",
        # A number stays a number when more digits follow it on the line.
        "listed.md": "tel:" + digits + " " + digits,
        "trailing.md": "+" + digits + " 2026",
        "double.md": "Call +" + "44" + "  (7700)  " + "900123",
        # A year or a short suffix written after a grouped number does not hide it.
        "then_year.md": "+" + " ".join(["44", "7700", "900123", "2026"]),
        "channel_then_year.md": "whatsapp:+" + " ".join(["44", "7700", "900123", "2026"]),
        "then_suffix.md": "+" + " ".join(["44", "7700", "900123", "12", "345"]),
        # The fictional range excuses only itself, never a number written after it.
        "fiction_then_number.md": "whatsapp:+" + "1202" + "555" + "0143" + " " + digits,
        "fiction_then_split_number.md": "whatsapp:+" + "1202" + "555" + "0143" + " " + " ".join(["44", "770", "090", "012", "3"]),
    }
    allowed = {
        "env.json": '{"allowFrom": ["${env:OPENCLAW_OWNER_ID}"]}',
        "placeholder.md": "whatsapp:<YOUR_NUMBER_E164>",
        "fiction.md": "whatsapp:+" + "1202" + "555" + "0143",
        "math.py": "total = base+" + "1700000000" + "\nwhen = (a)+" + "1700000000",
        "telegram.md": "telegram:123456789",
        "fiction_spaced.md": "+" + " ".join(["1", "(202)", "555-0143"]),
        "dated.diff": "+" + "2026-11-28 notes",
        "stamped.diff": "+" + "2026-11-28 10:00 started",
        "sizes.md": "up +100 200 more, then +1 000 000 rows",
        "overlong.md": "+" + " ".join(["12", "3456", "7890", "1234", "5678"]),
        "fiction_split.md": "+" + " ".join(["1", "202", "555", "01", "43"]),
        "fiction_year.md": "+" + "1202" + "555" + "0143" + " 2026",
    }
    for name, text in {**blocked, **allowed}.items():
        (tmp_path / name).write_text(text + "\n", encoding="utf-8")

    errors = repo_hygiene.scan_tracked_secrets(tmp_path, sorted([*blocked, *allowed]))

    assert sorted(error.split(": ")[1].split(":")[0] for error in errors) == sorted(blocked)
    assert all("phone_number" in error and digits not in error for error in errors)


def test_registered_private_phone_is_blocked_even_without_a_prefix(tmp_path, monkeypatch):
    """A phone number in the private registry is reported even as bare digits with no prefix."""
    repo_hygiene = load_repo_hygiene()
    digits = "44" + "7700" + "900456"
    registry = tmp_path / "verboten.local"
    registry.write_text(f"private_phone={digits}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    script = tmp_path / "verify.sh"
    script.write_text(f"for sentinel in '{digits}'; do :; done\n", encoding="utf-8")

    errors = repo_hygiene.scan_private_verboten_literals(tmp_path, ["verify.sh"])

    assert errors == ["private verboten literal in tracked file: verify.sh:1"]


def test_registered_private_phone_matches_grouped_in_exempt_file(tmp_path, monkeypatch):
    """A registered phone number written with spaces is reported even in an identity-exempt file."""
    hygiene = load_repo_hygiene()
    digits = "44" + "7700" + "900456"
    registry = tmp_path / "verboten.local"
    registry.write_text(f"private_phone={digits}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(registry))
    path = next(iter(hygiene.IDENTITY_DOC_EXCEPTIONS))
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(" ".join(["44", "7700", "900456"]), encoding="utf-8")
    assert hygiene.scan_private_verboten_literals(tmp_path, [path]) == [f"private verboten literal in tracked file: {path}:1"]


def test_scanning_a_long_run_of_short_groups_takes_linear_time(tmp_path):
    """Scanning a very long run of short digit groups finishes within two seconds."""
    repo_hygiene = load_repo_hygiene()
    (tmp_path / "long.md").write_text("+" + "12" + " 3" * 60000 + "\n", encoding="utf-8")
    started = time.monotonic()
    repo_hygiene.scan_tracked_secrets(tmp_path, ["long.md"])
    assert time.monotonic() - started < 2.0


# ---------------------------------------------------------------------------
# Shared private-literal gate (scripts/git/private_literal_gate.py, orama canonical)
# Fake values only: zzsample (whole-word account token), zzmachinestem (stem).
# ---------------------------------------------------------------------------

_WORD = "zzsample"
_STEM = "zzmachinestem"


def _gate_registry(tmp_path, monkeypatch, text=f"forbidden_attribution={_STEM}\nverboten_word={_WORD}\n"):
    """Write a fake literal registry and point OPENCLAW_VERBOTEN_LITERALS at it; return its path."""
    literals = tmp_path / "gate.local"
    literals.write_text(text, encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_VERBOTEN_LITERALS", str(literals))
    return literals


def _scan(tmp_path, rel, text):
    """Write ``text`` to ``rel`` under ``tmp_path`` and return the verboten-literal scan errors for
    it.
    """
    repo_hygiene = load_repo_hygiene()
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return repo_hygiene.scan_private_verboten_literals(tmp_path, [rel])


def test_verboten_word_is_whole_word_and_case_insensitive(tmp_path, monkeypatch):
    """The verboten word matches as a whole word in any case but not inside a longer word."""
    _gate_registry(tmp_path, monkeypatch)
    assert _scan(tmp_path, "a.md", f"ok\nuser {_WORD} here\n") == [
        "private verboten literal in tracked file: a.md:2"
    ]
    assert len(_scan(tmp_path, "b.md", f"{_WORD.upper()}\n")) == 1
    assert _scan(tmp_path, "c.md", f"{_WORD}extra and pre{_WORD}\n") == []
    assert len(_scan(tmp_path, "d.md", f"acct {_WORD}/{_WORD} form\n")) == 1


def test_machine_stem_is_a_substring_rule_and_reports_omit_values(tmp_path, monkeypatch):
    """The attribution stem matches as a case-insensitive substring and reports never echo values.

    """
    _gate_registry(tmp_path, monkeypatch)
    errors = _scan(tmp_path, "docs/x.md", f"line\nhost-{_STEM.upper()}-01\n")
    assert errors == ["private verboten literal in tracked file: docs/x.md:2"]
    assert not any(_WORD in e or _STEM in e for e in errors)


def test_registry_value_with_hash_is_matched_whole(tmp_path, monkeypatch):
    """A registry value containing '#' is kept whole and matched only in full."""
    _gate_registry(tmp_path, monkeypatch, "forbidden_attribution=zz#tail\n")
    repo_hygiene = load_repo_hygiene()
    assert repo_hygiene.private_literal_values(tmp_path, "forbidden_attribution") == ["zz#tail"]
    assert _scan(tmp_path, "a.md", "only zz# here\n") == []
    assert len(_scan(tmp_path, "b.md", "see zz#tail here\n")) == 1


def test_git_bash_drive_example_still_passes(tmp_path, monkeypatch):
    """A Git Bash drive-conversion example trips neither the literal nor the personal-path scan."""
    _gate_registry(tmp_path, monkeypatch)
    repo_hygiene = load_repo_hygiene()
    text = "MSYS path conversion turns C:\\ into C:\\c\\ in Git Bash.\n"
    assert _scan(tmp_path, "docs/msys.md", text) == []
    assert repo_hygiene.scan_personal_paths(tmp_path, ["docs/msys.md"]) == []


def test_hygiene_delegates_registry_loading_to_the_shared_gate():
    """The core module uses the shared private_literal_gate and its registry file name."""
    core = _load_hygiene_core()
    assert core.private_literal_gate.__name__ == "private_literal_gate"
    assert core.VERBOTEN_LITERALS_FILE == core.private_literal_gate.VERBOTEN_LITERALS_FILE


def test_tracked_scan_leaves_agent_path_fragments_to_the_agent_surface(tmp_path, monkeypatch):
    """Path fragments are owned by scan_agent_private_surface, which carries PT's
    TOPOLOGY_TOKEN_EXCEPTIONS; the tracked-file scan must not re-flag the redactor's
    own source, while the agent surface still flags a real leak."""
    _gate_registry(tmp_path, monkeypatch, "local_path_fragment=/tmp/\n")
    real_source = (ROOT / ".agent" / "memory" / "path_hygiene.py").read_text(encoding="utf-8")
    assert _scan(tmp_path, ".agent/memory/path_hygiene.py", real_source) == []
    repo_hygiene = load_repo_hygiene()
    leak = tmp_path / ".agent" / "notes.md"
    leak.write_text("left in /tmp/zz-leak\n", encoding="utf-8")
    assert repo_hygiene.scan_agent_private_surface(tmp_path, [".agent/notes.md"])


def test_agent_surface_reports_private_literal_line_without_value(tmp_path, monkeypatch):
    """The direct agent-surface scan reports the one-based line, never the matched value."""
    hygiene = load_repo_hygiene()
    _gate_registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    note = tmp_path / ".agent" / "note.md"
    note.parent.mkdir()
    note.write_text("ok\nhas zzsample here\n", encoding="utf-8")

    errors = hygiene.scan_agent_private_surface(tmp_path, [".agent/note.md"])

    assert errors == ["private verboten literal in .agent file: .agent/note.md:2"]


def test_agent_surface_reports_every_matching_line_sorted_without_value(tmp_path, monkeypatch):
    """Two matching lines give two sorted entries; a case-varied sentinel never appears."""
    hygiene = load_repo_hygiene()
    _gate_registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    note = tmp_path / ".agent" / "note.md"
    note.parent.mkdir()
    note.write_text("ZzSample first\nclean\nzzSAMPLE zzsample twice\n", encoding="utf-8")

    errors = hygiene.scan_agent_private_surface(tmp_path, [".agent/note.md"])

    assert errors == [
        "private verboten literal in .agent file: .agent/note.md:1",
        "private verboten literal in .agent file: .agent/note.md:3",
    ]
    assert "zzsample" not in " ".join(errors).casefold()
