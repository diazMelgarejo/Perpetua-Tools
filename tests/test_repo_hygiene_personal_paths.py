"""Personal-path (workstation path) scan, CLAUDE.md portable-path rule, and the live script run.

Split from the former tests/test_repo_hygiene.py; shared helpers are in repo_hygiene_lib.py.
"""
from __future__ import annotations

import subprocess
import sys

from repo_hygiene_lib import (
    ROOT,
    load_repo_hygiene,
)


# ---------------------------------------------------------------------------
# scan_personal_paths
# ---------------------------------------------------------------------------
def test_personal_path_real_username_is_blocked(tmp_path):
    """A Unix home path with a real username is reported with file, line and path."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "README.md"
    doc.write_text("Run: /Users/johndoe/projects/pt/start.sh\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["README.md"])

    assert len(errors) == 1
    assert "README.md:1" in errors[0]
    assert "/Users/johndoe/" in errors[0]


def test_personal_path_home_is_blocked(tmp_path):
    """A Linux home-directory path is reported as a personal path."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "setup.md"
    doc.parent.mkdir()
    doc.write_text("cd /home/johndoe/code/pt\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["docs/setup.md"])

    assert len(errors) == 1
    assert "/home/johndoe/" in errors[0]


def test_personal_path_windows_path_is_blocked(tmp_path):
    """A Windows user-profile path with a real username is reported."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "notes.md"
    win = "C:" + "\\Users\\johndoe\\Downloads\\SKILLS.md\\ultrathink"
    doc.write_text(f"Canonical: {win}\n", encoding="utf-8")
    errors = repo_hygiene.scan_personal_paths(tmp_path, ["notes.md"])
    assert len(errors) == 1
    assert "johndoe" in errors[0] or "Users" in errors[0]


def test_personal_path_placeholder_usernames_are_allowed(tmp_path):
    """Placeholder usernames (you, user, username, example) in paths are not reported."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "docs" / "install.md"
    doc.parent.mkdir()
    doc.write_text(
        "Example: /Users/you/projects/pt\n"
        "Or: /home/user/code\n"
        "Or: /Users/username/pt\n"
        "Or: /Users/example/dir\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["docs/install.md"])

    assert errors == [], f"Placeholder usernames should be allowed: {errors}"


def test_personal_path_script_self_is_exempt(tmp_path):
    """The hygiene script itself is exempt (it names the pattern for documentation)."""
    repo_hygiene = load_repo_hygiene()
    script = tmp_path / "scripts" / "review" / "repo_hygiene.py"
    script.parent.mkdir(parents=True)
    script.write_text("/Users/realuser/something\n", encoding="utf-8")

    errors = repo_hygiene.scan_personal_paths(
        tmp_path, ["scripts/review/repo_hygiene.py"]
    )

    assert errors == []


def test_personal_path_clean_file_passes(tmp_path):
    """Portable path forms (tilde, REPO_ROOT) produce no personal-path errors."""
    repo_hygiene = load_repo_hygiene()
    doc = tmp_path / "README.md"
    doc.write_text(
        "Run from: ~/projects/pt\n"
        "Or set REPO_ROOT and use $REPO_ROOT/start.sh\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["README.md"])

    assert errors == []


# ---------------------------------------------------------------------------
# CLAUDE.md — portable-paths rule (§ 6 Git Hygiene, lockstep w/ orama)
#
# Additive coverage (does not replace scripts/review/repo_hygiene.py checks):
#   a) CLAUDE.md is NOT in PERSONAL_PATH_EXCEPTIONS — navigation doc stays scanned
#   b) The live CLAUDE.md on main passes scan_personal_paths (portable tokens only)
#   c) Synthetic CLAUDE.md fixtures prove concrete home-directory path leaks
#      are still blocked — enforcement is independent of how § 6 prose is worded
# Canonical rule: ../orama-system/docs/wiki/08-git-hygiene-and-branching.md
# ---------------------------------------------------------------------------
def test_claude_md_is_not_in_personal_path_exceptions():
    """CLAUDE.md must not appear in PERSONAL_PATH_EXCEPTIONS — it stays scanned."""
    repo_hygiene = load_repo_hygiene()
    assert "CLAUDE.md" not in repo_hygiene.PERSONAL_PATH_EXCEPTIONS


def test_claude_md_passes_personal_path_scan():
    """The live CLAUDE.md must contain no real workstation paths."""
    repo_hygiene = load_repo_hygiene()
    claude_md = ROOT / "CLAUDE.md"
    assert claude_md.exists(), "CLAUDE.md not found at repo root"

    errors = repo_hygiene.scan_personal_paths(ROOT, ["CLAUDE.md"])

    assert errors == [], (
        "CLAUDE.md contains a personal/workstation path — "
        "use ~, $REPO_ROOT, or $OPENCLAW_ROOT instead:\n" + "\n".join(errors)
    )


def test_claude_md_with_workstation_path_is_blocked(tmp_path):
    """scan_personal_paths blocks a CLAUDE.md that leaks a real developer path.

    Regression guard: hygiene enforcement on CLAUDE.md is unchanged regardless of
    how § 6 documents the rule (bullet text may evolve; the scanner does not).
    """
    repo_hygiene = load_repo_hygiene()
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "## Setup\n"
        "Run `bash /Users/johndoe/projects/perpetua-tools/scripts/setup.sh`\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["CLAUDE.md"])

    assert len(errors) == 1
    assert "CLAUDE.md:2" in errors[0]
    assert "/Users/johndoe/" in errors[0]


def test_claude_md_with_home_path_is_blocked(tmp_path):
    """Concrete Linux home-directory paths in CLAUDE.md are blocked."""
    repo_hygiene = load_repo_hygiene()
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "cd /home/devuser/code/perpetua-tools && npm install\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["CLAUDE.md"])

    assert len(errors) == 1
    assert "/home/devuser/" in errors[0]


def test_claude_md_with_portable_paths_passes(tmp_path):
    """CLAUDE.md using portable path tokens must pass the scan cleanly."""
    repo_hygiene = load_repo_hygiene()
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "## Setup\n"
        "Run from `$OPENCLAW_ROOT` or `$REPO_ROOT`.\n"
        "Shorthand: `~/projects/perpetua-tools`.\n"
        "Example path: /Users/you/projects is fine (placeholder username).\n",
        encoding="utf-8",
    )

    errors = repo_hygiene.scan_personal_paths(tmp_path, ["CLAUDE.md"])

    assert errors == [], f"Portable-path CLAUDE.md should pass: {errors}"


# ---------------------------------------------------------------------------
# full script smoke test
# ---------------------------------------------------------------------------
def test_repo_hygiene_script_runs_clean():
    """Running repo_hygiene.py on this repository exits 0."""
    result = subprocess.run(
        [sys.executable, "scripts/review/repo_hygiene.py", "."],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_personal_path_windows_placeholder_not_flagged(tmp_path):
    """Windows C:\\Users\\username placeholder must NOT be flagged — bug was group(2)=None."""
    f = tmp_path / "README.md"
    f.write_text("Copy files to C:\\Users\\username\\AppData\\Local\\hermes\n")
    mod = load_repo_hygiene()
    errors = mod.scan_personal_paths(tmp_path, ["README.md"])
    assert errors == [], f"placeholder path incorrectly flagged: {errors}"


def test_personal_path_windows_real_username_flagged(tmp_path):
    """Windows C:\\Users\\realname (non-placeholder) MUST be flagged."""
    f = tmp_path / "README.md"
    f.write_text("See C:\\Users\\alice\\Downloads\\repo\n")
    mod = load_repo_hygiene()
    errors = mod.scan_personal_paths(tmp_path, ["README.md"])
    assert any("alice" in e for e in errors), f"real username not flagged: {errors}"
