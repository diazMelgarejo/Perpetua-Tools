"""The human gate this v1 runtime owns.

A much smaller port of ``phylax.human_gate`` (oramasys/phylax pull request 33). It keeps these rules:

* the operator is shown the exact change, and approves only that change;
* the gate gathers the confirmation itself: no caller passes in a phrase, a proof or a verifier, and nothing
  can be installed or configured to answer instead;
* anything it cannot confirm is refused.

v1 and v2 are separate systems (operator decision, 2027-01-01). In v1, Perpetua-Tools verifies approvals and owns
its registry and revocation state, and keeps doing so after v2 reaches parity. In v2, Phylax does that with its
own. Neither accepts the other's keys, state, proofs or arming records.

Two ways to confirm. At the interactive terminal the operator types the phrase. A portal asks for the pop-up,
which exists only on a Mac. On a Mac both end in the same step: a prompt naming the change, which Touch ID or the
account password answers, and a signature over the record by a key held in the machine's Secure Enclave. A reader
believes a record only if that signature verifies, so a hand-written one carries no authority.

Not ported: the action registry and the one-use receipt ledger. Other proofs (a security key, a phone, Windows
Hello, a GitHub ceremony) are not implemented here. Off macOS nothing is signed: terminal and phrase only.

Limit: this stops hand-written records and stand-ins, not hostile code. The public key file belongs to this
account, so code running as the operator can swap it for a key of its own, change these functions, or use the
provider's credential directly. Only an authority kept apart from this account stops that.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path

PHRASE = "I read the provider Billing page myself"
PROMPT_SECONDS = 120
# One file, so the pair appears and changes in one step: {"handle": ..., "public_key": ...}. The handle is opaque:
# only this Mac's Secure Enclave can use it, and only after the prompt.
KEY_FILE = "approval-key.json"
_MAX_LINE = 512
_SWIFTC = "/usr/bin/swiftc"  # by absolute path, with a minimal environment, so no caller picks what authenticates
_OPENSSL = "/usr/bin/openssl"
_PROGRAM = "Perpetua Tools"  # macOS names the prompt after the program file
_BUILD_SECONDS = 90
_KEY_EXISTS = "refused: an approval key already exists; pass --replace to make a new one"
# Compiled from standard input into a private folder for each question and removed after it, so no program waits on
# disk to be replaced. Arguments: "create" reason, or "sign" reason handle payload.
_SIGNER = f"""import CryptoKit
import Foundation
import LocalAuthentication
import Security

let arguments = Array(CommandLine.arguments.dropFirst())
guard arguments.count >= 2, !arguments[1].isEmpty else {{ exit(2) }}
let context = LAContext()
var problem: NSError?
guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &problem) else {{ exit(3) }}
let done = DispatchSemaphore(value: 0)
var approved = false
context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: arguments[1]) {{ success, _ in
    approved = success
    done.signal()
}}
if done.wait(timeout: .now() + {PROMPT_SECONDS}) != .success {{
    context.invalidate()
    exit(4)
}}
guard approved else {{ exit(1) }}
do {{
    if arguments[0] == "create" {{
        var failure: Unmanaged<CFError>?
        guard let access = SecAccessControlCreateWithFlags(
            nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly, [.privateKeyUsage, .userPresence], &failure)
        else {{ exit(5) }}
        let key = try SecureEnclave.P256.Signing.PrivateKey(accessControl: access)
        print(key.dataRepresentation.base64EncodedString())
        print(key.publicKey.pemRepresentation)
    }} else if arguments[0] == "sign", arguments.count == 4,
              let handle = Data(base64Encoded: arguments[2]), let message = Data(base64Encoded: arguments[3]) {{
        // the context that just authenticated: signing asks nothing more
        let key = try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: handle, authenticationContext: context)
        print(try key.signature(for: message).derRepresentation.base64EncodedString())
    }} else {{
        exit(2)
    }}
}} catch {{
    exit(6)
}}
"""


class HumanGateRefused(ValueError):
    """The change was not confirmed by the operator."""


def is_interactive() -> bool:
    """True when both input and output are a terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def device_owner_required() -> bool:
    """True where the system can ask the account owner to prove it and sign: macOS."""
    return sys.platform == "darwin"


