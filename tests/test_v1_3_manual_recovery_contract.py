"""V1-3 manual recovery contract: freeze, proving store, and live-path regressions."""
from __future__ import annotations

import json
import multiprocessing
import os
import signal
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from perpetua.coordination import authority_service
from perpetua.coordination import manual_recovery_contract as recovery
from perpetua.coordination import private_authority
from perpetua.coordination.manual_recovery_contract import (
    REPLACEMENT_CLOCK_TOLERANCE_SECONDS,
    RECONCILE_SCOPE,
    REPLAY_RETENTION_MODE,
    WRITE_SCOPE,
    ClockPolicy,
    ProvingRecoveryStore,
    StaleHolder,
    VerifiedPrincipal,
    classify_clock_sample,
    public_receipt,
    verify_principal,
)
from perpetua.coordination.private_authority import Authority, ClockRegression, Conflict


@pytest.fixture(autouse=True)
def require_posix_qualified_interpreter() -> None:
    """The proving store and live core share the POSIX SQLite floor."""
    if os.name != "posix":
        pytest.skip("V1-3 recovery proving supports POSIX only")
    if sqlite3.sqlite_version_info < (3, 51, 3):
        pytest.skip("private authority requires SQLite >= 3.51.3")


def _operator(*scopes: str) -> Any:
    """Return a principal-bearing verifier with the given scopes."""
    granted = frozenset(scopes)

    def authenticate(credential: Any, scope: str) -> VerifiedPrincipal:
        """Return the frozen operator principal; credential is not the identity."""
        return VerifiedPrincipal("operator-1", granted)

    return authenticate


def _other_operator() -> Any:
    """Return a different principal with write and reconcile scopes."""

    def authenticate(credential: Any, scope: str) -> VerifiedPrincipal:
        """Return a second operator principal for cross-principal replay tests."""
        return VerifiedPrincipal("operator-2", frozenset({WRITE_SCOPE, RECONCILE_SCOPE}))

    return authenticate


def _worker() -> Any:
    """Return a write-only worker principal."""

    def authenticate(credential: Any, scope: str) -> VerifiedPrincipal:
        """Return a write-only worker principal."""
        return VerifiedPrincipal("worker-1", frozenset({WRITE_SCOPE}))

    return authenticate


def test_frozen_constants_match_the_decision_packet() -> None:
    """The proving module carries the packet's numeric and error freezes."""
    assert recovery.LIVE_WRITE_PATH_CLOCK_TOLERANCE_SECONDS == 0.0
    assert REPLACEMENT_CLOCK_TOLERANCE_SECONDS == 5.0
    assert REPLAY_RETENTION_MODE == "live_fence"
    assert recovery.STALE_HOLDER_CODE == "stale_holder"
    assert StaleHolder("stale holder").to_dict() == {
        "status": 409,
        "error": {"code": "stale_holder", "message": "stale holder", "retryable": False},
    }
    assert recovery.DISPOSITIONS == {
        "hold", "requeue_same_reservation", "transfer_reservation", "abandon",
    }
    assert "clock_tolerance_seconds" not in recovery.PENDING_SETH
    assert recovery.PENDING_SETH["stale_holder_on_live_handle_routes"] is False
    receipt = public_receipt("t", "claim", 1, 2)
    assert receipt["authoritative"] is False
    assert recovery.PUBLIC_RECEIPT_FORBIDDEN.isdisjoint(receipt)


def test_boolean_true_is_not_a_principal() -> None:
    """The live boolean verifier cannot authorize replay or recovery."""
    with pytest.raises(private_authority.Unauthenticated):
        verify_principal(lambda credential, scope: True, "token", WRITE_SCOPE)
    with pytest.raises(private_authority.Unauthenticated):
        verify_principal(
            lambda credential, scope: VerifiedPrincipal(str(credential), frozenset({WRITE_SCOPE})),
            "token",
            WRITE_SCOPE,
        )


