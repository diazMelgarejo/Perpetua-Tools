"""commit-clean.sh and its test must run under macOS /bin/bash 3.2.

Bash 4 case-conversion expansions (``${var,,}``, ``${var^^}``) are a "bad
substitution" under 3.2. Inside ``commit_clean_test.sh`` that error ended the
script with status 0 before its later checks and its summary line ran, so a
skipped suite looked green on the operator's Mac.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("scripts/git/commit-clean.sh", "scripts/git/commit_clean_test.sh")
BASH4_CASE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(,,|\^\^|,|\^)\}")


@pytest.mark.parametrize("rel", SCRIPTS)
def test_no_bash4_case_conversion(rel: str) -> None:
    text = (ROOT / rel).read_text(encoding="utf-8")
    hits = [n for n, line in enumerate(text.splitlines(), 1) if BASH4_CASE.search(line)]
    assert hits == [], f"{rel}: bash-4-only case conversion on lines {hits}"


def test_commit_clean_test_completes_under_system_bash() -> None:
    bash = Path("/bin/bash")
    if not bash.exists():
        pytest.skip("no /bin/bash")
    result = subprocess.run(
        [str(bash), str(ROOT / "scripts/git/commit_clean_test.sh")],
        capture_output=True, text=True, check=False, timeout=600,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "commit_clean_test: all checks passed" in out, out[-2000:]
