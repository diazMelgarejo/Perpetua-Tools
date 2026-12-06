"""The one attestation authority: the CLI and a future portal relay both write through it.

Offline and browser-free: state lives in a temporary OPENCLAW_STATE_DIR and no fact is fetched.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT))

from orchestrator import provider_limits as pl  # noqa: E402
from perpetua_tools import file_lock  # noqa: E402

POLICY_PATH = REPO_ROOT / "config" / "provider-policies" / "wandb-inference.json"
PROVIDER = "wandb-inference"
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
FACTS = {"plan_is_free": True, "payg_inactive": True, "allowance_remaining": True}
CLI_ARGS = ["attest", PROVIDER, "--plan-free", "--payg-inactive", "--allowance-remaining", "--by", "operator"]


@pytest.fixture()
def policy() -> dict:
    return pl.load_policy(POLICY_PATH)


@pytest.fixture()
def state(tmp_path: Path, monkeypatch) -> Path:
    """Point the operator state directory at a temp dir; nothing touches the real one."""
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path))
    return tmp_path


def _write(**over) -> Path:
    """Call the authority with sane defaults, overriding one argument per test."""
    args: dict = {
        "provider": PROVIDER,
        "attested_by": "operator",
        "facts": dict(FACTS),
        "now": NOW,
    }
    args.update(over)
    return pl.write_attestation_record(**args)


@pytest.fixture(autouse=True)
def operator_at_terminal(monkeypatch) -> None:
    """Every write asks the operator; by default one is there and types the phrase."""
    _interactive(monkeypatch)


def _record() -> dict:
    return json.loads(pl.attestation_path(PROVIDER).read_text())


def _rows(path: Path) -> list[dict]:
    """Parse an append-only audit log."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def _interactive(monkeypatch, answer: str | None = None) -> None:
    """Stand in for a person at a terminal typing the phrase."""
    monkeypatch.setattr(pl.human_gate, "is_interactive", lambda: True)
    monkeypatch.setattr(pl.human_gate, "device_owner_required", lambda: False)  # tests/test_human_gate.py covers it
    monkeypatch.setattr("builtins.input", lambda prompt="": pl.human_gate.PHRASE if answer is None else answer)


# --- the write refuses anything that is not exactly True ----------------------------------------


@pytest.mark.parametrize("field", sorted(FACTS))
@pytest.mark.parametrize("bad", [False, "yes", "true", 1, 0, None, ""])
def test_every_fact_must_be_literally_true(state, field: str, bad) -> None:
    with pytest.raises(ValueError, match=field):
        _write(facts={**FACTS, field: bad})
    assert not pl.attestation_path(PROVIDER).exists()
    assert not pl.attestation_audit_path(PROVIDER).exists()


def test_a_missing_fact_is_refused(state) -> None:
    facts = dict(FACTS)
    facts.pop("payg_inactive")
    with pytest.raises(ValueError, match="payg_inactive must be true"):
        _write(facts=facts)
    assert not pl.attestation_path(PROVIDER).exists()


def test_a_fact_the_policy_does_not_ask_for_is_refused(state) -> None:
    with pytest.raises(ValueError, match="not a policy fact"):
        _write(facts={**FACTS, "billing_page_read": True})
    assert not pl.attestation_path(PROVIDER).exists()


@pytest.mark.parametrize("facts", [None, [], ["plan_is_free"], "plan_is_free", True])
def test_facts_must_be_a_mapping(state, facts) -> None:
    with pytest.raises(ValueError):
        _write(facts=facts)
    assert not pl.attestation_path(PROVIDER).exists()


@pytest.mark.parametrize("who", ["", "   ", None, 0])
def test_the_attestor_must_be_named(state, who) -> None:
    with pytest.raises(ValueError, match="attested_by"):
        _write(attested_by=who)
    assert not pl.attestation_path(PROVIDER).exists()


@pytest.mark.parametrize("now", [None, "2026-11-17T12:00:00+00:00", 0])
def test_now_must_be_a_datetime(state, now) -> None:
    with pytest.raises(ValueError, match="now must be a datetime"):
        _write(now=now)
    assert not pl.attestation_path(PROVIDER).exists()


def test_an_unknown_provider_is_refused(state) -> None:
    with pytest.raises(pl.ProviderPolicyError):
        _write(provider="no-such-provider")
    assert not pl.attestation_path("no-such-provider").exists()


# --- one schema, one authority: the CLI is unchanged --------------------------------------------