def require_plain(change: Sequence[str]) -> None:
    """Refuse lines that could show the operator something other than what is approved: line breaks, terminal
    escapes, direction overrides and other unprintable characters, or a line too long to read."""
    if any(not line.isprintable() or len(line) > _MAX_LINE for line in change):
        raise HumanGateRefused("refused: the change must be shown as short plain lines")


def confirm_at_terminal(change: Sequence[str], payload: bytes = b"", key_dir: Path | None = None) -> str:
    """Show the change and return only if the operator types the phrase for it, and on a Mac then signs ``payload``
    at the prompt. Returns the signature, or "" where nothing can be signed."""
    require_plain(change)
    if not is_interactive():
        raise HumanGateRefused("refused: this change is confirmed only at an interactive terminal")
    handle = _enrolled_handle(key_dir) if device_owner_required() else None  # refuse before asking anything
    for line in change:
        print(line)
    try:
        typed = input(f'Type exactly "{PHRASE}" to attest: ')
    except EOFError:
        typed = ""
    if typed != PHRASE:
        raise HumanGateRefused("refused: the typed confirmation did not match")
    return "" if handle is None else _sign(change, payload, handle)


def confirm_at_popup(change: Sequence[str], payload: bytes = b"", key_dir: Path | None = None) -> str:
    """Return the signature over ``payload`` only if the account owner approves a prompt naming this change."""
    require_plain(change)
    if sys.platform != "darwin":
        raise HumanGateRefused("refused: the authentication pop-up exists only on macOS; confirm at the terminal")
    return _sign(change, payload, _enrolled_handle(key_dir))


def enrol_approval_key(key_dir: Path | None, replace: bool = False) -> None:
    """Make this Mac's approval key, once the account owner approves. Replacing one must be asked for."""
    if not device_owner_required() or key_dir is None:
        raise HumanGateRefused("refused: an approval key exists only on macOS")
    if (key_dir / KEY_FILE).exists() and not replace:
        raise HumanGateRefused(_KEY_EXISTS)
    output = _run_signer(["create", f'create the approval key that records "{PHRASE}"'])
    handle, _, public = output.partition("\n")
    public = public.strip() + "\n"
    if not (_decoded(handle) and public.startswith("-----BEGIN PUBLIC KEY-----\n")
            and public.endswith("-----END PUBLIC KEY-----\n")):
        raise HumanGateRefused("refused: the signer did not return a usable key")
    _publish_key(key_dir, json.dumps({"handle": handle, "public_key": public}) + "\n", replace)


@contextmanager
def approval_key_lock(key_dir: Path) -> Iterator[None]:
    """Serialize key publication and signed attestation commits on this host."""
    from orchestrator.provider_limits import ATTESTATION_LOCK_SECONDS, _file_lock_module

    locks = _file_lock_module()
    stack = ExitStack()
    try:
        key_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        stack.enter_context(locks.locked(key_dir / ".approval-key.lock", ATTESTATION_LOCK_SECONDS))
    except locks.LockTimeout:
        stack.close()
        raise HumanGateRefused("refused: approval key is busy; nothing changed") from None
    except OSError:
        stack.close()
        raise HumanGateRefused("refused: the approval key storage is unavailable") from None
    with stack:
        yield


def _publish_key(key_dir: Path, text: str, replace: bool) -> None:
    """Publish an approved key under the same lock as signed record installation."""
    try:
        with approval_key_lock(key_dir):
            _publish_key_locked(key_dir, text, replace)
    except OSError:
        raise HumanGateRefused("refused: the approval key storage is unavailable") from None


