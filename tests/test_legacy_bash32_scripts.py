"""Legacy scripts that the forward-only Bash 3.2 gate would never re-check.

A whole-repo scan with the round-3 checker found ``mapfile`` (Bash 4+) in two older
scripts. The commit gate only checks added lines, so these lines would stay broken on
macOS /bin/bash until someone edited them. This file scans every line of the scripts
that were fixed, and runs the shared PR-body guard under /bin/bash with a fake ``gh``.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (
    "scripts/git/verify-pr-body-not-clobbered.sh",
    "scripts/git/alphaclaw-realign-contrib-branches.sh",
)
SYSTEM_BASH = Path("/bin/bash")


def _checker():
    """Load the canonical Bash 3.2 checker module from scripts/git."""
    spec = importlib.util.spec_from_file_location(
        "check_bash32_compat", ROOT / "scripts" / "git" / "check_bash32_compat.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules.setdefault(spec.name, module)  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("rel", SCRIPTS)
def test_every_line_is_bash32_compatible(rel: str) -> None:
    """Treat every line as added: the checker must report nothing."""
    path = ROOT / rel
    if not path.is_file():
        pytest.skip(f"{rel} is not shipped in this repository")
    source = path.read_text(encoding="utf-8")
    every_line = set(range(1, source.count("\n") + 2))
    assert _checker().scan_script(source, every_line) == []


def _fake_gh(bin_dir: Path, pr_numbers: str) -> None:
    """Write a fake gh that lists *pr_numbers* and returns a body with ## Summary."""
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        f"  'pr list') printf '{pr_numbers}' ;;\n"
        "  'pr view') case \"$*\" in *.body*) printf '## Summary\\nok\\n' ;; *) printf 'title\\n' ;; esac ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)


@pytest.mark.skipif(not SYSTEM_BASH.exists(), reason="needs macOS /bin/bash")
@pytest.mark.parametrize(
    ("listed", "expected"),
    [("101\\n102\\n", ["OK  PR #101", "OK  PR #102"]), ("", ["OK  no open PRs"])],
)
def test_pr_body_guard_runs_under_system_bash(tmp_path: Path, listed: str, expected: list[str]) -> None:
    """The all-open-PRs path works under /bin/bash, with and without open PRs."""
    script = ROOT / "scripts" / "git" / "verify-pr-body-not-clobbered.sh"
    if not script.is_file():
        pytest.skip("script not shipped in this repository")
    _fake_gh(tmp_path / "bin", listed)
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin:/bin"}
    done = subprocess.run(
        [str(SYSTEM_BASH), str(script), "example/repo"],
        capture_output=True, text=True, env=env, check=False, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    for line in expected:
        assert line in done.stdout
    assert "command not found" not in done.stderr
    assert shutil.which("bash")  # sanity: the harness itself had a shell
