"""Tests for scripts/git/check_bash32_compat.py (canonical, synced to Perpetua-Tools).

macOS ships bash 3.2 as /bin/bash and git hooks run under it. The checker refuses
bash-4-only constructs on lines a commit adds to shell scripts; untouched legacy lines
are not re-flagged. Rules: bin/orama-system/skills/git-history-surgery/references/
bash-32-git-script-portability.md.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "git" / "check_bash32_compat.py"
spec = importlib.util.spec_from_file_location("check_bash32_compat_under_test", CHECKER)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

BAD = [
    'x="${y,,}"',
    'x="${y^^}"',
    'x="${y^}"',
    'x="${1,,}"',
    'printf "%s" "${@^^}"',
    'echo "${1@Q}"',
    'echo "${y@Q}"',
    "declare -A seen=()",
    "local -n ref=$1",
    "mapfile -t rows < f",
    "readarray -t rows < f",
    "cmd &>> log",
    "cmd |& tee log",
    'echo "${arr[-1]}"',
    "shopt -s globstar",
    "wait -n",
    "coproc worker { cat; }",
    "if mapfile -t rows < f; then :; fi",
    "if ! mapfile -t rows < f; then :; fi",
    "! mapfile -t rows < f",
    "while mapfile -t rows < f; do :; done",
    "x=$(mapfile -t rows < f)",
    "{ mapfile -t rows < f; }",
    "true && readarray -t rows < f",
    "declare -r -A seen=()",
    "declare -rA seen=()",
    "typeset -g -n ref=x",
    "local -i -n ref=$1",
    "cat <<EOF\n${v,,}\nEOF",
    'printf \'%s\\n\' "${v,,}"',
    'read -r line <<< "$value"\nmapfile -t rows < f',
    'cat <<< "$value"\nmapfile -t rows < f',
    "map\\\nfile -t rows < f",
    "declare \\\n  -A seen=()",
    "cat <<EOF\n$(\n  mapfile -t rows < f\n)\nEOF",
    "cat <<EOF\n`mapfile -t rows < f`\nEOF",
    "cat <<EOF\n$(printf '%s' ok; mapfile -t rows < f)\nEOF",
    "cat <<EOF\nvalue ${v,,}\nEOF",
    "cat <<EOF\n$(printf '%s' \"${v,,}\")\nEOF",
    "x=1; wait -n",
    "(wait -n)",
    "if shopt -s globstar; then :; fi",
    "true && shopt -s lastpipe",
    "printf '%s\\n' 'bash32: ok' \"${v,,}\"",
    "case $x in a) echo a ;&\n b) echo b ;; esac",
    "case $x in a) echo a ;;&\n *) echo b ;; esac",
]
GOOD = [
    "x=\"$(printf '%s' \"$y\" | tr '[:upper:]' '[:lower:]')\"",
    'while IFS= read -r line; do rows+=("$line"); done < f',
    'for p in ${parents[@]+"${parents[@]}"}; do :; done',
    'echo "${#arr[@]}" "${arr[${#arr[@]}-1]}" "${!arr[@]}"',
    "# mapfile is bash 4; do not use it",
    "cmd >>log 2>&1",
    'echo "${y,,}"  # bash32: ok (Linux-only cloud bootstrap)',
    "printf '%s\\n' '${v,,}'",
    "echo $'${v,,}' 'mapfile -t a'",
    'echo "do not mapfile -t x; declare -A y"',
    "declare -r -a seen=()",
    "declare -a seen=() -- -A",
    "echo then mapfile -t a",
    "cat <<'EOF'\nmapfile -t a < f\n${v,,}\nEOF",
    "cat <<EOF\nmapfile -t a < f\nEOF",
    "x=$((1<<2)); echo ${#x}",
    'read -r line <<< "$value"\necho ok',
    'cat <<< "$value"\ncat <<EOF\nmapfile -t a < f\nEOF',
    "echo a \\\n  b",
    "declare \\\n  -a seen=()",
    "cat <<EOF\n$(printf '%s' '${v,,}')\nEOF",
    "cat <<EOF\n$(\n  printf '%s' 'mapfile -t a'\n)\nEOF",
    "cat <<EOF\nplain `echo hi` text and \\$(mapfile -t a)\nEOF",
    "cat <<'EOF'\n$(\n  mapfile -t rows < f\n)\n`mapfile`\nEOF",
    "printf '%s\\n' wait -n",
    "echo shopt -s globstar",
    "echo 'case a ;& b' \";;&\"",
    "case $x in a) echo a ;;\n b) echo b ;; esac",
    "# case a ;& b",
    "echo ok  # bash32: ok (Linux-only)\n",
]


@pytest.mark.parametrize("line", BAD)
def test_bash4_constructs_are_flagged(line: str) -> None:
    """Flags every known bash-4-only construct in BAD."""
    assert mod.line_problems(line), line


@pytest.mark.parametrize("line", GOOD)
def test_portable_lines_pass(line: str) -> None:
    """Passes the portable, quoted, commented or pragma-marked lines in GOOD."""
    assert mod.line_problems(line) == [], line


def test_shell_detection() -> None:
    """Recognises shell scripts by extension, hook directory or shebang."""
    assert mod.is_shell_path("scripts/git/x.sh", b"")
    assert mod.is_shell_path(".githooks/pre-commit", b"")
    assert mod.is_shell_path("bin/tool", b"#!/usr/bin/env bash\n")
    assert mod.is_shell_path("bin/tool", b"#!/bin/sh\n")
    assert not mod.is_shell_path("bin/tool.py", b"#!/usr/bin/env python3\n")
    assert not mod.is_shell_path("docs/x.md", b"")


def _hermetic_env() -> dict[str, str]:
    """Environment with no user/system git config and no inherited repository variables."""
    probe = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True)
    local = set(probe.stdout.split())
    env = {key: value for key, value in os.environ.items() if key not in local}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    return env


def _git(repo: Path, *args: str) -> None:
    """Run git in ``repo`` under the hermetic environment, raising on failure."""
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=_hermetic_env())


def _git_out(repo: Path, *args: str) -> str:
    """Run git in ``repo`` under the hermetic environment and return stripped stdout."""
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=_hermetic_env()
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create a repo whose one commit holds a legacy script containing mapfile."""
    work = tmp_path / "repo"
    work.mkdir()
    _git(work, "init", "-q")
    _git(work, "config", "user.name", "t")
    _git(work, "config", "user.email", "t@example.invalid")
    script = work / "legacy.sh"
    script.write_text("#!/usr/bin/env bash\nmapfile -t a < f\n", encoding="utf-8", newline="\n")
    _git(work, "add", "legacy.sh")
    _git(work, "commit", "-qm", "legacy")
    return work


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the checker CLI against ``repo`` and return the completed process."""
    return subprocess.run(
        [sys.executable, str(CHECKER), "--repo", str(repo), *args],
        capture_output=True, text=True, check=False, env=_hermetic_env(),
    )


def test_staged_flags_only_added_lines(repo: Path) -> None:
    """Flags only staged added lines; the untouched legacy mapfile line is not re-flagged."""
    script = repo / "legacy.sh"
    script.write_text(script.read_text() + "echo ok\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "legacy.sh")
    assert _run(repo, "--staged").returncode == 0  # legacy mapfile line untouched
    script.write_text(script.read_text() + 'x="${y,,}"\n', encoding="utf-8", newline="\n")
    _git(repo, "add", "legacy.sh")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "legacy.sh:4" in result.stderr


def test_staged_reads_the_index_not_the_worktree(repo: Path) -> None:
    """Checks the staged blob even when the worktree copy has been cleaned."""
    script = repo / "new.sh"
    script.write_text("declare -A seen=()\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "new.sh")
    script.write_text("echo clean\n", encoding="utf-8", newline="\n")
    assert _run(repo, "--staged").returncode == 1


def test_range_mode_for_ci(repo: Path) -> None:
    """In --range mode flags lines a commit adds, and passes an empty range."""
    base = _git_out(repo, "rev-parse", "HEAD")
    (repo / "hook").write_text("#!/bin/bash\ncmd |& tee log\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "hook")
    _git(repo, "commit", "-qm", "hook")
    result = _run(repo, "--range", base, "HEAD")
    assert result.returncode == 1
    assert "hook:2" in result.stderr
    assert _run(repo, "--range", "HEAD", "HEAD").returncode == 0


def test_non_shell_files_are_ignored(repo: Path) -> None:
    """Ignores non-shell files even when they contain bash-4 text."""
    (repo / "notes.md").write_text('Use `${y,,}` only in bash 4.\n', encoding="utf-8", newline="\n")
    _git(repo, "add", "notes.md")
    assert _run(repo, "--staged").returncode == 0


# --- lexical, lossless, forward-only behaviour through the CLI -------------------------


def _commit(repo: Path, message: str = "c") -> str:
    """Commit the index with ``message`` and return the new HEAD id."""
    _git(repo, "commit", "-qm", message)
    return _git_out(repo, "rev-parse", "HEAD")


def _stage(repo: Path, name: str, body: str | bytes) -> None:
    """Write ``body`` to ``name`` (creating parents) and stage it."""
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(body, bytes):
        target.write_bytes(body)
    else:
        target.write_text(body, encoding="utf-8", newline="\n")
    _git(repo, "add", "--", name)


def _index_entry(repo: Path, name: str, data: bytes, mode: str = "100644") -> None:
    """Add ``name`` to the index with no worktree file, so any OS can hold the name or mode."""
    oid = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input=data, check=True, capture_output=True, env=_hermetic_env(),
    ).stdout.decode("ascii").strip()
    # protectNTFS (on by default in Git for Windows) refuses such names in a new index entry.
    _git(repo, "-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo", f"{mode},{oid},{name}")


def _stage_any_name(repo: Path, name: str, body: str) -> None:
    """Stage ``body`` as ``name``; index only where this filesystem cannot hold that name."""
    try:
        _stage(repo, name, body)
    except OSError:
        _index_entry(repo, name, body.encode("utf-8"))


def _stage_symlink(repo: Path, name: str, target: str) -> None:
    """Stage ``name`` as a symlink to ``target``; index only without the privilege to make one."""
    try:
        os.symlink(target, repo / name)
    except OSError:
        _index_entry(repo, name, target.encode("utf-8"), "120000")
    else:
        _git(repo, "add", "--", name)


def test_continued_declare_with_added_option_line_is_rejected(repo: Path) -> None:
    """Rejects an added -A option line continued under an older declare."""
    _stage(repo, "decl.sh", "#!/usr/bin/env bash\ndeclare \\\n  seen=()\n")
    _commit(repo)
    _stage(repo, "decl.sh", "#!/usr/bin/env bash\ndeclare \\\n  -A seen=()\n")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "decl.sh:3" in result.stderr  # first ADDED line of the logical line


def test_continued_declare_unchanged_is_not_reflagged(repo: Path) -> None:
    """Does not re-flag an unchanged continued declare when another line is added."""
    _stage(repo, "decl.sh", "#!/usr/bin/env bash\ndeclare \\\n  -A seen=()\n")
    _commit(repo)
    _stage(repo, "decl.sh", "#!/usr/bin/env bash\ndeclare \\\n  -A seen=()\necho tail\n")
    assert _run(repo, "--staged").returncode == 0


def test_heading_like_body_line_does_not_hide_a_later_added_line(repo: Path) -> None:
    """A heredoc body line starting with ++ does not hide a later added bad line."""
    _stage(repo, "doc.sh", "#!/usr/bin/env bash\necho start\n")
    _commit(repo)
    _stage(repo, "doc.sh", "#!/usr/bin/env bash\necho start\ncat <<EOF\n++ heading\nEOF\nmapfile -t a < f\n")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "doc.sh:6" in result.stderr


def test_quoted_heredoc_body_is_data(repo: Path) -> None:
    """Treats a quoted heredoc body as data, so bash-4 text inside it passes."""
    _stage(repo, "doc.sh", "#!/usr/bin/env bash\ncat <<'EOF'\n++ heading\nmapfile -t a < f\n${v,,}\nEOF\n")
    assert _run(repo, "--staged").returncode == 0


def test_unquoted_heredoc_body_keeps_expansions_only(repo: Path) -> None:
    """Judges only the expansions in an unquoted heredoc body, not its other text."""
    _stage(repo, "doc.sh", "#!/usr/bin/env bash\ncat <<EOF\nmapfile -t a < f\nEOF\n")
    assert _run(repo, "--staged").returncode == 0
    _stage(repo, "doc.sh", "#!/usr/bin/env bash\ncat <<EOF\nvalue ${v,,}\nEOF\n")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "doc.sh:3" in result.stderr


ODD_NAMES = ["my script.sh", 'a"b.sh', "tab\tname.sh", "dir with space/x.sh"]
GIT_CONFIGS = [(), ("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true")]


@pytest.mark.parametrize("name", ODD_NAMES)
@pytest.mark.parametrize("config", GIT_CONFIGS)
def test_odd_filenames_and_diff_config_in_staged_mode(repo: Path, name: str, config: tuple[str, ...]) -> None:
    """Reports odd filenames correctly in staged mode under diff prefix settings."""
    if config:
        _git(repo, "config", *config)
    _stage_any_name(repo, name, "#!/usr/bin/env bash\nmapfile -t a < f\n")
    result = _run(repo, "--staged")
    assert result.returncode == 1, result.stderr
    assert f"{name}:2" in result.stderr


@pytest.mark.parametrize("name", ODD_NAMES)
@pytest.mark.parametrize("config", GIT_CONFIGS)
def test_odd_filenames_and_diff_config_in_range_mode(repo: Path, name: str, config: tuple[str, ...]) -> None:
    """Reports odd filenames correctly in range mode under diff prefix settings."""
    if config:
        _git(repo, "config", *config)
    base = _git_out(repo, "rev-parse", "HEAD")
    _stage_any_name(repo, name, "#!/usr/bin/env bash\nmapfile -t a < f\n")
    _commit(repo)
    result = _run(repo, "--range", base, "HEAD")
    assert result.returncode == 1, result.stderr
    assert f"{name}:2" in result.stderr


def test_pure_move_of_legacy_file_adds_nothing(repo: Path) -> None:
    """A pure rename of a legacy script adds no lines and is not flagged."""
    (repo / "sub").mkdir()
    _git(repo, "mv", "legacy.sh", "sub/moved.sh")
    assert _run(repo, "--staged").returncode == 0
    base = _git_out(repo, "rev-parse", "HEAD")
    _commit(repo)
    assert _run(repo, "--range", base, "HEAD").returncode == 0


def test_move_with_an_added_bad_line_is_flagged_at_that_line(repo: Path) -> None:
    """A rename plus one added bad line is flagged at that line only."""
    _git(repo, "mv", "legacy.sh", "moved.sh")
    moved = repo / "moved.sh"
    moved.write_text(moved.read_text() + 'x="${y,,}"\n', encoding="utf-8", newline="\n")
    _git(repo, "add", "moved.sh")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "moved.sh:3" in result.stderr and "moved.sh:2" not in result.stderr


def test_symlink_replaced_by_regular_script_is_scanned(repo: Path) -> None:
    """Scans a regular script that replaces a symlink at the same path."""
    _stage_symlink(repo, "link.sh", "legacy.sh")
    _commit(repo)
    (repo / "link.sh").unlink(missing_ok=True)
    # With core.symlinks=false a plain ``add`` would keep the symlink mode.
    _git(repo, "rm", "-q", "--cached", "link.sh")
    _stage(repo, "link.sh", "#!/usr/bin/env bash\nmapfile -t a < f\n")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "link.sh:2" in result.stderr


def test_symlinks_themselves_are_not_scanned(repo: Path) -> None:
    """Does not scan symlinks, whose target text is not script content."""
    _stage_symlink(repo, "link.sh", "mapfile -t a < f")
    assert _run(repo, "--staged").returncode == 0


def test_shell_file_git_calls_binary_is_still_checked(repo: Path) -> None:
    """Still checks a shell file that git treats as binary because of NUL bytes."""
    body = b"#!/usr/bin/env bash\nmapfile -t a < f\n" + b"\0" * 8
    _stage(repo, "bin.sh", body)
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "bin.sh:2" in result.stderr


def test_clean_binary_classified_shell_file_passes(repo: Path) -> None:
    """Passes a clean shell file that git classifies as binary."""
    _stage(repo, "bin.sh", b"#!/usr/bin/env bash\necho ok\n\0\0")
    assert _run(repo, "--staged").returncode == 0


def test_name_that_is_not_utf8_is_still_checked(repo: Path) -> None:
    """A tracked name with a non-UTF-8 byte is scanned and reported, not a traceback."""
    oid = _git_out(repo, "rev-parse", "HEAD:legacy.sh")
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--index-info"],
        input=b"100644 " + oid.encode("ascii") + b"\todd\xff.sh\n",
        check=True, capture_output=True, env=_hermetic_env(),
    )
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "bash 3.2 incompatible: odd" in result.stderr and "Traceback" not in result.stderr


def test_git_failure_fails_closed(repo: Path) -> None:
    """Exits 1 with a failed-closed message when git cannot resolve the range."""
    result = _run(repo, "--range", "no-such-ref", "HEAD")
    assert result.returncode == 1
    assert "failed closed" in result.stderr


def test_not_a_repository_fails_closed(tmp_path: Path) -> None:
    """Exits 1 with a failed-closed message outside a git repository."""
    result = _run(tmp_path, "--staged")
    assert result.returncode == 1
    assert "failed closed" in result.stderr


# --- round 3: here-string, heredoc substitutions, rename identity, --base -------------


def test_heredoc_substitution_keeps_physical_line_numbers() -> None:
    """A multiline $( ) in an unquoted heredoc is reported at its physical line."""
    src = "cat <<EOF\ntext\n$(\n  :\n  mapfile -t rows < f\n)\nEOF\n"
    found = mod.scan_script(src, {5})
    assert found and found[0][0] == 5
    assert mod.scan_script(src, {2}) == []


def test_nested_unquoted_heredocs_finish_and_still_report_depth2() -> None:
    """Boundary scans skip body segmentation so deep nesting stays linear; depth-2 still fires."""
    import time

    def nested(depth: int) -> str:
        """Build an unquoted heredoc whose body nests ``depth`` command substitutions with heredocs."""
        parts = ["#!/usr/bin/env bash\ncat <<EOF\n"]
        for i in range(depth):
            parts.append(f"$(cat <<EOF{i}\n")
        # Expansion kept by unquoted-heredoc masking (plain mapfile there is data).
        parts.append("value ${v,,}\n")
        for i in range(depth - 1, -1, -1):
            parts.append(f"EOF{i}\n)\n")
        parts.append("EOF\n")
        return "".join(parts)

    depth2 = nested(2)
    # Physical line of ${v,,}: shebang(1) cat(2) open0(3) open1(4) value(5)
    found = mod.scan_script(depth2, {5})
    assert found and found[0][0] == 5, found

    t0 = time.perf_counter()
    segs = mod.lex(nested(18))
    elapsed = time.perf_counter() - t0
    assert len(segs) >= 2
    assert elapsed < 2.0, f"nested heredoc lex took {elapsed:.3f}s (expected linear)"


def test_pragma_only_from_a_real_comment() -> None:
    """The marker inside quotes is data; a trailing comment pragma still suppresses."""
    quoted = "printf '%s\\n' 'bash32: ok' \"${v,,}\"\n"
    assert mod.scan_script(quoted, {1})
    real = 'echo "${v,,}"  # bash32: ok (Linux-only)\n'
    assert mod.scan_script(real, {1}) == []


def test_rename_and_new_directory_prefix_does_not_borrow_hunks(repo: Path) -> None:
    """Untouched moved.sh stays clean when a new x.sh/child.sh shares the old name prefix."""
    _stage(repo, "x.sh", "#!/usr/bin/env bash\nmapfile -t a < f\n")
    _commit(repo)
    _git(repo, "mv", "x.sh", "moved.sh")
    _stage(repo, "x.sh/child.sh", "#!/usr/bin/env bash\necho a\necho b\n")
    result = _run(repo, "--staged")
    assert result.returncode == 0, result.stderr
    assert "moved.sh" not in result.stderr


def test_rename_and_new_directory_prefix_still_flags_child(repo: Path) -> None:
    """The same layout still flags a bad line added in the child file itself."""
    _stage(repo, "x.sh", "#!/usr/bin/env bash\nmapfile -t a < f\n")
    _commit(repo)
    _git(repo, "mv", "x.sh", "moved.sh")
    _stage(repo, "x.sh/child.sh", "#!/usr/bin/env bash\necho a\nmapfile -t b < f\n")
    result = _run(repo, "--staged")
    assert result.returncode == 1
    assert "x.sh/child.sh:3" in result.stderr and "moved.sh" not in result.stderr


def _repo_with_bad_line_in_head(repo: Path) -> str:
    """Commit a bad script on top of the fixture; return the earlier commit id."""
    earlier = _git_out(repo, "rev-parse", "HEAD")
    _stage(repo, "later.sh", "#!/usr/bin/env bash\nmapfile -t a < f\n")
    _commit(repo)
    return earlier


def test_staged_without_base_compares_against_head(repo: Path) -> None:
    """Without --base the bad line already in HEAD is not an added line."""
    _repo_with_bad_line_in_head(repo)
    _stage(repo, "other.sh", "#!/usr/bin/env bash\necho ok\n")
    assert _run(repo, "--staged").returncode == 0


def test_staged_base_compares_against_that_commit(repo: Path) -> None:
    """With --base REV the index is compared with REV, so HEAD's bad line is found."""
    earlier = _repo_with_bad_line_in_head(repo)
    result = _run(repo, "--staged", "--base", earlier)
    assert result.returncode == 1
    assert "later.sh:2" in result.stderr


