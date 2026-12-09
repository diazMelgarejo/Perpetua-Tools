#!/usr/bin/env python3
"""Refuse bash-4-only constructs in shell scripts a commit adds lines to (stdlib only).

macOS ships bash 3.2 as /bin/bash, and git hooks and helper scripts run under it. A
bash-4 construct there either fails ("bad substitution", "command not found") or, in a
test script, can end the run early with status 0 so skipped checks look green.

Forward-only: a finding is reported only when the offending logical line (backslash
continuations joined) contains at least one line the change adds. Untouched legacy
statements are never re-checked, a pure rename adds nothing, and a continuation line
added under an old ``declare \\`` is judged together with it.

How it works, in three independent steps (no diff body is ever interpreted):

1. Paths and blob ids come from ``git diff --raw -z -M --diff-filter=ACMRT`` (staged, or
   ``BASE...HEAD``). Only regular files (mode 100644/100755) are scanned; symlinks and
   gitlinks are skipped. The file is read whole with ``git cat-file blob``.
2. Added line numbers come from the ``@@`` hunk headers of ``git diff -U0 --text`` for
   that file (renames diff against their source). A file Git would call binary is still
   scanned: its text is checked like any other.
3. A small lexer masks single-quoted and ``$'..'`` strings, comments and quoted-delimiter
   heredoc bodies; unquoted heredoc bodies keep only their expansions; double quotes keep
   only expansions. Command positions are line start, ``; & | ( {``, ``$(``, backtick and
   the words ``if elif while until then do else ! time``.

Every git call checks its exit status and fails closed (exit 1, message on stderr).

Shell scripts: ``*.sh``/``*.bash``, anything under ``.githooks/``, or a file whose
first line is a ``bash``/``sh`` shebang. A logical line that must stay bash-4 (Linux-only
tooling) carries ``# bash32: ok (<reason>)``.

Not checkable lexically, so covered by running scripts under /bin/bash in tests: an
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
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PRAGMA = "bash32: ok"
SCANNED_MODES = frozenset({"100644", "100755"})
HEAD_BYTES = 200

_NAME = r"(?:[A-Za-z_][A-Za-z0-9_]*(?:\[[^]]*\])?|[0-9]+|[@*])"
_START = r"(?:^|[;&|()`]|(?<!\$)\{(?=\s))"
_KEYWORD = r"(?<![\w$.-])(?:if|elif|while|until|then|do|else|time|!)(?=\s)"
CMD = _START + r"\s*(?:" + _KEYWORD + r"\s+)*"  # a command word may follow this

RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\$\{" + _NAME + r"(?:,,?|\^\^?)[^}]*\}"),
     "case conversion ${v,,}/${v^^} is bash 4; use tr '[:upper:]' '[:lower:]'"),
    (re.compile(r"\$\{" + _NAME + r"@[QEPAaUuLK]\}"), "${v@op} transformation is bash 4.4"),
    (re.compile(CMD + r"(?:mapfile|readarray)(?![\w-])"),
     "mapfile/readarray are bash 4; use while IFS= read -r"),
    (re.compile(r"&>>"), "&>> is bash 4; use >>file 2>&1"),
    (re.compile(r"(?<!\|)\|&"), "|& is bash 4; use 2>&1 |"),
    (re.compile(r"\$\{" + r"[A-Za-z_][A-Za-z0-9_]*\[-[0-9]+\]\}"),
     "negative array index is bash 4.3; use ${a[${#a[@]}-1]}"),
    (re.compile(r"\bshopt\s+-s\b[^#]*\b(?:globstar|lastpipe)\b"), "globstar/lastpipe are bash 4"),
    (re.compile(r"\bwait\s+-n\b"), "wait -n is bash 4.3"),
    (re.compile(CMD + r"coproc(?![\w-])"), "coproc is bash 4"),
)
DECLARE_MESSAGE = "associative arrays (-A) and namerefs (-n) are bash 4"
_DECLARE = re.compile(CMD + r"(?:declare|local|typeset)(?![\w-])")
_OPTION_WORD = re.compile(r"[-+][A-Za-z]+")
_SHEBANG = re.compile(rb"^#![^\n]*\b(?:ba)?sh\b")
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_HEREDOC_EXPANSION = re.compile(r"(?<!\\)\$\{[^}]*\}|(?<!\\)\$\([^)]*\)")
_DELIMITER_END = " \t\n;&|<>()"


@dataclass(frozen=True)
class Segment:
    """One logical line: masked text, raw text, and its first/last physical line (1-based)."""

    text: str
    raw: str
    first: int
    last: int


class _Lexer:
    """Single pass over a script that yields masked logical lines (see module docstring)."""

    def __init__(self, source: str) -> None:
        """Set up lexer state over ``source``: cursor, line count, nesting stack, buffers."""
        self.src = source
        self.n = len(source)
        self.i = 0
        self.line = 1
        self.stack: list[str] = []  # dq, sub, paren, arith, param, bt
        self.out: list[str] = []
        self.seg_start = 0
        self.seg_first = 1
        self.segments: list[Segment] = []
        self.pending: list[tuple[str, bool, bool]] = []  # (delimiter, quoted, strip tabs)

    # -- helpers -------------------------------------------------------------------
    def _top(self) -> str:
        """Return the innermost open construct (``base`` outside any quoting or expansion)."""
        return self.stack[-1] if self.stack else "base"

    def _flush(self, end: int) -> None:
        """End the current logical line at ``end``; keep it only if its masked text is not blank."""
        text = "".join(self.out)
        if text.strip():
            self.segments.append(Segment(text, self.src[self.seg_start:end], self.seg_first, self.line))
        self.out = []

    def _restart(self) -> None:
        """Begin a new logical line at the cursor."""
        self.seg_start = self.i
        self.seg_first = self.line

    def _skip_quoted(self, close_at: int) -> None:
        """Mask src[i:close_at+1] (a quoted string) and keep the line count right."""
        self.line += self.src.count("\n", self.i, close_at + 1)
        self.out.append("' '")
        self.i = close_at + 1

    # -- constructs ----------------------------------------------------------------
    def _single_quote(self) -> None:
        """Mask a single-quoted string; an unterminated one runs to the end of the source."""
        close = self.src.find("'", self.i + 1)
        self._skip_quoted(self.n - 1 if close < 0 else close)

    def _ansi_quote(self) -> None:
        """Mask a ``$'..'`` string, honouring backslash escapes."""
        j = self.i + 2
        while j < self.n and self.src[j] != "'":
            j += 2 if self.src[j] == "\\" else 1
        self._skip_quoted(min(j, self.n - 1))

    def _heredoc_start(self) -> bool:
        """Register a ``<<``/``<<-`` heredoc delimiter; False when no delimiter follows."""
        src, j = self.src, self.i + 2
        strip = src[j:j + 1] == "-"
        j += strip
        while j < self.n and src[j] in " \t":
            j += 1
        if j >= self.n or not (src[j].isalpha() or src[j] in "_'\"\\"):
            return False
        word, quoted = [], False
        while j < self.n and src[j] not in _DELIMITER_END:
            ch = src[j]
            if ch in "'\"":
                close = src.find(ch, j + 1)
                close = self.n - 1 if close < 0 else close
                word.append(src[j + 1:close])
                j, quoted = close + 1, True
            elif ch == "\\":
                word.append(src[j + 1:j + 2])
                j, quoted = j + 2, True
            else:
                word.append(ch)
                j += 1
        self.pending.append(("".join(word), quoted, strip))
        self.out.append("<<")
        self.i = j
        return True

    def _heredoc_bodies(self) -> None:
        """Consume pending heredoc bodies that start at the current line."""
        for delimiter, quoted, strip in self.pending:
            while self.i < self.n:
                eol = self.src.find("\n", self.i)
                end = self.n if eol < 0 else eol
                body = self.src[self.i:end]
                check = body.rstrip("\r")
                if strip:
                    check = check.lstrip("\t")
                if check == delimiter:
                    self.i, self.line = (self.n if eol < 0 else eol + 1), self.line + 1
                    break
                if not quoted:
                    expansions = _HEREDOC_EXPANSION.findall(body)
                    if expansions:
                        self.segments.append(Segment(" ".join(expansions), body, self.line, self.line))
                self.i, self.line = (self.n if eol < 0 else eol + 1), self.line + 1
        self.pending = []

    def _newline(self) -> None:
        """Handle a newline: continue inside ``"``/``${``, else end the line and read heredocs."""
        if self._top() in ("dq", "param"):
            self.out.append(" ")
            self.line += 1
            self.i += 1
            return
        self._flush(self.i)
        self.line += 1
        self.i += 1
        if self.pending:
            self._heredoc_bodies()
        self._restart()

    def _open_expansion(self) -> bool:
        """Handle ``$(``, ``$((``, ``${`` and backtick; True when consumed."""
        src, i = self.src, self.i
        if src.startswith("$((", i):
            self.stack.append("arith")
            self.out.append("$((")
            self.i += 3
        elif src.startswith("$(", i):
            self.stack.append("sub")
            self.out.append("$(")
            self.i += 2
        elif src.startswith("${", i):
            self.stack.append("param")
            self.out.append("${")
            self.i += 2
        elif src[i] == "`":
            if self._top() == "bt":
                self.stack.pop()
            else:
                self.stack.append("bt")
            self.out.append("`")
            self.i += 1
        else:
            return False
        return True

    def _step_dq(self, ch: str) -> None:
        """Advance one character inside double quotes, keeping only expansions."""
        if ch == '"':
            self.stack.pop()
            self.out.append('"')
            self.i += 1
        elif ch == "\\":
            self.line += self.src[self.i + 1:self.i + 2] == "\n"
            self.out.append(" ")
            self.i += 2
        elif ch in "$`" and self._open_expansion():
            return
        else:
            self.out.append(" ")
            self.i += 1

    def _step_code(self, ch: str) -> None:
        """Advance one code character: quotes, comments, heredocs, expansions, brackets."""
        src, top = self.src, self._top()
        if ch == "\\":
            self.line += src[self.i + 1:self.i + 2] == "\n"
            self.out.append(" ")
            self.i += 2
        elif ch == "'":
            self._single_quote()
        elif ch == "$" and src.startswith("$'", self.i):
            self._ansi_quote()
        elif ch == '"':
            self.stack.append("dq")
            self.out.append('"')
            self.i += 1
        elif ch in "$`" and self._open_expansion():
            return
        elif ch == "#" and top != "param" and (self.i == 0 or src[self.i - 1] in " \t\r\n;&|("):
            end = src.find("\n", self.i)
            self.i = self.n if end < 0 else end
        elif ch == "<" and src.startswith("<<", self.i) and not src.startswith("<<<", self.i) \
                and top in ("base", "sub", "paren", "bt") and self._heredoc_start():
            return
        elif ch == "(" and top != "param":
            self._open_paren()
        elif ch == ")" and top != "param":
            self._close_paren(top)
        elif ch == "}" and top == "param":
            self.stack.pop()
            self.out.append("}")
            self.i += 1
        else:
            self.out.append(ch)
            self.i += 1

    def _open_paren(self) -> None:
        """Open a ``((`` arithmetic or ``(`` subshell/group context."""
        if self.src.startswith("((", self.i):
            self.stack.append("arith")
            self.out.append("((")
            self.i += 2
        else:
            self.stack.append("paren")
            self.out.append("(")
            self.i += 1

    def _close_paren(self, top: str) -> None:
        """Close ``))``, ``)`` or a case-pattern terminator according to the enclosing context."""
        if top == "arith" and self.src.startswith("))", self.i):
            self.stack.pop()
            self.out.append("))")
            self.i += 2
            return
        if top in ("sub", "paren"):
            self.stack.pop()
            self.out.append(")")
        else:  # case-pattern terminator at the base level: a command may follow
            self.out.append(";" if top == "base" else ")")
        self.i += 1

    def run(self) -> list[Segment]:
        """Lex the whole source and return its masked logical lines."""
        while self.i < self.n:
            ch = self.src[self.i]
            if ch == "\n":
                self._newline()
            elif self._top() == "dq":
                self._step_dq(ch)
            else:
                self._step_code(ch)
        self._flush(self.n)
        return self.segments


