"""The reduced human gate: the confirmation is gathered here, never passed in by a caller."""
from __future__ import annotations

import builtins
import inspect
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
    assert list(parameters) == ["provider", "attested_by", "facts", "now", "portal_evidence"]
    assert parameters["portal_evidence"].kind is inspect.Parameter.KEYWORD_ONLY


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


# --- the portal hook: an opaque reference, checked by a verifier the portal installs at startup ---


@pytest.fixture()
def no_verifier(state: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A fresh process: no portal verifier yet, and a terminal that records any question."""
    monkeypatch.setattr(hg, "_portal_verifier", None)
    return _terminal(monkeypatch, hg.PHRASE)


def _from_portal(evidence: str = "assertion-1", **over) -> Path:
    arguments = {"provider": PROVIDER, "attested_by": "operator", "facts": FACTS, "now": NOW, **over}
    return pl.write_attestation_record(**arguments, portal_evidence=evidence)


def _nothing_written() -> bool:
    return pl.load_attestation(PROVIDER) is None and not pl.attestation_audit_path(PROVIDER).exists()


@pytest.mark.parametrize("evidence", ["assertion-1", hg.PHRASE])
def test_without_an_installed_verifier_the_portal_can_approve_nothing(no_verifier, evidence: str) -> None:
    with pytest.raises(hg.HumanGateRefused, match="no portal verifier"):
        _from_portal(evidence)

    assert _nothing_written() and no_verifier == [], "never falls back to the terminal"


def test_the_installed_verifier_is_asked_about_the_exact_change(no_verifier) -> None:
    seen: list[dict] = []
    hg.trust_portal_verifier(lambda **proof: seen.append(proof) or True)

    assert _from_portal().is_file()

    change = tuple(pl.attestation_change(PROVIDER, "operator"))
    assert seen == [{"change": change, "digest": hg.change_digest(change), "evidence": "assertion-1"}]
    assert pl.load_attestation(PROVIDER)["attested_by"] == "operator" and no_verifier == []
    assert hg.change_digest(change) != hg.change_digest(tuple(pl.attestation_change(PROVIDER, "someone-else")))


@pytest.mark.parametrize("answer", [False, None, 1, "yes", [True]])
def test_only_an_answer_of_exactly_true_approves(no_verifier, answer: object) -> None:
    hg.trust_portal_verifier(lambda **_proof: answer)

    with pytest.raises(hg.HumanGateRefused, match="not verified"):
        _from_portal()

    assert _nothing_written()


def test_a_failing_verifier_refuses_without_repeating_its_error(no_verifier) -> None:
    def broken(**_proof):
        raise RuntimeError("token abc123 rejected")

    hg.trust_portal_verifier(broken)

    with pytest.raises(hg.HumanGateRefused) as refusal:
        _from_portal()

    assert "abc123" not in str(refusal.value) and refusal.value.__suppress_context__


@pytest.mark.parametrize("evidence", ["", "   ", 7])
def test_evidence_must_be_a_reference(no_verifier, evidence: object) -> None:
    hg.trust_portal_verifier(lambda **_proof: True)

    with pytest.raises(hg.HumanGateRefused, match="evidence"):
        _from_portal(evidence)  # type: ignore[arg-type]

    assert _nothing_written()


def test_one_piece_of_evidence_approves_once_even_after_a_revocation(no_verifier) -> None:
    hg.trust_portal_verifier(lambda **_proof: True)
    _from_portal()
    pl.revoke_attestation(PROVIDER, "operator", "rotate", NOW)

    with pytest.raises(hg.HumanGateRefused, match="already used"):
        _from_portal()

    assert pl.load_attestation(PROVIDER) is None
    assert _from_portal("assertion-2").is_file()


def test_refused_evidence_is_not_used_up(no_verifier) -> None:
    answers = iter([False, True])
    hg.trust_portal_verifier(lambda **_proof: next(answers))
    with pytest.raises(hg.HumanGateRefused):
        _from_portal()

    assert _from_portal().is_file()


def test_the_verifier_cannot_be_replaced_once_installed(no_verifier) -> None:
    hg.trust_portal_verifier(lambda **_proof: False)

    with pytest.raises(hg.HumanGateRefused, match="already installed"):
        hg.trust_portal_verifier(lambda **_proof: True)
    with pytest.raises(hg.HumanGateRefused, match="not verified"):
        _from_portal()


def test_a_revocation_while_the_verifier_runs_wins(no_verifier) -> None:
    def revoke_then_approve(**_proof) -> bool:
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
        return True

    hg.trust_portal_verifier(revoke_then_approve)

    with pytest.raises(ValueError, match="revoked while"):
        _from_portal()

    assert pl.load_attestation(PROVIDER) is None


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
    with pytest.raises(hg.HumanGateRefused, match="plain"):
        pl.attestation_change(PROVIDER, who)

    assert asked == [] and _nothing_written()


@pytest.mark.parametrize("who", SPOOFS, ids=SPOOF_IDS)
def test_the_portal_verifier_is_never_asked_about_a_spoofable_change(no_verifier, who: str) -> None:
    seen: list[dict] = []
    hg.trust_portal_verifier(lambda **proof: seen.append(proof) or True)

    with pytest.raises(hg.HumanGateRefused, match="plain"):
        _from_portal(attested_by=who)

    assert seen == [] and _nothing_written()


@pytest.mark.parametrize("gate_call", [
    lambda: hg.confirm_at_terminal(["a\nb"]),
    lambda: hg.confirm_from_portal(["a\nb"], "assertion-1", Path("never-created")),
], ids=["terminal", "portal"])
def test_the_gate_itself_refuses_a_line_that_is_not_plain(monkeypatch, gate_call) -> None:
    monkeypatch.setattr(hg, "is_interactive", lambda: True)
    monkeypatch.setattr(hg, "_portal_verifier", lambda **_proof: True)

    with pytest.raises(hg.HumanGateRefused, match="plain"):
        gate_call()


@pytest.mark.usefixtures("state")
def test_an_ordinary_name_in_any_script_is_still_accepted(monkeypatch) -> None:
    _terminal(monkeypatch, hg.PHRASE)

    assert _write(who="José Ñ. 山田").is_file()