def test_live_clock_sample_with_zero_tolerance_is_beyond_bound() -> None:
    """Any backward sample is beyond the live bound of zero."""
    policy = ClockPolicy()
    assert classify_clock_sample(10.0, 10.0, quarantined=False, policy=policy).kind == "equal"
    assert classify_clock_sample(11.0, 10.0, quarantined=False, policy=policy).kind == "forward"
    assert classify_clock_sample(9.0, 10.0, quarantined=False, policy=policy).kind == "beyond_bound"
    proposed = ClockPolicy(tolerance_seconds=REPLACEMENT_CLOCK_TOLERANCE_SECONDS)
    in_bound = classify_clock_sample(5.0, 10.0, quarantined=False, policy=proposed)
    assert in_bound.kind == "in_bound"
    assert in_bound.effective_time == 10.0
    assert classify_clock_sample(4.9, 10.0, quarantined=False, policy=proposed).kind == "beyond_bound"


def test_live_authority_still_uses_strict_clock_and_durable_quarantine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replacement tolerance must not leak into Authority._advance_clock."""
    clock = [100.0]
    monkeypatch.setattr(private_authority, "_utc_now", lambda: clock[0])
    path = tmp_path / "live"
    authority = Authority(path)
    authority.add("task")
    clock[0] = 200.0
    handle = authority.claim("task", "worker")
    clock[0] = 199.0
    with pytest.raises(ClockRegression) as caught:
        authority.complete(handle)
    assert caught.value.code == "clock_regressed"
    assert caught.value.retryable is False
    assert "clock_regressed" not in private_authority.ERROR_MAP
    with sqlite3.connect(path / "queue.sqlite3") as db:
        assert db.execute("SELECT high_water, quarantined FROM clock_high_water").fetchone() == (200.0, 1)
    clock[0] = 500.0
    restarted = Authority(path)
    with pytest.raises(ClockRegression):
        restarted.complete(handle)
    assert restarted.get("task")["state"] == "claimed"


def test_live_handle_routes_still_return_conflict_not_stale_holder(
    tmp_path: Path,
) -> None:
    """Seth table only: live renew/complete/fail/release stay ``conflict``."""
    authority = Authority(tmp_path / "live")
    authority.add("task")
    handle = authority.claim("task", "worker")
    stale = replace(handle, generation=handle.generation + 1)
    with pytest.raises(Conflict, match="stale acquisition") as caught:
        authority.complete(stale)
    assert caught.value.code == "conflict"
    assert caught.value.code != recovery.STALE_HOLDER_CODE
    source = Path(private_authority.__file__).read_text(encoding="utf-8")
    assert "stale_holder" not in source
    assert "StaleHolder" not in Path(authority_service.__file__).read_text(encoding="utf-8")


def test_compat_shims_still_reexport_canonical_cli() -> None:
    """Caller-migration shims remain; V1-3 does not delete them."""
    from orchestrator.coordination import cli as core_cli
    from orchestrator.coordination.liveness import _heartbeat_cleanup

    scripts = Path(__file__).resolve().parent.parent / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        import agent_coordination
        import agent_coordination_core
        import agent_coordination_legacy
        import agent_coordination_phases
    finally:
        sys.path.remove(str(scripts))
    for module in (
        agent_coordination,
        agent_coordination_core,
        agent_coordination_legacy,
        agent_coordination_phases,
    ):
        assert module._heartbeat_cleanup is _heartbeat_cleanup
        assert module.main is core_cli.main


def test_authority_service_has_no_recovery_or_replay_route(tmp_path: Path) -> None:
    """Serving activation stays held: the live dispatcher has no recover route."""
    authority = Authority(tmp_path / "live")
    service = authority_service.AuthorityService(authority, authenticate=lambda *_: True)
    service.start()
    status, body = service.handle_request(
        "POST", "/authority/recover", body={"task_id": "t", "disposition": "hold"},
    )
    assert status == 404
    assert body["error"]["code"] == "task_not_found"
    source = Path(authority_service.__file__).read_text(encoding="utf-8")
    assert "/authority/recover" not in source
    assert "request_key" not in source


def test_atomic_claim_replay_same_principal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A lost reply is recovered by replaying the original key as the same principal."""
    monkeypatch.setattr(recovery, "_utc_now", lambda: 100.0)
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    first = store.claim(
        authenticate=_worker(), credential="secret-token", request_key="claim-1",
        task_id="task", incarnation="worker-a",
    )
    replayed = store.claim(
        authenticate=_worker(), credential="other-secret", request_key="claim-1",
        task_id="task", incarnation="worker-a",
    )
    assert replayed == first
    with pytest.raises(Conflict, match="different arguments"):
        store.claim(
            authenticate=_worker(), credential="secret-token", request_key="claim-1",
            task_id="task", incarnation="worker-b",
        )
    with pytest.raises(private_authority.Forbidden):
        store.claim(
            authenticate=_other_operator(), credential="secret-token", request_key="claim-1",
            task_id="task", incarnation="worker-a",
        )