def test_the_record_schema_is_the_cli_schema(state, monkeypatch) -> None:
    """The shared record and the CLI record have the same keys, order, types and bytes."""
    _write()
    shared = _record()
    for stale in (pl.attestation_path(PROVIDER), pl.attestation_audit_path(PROVIDER)):
        stale.unlink(missing_ok=True)
    _interactive(monkeypatch)
    assert pl.main(list(CLI_ARGS)) == 0
    cli_text = pl.attestation_path(PROVIDER).read_text()
    cli = json.loads(cli_text)
    expected = ["provider", "attested_at", "attested_by",
                "plan_is_free", "payg_inactive", "allowance_remaining", "epoch", "revocation"]
    assert list(shared) == expected and list(cli) == expected
    assert shared.keys() == cli.keys()
    assert {k: v for k, v in shared.items() if k != "attested_at"} == \
           {k: v for k, v in cli.items() if k != "attested_at"}
    assert [type(v) for v in shared.values()] == [type(v) for v in cli.values()]
    assert cli_text == json.dumps(cli, indent=2) + "\n"


def test_the_cli_writes_through_the_one_authority(state, monkeypatch) -> None:
    seen: dict = {}
    real = pl.write_attestation_record

    def spy(provider, attested_by, facts, now):
        seen.update(provider=provider, attested_by=attested_by, facts=dict(facts), now=now)
        return real(provider, attested_by, facts, now)

    monkeypatch.setattr(pl, "write_attestation_record", spy)
    _interactive(monkeypatch)
    assert pl.main(list(CLI_ARGS)) == 0
    assert seen["provider"] == PROVIDER and seen["attested_by"] == "operator"
    assert seen["facts"] == FACTS and isinstance(seen["now"], datetime)
    assert pl.attestation_path(PROVIDER).is_file()


# --- mode 600, one audit row, and never a partial file ------------------------------------------


