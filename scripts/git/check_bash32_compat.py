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
   ``BASE...HEAD``; ``--staged --base REV`` compares the index with REV instead of HEAD).
   Only regular files (mode 100644/100755) are scanned; symlinks and gitlinks are skipped.
   The file is read whole with ``git cat-file blob``.
2. Added line numbers come from the ``@@`` hunk headers of ``git diff -U0 --text`` run on
   the resolved preimage and postimage blob ids of that one entry, so a rename is judged
   against its own source and never borrows hunks from another path. An addition has no
   preimage: every line is added. A file Git would call binary is still scanned.
3. A small lexer masks single-quoted and ``$'..'`` strings, comments and quoted-delimiter
   heredoc bodies; double quotes keep only expansions. An unquoted heredoc body keeps only
   its executable parts (``${..}``, ``$(..)`` and backtick substitutions, also across
   lines), which are lexed like any other code at their physical lines; where such a
   substitution ends is decided by this same lexer (quotes, comments, nesting and
   ``case`` patterns), never by a second scanner. Command positions
   are line start, ``; & | ( {``, ``$(``, backtick and the words
   ``if elif while until then do else ! time``. ``<<<`` is one here-string operator. The
   ``bash32: ok`` pragma counts only inside a comment the lexer recognised. Command position and
case state are tracked incrementally as the lexer emits text (never by rescanning the line).
Each logical line also keeps a decoded "static" view: quoted literals are kept (quote marks
removed) so ``shopt -s 'globstar'`` is seen, while every syntax rule still reads the masked
view; a dynamic argument (``$x``, ``$(..)``, backticks) is unknown, never evaluated. ``$'..'``
literals are decoded for that view (single-character, octal, ``\\x``, ``\\u`` and ``\\U`` escapes;
a NUL ends the literal), never evaluated; in double quotes backslash-newline is removed.

Every git call checks its exit status and fails closed (exit 1, message on stderr).

Shell scripts: ``*.sh``/``*.bash``, anything under ``.githooks/``, or a file whose
first line is a ``bash``/``sh`` shebang. A logical line that must stay bash-4 (Linux-only
tooling) carries ``# bash32: ok (<reason>)``.

Case patterns: a ``case`` word at a command position opens a frame that ends at ``esac``;
inside it a ``)`` is a pattern terminator, not the end of an enclosing ``$(..)``. ``esac`` right
after ``in`` (an empty case) closes the frame too. Grammar the
lexer does not model (``case``/``esac`` used as a pattern or argument at a command position,
aliases, ``eval``) must be waived with ``# bash32: ok (<reason>)``, not guessed at.

Out of static scope (covered by running scripts under native /bin/bash 3.2 in tests):
an empty array expanded as ``"${a[@]}"`` under ``set -u`` is "unbound" in bash 3.2 (write
``${a[@]+"${a[@]}"}`` or guard with ``if ((${#a[@]})); then``); several heredocs on one
line; arithmetic and array-subscript contexts; ``eval``; sourcing generated files; and
indirect ``declare``.

CLI::

    check_bash32_compat.py --staged             # pre-commit: index against HEAD
    check_bash32_compat.py --staged --base REV  # commit-clean.sh: index against REV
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
    (re.compile(CMD + r"wait\s+-n\b"), "wait -n is bash 4.3"),
    (re.compile(r";;?&"), "case fallthrough ;& and ;;& are bash 4"),
    (re.compile(CMD + r"coproc(?![\w-])"), "coproc is bash 4"),
)
SHOPT_MESSAGE = "globstar/lastpipe are bash 4"
_SHOPT_BASH4 = frozenset({"globstar", "lastpipe"})
_SHOPT = re.compile(CMD + r"shopt(?![\w-])")
_KEYWORDS = frozenset({"if", "elif", "while", "until", "then", "do", "else", "time", "!"})
_BOUNDARY_CHARS = frozenset(";&|()`")
# Static-view markers: literal text from quotes is escaped so it can never act as syntax.
_QUOTED = "\x01"  # starts a word part that came from quotes (stripped when decoding)
_OPAQUE = "\x02"  # a quoted character that is not a plain name character
_WORD_SAFE = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
DECLARE_MESSAGE = "associative arrays (-A) and namerefs (-n) are bash 4"
_DECLARE = re.compile(CMD + r"(?:declare|local|typeset)(?![\w-])")
_ANSI_SIMPLE = dict(zip("abeEfnrtv\\'\"?", "\a\b\x1b\x1b\f\n\r\t\v\\'\"?"))
_ANSI_ESCAPE = re.compile(
    r"\\(?:([abeEfnrtv\\'\"?])|([0-7]{1,3})|x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8}))"
)
_OPTION_WORD = re.compile(r"[-+][A-Za-z]+")
_SHEBANG = re.compile(rb"^#![^\n]*\b(?:ba)?sh\b")
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DELIMITER_END = " \t\n;&|<>()"


@dataclass(frozen=True)
class Segment:
    """One logical line: masked text, raw text, and its first/last physical line (1-based)."""

    text: str
    raw: str
    first: int
    last: int
    pragma: bool = False
    static: str = ""  # decoded view for static-word rules; "" means same as ``text``


def _escape(literal: str) -> str:
    """Quoted text for the static view: name characters stay, everything else becomes opaque."""
    return "".join(ch if ch in _WORD_SAFE else _OPAQUE for ch in literal)


def _ansi_escape(match: re.Match[str]) -> str:
    """Replacement text for one ANSI-C escape; a value that is not a code point stays as written."""
    simple, octal, *hexes = match.groups()
    if simple:
        return _ANSI_SIMPLE[simple]
    code = int(octal, 8) & 0xFF if octal else int(next(h for h in hexes if h), 16)
    return chr(code) if code <= 0x10FFFF else match.group(0)


def _decode_ansi_c(literal: str) -> str:
    """Decode the escapes of a ``$'..'`` literal as bash does, by table and regex only (no eval).

    An unknown escape, or an escape with no digits, is kept as written; a NUL ends the literal.
    """
    return _ANSI_ESCAPE.sub(_ansi_escape, literal).split("\0", 1)[0]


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
        self.sout: list[str] = []  # static view, emitted in step with ``out``
        self.cmd = True  # a command word may start at the next word boundary
        self.word = ""  # the word being built since the last blank or boundary character
        self.after_in = False  # only blanks since the ``in`` of a case: ``esac`` may follow
        # per open case frame: 3 = ``case`` word not ended, 2 = selector not yet ended,
        # 1 = ``in`` keyword awaited, 0 = ``in`` seen
        self.case_wait: list[int] = []
        self.seg_start = 0
        self.seg_first = 1
        self.segments: list[Segment] = []
        self.pending: list[tuple[str, bool, bool]] = []  # (delimiter, quoted, strip tabs)
        self.pragma = False  # the current logical line has a real ``# bash32: ok`` comment
        self.stop_when_empty = False  # scan mode: stop as soon as the opening construct closes

    # -- helpers -------------------------------------------------------------------
    def _top(self) -> str:
        """Return the innermost open construct (``base`` outside any quoting or expansion)."""
        return self.stack[-1] if self.stack else "base"

    def _emit(self, text: str, static: str | None = None, escaped: bool = False) -> None:
        """Append masked ``text`` (and its static view) and advance the command-position state.

        ``escaped`` marks a masked backslash escape: the blank in ``text`` is only the rule
        view, so for word tracking it is a word constituent, never a word boundary.
        """
        self.out.append(text)
        self.sout.append(text if static is None else static)
        if escaped:
            self.word += "\\"
            self.after_in = False
            return
        for ch in text:
            if ch.isspace():
                self._end_word()
            elif ch in _BOUNDARY_CHARS:
                if ch in ")`" and self._top() == "case" and self.case_wait and self.case_wait[-1] == 2:
                    # The expansion contributes to the selector. A literal suffix may still
                    # follow, so only _end_word may advance to the keyword after it.
                    self.word, self.cmd, self.after_in = _OPAQUE, False, False
                else:
                    self.word, self.cmd, self.after_in = "", True, False
            else:
                self.word += ch
                self.after_in = False

    def _end_word(self) -> None:
        """A blank ended ``self.word``: update command position and the case ``in`` state."""
        word, self.word = self.word, ""
        if not word:
            return
        if self._top() == "case" and self.case_wait and self.case_wait[-1]:
            state = self.case_wait[-1]
            if state == 1 and word == "in":
                self.case_wait[-1] = 0
                self.after_in = True
            elif state > 1:  # the ``case`` word itself, then the selector (which may be ``in``)
                self.case_wait[-1] = state - 1
        if word.endswith("{") and not word.endswith("${"):
            self.cmd = True
        elif not (self.cmd and word in _KEYWORDS):
            self.cmd = False

    def _flush(self, end: int) -> None:
        """End the current logical line at ``end``; keep it only if its masked text is not blank."""
        self._end_word()  # a selector or ``in`` right before the newline still counts
        text = "".join(self.out)
        if text.strip():
            static = "".join(self.sout)
            self.segments.append(
                Segment(text, self.src[self.seg_start:end], self.seg_first, self.line, self.pragma,
                        "" if static == text else static)
            )
        self.out, self.sout = [], []
        self.cmd, self.word, self.after_in = True, "", False
        self.pragma = False

    def _restart(self) -> None:
        """Begin a new logical line at the cursor."""
        self.seg_start = self.i
        self.seg_first = self.line

    def _skip_quoted(self, close_at: int, literal: str) -> None:
        """Mask src[i:close_at+1] (a quoted string), keep its decoded ``literal`` and the line count."""
        self.line += self.src.count("\n", self.i, close_at + 1)
        self._emit("' '", _QUOTED + _escape(literal))
        self.i = close_at + 1

    # -- constructs ----------------------------------------------------------------
    def _single_quote(self) -> None:
        """Mask a single-quoted string; an unterminated one runs to the end of the source."""
        close = self.src.find("'", self.i + 1)
        close = self.n - 1 if close < 0 else close
        self._skip_quoted(close, self.src[self.i + 1:close])

    def _ansi_quote(self) -> None:
        """Mask a ``$'..'`` string, honouring backslash escapes."""
        j = self.i + 2
        while j < self.n and self.src[j] != "'":
            j += 2 if self.src[j] == "\\" else 1
        close = min(j, self.n - 1)
        self._skip_quoted(close, _decode_ansi_c(self.src[self.i + 2:close]))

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
        self._emit("<<")
        self.i = j
        return True

    def _heredoc_bodies(self, *, collect: bool = True) -> None:
        """Consume pending heredoc bodies that start at the current line.

        When ``collect`` is False (boundary scan inside ``end_of_expansion``), still walk each
        body through its delimiter but skip ``_body_segments``. The final ``lexer.run()`` pass
        collects segments so nested-heredoc violations remain reported without exponential work.
        """
        for delimiter, quoted, strip in self.pending:
            first, lines = self.line, []
            while self.i < self.n:
                eol = self.src.find("\n", self.i)
                end = self.n if eol < 0 else eol
                body = self.src[self.i:end]
                check = body.rstrip("\r")
                if strip:
                    check = check.lstrip("\t")
                self.i, self.line = (self.n if eol < 0 else eol + 1), self.line + 1
                if check == delimiter:
                    break
                lines.append(body)
            if collect and not quoted and lines:
                self.segments.extend(_body_segments("\n".join(lines), first))
        self.pending = []

    def _newline(self) -> None:
        """Handle a newline: continue inside ``"``/``${``, else end the line and read heredocs."""
        if self._top() in ("dq", "param"):
            self._emit(" ", _OPAQUE)
            self.line += 1
            self.i += 1
            return
        self._flush(self.i)
        self.line += 1
        self.i += 1
        if self.pending:
            self._heredoc_bodies(collect=not self.stop_when_empty)
        self._restart()

    def _open_expansion(self) -> bool:
        """Handle ``$(``, ``$((``, ``${`` and backtick; True when consumed."""
        src, i = self.src, self.i
        if src.startswith("$((", i):
            self.stack.append("arith")
            self._emit("$((")
            self.i += 3
        elif src.startswith("$(", i):
            self.stack.append("sub")
            self._emit("$(")
            self.i += 2
        elif src.startswith("${", i):
            self.stack.append("param")
            self._emit("${")
            self.i += 2
        elif src[i] == "`":
            if self._top() == "bt":
                self.stack.pop()
            else:
                self.stack.append("bt")
            self._emit("`")
            self.i += 1
        else:
            return False
        return True

    def _step_dq(self, ch: str) -> None:
        """Advance one character inside double quotes, keeping only expansions."""
        if ch == '"':
            self.stack.pop()
            self._emit('"', "")
            self.i += 1
        elif ch == "\\":
            joined = self.src[self.i + 1:self.i + 2] == "\n"
            self.line += joined
            if not joined:  # backslash-newline is removed inside double quotes: emit nothing
                self._emit(" ", _OPAQUE)
            self.i += 2
        elif ch in "$`" and self._open_expansion():
            return
        else:
            self._emit(" ", ch if ch in _WORD_SAFE else _OPAQUE)
            self.i += 1

    def _step_code(self, ch: str) -> None:
        """Advance one code character: quotes, comments, heredocs, expansions, brackets."""
        src, top = self.src, self._top()
        if ch == "\\":
            joined = src[self.i + 1:self.i + 2] == "\n"
            self.line += joined
            if not joined:  # backslash-newline joins words: emit nothing
                self._emit(" ", _OPAQUE, escaped=True)
            self.i += 2
        elif ch == "'":
            self._single_quote()
        elif ch == "$" and src.startswith("$'", self.i):
            self._ansi_quote()
        elif ch == '"':
            self.stack.append("dq")
            self._emit('"', _QUOTED)
            self.i += 1
        elif ch in "$`" and self._open_expansion():
            return
        elif ch == "#" and top != "param" and (self.i == 0 or src[self.i - 1] in " \t\r\n;&|("):
            end = src.find("\n", self.i)
            end = self.n if end < 0 else end
            self.pragma = self.pragma or PRAGMA in src[self.i:end]
            self.i = end
        elif ch == "<" and src.startswith("<<<", self.i):  # here-string: one operator
            self._emit("<<<")
            self.i += 3
        elif ch == "<" and src.startswith("<<", self.i) \
                and top in ("base", "sub", "paren", "bt", "case") and self._heredoc_start():
            return
        elif ch in "ce" and top in ("base", "sub", "paren", "bt", "case") and self._case_word(ch):
            return
        elif ch == "(" and top != "param":
            self._open_paren()
        elif ch == ")" and top != "param":
            self._close_paren(top)
        elif ch == "}" and top == "param":
            self.stack.pop()
            self._emit("}")
            self.i += 1
        else:
            self._emit(ch)
            self.i += 1

    def _case_word(self, ch: str) -> bool:
        """Open a ``case`` frame at ``case`` and close it at ``esac`` (command position only)."""
        word = "case" if ch == "c" else "esac"
        end = self.i + len(word)
        if not self.src.startswith(word, self.i) or (end < self.n and self.src[end] not in " \t\n;&|)"):
            return False
        if word == "case" and (end >= self.n or self.src[end] not in " \t\n"):
            return False
        if self.word or not (self.cmd or (word == "esac" and self.after_in)):
            return False
        if word == "case":
            self._emit(word)  # before the frame opens, so ``case`` is not mistaken for the selector
            self.stack.append("case")
            self.case_wait.append(3)
        else:
            if self._top() == "case":
                self.stack.pop()
                self.case_wait.pop()
            self._emit(word)
        self.i = end
        return True

    def _open_paren(self) -> None:
        """Open a ``((`` arithmetic or ``(`` subshell/group context."""
        if self.src.startswith("((", self.i):
            self.stack.append("arith")
            self._emit("((")
            self.i += 2
        else:
            self.stack.append("paren")
            self._emit("(")
            self.i += 1

    def _close_paren(self, top: str) -> None:
        """Close ``))``, ``)`` or a case-pattern terminator according to the enclosing context."""
        if top == "arith" and self.src.startswith("))", self.i):
            self.stack.pop()
            self._emit("))")
            self.i += 2
            return
        if top in ("sub", "paren"):
            self.stack.pop()
            self._emit(")")
        else:  # case-pattern terminator at the base level: a command may follow
            self._emit(";" if top in ("base", "case") else ")")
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
            if self.stop_when_empty and not self.stack:
                break
        self._flush(self.n)
        return self.segments

    def end_of_expansion(self, kind: str, body_start: int) -> int:
        """Index just past the ``kind`` (``sub`` or ``param``) expansion whose body starts at ``body_start``.

        Runs the ordinary lexer from there with that one construct open, so quotes, comments,
        nesting and case patterns decide where it ends; an unterminated one ends at the source end.
        """
        self.i, self.stack, self.stop_when_empty = body_start, [kind], True
        self.case_wait = []
        self.run()
        return self.i


def _mask_heredoc_body(body: str) -> str:
    """Blank the plain text of an unquoted heredoc body; keep ``${..}``, ``$(..)`` and backticks.

    Newlines stay, so the result lexes at the body's physical line numbers.
    """
    out: list[str] = []
    j, n = 0, len(body)
    while j < n:
        ch = body[j]
        if ch == "\\":
            out.append(" \n" if body[j + 1:j + 2] == "\n" else " ")
            j += 2
            continue
        if body.startswith("$(", j):
            end = _Lexer(body).end_of_expansion("sub", j + 2)
        elif body.startswith("${", j):
            end = _Lexer(body).end_of_expansion("param", j + 2)
        elif ch == "`":
            end = j + 1
            while end < n and body[end] != "`":
                end += 2 if body[end] == "\\" else 1
            end = min(end + 1, n)
        else:
            out.append(ch if ch == "\n" else " ")
            j += 1
            continue
        out.append(body[j:end])
        j = end
    return "".join(out)


def _body_segments(body: str, first_line: int) -> list[Segment]:
    """Lex the executable parts of an unquoted heredoc body that starts at ``first_line``."""
    lexer = _Lexer(_mask_heredoc_body(body))
    lexer.line = lexer.seg_first = first_line
    return lexer.run()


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


def _shopt_words(rest: str) -> list[str]:
    """Static words of a ``shopt`` command's arguments, decoded; dynamic words are dropped.

    ``rest`` is the static view after ``shopt``. The command ends at a real boundary
    (``; & | )`` or newline; quoted punctuation is opaque in this view). Quote marks are
    removed, so ``'glob'star`` is ``globstar``. An argument containing ``$(..)``, ``${..}``,
    a backtick substitution or any other expansion is dynamic: it is skipped whole and never
    evaluated, and the words inside it are not arguments of ``shopt``.
    """
    words: list[str] = []
    cur: list[str] = []
    dynamic = False
    i, n = 0, len(rest)

    def end_word() -> None:
        """Finish the current word: keep it when static, drop it when dynamic, then reset."""
        nonlocal dynamic
        if cur and not dynamic:
            words.append("".join(cur).replace(_QUOTED, ""))
        cur.clear()
        dynamic = False

    while i < n:
        ch = rest[i]
        if ch == "$" and rest[i + 1:i + 2] in ("(", "{"):
            opener, closer = ("(", ")") if rest[i + 1] == "(" else ("{", "}")
            depth, i, dynamic = 1, i + 2, True
            while i < n and depth:
                depth += (rest[i] == opener) - (rest[i] == closer)
                i += 1
        elif ch == "`":
            close = rest.find("`", i + 1)
            i, dynamic = (n if close < 0 else close + 1), True
        elif ch == "$":
            dynamic, i = True, i + 1  # $x, $1, $@ ...: unknown value
        elif ch in ";&|)\n":
            break
        elif ch.isspace():
            end_word()
            i += 1
        else:
            cur.append(ch)
            i += 1
    end_word()
    return words


def _shopt_hits_bash4(static: str) -> bool:
    """True when a ``shopt`` command enables globstar/lastpipe.

    Works on the static view (quoted literals decoded, quoted punctuation opaque, so it is
    never a boundary). Flag words (``-s``, ``-qs``) must include ``s``; every other literal
    word before the boundary is an option name. Dynamic words never match.
    """
    for match in _SHOPT.finditer(static):
        words = _shopt_words(static[match.end():])
        enabling = any(w.startswith("-") and "s" in w[1:] for w in words)
        if enabling and any(w in _SHOPT_BASH4 for w in words):
            return True
    return False


def segment_problems(text: str, static: str = "") -> list[str]:
    """Rule messages violated by one masked logical line (``static`` is its decoded view)."""
    found = [message for pattern, message in RULES if pattern.search(text)]
    if _declare_hits_bash4(text):
        found.append(DECLARE_MESSAGE)
    if _shopt_hits_bash4(static or text):
        found.append(SHOPT_MESSAGE)
    return found


def scan_script(source: str, added: set[int]) -> list[tuple[int, str]]:
    """Return ``(first added line, message)`` for each violation on a logical line touched by ``added``."""
    found: list[tuple[int, str]] = []
    for seg in lex(source):
        touched = next((n for n in range(seg.first, seg.last + 1) if n in added), None)
        if touched is None or seg.pragma:
            continue
        found.extend((touched, message) for message in segment_problems(seg.text, seg.static))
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
    """One raw diff entry: paths, new mode and blob id, and the resolved preimage (old) side."""

    path: bytes
    source: bytes | None
    mode: str
    oid: str
    old_mode: str = "000000"
    old_oid: str = ""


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
            changes.append(Change(path, source if status[0] == "R" else None, meta[1], meta[3],
                                  meta[0], meta[2]))
        else:
            changes.append(Change(tokens[i + 1], None, meta[1], meta[3], meta[0], meta[2]))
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


def _line_count(blob: bytes) -> int:
    """Number of physical lines in ``blob`` (a final line without newline counts)."""
    return blob.count(b"\n") + (1 if blob and not blob.endswith(b"\n") else 0)


def _added_lines(repo: Path, change: Change, blob: bytes) -> set[int]:
    """New-side added line numbers of one change, from its own preimage and postimage blobs.

    An addition, or a replaced non-regular file (symlink), has no usable preimage: every
    line is new. Otherwise diff the two resolved blob ids, so no other path's hunks mix in.
    """
    if change.old_mode not in SCANNED_MODES or set(change.old_oid) <= {"0"}:
        return set(range(1, _line_count(blob) + 1))
    if change.old_oid == change.oid:
        return set()
    diff = _git(repo, "diff", "-U0", "--text", "--no-color", "--no-ext-diff", "--no-textconv",
                "--inter-hunk-context=0", change.old_oid, change.oid)
    return added_line_numbers(diff.decode("latin-1"))


def check(repo: Path, diff_args: list[str]) -> list[str]:
    """Return ``path:line: message`` for every bash-4 construct on a touched logical line."""
    findings: list[str] = []
    for change in _changes(repo, diff_args):
        if change.mode not in SCANNED_MODES:
            continue
        blob = _git(repo, "cat-file", "blob", change.oid)
        # Not os.fsdecode: on Windows it raises on a name that is not UTF-8.
        path = change.path.decode("utf-8", "surrogateescape")
        if not is_shell_path(path, blob[:HEAD_BYTES]):
            continue
        added = _added_lines(repo, change, blob)
        if not added:
            continue
        for number, message in scan_script(blob.decode("utf-8", "replace"), added):
            findings.append(f"{path}:{number}: {message}")
    return findings


def resolve_base(repo: Path, rev: str) -> str:
    """Resolve ``rev`` to a commit id for ``--base``; fail closed with a clear error."""
    try:
        out = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
    except RuntimeError as exc:
        raise RuntimeError(f"--base {rev!r} is not a commit in this repository ({exc})") from exc
    return out.decode("ascii", "replace").strip()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: scan ``--staged`` or ``--range``; return 1 on findings or git failure."""
    parser = argparse.ArgumentParser(description="Refuse bash-4-only constructs on added shell lines")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="lines added in the index (commit time)")
    mode.add_argument("--range", nargs=2, metavar=("BASE", "HEAD"), help="lines added between two commits (CI)")
    parser.add_argument("--base", metavar="REV", help="with --staged: compare the index with REV, not HEAD")
    parser.add_argument("--repo", default=".", help="repository root (default: current directory)")
    args = parser.parse_args(argv)
    if args.base is not None and not args.staged:
        parser.error("--base is only valid with --staged")
    repo = Path(args.repo)
    try:
        if args.staged:
            findings = check(repo, ["--cached"] + ([resolve_base(repo, args.base)] if args.base else []))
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