def test_replay_retention_is_fence_bound_not_calendar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A calendar gap does not expire replay while the live fence still matches."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    first = store.claim(
        authenticate=_worker(), credential="tok", request_key="claim-1",
        task_id="task", incarnation="worker-a",
    )
    clock[0] = 100.0 + 8 * 24 * 60 * 60
    replayed = store.claim(
        authenticate=_worker(), credential="tok", request_key="claim-1",
        task_id="task", incarnation="worker-a",
    )
    assert replayed == first


def _claimed(store: ProvingRecoveryStore) -> dict[str, Any]:
    """Claim the proving task as worker-a and return the private handle."""
    return store.claim(
        authenticate=_worker(), credential="tok", request_key="claim-live",
        task_id="task", incarnation="worker-a",
    )


def test_four_dispositions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each named disposition matches the design receipt invariants."""
    monkeypatch.setattr(recovery, "_utc_now", lambda: 50.0)
    operator = _operator(WRITE_SCOPE, RECONCILE_SCOPE)

    held = ProvingRecoveryStore(tmp_path / "hold")
    held.add("task")
    handle = _claimed(held)
    receipt = held.recover(
        authenticate=operator, credential="op-tok", request_key="rec-hold",
        task_id="task", disposition="hold",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1, expected_recipient="worker-a",
    )
    assert receipt["disposition"] == "hold"
    assert held.get("task")["state"] == "claimed"
    assert held.recover(
        authenticate=operator, credential="op-tok", request_key="rec-hold",
        task_id="task", disposition="hold",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1, expected_recipient="worker-a",
    ) == receipt

    requeued = ProvingRecoveryStore(tmp_path / "requeue")
    requeued.add("task")
    handle = _claimed(requeued)
    receipt = requeued.recover(
        authenticate=operator, credential="op-tok", request_key="rec-requeue",
        task_id="task", disposition="requeue_same_reservation",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1, expected_recipient="worker-a",
        evidence_retry_ok=True,
    )
    snapshot = requeued.get("task")
    assert snapshot["state"] == "queued"
    assert snapshot["reservation_recipient"] == "worker-a"
    assert snapshot["retry_budget"] == 0
    with pytest.raises(StaleHolder):
        requeued.claim(
            authenticate=_worker(), credential="tok", request_key="claim-live",
            task_id="task", incarnation="worker-a",
        )
    second = requeued.claim(
        authenticate=_worker(), credential="tok", request_key="claim-2",
        task_id="task", incarnation="worker-a",
    )
    assert second["generation"] == handle["generation"] + 1

    transferred = ProvingRecoveryStore(tmp_path / "transfer")
    transferred.add("task")
    handle = _claimed(transferred)
    receipt = transferred.recover(
        authenticate=operator, credential="op-tok", request_key="rec-xfer",
        task_id="task", disposition="transfer_reservation",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1, expected_recipient="worker-a",
        target_recipient="worker-b",
    )
    snapshot = transferred.get("task")
    assert snapshot["state"] == "queued"
    assert snapshot["reservation_recipient"] == "worker-b"
    assert snapshot["reservation_version"] == 2
    with pytest.raises(StaleHolder):
        transferred.recover(
            authenticate=operator, credential="op-tok", request_key="rec-xfer-stale",
            task_id="task", disposition="transfer_reservation",
            expected_generation=handle["generation"], expected_version=handle["version"],
            expected_reservation_version=1, target_recipient="worker-c",
        )

    abandoned = ProvingRecoveryStore(tmp_path / "abandon")
    abandoned.add("task")
    handle = _claimed(abandoned)
    receipt = abandoned.recover(
        authenticate=operator, credential="op-tok", request_key="rec-abandon",
        task_id="task", disposition="abandon",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1,
    )
    assert abandoned.get("task")["state"] == "abandoned"
    assert abandoned.recover(
        authenticate=operator, credential="op-tok", request_key="rec-abandon",
        task_id="task", disposition="abandon",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1,
    ) == receipt
    with pytest.raises(private_authority.InvalidRequest, match="unresolved"):
        blocked = ProvingRecoveryStore(tmp_path / "abandon-blocked")
        blocked.add("task")
        handle = _claimed(blocked)
        blocked.recover(
            authenticate=operator, credential="op-tok", request_key="rec-hold-first",
            task_id="task", disposition="hold",
            expected_generation=handle["generation"], expected_version=handle["version"],
            expected_reservation_version=1,
        )
        blocked.recover(
            authenticate=operator, credential="op-tok", request_key="rec-abandon-blocked",
            task_id="task", disposition="abandon",
            expected_generation=handle["generation"], expected_version=handle["version"],
            expected_reservation_version=1, unresolved_effect=True,
        )


def test_worker_cannot_reconcile_or_recover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Write-only principals cannot reconcile the clock or apply dispositions."""
    monkeypatch.setattr(recovery, "_utc_now", lambda: 10.0)
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    handle = _claimed(store)
    with pytest.raises(private_authority.Forbidden):
        store.recover(
            authenticate=_worker(), credential="tok", request_key="rec-1",
            task_id="task", disposition="hold",
            expected_generation=handle["generation"], expected_version=handle["version"],
            expected_reservation_version=1,
        )
    with pytest.raises(private_authority.Forbidden):
        store.reconcile_clock(
            authenticate=_worker(), credential="tok",
            accepted_high_water=20.0, evidence_kind="trusted-ntp", incident_id="ignored",
        )


