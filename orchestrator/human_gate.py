"""The human gate this legacy runtime keeps until it moves to Phylax.

A much smaller port of ``phylax.human_gate`` (oramasys/phylax pull request 33). It keeps these rules:

* the operator is shown the exact change, and approves only that change;
* the gate gathers the confirmation itself: no caller passes in a phrase, a proof or a verifier, and nothing
  can be installed or configured to answer instead;
* anything it cannot confirm is refused.

Two ways to confirm, both asking the operator to type the phrase: at the interactive terminal, or in a macOS
pop-up with a text box, which is what a portal asks for. The pop-up appears on the Mac that runs this code.

Not ported: the action registry, device and web verifiers, the one-use receipt ledger and signed receipts. A
proof tied to a person (Touch ID, a security key, a GitHub ceremony) belongs in Phylax, not here.

Limit: this stops shortcuts, not a hostile program. The phrase is not a secret: a program that can type into a
terminal or, with the macOS accessibility permission, into the pop-up can answer it, and code running as the
operator can replace these functions or write the state files.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence

PHRASE = "I read the provider Billing page myself"
POPUP_SECONDS = 120
_MAX_LINE = 512
_OSASCRIPT = "/usr/bin/osascript"  # by absolute path, so no search path chooses what shows the dialog
# The message arrives as an argument, never as part of the script. Cancel is the default button.
_DIALOG = f"""on run argv
    set reply to display dialog (item 1 of argv) default answer "" with title "Operator approval" ¬
        buttons {{"Cancel", "Approve"}} default button "Cancel" cancel button "Cancel" with icon caution ¬
        giving up after {POPUP_SECONDS}
    if gave up of reply then error number -128
    return text returned of reply
end run
"""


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


def confirm_at_popup(change: Sequence[str]) -> None:
    """Show the change in a pop-up and return only if the operator types the phrase into its text box."""
    require_plain(change)
    typed = _ask_in_popup("\n".join((*change, "", f'Type exactly "{PHRASE}" to approve:')))
    if typed != PHRASE:
        raise HumanGateRefused("refused: the typed confirmation did not match")


def _ask_in_popup(message: str) -> str:
    if sys.platform != "darwin":
        raise HumanGateRefused("refused: the pop-up exists only on macOS; confirm at the terminal")
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PYTEST_VERSION"):
        raise HumanGateRefused("refused: a test is running, so no pop-up is shown")
    try:
        done = subprocess.run(
            [_OSASCRIPT, "-", message], input=_DIALOG, capture_output=True, text=True, check=False,
            timeout=POPUP_SECONDS + 10, env={"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")},
        )
    except (OSError, subprocess.SubprocessError):
        raise HumanGateRefused("refused: the pop-up could not be shown") from None
    if done.returncode != 0:
        raise HumanGateRefused("refused: the pop-up was cancelled, timed out or could not be shown")
    return done.stdout.removesuffix("\n")