def test_the_record_is_created_mode_600(state) -> None:
    if os.name != "posix":
        # Windows reports POSIX bits that say nothing about who can read: there the profile's access list protects it.
        pytest.skip("POSIX mode bits")
    path = _write()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert [p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_the_write_appends_one_size_only_audit_row(state, policy) -> None:
    _write()
    rows = _rows(pl.attestation_audit_path(PROVIDER))
    assert len(rows) == 1
    row = rows[0]
    assert row["ts"] == NOW.isoformat()
    assert row["provider"] == PROVIDER and row["outcome"] == "attestation-written"
    assert row["policy_id"] == policy["policy_id"] and row["label"] == "operator"
    assert row["estimated_usd"] == 0.0
    assert set(row) <= {"ts", "provider", "outcome", "policy_id", "label", "estimated_usd", "basis"}


def test_the_audit_row_slugs_prose_while_the_record_keeps_the_name(state) -> None:
    """The audit schema stores identifiers only, so prose is compressed; the record keeps the name."""
    _write(attested_by="the operator on duty")
    assert _rows(pl.attestation_audit_path(PROVIDER))[0]["label"] == "the-operator-on-duty"
    assert _record()["attested_by"] == "the operator on duty"


def test_a_failed_write_leaves_no_partial_record_and_no_audit_row(state, monkeypatch) -> None:
    def boom(fd):
        raise OSError("no space left on device")

    monkeypatch.setattr(pl.os, "fsync", boom)
    with pytest.raises(OSError):
        _write()
    assert not pl.attestation_path(PROVIDER).exists()
    folder = pl.attestation_path(PROVIDER).parent
    assert not folder.exists() or list(folder.iterdir()) == []
    assert list(pl.attestation_epoch_path(PROVIDER).parent.glob(".*.tmp")) == []
    assert not pl.attestation_audit_path(PROVIDER).exists()


def test_a_failed_rewrite_keeps_the_previous_record_intact(state, monkeypatch) -> None:  # the audit says what happened
    _write()
    before = pl.attestation_path(PROVIDER).read_bytes()

    def boom(fd):
        raise OSError("disk went away")

    monkeypatch.setattr(pl.os, "fsync", boom)
    with pytest.raises(OSError):
        _write(now=NOW + timedelta(days=1))
    assert pl.attestation_path(PROVIDER).read_bytes() == before
    assert [row["outcome"] for row in _rows(pl.attestation_audit_path(PROVIDER))] == [
        "attestation-written", "attestation-written", "attestation-write-failed"]


def test_audit_failure_rolls_back_written_record(state, monkeypatch) -> None:
    """When audit append fails during write_attestation_record, the written file is rolled back."""
    def boom_audit(*args, **kwargs):
        raise OSError("audit log disk write failure")

    monkeypatch.setattr(pl, "append_audit", boom_audit)
    with pytest.raises(OSError, match="audit log disk write failure"):
        _write()
    assert not pl.attestation_path(PROVIDER).exists()


def test_audit_failure_on_rewrite_restores_previous_record(state, monkeypatch) -> None:
    """When audit append fails during rewrite, the previous record bytes are restored."""
    _write()
    before = pl.attestation_path(PROVIDER).read_bytes()

    def boom_audit(*args, **kwargs):
        raise OSError("audit log disk write failure")

    monkeypatch.setattr(pl, "append_audit", boom_audit)
    with pytest.raises(OSError, match="audit log disk write failure"):
        _write(now=NOW + timedelta(days=1))
    assert pl.attestation_path(PROVIDER).read_bytes() == before


def test_revoke_preserves_fail_closed_if_audit_fails(state, monkeypatch) -> None:
    """If audit recording fails during revocation, authority remains revoked fail-closed."""
    _write()
    assert pl.attestation_path(PROVIDER).is_file()

    def boom_audit(*args, **kwargs):
        raise OSError("audit disk error")

    monkeypatch.setattr(pl, "append_audit", boom_audit)
    with pytest.raises(OSError, match="audit disk error"):
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
    assert not pl.attestation_path(PROVIDER).exists()


def test_a_naive_now_is_read_as_utc(state) -> None:
    path = _write(now=datetime(2026, 11, 17, 12, 0))
    assert json.loads(path.read_text())["attested_at"] == "2026-11-17T12:00:00+00:00"
    assert _rows(pl.attestation_audit_path(PROVIDER))[0]["ts"] == "2026-11-17T12:00:00+00:00"


# --- revocation ---------------------------------------------------------------------------------


def test_revoke_removes_the_record_and_leaves_the_status_missing(state, policy) -> None:
    _write()
    later = NOW + timedelta(hours=1)
    assert pl.revoke_attestation(PROVIDER, "operator", "billing page changed", later) is True
    assert not pl.attestation_path(PROVIDER).exists()
    status = pl.attestation_status(policy, None, later)
    assert status["ok"] is False and any("missing" in reason for reason in status["reasons"])
    rows = _rows(pl.attestation_audit_path(PROVIDER))
    assert [row["outcome"] for row in rows] == ["attestation-written", "attestation-revoked"]
    assert rows[1]["ts"] == later.isoformat() and rows[1]["label"] == "operator"
    assert rows[1]["basis"] == "billing-page-changed"


def test_revoking_a_missing_record_is_a_clean_audited_no_op(state) -> None:
    assert pl.revoke_attestation(PROVIDER, "operator", "no record", NOW) is False
    assert not pl.attestation_path(PROVIDER).exists()
    rows = _rows(pl.attestation_audit_path(PROVIDER))
    assert len(rows) == 1 and rows[0]["outcome"] == "attestation-revoke-missing"
    assert rows[0]["basis"] == "no-record" and rows[0]["provider"] == PROVIDER


@pytest.mark.parametrize("who", ["", "   ", None])
def test_revoke_requires_a_revoker(state, who) -> None:
    _write()
    with pytest.raises(ValueError, match="revoked_by"):
        pl.revoke_attestation(PROVIDER, who, "x", NOW)
    assert pl.attestation_path(PROVIDER).is_file()


@pytest.mark.parametrize("provider", ["../escape", "a/b", "", "-leading", "x" * 65])
def test_a_provider_that_is_not_a_short_identifier_is_refused(state, provider: str) -> None:
    with pytest.raises(ValueError, match="short identifier"):
        pl.revoke_attestation(provider, "operator", "x", NOW)


# --- a rollback never undoes what another change did --------------------------------------------


def _fail_the_write_while(monkeypatch, other) -> threading.Thread:
    """Fail the next write's audit once ``other`` has finished or has reached the provider's lock."""
    real = pl._append_attestation_audit
    reached = threading.Event()
    thread = threading.Thread(target=lambda: (other(), reached.set()))
    armed = [True]
    real_try = file_lock._try_lock

    def traced(handle, shared):
        if threading.current_thread() is thread:
            reached.set()
        return real_try(handle, shared)

    def audit(provider, policy_id, outcome, *rest):
        if outcome == "attestation-written" and armed and armed.pop():
            thread.start()
            assert reached.wait(5), "the competing change never got that far"
            raise OSError("audit log disk write failure")
        return real(provider, policy_id, outcome, *rest)

    monkeypatch.setattr(file_lock, "_try_lock", traced)
    monkeypatch.setattr(pl, "_append_attestation_audit", audit)
    return thread


def test_a_failed_write_does_not_reinstate_a_record_revoked_meanwhile(state, monkeypatch) -> None:
    _write()
    thread = _fail_the_write_while(monkeypatch, lambda: pl.revoke_attestation(PROVIDER, "operator", "now", NOW))

    with pytest.raises(OSError):
        _write(now=NOW + timedelta(days=1))
    thread.join(5)

    assert not pl.attestation_path(PROVIDER).exists()


def test_a_failed_write_does_not_overwrite_a_later_successful_one(state, monkeypatch) -> None:
    _write()
    thread = _fail_the_write_while(monkeypatch, lambda: _write(attested_by="second", now=NOW + timedelta(days=2)))

    with pytest.raises(OSError):
        _write(now=NOW + timedelta(days=1))
    thread.join(5)

    assert _record()["attested_by"] == "second"


def test_a_write_is_refused_and_a_revoke_does_not_wait_while_the_record_is_locked(state, monkeypatch) -> None:
    _write()
    monkeypatch.setattr(pl, "ATTESTATION_LOCK_SECONDS", 0)

    with file_lock.locked(pl.attestation_lock_path(PROVIDER), 0):
        with pytest.raises(ValueError, match="another attestation change"):
            _write(now=NOW + timedelta(days=1))
        assert pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW) is True

    assert pl.load_attestation(PROVIDER) is None
    assert _rows(pl.attestation_audit_path(PROVIDER))[-1]["outcome"] == "attestation-revoked"