def test_stale_holder_fencing_after_renew_or_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored claim handle cannot be replayed after the live fence moves."""
    monkeypatch.setattr(recovery, "_utc_now", lambda: 80.0)
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    first = store.claim(
        authenticate=_worker(), credential="tok", request_key="claim-1",
        task_id="task", incarnation="worker-a",
    )
    operator = _operator(WRITE_SCOPE, RECONCILE_SCOPE)
    store.recover(
        authenticate=operator, credential="op", request_key="rec-xfer",
        task_id="task", disposition="transfer_reservation",
        expected_generation=first["generation"], expected_version=first["version"],
        expected_reservation_version=1, expected_recipient="worker-a",
        target_recipient="worker-b",
    )
    with pytest.raises(StaleHolder) as caught:
        store.claim(
            authenticate=_worker(), credential="tok", request_key="claim-1",
            task_id="task", incarnation="worker-a",
        )
    assert caught.value.code == "stale_holder"
    assert caught.value.status == 409


def test_proposed_tolerance_refuses_new_claim_but_allows_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seth freeze: in-bound samples do not issue or renew acquisitions."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    handle = _claimed(store)
    store.add("other")
    clock[0] = 99.0
    with pytest.raises(ClockRegression, match="in-bound"):
        store.claim(
            authenticate=_worker(), credential="tok", request_key="claim-new",
            task_id="other", incarnation="worker-a",
        )
    clock[0] = 101.0
    store = ProvingRecoveryStore(tmp_path / "prove")
    with pytest.raises(ClockRegression, match="requires reconciliation"):
        store.claim(
            authenticate=_worker(), credential="tok", request_key="claim-new",
            task_id="other", incarnation="worker-a",
        )
    store.reconcile_clock(
        authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
        accepted_high_water=101.0, evidence_kind="trusted-ntp",
        incident_id=store.inspect_clock_incident(authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op")["incident_id"],
    )
    store = ProvingRecoveryStore(tmp_path / "prove")
    with store._transaction() as db:
        assert db.execute(
            "SELECT previous_high_water, accepted_high_water, evidence_kind FROM clock_reconciliations"
        ).fetchall() == [(100.0, 101.0, "trusted-ntp")]
    resumed = store.claim(
        authenticate=_worker(), credential="tok", request_key="claim-new",
        task_id="other", incarnation="worker-a",
    )
    assert resumed["claimed_at"] == 101.0
    clock[0] = 99.0
    receipt = store.recover(
        authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
        request_key="rec-hold", task_id="task", disposition="hold",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1,
    )
    assert receipt["disposition"] == "hold"
    clock[0] = 90.0
    with pytest.raises(ClockRegression, match="moved backward"):
        store.recover(
            authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
            request_key="rec-hold-2", task_id="task", disposition="hold",
            expected_generation=handle["generation"], expected_version=handle["version"],
            expected_reservation_version=1,
        )


def test_in_bound_hold_survives_failed_recover_and_refuses_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hold survives a stale fence and blocks new queue entries through catch-up."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove-recover")
    store.add("task")
    handle = _claimed(store)
    store.add("other")
    clock[0] = 99.0
    with pytest.raises(StaleHolder, match="stale holder"):
        store.recover(
            authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
            request_key="bad-rec", task_id="task", disposition="hold",
            expected_generation=handle["generation"],
            expected_version=handle["version"] + 1,
            expected_reservation_version=1,
        )
    clock[0] = 101.0
    store = ProvingRecoveryStore(tmp_path / "prove-recover")
    with pytest.raises(ClockRegression, match="requires reconciliation"):
        store.claim(
            authenticate=_worker(), credential="tok", request_key="claim-after-stale",
            task_id="other", incarnation="worker-a",
        )

    clock[0] = 100.0
    store = ProvingRecoveryStore(tmp_path / "prove-add")
    store.add("task")
    clock[0] = 97.0
    with pytest.raises(ClockRegression, match="in-bound"):
        store.add("other")
    clock[0] = 101.0
    store = ProvingRecoveryStore(tmp_path / "prove-add")
    with closing(store._connect()) as db:
        assert db.execute("SELECT id FROM tasks").fetchall() == [("task",)]
        assert db.execute("SELECT COUNT(*) FROM audit").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM outbox").fetchone() == (1,)
    with pytest.raises(ClockRegression, match="requires reconciliation"):
        store.add("other")
    with pytest.raises(ClockRegression, match="requires reconciliation"):
        store.claim(
            authenticate=_worker(), credential="tok", request_key="claim-after-add-refusal",
            task_id="other", incarnation="worker-a",
        )


def test_in_bound_clock_hold_survives_rollback_of_partial_business_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later write failure preserves the hold and rolls back the task update."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove")

    store.add("task")
    handle = _claimed(store)

    def fail_audit(*_args: object) -> None:
        """Interrupt the mutation after the unresolved effect flag was written."""
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(store, "_audit", fail_audit)
    clock[0] = 99.0
    with pytest.raises(RuntimeError, match="synthetic audit failure"):
        store.recover(
            authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
            request_key="rollback", task_id="task", disposition="hold",
            expected_generation=handle["generation"], expected_version=handle["version"],
            expected_reservation_version=1,
        )
    with closing(store._connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone() == (1,)
        assert db.execute("SELECT unresolved_effect FROM proving_recovery_meta").fetchone() == (0,)
        assert db.execute("SELECT id FROM clock_reconciliation_pending").fetchall() == [(1,)]


def test_in_bound_recover_guards_and_rechecks_the_new_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each write transaction checks its journal mode and clock under lock."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    handle = _claimed(store)
    original_connect = store._connect
    statements: list[str] = []

    def connect() -> sqlite3.Connection:
        """Trace transaction boundaries on the proving connection."""
        db = original_connect()
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(store, "_connect", connect)
    clock[0] = 99.0
    result = store.recover(
        authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
        request_key="rec-hold", task_id="task", disposition="hold",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1,
    )
    assert result["disposition"] == "hold"
    assert [sql for sql in statements if sql in {"BEGIN IMMEDIATE", "PRAGMA journal_mode", "COMMIT"}] == [
        "BEGIN IMMEDIATE", "PRAGMA journal_mode", "COMMIT",
        "BEGIN IMMEDIATE", "PRAGMA journal_mode", "COMMIT",
    ]
    restart = statements.index("COMMIT")
    assert any("SELECT high_water, quarantined" in sql for sql in statements[restart + 1:])
    assert any("FROM request_replay" in sql for sql in statements[restart + 1:])


def test_in_bound_hold_survives_sqlite_rolling_back_the_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A SQLite-aborted business transaction leaves the clock hold durable."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    state_dir = tmp_path / "prove"
    store = ProvingRecoveryStore(state_dir)
    store.add("task")
    handle = _claimed(store)
    with closing(store._connect()) as db, db:
        db.execute(
            "CREATE TRIGGER abort_task_insert BEFORE UPDATE ON proving_recovery_meta "
            "BEGIN SELECT RAISE(ROLLBACK, 'fixture business failure'); END"
        )

    clock[0] = 99.0
    with pytest.raises(sqlite3.IntegrityError, match="fixture business failure"):
        store.recover(
            authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
            request_key="rollback", task_id="task", disposition="hold",
            expected_generation=handle["generation"], expected_version=handle["version"],
            expected_reservation_version=1,
        )

    clock[0] = 101.0
    store = ProvingRecoveryStore(state_dir)
    with closing(store._connect()) as db:
        assert db.execute("SELECT id FROM tasks").fetchall() == [("task",)]
    with pytest.raises(ClockRegression, match="requires reconciliation"):
        store.claim(
            authenticate=_worker(), credential="tok", request_key="after-abort",
            task_id="task", incarnation="worker-a",
        )


def test_proving_mutation_refuses_non_delete_journal_mode(tmp_path: Path) -> None:
    """The proving write transaction refuses an unsupported journal mode."""
    store = ProvingRecoveryStore(tmp_path / "prove")
    with closing(store._connect()) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    with pytest.raises(private_authority.Unavailable, match="unsupported proving journal mode"):
        store.add("task")
    with closing(store._connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone() == (0,)


def test_operator_reconcile_clears_quarantine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconcile is an authenticated operator action with nondecreasing accepted time."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    clock[0] = 50.0
    with pytest.raises(ClockRegression):
        store.add("other")
    operator = _operator(WRITE_SCOPE, RECONCILE_SCOPE)
    incident_id = store.inspect_clock_incident(authenticate=operator, credential="op")["incident_id"]
    with pytest.raises(private_authority.InvalidRequest, match="step backward"):
        store.reconcile_clock(
            authenticate=operator, credential="op", accepted_high_water=10.0,
            evidence_kind="trusted-ntp", incident_id=incident_id,
        )
    store.reconcile_clock(
        authenticate=operator, credential="op", accepted_high_water=100.0,
        evidence_kind="trusted-ntp", incident_id=incident_id,
    )
    clock[0] = 110.0
    store.add("other")
    assert store.get("other")["state"] == "queued"


def _proving_claim_child(path: str, before_commit: bool) -> None:
    """Child process: claim, then die before or after the proving commit."""
    store = ProvingRecoveryStore(Path(path))
    store.claim(
        authenticate=_worker(), credential="tok", request_key="claim-crash",
        task_id="task", incarnation="worker-a",
        crash_before_commit=before_commit,
        crash_after_commit=not before_commit,
    )


def _live_claim_child(path: str, before_commit: bool) -> None:
    """Child process: mutate the live ledger, then die before or after commit."""
    target = Path(path)
    if before_commit:
        db = sqlite3.connect(target / "queue.sqlite3")
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE tasks SET state='claimed', generation=1, version=2, claim_id='uncommitted', "
            "incarnation='worker', claimed_at=1.0 WHERE id='task'"
        )
        os.kill(os.getpid(), signal.SIGKILL)
        return
    Authority(target).claim("task", "worker")
    os.kill(os.getpid(), signal.SIGKILL)


def test_worker_death_before_and_after_commit_on_proving_store(tmp_path: Path) -> None:
    """SIGKILL before commit rolls back; SIGKILL after commit keeps the claim."""
    before = tmp_path / "before"
    store = ProvingRecoveryStore(before)
    store.add("task")
    ctx = multiprocessing.get_context("spawn")
    child = ctx.Process(target=_proving_claim_child, args=(str(before), True))
    child.start()
    child.join(30)
    assert child.exitcode != 0
    assert ProvingRecoveryStore(before).get("task")["state"] == "queued"

    after = tmp_path / "after"
    store = ProvingRecoveryStore(after)
    store.add("task")
    child = ctx.Process(target=_proving_claim_child, args=(str(after), False))
    child.start()
    child.join(30)
    assert child.exitcode != 0
    snapshot = ProvingRecoveryStore(after).get("task")
    assert snapshot["state"] == "claimed"
    replayed = ProvingRecoveryStore(after).claim(
        authenticate=_worker(), credential="tok", request_key="claim-crash",
        task_id="task", incarnation="worker-a",
    )
    assert replayed["task_id"] == "task"


def test_worker_death_before_and_after_commit_on_live_authority(tmp_path: Path) -> None:
    """The live DELETE-mode ledger rolls back an uncommitted claim and keeps a committed one."""
    ctx = multiprocessing.get_context("spawn")
    before = tmp_path / "live-before"
    Authority(before).add("task")
    child = ctx.Process(target=_live_claim_child, args=(str(before), True))
    child.start()
    child.join(30)
    assert child.exitcode != 0
    assert Authority(before).get("task")["state"] == "queued"

    after = tmp_path / "live-after"
    Authority(after).add("task")
    child = ctx.Process(target=_live_claim_child, args=(str(after), False))
    child.start()
    child.join(30)
    assert child.exitcode != 0
    assert Authority(after).get("task")["state"] == "claimed"


def test_public_receipt_and_outbox_omit_private_material(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replay keys and handles stay out of audit projections."""
    monkeypatch.setattr(recovery, "_utc_now", lambda: 1.0)
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    handle = _claimed(store)
    store.recover(
        authenticate=_operator(WRITE_SCOPE, RECONCILE_SCOPE), credential="op",
        request_key="secret-request-key", task_id="task", disposition="hold",
        expected_generation=handle["generation"], expected_version=handle["version"],
        expected_reservation_version=1,
    )
    with sqlite3.connect(tmp_path / "prove" / "recovery-proving.sqlite3") as db:
        payloads = [json.loads(row[0]) for row in db.execute("SELECT payload FROM outbox")]
    dumped = json.dumps(payloads)
    assert handle["claim_id"] not in dumped
    assert "secret-request-key" not in dumped
    assert "tok" not in dumped
    assert all(item["authoritative"] is False for item in payloads)


