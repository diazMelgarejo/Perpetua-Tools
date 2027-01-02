"""ORAMASYS_OFFLINE=1: the standalone spawn_agents fallback starts no vendor CLI."""
from __future__ import annotations

import asyncio
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def stub(monkeypatch, tmp_path):
    """The fallback branch (no orama-system beside it), with every process start recorded and refused."""
    script = tmp_path / "pt" / "scripts" / "spawn_agents.py"
    script.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts" / "spawn_agents.py", script)
    monkeypatch.syspath_prepend(str(ROOT / "src"))
    monkeypatch.syspath_prepend(str(ROOT))
    spec = importlib.util.spec_from_file_location("offline_spawn_stub", script)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)  # its dataclass looks itself up here
    spec.loader.exec_module(mod)
    started: list = []

    real_run = subprocess.run

    def _refuse(cmd):
        started.append(cmd)
        raise AssertionError("process started")

    def _run(cmd, *args, **kwargs):
        if "codex" not in str(cmd):  # the platform module asks cmd.exe for the Windows version
            return real_run(cmd, *args, **kwargs)
        return _refuse(cmd)

    async def _exec(*cmd, **kwargs):
        _refuse(list(cmd))

    monkeypatch.setattr(mod, "_codex_argv", lambda *args: ["codex-stand-in", *args])
    monkeypatch.setattr(subprocess, "run", _run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _exec)
    monkeypatch.setenv("PT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")
    return mod, started


@pytest.mark.parametrize("agent", ["codex", " Codex "])
def test_fallback_refuses_codex_offline_without_claiming_the_job(stub, agent, tmp_path):
    mod, started = stub

    for _ in range(2):  # a refusal is not a claim: the same job is not reported as already run
        result = asyncio.run(mod.dispatch(agent, "review"))
        assert result["ok"] is False
        assert "ORAMASYS_OFFLINE=1" in result["output"]

    assert started == []
    assert not (tmp_path / "state").exists()


def test_fallback_status_starts_nothing_offline(stub):
    mod, started = stub

    assert mod.discover_agents()["codex"].available is False
    assert started == []


def test_fallback_still_starts_codex_when_not_offline(stub, monkeypatch):
    mod, started = stub
    monkeypatch.setenv("ORAMASYS_OFFLINE", "true")  # only the exact value 1 is offline

    with pytest.raises(AssertionError, match="process started"):
        asyncio.run(mod.dispatch("codex", "review"))

    assert started == [["codex-stand-in", "exec", "--sandbox", "workspace-write", "--", "review"]]