# --- names and policy files ---------------------------------------------------------------------


@pytest.mark.parametrize("who", ["_operator", "__ops__", "_"])
def test_a_name_that_starts_with_an_underscore_can_attest_and_revoke(state, who: str) -> None:
    _write(attested_by=who)

    assert pl.revoke_attestation(PROVIDER, who, "_why", NOW) is True
    assert all(row["label"][0].isalnum() for row in _rows(pl.attestation_audit_path(PROVIDER)))


def test_the_cli_attests_for_a_policy_given_as_a_file(state, monkeypatch, tmp_path: Path) -> None:
    document = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    document["provider"] = "house-provider"
    custom = tmp_path / "house.json"
    custom.write_text(json.dumps(document), encoding="utf-8")
    _interactive(monkeypatch)

    assert pl.main(["attest", str(custom), *CLI_ARGS[2:]]) == 0
    assert pl.attestation_path("house-provider").is_file()


# --- the reader decides: a record has authority only while it names the live epoch --------------


def _revoke_during(monkeypatch, step: str) -> None:
    """Revoke while the writer is at ``step``: waiting for the operator, or appending its audit row."""
    real = pl._append_attestation_audit
    armed = [True]

    def revoke_once() -> None:
        if armed and armed.pop():
            pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)

    def audit(provider, policy_id, outcome, *rest):
        result = real(provider, policy_id, outcome, *rest)
        if outcome == "attestation-written" and step == "audit":
            revoke_once()
        return result

    monkeypatch.setattr(pl, "_append_attestation_audit", audit)
    if step == "prompt":
        monkeypatch.setattr(pl.human_gate, "confirm_at_terminal", lambda *args: revoke_once() or "")


@pytest.mark.parametrize("step", ["prompt", "audit"])
def test_a_write_overtaken_by_a_revocation_never_carries_authority(state, monkeypatch, step: str) -> None:
    _revoke_during(monkeypatch, step)

    with pytest.raises(ValueError, match="revoked while"):
        _write()

    assert pl.load_attestation(PROVIDER) is None
    if step == "prompt":
        assert not pl.attestation_path(PROVIDER).exists(), "refused before anything was published"


def test_a_record_that_reappears_after_a_revocation_has_no_authority(state, policy) -> None:
    _write()
    kept = pl.attestation_path(PROVIDER).read_bytes()
    pl.revoke_attestation(PROVIDER, "operator", "rotate", NOW)
    pl.attestation_path(PROVIDER).write_bytes(kept)

    assert pl.load_attestation(PROVIDER) is None
    _write(now=NOW + timedelta(hours=1))
    pl.attestation_path(PROVIDER).write_bytes(kept)
    assert pl.load_attestation(PROVIDER) is None, "a newer epoch does not revive an older record"


def test_the_audit_row_exists_before_the_record_can_be_read(state, monkeypatch) -> None:
    seen: list[bool] = []
    real = pl._write_private_record

    def publish(path, text):
        if path == pl.attestation_path(PROVIDER):
            seen.append(pl.attestation_audit_path(PROVIDER).is_file())
        return real(path, text)

    monkeypatch.setattr(pl, "_write_private_record", publish)
    _write()

    assert seen == [True]


def test_a_write_after_a_revocation_succeeds(state) -> None:
    _write()
    pl.revoke_attestation(PROVIDER, "operator", "rotate", NOW)

    assert _write(now=NOW + timedelta(hours=1)).is_file()
    assert pl.load_attestation(PROVIDER)["attested_by"] == "operator"


def test_a_revocation_removes_the_record_even_if_it_cannot_end_the_epoch(state, monkeypatch) -> None:
    _write()
    real = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == pl.attestation_epoch_path(PROVIDER):
            raise PermissionError("denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(PermissionError):
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)

    assert not pl.attestation_path(PROVIDER).exists()


def test_a_revocation_reports_epoch_and_audit_failures_separately(state, monkeypatch) -> None:
    """An audit failure must not hide an earlier epoch-deletion failure."""
    _write()
    real = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == pl.attestation_epoch_path(PROVIDER):
            raise PermissionError("epoch denied")
        return real(self, *args, **kwargs)

    def boom_audit(*args, **kwargs):
        raise OSError("audit disk error")

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(pl, "append_audit", boom_audit)

    with pytest.raises(ExceptionGroup) as caught:
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)

    assert not pl.attestation_path(PROVIDER).exists()
    messages = {str(exc) for exc in caught.value.exceptions}
    assert "epoch denied" in messages and "audit disk error" in messages