def test_reconciliation_replays_old_receipt_and_preserves_new_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A committed receipt is idempotent, including across a later quarantine."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    operator = _operator(WRITE_SCOPE, RECONCILE_SCOPE)

    def inspect() -> dict[str, Any]:
        """Fetch the fixture incident as the scoped operator."""
        incident = store.inspect_clock_incident(authenticate=operator, credential="op")
        assert incident is not None
        return incident

    def reconcile(incident_id: str, evidence_kind: str = "ntp") -> dict[str, Any]:
        """Submit matching fixture evidence for the specified incident."""
        return store.reconcile_clock(
            authenticate=operator, credential="op", incident_id=incident_id,
            accepted_high_water=100.0, evidence_kind=evidence_kind,
        )

    clock[0] = 97.0
    with pytest.raises(ClockRegression):
        store.add("other")
    first = inspect()
    receipt = reconcile(first["incident_id"])

    with pytest.raises(ClockRegression):
        store.add("other")
    second = inspect()
    assert first["high_water"] == second["high_water"]
    assert second["incident_id"] != first["incident_id"]
    assert reconcile(first["incident_id"]) == receipt
    with pytest.raises(Conflict, match="differs"):
        reconcile(first["incident_id"], "other-evidence")
    assert inspect() == second

    clock[0] = 90.0
    with pytest.raises(ClockRegression):
        store.add("other")
    third = inspect()
    assert third["quarantined"]
    assert third["incident_id"] != second["incident_id"]
    with pytest.raises(Conflict, match="no longer current"):
        reconcile(second["incident_id"])
    assert inspect() == third


