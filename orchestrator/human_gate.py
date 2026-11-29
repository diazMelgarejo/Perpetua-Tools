"""The human gate this legacy runtime keeps until it moves to Phylax.

A much smaller port of ``phylax.human_gate`` (oramasys/phylax pull request 33). It keeps these rules:

* the operator is shown the exact change, and approves only that change;
* no caller of a write passes in a phrase, a proof or a verifier;
* anything it cannot confirm is refused.

Two ways to confirm. At the operator's interactive terminal, the gate asks for the phrase itself. From a portal,
the caller passes only an opaque evidence reference, and the verifier the portal installed once at startup must
answer exactly True for that reference and that exact change. No verifier ships here, so until a portal installs
one only the terminal can approve. Each reference approves once. The verifier is responsible for authenticating
the operator and for refusing stale evidence.

Not ported: the action registry, the one-use receipt ledger and signed receipts. Build real device or web
verifiers in Phylax; here a portal only plugs one in.

Limit: this stops shortcuts, not a hostile program. Code running as the operator can still replace these
functions, install a verifier first, drive a terminal, or write the state files.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

PHRASE = "I read the provider Billing page myself"
_MAX_LINE = 512
# Called with change= (the lines shown), digest= (their hash) and evidence=. Only exactly True approves.
PortalVerifier = Callable[..., object]
_portal_verifier: PortalVerifier | None = None


class HumanGateRefused(ValueError):
    """The change was not confirmed by the operator."""


def is_interactive() -> bool:
    """True when both input and output are a terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def require_plain(change: Sequence[str]) -> None:
    """Refuse lines that could show the operator something other than what is approved: line breaks, terminal
    escapes, direction overrides and other unprintable characters, or a line too long to read."""
    if any(not line.isprintable() or len(line) > _MAX_LINE for line in change):
        raise HumanGateRefused("refused: the change must be shown as short plain lines")


def confirm_at_terminal(change: Sequence[str]) -> None:
    """Show the change and return only if the operator types the phrase for it. Nothing is returned to reuse."""
    require_plain(change)
    if not is_interactive():
        raise HumanGateRefused("refused: this change is confirmed only at an interactive terminal")
    for line in change:
        print(line)
    try:
        typed = input(f'Type exactly "{PHRASE}" to attest: ')
    except EOFError:
        typed = ""
    if typed != PHRASE:
        raise HumanGateRefused("refused: the typed confirmation did not match")


def trust_portal_verifier(verifier: PortalVerifier) -> None:
    """Install the portal's verifier. For the portal's own startup code; a second installation is refused."""
    global _portal_verifier
    if _portal_verifier is not None:
        raise HumanGateRefused("refused: a portal verifier is already installed")
    _portal_verifier = verifier


def change_digest(change: Sequence[str]) -> str:
    """The value portal evidence must be bound to: the hash of exactly the lines the operator is shown."""
    return hashlib.sha256(json.dumps(list(change), ensure_ascii=False).encode("utf-8")).hexdigest()


def confirm_from_portal(change: Sequence[str], evidence: str, used: Path) -> None:
    """Return only if the installed verifier accepts this unused evidence for exactly this change."""
    require_plain(change)
    if _portal_verifier is None:
        raise HumanGateRefused("refused: no portal verifier is installed; confirm at the terminal")
    if not isinstance(evidence, str) or not evidence.strip():
        raise HumanGateRefused("refused: a portal evidence reference is required")
    try:
        verified = _portal_verifier(change=tuple(change), digest=change_digest(change), evidence=evidence)
    except Exception:  # its text may carry the evidence or a credential
        raise HumanGateRefused("refused: the portal evidence was not verified") from None
    if verified is not True:
        raise HumanGateRefused("refused: the portal evidence was not verified")
    used.mkdir(parents=True, exist_ok=True)
    marker = used / hashlib.sha256(evidence.encode("utf-8")).hexdigest()
    try:  # atomic: of two writers holding the same evidence, one wins
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        raise HumanGateRefused("refused: this portal evidence was already used") from None