def test_an_epoch_that_cannot_be_read_refuses(state, policy, monkeypatch) -> None:
    _write()

    def unreadable(_name):
        raise PermissionError("denied")

    monkeypatch.setattr(pl, "_live_epoch", unreadable)

    assert pl.load_attestation(PROVIDER) == {}
    assert pl.attestation_status(policy, pl.load_attestation(PROVIDER), NOW)["ok"] is False


def test_a_record_written_before_epochs_is_honoured_until_replaced_or_revoked(state, policy, monkeypatch) -> None:
    path = pl.attestation_path(PROVIDER)
    path.parent.mkdir(parents=True)
    legacy = {"provider": PROVIDER, "attested_at": NOW.isoformat(), "attested_by": "operator", **FACTS}
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert pl.load_attestation(PROVIDER) == legacy

    _interactive(monkeypatch, "no")
    with pytest.raises(ValueError):
        _write()
    assert pl.load_attestation(PROVIDER) == legacy, "a refused write changes nothing"

    pl.revoke_attestation(PROVIDER, "operator", "rotate", NOW)
    assert pl.load_attestation(PROVIDER) is None


def _policy_file(tmp_path: Path, fields: list[str]) -> Path:
    document = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    document["provider"] = "house-provider"
    document["operator_attestation"]["fields"] = fields
    custom = tmp_path / "house.json"
    custom.write_text(json.dumps(document), encoding="utf-8")
    return custom


def test_the_cli_attests_exactly_the_facts_the_policy_lists(state, monkeypatch, tmp_path: Path) -> None:
    _interactive(monkeypatch)

    code = pl.main(["attest", str(_policy_file(tmp_path, ["payg_inactive"])), "--payg-inactive", "--by", "operator"])

    record = json.loads(pl.attestation_path("house-provider").read_text(encoding="utf-8"))
    assert code == 0 and record["payg_inactive"] is True and "plan_is_free" not in record


def test_the_cli_refuses_a_fact_it_cannot_ask_for(state, monkeypatch, tmp_path: Path, capsys) -> None:
    _interactive(monkeypatch)

    code = pl.main(["attest", str(_policy_file(tmp_path, ["a_new_fact"])), "--by", "operator"])

    assert code == 2 and "a_new_fact" in capsys.readouterr().err


def test_the_cli_reports_a_writer_refusal_without_a_traceback(state, monkeypatch, capsys) -> None:
    _interactive(monkeypatch)

    def refuse(*args, **kwargs):
        raise ValueError("refused: another attestation change is in progress; nothing changed")

    monkeypatch.setattr(pl, "write_attestation_record", refuse)

    assert pl.main(CLI_ARGS) == 2
    printed = capsys.readouterr()
    assert "another attestation change" in printed.err and "attestation written" not in printed.out


def test_the_record_is_written_byte_for_byte_on_every_platform(state, monkeypatch) -> None:
    opened: list[object] = []
    real = pl.os.fdopen

    def fdopen(fd, mode="r", *args, **kwargs):
        opened.append(kwargs.get("newline"))
        return real(fd, mode, *args, **kwargs)

    monkeypatch.setattr(pl.os, "fdopen", fdopen)
    _write()

    assert opened and set(opened) == {"\n"}, "no newline translation"


def test_nothing_is_read_back_after_the_record_is_published(state, monkeypatch) -> None:
    real_publish, real_epoch = pl._write_private_record, pl._live_epoch
    published = threading.Event()

    def publish(path, text):
        real_publish(path, text)
        if path == pl.attestation_path(PROVIDER):
            published.set()

    def epoch(name):
        if published.is_set():
            raise PermissionError("a read after publishing would report a failure for a record that counts")
        return real_epoch(name)

    monkeypatch.setattr(pl, "_write_private_record", publish)
    monkeypatch.setattr(pl, "_live_epoch", epoch)

    assert _write().is_file() and published.is_set()


@pytest.mark.parametrize("pause_before", ["_issue_epoch", "confirm_at_terminal"])
def test_a_revocation_during_a_write_wins_even_before_any_epoch_exists(state, monkeypatch, pause_before: str) -> None:
    owner = pl if pause_before == "_issue_epoch" else pl.human_gate
    real = getattr(owner, pause_before)
    armed = [True]

    def revoke_first(*args, **kwargs):
        if armed and armed.pop():
            pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, pause_before, revoke_first)

    with pytest.raises(ValueError, match="revoked while"):
        _write()
    assert pl.load_attestation(PROVIDER) is None

    assert _write(now=NOW + timedelta(hours=1)).is_file(), "a write started after the revocation succeeds"
    assert pl.load_attestation(PROVIDER)["attested_by"] == "operator"