def _publish_key_locked(key_dir: Path, text: str, replace: bool) -> None:
    """Make ``text`` the approval key file in one step, or leave what was there. Without ``replace`` an existing
    file wins, even one that appeared while the operator was being asked."""
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(dir=str(key_dir), prefix=f".{KEY_FILE}.")  # created 0600
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, key_dir / KEY_FILE)
        else:
            os.link(temporary, key_dir / KEY_FILE)  # fails if the name is taken
    except FileExistsError:
        raise HumanGateRefused(_KEY_EXISTS) from None
    except OSError:
        raise HumanGateRefused("refused: the approval key could not be saved; nothing changed") from None
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                logging.getLogger(__name__).warning("Could not remove approval key staging file")


def _enrolled_key(key_dir: Path | None) -> tuple[str, str] | None:
    """The enrolled (handle, public key), or None when the file is absent, unreadable or not a complete pair."""
    try:
        record = json.loads((key_dir / KEY_FILE).read_text(encoding="utf-8")) if key_dir else None
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    handle, public = record.get("handle"), record.get("public_key")
    if not (isinstance(handle, str) and handle and isinstance(public, str) and public):
        return None
    return handle, public


def signature_is_valid(payload: bytes, signature: object, key_dir: Path) -> bool:
    """True only if ``signature`` over ``payload`` verifies against the enrolled public key."""
    raw = _decoded(signature)
    key = _enrolled_key(key_dir)
    if raw is None or key is None:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="pt-verify-") as folder:
            signed, message = Path(folder) / "signature", Path(folder) / "payload"
            public = Path(folder) / "public.pem"
            public.write_text(key[1], encoding="utf-8")
            signed.write_bytes(raw)
            message.write_bytes(payload)
            done = subprocess.run(
                [_OPENSSL, "dgst", "-sha256", "-verify", str(public), "-signature", str(signed), str(message)],
                capture_output=True, check=False, timeout=15, env={"PATH": "/usr/bin:/bin"},
            )
    except (OSError, UnicodeEncodeError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.strip() == b"Verified OK"


def _decoded(text: object) -> bytes | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError):
        return None


def _enrolled_handle(key_dir: Path | None) -> str:
    key = _enrolled_key(key_dir)
    if key is None:
        raise HumanGateRefused(
            "refused: this Mac has no approval key; run: python3 -m orchestrator.provider_limits enroll")
    return key[0]


def _sign(change: Sequence[str], payload: bytes, handle: str) -> str:
    # macOS shows '"Perpetua Tools" is trying to <reason>.'
    reason = f'approve paid spending and confirm: "{PHRASE}"\n\n' + "\n".join(change)
    signature = _run_signer(["sign", reason, handle, base64.b64encode(payload).decode("ascii")]).strip()
    if _decoded(signature) is None:
        raise HumanGateRefused("refused: Touch ID or password confirmation was not given")
    return signature


def _run_signer(arguments: list[str]) -> str:
    """Build the prompt program, run it once, and return what it printed. Anything but success is a refusal."""
    if sys.platform != "darwin":
        raise HumanGateRefused("refused: the authentication prompt exists only on macOS")
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PYTEST_VERSION"):
        raise HumanGateRefused("refused: a test is running, so nobody is asked to authenticate")
    environment = {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")}
    try:
        with tempfile.TemporaryDirectory(prefix="pt-approval-") as folder:  # readable by this account only
            program = os.path.join(folder, _PROGRAM)
            built = subprocess.run(
                [_SWIFTC, "-o", program, "-"], input=_SIGNER, capture_output=True, text=True, check=False,
                timeout=_BUILD_SECONDS, env=environment,
            )
            if built.returncode != 0:
                raise HumanGateRefused("refused: the authentication prompt could not be shown")
            done = subprocess.run(
                [program, *arguments], capture_output=True, text=True, check=False, timeout=PROMPT_SECONDS + 30,
                env=environment,
            )
    except (OSError, subprocess.SubprocessError):
        raise HumanGateRefused("refused: the authentication prompt could not be shown") from None
    if done.returncode != 0:
        raise HumanGateRefused("refused: Touch ID or password confirmation was not given")
    return done.stdout
