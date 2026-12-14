"""Static-view decoding and lexer scaling for check_bash32_compat.py.

Split from tests/test_check_bash32_compat.py to keep each module within the
repository size limit; it reuses that module's fixtures and helpers.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_check_bash32_compat import (  # noqa: F401  (``repo`` is a shared fixture)
    HDR,
    _commit,
    _git_out,
    _run,
    _stage,
    mod,
    repo,
)

# Dynamic arguments are never evaluated: unknown, not a hit (no flagged option name).
DYNAMIC_SHOPT_ARGS = [
    'shopt -s "$x"',
    "shopt -s $x",
    'shopt -s "$(echo globstar)"',
    "shopt -s $(echo globstar)",
    "shopt -s `echo globstar`",
    'shopt -s "${x:-globstar}"',
    "shopt -s ${x:-globstar}",
    'shopt "$flag" globstar',
    "shopt -s 'glob;star'",
    "shopt -s \"globstar;\"",
    'shopt -s "glob\\\nstar"$x',
    "shopt -s $'glob\\x73tar'$x",
    "shopt -s $'glob\\x73tar'$(echo a)",
]


# Decoded ANSI-C literals: (source between ``$'`` and ``'``, expected decoded text).
ANSI_C_DECODING = [
    ("glob\\x73tar", "globstar"),
    ("\\x6c\\x61st", "last"),
    ("\\x4141", "A41"),  # at most two hex digits
    ("a\\163b", "asb"),
    ("\\1011", "A1"),  # at most three octal digits
    ("\\u73\\U00000070", "sp"),
    ("\\a\\b\\e\\E\\f\\n\\r\\t\\v", "\a\b\x1b\x1b\f\n\r\t\v"),
    ("\\\\\\'\\\"\\?", "\\'\"?"),
    ("a\\qb", "a\\qb"),  # an unknown escape keeps its backslash
    ("a\\xzz", "a\\xzz"),  # \x with no hex digit is not an escape
    ("a\\x00b", "a"),  # a NUL ends the literal
    ("a\\400b", "a"),  # octal wraps to a byte: 0x100 is NUL
    ("a\\U00110000b", "a\\U00110000b"),  # not a code point: kept as written
    ("tail\\", "tail\\"),  # a lone trailing backslash is literal
]


@pytest.mark.parametrize(("literal", "decoded"), ANSI_C_DECODING)
def test_ansi_c_literal_decoding(literal: str, decoded: str) -> None:
    """Supported ``$'..'`` escapes decode as bash does; nothing is evaluated."""
    assert mod._decode_ansi_c(literal) == decoded


def test_double_quoted_continuation_keeps_physical_line_numbers() -> None:
    """Removing backslash-newline inside ``"..."`` still counts the physical line."""
    src = 'echo "a\\\nb"\nmapfile -t r < f\nshopt -s "glob\\\nstar"\n'
    assert [n for n, _ in mod.scan_script(src, {3})] == [3]
    assert [n for n, _ in mod.scan_script(src, {4})] == [4]
    assert [n for n, _ in mod.scan_script(src, {5})] == [5]
    assert mod.scan_script(src, {1, 2}) == []


def _scanner_flags(body: str) -> bool:
    """True when the pure scanner flags *body* with every line treated as added."""
    return bool(mod.scan_script(body, set(range(1, body.count("\n") + 2))))


@pytest.mark.parametrize("arg", DYNAMIC_SHOPT_ARGS)
def test_dynamic_shopt_arguments_are_unknown_not_hits(arg: str) -> None:
    """A dynamic or non-literal argument is never evaluated and never reported."""
    assert not _scanner_flags(HDR + arg + "\n"), arg
    assert _scanner_flags(HDR + arg + "\nshopt -s globstar\n"), "control: a real hit still fires"


@pytest.mark.parametrize("arg", DYNAMIC_SHOPT_ARGS)
def test_dynamic_shopt_arguments_in_staged_and_range_modes(repo: Path, arg: str) -> None:
    """The same unknown arguments pass --staged and --range."""
    base = _git_out(repo, "rev-parse", "HEAD")
    _stage(repo, "t.sh", HDR + arg + "\n")
    assert _run(repo, "--staged").returncode == 0, arg
    head = _commit(repo, "dyn")
    assert _run(repo, "--range", base, head).returncode == 0, arg


def test_empty_case_does_not_misreport_heredoc_body_on_next_line() -> None:
    """After ``$(case x in esac)`` the heredoc body text stays data at its own line."""
    src = "cat <<EOF\n$(case x in esac)\nmapfile -t rows < f\nEOF\n"
    assert mod.scan_script(src, {1, 2, 3, 4}) == []


def test_pattern_terminating_paren_still_does_not_close_substitution() -> None:
    """A ``)`` that ends a real pattern is still not the end of the enclosing ``$(..)``."""
    src = "cat <<EOF\n$(case $x in a) mapfile -t r < f ;; esac)\nEOF\n"
    found = mod.scan_script(src, {2})
    assert found and found[0][0] == 2


def test_escaped_blank_stays_inside_case_selector_word() -> None:
    """``case a\\ in in esac``: the escaped blank belongs to the selector, so ``esac`` closes the case."""
    src = "cat <<EOF\n$(case a\\ in in esac)\nmapfile -t rows < f\nEOF\n"
    assert mod.scan_script(src, {1, 2, 3, 4}) == []


def test_real_top_level_mapfile_is_still_flagged_after_escaped_selector() -> None:
    """Positive control: a real ``mapfile`` command after an escaped-selector case is reported."""
    src = "x=$(case a\\ in in esac)\nmapfile -t rows < f\n"
    found = mod.scan_script(src, {1, 2})
    assert found and found[0][0] == 2


# --- round 5: bounded scaling (operation counts, never wall-clock) -----------------------


class _CountingPattern:
    """Stand-in for a compiled regex that adds every scanned string length to a counter."""

    def __init__(self, pattern: re.Pattern[str], counter: list[int]) -> None:
        """Wrap ``pattern``; every scanned string length is added to ``counter[0]``."""
        self._pattern, self._counter = pattern, counter

    def _count(self, text: str) -> None:
        """Add the length of ``text`` to the shared counter."""
        self._counter[0] += len(text)

    def search(self, text: str, *args: int) -> re.Match[str] | None:
        """Count ``text``, then delegate to ``pattern.search``."""
        self._count(text)
        return self._pattern.search(text, *args)

    def match(self, text: str, *args: int) -> re.Match[str] | None:
        """Count ``text``, then delegate to ``pattern.match``."""
        self._count(text)
        return self._pattern.match(text, *args)

    def fullmatch(self, text: str, *args: int) -> re.Match[str] | None:
        """Count ``text``, then delegate to ``pattern.fullmatch``."""
        self._count(text)
        return self._pattern.fullmatch(text, *args)

    def finditer(self, text: str, *args: int) -> Iterator[re.Match[str]]:
        """Count ``text``, then delegate to ``pattern.finditer``."""
        self._count(text)
        return self._pattern.finditer(text, *args)


def _scanned_characters(monkeypatch: pytest.MonkeyPatch, source: str) -> int:
    """Total characters the checker feeds to its module-level regexes while scanning *source*."""
    counter = [0]
    with monkeypatch.context() as patch:  # undone on exit, so a second call wraps the real regexes
        for name, value in list(vars(mod).items()):
            if isinstance(value, re.Pattern):
                patch.setattr(mod, name, _CountingPattern(value, counter))
        patch.setattr(mod, "RULES", tuple((_CountingPattern(p, counter), m) for p, m in mod.RULES))
        mod.scan_script(source, set(range(1, source.count("\n") + 2)))
    return counter[0]


@pytest.mark.parametrize("word", ["case", "esac", "in", "x"])
def test_command_position_is_tracked_incrementally(monkeypatch: pytest.MonkeyPatch, word: str) -> None:
    """Literal ``case``/``esac`` arguments: regex-scanned characters grow linearly, not quadratically.

    Quadruple the argument count; linear growth is about 4x, a per-word rescan of the whole
    accumulated prefix is about 16x. The bound sits between them.
    """
    small = _scanned_characters(monkeypatch, "printf '%s' " + (word + " ") * 1000 + "\n")
    large = _scanned_characters(monkeypatch, "printf '%s' " + (word + " ") * 4000 + "\n")
    assert small > 0
    assert large / small < 6, (small, large)


def test_nested_unquoted_heredocs_scale_polynomially(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lexer steps for nested heredoc substitutions at depth 12 vs 24 grow polynomially, not 2**d.

    Measured growth is about 1.9x the steps per doubling of depth (linear); the bound of 3x
    allows no worse than slightly super-linear growth, and the exponential regression would be
    thousands of times that. Counts lexer steps, not seconds.
    """
    steps = [0]
    real = mod._Lexer._step_code

    def counting(self: object, ch: str) -> None:
        """Count one lexer step, then run the real ``_step_code``."""
        steps[0] += 1
        real(self, ch)

    monkeypatch.setattr(mod._Lexer, "_step_code", counting)

    def nested(depth: int) -> str:
        """Build ``depth`` nested unquoted heredoc substitutions with one ``${v,,}`` inside."""
        parts = ["cat <<EOF\n"]
        parts += [f"$(cat <<EOF{i}\n" for i in range(depth)]
        parts.append("value ${v,,}\n")
        parts += [f"EOF{i}\n)\n" for i in range(depth - 1, -1, -1)]
        parts.append("EOF\n")
        return "".join(parts)

    mod.lex(nested(12))
    shallow, steps[0] = steps[0], 0
    mod.lex(nested(24))
    deep = steps[0]
    assert shallow > 0
    assert deep / shallow < 3, (shallow, deep)


def test_heredoc_findings_keep_physical_line_numbers_after_case() -> None:
    """The case-pattern fix keeps findings on the physical line inside the heredoc."""
    src = "cat <<EOF\nx\n$(case $x in\n a) mapfile -t r < f ;;\nesac)\nEOF\n"
    found = mod.scan_script(src, {4})
    assert found and found[0][0] == 4
    assert mod.scan_script(src, {2}) == []
