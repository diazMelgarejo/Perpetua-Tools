#!/usr/bin/env python3
"""Refuse bash-4-only constructs on lines a commit adds to shell scripts (stdlib only).

macOS ships bash 3.2 as /bin/bash, and git hooks and helper scripts run under it. A
bash-4 construct there either fails ("bad substitution", "command not found") or, in a
test script, can end the run early with status 0 so skipped checks look green.

Forward-only: only ADDED lines are checked (staged diff, or a commit range in CI).
Existing lines are never re-checked, so legacy scripts do not block unrelated commits.

Shell scripts: ``*.sh``/``*.bash``, anything under ``.githooks/``, or a file whose
first line is a ``bash``/``sh`` shebang. Comment-only lines are skipped. A line that
must stay bash-4 (Linux-only tooling) carries ``# bash32: ok (<reason>)``.

Not checkable per line, so covered by running scripts under /bin/bash in tests: an
empty array expanded as ``"${a[@]}"`` under ``set -u`` is "unbound" in bash 3.2; write
``${a[@]+"${a[@]}"}`` or guard with ``if ((${#a[@]})); then``.

CLI::

    check_bash32_compat.py --staged             # pre-commit / commit-clean.sh
    check_bash32_compat.py --range BASE HEAD    # CI: lines added by the PR

Rules and rationale: bin/orama-system/skills/git-history-surgery/references/
bash-32-git-script-portability.md (orama-system). This file is orama-system canonical
and byte-identical in downstream repos (see scripts/git/guard-sync-manifest.sh).
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PRAGMA = "bash32: ok"
_NAME = r"(?:[A-Za-z_][A-Za-z0-9_]*(?:\[[^]]*\])?|[0-9]+|[@*])"
_STMT = r"(?:^|[;&|({]|\b(?:then|do|else)\b)\s*"

RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\$\{" + _NAME + r"(?:,,?|\^\^?)[^}]*\}"),
     "case conversion ${v,,}/${v^^} is bash 4; use tr '[:upper:]' '[:lower:]'"),
    (re.compile(r"\$\{" + _NAME + r"@[QEPAaUuLK]\}"), "${v@op} transformation is bash 4.4"),
    (re.compile(r"\b(?:declare|local|typeset)\s+-[A-Za-z]*[An]"),
     "associative arrays (-A) and namerefs (-n) are bash 4"),
    (re.compile(_STMT + r"(?:mapfile|readarray)\b"),
     "mapfile/readarray are bash 4; use while IFS= read -r"),
    (re.compile(r"&>>"), "&>> is bash 4; use >>file 2>&1"),
    (re.compile(r"(?<!\|)\|&"), "|& is bash 4; use 2>&1 |"),
    (re.compile(r"\$\{" + r"[A-Za-z_][A-Za-z0-9_]*\[-[0-9]+\]\}"),
     "negative array index is bash 4.3; use ${a[${#a[@]}-1]}"),
    (re.compile(r"\bshopt\s+-s\b[^#]*\b(?:globstar|lastpipe)\b"), "globstar/lastpipe are bash 4"),
    (re.compile(r"\bwait\s+-n\b"), "wait -n is bash 4.3"),
    (re.compile(_STMT + r"coproc\b"), "coproc is bash 4"),
)
_SHEBANG = re.compile(rb"^#![^\n]*\b(?:ba)?sh\b")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def line_problems(line: str) -> list[str]:
    """Return the rule messages a single added line violates (empty when portable)."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or PRAGMA in line:
        return []
    return [message for pattern, message in RULES if pattern.search(line)]


def is_shell_path(path: str, head: bytes) -> bool:
    """True for shell scripts by extension, hook location, or shebang."""
    rel = path.replace("\\", "/")
    if rel.endswith((".sh", ".bash")) or rel.startswith(".githooks/"):
        return True
    return bool(_SHEBANG.match(head[:200]))


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotePath=false", *args],
        check=False, capture_output=True,
    )


def added_lines(diff: str) -> dict[str, list[tuple[int, str]]]:
    """Parse ``git diff -U0`` output into {path: [(new line number, text), ...]}."""
    found: dict[str, list[tuple[int, str]]] = {}
    path: str | None = None
    number = 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:]
            path = target[2:] if target.startswith("b/") else None
            continue
        if raw.startswith("@@"):
            match = _HUNK.match(raw)
            number = int(match.group(1)) if match else 0
            continue
        if path and raw.startswith("+"):
            found.setdefault(path, []).append((number, raw[1:]))
            number += 1
    return found


def check(repo: Path, diff_args: list[str], blob_prefix: str) -> list[str]:
    """Return ``path:line: message`` for every bash-4 construct on an added shell line."""
    diff = _git(repo, "diff", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=ACMRT", *diff_args)
    if diff.returncode != 0:
        raise RuntimeError("git diff failed")
    findings: list[str] = []
    for path, lines in added_lines(diff.stdout.decode("utf-8", "replace")).items():
        head = _git(repo, "show", f"{blob_prefix}{path}").stdout[:200]
        if not is_shell_path(path, head):
            continue
        for number, text in lines:
            for message in line_problems(text):
                findings.append(f"{path}:{number}: {message}")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refuse bash-4-only constructs on added shell lines")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="lines added in the index (commit time)")
    mode.add_argument("--range", nargs=2, metavar=("BASE", "HEAD"), help="lines added between two commits (CI)")
    parser.add_argument("--repo", default=".", help="repository root (default: current directory)")
    args = parser.parse_args(argv)
    repo = Path(args.repo)
    try:
        if args.staged:
            findings = check(repo, ["--cached"], ":")
        else:
            base, head = args.range
            findings = check(repo, [f"{base}...{head}"], f"{head}:")
    except RuntimeError as exc:
        print(f"error: bash 3.2 compatibility check failed closed: {exc}", file=sys.stderr)
        return 1
    for finding in findings:
        print(f"bash 3.2 incompatible: {finding}", file=sys.stderr)
    if findings:
        print(
            "  macOS /bin/bash is 3.2. Rewrite portably, or mark a Linux-only line "
            f"with '# {PRAGMA} (<reason>)'.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
