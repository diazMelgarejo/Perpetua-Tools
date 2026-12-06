"""The reduced human gate: the confirmation is gathered here, never passed in by a caller."""
from __future__ import annotations

import builtins
import inspect
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from orchestrator import human_gate as hg
from orchestrator import provider_limits as pl

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
PROVIDER = "wandb-inference"
FACTS = {"plan_is_free": True, "payg_inactive": True, "allowance_remaining": True}


@pytest.fixture()
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path))
    monkeypatch.setitem(globals(), "_OWN_STATE", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def not_a_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """Terminal tests run the same everywhere; tests of the device step choose macOS themselves."""
    monkeypatch.setattr(hg.sys, "platform", "linux")


def _terminal(monkeypatch: pytest.MonkeyPatch, answer: str, *, interactive: bool = True) -> list[str]:
    """Stand in for the operator's terminal; return what was asked."""
    asked: list[str] = []
    monkeypatch.setattr(hg, "is_interactive", lambda: interactive)
    monkeypatch.setattr(builtins, "input", lambda prompt="": asked.append(prompt) or answer)
    return asked


def _write(facts: dict | None = None, who: str = "operator") -> Path:
    return pl.write_attestation_record(PROVIDER, who, FACTS if facts is None else facts, NOW)


def test_no_caller_can_hand_the_writer_a_phrase_a_proof_or_a_verifier() -> None:
    parameters = inspect.signature(pl.write_attestation_record).parameters
    assert list(parameters) == ["provider", "attested_by", "facts", "now", "confirm_by"]
    assert parameters["confirm_by"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["confirm_by"].default == "terminal"


@pytest.mark.usefixtures("state")
def test_the_operator_sees_the_exact_change_before_typing(monkeypatch, capsys) -> None:
    shown: list[str] = []
    monkeypatch.setattr(hg, "is_interactive", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda _prompt="": shown.append(capsys.readouterr().out) or hg.PHRASE)

    assert _write().is_file()

    for expected in (PROVIDER, "attested by: operator", f"attested at: {NOW.isoformat()}",
                     *(f"{name}: true" for name in FACTS)):
        assert expected in shown[0]


@pytest.mark.usefixtures("state")
def test_the_confirmation_names_the_phrase_and_is_asked_once(monkeypatch) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)

    _write()

    assert asked == [f'Type exactly "{hg.PHRASE}" to attest: ']
    assert pl.load_attestation(PROVIDER)["attested_by"] == "operator"


@pytest.mark.parametrize(
    "answer, interactive, why",
    [("wrong", True, "did not match"), ("", True, "did not match"), (hg.PHRASE, False, "interactive terminal")],
    ids=["wrong-phrase", "empty", "no-terminal"],
)
def test_without_the_operators_own_confirmation_nothing_is_written(
        state: Path, monkeypatch, answer: str, interactive: bool, why: str) -> None:
    _terminal(monkeypatch, answer, interactive=interactive)

    with pytest.raises(hg.HumanGateRefused, match=why):
        _write()

    assert not pl.attestation_path(PROVIDER).exists() and pl.load_attestation(PROVIDER) is None
    assert not pl.attestation_audit_path(PROVIDER).exists()


@pytest.mark.usefixtures("state")
def test_a_closed_input_is_a_refusal_not_a_crash(monkeypatch) -> None:
    monkeypatch.setattr(hg, "is_interactive", lambda: True)

    def closed(_prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr(builtins, "input", closed)

    with pytest.raises(hg.HumanGateRefused, match="did not match"):
        _write()


@pytest.mark.parametrize(
    "facts, who",
    [({**FACTS, "plan_is_free": False}, "operator"), ({**FACTS, "extra": True}, "operator"), (FACTS, " ")],
    ids=["false-fact", "unknown-fact", "no-attestor"],
)
@pytest.mark.usefixtures("state")
def test_a_change_that_would_be_refused_is_refused_before_anyone_is_asked(
        monkeypatch, facts: dict, who: str) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)

    with pytest.raises(ValueError):
        _write(facts, who)

    assert asked == []


@pytest.mark.usefixtures("state")
def test_a_revocation_while_the_prompt_waits_wins(monkeypatch) -> None:
    monkeypatch.setattr(hg, "is_interactive", lambda: True)

    def revoke_then_type(_prompt: str = "") -> str:
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
        return hg.PHRASE

    monkeypatch.setattr(builtins, "input", revoke_then_type)

    with pytest.raises(ValueError, match="revoked while"):
        _write()

    assert pl.load_attestation(PROVIDER) is None


# --- on a Mac the operator proves it is them: Touch ID or the account password ---------------------


SIGNATURE = "c2lnbmVk"
_OWN_STATE: str | None = None  # the temporary state folder of the running test, set only by ``state``


class Mac:
    """Stand in for macOS: the compiler, the program it builds and an enrolled key. Nothing is compiled or shown,
    and signatures are taken as valid here; tests/test_approval_signature.py checks them for real."""

    def __init__(self, monkeypatch, answer: str = SIGNATURE + "\n", code: int = 0, error: Exception | None = None,
                 platform: str = "darwin", build_code: int = 0) -> None:
        self.builds: list[tuple[list[str], dict]] = []
        self.calls: list[tuple[list[str], dict]] = []  # the prompts

        def run(command, **kwargs):
            building = command[0] == "/usr/bin/swiftc"
            (self.builds if building else self.calls).append((command, kwargs))
            if error:
                raise error
            if building:
                return subprocess.CompletedProcess(command, build_code, stdout="", stderr="")
            return subprocess.CompletedProcess(command, code, stdout=answer, stderr="")

        monkeypatch.setattr(hg.subprocess, "run", run)  # before the guard below is lifted
        monkeypatch.setattr(hg.sys, "platform", platform)
        monkeypatch.setattr(hg, "device_owner_required", lambda: platform == "darwin")
        monkeypatch.setattr(hg, "signature_is_valid", lambda _payload, signature, _key: signature == SIGNATURE)
        # a key is made only in the folder this test was given, never in whatever the environment names
        if _OWN_STATE and os.environ.get("OPENCLAW_STATE_DIR") == _OWN_STATE:
            folder = pl.approval_key_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / hg.KEY_FILE).write_text(
                json.dumps({"handle": "aGFuZGxl", "public_key": "public"}), encoding="utf-8")
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.delenv("PYTEST_VERSION", raising=False)


