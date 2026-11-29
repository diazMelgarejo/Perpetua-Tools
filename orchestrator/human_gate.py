"""The human gate this legacy runtime keeps until it moves to Phylax.

A much smaller port of ``phylax.human_gate`` (oramasys/phylax pull request 33). It keeps these rules:

* the operator is shown the exact change, and approves only that change;
* the gate gathers the confirmation itself: no caller passes in a phrase, a proof or a verifier, and nothing
  can be installed or configured to answer instead;
* anything it cannot confirm is refused.

Two ways to confirm. At the interactive terminal the operator types the phrase; on a Mac they must then also
pass Touch ID or enter their account password. A portal asks for the pop-up: the same macOS prompt, which names
the phrase and the change, and exists only on a Mac. The prompt appears on the Mac that runs this code.

Not ported: the action registry, the one-use receipt ledger and signed receipts. Other proofs (a security key,
a phone, Windows Hello, a GitHub ceremony) belong in Phylax, not here.

Limit: this stops shortcuts and stand-ins, not hostile code. Off macOS the phrase is the only check, and a
program with a terminal can type it. Anywhere, code running as the operator can replace these functions or write
the state files; only an authority kept apart from this account stops that.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence

PHRASE = "I read the provider Billing page myself"
PROMPT_SECONDS = 120
_MAX_LINE = 512
_SWIFTC = "/usr/bin/swiftc"  # by absolute path, with a minimal environment, so no caller picks what authenticates
_PROGRAM = "Perpetua Tools"  # macOS names the prompt after the program file
_BUILD_SECONDS = 90
# Compiled from standard input into a private folder for each question and removed after it, so no program waits on
# disk to be replaced. The text to show arrives as an argument.
_AUTHENTICATE = f"""import Foundation
import LocalAuthentication

let reason = CommandLine.arguments.dropFirst().joined(separator: " ")
let context = LAContext()
var problem: NSError?
guard !reason.isEmpty, context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &problem) else {{ exit(3) }}
let done = DispatchSemaphore(value: 0)
var approved = false
context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) {{ success, _ in
    approved = success
    done.signal()
}}
if done.wait(timeout: .now() + {PROMPT_SECONDS}) != .success {{
    context.invalidate()
    exit(4)
}}
if approved {{ print("approved") }}
exit(approved ? 0 : 1)
"""


class HumanGateRefused(ValueError):
    """The change was not confirmed by the operator."""


def is_interactive() -> bool:
    """True when both input and output are a terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def device_owner_required() -> bool:
    """True where the system can ask the account owner to prove it: macOS."""
    return sys.platform == "darwin"


def require_plain(change: Sequence[str]) -> None:
    """Refuse lines that could show the operator something other than what is approved: line breaks, terminal
    escapes, direction overrides and other unprintable characters, or a line too long to read."""
    if any(not line.isprintable() or len(line) > _MAX_LINE for line in change):
        raise HumanGateRefused("refused: the change must be shown as short plain lines")


def confirm_at_terminal(change: Sequence[str]) -> None:
    """Show the change and return only if the operator types the phrase for it, and on a Mac then authenticates.
    Nothing is returned to reuse."""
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
    if device_owner_required():
        _authenticate_owner(change)


def confirm_at_popup(change: Sequence[str]) -> None:
    """Return only if the account owner passes Touch ID or the password at a prompt naming this change."""
    require_plain(change)
    _authenticate_owner(change)


def _authenticate_owner(change: Sequence[str]) -> None:
    if sys.platform != "darwin":
        raise HumanGateRefused("refused: the authentication pop-up exists only on macOS; confirm at the terminal")
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PYTEST_VERSION"):
        raise HumanGateRefused("refused: a test is running, so nobody is asked to authenticate")
    # macOS shows '"Perpetua Tools" is trying to <reason>.'
    reason = f'approve paid spending and confirm: "{PHRASE}"\n\n' + "\n".join(change)
    environment = {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")}
    try:
        with tempfile.TemporaryDirectory(prefix="pt-approval-") as folder:  # readable by this account only
            program = os.path.join(folder, _PROGRAM)
            built = subprocess.run(
                [_SWIFTC, "-o", program, "-"], input=_AUTHENTICATE, capture_output=True, text=True, check=False,
                timeout=_BUILD_SECONDS, env=environment,
            )
            if built.returncode != 0:
                raise HumanGateRefused("refused: the authentication prompt could not be shown")
            done = subprocess.run(
                [program, reason], capture_output=True, text=True, check=False, timeout=PROMPT_SECONDS + 30,
                env=environment,
            )
    except (OSError, subprocess.SubprocessError):
        raise HumanGateRefused("refused: the authentication prompt could not be shown") from None
    if done.returncode != 0 or done.stdout != "approved\n":
        raise HumanGateRefused("refused: Touch ID or password confirmation was not given")
