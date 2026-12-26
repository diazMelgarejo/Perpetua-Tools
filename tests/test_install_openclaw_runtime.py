"""install-openclaw-runtime.sh reproduces the 2026-11-25 OpenClaw/AlphaClaw baseline: check, plan, apply."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install-openclaw-runtime.sh"


def _find_bash() -> str:
    """/bin/bash where it exists, else Git for Windows' bash; never the WSL launcher in System32."""
    if Path("/bin/bash").exists():
        return "/bin/bash"
    git = shutil.which("git")
    for root in Path(git).resolve().parents if git else ():
        # usr/bin, not bin: the bin/ wrapper prepends Git's tool directories to PATH.
        if (root / "usr" / "bin" / "bash.exe").is_file():
            return str(root / "usr" / "bin" / "bash.exe")
    return "/bin/bash"


BASH = _find_bash()


def _shell_path(path: Path) -> str:
    """Spell a path for a bash PATH list (Git Bash: C:/x becomes /c/x)."""
    posix = path.as_posix()
    return f"/{path.drive[0].lower()}{posix[len(path.drive):]}" if path.drive else posix


def _stub(bin_dir: Path, name: str, target: str) -> None:
    """Forward ``name`` to ``target`` with a script, which needs no symlink privilege."""
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / name
    stub.write_text(f'#!/bin/sh\nexec "{target}" "$@"\n', encoding="utf-8", newline="\n")
    stub.chmod(0o755)


