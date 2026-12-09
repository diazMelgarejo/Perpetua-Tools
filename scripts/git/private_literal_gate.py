#!/usr/bin/env python3
"""Canonical private-literal commit gate (stdlib only, Python >= 3.11).

The forbidden values (machine stem, account token, owner identity, local path
fragments) live only in a gitignored local registry, never in tracked files:

* ``OPENCLAW_VERBOTEN_LITERALS`` (a path) if set, otherwise
* ``.verboten-literals.local`` at the OpenClaw workspace root.

Registry grammar (one ``key=value`` per line):

* A full-line comment starts with ``#`` after optional whitespace.
* An unquoted value ends at the first ``#`` that is preceded by whitespace, so
  ``key=token # note`` stores ``token``. A ``#`` with no whitespace before it is
  part of the value (``zz#tail`` is kept whole).
* A double-quoted value ``key="..."`` is taken literally, with ``\"`` and ``\\``
  as the only escapes. It is the only way to store a value that contains `` #``.
  After the closing quote only whitespace, or whitespace then ``# note``, may follow.
* A quoted value that never closes (``key="abc``) or has other text after the
  closing quote (``key="abc"x``) is a registry syntax error: it is never stored. The
  error names the line number and the problem class only, never the value. A registry
  with a syntax error is unusable for required mode (``registry_problem``) and the CLI
  exits 1 even when the gate is not required.
* Empty values are ignored, quoted or not (``key=""`` is dropped like ``key=``). Inline comments stripped are counted (a number only)
  and shown by ``--status``; values are never printed.

Keys and matching:

* ``forbidden_attribution``: casefold substring, every scanned file.
* ``verboten_word``: case-insensitive whole word, every scanned file.
* ``private_phone``: digits in compact or grouped form, every scanned file.
* ``owner_gmail``, ``owner_name``: casefold substring, only when the caller
  opts in by passing ``identity_exempt_paths`` (the exempt file list is
  repo-specific, so it is not hard-coded here).
* ``local_path_fragment``, ``local_workspace_fragment``,
  ``verboten_path_fragment``: casefold substring, only under ``.agent/``, and
  not for ``PATH_FRAGMENT_EXEMPT_PATHS`` (the path redactor source, whose own
  patterns contain such fragments; every other key still applies there).

CLI::

    private_literal_gate.py --staged    # full staged blob of every staged path
    private_literal_gate.py --tracked   # worktree files from git ls-files (CI)
    private_literal_gate.py --status    # registry status only
    private_literal_gate.py --staged --identity-exempt-list FILE   # also check owner identity

``--identity-exempt-list FILE`` (with ``--staged`` or ``--tracked``) turns on the
owner-identity keys for every scanned path not listed in FILE. FILE is repo-relative,
one path per line; blank lines and ``#`` comments are ignored. With ``--staged`` it is
read from the index (so the frozen tree governs, honouring ``GIT_INDEX_FILE``); with
``--tracked`` it is read from the worktree. A missing FILE fails closed. Without the
option the identity keys are not checked. ``load_identity_exempt_list`` is the public
parser, reusable by repo hygiene.

The gate is REQUIRED (fail closed) only on explicit opt-in (see
``require_usable_registry``, also used by scripts/review/repo_hygiene.py):
``OPENCLAW_PRIVATE_LITERALS_REQUIRED=1`` or
``git config --global openclaw.privateLiteralsRequired true``. When required, a
missing, unreadable, empty, or incomplete registry exits 1. Hits always exit 1.
Output never contains a matched value.

Canonical rules: docs/wiki/08-git-hygiene-and-branching.md ("Private-literal commit
gate") and docs/v2/47-portable-memory-local-topology-invariant.md (orama-system);
operator runbook: docs/coordination/private-literal-gate.md (Perpetua-Tools).

This file is orama-system canonical and byte-identical in downstream repos
(see scripts/git/guard-sync-manifest.sh).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

VERBOTEN_LITERALS_FILE = ".verboten-literals.local"
REQUIRED_ENV = "OPENCLAW_PRIVATE_LITERALS_REQUIRED"
REQUIRED_GIT_CONFIG = "openclaw.privateLiteralsRequired"
#: Keys that must be present when the gate is required.
REQUIRED_KEYS = ("forbidden_attribution", "verboten_word")
PATH_FRAGMENT_KEYS = ("local_path_fragment", "local_workspace_fragment", "verboten_path_fragment")
IDENTITY_KEYS = ("owner_gmail", "owner_name")
AGENT_PREFIX = ".agent/"
#: Paths exempt from the path-fragment keys only (word/attribution/phone/identity still apply).
PATH_FRAGMENT_EXEMPT_PATHS = frozenset({".agent/memory/path_hygiene.py"})
ALLOWLIST_FILE = ".github/AUTHORIZED_CONTRIBUTORS.md"
INCOMPLETE_MESSAGE = "private literal registry missing or incomplete"
SYNTAX_MESSAGE = "private literal registry has syntax errors"
ERR_UNTERMINATED = "unterminated quoted value"
ERR_TRAILING = "unexpected text after closing quote"

STATE_CONFIGURED = "configured"
STATE_MISSING = "missing"
STATE_UNREADABLE = "unreadable"
STATE_EMPTY = "empty"


def openclaw_workspace_root(root: Path) -> Path:
    """Return the workspace directory that holds the local-only literal registry.

    The ancestor walk finds it for checkouts beneath the OpenClaw tree. A worktree kept
    elsewhere has no such ancestor, so ``OPENCLAW_ROOT`` (the exported pointer to the
    workspace) is the fallback, used only when the walk finds nothing and only if the
    registry file is really there. An ancestor, when found, still wins.
    """
    for candidate in (root, *root.parents):
        if (candidate / "orama-system").is_dir():
            return candidate
    configured = os.getenv("OPENCLAW_ROOT")
    if configured:
        workspace = Path(configured).expanduser()
        if (workspace / VERBOTEN_LITERALS_FILE).is_file():
            return workspace
    return root


def registry_path(root: Path | None = None) -> Path:
    """Return the registry file path (it may not exist)."""
    configured = os.getenv("OPENCLAW_VERBOTEN_LITERALS")
    if configured:
        return Path(configured)
    base = (root or Path.cwd()).resolve()
    return openclaw_workspace_root(base) / VERBOTEN_LITERALS_FILE


def _phone_pattern(token: str) -> re.Pattern[str]:
    """Match a registered phone in compact or grouped form (digits only values)."""
    if re.fullmatch(r"[0-9+ .()-]+", token):
        digits = re.findall(r"[0-9]", token)
        if digits:
            return re.compile(r"[ .()-]*".join(digits))
    return re.compile(re.escape(token), re.IGNORECASE)


@dataclass
class Registry:
    """A loaded registry: its state and the values per key. Never printed."""

    path: Path
    state: str
    values: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    inline_comments: int = 0
    errors: tuple[str, ...] = ()
    _compiled: dict[str, object] = field(default_factory=dict, repr=False)

    def get(self, key: str) -> tuple[str, ...]:
        """Return the values stored under ``key`` (an empty tuple when absent)."""
        return tuple(self.values.get(key, ()))

    @property
    def key_count(self) -> int:
        """Return how many distinct keys the registry holds."""
        return len(self.values)

    def _cf(self, *keys: str) -> list[str]:
        """Return the casefolded non-empty values of all the given keys."""
        return [v.casefold() for k in keys for v in self.get(k) if v]

    def _cached(self, name: str, build):  # noqa: ANN001
        """Return the value built for ``name``, calling ``build`` only the first time."""
        if name not in self._compiled:
            self._compiled[name] = build()
        return self._compiled[name]

    @property
    def attribution(self) -> list[str]:
        """Casefolded ``forbidden_attribution`` tokens, matched as substrings."""
        return self._cached("attribution", lambda: self._cf("forbidden_attribution"))

    @property
    def words(self) -> list[re.Pattern[str]]:
        """Case-insensitive whole-word patterns for the ``verboten_word`` values."""
        return self._cached(
            "words",
            lambda: [re.compile(r"\b" + re.escape(v) + r"\b", re.IGNORECASE) for v in self.get("verboten_word") if v],
        )

    @property
    def phones(self) -> list[re.Pattern[str]]:
        """Patterns for the ``private_phone`` values, tolerant of digit grouping."""
        return self._cached("phones", lambda: [_phone_pattern(v) for v in self.get("private_phone") if v])

    @property
    def identity(self) -> list[tuple[str, bool]]:
        """Identity tokens (casefolded) with a flag marking owner_gmail tokens."""
        def build() -> list[tuple[str, bool]]:
            """Build identity tokens: ``owner_gmail`` flagged True, ``owner_name`` False."""
            out = [(v.casefold(), True) for v in self.get("owner_gmail") if v]
            out += [(v.casefold(), False) for v in self.get("owner_name") if v]
            return out

        return self._cached("identity", build)

    @property
    def fragments(self) -> list[str]:
        """Casefolded path, workspace and verboten-path fragments, matched as substrings."""
        return self._cached("fragments", lambda: self._cf(*PATH_FRAGMENT_KEYS))


_INLINE_COMMENT = re.compile(r"\s#")


def _parse_quoted(raw: str) -> tuple[str, bool]:
    """Parse a leading double-quoted value; return (value, had_trailing_comment).

    Raises ``ValueError`` carrying only a problem class (never the value) when the quote
    never closes or text other than whitespace and a ``# note`` follows the closing quote.
    """
    chars: list[str] = []
    index = 1
    while index < len(raw):
        char = raw[index]
        if char == "\\" and index + 1 < len(raw) and raw[index + 1] in '"\\':
            chars.append(raw[index + 1])
            index += 2
            continue
        if char == '"':
            rest = raw[index + 1 :]
            if not rest.strip():
                return "".join(chars), False
            if rest[0].isspace() and rest.lstrip().startswith("#"):
                return "".join(chars), True
            raise ValueError(ERR_TRAILING)
        chars.append(char)
        index += 1
    raise ValueError(ERR_UNTERMINATED)


def _parse_value(raw: str) -> tuple[str, bool]:
    """Return (value, stripped_inline_comment) for the text after ``=``.

    Raises ``ValueError`` (problem class only) for a malformed quoted value.
    """
    stripped = raw.strip()
    if stripped.startswith('"'):
        return _parse_quoted(stripped)
    match = _INLINE_COMMENT.search(raw)
    if match:
        return raw[: match.start()].strip(), True
    return stripped, False


def parse_registry_checked(text: str) -> tuple[dict[str, tuple[str, ...]], int, tuple[str, ...]]:
    """Parse the grammar; return (values per key, inline comments stripped, syntax errors).

    Each error is ``line N: <problem class>``; the offending value is never included and a
    malformed line contributes no value.
    """
    collected: dict[str, list[str]] = {}
    comments = 0
    errors: list[str] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        try:
            value, had_comment = _parse_value(raw_value)
        except ValueError as exc:
            errors.append(f"line {number}: {exc}")
            continue
        comments += had_comment
        if key and value:
            collected.setdefault(key, []).append(value)
    return {k: tuple(v) for k, v in collected.items()}, comments, tuple(errors)


def parse_registry_counted(text: str) -> tuple[dict[str, tuple[str, ...]], int]:
    """Parse the registry grammar; return (values per key, count of inline comments stripped)."""
    values, comments, _errors = parse_registry_checked(text)
    return values, comments


def parse_registry(text: str) -> dict[str, tuple[str, ...]]:
    """Parse ``key=value`` lines per the module-docstring grammar (values only)."""
    return parse_registry_counted(text)[0]


def load_registry(root: Path | None = None) -> Registry:
    """Load the registry; a missing or unreadable file yields an empty registry with that state."""
    path = registry_path(root)
    if not path.is_file():
        return Registry(path, STATE_MISSING)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return Registry(path, STATE_UNREADABLE)
    values, comments, errors = parse_registry_checked(text)
    return Registry(path, STATE_CONFIGURED if values else STATE_EMPTY, values, comments, errors)


def private_literal_values(key: str, root: Path | None = None) -> list[str]:
    """Return the values stored under ``key`` (empty when the registry is unusable)."""
    return list(load_registry(root).get(key))


def registry_status(registry: Registry | None = None, root: Path | None = None) -> str:
    """Return the content-free status label for the registry."""
    reg = registry or load_registry(root)
    if reg.state == STATE_CONFIGURED:
        suffix = f", {reg.inline_comments} inline comments" if reg.inline_comments else ""
        return f"configured ({reg.key_count} keys{suffix})"
    if reg.state == STATE_MISSING and os.getenv("GITHUB_ACTIONS") == "true":
        return "not provisioned (CI)"
    return reg.state


def is_required() -> bool:
    """True only on explicit opt-in: env marker or the global git config marker."""
    if os.getenv(REQUIRED_ENV) == "1":
        return True
    try:
        proc = subprocess.run(
            ["git", "config", "--global", "--type=bool", "--get", REQUIRED_GIT_CONFIG],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def registry_problem(registry: Registry | None = None, root: Path | None = None) -> str | None:
    """Return a failure message when the registry is unusable for a required gate, else None."""
    reg = registry or load_registry(root)
    if reg.errors:
        return f"{SYNTAX_MESSAGE} ({'; '.join(reg.errors)})"
    if reg.state != STATE_CONFIGURED or any(not reg.get(key) for key in REQUIRED_KEYS):
        return INCOMPLETE_MESSAGE
    return None


def require_usable_registry(registry: Registry | None = None, root: Path | None = None) -> str | None:
    """Return the incomplete-registry problem only when the gate is required and the registry is unusable."""
    if not is_required():
        return None
    return registry_problem(registry, root)


def scan_text(
    rel_path: str,
    text: str,
    registry: Registry | None = None,
    identity_exempt_paths: Collection[str] | None = None,
    root: Path | None = None,
) -> list[int]:
    """Return the sorted 1-based line numbers of ``text`` that hit a registry literal.

    ``identity_exempt_paths`` is None to skip the owner identity keys entirely, or the
    collection of paths exempt from them (every other path is checked). Values are never
    returned. ``root`` only locates the registry when ``registry`` is not given.
    """
    reg = registry or load_registry(root)
    rel = rel_path.replace("\\", "/")
    check_identity = identity_exempt_paths is not None and rel not in identity_exempt_paths
    allowlisted = rel == ALLOWLIST_FILE
    scan_fragments = (
        rel.startswith(AGENT_PREFIX) and rel not in PATH_FRAGMENT_EXEMPT_PATHS and bool(reg.fragments)
    )
    if not (reg.attribution or reg.words or reg.phones or (check_identity and reg.identity) or scan_fragments):
        return []
    hits: list[int] = []
    for number, line in enumerate(text.splitlines(), 1):
        folded = line.casefold()
        hit = (
            any(token in folded for token in reg.attribution)
            or any(pattern.search(line) for pattern in reg.words)
            or any(pattern.search(line) for pattern in reg.phones)
        )
        if not hit and check_identity:
            for token, is_gmail in reg.identity:
                if token not in folded:
                    continue
                # The approved-contributors file lists the real identity on exact lines.
                if allowlisted and is_gmail and folded.strip() == f"cyre <{token}>":
                    continue
                hit = True
                break
        if not hit and scan_fragments:
            hit = any(token in folded for token in reg.fragments)
        if hit:
            hits.append(number)
    return hits


def _is_binary(data: bytes) -> bool:
    """Return True when the first 4096 bytes contain a NUL byte (such blobs are not scanned)."""
    return b"\0" in data[:4096]


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run ``git -C root ...`` and return the completed process without raising on failure."""
    return subprocess.run(["git", "-C", str(root), *args], check=False, capture_output=True)