def test_staged_base_equal_to_head_matches_default(repo: Path) -> None:
    """--base HEAD behaves like the default."""
    _repo_with_bad_line_in_head(repo)
    assert _run(repo, "--staged", "--base", "HEAD").returncode == 0


def test_staged_bad_base_fails_closed(repo: Path) -> None:
    """An unknown REV, or one that is not a commit, exits 1 naming --base."""
    for rev in ("no-such-rev", "-bad", "HEAD:legacy.sh"):
        result = _run(repo, "--staged", f"--base={rev}")
        assert result.returncode == 1, rev
        assert "--base" in result.stderr and "failed closed" in result.stderr, rev


def test_base_requires_staged(repo: Path) -> None:
    """--base without --staged is a usage error."""
    assert _run(repo, "--range", "HEAD", "HEAD", "--base", "HEAD").returncode == 2


# --- round 4: one lexer for substitutions, shopt option words ----------------------------
# Each pair is (executable construct that must be flagged, data look-alike that must pass).
# Every pair runs through the pure scanner and through both CLI entry points.

HDR = "#!/usr/bin/env bash\n"
LEXER_PAIRS = {
    # a ')' inside a comment must not end the substitution (executable: mapfile follows it)
    "comment-paren-in-heredoc-substitution": (
        HDR + "cat <<EOF\n$(echo hi # )\n  mapfile -t rows < f\n)\nEOF\n",
        HDR + "cat <<EOF\n$(echo hi # (\n)\nmapfile -t rows < f\nEOF\n",
    ),
    # a case-pattern ')' must not end the substitution
    "case-pattern-in-heredoc-substitution": (
        HDR + "cat <<EOF\n$(case $x in a) mapfile -t rows < f ;; esac)\nEOF\n",
        HDR + "cat <<EOF\n$(case $x in a) echo a ;; esac)\nmapfile -t rows < f\nEOF\n",
    ),
    "case-pattern-multiline-and-optional-paren": (
        HDR + "cat <<EOF\n$(\n  case $x in\n    (a|b) echo ok ;;\n    c) mapfile -t r < f ;;\n  esac\n)\nEOF\n",
        HDR + "cat <<EOF\n$(\n  case $x in\n    (a|b) echo ok ;;\n    c) echo c ;;\n  esac\n)\nmapfile -t r < f\nEOF\n",
    ),
    # '$(' as plain data: comment in code, quoted case pattern, heredoc text
    "dollar-paren-comment-vs-code": (
        HDR + "echo $(mapfile -t rows < f)\n",
        HDR + "# $(mapfile -t rows < f)\necho ok\n",
    ),
    "dollar-paren-case-pattern-vs-code": (
        HDR + "case $x in\n  a) echo $(mapfile -t rows < f) ;;\nesac\n",
        HDR + "case $x in\n  '$(mapfile -t rows < f)') echo ok ;;\nesac\n",
    ),
    "dollar-paren-heredoc-data-vs-code": (
        HDR + "cat <<EOF\n$(mapfile -t rows < f)\nEOF\n",
        HDR + "cat <<'EOF'\n$(mapfile -t rows < f)\nEOF\n",
    ),
    "nested-substitution-quote-and-comment": (
        HDR + "cat <<EOF\n$(echo \"a)\" $(echo b) # )\n  mapfile -t r < f\n)\nEOF\n",
        HDR + "cat <<EOF\n$(echo \"a)\" $(echo b) # mapfile -t r < f\n)\nEOF\n",
    ),
    # shopt: the option list ends at the command boundary, not at '#' or end of line
    "shopt-globstar-in-list": (
        HDR + "shopt -s extglob globstar\n",
        HDR + "shopt -s extglob; echo globstar\n",
    ),
    "shopt-lastpipe-second-command": (
        HDR + "shopt -s nullglob; shopt -s lastpipe\n",
        HDR + "shopt -s nullglob && echo lastpipe\n",
    ),
    "shopt-pipe-and-background-boundaries": (
        HDR + "shopt -s globstar | cat\n",
        HDR + "shopt -s nullglob | grep globstar\n",
    ),
    "shopt-quoted-punctuation-is-not-a-boundary": (
        HDR + "shopt -s nullglob extglob globstar\n",
        HDR + "shopt -s nullglob 'a;b' extglob\nprintf '%s\\n' globstar\n",
    ),
    # round 5: quoted punctuation before the option must not hide it; a real separator
    # before the look-alike text must still end the command
    "shopt-quoted-punctuation-before-globstar": (
        HDR + "shopt -s extglob ';' globstar\n",
        HDR + "shopt -s extglob ';' ; echo globstar\n",
    ),
    "shopt-quoted-punctuation-before-lastpipe-keeps-real-separator": (
        HDR + "shopt -s ';' lastpipe\n",
        HDR + "shopt -s ';' nullglob && echo lastpipe\n",
    ),
    # round 5: a quoted literal option name is still the option
    "shopt-single-quoted-literal": (
        HDR + "shopt -s 'globstar'\n",
        HDR + "shopt -s 'nullglob'; echo 'globstar'\n",
    ),
    "shopt-double-quoted-literal": (
        HDR + 'shopt -s "lastpipe"\n',
        HDR + 'shopt -s "nullglob"; echo "lastpipe"\n',
    ),
    "shopt-quoted-flag-and-split-quoting": (
        HDR + "shopt '-s' 'glob'star\n",
        HDR + "shopt '-u' 'globstar'\n",
    ),
    "shopt-ansi-quoted-literal": (
        HDR + "shopt -s $'globstar'\n",
        HDR + "shopt -s $'nullglob'\n",
    ),
    "shopt-quoted-command-lookalike-is-not-a-command": (
        HDR + "if shopt -s globstar; then :; fi\n",
        HDR + "'if' shopt -s globstar\n",
    ),
    # round 5: `case x in esac` is an empty case; its frame must close at esac
    "empty-case-closes-frame-in-heredoc-substitution": (
        HDR + "cat <<EOF\n$(case x in esac; mapfile -t rows < f)\nEOF\n",
        HDR + "cat <<EOF\n$(case x in esac)\nmapfile -t rows < f\nEOF\n",
    ),
    "empty-case-then-real-pattern-case": (
        HDR + "cat <<EOF\n$(case x in esac)$(case y in a) mapfile -t r < f ;; esac)\nEOF\n",
        HDR + "cat <<EOF\n$(case x in esac)$(case y in a) echo a ;; esac)\nmapfile -t r < f\nEOF\n",
    ),
    "shopt-query-does-not-enable": (
        HDR + "shopt -s globstar\n",
        HDR + "shopt -q globstar\nshopt -u lastpipe\n",
    ),
    # round 6: the first word after ``case`` is the selector, even when it is spelled ``in``
    "case-selector-named-in-closes-frame": (
        HDR + "cat <<EOF\n$(case in in esac; mapfile -t rows < f)\nEOF\n",
        HDR + "cat <<EOF\n$(case in in esac)\nmapfile -t rows < f\nEOF\n",
    ),
    "case-quoted-selector-named-in-closes-frame": (
        HDR + "cat <<EOF\n$(case \"in\" in esac; mapfile -t rows < f)\nEOF\n",
        HDR + "cat <<EOF\n$(case \"in\" in esac)\nmapfile -t rows < f\nEOF\n",
    ),
    "case-substitution-selector-closes-frame": (
        HDR + "cat <<EOF\n$(case $(echo a) in esac; mapfile -t rows < f)\nEOF\n",
        HDR + "cat <<EOF\n$(case $(echo a) in esac)\nmapfile -t rows < f\nEOF\n",
    ),
    "case-selector-substitution-has-literal-suffix": (
        HDR + "cat <<EOF\n$(case $(mapfile -t rows < f)in in esac)\nEOF\n",
        HDR + "cat <<EOF\n$(case $(printf x)in in esac)\nmapfile -t rows < f\nEOF\n",
    ),
    "case-selector-backtick-has-literal-suffix": (
        HDR + "cat <<EOF\n$(case `mapfile -t rows < f`in in esac)\nEOF\n",
        HDR + "cat <<EOF\n$(case `printf x`in in esac)\nmapfile -t rows < f\nEOF\n",
    ),
    "case-selector-on-its-own-line-before-in": (
        HDR + "cat <<EOF\n$(case in\nin esac; mapfile -t rows < f)\nEOF\n",
        HDR + "cat <<EOF\n$(case in\nin esac)\nmapfile -t rows < f\nEOF\n",
    ),
    # round 6: supported ANSI-C escapes are decoded (never evaluated); a doubled backslash
    # is a literal backslash, so the same spelling is then not an option name
    "shopt-ansi-c-hex-escape": (
        HDR + "shopt -s $'glob\\x73tar'\n",
        HDR + "shopt -s $'glob\\\\x73tar'\n",
    ),
    "shopt-ansi-c-octal-escape": (
        HDR + "shopt -s $'glob\\163tar'\n",
        HDR + "shopt -s $'glob\\\\163tar'\n",
    ),
    "shopt-ansi-c-unicode-escape": (
        HDR + "shopt -s $'glob\\u0073tar'\n",
        HDR + "shopt -s $'glob\\\\u0073tar'\n",
    ),
    "shopt-ansi-c-long-unicode-escape": (
        HDR + "shopt -s $'lastpi\\U00000070e'\n",
        HDR + "shopt -s $'lastpi\\\\U00000070e'\n",
    ),
    "shopt-ansi-c-nul-ends-the-literal": (
        HDR + "shopt -s $'globstar\\x00junk'\n",
        HDR + "shopt -s $'glob\\x00star'\n",
    ),
    # round 6: backslash-newline inside double quotes is removed, as bash does
    "shopt-double-quoted-line-continuation": (
        HDR + 'shopt -s "glob\\\nstar"\n',
        HDR + 'shopt -s "null\\\nglob"\n',
    ),
    "shopt-double-quoted-continuation-in-second-word": (
        HDR + 'shopt -s nullglob "last\\\npipe"\n',
        HDR + 'shopt -s nullglob; echo "last\\\npipe"\n',
    ),
}


