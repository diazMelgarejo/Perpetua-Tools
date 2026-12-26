"""Tests for the shared Git pathname contract in scripts/review/repo_hygiene.py.

Contract: status is read as ``--porcelain=v1 -z`` bytes, patch headers are decoded from Git's
quoted spelling only outside hunks, and exemptions plus the run's single redactor see the complete
decoded path. Fixtures use only the synthetic markers ``zzsample`` and ``zzmachinestem``.
The real entry point and the invalid-workspace cases are in test_repo_hygiene_paths_cli.py.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
from repo_hygiene_paths_lib import (  # noqa: F401  (git_env and hygiene are fixtures)
    _ADDR_LINE,
    _LOOPBACK,
    _commit_all,
    _git,
    _index_only,
    _registry,
    _repo,
    _seeded_redactor,
    _status_text,
    _write,
    git_env,
    hygiene,
)


# --- C-style unquoting ---------------------------------------------------------------------


def test_decode_git_path_decodes_escapes_and_octal(hygiene: ModuleType) -> None:
    """Quoted spellings decode to the original bytes; unquoted text passes through."""
    assert hygiene.decode_git_path(r'"caf\303\251"') == "café"
    assert hygiene.decode_git_path(r'"a\tb\nc\\d\"e"') == 'a\tb\nc\\d"e'
    assert hygiene.decode_git_path(r'"\a\b\v\f\r"') == "\a\b\v\f\r"
    assert hygiene.decode_git_path("plain name.txt") == "plain name.txt"
    assert hygiene.decode_git_path(r'"\377"') == b"\xff".decode("utf-8", "surrogateescape")


def test_non_utf8_names_decode_without_relying_on_the_filesystem_handler(
    hygiene: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows' ``os.fsdecode`` rejects non-UTF-8 bytes; the path contract must not depend on it."""
    monkeypatch.setattr(os, "fsdecode", lambda raw: raw.decode("utf-8", "surrogatepass"))
    name = b"a\xff".decode("utf-8", "surrogateescape")

    assert hygiene.decode_git_path(r'"a\377"') == name
    assert hygiene.parse_status_z(b"R  a\xff\0a\xff\0") == [hygiene.StatusRecord("R ", name, name)]