def test_when_the_epoch_cannot_be_deleted_the_mark_still_kills_an_in_flight_write_at_the_reader(
    state, monkeypatch,
) -> None:
    """Case (2): epoch unlink fails; a record published after that revoke still has no authority at the reader."""
    ready = threading.Event()
    go = threading.Event()
    real = pl._write_private_record

    def publish(path, text):
        if path == pl.attestation_path(PROVIDER):
            ready.set()
            assert go.wait(timeout=5), "revocation never finished"
        return real(path, text)

    real_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == pl.attestation_epoch_path(PROVIDER):
            raise PermissionError("denied")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(pl, "_write_private_record", publish)
    monkeypatch.setattr(Path, "unlink", unlink)

    errors: list[BaseException] = []

    def revoker() -> None:
        assert ready.wait(timeout=5), "writer never reached publish"
        try:
            pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
        except BaseException as exc:  # noqa: BLE001 — collect the fence error for the main thread
            errors.append(exc)
        finally:
            go.set()

    thread = threading.Thread(target=revoker)
    thread.start()
    path = _write()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], PermissionError)

    assert path.is_file() and pl.attestation_epoch_path(PROVIDER).is_file()
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert "epoch" in on_disk and "revocation" in on_disk
    assert pl.load_attestation(PROVIDER) is None


def test_a_revocation_that_cannot_leave_its_mark_still_ends_the_epoch(state, monkeypatch) -> None:
    _write()
    kept = pl.attestation_path(PROVIDER).read_bytes()
    real = pl._write_private_record

    def full(path, text):
        if path == pl.attestation_revocation_path(PROVIDER):
            raise OSError("no space")
        return real(path, text)

    monkeypatch.setattr(pl, "_write_private_record", full)
    with pytest.raises(OSError, match="no space"):
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)

    pl.attestation_path(PROVIDER).write_bytes(kept)
    assert pl.load_attestation(PROVIDER) is None


def test_a_writer_holding_a_live_epoch_is_fenced_when_the_epoch_cannot_be_deleted(state, monkeypatch) -> None:
    _write()
    real_check, real_unlink = pl.human_gate.confirm_at_terminal, Path.unlink
    armed = [True]

    def stuck(path, *args, **kwargs):
        if path == pl.attestation_epoch_path(PROVIDER):
            raise OSError("cannot delete")
        return real_unlink(path, *args, **kwargs)

    def revoke_first(*args, **kwargs):
        if armed and armed.pop():  # the writer already holds the live epoch
            monkeypatch.setattr(Path, "unlink", stuck)
            with pytest.raises(OSError, match="cannot delete"):
                pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
            monkeypatch.setattr(Path, "unlink", real_unlink)
        return real_check(*args, **kwargs)

    monkeypatch.setattr(pl.human_gate, "confirm_at_terminal", revoke_first)

    with pytest.raises(ValueError, match="revoked while"):
        _write(now=NOW + timedelta(minutes=1))

    assert pl.attestation_epoch_path(PROVIDER).is_file(), "the epoch really did survive"
    assert pl.load_attestation(PROVIDER) is None


def _unlink_fails_for(monkeypatch, target: Path, message: str) -> None:
    real = Path.unlink

    def stuck(path, *args, **kwargs):
        if path == target:
            raise OSError(message)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", stuck)


def test_a_failed_revocation_reports_every_step_and_hides_none(state, monkeypatch) -> None:
    _write()
    _unlink_fails_for(monkeypatch, pl.attestation_epoch_path(PROVIDER), "cannot delete epoch")

    def boom(*args, **kwargs):
        raise OSError("audit disk error")

    monkeypatch.setattr(pl, "append_audit", boom)

    with pytest.raises(ExceptionGroup) as caught:
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)

    assert [str(error) for error in caught.value.exceptions] == ["cannot delete epoch", "audit disk error"]
    notes = " ".join(caught.value.__notes__)
    for outcome in ("mark=done", "epoch=failed (OSError)", "record=done", "audit=failed (OSError)"):
        assert outcome in notes
    assert pl.load_attestation(PROVIDER) is None


def test_a_record_that_cannot_be_removed_is_still_fenced_and_audited(state, monkeypatch) -> None:
    _write()
    _unlink_fails_for(monkeypatch, pl.attestation_path(PROVIDER), "cannot delete record")

    with pytest.raises(OSError, match="cannot delete record") as caught:
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)

    assert "record=failed (OSError)" in " ".join(caught.value.__notes__)
    assert _rows(pl.attestation_audit_path(PROVIDER))[-1]["outcome"] == "attestation-revoke-failed"
    assert pl.attestation_path(PROVIDER).exists() and pl.load_attestation(PROVIDER) is None


