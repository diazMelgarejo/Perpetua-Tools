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
SCRIPTS = (
    "scripts/git/commit-clean.sh",
    "scripts/git/commit_clean_test.sh",
    "scripts/git/commit_clean_harness_test.sh",
    "scripts/git/commit_clean_core_test.sh",
    "scripts/git/commit_clean_modes_test.sh",
    "scripts/git/commit_clean_gates_test.sh",
    "scripts/git/commit_clean_index_test.sh",
    "scripts/git/commit_clean_mergestate_test.sh",
    "scripts/git/commit_clean_concurrency_test.sh",
    "scripts/git/commit_clean_test_lib.sh",
)
BASH4_CASE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(,,|\^\^|,|\^)\}")


@pytest.mark.parametrize("rel", SCRIPTS)
def test_no_bash4_case_conversion(rel: str) -> None:
    """Neither script uses bash-4 case conversion expansions."""
    text = (ROOT / rel).read_text(encoding="utf-8")
    hits = [n for n, line in enumerate(text.splitlines(), 1) if BASH4_CASE.search(line)]
    assert hits == [], f"{rel}: bash-4-only case conversion on lines {hits}"


@pytest.fixture(scope="module")
def harness_run(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """Run the commit-clean harness once under /bin/bash, offline, and return its observations.

    A recording ``npx`` and a recording ``bash`` shim lead PATH (the ``bash`` shim execs
    /bin/bash, so nested ``bash`` calls keep running Bash 3.2 even when a newer Bash comes first
    on the operator's PATH). HOME is an empty directory. The caller's environment carries an
    absolute ``GIT_INDEX_FILE`` that must never be touched by the fixtures.
    """
    bash = Path("/bin/bash")
    if not bash.exists():
        pytest.skip("no /bin/bash")
    base = tmp_path_factory.mktemp("harness")
    shim = base / "shim"
    shim.mkdir()
    npx_calls = base / "npx-calls.txt"
    bash_calls = base / "bash-calls.txt"
    (shim / "npx").write_text(f'#!/bin/sh\necho "$*" >> "{npx_calls}"\nexit 1\n', encoding="utf-8")
    (shim / "bash").write_text(
        f'#!/bin/sh\necho "$*" >> "{bash_calls}"\nexec /bin/bash "$@"\n', encoding="utf-8"
    )
    (shim / "npx").chmod(0o755)
    (shim / "bash").chmod(0o755)
    home = base / "home"
    home.mkdir()
    caller_index = base / "caller-index"
    env = {
        **os.environ,
        "PATH": f"{shim}:{os.environ.get('PATH', '')}",
        "HOME": str(home),
        "GIT_INDEX_FILE": str(caller_index),
    }
    result = subprocess.run(
        [str(bash), str(ROOT / "scripts/git/commit_clean_test.sh")],
        capture_output=True, text=True, check=False, timeout=900, env=env,
    )
    return {
        "result": result,
        "out": result.stdout + result.stderr,
        "npx_calls": npx_calls,
        "bash_calls": bash_calls,
        "caller_index": caller_index,
    }


def test_commit_clean_test_completes_under_system_bash(harness_run: dict) -> None:
    """The commit-clean test script runs to its summary line under /bin/bash, offline.

    A recording ``npx`` leads PATH and HOME is an empty directory: the suite must never fall
    through to ``npx markdownlint-cli2`` (with no cache that downloads from the network and
    stalled verify-git-guards runs that use a throwaway HOME).
    """
    out = harness_run["out"]
    assert not harness_run["npx_calls"].exists(), harness_run["npx_calls"].read_text()[:200]
    assert harness_run["result"].returncode == 0, out[-2000:]
    assert "commit_clean_test: all checks passed" in out, out[-2000:]


def test_nested_bash_calls_run_the_system_bash(harness_run: dict) -> None:
    """Nested ``bash`` calls inside the harness resolve to the /bin/bash shim, not a newer Bash."""
    calls = harness_run["bash_calls"]
    assert calls.exists(), "no nested bash call went through the /bin/bash shim"
    assert "commit-clean.sh" in calls.read_text(encoding="utf-8")


def test_harness_ignores_inherited_git_index_file(harness_run: dict) -> None:
    """An inherited absolute GIT_INDEX_FILE is cleared at entry: the caller's index is never created."""
    assert not harness_run["caller_index"].exists(), "the harness wrote to the caller's index"