def test_unopenable_non_utf8_name_is_reported_not_skipped(
    hygiene: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the filesystem cannot express the byte, the name is an error, escaped for printing."""
    monkeypatch.setattr(hygiene.sys, "getfilesystemencodeerrors", lambda: "surrogatepass")
    name = b"a\xff".decode("utf-8", "surrogateescape")

    errors = hygiene.check_unscannable_names(["plain", name])

    assert len(errors) == 1
    assert errors[0].endswith(r"a\xff")


@pytest.mark.parametrize("bad", ['"unterminated', r'"bad\q"', r'"\40"', '"x"y"', r'"tail\\', r'"\400"'])
def test_decode_git_path_rejects_malformed(hygiene: ModuleType, bad: str) -> None:
    """A malformed quoted spelling raises instead of guessing (fail closed)."""
    with pytest.raises(ValueError):
        hygiene.decode_git_path(bad)


# --- status (-z) ---------------------------------------------------------------------------


def test_parse_status_z_consumes_rename_fields_in_git_order(hygiene: ModuleType) -> None:
    """``R``/``C`` records carry a second NUL field; other records do not."""
    data = b"## main\0R  new name\0old -> name\0?? a -> b.txt\0 M plain\0C  copy\0src\0"
    records = hygiene.parse_status_z(data)
    assert records[0] == hygiene.StatusRecord("##", "main", None)
    assert [(r.xy, r.path, r.orig) for r in records] == [
        ("##", "main", None),
        ("R ", "new name", "old -> name"),
        ("??", "a -> b.txt", None),
        (" M", "plain", None),
        ("C ", "copy", "src"),
    ]


@pytest.mark.parametrize("bad", [b"R  only-new\0", b"X\0", b"?? \0", b"?? no-terminator"])
def test_parse_status_z_rejects_malformed(hygiene: ModuleType, bad: bytes) -> None:
    """A truncated or malformed record raises (fail closed)."""
    with pytest.raises(ValueError):
        hygiene.parse_status_z(bad)


@pytest.mark.parametrize("sensitive", ["old", "new"])
def test_status_rename_withholds_either_endpoint(
    hygiene: ModuleType,
    git_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sensitive: str,
) -> None:
    """A sensitive old name or a sensitive new name is withheld; the other stays visible."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    repo = _repo(tmp_path)
    old, new = ("zzsample-old.txt", "plain-new.txt") if sensitive == "old" else (
        "plain-old.txt",
        "zzsample-new.txt",
    )
    _write(repo, old)
    _commit_all(repo)
    _git(repo, "mv", old, new)

    out = _status_text(hygiene, repo)

    assert "zzsample" not in out
    assert "<withheld-path-1>" in out
    assert "plain-" in out
    assert " -> " in out


def test_status_ordinary_arrow_in_filename_is_not_split(
    hygiene: ModuleType,
    git_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A registered value containing ``->`` is withheld whole; a plain arrow name stays intact."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample -> tail\n")
    repo = _repo(tmp_path)
    _index_only(repo, "zzsample -> tail.txt")
    _index_only(repo, "left -> right.txt")

    out = _status_text(hygiene, repo)

    assert "zzsample" not in out
    assert "tail" not in out
    assert "<withheld-path-1>" in out
    assert "AD left -> right.txt" in out


def test_status_quoted_unicode_is_decoded_before_matching(
    hygiene: ModuleType,
    git_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With core.quotePath=true a registered non-ASCII name is withheld, not shown as octal."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsamplé\n")
    repo = _repo(tmp_path)
    _write(repo, "zzsamplé.txt")
    _write(repo, "café.txt")

    out = _status_text(hygiene, repo)

    assert "zzsampl" not in out
    assert "\\303\\251" not in out
    assert "<withheld-path-1>" in out
    assert "?? café.txt" in out


def test_status_uses_the_callers_redactor(
    hygiene: ModuleType,
    git_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Status renders through the redactor it is given, so labels continue that run's numbering."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    repo = _repo(tmp_path)
    _write(repo, "zzsample-new.txt")
    _write(repo, "plain.txt")

    out = _status_text(hygiene, repo, redactor=_seeded_redactor(hygiene, repo))

    assert "<withheld-path-2>" in out
    assert "<withheld-path-1>" not in out
    assert "?? plain.txt" in out


def test_status_failure_is_not_clean(
    hygiene: ModuleType, git_env: dict[str, str], tmp_path: Path
) -> None:
    """report_status raises on a git failure instead of returning a clean-looking line."""
    with pytest.raises(RuntimeError, match="git status failed"):
        hygiene.report_status(tmp_path / "not-a-repo")


# --- patch headers -------------------------------------------------------------------------


def test_diff_header_parser_decodes_quoted_paths_and_dev_null(hygiene: ModuleType) -> None:
    """``+++`` headers decode quoting, drop prefixes after decoding and honour /dev/null."""
    diff = (
        'diff --git "a/caf\\303\\251 -> x.md" "b/caf\\303\\251 -> x.md"\n'
        "--- /dev/null\n"
        '+++ "b/caf\\303\\251 -> x.md"\t\n'
        "@@ -0,0 +1,2 @@\n"
        "+one\n"
        "+two\n"
        "diff --git a/gone.md b/gone.md\n"
        "--- a/gone.md\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-bye\n"
    )
    assert list(hygiene._iter_staged_added_lines(diff)) == [
        ("café -> x.md", 1, "one"),
        ("café -> x.md", 2, "two"),
    ]


def test_diff_header_strips_one_trailing_tab_and_prefix_after_decoding(hygiene: ModuleType) -> None:
    """An unquoted header with a padding tab loses the tab; a decoded name starting ``b/`` keeps it."""
    diff = (
        "diff --git a/dir/a b.md b/dir/a b.md\n"
        "+++ b/dir/a b.md\t\n"
        "@@ -0,0 +1 @@\n"
        "+one\n"
        'diff --git "a/b/b.md" "b/b/b.md"\n'
        '+++ "b/b/b.md"\n'
        "@@ -0,0 +1 @@\n"
        "+two\n"
    )
    assert list(hygiene._iter_staged_added_lines(diff)) == [
        ("dir/a b.md", 1, "one"),
        ("b/b.md", 1, "two"),
    ]


def test_diff_header_lookalikes_inside_a_hunk_are_content(hygiene: ModuleType) -> None:
    """Hunk lines starting ``+++``/``---`` are content and never replace the file path."""
    diff = (
        "diff --git a/real.md b/real.md\n"
        "--- a/real.md\n"
        "+++ b/real.md\n"
        "@@ -1,2 +1,2 @@\n"
        "--- removed\n"
        "+++ b/other.md\n"
        "+tail\n"
    )
    assert list(hygiene._iter_staged_added_lines(diff)) == [
        ("real.md", 1, "++ b/other.md"),
        ("real.md", 2, "tail"),
    ]


def test_diff_header_malformed_quote_raises(hygiene: ModuleType) -> None:
    """A malformed quoted header is an error, not a silently skipped file."""
    diff = 'diff --git a/x b/x\n--- a/x\n+++ "b/bad\\q"\n@@ -0,0 +1 @@\n+x\n'
    with pytest.raises(ValueError):
        list(hygiene._iter_staged_added_lines(diff))


def test_staged_scan_reports_unreadable_header_as_a_failure(
    hygiene: ModuleType, git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A header the parser cannot decode makes the scan report a failure, never a clean result."""
    repo = _repo(tmp_path)
    _write(repo, "dir/plain.md", _ADDR_LINE)
    _git(repo, "add", "-A")
    real = subprocess.run

    def bad_diff(cmd, *args, **kwargs):
        """Return a diff whose header has an unknown escape for any ``git diff`` call."""
        if "diff" in cmd:
            body = b'diff --git a/x b/x\n+++ "b/bad\\q"\n@@ -0,0 +1 @@\n+x\n'
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr=b"")
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(hygiene.subprocess, "run", bad_diff)

    errors = hygiene.scan_staged_prohibited_address_literals(repo)

    assert errors
    assert all("prohibited private-range scan failed" in error for error in errors)


def test_staged_scan_hunk_line_beginning_plus_plus_plus_is_scanned(
    hygiene: ModuleType, git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An added line whose text starts ``++`` is scanned as content, attributed to its file."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    repo = _repo(tmp_path)
    _write(repo, "dir/plain.md", f"ok\n++ {_LOOPBACK}\n")
    _git(repo, "add", "-A")

    errors = hygiene.scan_staged_prohibited_address_literals(repo)

    assert any("dir/plain.md:2" in error for error in errors), errors


def test_staged_scan_keeps_real_path_line_and_honours_unicode_exemption(
    hygiene: ModuleType, git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Visible paths keep ``path:line`` (decoded); an exempt decoded path is skipped."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    repo = _repo(tmp_path)
    _write(repo, "dir/plain é.md", _ADDR_LINE)
    _write(repo, "dir/exempt é.md", _ADDR_LINE)
    _git(repo, "add", "-A")
    # The scan lives in repo_hygiene_core; repo_hygiene only re-exports its names.
    monkeypatch.setattr(
        hygiene._core, "_PROHIBITED_ADDRESS_SCAN_EXCEPTIONS", frozenset({"dir/exempt é.md"})
    )

    errors = hygiene.scan_staged_prohibited_address_literals(repo)

    joined = "\n".join(errors)
    assert "dir/plain é.md:1" in joined
    assert "exempt" not in joined


def test_staged_scan_withholds_quoted_unicode_registered_path(
    hygiene: ModuleType, git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registered non-ASCII staged name is withheld, never printed as its octal spelling."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsamplé\n")
    repo = _repo(tmp_path)
    _write(repo, "zzsamplé.md", _ADDR_LINE)
    _git(repo, "add", "-A")

    errors = hygiene.scan_staged_prohibited_address_literals(repo)

    joined = "\n".join(errors)
    assert errors
    assert "zzsampl" not in joined
    assert "\\303\\251" not in joined
    assert "<withheld-path-1>" in joined


def test_staged_scan_uses_the_callers_redactor(
    hygiene: ModuleType, git_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The address scan renders through the run's redactor, continuing its label numbering."""
    _registry(tmp_path, monkeypatch, "forbidden_attribution=zzsample\n")
    repo = _repo(tmp_path)
    _write(repo, "zzsample-new.md", _ADDR_LINE)
    _write(repo, "dir/plain.md", _ADDR_LINE)
    _git(repo, "add", "-A")

    errors = hygiene.scan_staged_prohibited_address_literals(
        repo, redactor=_seeded_redactor(hygiene, repo)
    )

    joined = "\n".join(errors)
    assert "<withheld-path-2>:1" in joined
    assert "<withheld-path-1>" not in joined
    assert "dir/plain.md:1" in joined
