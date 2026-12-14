"""scripts/git/ensure_shell_hooks.sh installs the shell-hygiene hooks in enforce mode, idempotently.

It is called by install-local-hooks.sh (the per-clone first-use step) in every repo that syncs the
guard scripts. Hermetic: a fake orama installer records the arguments it receives, so this test
runs the same in orama-system and in downstream repos that have no installer of their own.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "git" / "ensure_shell_hooks.sh"
INSTALLER_REL = Path("bin/orama-system/scripts/install-shell-hooks.sh")


LOCAL_GIT_VARS = frozenset(
    subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True).stdout.split()
)


def _isolated_env() -> dict[str, str]:
    """Return os.environ without repository-local git variables, with global/system config off."""
    env = {k: v for k, v in os.environ.items() if k not in LOCAL_GIT_VARS}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    return env


def _git_init(path: Path) -> None:
    """Run ``git init`` for *path* in an environment that cannot reach an inherited repository."""
    subprocess.run(["git", "init", "-q", str(path)], check=True, env=_isolated_env())


def _fake_orama(base: Path) -> tuple[Path, Path]:
    """Create a fake orama checkout whose installer appends its arguments to a log file."""
    orama = base / "orama-system"
    log = base / "installer-calls.txt"
    installer = orama / INSTALLER_REL
    installer.parent.mkdir(parents=True)
    installer.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{log}"\n', encoding="utf-8")
    installer.chmod(0o755)
    _git_init(orama)
    return orama, log


def _repo(base: Path, name: str = "consumer") -> Path:
    """Create an empty git repository with no installer of its own."""
    repo = base / name
    _git_init(repo)
    return repo


def _run(repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run the script for *repo* with CI and opt-out variables cleared, plus *env*."""
    clean = {k: v for k, v in _isolated_env().items()
             if k not in {"CI", "GITHUB_ACTIONS", "ORAMA_SYSTEM_PATH", "OPENCLAW_SKIP_SHELL_HOOKS"}}
    return subprocess.run(["bash", str(SCRIPT), str(repo)], capture_output=True, text=True,
                          env={**clean, **env}, check=False)


def test_orama_system_path_installer_runs_in_enforce_mode(tmp_path: Path) -> None:
    """With ORAMA_SYSTEM_PATH set, the installer runs once with --apply --mode enforce."""
    orama, log = _fake_orama(tmp_path / "elsewhere")
    done = _run(_repo(tmp_path), ORAMA_SYSTEM_PATH=str(orama))
    assert done.returncode == 0, done.stderr
    assert log.read_text(encoding="utf-8").splitlines() == ["--apply --mode enforce"]


def test_sibling_checkout_is_found_without_the_env_var(tmp_path: Path) -> None:
    """An orama-system checkout beside the repo is discovered automatically."""
    _orama, log = _fake_orama(tmp_path)
    done = _run(_repo(tmp_path))
    assert done.returncode == 0, done.stderr
    assert log.read_text(encoding="utf-8").strip() == "--apply --mode enforce"


def test_the_repo_s_own_installer_wins(tmp_path: Path) -> None:
    """Inside orama-system itself, its own installer is used."""
    orama, log = _fake_orama(tmp_path)
    done = _run(orama)
    assert done.returncode == 0, done.stderr
    assert log.read_text(encoding="utf-8").strip() == "--apply --mode enforce"


@pytest.mark.parametrize("env", [{"GITHUB_ACTIONS": "true"}, {"CI": "true"}, {"OPENCLAW_SKIP_SHELL_HOOKS": "1"}])
def test_ci_and_opt_out_skip_without_touching_anything(tmp_path: Path, env: dict[str, str]) -> None:
    """CI runners and an explicit opt-out never install user-level hooks."""
    orama, log = _fake_orama(tmp_path)
    done = _run(_repo(tmp_path), ORAMA_SYSTEM_PATH=str(orama), **env)
    assert done.returncode == 0 and not log.exists()
    assert "skip" in (done.stdout + done.stderr)


def test_missing_installer_is_a_warning_with_the_command_to_run(tmp_path: Path) -> None:
    """No orama checkout anywhere: exit 0 and print what to run, never fail the clone setup."""
    done = _run(_repo(tmp_path / "isolated"))
    assert done.returncode == 0
    assert "install-shell-hooks.sh --apply --mode enforce" in done.stderr


def test_installer_failure_is_reported_not_fatal(tmp_path: Path) -> None:
    """A failing installer is surfaced on stderr but the script still exits 0."""
    orama, _log = _fake_orama(tmp_path)
    (orama / INSTALLER_REL).write_text("#!/usr/bin/env bash\nexit 3\n", encoding="utf-8")
    done = _run(_repo(tmp_path), ORAMA_SYSTEM_PATH=str(orama))
    assert done.returncode == 0
    assert "install-shell-hooks.sh reported a problem" in done.stderr


def test_install_local_hooks_calls_this_script() -> None:
    """The per-clone first-use step wires the shell hooks in."""
    text = (ROOT / "scripts" / "git" / "install-local-hooks.sh").read_text(encoding="utf-8")
    assert "ensure_shell_hooks.sh" in text