def lex(source: str) -> list[Segment]:
    """Split a script into masked logical lines."""
    return _Lexer(source).run()


def _declare_hits_bash4(text: str) -> bool:
    """True when a declare/local/typeset option word carries -A or -n (before -- / a name)."""
    for match in _DECLARE.finditer(text):
        rest = re.split(r"[;&|)]", text[match.end():], maxsplit=1)[0]
        for word in rest.split():
            if word == "--" or not _OPTION_WORD.fullmatch(word):
                break
            if word[0] == "-" and set(word) & {"A", "n"}:
                return True
    return False


def segment_problems(text: str) -> list[str]:
    """Rule messages violated by one masked logical line."""
    found = [message for pattern, message in RULES if pattern.search(text)]
    if _declare_hits_bash4(text):
        found.append(DECLARE_MESSAGE)
    return found


def scan_script(source: str, added: set[int]) -> list[tuple[int, str]]:
    """Return ``(first added line, message)`` for each violation on a logical line touched by ``added``."""
    found: list[tuple[int, str]] = []
    for seg in lex(source):
        touched = next((n for n in range(seg.first, seg.last + 1) if n in added), None)
        if touched is None or PRAGMA in seg.raw:
            continue
        found.extend((touched, message) for message in segment_problems(seg.text))
    return found