def test_proving_ledger_upgrade_preserves_hold_and_excludes_old_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The upgraded ledger keeps its hold and requires the new proving writer."""
    clock = [100.0]
    monkeypatch.setattr(recovery, "_utc_now", lambda: clock[0])
    store = ProvingRecoveryStore(tmp_path / "prove")
    store.add("task")
    clock[0] = 97.0
    with pytest.raises(ClockRegression):
        store.add("other")

    with closing(store._connect()) as db, db:
        db.execute("ALTER TABLE proving_recovery_meta RENAME TO recovery_meta")
        db.execute("ALTER TABLE proving_clock_high_water RENAME TO clock_high_water")
        db.execute("ALTER TABLE clock_reconciliation_pending DROP COLUMN incident_id")

    clock[0] = 101.0
    store = ProvingRecoveryStore(tmp_path / "prove")
    assert store.get("task")["state"] == "queued"
    operator = _operator(RECONCILE_SCOPE)
    incident = store.inspect_clock_incident(authenticate=operator, credential="op")
    assert incident and incident["incident_id"] and incident["high_water"] == 100.0
    with pytest.raises(ClockRegression, match="requires reconciliation"):
        _claimed(store)
    with store._transaction() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"recovery_meta", "clock_high_water"}.isdisjoint(tables)
        with pytest.raises(private_authority.SchemaUnavailable):
            private_authority._initialize_schema(db, now=clock[0])
