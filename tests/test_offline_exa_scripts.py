"""ORAMASYS_OFFLINE=1: every scripts/exa entry point stops before a key lookup or a network call.

The commands those scripts would use to find a key or reach the network are replaced by stubs that
record that they ran, and HOME is an empty directory.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXA = ROOT / "scripts" / "exa"
STUBBED = ("python3", "security", "npx", "npm", "pip3", "codex", "curl", "nohup")


def _find_bash() -> str:
    """/bin/bash where it exists, else Git for Windows' bash; never the WSL launcher in System32."""
    if Path("/bin/bash").exists():
        return "/bin/bash"
    git = shutil.which("git")
    for root in Path(git).resolve().parents if git else ():
        if (root / "usr" / "bin" / "bash.exe").is_file():
            return str(root / "usr" / "bin" / "bash.exe")
    return "/bin/bash"


BASH = _find_bash()


@pytest.fixture
def sandbox(tmp_path):
    """An environment whose key and network commands only leave a mark."""
    stubs, home, marks = tmp_path / "bin", tmp_path / "home", tmp_path / "marks"
    stubs.mkdir()
    home.mkdir()
    for name in STUBBED:
        stub = stubs / name
        stub.write_bytes(f'#!/bin/sh\necho {name} >> "$EXA_TEST_MARKS"\nexit 1\n'.encode())
        stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("EXA_")}
    env.update(
        ORAMASYS_OFFLINE="1",
        HOME=str(home),
        USERPROFILE=str(home),
        EXA_TEST_MARKS=marks.as_posix(),
        # An invalid override makes the orama-system lookup fail at once instead of crawling the disk.
        ORAMA_SYSTEM_PATH=home.as_posix(),
        PATH=os.pathsep.join([str(stubs), str(Path(BASH).parent), env.get("PATH", "")]),
    )
    return env, home, marks


def _run(cmd, env):
    return subprocess.run(
        cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, timeout=60, check=False,
    )


@pytest.mark.parametrize(
    "script,args",
    [
        ("exa-mcp-wrapper.sh", []),
        ("setup-exa.sh", []),
        ("setup-exa.sh", ["status"]),
        ("setup-exa.sh", ["--key", "placeholder"]),
    ],
)
def test_shell_scripts_refuse_offline(sandbox, script, args):
    env, home, marks = sandbox

    result = _run([BASH, (EXA / script).as_posix(), *args], env)

    assert result.returncode != 0
    assert "ORAMASYS_OFFLINE" in result.stderr
    assert not marks.exists(), marks.read_text()
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("command", ["stop", "restart"])
def test_setup_can_still_stop_the_daemon_offline(sandbox, command):
    env, _home, marks = sandbox

    result = _run([BASH, (EXA / "setup-exa.sh").as_posix(), command], env)

    assert result.returncode == 0, result.stderr
    assert not marks.exists()


def test_daemon_refuses_offline(sandbox):
    env, home, marks = sandbox

    result = _run([sys.executable, str(EXA / "exa-mcp-daemon.py")], env)

    assert result.returncode != 0
    assert "ORAMASYS_OFFLINE" in result.stderr
    assert "Traceback" not in result.stderr
    assert not marks.exists()
    # Importing the daemon opens its log; it must not get as far as a socket or PID file.
    assert list(home.glob(".openclaw/run/*")) == []


def test_search_cli_refuses_offline(sandbox):
    env, _home, marks = sandbox

    result = _run([sys.executable, str(EXA / "exa_search.py"), "anything"], env)

    assert result.returncode != 0
    assert "ORAMASYS_OFFLINE" in result.stderr
    assert "Traceback" not in result.stderr
    assert not marks.exists()


def test_search_library_refuses_before_key_lookup(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("offline_exa_search", EXA / "exa_search.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def _fail():
        raise AssertionError("looked up a key while offline")

    monkeypatch.setattr(module, "_resolve_api_key", _fail)
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")

    for call in (
        lambda: module.search("q"),
        lambda: module.find_similar("https://example.invalid"),
        lambda: module.get_contents(["https://example.invalid"]),
        lambda: module.answer("q"),
    ):
        with pytest.raises(SystemExit, match="ORAMASYS_OFFLINE"):
            call()
