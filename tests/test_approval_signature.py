"""Where the system can sign (macOS), an approval counts only if the operator's hardware key signed it.

The hardware key is stood in for by a software key made with the same system ``openssl`` that verifies, so every
signature check here is a real one. Nothing is shown and nothing touches the Secure Enclave.
"""
from __future__ import annotations

import base64
import builtins
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from orchestrator import human_gate as hg
from orchestrator import provider_limits as pl

pytestmark = pytest.mark.skipif(not Path("/usr/bin/openssl").is_file(), reason="needs the system openssl")

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
PROVIDER = "wandb-inference"
FACTS = {"plan_is_free": True, "payg_inactive": True, "allowance_remaining": True}


def _openssl(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["/usr/bin/openssl", *args], input=data, capture_output=True, check=True).stdout


class Enclave:
    """Stands in for the signing program: a software P-256 key that signs only when the operator 'touches'."""

    def __init__(self, folder: Path, name: str = "key") -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.private = folder / f"{name}.pem"
        _openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(self.private))
        self.public = _openssl("ec", "-in", str(self.private), "-pubout").decode()
        self.touches = True
        self.asked: list[list[str]] = []

    def sign(self, payload: bytes) -> str:
        return base64.b64encode(_openssl("dgst", "-sha256", "-sign", str(self.private), data=payload)).decode()

    def run(self, arguments: list[str]) -> str:
        self.asked.append(arguments)
        if not self.touches:
            raise hg.HumanGateRefused("refused: Touch ID or password confirmation was not given")
        if arguments[0] == "create":
            return base64.b64encode(b"opaque-handle").decode() + "\n" + self.public
        assert arguments[0] == "sign"
        return self.sign(base64.b64decode(arguments[3])) + "\n"


@pytest.fixture()
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Enclave:
    """A Mac with an operator at the terminal and, until a test enrols it, no approval key."""
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(hg, "device_owner_required", lambda: True)
    monkeypatch.setattr(hg, "is_interactive", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda _prompt="": hg.PHRASE)
    enclave = Enclave(tmp_path / "enclave")
    monkeypatch.setattr(hg, "_run_signer", enclave.run)
    return enclave


def _enrol() -> None:
    hg.enrol_approval_key(pl.approval_key_dir())


def _write(**over) -> Path:
    arguments = {"provider": PROVIDER, "attested_by": "operator", "facts": FACTS, "now": NOW, **over}
    return pl.write_attestation_record(**arguments)


def _record() -> dict:
    return json.loads(pl.attestation_path(PROVIDER).read_text())


