"""The reduced human gate: the confirmation is gathered here, never passed in by a caller."""
from __future__ import annotations

import builtins
import inspect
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
    return tmp_path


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

    for expected in (PROVIDER, "attested by: operator", *(f"{name}: true" for name in FACTS)):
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


# --- the pop-up: the gate raises its own text box; nothing can be installed or passed in to answer it ---


class Popup:
    """Stand in for macOS: record the command and answer as the operator would. Nothing is ever shown."""

    def __init__(self, monkeypatch, answer: str = hg.PHRASE + "\n", code: int = 0, error: Exception | None = None,
                 platform: str = "darwin") -> None:
        self.calls: list[tuple[list[str], dict]] = []

        def run(command, **kwargs):
            self.calls.append((command, kwargs))
            if error:
                raise error
            return subprocess.CompletedProcess(command, code, stdout=answer, stderr="")

        monkeypatch.setattr(hg.subprocess, "run", run)  # before the guard below is lifted
        monkeypatch.setattr(hg.sys, "platform", platform)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.delenv("PYTEST_VERSION", raising=False)


def _by_popup(**over) -> Path:
    arguments = {"provider": PROVIDER, "attested_by": "operator", "facts": FACTS, "now": NOW, **over}
    return pl.write_attestation_record(**arguments, confirm_by="popup")


def _nothing_written() -> bool:
    return pl.load_attestation(PROVIDER) is None and not pl.attestation_audit_path(PROVIDER).exists()


def test_nothing_can_be_installed_to_answer_for_the_operator() -> None:
    assert not [name for name in dir(hg) if "verifier" in name.lower() or name.startswith("trust")]


@pytest.mark.usefixtures("state")
def test_typing_the_phrase_in_the_popup_approves_and_the_terminal_is_not_asked(monkeypatch) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)
    popup = Popup(monkeypatch)

    assert _by_popup().is_file()

    assert asked == [] and len(popup.calls) == 1
    assert pl.load_attestation(PROVIDER)["attested_by"] == "operator"


@pytest.mark.usefixtures("state")
def test_the_popup_is_the_system_one_showing_the_exact_change(monkeypatch) -> None:
    monkeypatch.setenv("DYLD_INSERT_LIBRARIES", "/nowhere/x.dylib")
    popup = Popup(monkeypatch)

    _by_popup()

    command, kwargs = popup.calls[0]
    assert command[:2] == ["/usr/bin/osascript", "-"] and len(command) == 3
    for shown in (PROVIDER, "attested by: operator", *(f"{name}: true" for name in FACTS), hg.PHRASE):
        assert shown in command[2]
    assert 'default answer ""' in kwargs["input"] and 'default button "Cancel"' in kwargs["input"]
    assert set(kwargs["env"]) == {"PATH", "HOME"} and kwargs["timeout"] > hg.POPUP_SECONDS


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize(
    "answer, code, error, why",
    [
        ("wrong\n", 0, None, "did not match"),
        ("\n", 0, None, "did not match"),
        (hg.PHRASE + " \n", 0, None, "did not match"),
        (hg.PHRASE + "\n\n", 0, None, "did not match"),
        (hg.PHRASE + "\n", 1, None, "cancelled"),
        ("", 0, subprocess.TimeoutExpired("osascript", 130), "could not be shown"),
        ("", 0, FileNotFoundError("osascript"), "could not be shown"),
    ],
    ids=["wrong", "empty", "trailing-space", "extra-line", "cancelled", "timed-out", "missing"],
)
def test_any_other_popup_outcome_writes_nothing(monkeypatch, answer, code, error, why) -> None:
    Popup(monkeypatch, answer, code, error)

    with pytest.raises(hg.HumanGateRefused, match=why):
        _by_popup()

    assert _nothing_written()


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_without_macos_there_is_no_popup_and_nothing_is_run(monkeypatch, platform: str) -> None:
    popup = Popup(monkeypatch, platform=platform)

    with pytest.raises(hg.HumanGateRefused, match="only on macOS"):
        _by_popup()

    assert popup.calls == [] and _nothing_written()


def test_a_test_run_can_never_raise_a_real_popup(monkeypatch) -> None:
    ran: list = []
    monkeypatch.setattr(hg.subprocess, "run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(hg.sys, "platform", "darwin")

    with pytest.raises(hg.HumanGateRefused, match="test is running"):
        hg.confirm_at_popup(["a change"])

    assert ran == []


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("confirm_by", ["", "portal", "none", None, True])
def test_only_the_two_built_in_confirmations_exist(monkeypatch, confirm_by: object) -> None:
    asked = _terminal(monkeypatch, hg.PHRASE)
    popup = Popup(monkeypatch)

    with pytest.raises(ValueError, match="confirm_by"):
        pl.write_attestation_record(PROVIDER, "operator", FACTS, NOW, confirm_by=confirm_by)  # type: ignore[arg-type]

    assert asked == [] and popup.calls == [] and _nothing_written()


@pytest.mark.usefixtures("state")
def test_a_revocation_while_the_popup_is_open_wins(monkeypatch) -> None:
    popup = Popup(monkeypatch)
    answer = hg.subprocess.run

    def revoke_then_answer(command, **kwargs):
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
        return answer(command, **kwargs)

    monkeypatch.setattr(hg.subprocess, "run", revoke_then_answer)

    with pytest.raises(ValueError, match="revoked while"):
        _by_popup()

    assert len(popup.calls) == 1 and pl.load_attestation(PROVIDER) is None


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
def test_a_spoofable_change_never_reaches_the_popup(monkeypatch, who: str) -> None:
    popup = Popup(monkeypatch)

    with pytest.raises(hg.HumanGateRefused, match="plain"):
        _by_popup(attested_by=who)

    assert popup.calls == [] and _nothing_written()


@pytest.mark.parametrize("gate_call", [
    lambda: hg.confirm_at_terminal(["a\nb"]),
    lambda: hg.confirm_at_popup(["a\nb"]),
], ids=["terminal", "popup"])
def test_the_gate_itself_refuses_a_line_that_is_not_plain(monkeypatch, gate_call) -> None:
    monkeypatch.setattr(hg, "is_interactive", lambda: True)
    popup = Popup(monkeypatch)

    with pytest.raises(hg.HumanGateRefused, match="plain"):
        gate_call()

    assert popup.calls == []


@pytest.mark.usefixtures("state")
def test_an_ordinary_name_in_any_script_is_still_accepted(monkeypatch) -> None:
    _terminal(monkeypatch, hg.PHRASE)

    assert _write(who="José Ñ. 山田").is_file()
