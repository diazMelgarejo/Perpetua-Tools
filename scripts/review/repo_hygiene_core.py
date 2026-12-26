#!/usr/bin/env python3
"""Repo hygiene guard for Perpetua-Tools.

Checks run in CI and as a pre-commit gate. Mirrors the equivalent script in
orama-system/scripts/review/repo_hygiene.py — keep constants in sync.
"""
from __future__ import annotations

import argparse
import fnmatch
import ipaddress
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

_GIT_SCRIPTS = Path(__file__).resolve().parent.parent / "git"
if str(_GIT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_GIT_SCRIPTS))
import private_literal_gate  # noqa: E402  (orama-system canonical, byte-synced)


APPROVED_IDENTITIES = {
    ("cyre", "Lawrence@cyre.me"),
    ("cyre", "diazMelgarejo@gmail.com"),
    ("Codex", "codex@openai.com"),
}
# Keep in sync with scripts/git/check_identity.sh (local hooks + pre-commit).
FORBIDDEN_TOKENS = (
    "Lawrence " + "Melgarejo",
    "Lawrence" + "@bettermind.ph",
)
IDENTITY_EXEMPT_LIST = Path(__file__).resolve().parent / "identity_exempt_paths.txt"


def load_identity_exempt_paths(path: Path = IDENTITY_EXEMPT_LIST) -> set[str]:
    """Return the repo-relative paths listed in ``path`` (one per line, ``#`` comments).

    Fails closed: a missing or unreadable list raises ``SystemExit`` instead of
    silently exempting nothing or everything.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"repo_hygiene: identity exempt list unreadable: {path}: {exc}") from exc
    return {
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


# One source of truth: scripts/review/identity_exempt_paths.txt (also read by the staged gate).
IDENTITY_DOC_EXCEPTIONS: set[str] = load_identity_exempt_paths()
# Personal-path leak protection (OpSec) — block any tracked file from containing
# an absolute path under /Users/<anything>/ or /home/<anything>/. Developer
# workstation paths in public docs are a dox risk and hurt portability.
# Use ~, $REPO_ROOT, or <workspace> instead.
PERSONAL_PATH_PATTERN = re.compile(
    r"(?:/Users/|/home/)([A-Za-z][A-Za-z0-9._-]+)/"
    r"|C:\\Users\\([^\\\"\s]+)\\?",  # capture group so PLACEHOLDERS allowlist works
    re.IGNORECASE,
)
# Username segments that are documentation placeholders, not real leaks.
PERSONAL_PATH_PLACEHOLDERS = frozenset({
    "you", "user", "example", "username", "name", "youruser", "yourname",
    "<user>", "<username>", "USERNAME", "USER",
    "youruser",
})
PERSONAL_PATH_EXCEPTIONS = {
    # The script itself names the pattern in source as documentation.
    "scripts/review/repo_hygiene.py",
    # Hygiene test asserts the rule against fixture content.
    "tests/test_repo_hygiene.py",
    "tests/test_repo_hygiene_personal_paths.py",
    # path_hygiene unit tests use /Users/alice, /home/bob as test fixtures —
    # the file exists specifically to verify the scrubber catches these patterns.
    "tests/test_path_hygiene.py",
    "tests/test_path_hygiene_identity_scrub.py",
}
# Files that legitimately name a topology-fragment pattern (e.g. "/tmp/") in
# their own source as documentation or as the regex definition itself, not
# as a leaked path. Same rationale as PERSONAL_PATH_EXCEPTIONS above --
# a rule that defines a pattern necessarily contains that pattern's text.
TOPOLOGY_TOKEN_EXCEPTIONS = {
    ".agent/memory/path_hygiene.py",
    "tests/test_path_hygiene.py",
}
# Hidden / bidirectional Unicode controls — Trojan-Source defense (CVE-2021-42574).
# These can hide malicious code in diffs. Block in all tracked files except the
# hygiene script and its tests, which name the codepoints for documentation.
# Build by codepoint so this module does not self-trip scan_bidi_controls (LINT BiDi).
BIDI_CONTROL_CHARS = {
    chr(0x202A): "LRE",
    chr(0x202B): "RLE",
    chr(0x202C): "PDF",
    chr(0x202D): "LRO",
    chr(0x202E): "RLO",
    chr(0x2066): "LRI",
    chr(0x2067): "RLI",
    chr(0x2068): "FSI",
    chr(0x2069): "PDI",
}
BIDI_CONTROL_EXCEPTIONS = {
    "scripts/review/repo_hygiene.py",
    "tests/test_repo_hygiene.py",
    "tests/test_repo_hygiene_characters.py",
}
# Mojibake (LINT-007): UTF-8 text mis-decoded as cp1252/latin-1 then re-saved.
# Build by codepoint so this file contains no literal mojibake to self-trip on.
_CP1252_HIGH_PUNCT = (
    (0x2013, 0x2014),
    (0x2018, 0x201E),
    (0x2020, 0x2022),
    (0x0152, 0x0153),
    (0x0160, 0x0161),
    (0x0178, 0x0178),
    (0x017D, 0x017E),
    (0x0192, 0x0192),
    (0x02C6, 0x02C6),
    (0x02DC, 0x02DC),
)
_CP1252_HIGH_SINGLE = (0x2026, 0x2030, 0x2039, 0x203A, 0x20AC, 0x2122)
_MOJIBAKE_2BYTE = (
    "["
    + chr(0x00C2)
    + "-"
    + chr(0x00EF)
    + "](?:["
    + chr(0x0080)
    + "-"
    + chr(0x00BF)
    + "]|["
    + "".join(
        chr(cp)
        for start, end in _CP1252_HIGH_PUNCT
        for cp in range(start, end + 1)
    )
    + "".join(chr(cp) for cp in _CP1252_HIGH_SINGLE)
    + "])"
)
# Supplementary-plane UTF-8 mis-decoded as latin-1/cp1252 (lead bytes U+00F0–U+00F4).
# Second-byte ranges tightened per RFC 3629 §4:
#   \xF0 → 2nd byte 0x90-0xBF   (U+10000–U+3FFFF)
#   \xF1-\xF3 → 2nd byte 0x80-0xBF  (U+40000–U+FFFFF)
#   \xF4 → 2nd byte 0x80-0x8F   (U+100000–U+10FFFF)
# This prevents false positives like \xF0\x80\x80\x80 (overlong encoding).
_CONT = (
    "(?:["
    + chr(0x0080)
    + "-"
    + chr(0x00BF)
    + "]|["
    + "".join(
        chr(cp)
        for start, end in _CP1252_HIGH_PUNCT
        for cp in range(start, end + 1)
    )
    + "".join(chr(cp) for cp in _CP1252_HIGH_SINGLE)
    + "])"
)
# cp1252 decode of UTF-8 bytes 0x91-0x9F (0x90 stays U+0090 in latin-1 range).
_CP1252_91_9F = (
    0x2018,
    0x2019,
    0x201C,
    0x201D,
    0x2022,
    0x2013,
    0x2014,
    0x02DC,
    0x2122,
    0x0161,
    0x203A,
    0x0153,
    0x017E,
    0x0178,
)
_SECOND_F0 = (
    "(?:["
    + chr(0x0090)
    + "-"
    + chr(0x00BF)
    + "]|["
    + "".join(chr(cp) for cp in _CP1252_91_9F)
    + "])"
)
_MOJIBAKE_4BYTE = (
    "(?:"
    + chr(0x00F0) + _SECOND_F0 + _CONT + _CONT
    + "|[" + chr(0x00F1) + "-" + chr(0x00F3) + "]" + _CONT + _CONT + _CONT
    + "|" + chr(0x00F4) + "[" + chr(0x0080) + "-" + chr(0x008F) + "]" + _CONT + _CONT
    + ")"
)
MOJIBAKE_RE = re.compile(_MOJIBAKE_2BYTE + "|" + _MOJIBAKE_4BYTE)
PRIVATE_GENERATED_TRACKED = {".env", ".env.local", ".paths"}
SECRET_PATTERN_EXCEPTIONS = {
    "packages/alphaclaw-mcp/tests/path-boundary-mcp.test.mjs",
    "packages/local-agents/tests/path-boundary.test.cjs",
    "scripts/review/repo_hygiene.py",
    "tests/test_control_plane_security.py",
}
class PhoneNumberPattern:
    """A channel-prefixed or +E.164 number of 10 to 15 digits, solid or grouped in any way.

    The pattern only finds candidates; the digits are counted in code. A candidate longer than a number is still
    reported when its first unbroken group is a whole number, so a list of numbers cannot pass, or when it is a
    number followed by years or groups of up to three digits. (A longer unrelated suffix still hides a grouped
    number: no rule can tell it from one long run.) The reserved
    fictional 555-01xx range and a date that starts an added diff line pass. Bare digits are caught only by the
    ``private_phone`` entries of the local literal registry. Offers ``search`` like a compiled pattern.
    """

    _CANDIDATE = re.compile(
        r"(?:\b(?:whatsapp|tel|sms|signal|imessage):\+?|(?<![\w)\]])\+)"
        r"(?P<number>\d(?:[ .()-]{0,3}\d)*)",
        re.IGNORECASE,
    )
    _FICTION = re.compile(r"1\d{3}55501\d\d")  # matched against digits only, whatever the grouping
    _DATE = re.compile(r"\d{4}-\d\d-\d\d")
    _SUFFIX = re.compile(r"(?:19|20)\d\d|\d{1,3}")  # a year or a short extension after a number
    _DATE_CLOCK_REST = re.compile(r" \d{1,2}")

    def _is_fiction(self, groups: list[str]) -> bool:
        """Excuse a fictional number followed only by years and at most three extension digits."""
        digits = ""
        for taken, group in enumerate(groups, start=1):
            digits += group
            if len(digits) >= 11:
                suffixes = groups[taken:]
                extension_digits = sum(len(suffix) for suffix in suffixes if len(suffix) != 4)
                return (
                    self._FICTION.fullmatch(digits) is not None
                    and extension_digits <= 3
                    and all(map(self._SUFFIX.fullmatch, suffixes))
                )
        return False

    def search(self, text: str) -> re.Match[str] | None:
        """Return the first reportable phone-number match in ``text``, or None."""
        for found in self._CANDIDATE.finditer(text):
            number = found["number"]
            if self._is_fiction(re.findall(r"\d+", number)):
                continue
            dated = self._DATE.match(number)
            if (
                dated is not None
                and found.start() == 0
                and text.startswith("+")
                and (
                    dated.end() == len(number)
                    or self._DATE_CLOCK_REST.fullmatch(number[dated.end() :]) is not None
                )
            ):
                continue
            groups = re.findall(r"\d+", number)
            kept = list(groups)
            total = sum(map(len, kept))
            while len(kept) > 1 and total > 15 and self._SUFFIX.fullmatch(kept[-1]):
                total -= len(kept.pop())
            if any(10 <= digits <= 15 for digits in (total, len(groups[0]))):
                return found
        return None


SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str] | PhoneNumberPattern, str], ...] = (
    (
        "google_api_key",
        re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
        "Google API key (AIza...)",
    ),
    (
        "telegram_bot_token",
        re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),
        "Telegram bot token (bot_id:secret)",
    ),
    (
        "github_pat",
        re.compile(r"\bghp_[0-9A-Za-z]{20,}\b"),
        "GitHub personal access token",
    ),
    (
        "openai_api_key",
        re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
        "OpenAI API key",
    ),
    (
        "anthropic_api_key",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
        "Anthropic API key",
    ),
    (
        "aws_access_key",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "AWS access key ID (AKIA...)",
    ),
    (
        "private_key",
        re.compile(r"-----BEGIN (RSA |EC |OPENSSH |PRIVATE )?PRIVATE KEY-----"),
        "Private key block",
    ),
    ("phone_number", PhoneNumberPattern(), "phone number"),
)
SECRET_PLACEHOLDER_MARKERS = (
    "${env:",
    "${ENV:",
    "<YOUR_",
    "<your_",
    "REPLACE_ME",
    "CHANGEME",
    "xxx",
)
# Paths exempt from GENERATED_ARTIFACT_PATTERNS.
# Use sparingly — only for intentionally committed compiled outputs that are
# required for distribution without a build step (e.g., npm MCP packages).
GENERATED_ARTIFACT_EXCEPTIONS: frozenset[str] = frozenset({
    # alphaclaw-mcp pre-built JS — committed so the MCP server installs without
    # requiring `npm run build`. Keep this entry as long as the package is
    # distributed as a pre-built artifact.
    "packages/alphaclaw-mcp/build/index.js",
    "packages/alphaclaw-mcp/build/is-direct-execution.js",
})
VERBOTEN_LITERALS_FILE = private_literal_gate.VERBOTEN_LITERALS_FILE
EMAIL_LITERAL_RE = re.compile(
    r"(?<![\w.+-])"
    r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"(?![\w.-])"
)
AGENT_EMAIL_LITERAL_ALLOWED_DOMAINS = frozenset({
    "openai.com",
    "anthropic.com",
    "cursor.com",
    "cursor.sh",
    "google.com",
    "google.dev",
    "github.com",
    "microsoft.com",
    "azure.com",
    "perplexity.ai",
    "x.ai",
    "coderabbit.ai",
    "mistral.ai",
    "deepseek.com",
    "cohere.com",
    "meta.com",
    "sourcegraph.com",
    "devin.ai",
    "codeium.com",
    "kimi.ai",
    "cline.bot",
    # RFC 2606 / documentation fixtures only. Do not add personal mail domains.
    "example.invalid",
    "example.com",
    "example.org",
    "example.net",
    "localhost",
})
# RFC 1918 private IPv4 ranges — graduated lesson candidates may contain
# these as operational evidence (e.g. DHCP drift, LAN peer addresses).
# Exempt ONLY .agent/memory/candidates/graduated/*.json from topology-token
# scanning for these patterns; all other .agent guards remain in force.
_RFC1918_PRIVATE_IP_RE = re.compile(
    r"(?:"
    r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"          # 10.0.0.0/8
    r"|\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"  # 172.16-31.0.0/12
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b"          # 192.168.0.0/16
    r")"
)
# Staged-diff gate. Same classes the SSRF dialer denies in
# src/utils/ssrf_pinned_adapter.py `_DENIED_NETWORKS` for these families:
# RFC1918, IPv4/IPv6 loopback, ULA (fc00::/7), and CGNAT (100.64.0.0/10).
# Checked on added index lines only, so unstaged local overlay drift is ignored.
_PROHIBITED_RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_PROHIBITED_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_PROHIBITED_ULA_NET = ipaddress.ip_network("fc00::/7")
_PROHIBITED_ADDRESS_SCAN_EXCEPTIONS = frozenset({
    "scripts/review/repo_hygiene.py",
    "scripts/review/repo_hygiene_core.py",
    "tests/test_repo_hygiene_private_ranges.py",
    "tests/test_repo_hygiene_secrets_and_addresses.py",
})
# Candidate extraction only. Classification uses ipaddress.ip_address so a
# partial IPv6 grammar cannot drop compressed forms, and a trailing colon
# (IPv4 port) cannot hide the host. Bracketed literals keep an optional port.
_STAGED_ADDRESS_TOKEN_RE = re.compile(
    r"(?i)(?<![\w:])(?:"
    r"\[[0-9a-f:.]+\](?::\d+)?"
    r"|::ffff:(?:\d{1,3}\.){3}\d{1,3}"
    r"|(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?"
    r"|(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}"
    r")(?![\w])"
)
_HUNK_NEW_START_RE = re.compile(r"\+(\d+)(?:,\d+)?")
GENERATED_ARTIFACT_PATTERNS = (
    ".DS_Store",
    "*/.DS_Store",
    "._*",
    "*/._*",
    "__pycache__/*",
    "*/__pycache__/*",
    "*.pyc",
    "*.pyo",
    ".pytest_cache/*",
    "*/.pytest_cache/*",
    ".mypy_cache/*",
    "*/.mypy_cache/*",
    "dist/*",
    "*/dist/*",
    "build/*",
    "*/build/*",
    "DerivedData/*",
    "*/DerivedData/*",
    "*.egg-info/*",
    "*.whl",
    "*.tar.gz",
    "*.db",
    "*.sqlite",
    "*.sqlite3",
    "*.duckdb",
    "*.lmdb",
    "*.mdb",
    "*.har",
    "*.webm",
    "*.mp4",
    "*.log",
    "logs/*",
    "data/*",
    "runtime/*",
    "state/*",
    "sessions/*",
    "screenshots/*",
    "captures/*",
    "ui-captures/*",
    "recordings/*",
    "playwright-report/*",
    "test-results/*",
    "*.xcuserstate",
    "*.xcscmblueprint",
    "*.xcodeproj/xcuserdata/*",
    "*.xcworkspace/xcuserdata/*",
    "*.xcuserdatad/*",
)
WORKFLOW_WRITE_MARKERS = (
    "softprops/action-gh-release",
    "peter-evans/create-pull-request",
    "gh pr",
    "gh release",
    "git push",
)


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run ``git -C root ...`` without raising and return the completed process (text, UTF-8)."""
    git_exe = shutil.which("git") or shutil.which("git.cmd") or "git"
    return subprocess.run(
        [git_exe, "-C", str(root), *args],
        check=False,
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def run_git_bytes(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run ``git -C root ...`` without raising and return the raw byte output (paths stay lossless)."""
    git_exe = shutil.which("git") or shutil.which("git.cmd") or "git"
    return subprocess.run(
        [git_exe, "-C", str(root), *args],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


_GIT_SIMPLE_ESCAPES = {
    ord("a"): 0x07,
    ord("b"): 0x08,
    ord("t"): 0x09,
    ord("n"): 0x0A,
    ord("v"): 0x0B,
    ord("f"): 0x0C,
    ord("r"): 0x0D,
    ord('"'): 0x22,
    ord("\\"): 0x5C,
}


def _decode_git_bytes(data: bytes) -> str:
    """Decode Git output without losing a byte, on every OS.

    Not ``os.fsdecode``: on Windows its error handler rejects bytes that are not UTF-8.
    """
    return data.decode("utf-8", "surrogateescape")


def decode_git_path(text: str) -> str:
    """Return the real pathname for a Git path spelling (shared path contract).

    Text that does not start with ``"`` is already a plain name. A quoted spelling is decoded
    from Git's C-style form (backslash, double quote, the a/b/t/n/v/f/r escapes and three-digit
    octal bytes) to bytes and then decoded as UTF-8 with surrogateescape, so no byte is lost. Malformed quoting raises
    ValueError (with a fixed, path-free message).
    """
    if not text.startswith('"'):
        return text
    raw = text.encode("utf-8", "surrogateescape")
    out = bytearray()
    i, n = 1, len(raw)
    while i < n:
        byte = raw[i]
        if byte == 0x22:
            if i != n - 1:
                raise ValueError("unescaped quote inside quoted git path")
            return _decode_git_bytes(bytes(out))
        if byte != 0x5C:
            out.append(byte)
            i += 1
            continue
        i += 1
        if i >= n:
            break
        esc = raw[i]
        if esc in _GIT_SIMPLE_ESCAPES:
            out.append(_GIT_SIMPLE_ESCAPES[esc])
            i += 1
        elif 0x30 <= esc <= 0x37:
            digits = raw[i : i + 3]
            if len(digits) != 3 or any(not 0x30 <= d <= 0x37 for d in digits) or int(digits, 8) > 255:
                raise ValueError("malformed octal escape in quoted git path")
            out.append(int(digits, 8))
            i += 3
        else:
            raise ValueError("unknown escape in quoted git path")
    raise ValueError("unterminated quoted git path")


class StatusRecord(NamedTuple):
    """One ``git status --porcelain=v1 -z`` record: ``xy``, complete ``path``, rename/copy ``orig``."""

    xy: str
    path: str
    orig: str | None


def parse_status_z(data: bytes) -> list[StatusRecord]:
    """Parse ``git status --porcelain=v1 -z`` bytes into records (shared path contract).

    Records are ``XY<space>path<NUL>``; an ``R``/``C`` in X or Y is followed by an ``orig<NUL>`` field.
    No arrow is ever parsed. Paths are decoded losslessly. Malformed input raises ValueError.
    """
    if data and not data.endswith(b"\0"):
        raise ValueError("status output is not NUL-terminated")
    fields = data.split(b"\0")[:-1]
    records: list[StatusRecord] = []
    i = 0
    while i < len(fields):
        head = _decode_git_bytes(fields[i])
        i += 1
        if len(head) < 4 or head[2] != " ":
            raise ValueError("malformed status record")
        xy, path = head[:2], head[3:]
        orig: str | None = None
        if xy[0] in "RC" or xy[1] in "RC":
            if i >= len(fields) or not fields[i]:
                raise ValueError("rename or copy record is missing its original path")
            orig = _decode_git_bytes(fields[i])
            i += 1
        records.append(StatusRecord(xy, path, orig))
    return records


def path_redactor(root: Path) -> private_literal_gate.PathRedactor:
    """Return a ``PathRedactor`` for ``root``'s registry (one per hygiene invocation)."""
    return private_literal_gate.PathRedactor(private_literal_gate.load_registry(root))


def _shower(root: Path | None, redactor: private_literal_gate.PathRedactor | None):
    """Return the path renderer for one scan: the caller's redactor, else one built from one snapshot.

    Without a root (and so without a registry) paths are only control-escaped.
    """
    if redactor is not None:
        return redactor.show
    if root is None:
        return private_literal_gate.escape_path
    return path_redactor(root).show


def private_literal_values(root: Path, key: str) -> list[str]:
    """Return the registry values stored under ``key`` (shared gate parser).

    Only a leading ``#`` starts a comment; a ``#`` inside a value is part of it. A workspace
    setting that cannot be resolved yields ``[]``: that configuration error is reported once,
    content-free, by the registry decision, and this lookup must never turn it into a traceback.
    """
    try:
        return list(private_literal_gate.private_literal_values(key, root))
    except (RuntimeError, OSError, ValueError):  # the gate's WorkspaceSettingError is a ValueError
        return []


def local_topology_fragments(root: Path, registry: private_literal_gate.Registry | None = None) -> list[str]:
    """Load concrete local path/topology fragments from the local-only registry.

    The repository may describe the invariant, but must not hardcode the
    literal path fragments it bans from memory. Operators keep those fragments
    beside the other off-repo verboten values, using keys such as
    local_path_fragment, local_workspace_fragment, or verboten_path_fragment.
    """
    snapshot = registry or private_literal_gate.load_registry(root)
    fragments: list[str] = []
    for key in ("local_path_fragment", "local_workspace_fragment", "verboten_path_fragment"):
        fragments.extend(snapshot.get(key))
    return fragments


def tracked_files(root: Path) -> list[str]:
    """List the repository's tracked paths exactly as stored; raise RuntimeError on a git failure.

    Reads ``git ls-files -z`` as bytes (no display quoting, so a name with a quote, a newline or
    a non-UTF-8 byte is the real on-disk name), checks the return code (a failed enumeration is
    never a clean scan), splits on NUL and decodes with filesystem semantics (``os.fsdecode``,
    so an undecodable byte round-trips; where the filesystem cannot express such a byte, it is
    surrogate-escaped and ``check_unscannable_names`` reports it). Display and redaction happen
    later, on a copy.
    """
    git_exe = shutil.which("git") or shutil.which("git.cmd") or "git"
    proc = subprocess.run(
        [git_exe, "-C", str(root), "ls-files", "-z"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or "git ls-files failed")
    names: list[str] = []
    for raw in filter(None, proc.stdout.split(b"\0")):
        try:
            names.append(os.fsdecode(raw))
        except UnicodeDecodeError:
            names.append(_decode_git_bytes(raw))
    return names


def check_unscannable_names(
    files: list[str],
    root: Path | None = None,
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Report tracked names whose content this filesystem cannot open (fail closed).

    Where the filesystem error handler is not surrogateescape (Windows), a name with a
    non-UTF-8 byte is checked out under a different spelling, so the content scans would
    silently skip the file.
    """
    if sys.getfilesystemencodeerrors() == "surrogateescape":
        return []
    show = _shower(root, redactor)
    return [
        f"tracked name is not UTF-8, so its content cannot be scanned here: {show(rel)}"
        for rel in files
        if any("\udc80" <= char <= "\udcff" for char in rel)
    ]


def is_binary(path: Path) -> bool:
    """Return True when the first 4 KiB holds a NUL byte or the file cannot be read."""
    try:
        chunk = path.read_bytes()[:4096]
    except OSError:
        return True
    return b"\0" in chunk


def scan_forbidden_identity(
    root: Path,
    files: list[str],
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Report tracked text files containing a forbidden identity token.

    Files in IDENTITY_DOC_EXCEPTIONS, binary files and non-UTF-8 files are skipped.
    """
    show = _shower(root, redactor)
    errors: list[str] = []
    for rel in files:
        if rel in IDENTITY_DOC_EXCEPTIONS:
            continue
        path = root / rel
        if not path.is_file() or is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for token in FORBIDDEN_TOKENS:
            if token in text:
                errors.append(f"forbidden identity token in tracked file: {show(rel)}")
                break
    return errors


def scan_private_verboten_literals(
    root: Path,
    files: list[str],
    redactor: private_literal_gate.PathRedactor | None = None,
    registry: private_literal_gate.Registry | None = None,
) -> list[str]:
    """Report ``path:line`` for tracked files that contain private-registry literals.

    Loading and matching live in scripts/git/private_literal_gate.py (shared with
    commit-clean.sh and pre-commit): ``forbidden_attribution`` is a casefold substring and
    ``verboten_word`` a whole word, in every file; ``private_phone`` matches grouped digits;
    the owner identity keys are skipped in IDENTITY_DOC_EXCEPTIONS, and in
    ``.github/AUTHORIZED_CONTRIBUTORS.md`` only the exact approved owner_gmail line is
    allowed. The matched value is never reported.

    The path-fragment keys are left to scan_agent_private_surface, which owns the
    ``.agent/`` topology policy and its TOPOLOGY_TOKEN_EXCEPTIONS.

    ``registry`` is the caller's single snapshot (main() passes the one it validated); without
    one the registry is loaded once at entry. Matching and redaction use the same snapshot.
    """
    loaded = registry or private_literal_gate.load_registry(root)
    redactor = redactor or private_literal_gate.PathRedactor(loaded)
    registry = private_literal_gate.Registry(
        loaded.path,
        loaded.state,
        {
            key: values
            for key, values in loaded.values.items()
            if key not in private_literal_gate.PATH_FRAGMENT_KEYS
        },
    )
    errors: list[str] = []
    for rel in files:
        path = root / rel
        if not path.is_file() or is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line in private_literal_gate.scan_text(
            rel, text, registry, identity_exempt_paths=IDENTITY_DOC_EXCEPTIONS
        ):
            errors.append(f"private verboten literal in tracked file: {redactor.show(rel)}:{line}")
    return errors


def scan_agent_private_surface(
    root: Path,
    files: list[str],
    redactor: private_literal_gate.PathRedactor | None = None,
    registry: private_literal_gate.Registry | None = None,
) -> list[str]:
    """Apply the strict portable-brain boundary to every tracked .agent file.

    The local-only verboten registry remains the source of truth for exact
    private owner / forbidden-attribution literals. The .agent boundary is a
    stricter superset of the repo-wide guards because .agent is portable memory
    and protocol state: a superseded lesson row, rendered markdown view, or
    coordination note must not carry a private literal, personal path, local
    temp path, workspace topology, or secret pattern silently.

    Public bot/vendor domains and synthetic documentation domains are allowed
    for full email literals; personal mail domains are not. Error messages
    intentionally report only the path and line, never the literal value.

    ``registry`` is the caller's single snapshot; without one it is loaded once at entry. The
    token lists and the redactor are all derived from that one object.
    """
    errors: list[str] = []
    snapshot = registry or private_literal_gate.load_registry(root)
    redactor = redactor or private_literal_gate.PathRedactor(snapshot)
    private_tokens = [
        token.casefold()
        for key in ("owner_gmail", "owner_name", "forbidden_attribution")
        for token in snapshot.get(key)
    ]
    topology_tokens = [
        token.casefold()
        for token in local_topology_fragments(root, snapshot)
        if token
    ]
    for rel in files:
        if not rel.startswith(".agent/"):
            continue
        shown = redactor.show(rel)
        path = root / rel
        if not path.is_file() or is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        # Graduated lesson candidates legitimately contain RFC 1918 private
        # IPs as operational evidence (e.g. DHCP drift, LAN peer addresses).
        # The exemption must follow the content through the whole memory
        # pipeline it flows through after graduation -- lessons.jsonl (the
        # accepted/superseded canonical store), its rendered LESSONS.md
        # view, and the episodic mirror -- not just the initial staging
        # file, or the same already-approved evidence gets flagged again
        # the moment it's accepted and rendered. Skip topology/RFC1918
        # scanning only for these files, only on lines that contain a
        # private IP literal. All other .agent guards remain active.
        operational_evidence_exempt = (
            rel
            in {
                ".agent/memory/semantic/lessons.jsonl",
                ".agent/memory/semantic/LESSONS.md",
                ".agent/memory/semantic/DECISIONS.md",
                ".agent/memory/episodic/AGENT_LEARNINGS.jsonl",
            }
            or (
                rel.startswith(".agent/memory/candidates/graduated/")
                and rel.endswith(".json")
            )
        )
        is_topology_exempt_file = rel in TOPOLOGY_TOKEN_EXCEPTIONS
        private_lines = [
            line_no
            for line_no, line in enumerate(text.splitlines(), 1)
            if any(token and token in line.casefold() for token in private_tokens)
        ]
        if private_lines:
            errors.extend(
                f"private verboten literal in .agent file: {shown}:{line_no}"
                for line_no in private_lines
            )
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            personal = PERSONAL_PATH_PATTERN.search(line)
            if personal:
                username = personal.group(1) or (
                    personal.group(2)
                    if personal.lastindex and personal.lastindex >= 2
                    else None
                )
                if username not in PERSONAL_PATH_PLACEHOLDERS:
                    errors.append(
                        f"personal absolute path in .agent file: {shown}:{line_no}"
                    )
                    break
            line_lc = line.casefold()
            has_private_ip = _RFC1918_PRIVATE_IP_RE.search(line)
            # RFC1918 IPs are unconditionally sensitive topology info,
            # independent of any configured secret -- graduated candidate
            # JSON is the one narrow, deliberate exemption (operational
            # network evidence). Every other .agent file still blocks them
            # outright, with no local-registry configuration required.
            if has_private_ip and not operational_evidence_exempt:
                errors.append(
                    f"private RFC1918 network topology in .agent file: {shown}:{line_no}"
                )
                break
            if not (operational_evidence_exempt and has_private_ip) and not is_topology_exempt_file:
                if any(token and token in line_lc for token in topology_tokens):
                    errors.append(
                        f"local/workspace path form in .agent file: {shown}:{line_no}"
                    )
                    break
            if not _line_has_secret_placeholder(line):
                for kind, pattern, _label in SECRET_PATTERNS:
                    if pattern.search(line):
                        errors.append(
                            f"secret pattern ({kind}) in .agent file: {shown}:{line_no}"
                        )
                        break
                else:
                    pass
                if errors and errors[-1].endswith(f"{shown}:{line_no}"):
                    break
            # The graduated-lesson RFC1918 exemption above covers IP
            # literals only. An email literal on the same line is a
            # DIFFERENT, independent leak and must still be caught --
            # deliberately NOT gated by operational_evidence_exempt/has_private_ip.
            for match in EMAIL_LITERAL_RE.finditer(line):
                email = match.group(0)
                domain = email.rsplit("@", 1)[1].casefold()
                if domain in AGENT_EMAIL_LITERAL_ALLOWED_DOMAINS:
                    continue
                errors.append(
                    f"private/unclassified email literal in .agent file: {shown}:{line_no}"
                )
                break
            else:
                continue
            break
    return errors


def scan_personal_paths(
    root: Path,
    files: list[str],
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Block absolute /Users/<name>/ or /home/<name>/ paths in tracked files.

    Workstation paths in committed files are an OpSec leak (developer name,
    directory layout, sometimes machine hostname). They also break portability.
    Use ~, $REPO_ROOT, or <workspace> placeholders instead.
    """
    show = _shower(root, redactor)
    errors: list[str] = []
    for rel in files:
        if rel in PERSONAL_PATH_EXCEPTIONS:
            continue
        path = root / rel
        if not path.is_file() or is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            m = PERSONAL_PATH_PATTERN.search(line)
            if not m:
                continue
            # group(1) = Unix/Linux username; group(2) = Windows username
            username = m.group(1) or (m.group(2) if m.lastindex and m.lastindex >= 2 else None)
            if username and username in PERSONAL_PATH_PLACEHOLDERS:
                continue
            errors.append(
                f"personal absolute path in tracked file: {show(rel)}:{line_no}: "
                f"matched {m.group(0)!r} — use $HOME/, %USERPROFILE%\\, or $REPO_ROOT"
            )
            break
    return errors


def scan_bidi_controls(
    root: Path,
    files: list[str],
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Block Unicode BiDi control characters (Trojan-Source defense).

    These invisible characters can reorder source code so the rendered
    text differs from the parsed AST. CVE-2021-42574.
    """
    show = _shower(root, redactor)
    errors: list[str] = []
    for rel in files:
        if rel in BIDI_CONTROL_EXCEPTIONS:
            continue
        path = root / rel
        if not path.is_file() or is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            for ch, name in BIDI_CONTROL_CHARS.items():
                if ch in line:
                    errors.append(
                        f"BiDi control char in tracked file: {show(rel)}:{line_no}: "
                        f"U+{ord(ch):04X} ({name})"
                    )
                    break
            else:
                continue
            break
    return errors


def scan_mojibake(
    root: Path,
    files: list[str],
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Block UTF-8 mojibake byte pairs in tracked text (LINT-007)."""
    show = _shower(root, redactor)
    errors: list[str] = []
    for rel in files:
        path = root / rel
        if not path.is_file() or is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            match = MOJIBAKE_RE.search(line)
            if match:
                errors.append(
                    f"UTF-8 mojibake in tracked file: {show(rel)}:{line_no}: "
                    f"U+{ord(match.group()[0]):04X} mis-decoded sequence "
                    "(see docs/LESSONS.md 2026-06-10 / CIDF LINT-007)"
                )
                break
    return errors


def check_private_generated_tracking(
    files: list[str],
    root: Path | None = None,
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Report each tracked path that is a private or generated config file."""
    show = _shower(root, redactor)
    return [
        f"private/generated config is tracked: {show(rel)}"
        for rel in files
        if rel in PRIVATE_GENERATED_TRACKED
    ]


def check_generated_artifact_tracking(
    files: list[str],
    root: Path | None = None,
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Report tracked paths that match a generated-artifact pattern, minus exceptions."""
    show = _shower(root, redactor)
    errors: list[str] = []
    for rel in files:
        if rel in GENERATED_ARTIFACT_EXCEPTIONS:
            continue
        if any(fnmatch.fnmatch(rel, pattern) for pattern in GENERATED_ARTIFACT_PATTERNS):
            errors.append(f"generated artifact is tracked: {show(rel)}")
    return errors


def _line_has_secret_placeholder(line: str) -> bool:
    """Return True when the line holds one of the SECRET_PLACEHOLDER_MARKERS."""
    return any(marker in line for marker in SECRET_PLACEHOLDER_MARKERS)


def scan_tracked_secrets(
    root: Path,
    files: list[str],
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Block committed API keys, bot tokens, private keys, and similar secrets."""
    show = _shower(root, redactor)
    errors: list[str] = []
    for rel in files:
        if rel in SECRET_PATTERN_EXCEPTIONS:
            continue
        path = root / rel
        if not path.is_file() or is_binary(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            for kind, pattern, label in SECRET_PATTERNS:
                if isinstance(pattern, PhoneNumberPattern):
                    detected = pattern.search(line) is not None
                else:
                    detected = any(not _line_has_secret_placeholder(match.group()) for match in pattern.finditer(line))
                if detected:
                    errors.append(
                        f"tracked secret pattern ({kind}): {show(rel)}:{line_no} — {label}; "
                        "use ${env:VAR} placeholders or move to .env"
                    )
                    break
            else:
                continue
            break
    return errors


def check_git_internal_junk(
    root: Path, redactor: private_literal_gate.PathRedactor | None = None
) -> list[str]:
    """Report macOS ``.DS_Store`` files found inside ``.git/refs``."""
    show = _shower(root, redactor)
    git_dir = root / ".git"
    refs_dir = git_dir / "refs"
    if not refs_dir.exists():
        return []
    return [
        f"macOS metadata file inside git refs: {show(str(path.relative_to(root)))}"
        for path in refs_dir.rglob(".DS_Store")
    ]


def check_identity(root: Path, registry: private_literal_gate.Registry | None = None) -> list[str]:
    """Check the configured git identity against the approved or private-registry identities.

    ``registry`` is the caller's snapshot (loaded once here when omitted).
    In GitHub Actions with no identity set the check passes. Returns an error list.
    """
    name = run_git(root, "config", "user.name").stdout.strip()
    email = run_git(root, "config", "user.email").stdout.strip()
    if os.getenv("GITHUB_ACTIONS") == "true" and not name and not email:
        return []
    identities = set(APPROVED_IDENTITIES)
    snapshot = registry or private_literal_gate.load_registry(root)
    private_emails = {value.casefold() for value in snapshot.get("owner_gmail")}
    private_names = [value.casefold() for value in snapshot.get("owner_name")]
    # Backward compatible: if no owner_name is configured, fall back to the
    # prior hardcoded "cyre" pairing rather than silently rejecting every
    # private-email identity for configs that never set owner_name.
    name_tokens = private_names or ["cyre"]
    private_identity_ok = (
        email.casefold() in private_emails
        and any(token in name.casefold() for token in name_tokens)
    )
    if (name, email) not in identities and not private_identity_ok:
        expected = " or ".join(f"{n} <{e}>" for n, e in sorted(APPROVED_IDENTITIES))
        return [
            "git identity mismatch: "
            f"found {name or '<unset>'} <{email or '<unset>'}>; "
            f"expected {expected}"
        ]
    return []


def _classify_prohibited_address(token: str) -> str | None:
    """Return rfc1918, loopback, ula, or cgnat when token is a prohibited literal."""
    try:
        addr = ipaddress.ip_address(token)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return "loopback"
    if isinstance(addr, ipaddress.IPv4Address) and addr in _PROHIBITED_CGNAT_NET:
        return "cgnat"
    if any(addr in net for net in _PROHIBITED_RFC1918_NETS):
        return "rfc1918"
    if isinstance(addr, ipaddress.IPv6Address) and addr in _PROHIBITED_ULA_NET:
        return "ula"
    return None


def _parsed_address_token(raw: str) -> str | None:
    """Return a complete address literal, or None when the candidate is not one.

    Bracketed IPv6 drops the brackets and any trailing port. A bare token is
    parsed whole first, so a compressed address is not split on its last
    hextet. Only a token ipaddress rejects is retried with a trailing ``:port``
    removed (``192.168.0.1:8080``).
    """
    token = raw
    if token.startswith("[") and "]" in token:
        token = token[1:token.index("]")]
    try:
        ipaddress.ip_address(token)
    except ValueError:
        host, sep, port = token.rpartition(":")
        if not sep or not port.isdigit() or not host or host.endswith(":"):
            return None
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return None
        return host
    return token


def _prohibited_classes_in_text(text: str) -> list[str]:
    """Return the distinct prohibited address classes found in ``text``, in first-seen order."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _STAGED_ADDRESS_TOKEN_RE.finditer(text):
        token = _parsed_address_token(match.group())
        if token is None:
            continue
        kind = _classify_prohibited_address(token)
        if kind and kind not in seen:
            seen.add(kind)
            found.append(kind)
    return found


def _apply_diff_file_header(raw: str, prefix: str = "b/") -> str | None:
    """Return the complete path from a ``+++`` header, or None for /dev/null.

    Git quotes the spelling (C-style escapes) and appends a tab after names it must pad. One
    trailing tab is dropped, the quoting is decoded to bytes, and only then is ``prefix`` removed.
    A malformed quoted header raises ValueError.
    """
    spelled = raw[4:]
    if spelled.endswith("\t"):
        spelled = spelled[:-1]
    if spelled == "/dev/null":
        return None
    path = decode_git_path(spelled)
    if path.startswith(prefix):
        path = path[len(prefix) :]
    return path


def _iter_staged_added_lines(diff_text: str):
    """Yield (path, new_line_no, line_text) for added lines in a cached diff.

    ``+++`` is a file header only before the first hunk. Inside a hunk an
    added line whose text starts with ``++`` is also ``+++...`` in the patch
    and must be scanned as content. The header path is decoded before use; a malformed
    quoted header raises ValueError.
    """
    rel: str | None = None
    new_line: int | None = None
    in_hunk = False
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            rel = None
            new_line = None
            in_hunk = False
            continue
        if raw.startswith("@@"):
            in_hunk = True
            match = _HUNK_NEW_START_RE.search(raw)
            new_line = int(match.group(1)) if match else None
            continue
        if in_hunk:
            if rel is None or new_line is None:
                continue
            if raw.startswith("+"):
                yield rel, new_line, raw[1:]
                new_line += 1
            elif raw.startswith("-") or raw.startswith("\\"):
                continue
            else:
                new_line += 1
            continue
        if raw.startswith("+++ "):
            rel = _apply_diff_file_header(raw, "b/")


def _address_scan_diff_spec(
    diff_base: str | None,
    diff_head: str | None,
) -> tuple[list[str], str] | str:
    """Return ``(git diff args, finding location)`` or an error string.

    No endpoints means the index (``--cached``), which pre-commit uses.
    Both endpoints mean the three-dot range CI passes for a pull request.
    """
    if (diff_base is None) != (diff_head is None):
        return "diff base and head must both be set"
    if diff_base is None:
        return ["--cached"], "staged file"
    if (
        not diff_base
        or not diff_head
        or diff_base.startswith("-")
        or diff_head.startswith("-")
    ):
        return "diff refs must be non-empty and must not start with '-'"
    return [f"{diff_base}...{diff_head}"], "commit range"


def scan_staged_prohibited_address_literals(
    root: Path,
    *,
    diff_base: str | None = None,
    diff_head: str | None = None,
    redactor: private_literal_gate.PathRedactor | None = None,
) -> list[str]:
    """Block prohibited address literals on added lines.

    Default is ``git diff --cached`` so pre-commit ignores unstaged overlay
    drift. CI passes ``diff_base`` and ``diff_head`` to scan the pull-request
    range, because a CI checkout has an empty index. Error text names the
    path, line, and address class, never the literal.
    """
    show = _shower(root, redactor)
    spec = _address_scan_diff_spec(diff_base, diff_head)
    if isinstance(spec, str):
        return [f"prohibited private-range scan failed: {spec}"]
    diff_args, where = spec
    proc = run_git_bytes(
        root,
        "diff",
        *diff_args,
        "-U0",
        "--no-color",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--diff-filter=ACMRT",
    )
    if proc.returncode != 0:
        detail = _decode_git_bytes(proc.stderr).strip() or "git diff failed"
        return [f"prohibited private-range scan failed: {detail}"]
    errors: list[str] = []
    reported: set[tuple[str, int, str]] = set()
    try:
        for rel, line_no, line in _iter_staged_added_lines(_decode_git_bytes(proc.stdout)):
            if rel in _PROHIBITED_ADDRESS_SCAN_EXCEPTIONS:
                continue
            for kind in _prohibited_classes_in_text(line):
                key = (rel, line_no, kind)
                if key in reported:
                    continue
                reported.add(key)
                errors.append(
                    f"prohibited private-range literal ({kind}) in {where}: {show(rel)}:{line_no}"
                )
    except ValueError as exc:
        return [f"prohibited private-range scan failed: unreadable diff header ({exc})"]
    return errors


def check_workflow_permissions(
    root: Path, redactor: private_literal_gate.PathRedactor | None = None
) -> list[str]:
    """Report workflows that use a write marker but declare no explicit write permission."""
    show = _shower(root, redactor)
    errors: list[str] = []
    workflow_dir = root / ".github" / "workflows"
    if not workflow_dir.exists():
        return errors
    for path in sorted(workflow_dir.glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        needs_write = any(marker in text for marker in WORKFLOW_WRITE_MARKERS)
        if not needs_write:
            continue
        rel = path.relative_to(root)
        if (
            "contents: write" not in text
            and "pull-requests: write" not in text
            and "issues: write" not in text
        ):
            errors.append(f"workflow may write but lacks explicit write permission: {show(str(rel))}")
    return errors


def private_literal_registry_errors(
    root: Path, registry: private_literal_gate.Registry | None = None
) -> list[str]:
    """Return the shared registry decision as hygiene errors (one parse per decision).

    ``registry_decision`` is the single rule the CLI gate uses: a syntax error in a supplied
    registry, or an unreadable explicit one, is an error even when the gate is not required;
    an absent or empty optional registry (and unprovisioned fork CI) is not. The marker
    (``is_required``) decides only the absent/empty/incomplete cases.
    """
    reg = registry or private_literal_gate.load_registry(root)
    ok, message = private_literal_gate.registry_decision(
        reg, required=private_literal_gate.is_required(), root=root
    )
    return [] if ok else [message]


def _render_status_record(record: StatusRecord, show) -> str:
    """Render one status record: the redactor applied to each complete path, then the arrow."""
    if record.xy == "##":
        return f"## {show(record.path)}"
    if record.orig is not None:
        return f"{record.xy} {show(record.orig)} -> {show(record.path)}"
    return f"{record.xy} {show(record.path)}"


def report_status(
    root: Path, redactor: private_literal_gate.PathRedactor | None = None
) -> list[str]:
    """Return informational lines: ``git status --porcelain=v1 -z --branch`` and shallow-clone state.

    Reads NUL-delimited records so a filename is never split on arrow text or matched in Git's
    quoted spelling. The branch name and every complete path (both rename endpoints) go through
    the redactor before the arrow or status code is added. A git or parse failure raises
    RuntimeError (fail closed: never a clean-looking line).
    """
    show = _shower(root, redactor)
    status = run_git_bytes(root, "status", "--porcelain=v1", "-z", "--branch")
    if status.returncode != 0:
        raise RuntimeError(f"git status failed: {show(_decode_git_bytes(status.stderr).strip())}")
    try:
        records = parse_status_z(status.stdout)
    except ValueError as exc:
        raise RuntimeError(f"git status output unreadable: {exc}") from exc
    warnings = ["\n".join(_render_status_record(r, show) for r in records)]
    shallow = run_git(root, "rev-parse", "--is-shallow-repository")
    if shallow.returncode == 0:
        warnings.append(f"shallow={shallow.stdout.strip()}")
    return warnings


def _printable(text: str) -> str:
    """Escape control characters and undecodable bytes so a hostile name cannot forge output lines."""
    out: list[str] = []
    for char in text:
        code = ord(char)
        if 0xDC80 <= code <= 0xDCFF:
            out.append(f"\\x{code - 0xDC00:02x}")
        elif char in "\n\r\t":
            out.append(char.encode("unicode_escape").decode("ascii"))
        elif char.isprintable():
            out.append(char)
        else:
            out.append(char.encode("unicode_escape").decode("ascii"))
    return "".join(out)


def main() -> int:
    """Run every hygiene check on the repository root; print results and return the exit code."""
    parser = argparse.ArgumentParser(description="Repo hygiene guard for Perpetua-Tools")
    parser.add_argument("repo", nargs="?", default=".", help="repository root")
    parser.add_argument(
        "--address-diff-base",
        default=None,
        help="base ref for the prohibited-address scan (CI); omit to scan the index",
    )
    parser.add_argument(
        "--address-diff-head",
        default=None,
        help="head ref for the prohibited-address scan (CI); required with --address-diff-base",
    )
    args = parser.parse_args()
    # A console or pipe encoding (cp1252 on Windows) may not hold a tracked name.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")

    root = Path(args.repo).resolve()
    try:
        files = tracked_files(root)
    except RuntimeError as exc:
        print(f"ERROR: cannot enumerate tracked files: {_printable(str(exc))}", file=sys.stderr)
        return 1
    # One snapshot per invocation: validation, matching and redaction all use this object.
    registry = private_literal_gate.load_registry(root)
    redactor = private_literal_gate.PathRedactor(registry)
    print(
        f"private-literal registry: {private_literal_gate.registry_status(registry)}",
        file=sys.stderr,
    )

    errors: list[str] = []
    errors.extend(private_literal_registry_errors(root, registry))
    errors.extend(check_identity(root, registry))
    errors.extend(check_unscannable_names(files, root, redactor))
    errors.extend(scan_forbidden_identity(root, files, redactor))
    errors.extend(scan_personal_paths(root, files, redactor))
    errors.extend(scan_bidi_controls(root, files, redactor))
    errors.extend(scan_mojibake(root, files, redactor))
    errors.extend(scan_tracked_secrets(root, files, redactor))
    errors.extend(check_private_generated_tracking(files, root, redactor))
    errors.extend(check_generated_artifact_tracking(files, root, redactor))
    errors.extend(check_git_internal_junk(root, redactor))
    errors.extend(check_workflow_permissions(root, redactor))
    errors.extend(scan_private_verboten_literals(root, files, redactor, registry))
    errors.extend(scan_agent_private_surface(root, files, redactor, registry))
    errors.extend(
        scan_staged_prohibited_address_literals(
            root,
            diff_base=args.address_diff_base,
            diff_head=args.address_diff_head,
            redactor=redactor,
        )
    )

    try:
        status_lines = report_status(root, redactor)
    except RuntimeError as exc:
        errors.append(str(exc))
        status_lines = []
    for line in status_lines:
        print(f"INFO: {line}")

    if errors:
        for error in errors:
            print(f"ERROR: {_printable(error)}", file=sys.stderr)
        return 1

    print("OK: repo hygiene checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