def _run(home: Path, *args: str, path: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the installer with a minimal environment rooted at ``home``, by default with a usable ``python3``."""
    env = {
        "HOME": str(home),
        "PATH": path if path is not None else "/usr/bin:/bin:/usr/sbin:/sbin",
        "NVM_DIR": str(home / ".nvm"),
    }
    if sys.platform == "win32":
        # Native children need SYSTEMROOT, and Python's Path.home() reads USERPROFILE, not HOME.
        env.update(SYSTEMROOT=os.environ["SYSTEMROOT"], USERPROFILE=str(home))
        if path is None:
            # Git Bash ships no python3; macOS and Linux have one in /usr/bin.
            _stub(home / "py-bin", "python3", Path(sys.executable).as_posix())
            env["PATH"] = f"{_shell_path(home / 'py-bin')}:{env['PATH']}"
    # Absolute bash so PATH can omit python3 without losing the test runner's shell.
    return subprocess.run([BASH, SCRIPT.as_posix(), *args], capture_output=True, text=True, env=env)


def _path_without_python(home: Path) -> str:
    """Coreutils-only PATH so `command -v python3` fails while dirname/pwd still work."""
    bin_dir = home / "path-bin"
    for name in ("dirname", "pwd", "awk", "basename", "grep", "mkdir", "mv", "cp", "date", "id", "env", "true", "false"):
        for root in ("/usr/bin", "/bin"):
            # Git Bash's /usr/bin is the directory bash.exe lives in.
            src = Path(BASH).parent / f"{name}.exe" if sys.platform == "win32" else Path(root) / name
            if src.exists() and os.access(src, os.X_OK):
                _stub(bin_dir, name, f"{root}/{name}")
                break
    return _shell_path(bin_dir)


def test_the_script_parses_under_the_macos_system_bash() -> None:
    """A syntax check; on macOS it uses the system Bash, which the script says it stays compatible with."""
    assert subprocess.run([BASH, "-n", SCRIPT.as_posix()], capture_output=True).returncode == 0


def test_check_is_the_default_read_only_and_reports_drift_on_an_empty_home(tmp_path: Path) -> None:
    """Running with no arguments only inspects: it reports drift and creates nothing."""
    done = _run(tmp_path)
    assert done.returncode == 1 and "DRIFT" in done.stdout
    for created in (".nvm", ".alphaclaw", ".local", ".openclaw"):
        assert not (tmp_path / created).exists(), f"--check must not create {created}"


def test_plan_prints_every_step_in_order_and_executes_nothing(tmp_path: Path) -> None:
    """``--plan`` is a safe preview: all steps in dependency order, and nothing created."""
    done = _run(tmp_path, "--plan", "--node", "24.22.3", "--openclaw", "2026.10.6", "--migrate-globals-from", "24.14.1",
                "--alphaclaw-tarball", "/pack/alphaclaw-0.9.39-9.tgz", "--fresh-gateway", "--accept-risk")
    assert done.returncode == 0, done.stderr
    out = done.stdout
    expected = ["nvm install 24.22.3 --reinstall-packages-from=24.14.1", "nvm alias default 24.22.3",
                "npm install -g openclaw@2026.10.6", "cp /pack/alphaclaw-0.9.39-9.tgz", "npm install --prefix",
                "npm uninstall --prefix", "@chrysb/alphaclaw", "launchctl bootout", ".openclaw.pre-clean-",
                "openclaw onboard --non-interactive --accept-risk --flow quickstart --mode local",
                "--gateway-bind loopback", "--gateway-auth token", "--auth-choice skip", "--skip-channels"]
    positions = [out.index(item) for item in expected]
    assert positions == sorted(positions), "steps must run in dependency order"
    assert out.rindex("perpetua_tools.openclaw_runtime --apply") > out.index("openclaw onboard"), \
        "onboarding rewrites the service file, so the link is applied again after it"
    for created in (".nvm", ".alphaclaw", ".local", ".openclaw", ".openclaw.pre-clean-"):
        assert not any(tmp_path.glob(f"{created}*")), f"--plan must not create {created}"


def test_the_destructive_fresh_gateway_step_refuses_without_an_explicit_accept_risk(tmp_path: Path) -> None:
    """Moving OpenClaw state aside needs a second, explicit flag."""
    done = _run(tmp_path, "--plan", "--fresh-gateway")
    assert done.returncode == 2 and "--accept-risk" in done.stderr


def test_the_fresh_gateway_step_is_never_part_of_a_plain_apply_or_plan(tmp_path: Path) -> None:
    """Without ``--fresh-gateway`` the plan never stops the gateway or onboards again."""
    done = _run(tmp_path, "--plan")
    assert "launchctl bootout" not in done.stdout and "onboard" not in done.stdout


@pytest.mark.parametrize("flag", ["--bogus", "--node"])
def test_bad_arguments_exit_2_with_usage(tmp_path: Path, flag: str) -> None:
    """An unknown flag or a flag missing its value stops with exit 2."""
    assert _run(tmp_path, flag).returncode == 2


def test_fresh_gateway_defers_link_until_after_onboarding(tmp_path: Path) -> None:
    """The link is applied once, after onboarding, which would otherwise rewrite the service file."""
    done = _run(tmp_path, "--plan", "--fresh-gateway", "--accept-risk")
    assert done.returncode == 0
    out = done.stdout
    # openclaw_runtime --apply appears only once, after onboarding
    assert out.count("perpetua_tools.openclaw_runtime --apply") == 1
    assert out.index("perpetua_tools.openclaw_runtime --apply") > out.index("openclaw onboard")


def test_aside_collision_preflight_fails_before_bootout(tmp_path: Path) -> None:
    """An existing backup folder stops the apply early, so old state is never overwritten or nested."""
    import datetime
    today = datetime.date.today().strftime("%Y%m%d")
    aside = tmp_path / f".openclaw.pre-clean-{today}"
    aside.mkdir(parents=True)
    done = _run(tmp_path, "--apply", "--fresh-gateway", "--accept-risk")
    assert done.returncode == 2
    assert "already exists; move it aside first" in done.stderr


def test_tarball_pin_without_explicit_openclaw(tmp_path: Path) -> None:
    """The OpenClaw version pinned inside the given tarball is the one installed."""
    import json, tarfile, io
    tar_path = tmp_path / "alphaclaw-test.tgz"
    pkg_json = json.dumps({"name": "@diazmelgarejo/alphaclaw", "version": "0.9.40", "dependencies": {"openclaw": "2026.11.1"}}).encode()
    with tarfile.open(tar_path, "w:gz") as tf:
        ti = tarfile.TarInfo("package/package.json")
        ti.size = len(pkg_json)
        tf.addfile(ti, io.BytesIO(pkg_json))
    done = _run(tmp_path, "--plan", "--alphaclaw-tarball", str(tar_path))
    assert done.returncode == 0
    assert "npm install -g openclaw@2026.11.1" in done.stdout


def test_explicit_openclaw_mismatching_tarball_pin_is_rejected_before_mutate(tmp_path: Path) -> None:
    """A conflicting version is refused before any install step, to avoid a half-changed runtime."""
    import json, tarfile, io
    tar_path = tmp_path / "alphaclaw-test.tgz"
    pkg_json = json.dumps({"name": "@diazmelgarejo/alphaclaw", "version": "0.9.40", "dependencies": {"openclaw": "2026.11.1"}}).encode()
    with tarfile.open(tar_path, "w:gz") as tf:
        ti = tarfile.TarInfo("package/package.json")
        ti.size = len(pkg_json)
        tf.addfile(ti, io.BytesIO(pkg_json))
    done = _run(tmp_path, "--plan", "--openclaw", "2026.10.6", "--alphaclaw-tarball", str(tar_path))
    assert done.returncode == 2
    assert "mismatches AlphaClaw pin 2026.11.1" in done.stderr
    assert "nvm install" not in done.stdout


def test_explicit_openclaw_matching_tarball_pin_is_allowed(tmp_path: Path) -> None:
    """Naming the same version as the tarball pin is not treated as a conflict."""
    import json, tarfile, io
    tar_path = tmp_path / "alphaclaw-test.tgz"
    pkg_json = json.dumps({"name": "@diazmelgarejo/alphaclaw", "version": "0.9.40", "dependencies": {"openclaw": "2026.11.1"}}).encode()
    with tarfile.open(tar_path, "w:gz") as tf:
        ti = tarfile.TarInfo("package/package.json")
        ti.size = len(pkg_json)
        tf.addfile(ti, io.BytesIO(pkg_json))
    done = _run(tmp_path, "--plan", "--openclaw", "2026.11.1", "--alphaclaw-tarball", str(tar_path))
    assert done.returncode == 0
    assert "npm install -g openclaw@2026.11.1" in done.stdout


def test_explicit_openclaw_allows_when_confirmed_unpinned(tmp_path: Path) -> None:
    """With no AlphaClaw pin anywhere, the operator's chosen version is accepted."""
    # No tarball and no installed AlphaClaw → lookup succeeds with no pin (exit 1).
    done = _run(tmp_path, "--plan", "--openclaw", "2026.10.6")
    assert done.returncode == 0, done.stderr
    assert "npm install -g openclaw@2026.10.6" in done.stdout


def test_explicit_openclaw_rejects_unreadable_pin_before_mutate(tmp_path: Path) -> None:
    """If the pin cannot be looked up, an explicit version is refused rather than assumed to match."""
    # PATH with no python3 → pin lookup is unreadable (exit 2); must fail closed before plan steps.
    done = _run(tmp_path, "--plan", "--openclaw", "2026.10.6", path=_path_without_python(tmp_path))
    assert done.returncode == 2
    assert "cannot read AlphaClaw openclaw pin" in done.stderr
    assert "nvm install" not in done.stdout


def test_explicit_openclaw_rejects_malformed_installed_package_json_before_mutate(tmp_path: Path) -> None:
    """A broken manifest might hide a pin, so it blocks an explicit version."""
    # Present but malformed package.json must be unreadable (exit 2), not confirmed unpinned.
    pkg = tmp_path / ".alphaclaw" / "node_modules" / "@diazmelgarejo" / "alphaclaw"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text("{not-json", encoding="utf-8")
    done = _run(tmp_path, "--plan", "--openclaw", "2026.10.6")
    assert done.returncode == 2
    assert "cannot read AlphaClaw openclaw pin" in done.stderr
    assert "nvm install" not in done.stdout


def test_plan_without_python_falls_back_to_default_openclaw(tmp_path: Path) -> None:
    """A preview still works without ``python3``, using the default version."""
    done = _run(tmp_path, "--plan", path=_path_without_python(tmp_path))
    assert done.returncode == 0, done.stderr
    assert "npm install -g openclaw@2026.10.6" in done.stdout


def _installed_manifest(home: Path, scope: str, text: str) -> None:
    """Write ``text`` as an installed AlphaClaw ``package.json`` under the given npm scope."""
    pkg = home / ".alphaclaw" / "node_modules" / scope / "alphaclaw"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "package.json").write_text(text, encoding="utf-8")


