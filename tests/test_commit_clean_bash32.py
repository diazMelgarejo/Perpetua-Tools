"""commit-clean.sh and its test must run under macOS /bin/bash 3.2.

Bash 4 case-conversion expansions (``${var,,}``, ``${var^^}``) are a "bad
substitution" under 3.2. Inside ``commit_clean_test.sh`` that error ended the
script with status 0 before its later checks and its summary line ran, so a
skipped suite looked green on the operator's Mac.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("scripts/git/commit-clean.sh", "scripts/git/commit_clean_test.sh")
BASH4_CASE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(,,|\^\^|,|\^)\}")


@pytest.mark.parametrize("rel", SCRIPTS)
def test_no_bash4_case_conversion(rel: str) -> None:
    """Neither script uses bash-4 case conversion expansions."""
    text = (ROOT / rel).read_text(encoding="utf-8")
    hits = [n for n, line in enumerate(text.splitlines(), 1) if BASH4_CASE.search(line)]
    assert hits == [], f"{rel}: bash-4-only case conversion on lines {hits}"


def test_commit_clean_test_completes_under_system_bash(tmp_path: Path) -> None:
    """The commit-clean test script runs to its summary line under /bin/bash, offline.

    A recording ``npx`` leads PATH and HOME is an empty directory: the suite must never fall
    through to ``npx markdownlint-cli2`` (with no cache that downloads from the network and
    stalled verify-git-guards runs that use a throwaway HOME).
    """
    bash = Path("/bin/bash")
    if not bash.exists():
        pytest.skip("no /bin/bash")
    shim = tmp_path / "shim"
    shim.mkdir()
    calls = tmp_path / "npx-calls.txt"
    (shim / "npx").write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\nexit 1\n', encoding="utf-8")
    (shim / "npx").chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "PATH": f"{shim}:{os.environ.get('PATH', '')}", "HOME": str(home)}
    result = subprocess.run(
        [str(bash), str(ROOT / "scripts/git/commit_clean_test.sh")],
        capture_output=True, text=True, check=False, timeout=600, env=env,
    )
    out = result.stdout + result.stderr
    assert not calls.exists(), f"suite invoked npx: {calls.read_text()[:200]}"
    assert result.returncode == 0, out[-2000:]
    assert "commit_clean_test: all checks passed" in out, out[-2000:]