def staged_blobs(root: Path) -> Iterable[tuple[str, bytes]]:
    """Yield (path, full staged blob) for every staged added/copied/modified/renamed/type-changed path.

    Reads the index blob (the bytes ``git commit-tree`` will record), never the worktree.
    Submodule gitlinks are skipped. A git failure raises RuntimeError (fail closed).
    """
    diff = _git(root, "diff", "--cached", "--raw", "-z", "--no-renames", "--diff-filter=ACMRT")
    if diff.returncode != 0:
        raise RuntimeError("git diff --cached failed")
    fields = diff.stdout.split(b"\0")
    index = 0
    while index + 1 < len(fields) and fields[index]:
        meta = fields[index].decode("ascii", "replace").split()
        path = fields[index + 1].decode("utf-8", "surrogateescape")
        index += 2
        mode, blob = meta[1], meta[3]
        if mode == "160000":
            continue
        shown = _git(root, "cat-file", "blob", blob)
        if shown.returncode != 0:
            raise RuntimeError(f"cannot read staged blob for {path}")
        yield path, shown.stdout


def tracked_blobs(root: Path) -> Iterable[tuple[str, bytes]]:
    """Yield (path, worktree bytes) for every ``git ls-files`` path that is a regular file."""
    listing = _git(root, "ls-files", "-z")
    if listing.returncode != 0:
        raise RuntimeError("git ls-files failed")
    for raw in listing.stdout.split(b"\0"):
        if not raw:
            continue
        path = raw.decode("utf-8", "surrogateescape")
        target = root / path
        if target.is_symlink() or not target.is_file():
            continue
        try:
            yield path, target.read_bytes()
        except OSError:
            raise RuntimeError(f"cannot read tracked file {path}") from None