def line_problems(line: str) -> list[str]:
    """Rule messages a script fragment (one or more lines, all treated as added) violates."""
    every_line = set(range(1, line.count("\n") + 2))
    return [message for _, message in scan_script(line, every_line)]


def is_shell_path(path: str, head: bytes) -> bool:
    """True for shell scripts by extension, hook location, or shebang."""
    rel = path.replace("\\", "/")
    if rel.endswith((".sh", ".bash")) or rel.startswith(".githooks/"):
        return True
    return bool(_SHEBANG.match(head[:HEAD_BYTES]))


# --- git plumbing ---------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """One raw diff entry: destination path, source path (renames), mode and blob id."""

    path: bytes
    source: bytes | None
    mode: str
    oid: str


def _git(repo: Path, *args: str) -> bytes:
    """Run git in ``repo``; raise RuntimeError (fail closed) on any non-zero exit."""
    done = subprocess.run(
        ["git", "-C", str(repo), "--literal-pathspecs", *args],
        check=False, capture_output=True,
    )
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip() or f"exit status {done.returncode}"
        raise RuntimeError(f"git {args[0]} failed: {detail}")
    return done.stdout


def parse_raw(raw: bytes) -> list[Change]:
    """Parse ``git diff --raw -z`` output into changes (paths are never quoted)."""
    tokens = raw.split(b"\0")
    changes: list[Change] = []
    i = 0
    while i < len(tokens) and tokens[i]:
        meta = tokens[i].lstrip(b":").decode("ascii", "replace").split(" ")
        if len(meta) < 5:
            raise RuntimeError(f"unparseable raw diff entry: {tokens[i]!r}")
        status = meta[4]
        if status[:1] in ("R", "C"):
            source, path = tokens[i + 1], tokens[i + 2]
            i += 3
            changes.append(Change(path, source if status[0] == "R" else None, meta[1], meta[3]))
        else:
            changes.append(Change(tokens[i + 1], None, meta[1], meta[3]))
            i += 2
    return changes


