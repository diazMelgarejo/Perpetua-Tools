#!/usr/bin/env python3
"""Canonical private-literal commit gate (stdlib only, Python >= 3.11).

The forbidden values (machine stem, account token, owner identity, local path
fragments) live only in a gitignored local registry, never in tracked files:

* ``OPENCLAW_VERBOTEN_LITERALS`` (a path) if set, otherwise
* ``.verboten-literals.local`` at the OpenClaw workspace root.

Registry grammar (one ``key=value`` per line):

* A full-line comment starts with ``#`` after optional whitespace.
* An unquoted value ends at the first ``#`` that is preceded by whitespace, so
  ``key=token # note`` stores ``token``. An unquoted value that still contains a
  ``#`` (``key=token#note``) is a registry syntax error: older parsers read it as
  ``token`` plus a comment, so storing it whole would silently stop protecting
  ``token``. Put a space before the comment, or quote the value.
* A double-quoted value ``key="..."`` is taken literally, with ``\"`` and ``\\``
  as the only escapes. It is the only way to store a value that contains ``#``.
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
    private_literal_gate.py --tracked   # git ls-files (CI): worktree bytes, else the index blob; shared files both; link text
    private_literal_gate.py --status    # registry status only
    private_literal_gate.py --staged --identity-exempt-list FILE   # also check owner identity

``--identity-exempt-list FILE`` (with ``--staged`` or ``--tracked``) turns on the
owner-identity keys for every scanned path not listed in FILE. FILE is repo-relative,
one path per line; blank lines and ``#`` comments are ignored. With ``--staged`` it must be
exactly one stage-0 index entry of mode 100644/100755, read by full blob id (so the frozen
tree governs, honouring ``GIT_INDEX_FILE``); with ``--tracked`` it must be a regular file
inside the checkout with no symlink in any path component. A missing, unmerged, symlinked
or directory FILE, or an explicitly empty argument, fails closed; a valid FILE with zero
entries exempts nothing. Omitting the option skips the identity keys.
``load_identity_exempt_list`` is the public parser, reusable by repo hygiene.

The gate is REQUIRED (fail closed) only on explicit opt-in (see
``require_usable_registry``, also used by scripts/review/repo_hygiene.py):
``OPENCLAW_PRIVATE_LITERALS_REQUIRED=1`` or
``git config --global openclaw.privateLiteralsRequired true``. When required, a
missing, unreadable, empty, or incomplete registry exits 1. Hits always exit 1.
``registry_decision`` is the single decision (CLI and hygiene): a syntax error in a supplied
registry, an explicit ``OPENCLAW_VERBOTEN_LITERALS`` file that is unreadable, or a workspace
setting (``OPENCLAW_ROOT``) that cannot be resolved, fails even when not required; an absent or
empty optional registry still exits 0.
Output never contains a matched value: a pathname that matches the registry is withheld
whole as ``<withheld-path-N>`` (``PathRedactor``), other paths have control characters escaped.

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
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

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
UNREADABLE_MESSAGE = "private literal registry is unreadable or invalidly encoded"
WORKSPACE_MESSAGE = "private literal registry location cannot be resolved (invalid workspace setting)"
ERR_UNTERMINATED = "unterminated quoted value"
ERR_TRAILING = "unexpected text after closing quote"
ERR_EMBEDDED_HASH = "unquoted value contains '#' with no whitespace before it (quote the value)"

STATE_CONFIGURED = "configured"
STATE_MISSING = "missing"
STATE_UNREADABLE = "unreadable"
STATE_EMPTY = "empty"
#: Registry discovery itself failed (e.g. ``OPENCLAW_ROOT`` names a nonexistent ``~user``).
STATE_INVALID_WORKSPACE = "invalid-workspace"


class WorkspaceSettingError(ValueError):
    """The OpenClaw workspace setting cannot be resolved; the message is fixed and path-free."""


def openclaw_workspace_root(root: Path) -> Path:
    """Return the workspace directory that holds the local-only literal registry.

    The ancestor walk finds it for checkouts beneath the OpenClaw tree. A worktree kept
    elsewhere has no such ancestor, so ``OPENCLAW_ROOT`` (the exported pointer to the
    workspace) is the fallback, used only when the walk finds nothing and only if the
    registry file is really there. An ancestor, when found, still wins.

    Raises ``WorkspaceSettingError`` (message ``WORKSPACE_MESSAGE``, nothing chained) when
    the setting cannot be expanded or probed, so no message or traceback holds the path.
    """
    for candidate in (root, *root.parents):
        if (candidate / "orama-system").is_dir():
            return candidate
    configured = os.getenv("OPENCLAW_ROOT")
    if configured:
        failed = False
        try:
            workspace = Path(configured).expanduser()
            # Windows does not look users up: it guesses ``~name`` as a sibling of this
            # profile, so an unknown name "expands" to a missing directory, not an error.
            home = Path(*Path(configured).parts[:1])
            named = str(home).startswith("~") and str(home) != "~"
            failed = named and not home.expanduser().is_dir()
            registry = workspace / VERBOTEN_LITERALS_FILE
            found = not failed and (registry.is_file() or _hidden_by_windows(registry))
        except (RuntimeError, OSError, ValueError):
            failed = True
        if failed:  # raised outside the handler so no __context__ carries the setting
            raise WorkspaceSettingError(WORKSPACE_MESSAGE)
        if found:
            return workspace
    return root


def _hidden_by_windows(path: Path) -> bool:
    """True when Windows may be calling a path "not found" only because it is too long.

    Ask again in the extended-length form, which has no such limit: anything but a clean
    "not found" means the path is there, or names something that cannot be checked.
    """
    if os.name != "nt":
        return False
    full = os.path.abspath(path)
    if any(len(part) > 255 for part in Path(full).parts[1:]):
        return True  # no NTFS name is this long; elsewhere the OS says so itself
    if full.startswith("\\\\?\\"):
        extended = full
    elif full.startswith("\\\\"):
        extended = "\\\\?\\UNC\\" + full[2:]
    else:
        extended = "\\\\?\\" + full
    try:
        os.stat(extended)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return True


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

    def _cached(self, name: str, build: Callable[[], Any]) -> Any:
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

    Raises ``ValueError`` (problem class only) for a malformed quoted value, or for an
    unquoted value that still contains ``#`` after its whitespace-delimited comment is removed.
    """
    stripped = raw.strip()
    if stripped.startswith('"'):
        return _parse_quoted(stripped)
    match = _INLINE_COMMENT.search(raw)
    value = raw[: match.start()].strip() if match else stripped
    if "#" in value:
        raise ValueError(ERR_EMBEDDED_HASH)
    return value, bool(match)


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