def _put(record: dict, provider: str = PROVIDER) -> None:
    path = pl.attestation_path(provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize("confirm_by", ["terminal", "popup"])
def test_a_signed_approval_carries_authority_after_one_question(mac: Enclave, monkeypatch, confirm_by: str) -> None:
    if confirm_by == "popup":
        monkeypatch.setattr(hg.sys, "platform", "darwin")
    _enrol()
    mac.asked.clear()

    _write(confirm_by=confirm_by)

    assert [call[0] for call in mac.asked] == ["sign"], "one prompt both asks and signs"
    assert pl.load_attestation(PROVIDER) == _record() and _record()["signature"]


def test_what_is_signed_is_the_record_and_the_prompt_names_the_change(mac: Enclave) -> None:
    _enrol()
    mac.asked.clear()

    _write()

    _mode, reason, handle, payload = mac.asked[0]
    signed = base64.b64decode(payload)
    assert signed.startswith(b"perpetua-attestation-v1\x00")
    unsigned = {key: value for key, value in _record().items() if key != "signature"}
    assert json.loads(signed.split(b"\x00", 1)[1]) == unsigned
    assert hg.PHRASE in reason and PROVIDER in reason and handle == base64.b64encode(b"opaque-handle").decode()


@pytest.mark.parametrize("kind", ["older-format", "current-format", "empty-signature", "garbage-signature"])
def test_a_hand_written_approval_is_refused(mac: Enclave, kind: str) -> None:
    _enrol()
    _write()
    forged = {key: value for key, value in _record().items() if key != "signature"}
    if kind == "older-format":
        forged = {key: value for key, value in forged.items() if key not in ("epoch", "revocation")}
    if kind == "empty-signature":
        forged["signature"] = ""
    if kind == "garbage-signature":
        forged["signature"] = "not base64!"
    _put(forged)

    assert pl.load_attestation(PROVIDER) is None
    assert pl.attestation_status(pl.load_policy(PROVIDER), pl.load_attestation(PROVIDER), NOW)["ok"] is False


@pytest.mark.parametrize(
    "change",
    [{"attested_at": (NOW + timedelta(days=30)).isoformat()}, {"attested_by": "someone-else"}, {"extra": True}],
    ids=["later-date", "another-name", "added-field"],
)
def test_an_edited_approval_is_refused(mac: Enclave, change: dict) -> None:
    _enrol()
    _write()
    _put({**_record(), **change})

    assert pl.load_attestation(PROVIDER) is None


def test_a_signature_from_another_key_is_refused(mac: Enclave, tmp_path: Path) -> None:
    _enrol()
    _write()
    record = {key: value for key, value in _record().items() if key != "signature"}
    stranger = Enclave(tmp_path / "stranger")
    _put({**record, "signature": stranger.sign(pl.signed_bytes(record))})

    assert pl.load_attestation(PROVIDER) is None


def test_an_approval_copied_to_another_provider_is_refused(mac: Enclave) -> None:
    _enrol()
    _write()
    _put(_record(), "house-provider")

    assert pl.load_attestation("house-provider") is None


def test_a_signed_approval_dies_with_a_revocation_even_if_put_back(mac: Enclave) -> None:
    _enrol()
    _write()
    kept = _record()
    pl.revoke_attestation(PROVIDER, "operator", "rotate", NOW)
    _put(kept)

    assert pl.load_attestation(PROVIDER) is None


def test_without_a_public_key_nothing_signed_is_believed(mac: Enclave) -> None:
    _enrol()
    _write()
    (pl.approval_key_dir() / hg.KEY_FILE).unlink()

    assert pl.load_attestation(PROVIDER) is None


def test_writing_before_a_key_exists_is_refused_without_asking(mac: Enclave) -> None:
    with pytest.raises(hg.HumanGateRefused, match="enroll"):
        _write()

    assert mac.asked == [] and not pl.attestation_path(PROVIDER).exists()


def test_a_declined_prompt_writes_nothing(mac: Enclave) -> None:
    _enrol()
    mac.touches = False

    with pytest.raises(hg.HumanGateRefused, match="not given"):
        _write()

    assert not pl.attestation_path(PROVIDER).exists()


def test_a_signature_that_does_not_verify_is_never_published(mac: Enclave, tmp_path: Path, monkeypatch) -> None:
    _enrol()
    stranger = Enclave(tmp_path / "stranger")
    monkeypatch.setattr(hg, "_run_signer", stranger.run)

    with pytest.raises(hg.HumanGateRefused, match="did not verify"):
        _write()

    assert not pl.attestation_path(PROVIDER).exists()


def test_off_a_mac_records_stay_unsigned_and_honoured(mac: Enclave, monkeypatch) -> None:
    monkeypatch.setattr(hg, "device_owner_required", lambda: False)

    _write()

    assert "signature" not in _record() and pl.load_attestation(PROVIDER) == _record() and mac.asked == []


# --- enrolment ------------------------------------------------------------------------------------

# ``approval_key_lock`` leaves its lock file in the key folder on purpose: removing a lock file lets two
# processes each lock a different file of the same name.
LOCK_FILE = ".approval-key.lock"


def _contents_besides_the_lock(folder: Path) -> list[tuple[str, str]]:
    return sorted((path.name, path.read_text()) for path in folder.glob("*") if path.name != LOCK_FILE)


def test_enrolment_asks_once_and_keeps_the_key_private_to_this_account(mac: Enclave) -> None:
    _enrol()

    folder = pl.approval_key_dir()
    assert [call[0] for call in mac.asked] == ["create"]
    names = sorted(path.name for path in folder.iterdir())
    assert names == sorted([hg.KEY_FILE, LOCK_FILE]), "one file holds the pair, nothing is left over"
    assert json.loads((folder / hg.KEY_FILE).read_text()) == {
        "handle": base64.b64encode(b"opaque-handle").decode(), "public_key": mac.public}
    if os.name == "posix":
        assert oct((folder / hg.KEY_FILE).stat().st_mode & 0o777) == "0o600"


def test_an_existing_key_is_replaced_only_when_asked_to(mac: Enclave) -> None:
    _enrol()
    mac.asked.clear()

    with pytest.raises(hg.HumanGateRefused, match="already"):
        _enrol()
    assert mac.asked == []

    hg.enrol_approval_key(pl.approval_key_dir(), replace=True)
    assert [call[0] for call in mac.asked] == ["create"]


def test_a_declined_enrolment_leaves_no_key(mac: Enclave) -> None:
    mac.touches = False

    with pytest.raises(hg.HumanGateRefused):
        _enrol()

    assert not (pl.approval_key_dir() / hg.KEY_FILE).exists()


@pytest.mark.parametrize("output", ["", "only-one-line\n", "aGFuZGxl\nnot a public key\n"])
def test_a_signer_that_answers_nonsense_enrols_nothing(mac: Enclave, monkeypatch, output: str) -> None:
    monkeypatch.setattr(hg, "_run_signer", lambda _arguments: output)

    with pytest.raises(hg.HumanGateRefused, match="usable key"):
        _enrol()

    assert not (pl.approval_key_dir() / hg.KEY_FILE).exists()


def test_the_command_line_enrols_from_a_terminal_only(mac: Enclave, monkeypatch, capsys) -> None:
    monkeypatch.setattr(hg, "is_interactive", lambda: False)
    assert pl.main(["enroll"]) == 2 and mac.asked == []

    monkeypatch.setattr(hg, "is_interactive", lambda: True)
    assert pl.main(["enroll"]) == 0
    assert "approval key" in capsys.readouterr().out
    assert pl.main(["enroll"]) == 2
    assert pl.main(["enroll", "--replace"]) == 0


def test_a_second_enrolment_that_overlaps_the_first_cannot_replace_its_key(mac: Enclave, monkeypatch) -> None:
    winner = Enclave(pl.state_dir().parent / "winner")

    def other_finishes_while_this_one_is_asked(arguments: list[str]) -> str:
        monkeypatch.setattr(hg, "_run_signer", winner.run)
        _enrol()
        return mac.run(arguments)

    monkeypatch.setattr(hg, "_run_signer", other_finishes_while_this_one_is_asked)

    with pytest.raises(hg.HumanGateRefused, match="already"):
        _enrol()

    kept = json.loads((pl.approval_key_dir() / hg.KEY_FILE).read_text())
    assert kept["public_key"] == winner.public
    assert sorted(path.name for path in pl.approval_key_dir().iterdir()) == sorted([hg.KEY_FILE, LOCK_FILE])


@pytest.mark.parametrize("step, replace", [("replace", True), ("link", False)])
def test_a_key_that_cannot_be_saved_leaves_the_earlier_state(mac: Enclave, monkeypatch, step: str,
                                                              replace: bool) -> None:
    if replace:
        _enrol()
        _write()
    folder = pl.approval_key_dir()
    before = _contents_besides_the_lock(folder)

    def broken(*_args, **_kwargs):
        raise PermissionError("no")

    monkeypatch.setattr(hg.os, step, broken)

    with pytest.raises(hg.HumanGateRefused, match="could not be saved"):
        hg.enrol_approval_key(pl.approval_key_dir(), replace=replace)

    assert _contents_besides_the_lock(folder) == before


@pytest.mark.parametrize("text", ["", "{", "[]", '{"handle": ""}', '{"handle": "aGFuZGxl"}',
                                  '{"handle": 5, "public_key": "x"}'])
def test_a_damaged_key_file_counts_as_no_key(mac: Enclave, text: str) -> None:
    _enrol()
    _write()
    (pl.approval_key_dir() / hg.KEY_FILE).write_text(text, encoding="utf-8")

    assert pl.load_attestation(PROVIDER) is None
    with pytest.raises(hg.HumanGateRefused, match="enroll"):
        _write()


def test_signed_attestation_refuses_when_approval_key_storage_is_unavailable(
        mac: Enclave, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lock setup failures become HumanGateRefused so ``_attest`` reports a refusal, not a traceback."""
    _enrol()
    key_dir = pl.approval_key_dir()
    real_mkdir = Path.mkdir

    def refuse_key_dir(self: Path, *args: object, **kwargs: object) -> None:
        if Path(self) == key_dir:
            raise PermissionError("no")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", refuse_key_dir)

    with pytest.raises(hg.HumanGateRefused, match="approval key storage is unavailable"):
        _write()

    assert pl.load_attestation(PROVIDER) is None


def test_approval_key_lock_does_not_relabel_protected_write_errors(
        mac: Enclave, monkeypatch: pytest.MonkeyPatch) -> None:
    """Errors from the body under the lock stay as themselves, not lock-setup refusals."""
    _enrol()

    def boom(*_args: object, **_kwargs: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(pl, "_install_record", boom)

    with pytest.raises(OSError, match="disk full"):
        _write()
