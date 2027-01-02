"""Pytest defaults for Perpetua-Tools.

Cleans ephemeral agent state and disables live ECC sync during test sessions.
Also opts tests out of control-plane bearer auth unless a test overrides env.
"""
from __future__ import annotations

import os
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_STATE_DIR = _REPO_ROOT / ".state"
_AGENTS_FILE = _STATE_DIR / "agents.json"


@pytest.fixture(autouse=True)
def unsigned_approvals(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests behave alike on every system: approval signing is off unless a test turns it on
    (tests/test_approval_signature.py). Covers copies of the module that a test loads by file path."""
    from orchestrator import human_gate

    def switch_off(module) -> None:
        if module.__name__.endswith(".human_gate"):
            monkeypatch.setattr(module, "device_owner_required", lambda: False)

    for module in [human_gate, *(m for n, m in list(sys.modules.items()) if n.endswith(".human_gate"))]:
        switch_off(module)
    load = SourceFileLoader.exec_module

    def load_then_switch_off(loader, module) -> None:
        load(loader, module)
        switch_off(module)

    monkeypatch.setattr(SourceFileLoader, "exec_module", load_then_switch_off)


@pytest.fixture(autouse=True, scope="session")
def clean_agent_state():
    """Delete stale agent registry before and after each test session."""
    _AGENTS_FILE.unlink(missing_ok=True)
    yield
    _AGENTS_FILE.unlink(missing_ok=True)


@pytest.fixture(autouse=True, scope="session")
def disable_ecc_sync_for_tests():
    """Prevent live git clone/pull during the test session (offline / CI safety)."""
    prev = os.environ.get("ECC_SYNC_ENABLED")
    os.environ["ECC_SYNC_ENABLED"] = "false"
    yield
    if prev is None:
        os.environ.pop("ECC_SYNC_ENABLED", None)
    else:
        os.environ["ECC_SYNC_ENABLED"] = prev


# emit_noise_batch moved to tests/coordination_test_helpers.py -- a bare
# `from conftest import X` is ambiguous once more than one conftest.py
# exists in the tree (tests/scripts/conftest.py also exists, for
# shell-script tests), and that ambiguity broke CI collection for every
# coordination test module. Import from the dedicated module instead.


@pytest.fixture(autouse=True)
def _orama_insecure_dev_for_tests(monkeypatch, tmp_path):
    """Isolate test-only authentication from persisted operator credentials."""
    monkeypatch.setenv("ORAMA_INSECURE_DEV", "1")
    monkeypatch.delenv("ORAMA_CONTROL_PLANE_TOKEN", raising=False)
    # Redirect the persisted-token path to a fresh tmp dir so that
    # ensure_control_plane_token() cannot read a token written by a previous
    # test and load it back into os.environ — which would make auth_enforced()
    # return True and cause spurious 401s even when ORAMA_INSECURE_DEV=1.
    monkeypatch.setattr(
        "orchestrator.control_plane_auth.DEFAULT_TOKEN_PATH",
        tmp_path / "control_plane_token",
    )


@pytest.fixture(autouse=True)
def _isolated_producer_id_file(tmp_path):
    """Keep in-process producer ids out of the checkout's git directory.

    ``current_worktree_label()`` creates a per-worktree id file on first use
    (closure C4). Tests, and CLI subprocesses that inherit the environment, write
    it under ``tmp_path`` instead, so a test run never adds files to the
    developer's real git metadata. Tests that exercise the real location unset
    the variable and run in throwaway repositories.
    """
    # Set directly rather than via monkeypatch: several tests call
    # monkeypatch.undo() mid-test, which would otherwise drop the isolation.
    previous = os.environ.get("PT_PRODUCER_ID_FILE")
    os.environ["PT_PRODUCER_ID_FILE"] = str(tmp_path / "pt-producer-id")
    prev_state = os.environ.get("PT_STATE_DIR")
    state_dir = tmp_path / "pt_test_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PT_STATE_DIR"] = str(state_dir)
    yield
    if previous is None:
        os.environ.pop("PT_PRODUCER_ID_FILE", None)
    else:
        os.environ["PT_PRODUCER_ID_FILE"] = previous
    if prev_state is None:
        os.environ.pop("PT_STATE_DIR", None)
    else:
        os.environ["PT_STATE_DIR"] = prev_state


@pytest.fixture(autouse=True)
def no_cloud_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches this machine's agy, codex or W&B sign-ins; tests of the cloud order stub their own."""
    from perpetua_tools import cloud_accounts

    monkeypatch.setattr(cloud_accounts, "_which", lambda name: None)
    monkeypatch.setattr(cloud_accounts, "_netrc_paths", list)
    # No test probes this LAN to decide on a cloud coder; those tests stub the probe themselves.
    from orchestrator.supervisor import OrchestrationSupervisor

    async def local_up(backend: str) -> bool:
        return True

    monkeypatch.setattr(OrchestrationSupervisor, "_local_coder_up", local_up, raising=False)
    monkeypatch.delenv("DEEPSEEK_V4_FLASH_WANDB", raising=False)