def test_the_mac_fake_writes_no_key_into_a_state_folder_it_was_not_given(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path / "operator"))

    Mac(monkeypatch)

    assert not (tmp_path / "operator").exists()


def _by_popup(**over) -> Path:
    arguments = {"provider": PROVIDER, "attested_by": "operator", "facts": FACTS, "now": NOW, **over}
    return pl.write_attestation_record(**arguments, confirm_by="popup")


def _nothing_written() -> bool:
    return pl.load_attestation(PROVIDER) is None and not pl.attestation_audit_path(PROVIDER).exists()


def test_nothing_can_be_installed_to_answer_for_the_operator() -> None:
    assert not [name for name in dir(hg) if "verifier" in name.lower() or name.startswith("trust")]


@pytest.mark.usefixtures("state")
def test_the_popup_approves_with_device_authentication_and_the_terminal_is_not_asked(monkeypatch) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)
    mac = Mac(monkeypatch)

    assert _by_popup().is_file()

    assert asked == [] and len(mac.calls) == 1
    assert pl.load_attestation(PROVIDER)["attested_by"] == "operator"


@pytest.mark.usefixtures("state")
def test_the_system_prompt_is_the_device_owner_one_from_a_program_with_a_readable_name(monkeypatch) -> None:
    for name in ("DEVELOPER_DIR", "DYLD_INSERT_LIBRARIES", "SDKROOT"):
        monkeypatch.setenv(name, "/nowhere")
    mac = Mac(monkeypatch)

    _by_popup()

    build, building = mac.builds[0]
    prompt, prompting = mac.calls[0]
    program = prompt[0]
    assert prompt[1] == "sign"
    assert os.path.basename(program) == "Perpetua Tools", "macOS names the prompt after the program"
    assert build == ["/usr/bin/swiftc", "-o", program, "-"]
    assert "evaluatePolicy(.deviceOwnerAuthentication" in building["input"] and "SecureEnclave" in building["input"]
    for kwargs in (building, prompting):
        assert set(kwargs["env"]) == {"PATH", "HOME"}, "nothing in the caller's environment picks the compiler"
    assert prompting["timeout"] > hg.PROMPT_SECONDS
    assert not os.path.exists(os.path.dirname(program)), "the program does not outlive the question"