def test_a_failed_mark_write_before_any_epoch_still_defeats_an_in_flight_writer(state, monkeypatch) -> None:
    """Atomic mark write fails and no epoch exists yet: the best-effort mark still fences the writer."""
    real_issue = pl._issue_epoch
    real_write = pl._write_private_record
    armed = [True]

    def pause_before_epoch(name: str) -> str:
        if armed and armed.pop():
            def fail_mark(path, text):
                if path == pl.attestation_revocation_path(PROVIDER):
                    raise OSError("no space")
                return real_write(path, text)

            monkeypatch.setattr(pl, "_write_private_record", fail_mark)
            with pytest.raises(OSError, match="no space"):
                pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
            monkeypatch.setattr(pl, "_write_private_record", real_write)
        return real_issue(name)

    monkeypatch.setattr(pl, "_issue_epoch", pause_before_epoch)

    with pytest.raises(ValueError, match="revoked while"):
        _write()
    assert pl.load_attestation(PROVIDER) is None


def test_a_revocation_during_load_policy_still_defeats_the_writer(state, monkeypatch) -> None:
    """The mark is sampled before load_policy, so a revocation during that call still wins."""
    real_load = pl.load_policy
    armed = [True]

    def revoke_during_load(path_or_id):
        if armed and armed.pop():
            pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)
        return real_load(path_or_id)

    monkeypatch.setattr(pl, "load_policy", revoke_during_load)

    with pytest.raises(ValueError, match="revoked while"):
        _write()
    assert pl.load_attestation(PROVIDER) is None


@pytest.mark.parametrize("step", ["write", "fsync", "rename"])
def test_a_failed_epoch_write_without_hard_links_leaves_nothing_behind(state, monkeypatch, step: str) -> None:
    def no_links(*_args, **_kwargs):
        raise OSError("hard links are not supported")

    monkeypatch.setattr(pl.os, "link", no_links)
    real_fsync = pl.os.fsync

    if step == "write":
        real_fdopen = pl.os.fdopen

        def torn_fdopen(fd, *args, **kwargs):
            handle = real_fdopen(fd, *args, **kwargs)
            handle.write = lambda _text: (_ for _ in ()).throw(OSError("disk full"))
            return handle

        monkeypatch.setattr(pl.os, "fdopen", torn_fdopen)
    elif step == "fsync":
        def fsync_fails(descriptor):
            raise OSError("disk full")

        monkeypatch.setattr(pl.os, "fsync", fsync_fails)
    else:
        def rename_fails(src, dst):
            raise OSError("disk full")

        monkeypatch.setattr(pl, "_rename_exclusive", rename_fails)

    with pytest.raises(OSError, match="disk full"):
        pl._issue_epoch(PROVIDER)
    assert not pl.attestation_epoch_path(PROVIDER).exists()

    monkeypatch.undo()
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(state))
    monkeypatch.setattr(pl.os, "link", no_links)
    assert pl._issue_epoch(PROVIDER) == pl._live_epoch(PROVIDER)


def test_epoch_publish_without_hard_links_never_removes_another_writers_epoch(state, monkeypatch) -> None:
    """When a peer wins the name before exclusive rename, that peer's epoch stays and becomes the live one."""
    def no_links(*_args, **_kwargs):
        raise OSError("hard links are not supported")

    monkeypatch.setattr(pl.os, "link", no_links)
    path = pl.attestation_epoch_path(PROVIDER)
    real_live, reads = pl._live_epoch, {"n": 0}

    def live_once_absent(provider: str):
        reads["n"] += 1
        if reads["n"] == 1:
            return None
        return real_live(provider)

    monkeypatch.setattr(pl, "_live_epoch", live_once_absent)
    real_rename = pl._rename_exclusive

    def peer_then_rename(src, dst):
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        Path(dst).write_text("peer\n", encoding="utf-8")
        return real_rename(src, dst)

    monkeypatch.setattr(pl, "_rename_exclusive", peer_then_rename)

    assert pl._issue_epoch(PROVIDER) == "peer"
    assert path.read_text(encoding="utf-8") == "peer\n"


def test_a_legacy_record_that_survives_a_revocation_has_no_authority(state, monkeypatch) -> None:
    monkeypatch.setattr(pl.human_gate, "device_owner_required", lambda: False)
    path = pl.attestation_path(PROVIDER)
    path.parent.mkdir(parents=True)
    legacy = {"provider": PROVIDER, "attested_at": NOW.isoformat(), "attested_by": "operator", **FACTS}
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert pl.load_attestation(PROVIDER) == legacy
    real_unlink = Path.unlink

    def stuck(self, *args, **kwargs):
        if self == path:
            raise PermissionError("held open")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", stuck)
    with pytest.raises(PermissionError):
        pl.revoke_attestation(PROVIDER, "operator", "emergency", NOW)

    assert path.exists() and pl.load_attestation(PROVIDER) is None