@pytest.mark.parametrize("name", sorted(LEXER_PAIRS))
def test_lexer_pair_scanner(name: str) -> None:
    """Scanner: the executable fixture is flagged, its data look-alike passes."""
    bad, good = LEXER_PAIRS[name]
    every = lambda s: set(range(1, s.count("\n") + 2))  # noqa: E731
    assert mod.scan_script(bad, every(bad)), f"{name}: executable construct missed"
    assert mod.scan_script(good, every(good)) == [], f"{name}: data was flagged"


@pytest.mark.parametrize("name", sorted(LEXER_PAIRS))
def test_lexer_pair_staged_entry_point(repo: Path, name: str) -> None:
    """--staged: same pairs through the CLI."""
    bad, good = LEXER_PAIRS[name]
    _stage(repo, "t.sh", bad)
    assert _run(repo, "--staged").returncode == 1, f"{name}: executable construct missed"
    _stage(repo, "t.sh", good)
    result = _run(repo, "--staged")
    assert result.returncode == 0, f"{name}: data was flagged: {result.stderr}"


@pytest.mark.parametrize("name", sorted(LEXER_PAIRS))
def test_lexer_pair_range_entry_point(repo: Path, name: str) -> None:
    """--range: same pairs through the CLI."""
    bad, good = LEXER_PAIRS[name]
    base = _git_out(repo, "rev-parse", "HEAD")
    _stage(repo, "t.sh", bad)
    bad_head = _commit(repo, "bad")
    assert _run(repo, "--range", base, bad_head).returncode == 1, f"{name}: executable construct missed"
    _git(repo, "reset", "-q", "--hard", base)
    _stage(repo, "t.sh", good)
    good_head = _commit(repo, "good")
    result = _run(repo, "--range", base, good_head)
    assert result.returncode == 0, f"{name}: data was flagged: {result.stderr}"