def test_plan_refuses_malformed_fork_manifest_instead_of_the_default(tmp_path: Path) -> None:
    """A broken fork manifest stops the run even when the old package has a readable pin."""
    # Automatic path: a malformed fork manifest must stop, not silently select DEFAULT_OPENCLAW.
    _installed_manifest(tmp_path, "@diazmelgarejo", "{not-json")
    _installed_manifest(tmp_path, "@chrysb", '{"dependencies": {"openclaw": "2026.9.9"}}')
    done = _run(tmp_path, "--plan")
    assert done.returncode == 2
    assert "cannot read AlphaClaw openclaw pin" in done.stderr
    assert "npm install -g openclaw@" not in done.stdout


@pytest.mark.parametrize("deps", ["null", "[]", '"openclaw"'])
def test_explicit_openclaw_rejects_non_object_dependencies(tmp_path: Path, deps: str) -> None:
    """Wrongly typed ``dependencies`` counts as unreadable metadata, not as having no pin."""
    # A manifest whose dependencies is not an object is malformed metadata, not "unpinned".
    _installed_manifest(tmp_path, "@diazmelgarejo", '{"dependencies": ' + deps + "}")
    done = _run(tmp_path, "--plan", "--openclaw", "2026.10.6")
    assert done.returncode == 2
    assert "cannot read AlphaClaw openclaw pin" in done.stderr
    assert "nvm install" not in done.stdout


def test_explicit_openclaw_allows_readable_manifest_without_a_pin(tmp_path: Path) -> None:
    """A valid manifest that pins no OpenClaw does not block an explicit version."""
    # A readable manifest with no openclaw dependency is confirmed unpinned.
    _installed_manifest(tmp_path, "@diazmelgarejo", "{}")
    done = _run(tmp_path, "--plan", "--openclaw", "2026.10.6")
    assert done.returncode == 0, done.stderr
    assert "npm install -g openclaw@2026.10.6" in done.stdout
