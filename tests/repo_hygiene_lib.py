"""Shared helpers for tests/test_repo_hygiene_*.py (synthetic values only)."""
from __future__ import annotations

import importlib.util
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


def _load_hygiene_core():
    """Import scripts/review/repo_hygiene_core.py as a fresh module."""
    path = ROOT / "scripts" / "review" / "repo_hygiene_core.py"
    spec = importlib.util.spec_from_file_location("repo_hygiene_core", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