@pytest.mark.usefixtures("state")
def test_the_prompt_reads_as_a_sentence_followed_by_the_exact_change_line_by_line(monkeypatch) -> None:
    mac = Mac(monkeypatch)

    _by_popup()

    reason = mac.calls[0][0][2]
    sentence, _, change = reason.partition("\n\n")
    assert sentence == f'approve paid spending and confirm: "{hg.PHRASE}"'
    assert change.split("\n") == [f"Attesting {PROVIDER}", "attested by: operator",
                                  f"attested at: {pl.load_attestation(PROVIDER)['attested_at']}",
                                  *(f"{name}: true" for name in FACTS)]


@pytest.mark.usefixtures("state")
def test_the_program_is_built_in_a_folder_only_the_operator_can_open(monkeypatch) -> None:
    mac = Mac(monkeypatch)
    run, modes = hg.subprocess.run, []

    def looking(command, **kwargs):
        if command[0] == "/usr/bin/swiftc":
            modes.append(os.stat(os.path.dirname(command[2])).st_mode & 0o777)
        return run(command, **kwargs)

    monkeypatch.setattr(hg.subprocess, "run", looking)

    _by_popup()

    assert len(mac.builds) == 1 and (os.name != "posix" or modes == [0o700])


@pytest.mark.usefixtures("state")
def test_a_prompt_that_cannot_be_built_writes_nothing_and_asks_nobody(monkeypatch) -> None:
    mac = Mac(monkeypatch, build_code=1)

    with pytest.raises(hg.HumanGateRefused, match="could not be shown"):
        _by_popup()

    assert mac.calls == [] and _nothing_written()


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize(
    "answer, code, error, why",
    [
        (SIGNATURE + "\n", 1, None, "not given"),
        ("", 0, None, "not given"),
        ("not base64!\n", 0, None, "not given"),
        ("b3RoZXI=\n", 0, None, "did not verify"),
        ("", 3, None, "not given"),
        ("", 0, subprocess.TimeoutExpired("swiftc", 210), "could not be shown"),
        ("", 0, FileNotFoundError("swiftc"), "could not be shown"),
    ],
    ids=["refused", "silent", "not-a-signature", "wrong-signature", "unavailable", "timed-out", "missing"],
)
def test_any_other_authentication_outcome_writes_nothing(monkeypatch, answer, code, error, why) -> None:
    Mac(monkeypatch, answer, code, error)

    with pytest.raises(hg.HumanGateRefused, match=why):
        _by_popup()

    assert _nothing_written()


@pytest.mark.usefixtures("state")
def test_on_a_mac_the_terminal_needs_the_phrase_and_then_the_device_owner(monkeypatch) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)
    mac = Mac(monkeypatch)

    assert _write().is_file()

    assert len(asked) == 1 and len(mac.calls) == 1 and PROVIDER in mac.calls[0][0][2]


@pytest.mark.usefixtures("state")
def test_on_a_mac_the_phrase_alone_is_not_enough(monkeypatch) -> None:
    _terminal(monkeypatch, hg.PHRASE)
    Mac(monkeypatch, "", 1)

    with pytest.raises(hg.HumanGateRefused, match="not given"):
        _write()

    assert _nothing_written()


@pytest.mark.usefixtures("state")
def test_a_wrong_phrase_never_reaches_the_device_prompt(monkeypatch) -> None:
    _terminal(monkeypatch, "wrong")
    mac = Mac(monkeypatch)

    with pytest.raises(hg.HumanGateRefused, match="did not match"):
        _write()

    assert mac.calls == []


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_elsewhere_there_is_no_popup_and_the_terminal_needs_only_the_phrase(monkeypatch, platform: str) -> None:
    _terminal(monkeypatch, hg.PHRASE)
    mac = Mac(monkeypatch, platform=platform)

    with pytest.raises(hg.HumanGateRefused, match="only on macOS"):
        _by_popup()
    assert _nothing_written()

    assert _write().is_file() and mac.calls == []