def _read_registry_bytes(path: Path) -> bytes | None:
    """Return the registry bytes, or None when the file is genuinely absent.

    One narrowly classified handler covers every metadata and read step, so no OS error
    (a too-long name, a wrong type, a denied read) can escape with the path in a traceback.
    ``os.open`` with ``O_NONBLOCK`` then ``fstat`` keeps the non-regular-path policy without
    ever blocking on a FIFO. Raises ``OSError`` or ``ValueError`` for anything unreadable.
    """
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        if _hidden_by_windows(path):
            raise OSError("registry path cannot be opened") from None
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("registry is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(fd)


def load_registry(root: Path | None = None) -> Registry:
    """Load the registry; a missing or unreadable file yields an empty registry with that state.

    Only an absent file is ``STATE_MISSING``; every metadata or read failure, too-long name,
    wrong type or invalid encoding is ``STATE_UNREADABLE``. A failure while locating the registry
    (``RuntimeError``/``OSError``/``ValueError`` from ``expanduser`` or path resolution) is
    ``STATE_INVALID_WORKSPACE``: a configuration error, never reported as absent. Nothing here
    raises or prints the path or the setting.
    """
    try:
        path = registry_path(root)
    except (RuntimeError, OSError, ValueError):  # WorkspaceSettingError is a ValueError
        return Registry(Path(), STATE_INVALID_WORKSPACE)
    try:
        data = _read_registry_bytes(path)
        text = None if data is None else data.decode("utf-8-sig")
    except (OSError, ValueError):  # UnicodeDecodeError and embedded-NUL paths are ValueErrors
        return Registry(path, STATE_UNREADABLE)
    if text is None:
        return Registry(path, STATE_MISSING)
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


def registry_explicit() -> bool:
    """True when the operator named the registry file via ``OPENCLAW_VERBOTEN_LITERALS``."""
    return bool(os.getenv("OPENCLAW_VERBOTEN_LITERALS"))


def registry_decision(registry: Registry | None = None, *, required: bool, root: Path | None = None) -> tuple[bool, str]:
    """Decide once whether the registry lets the gate run; return (ok, content-free message).

    * Syntax errors in any supplied registry fail, required or not (also under CI).
    * A registry location that cannot be resolved (invalid workspace setting) fails, required
      or not; it is a configuration error and is never reported as an absent registry.
    * An absent or empty registry passes when not required (message is the status label).
    * When required, an absent, empty, unreadable or incomplete registry fails.
    * An explicitly supplied registry (``OPENCLAW_VERBOTEN_LITERALS``) that is unreadable or
      invalidly encoded fails even when not required; it is never reported as absent.

    The registry is parsed once (by the caller or here); the message never holds a value.
    """
    reg = registry or load_registry(root)
    if reg.errors:
        return False, f"{SYNTAX_MESSAGE} ({'; '.join(reg.errors)})"
    if reg.state == STATE_INVALID_WORKSPACE:
        return False, WORKSPACE_MESSAGE
    if required:
        if reg.state != STATE_CONFIGURED or any(not reg.get(key) for key in REQUIRED_KEYS):
            return False, INCOMPLETE_MESSAGE
    elif reg.state == STATE_UNREADABLE and registry_explicit():
        return False, UNREADABLE_MESSAGE
    return True, registry_status(reg)


def registry_problem(registry: Registry | None = None, root: Path | None = None) -> str | None:
    """Return a failure message when the registry is unusable for a required gate, else None."""
    ok, message = registry_decision(registry, required=True, root=root)
    return None if ok else message


def require_usable_registry(registry: Registry | None = None, root: Path | None = None) -> str | None:
    """Return the failure message when the registry decision fails, else None.

    A syntax error or an unreadable explicit registry fails always; absent/empty/incomplete
    only when the gate is required (``is_required``). Kept for repo-hygiene callers.
    """
    ok, message = registry_decision(registry, required=is_required(), root=root)
    return None if ok else message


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
    # Git spells repository paths with "/" only; a literal backslash is part of a distinct
    # POSIX file name, so the scanned path is compared exactly, never folded.
    rel = rel_path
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


def _wide_text(data: bytes) -> str | None:
    """Return the text of UTF-16 or UTF-32 data that has a byte order mark, else None.

    Windows PowerShell 5.1 writes such files by default; their NUL bytes look binary.
    """
    if data.startswith((b"\xff\xfe\0\0", b"\0\0\xfe\xff")):
        return data.decode("utf-32", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return None


def escape_path(path: str) -> str:
    """Return ``path`` with control, unprintable and undecodable characters escaped (``\\n``, ``\\x1b``)."""
    out: list[str] = []
    for char in path:
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif 0xDC80 <= code <= 0xDCFF:  # surrogateescape of an undecodable byte
            out.append(f"\\x{code - 0xDC00:02x}")
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif char.isprintable() and not 0xD800 <= code <= 0xDFFF:
            out.append(char)
        elif code <= 0xFF:
            out.append(f"\\x{code:02x}")
        elif code <= 0xFFFF:
            out.append(f"\\u{code:04x}")
        else:
            out.append(f"\\U{code:08x}")
    return "".join(out)


class PathRedactor:
    """Render pathnames for diagnostics without ever printing a registered value.

    A pathname that would itself match the registry under the gate's own matching policy
    (casefold substring for attribution, identity and fragment values; case-insensitive
    whole word for ``verboten_word``; grouped-digit match for phones; any key) is withheld
    whole behind a stable per-instance label ``<withheld-path-N>``. No partial replacement
    is attempted. Every other path is shown with control characters escaped.
    """

    def __init__(self, registry: Registry) -> None:
        """Build the matcher from ``registry`` (values stay inside this object)."""
        self._registry = registry
        self._labels: dict[str, str] = {}

    def _matches(self, text: str) -> bool:
        """Return True when ``text`` matches any registry key under the gate's matching policy."""
        reg = self._registry
        folded = text.casefold()
        substrings = [*reg.attribution, *(token for token, _ in reg.identity), *reg.fragments]
        return (
            any(token in folded for token in substrings)
            or any(pattern.search(text) for pattern in reg.words)
            or any(pattern.search(text) for pattern in reg.phones)
        )

    def _unsafe_display(self, text: str, escaped: str) -> bool:
        """Check the original text, its slash-normalized form and its diagnostic spelling."""
        return self._matches(text) or self._matches(text.replace("\\", "/")) or self._matches(escaped)

    def show(self, path: str) -> str:
        """Return the safe display form of ``path``: a stable label if it matches, else escaped."""
        escaped = escape_path(path)
        if self._unsafe_display(path, escaped):
            return self._labels.setdefault(path, f"<withheld-path-{len(self._labels) + 1}>")
        return escaped

    def scrub_message(self, message: str) -> str:
        """Return diagnostic text with registry literals and private IPs redacted (safe for stderr)."""
        if not message:
            return message
        reg = self._registry
        text = message
        for token in (
            *reg.attribution,
            *reg.get("owner_gmail"),
            *reg.get("owner_name"),
            *reg.fragments,
        ):
            if len(token) < 2:
                continue
            text = re.sub(re.escape(token), "<withheld-literal>", text, flags=re.IGNORECASE)
        for pattern in reg.words:
            text = pattern.sub("<withheld-literal>", text)
        for pattern in reg.phones:
            text = pattern.sub("<withheld-literal>", text)
        text = _PRIVATE_IP_SCRUB_RE.sub("<private-ip>", text)
        escaped = escape_path(text)
        # Regex substitution can miss a multi-character Unicode casefold. Only
        # return the remaining context if it passes the same check as a path.
        return "<withheld-literal>" if self._unsafe_display(text, escaped) else escaped


_PRIVATE_IP_SCRUB_RE = re.compile(
    r"(?<!\w)(?:192\.168\.|10\.\d+\.|172\.(?:1[6-9]|2[0-9]|3[01])\.)\d+\.\d+(?!\w)"
)


def format_finding(path: str, line: int, redactor: PathRedactor) -> str:
    """Return the content-free finding line for ``path:line`` (hygiene callers reuse this)."""
    return f"private verboten literal in {redactor.show(path)}:{line}"


Show = Callable[[str], str]


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run ``git -C root ...`` and return the completed process without raising on failure."""
    return subprocess.run(["git", "-C", str(root), *args], check=False, capture_output=True)


_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_MODES_REGULAR = frozenset({"100644", "100755"})
_MODES_READABLE = frozenset({*_MODES_REGULAR, "120000"})


def _content(mode: str, blob: bytes) -> bytes:
    """Return the bytes to scan: a link target is always text, so no NUL may mark it as binary."""
    return blob.replace(b"\0", b"?") if mode == "120000" else blob


def staged_blobs(root: Path, show: Show = escape_path) -> Iterable[tuple[str, bytes]]:
    """Yield (path, full staged blob) for every staged added/copied/modified/renamed/type-changed path.

    Reads the index blob (the bytes ``git commit-tree`` will record) by its full object id
    (``--no-abbrev``, so ``core.abbrev`` cannot shorten it), never the worktree. Submodule
    gitlinks are skipped. A git failure, an unexpected mode or a malformed record raises
    RuntimeError (fail closed). ``show`` renders paths in error messages.
    """
    diff = _git(root, "diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames", "--diff-filter=ACMRT")
    if diff.returncode != 0:
        raise RuntimeError("git diff --cached failed")
    fields = diff.stdout.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()
    if len(fields) % 2:
        raise RuntimeError("git diff --cached returned a malformed raw record")
    for index in range(0, len(fields), 2):
        meta = fields[index].decode("ascii", "replace").split()
        path = fields[index + 1].decode("utf-8", "surrogateescape")
        if len(meta) != 5 or not meta[0].startswith(":"):
            raise RuntimeError("git diff --cached returned a malformed raw record")
        mode, blob = meta[1], meta[3]
        if mode == "160000":
            continue
        if mode not in _MODES_READABLE or not _OID.fullmatch(blob):
            raise RuntimeError(f"unexpected staged mode or object id for {show(path)}")
        shown = _git(root, "cat-file", "blob", blob)
        if shown.returncode != 0:
            raise RuntimeError(f"cannot read staged blob for {show(path)}")
        yield path, _content(mode, shown.stdout)


#: Names Windows opens as something else or not at all: reserved characters (``\\`` is a
#: separator there, ``:`` a stream), non-UTF-8 bytes, a trailing dot or space, device names.
_WINDOWS_UNSAFE_NAME = re.compile(
    r'[<>:"|?*\\\x00-\x1f\udc80-\udcff]|[. ](?=/|$)'
    r"|(?:^|/)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?= *(?:\.|/|$))",
    re.IGNORECASE,
)


def _shared_worktree_files(root: Path, paths: Iterable[str]) -> set[str]:
    """Return the tracked paths that differ only in case or Unicode form yet open one file."""
    groups: dict[str, list[str]] = {}
    for path in paths:
        groups.setdefault(unicodedata.normalize("NFC", path).casefold(), []).append(path)
    shared: set[str] = set()
    for group in groups.values():
        if len(group) < 2:
            continue
        files: dict[tuple[int, int], list[str]] = {}
        for path in group:
            try:
                found = os.stat(root / path)
            except (OSError, ValueError):
                continue
            files.setdefault((found.st_dev, found.st_ino), []).append(path)
        for names in files.values():
            if len(names) > 1:
                shared.update(names)
    return shared


def tracked_blobs(root: Path, show: Show = escape_path) -> Iterable[tuple[str, bytes]]:
    """Yield (path, bytes) for every ``git ls-files`` path except gitlinks.

    The bytes are the worktree file's. A symlink is never followed: it gives its target text
    from the index, and also the plain file where Git checks links out as files. When the worktree cannot give that path a file (a name
    the filesystem cannot hold, a missing or replaced file), the index blob is read instead,
    so no tracked content is silently skipped. Names sharing one worktree file yield that
    file and then their own index blob (unless the bytes are equal), so a path can come more
    than once.
    """
    listing = _git(root, "ls-files", "--stage", "-z")
    if listing.returncode != 0:
        raise RuntimeError("git ls-files failed")
    entries: list[tuple[str, str, str]] = []
    for record in listing.stdout.split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        parts = meta.decode("ascii", "replace").split()
        if len(parts) != 3 or not _OID.fullmatch(parts[1]):
            raise RuntimeError("git ls-files returned a malformed index entry")
        entries.append((parts[0], parts[1], raw_path.decode("utf-8", "surrogateescape")))
    shared = _shared_worktree_files(root, {path for _mode, _oid, path in entries})
    # Paths whose worktree file was read; bytes are kept only to compare a shared path's blob.
    from_worktree: dict[str, bytes | None] = {}
    for mode, oid, path in entries:
        if mode == "160000":
            continue
        target = root / path
        alone = path not in shared and mode != "120000"
        if not (os.name == "nt" and _WINDOWS_UNSAFE_NAME.search(path)):
            if os.path.isfile(target) and not os.path.islink(target):
                if path not in from_worktree:  # an unmerged path has several entries; read it once
                    try:
                        data = target.read_bytes()
                    except OSError:
                        raise RuntimeError(f"cannot read tracked file {show(path)}") from None
                    from_worktree[path] = None if alone else data
                    yield path, data
                if alone:
                    continue
        # A shared file holds at most one name's indexed content, and a file in place of a link
        # may have been edited, so read each blob too.
        shown = _git(root, "cat-file", "blob", oid)
        if shown.returncode != 0:
            raise RuntimeError(f"cannot read indexed blob for {show(path)}")
        if shown.stdout != from_worktree.get(path):
            yield path, _content(mode, shown.stdout)


def _staged_list_bytes(root: Path, rel: str, label: str, missing_ok: bool = False) -> bytes:
    """Return the staged bytes of regular file ``rel``, read by its full blob id (else RuntimeError)."""
    listing = _git(root, "ls-files", "--stage", "-z", "--", f":(literal){rel}")
    if listing.returncode != 0:
        raise RuntimeError(f"identity exempt list {label} could not be looked up in the index")
    entries: list[tuple[str, str, str, str]] = []
    for record in listing.stdout.split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        parts = meta.decode("ascii", "replace").split()
        if len(parts) != 3:
            raise RuntimeError(f"identity exempt list {label} has a malformed index entry")
        entries.append((parts[0], parts[1], parts[2], raw_path.decode("utf-8", "surrogateescape")))
    exact = [entry for entry in entries if entry[3] == rel]
    if not exact:
        if entries:
            raise RuntimeError(f"identity exempt list {label} is a directory, not a regular file")
        if missing_ok:
            return b""
        raise RuntimeError(f"identity exempt list {label} not found in the index")
    if len(exact) != 1 or exact[0][2] != "0":
        raise RuntimeError(f"identity exempt list {label} is unmerged in the index")
    mode, oid, _stage, _path = exact[0]
    if mode not in _MODES_REGULAR:
        raise RuntimeError(f"identity exempt list {label} must be a regular file (not a symlink or submodule)")
    if not _OID.fullmatch(oid):
        raise RuntimeError(f"identity exempt list {label} has a malformed index entry")
    shown = _git(root, "cat-file", "blob", oid)
    if shown.returncode != 0:
        raise RuntimeError(f"identity exempt list {label} could not be read from the index")
    return shown.stdout


def _worktree_list_bytes(root: Path, rel: str, label: str) -> bytes:
    """Return the bytes of worktree file ``rel``: inside the checkout, a regular file, no symlink anywhere."""
    parts = PurePosixPath(rel).parts
    current = root
    for position, part in enumerate(parts):
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            raise RuntimeError(f"identity exempt list {label} not found") from None
        except OSError:
            raise RuntimeError(f"identity exempt list {label} not found or unreadable") from None
        if stat.S_ISLNK(mode):
            raise RuntimeError(f"identity exempt list {label} must be a regular file (a symlink is in its path)")
        if position < len(parts) - 1 and not stat.S_ISDIR(mode):
            raise RuntimeError(f"identity exempt list {label} not found")
        if position == len(parts) - 1 and not stat.S_ISREG(mode):
            raise RuntimeError(f"identity exempt list {label} must be a regular file, not a directory or special file")
    # A checkout with core.symlinks=false (Git for Windows) holds a tracked symlink as a
    # plain file, so the index decides too.
    prefixes = ["/".join(parts[: end + 1]) for end in range(len(parts))]
    listing = _git(root, "ls-files", "--stage", "-z", "--", *(f":(literal){prefix}" for prefix in prefixes))
    if listing.returncode != 0:
        raise RuntimeError(f"identity exempt list {label} could not be looked up in the index")
    for record in listing.stdout.split(b"\0"):
        meta, _, raw_path = record.partition(b"\t")
        if meta.startswith(b"120000 ") and raw_path.decode("utf-8", "surrogateescape") in prefixes:
            raise RuntimeError(f"identity exempt list {label} must be a regular file (a symlink is in its path)")
    try:
        if not current.resolve().is_relative_to(root.resolve()):
            raise RuntimeError(f"identity exempt list {label} must be inside the checkout")
        return current.read_bytes()
    except OSError:
        raise RuntimeError(f"identity exempt list {label} not found or unreadable") from None


def load_identity_exempt_list(root: Path, rel: str, staged: bool, show: Show = escape_path, *, missing_staged_ok: bool = False) -> frozenset[str]:
    """Return the repo-relative paths exempt from the owner-identity keys, read from ``rel``.

    One path per line; blank lines and ``#`` comments are ignored. A file with zero entries
    is valid and exempts nothing. ``rel`` must be a non-empty repo-relative path.

    * ``staged``: exactly one stage-0 index entry of mode 100644/100755, read by its full
      blob id (``GIT_INDEX_FILE`` is honoured), so the frozen tree governs.
    * otherwise: a regular file inside the checkout with no symlink in any path component.

    A missing, unmerged, symlinked, directory or unreadable list raises ``RuntimeError``
    (fail closed); the message names the list path (via ``show``) and never a registry value.
    With ``missing_staged_ok``, an absent index entry instead exempts no paths; worktree
    content is never used for staged scanning.
    """
    label = show(rel)
    if not rel or rel.startswith("/") or ".." in PurePosixPath(rel).parts or "\0" in rel:
        raise RuntimeError("identity exempt list must be a non-empty repo-relative path")
    rel = rel[2:] if rel.startswith("./") else rel
    data = _staged_list_bytes(root, rel, label, missing_staged_ok) if staged else _worktree_list_bytes(root, rel, label)
    paths: set[str] = set()
    for raw in data.decode("utf-8", "replace").splitlines():
        # Rule: a backslash in a list ENTRY is a Windows-style separator (hand-written lists);
        # the scanned path is never folded, so a literal-backslash file name is not exempted.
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
    """Scan (path, bytes) pairs, skipping binaries; return each (path, line) hit once."""
    found: list[tuple[str, int]] = []
    for path, data in blobs:
        text = _wide_text(data)
        if text is None:
            if _is_binary(data):
                continue
            text = data.decode("utf-8", "replace")
        for line in scan_text(path, text, registry, identity_exempt_paths):
            found.append((path, line))
    return list(dict.fromkeys(found))  # one path can come with several contents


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
        default=None,
        help="repo-relative list of paths exempt from the owner-identity keys; "
        "enables those keys for every other path (--staged reads FILE from the index)",
    )
    parser.add_argument(
        "--allow-missing-staged-exempt-list", action="store_true",
        help="if the staged list is absent, scan owner identity in every staged path",
    )
    args = parser.parse_args(argv)
    if args.identity_exempt_list is not None and args.status:
        parser.error("--identity-exempt-list requires --staged or --tracked")
    if args.allow_missing_staged_exempt_list and (not args.staged or args.identity_exempt_list is None):
        parser.error("--allow-missing-staged-exempt-list requires --staged and --identity-exempt-list")

    toplevel = _git(Path(args.repo), "rev-parse", "--show-toplevel")
    root = Path(toplevel.stdout.decode().strip()) if toplevel.returncode == 0 else Path(args.repo).resolve()
    registry = load_registry(root)
    print(f"private-literal registry: {registry_status(registry)}", file=sys.stderr)

    ok, message = registry_decision(registry, required=is_required())
    if not ok:
        print(f"error: {message}", file=sys.stderr)
        print(
            "  Provision the local-only registry (forbidden_attribution and verboten_word keys) "
            "or set OPENCLAW_VERBOTEN_LITERALS; --no-verify is not the way around it.",
            file=sys.stderr,
        )
        return 1
    if args.status:
        return 0

    redactor = PathRedactor(registry)
    try:
        exempt = (
            load_identity_exempt_list(root, args.identity_exempt_list, staged=args.staged, show=redactor.show,
                                      missing_staged_ok=args.allow_missing_staged_exempt_list)
            if args.identity_exempt_list is not None
            else None
        )
        blobs = staged_blobs(root, redactor.show) if args.staged else tracked_blobs(root, redactor.show)
        hits = scan_blobs(blobs, registry, exempt)
    except RuntimeError as exc:
        print(f"error: private-literal scan failed closed: {exc}", file=sys.stderr)
        return 1
    for path, line in hits:
        print(format_finding(path, line, redactor), file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
