"""The agent private-surface scan: email literals, verboten literals, local paths, secrets.

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

import os

from repo_hygiene_lib import (
    load_repo_hygiene,
)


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