def load_identity_exempt_list(root: Path, rel: str, staged: bool) -> frozenset[str]:
    """Return the repo-relative paths exempt from the owner-identity keys, read from ``rel``.

    One path per line; blank lines and ``#`` comments are ignored. With ``staged`` the file
    is read from the index (``git cat-file blob :rel``, which honours ``GIT_INDEX_FILE``) so
    the frozen tree governs; otherwise from the worktree. A missing, unreadable or invalid
    list raises ``RuntimeError`` (fail closed); the message names the list path only.
    """
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise RuntimeError("identity exempt list must be a repo-relative path")
    if staged:
        shown = _git(root, "cat-file", "blob", f":{rel}")
        if shown.returncode != 0:
            raise RuntimeError(f"identity exempt list {rel} not found in the index")
        data = shown.stdout
    else:
        try:
            data = (root / rel).read_bytes()
        except OSError:
            raise RuntimeError(f"identity exempt list {rel} not found or unreadable") from None
    paths: set[str] = set()
    for raw in data.decode("utf-8", "replace").splitlines():
        entry = raw.strip().replace("\\", "/")
        if not entry or entry.startswith("#"):
            continue
        paths.add(entry[2:] if entry.startswith("./") else entry)
    return frozenset(paths)


def scan_blobs(
    blobs: Iterable[tuple[str, bytes]],
    registry: Registry,
    identity_exempt_paths: Collection[str] | None = None,
) -> list[tuple[str, int]]:
    """Scan (path, bytes) pairs, skipping binaries; return (path, line) hits."""
    found: list[tuple[str, int]] = []
    for path, data in blobs:
        if _is_binary(data):
            continue
        text = data.decode("utf-8", "replace")
        for line in scan_text(path, text, registry, identity_exempt_paths):
            found.append((path, line))
    return found


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: check registry status, scan staged or tracked blobs; return 1 on hits."""
    parser = argparse.ArgumentParser(description="Private-literal commit gate")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="scan the full staged blob of every staged path")
    mode.add_argument("--tracked", action="store_true", help="scan worktree files from git ls-files (CI)")
    mode.add_argument("--status", action="store_true", help="report registry status only")
    parser.add_argument("--repo", default=".", help="repository root (default: current directory)")
    parser.add_argument(
        "--identity-exempt-list",
        metavar="FILE",
        help="repo-relative list of paths exempt from the owner-identity keys; "
        "enables those keys for every other path (--staged reads FILE from the index)",
    )
    args = parser.parse_args(argv)
    if args.identity_exempt_list and args.status:
        parser.error("--identity-exempt-list requires --staged or --tracked")

    toplevel = _git(Path(args.repo), "rev-parse", "--show-toplevel")
    root = Path(toplevel.stdout.decode().strip()) if toplevel.returncode == 0 else Path(args.repo).resolve()
    registry = load_registry(root)
    print(f"private-literal registry: {registry_status(registry)}", file=sys.stderr)

    problem = require_usable_registry(registry)
    if problem is None and registry.errors:
        problem = registry_problem(registry)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        print(
            "  Provision the local-only registry (forbidden_attribution and verboten_word keys) "
            "or set OPENCLAW_VERBOTEN_LITERALS; --no-verify is not the way around it.",
            file=sys.stderr,
        )
        return 1
    if args.status:
        return 0

    try:
        exempt = (
            load_identity_exempt_list(root, args.identity_exempt_list, staged=args.staged)
            if args.identity_exempt_list
            else None
        )
        blobs = staged_blobs(root) if args.staged else tracked_blobs(root)
        hits = scan_blobs(blobs, registry, exempt)
    except RuntimeError as exc:
        print(f"error: private-literal scan failed closed: {exc}", file=sys.stderr)
        return 1
    for path, line in hits:
        print(f"private verboten literal in {path}:{line}", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