def added_line_numbers(diff: str) -> set[int]:
    """New-side line numbers from ``-U0`` hunk headers only; hunk bodies are skipped by count."""
    added: set[int] = set()
    old_left = new_left = 0
    for raw in diff.split("\n"):
        if old_left > 0 or new_left > 0:
            if raw.startswith("\\"):
                continue
            if raw.startswith("-"):
                old_left -= 1
            elif raw.startswith("+"):
                new_left -= 1
            else:
                old_left, new_left = old_left - 1, new_left - 1
            continue
        match = _HUNK.match(raw)
        if not match:
            continue
        old_left = int(match.group(1)) if match.group(1) is not None else 1
        start = int(match.group(2))
        new_left = int(match.group(3)) if match.group(3) is not None else 1
        added.update(range(start, start + new_left))
    return added


def _changes(repo: Path, diff_args: list[str]) -> list[Change]:
    """Return the raw diff entries (``--diff-filter=ACMRT``, renames detected) for ``diff_args``."""
    raw = _git(repo, "diff", "--raw", "-z", "-M", "--no-abbrev", "--diff-filter=ACMRT",
               "--no-ext-diff", "--no-textconv", *diff_args)
    return parse_raw(raw)


def _added_lines(repo: Path, diff_args: list[str], change: Change) -> set[int]:
    """Return the new-side added line numbers of one change (renames diff against source)."""
    paths = [os.fsdecode(change.path)]
    if change.source is not None:
        paths.append(os.fsdecode(change.source))
    diff = _git(repo, "diff", "-U0", "--text", "--no-color", "--no-ext-diff", "--no-textconv",
                "--inter-hunk-context=0", "--src-prefix=a/", "--dst-prefix=b/", "-M",
                *diff_args, "--", *paths)
    return added_line_numbers(diff.decode("latin-1"))


def check(repo: Path, diff_args: list[str]) -> list[str]:
    """Return ``path:line: message`` for every bash-4 construct on a touched logical line."""
    findings: list[str] = []
    for change in _changes(repo, diff_args):
        if change.mode not in SCANNED_MODES:
            continue
        blob = _git(repo, "cat-file", "blob", change.oid)
        path = os.fsdecode(change.path)
        if not is_shell_path(path, blob[:HEAD_BYTES]):
            continue
        added = _added_lines(repo, diff_args, change)
        if not added:
            continue
        for number, message in scan_script(blob.decode("utf-8", "replace"), added):
            findings.append(f"{path}:{number}: {message}")
    return findings


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: scan ``--staged`` or ``--range``; return 1 on findings or git failure."""
    parser = argparse.ArgumentParser(description="Refuse bash-4-only constructs on added shell lines")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="lines added in the index (commit time)")
    mode.add_argument("--range", nargs=2, metavar=("BASE", "HEAD"), help="lines added between two commits (CI)")
    parser.add_argument("--repo", default=".", help="repository root (default: current directory)")
    args = parser.parse_args(argv)
    repo = Path(args.repo)
    try:
        if args.staged:
            findings = check(repo, ["--cached"])
        else:
            base, head = args.range
            findings = check(repo, [f"{base}...{head}"])
    except (RuntimeError, OSError) as exc:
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