def test_a_legacy_record_is_refused_when_the_revocation_mark_cannot_be_read(state, monkeypatch) -> None:
    monkeypatch.setattr(pl.human_gate, "device_owner_required", lambda: False)
    path = pl.attestation_path(PROVIDER)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"provider": PROVIDER, **FACTS}), encoding="utf-8")
    pl.attestation_revocation_path(PROVIDER).mkdir(parents=True)  # reading it fails

    assert pl.load_attestation(PROVIDER) == {}

@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_epoch_fallback_exposes_only_synced_complete_state(
    state: Path, monkeypatch: pytest.MonkeyPatch, step: str,
) -> None:
    """The fallback may fail before publication, then publishes once on retry."""
    import errno

    path = pl.attestation_epoch_path(PROVIDER)
    real_replace = pl.os.replace
    attempts = []

    def unavailable(*_args: object) -> None:
        raise OSError(errno.ENOSYS, "operation unavailable")

    def publish(staged: Path, live: Path) -> None:
        attempts.append(staged.read_text(encoding="utf-8").strip())
        assert live == path and pl._live_epoch(PROVIDER) is None
        if step == "replace" and len(attempts) == 1:
            raise OSError("publication failed")
        real_replace(staged, live)

    monkeypatch.setattr(pl.os, "link", unavailable)
    monkeypatch.setattr(pl, "_rename_exclusive", unavailable)
    monkeypatch.setattr(pl.os, "replace", publish)
    with monkeypatch.context() as failure:
        if step == "fsync":
            def fail_sync(_fd: int) -> None:
                raise OSError("publication failed")
            failure.setattr(pl.os, "fsync", fail_sync)
        with pytest.raises(OSError, match="publication failed"):
            pl._issue_epoch(PROVIDER)
    assert not path.exists()
    assert pl._issue_epoch(PROVIDER) == attempts[-1] == pl._live_epoch(PROVIDER)


def test_rotation_before_commit_refuses_the_old_approval(
    state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key changed during confirmation invalidates the old proof before any write."""
    gate = pl.human_gate
    key_path = pl.approval_key_dir() / gate.KEY_FILE
    gate._publish_key(key_path.parent, "old", replace=True)
    monkeypatch.setattr(gate, "device_owner_required", lambda: True)

    def confirm(*_args: object) -> str:
        gate._publish_key(key_path.parent, "new", replace=True)
        return "old"

    monkeypatch.setattr(gate, "confirm_at_terminal", confirm)
    monkeypatch.setattr(gate, "signature_is_valid", lambda _payload, proof, _dir: proof == key_path.read_text())
    with pytest.raises(gate.HumanGateRefused, match="signature did not verify"):
        _write()
    assert not pl.attestation_path(PROVIDER).exists()


def test_rotation_cannot_publish_during_record_commit(
    state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second thread cannot take the publication lock during a signed write."""
    gate = pl.human_gate
    key_dir = pl.approval_key_dir()
    gate._publish_key(key_dir, "old", replace=True)
    monkeypatch.setattr(pl, "ATTESTATION_LOCK_SECONDS", 0)
    monkeypatch.setattr(gate, "device_owner_required", lambda: True)
    monkeypatch.setattr(gate, "confirm_at_terminal", lambda *_args: "old")
    monkeypatch.setattr(gate, "signature_is_valid", lambda *_args: True)
    install = pl._install_record
    refusals = []

    def save(*args: object) -> Path:
        def rotate() -> None:
            try:
                gate._publish_key(key_dir, "new", replace=True)
            except gate.HumanGateRefused as exc:
                refusals.append(str(exc))

        thread = threading.Thread(target=rotate)
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        return install(*args)

    monkeypatch.setattr(pl, "_install_record", save)
    _write()
    assert refusals == ["refused: approval key is busy; nothing changed"]
    assert (key_dir / gate.KEY_FILE).read_text() == "old"


def test_signed_attestation_reader_checks_provider_even_with_matching_fences(
    state: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A copied record still refuses after the destination epoch and mark are made identical."""
    gate = pl.human_gate
    monkeypatch.setattr(gate, "device_owner_required", lambda: True)
    monkeypatch.setattr(gate, "confirm_at_terminal", lambda *_args: "proof")
    monkeypatch.setattr(gate, "signature_is_valid", lambda _payload, proof, _dir: proof == "proof")
    pl.revoke_attestation(PROVIDER, "operator", "rotate", NOW)
    original = _write()
    other = "house-provider"
    pl.attestation_epoch_path(other).write_bytes(pl.attestation_epoch_path(PROVIDER).read_bytes())
    pl.attestation_revocation_path(other).write_bytes(pl.attestation_revocation_path(PROVIDER).read_bytes())
    pl.attestation_path(other).write_bytes(original.read_bytes())
    assert pl._is_live(other, _record())
    assert pl.load_attestation(PROVIDER) is not None
    assert pl.load_attestation(other) is None