def test_a_test_run_can_never_raise_a_real_prompt(monkeypatch) -> None:
    ran: list = []
    monkeypatch.setattr(hg.subprocess, "run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(hg.sys, "platform", "darwin")

    with pytest.raises(hg.HumanGateRefused, match="test is running"):
        hg._run_signer(["sign", "a change", "aGFuZGxl", "aGk="])

    assert ran == []


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("confirm_by", ["", "portal", "none", None, True])
def test_only_the_two_built_in_confirmations_exist(monkeypatch, confirm_by: object) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)
    mac = Mac(monkeypatch)

    with pytest.raises(ValueError, match="confirm_by"):
        pl.write_attestation_record(PROVIDER, "operator", FACTS, NOW, confirm_by=confirm_by)  # type: ignore[arg-type]

    assert asked == [] and mac.calls == [] and _nothing_written()


@pytest.mark.usefixtures("state")
def test_a_revocation_while_the_prompt_is_open_wins(monkeypatch) -> None:
    mac = Mac(monkeypatch)
    answer = hg.subprocess.run

    def revoke_then_answer(command, **kwargs):
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
        return answer(command, **kwargs)

    monkeypatch.setattr(hg.subprocess, "run", revoke_then_answer)

    with pytest.raises(ValueError, match="revoked while"):
        _by_popup()

    assert len(mac.calls) == 1 and pl.load_attestation(PROVIDER) is None


# --- what is shown is what is approved ------------------------------------------------------------

SPOOFS = ["operator\nplan_is_free: false", "oper\rator", "operator\x1b[2K", "oper\u202eator", "operator\x00",
          "op" + "e" * 600]
SPOOF_IDS = ["new-line", "carriage-return", "terminal-escape", "direction-override", "nul", "far-too-long"]


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("who", SPOOFS, ids=SPOOF_IDS)
def test_a_name_that_could_redraw_the_screen_is_refused_before_anyone_is_asked(monkeypatch, who: str) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)

    with pytest.raises(hg.HumanGateRefused, match="plain"):
        _write(who=who)

    assert asked == [] and _nothing_written()


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("who", SPOOFS, ids=SPOOF_IDS)
def test_a_spoofable_change_never_reaches_the_prompt(monkeypatch, who: str) -> None:
    mac = Mac(monkeypatch)

    with pytest.raises(hg.HumanGateRefused, match="plain"):
        _by_popup(attested_by=who)

    assert mac.calls == [] and _nothing_written()


@pytest.mark.parametrize("gate_call", [
    lambda: hg.confirm_at_terminal(["a\nb"]),
    lambda: hg.confirm_at_popup(["a\nb"]),
], ids=["terminal", "popup"])
def test_the_gate_itself_refuses_a_line_that_is_not_plain(monkeypatch, gate_call) -> None:
    monkeypatch.setattr(hg, "is_interactive", lambda: True)
    mac = Mac(monkeypatch)

    with pytest.raises(hg.HumanGateRefused, match="plain"):
        gate_call()

    assert mac.calls == []


@pytest.mark.usefixtures("state")
def test_an_ordinary_name_in_any_script_is_still_accepted(monkeypatch) -> None:
    _terminal(monkeypatch, hg.PHRASE)

    assert _write(who="José Ñ. 山田").is_file()


def test_cleanup_failure_preserves_key_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed staging unlink cannot hide key publication or a refused overwrite."""
    unlink = Path.unlink

    def fail_cleanup(path: Path, *args: object, **kwargs: object) -> None:
        if path.name.startswith(f".{hg.KEY_FILE}."):
            raise PermissionError("staging handle busy")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_cleanup)
    hg._publish_key(tmp_path, "first", replace=False)
    with pytest.raises(hg.HumanGateRefused, match="already"):
        hg._publish_key(tmp_path, "other", replace=False)
    assert (tmp_path / hg.KEY_FILE).read_text(encoding="utf-8") == "first"
    assert "Could not remove approval key staging file" in caplog.text


def test_signature_verification_refuses_unencodable_key(tmp_path: Path) -> None:
    """A malformed enrolled key must deny without throwing."""
    key = {"handle": "aA==", "public_key": chr(0xD800)}
    (tmp_path / hg.KEY_FILE).write_text(json.dumps(key), encoding="utf-8")
    assert hg.signature_is_valid(b"attestation", "cHJvb2Y=", tmp_path) is False
