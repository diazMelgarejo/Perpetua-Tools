"""Generated-artifact and private generated config tracked-file scans.

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

from repo_hygiene_lib import (
    load_repo_hygiene,
)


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
