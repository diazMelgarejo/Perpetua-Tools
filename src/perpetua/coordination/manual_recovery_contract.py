"""Dark proving contract for V1-3 manual recovery.

This module is not connected to ``AuthorityService``, the legacy queue, or
serving activation. It freezes the replacement-contract values and lets
isolated tests prove replay, dispositions, fencing and crash atomicity. The
live write path in ``private_authority`` stays strict (tolerance zero) until
both replacement-contract testing and dark qualification are complete. Perpetua-Tools v1 does not call product v2.

Automatic recovery is not implemented.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import uuid
from typing import Any

from orchestrator.private_sqlite import open_private_sqlite
from perpetua.coordination.private_authority import (
    ClockRegression,
    Conflict,
    Forbidden,
    InvalidRequest,
    Unauthenticated,
    Unavailable,
    _initialize_schema,
    _utc_now,
)

LIVE_WRITE_PATH_CLOCK_TOLERANCE_SECONDS = 0.0
REPLACEMENT_CLOCK_TOLERANCE_SECONDS = 5.0
# Back-compat alias for tests that still import the old name.
PROPOSED_CLOCK_TOLERANCE_SECONDS = REPLACEMENT_CLOCK_TOLERANCE_SECONDS
REPLAY_RETENTION_MODE = "live_fence"
RECONCILE_SCOPE = "authority:reconcile"
WRITE_SCOPE = "authority:write"
READ_SCOPE = "authority:read"
STALE_HOLDER_CODE = "stale_holder"
CLOCK_SOURCE = "datetime.now(timezone.utc).timestamp under BEGIN IMMEDIATE"
DISPOSITIONS = frozenset(
    {"hold", "requeue_same_reservation", "transfer_reservation", "abandon"}
)
PUBLIC_RECEIPT_FORBIDDEN = frozenset(
    {"credential", "claim_id", "incarnation", "request_key", "handle", "auth"}
)

PENDING_SETH = {
    "reconcile_principal_source": "verifier_principal_plus_reconcile_scope",
    "stale_holder_on_live_handle_routes": False,
}


class StaleHolder(Conflict):
    """The live acquisition fence no longer matches the authenticated request."""

    code = STALE_HOLDER_CODE
    status = 409
    retryable = False


@dataclass(frozen=True)
class VerifiedPrincipal:
    """Stable caller identity independent of the presented credential string."""

    principal_id: str
    scopes: frozenset[str]


@dataclass(frozen=True)
class ClockPolicy:
    """Replacement-contract clock policy; live writes ignore this object."""

    tolerance_seconds: float = LIVE_WRITE_PATH_CLOCK_TOLERANCE_SECONDS
    in_bound_operations: str = "fence_preserving_only"


@dataclass(frozen=True)
class ClockClassification:
    """Result of comparing a lock-held sample with the persisted high-water mark."""

    kind: str
    sampled: float
    high_water: float
    effective_time: float


PrincipalVerifier = Callable[[Any, str], Any]


def public_receipt(
    task_id: str,
    action: str,
    generation: int,
    version: int,
    disposition: str | None = None,
) -> dict[str, Any]:
    """Build the redacted public receipt. Handles and credentials stay out."""
    receipt: dict[str, Any] = {
        "task_id": task_id,
        "action": action,
        "generation": generation,
        "version": version,
        "authoritative": False,
    }
    if disposition is not None:
        receipt["disposition"] = disposition
    if PUBLIC_RECEIPT_FORBIDDEN.intersection(receipt):
        raise RuntimeError("public receipt leaked a forbidden key")
    return receipt


def canonical_args_digest(arguments: Mapping[str, Any]) -> str:
    """Hash canonical JSON so argument mismatches are byte-stable."""
    encoded = json.dumps(arguments, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def verify_principal(authenticate: PrincipalVerifier | None, credential: Any, scope: str) -> VerifiedPrincipal:
    """Admit only a principal-bearing verifier; boolean True is not a principal."""
    if authenticate is None:
        raise Unauthenticated("authentication required")
    try:
        result = authenticate(credential, scope)
    except Forbidden:
        raise Forbidden("scope not permitted") from None
    except Unavailable:
        raise Unavailable("service unavailable") from None
    except Unauthenticated:
        raise
    except Exception:
        raise Unauthenticated("authentication failed") from None
    if not isinstance(result, VerifiedPrincipal):
        raise Unauthenticated("authentication failed")
    if not result.principal_id.strip():
        raise Unauthenticated("authentication failed")
    if credential is not None and result.principal_id == str(credential):
        raise Unauthenticated("principal must be independent of the credential string")
    if scope not in result.scopes:
        raise Forbidden("scope not permitted")
    return result


def classify_clock_sample(
    sampled: float,
    high_water: float,
    *,
    quarantined: bool,
    policy: ClockPolicy,
) -> ClockClassification:
    """Classify a lock-held sample. Does not mutate the store."""
    if quarantined:
        raise ClockRegression("queue authority clock is quarantined")
    if sampled >= high_water:
        kind = "equal" if sampled == high_water else "forward"
        return ClockClassification(kind, sampled, high_water, sampled)
    delta = high_water - sampled
    if delta > policy.tolerance_seconds:
        return ClockClassification("beyond_bound", sampled, high_water, high_water)
    return ClockClassification("in_bound", sampled, high_water, high_water)


def in_bound_mutation_allowed(action: str, policy: ClockPolicy) -> bool:
    """Return whether an in-bound clock sample may still commit ``action``."""
    return policy.in_bound_operations == "fence_preserving_only" and action in {
        "complete", "fail", "release", "recover",
    }


class ProvingRecoveryStore:
    """Isolated SQLite proving ledger. Not a production ledger-family-2 migration."""

    def __init__(self, state_dir: Path | str, *, policy: ClockPolicy | None = None) -> None:
        """Open a private proving file. POSIX-only, same opener as the live core."""
        if os.name != "posix":
            raise RuntimeError("manual recovery proving store requires POSIX")
        self.state_dir = Path(state_dir)
        self.policy = policy or ClockPolicy(
            tolerance_seconds=REPLACEMENT_CLOCK_TOLERANCE_SECONDS,
        )
        self._filename = "recovery-proving.sqlite3"
        with self._transaction() as db:
            self._ensure_schema(db)

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection) -> None:
        """Create V2 plus proving tables once; skip the live migrator on reopen."""
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if "proving_recovery_meta" not in tables:
            if "recovery_meta" in tables:
                db.execute("ALTER TABLE recovery_meta RENAME TO proving_recovery_meta")
            else:
                _initialize_schema(db, now=_utc_now())
                db.execute(
                    "CREATE TABLE proving_recovery_meta ("
                    "task_id TEXT PRIMARY KEY, reservation_recipient TEXT, "
                    "reservation_version INTEGER NOT NULL, retry_budget INTEGER NOT NULL, "
                    "unresolved_effect INTEGER NOT NULL CHECK (unresolved_effect IN (0, 1)))"
                )
            # Older binaries depend on these legacy names for startup and writes.
            db.execute("ALTER TABLE clock_high_water RENAME TO proving_clock_high_water")
        db.execute(
            "CREATE TABLE IF NOT EXISTS clock_reconciliation_pending "
            "(id INTEGER PRIMARY KEY CHECK (id=1), incident_id TEXT NOT NULL)"
        )
        pending_columns = db.execute("PRAGMA table_info(clock_reconciliation_pending)")
        if "incident_id" not in {row[1] for row in pending_columns}:
            db.execute("ALTER TABLE clock_reconciliation_pending ADD COLUMN incident_id TEXT")
            db.execute("UPDATE clock_reconciliation_pending SET incident_id=?", (uuid.uuid4().hex,))
        if db.execute("SELECT quarantined FROM proving_clock_high_water WHERE id=1").fetchone()[0]:
            db.execute(
                "INSERT OR IGNORE INTO clock_reconciliation_pending VALUES (1, ?)",
                (uuid.uuid4().hex,),
            )
        db.execute(
            "CREATE TABLE IF NOT EXISTS clock_reconciliations ("
            "id INTEGER PRIMARY KEY, principal_id TEXT NOT NULL, "
            "previous_high_water REAL NOT NULL, accepted_high_water REAL NOT NULL, "
            "evidence_kind TEXT NOT NULL, incident_id TEXT)"
        )
        reconciliation_columns = db.execute("PRAGMA table_info(clock_reconciliations)")
        if "incident_id" not in {row[1] for row in reconciliation_columns}:
            db.execute("ALTER TABLE clock_reconciliations ADD COLUMN incident_id TEXT")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_clock_reconciliations_incident "
            "ON clock_reconciliations(incident_id)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS request_replay ("
            "request_key TEXT NOT NULL, principal_id TEXT NOT NULL, "
            "operation TEXT NOT NULL, args_digest TEXT NOT NULL, "
            "private_response TEXT NOT NULL, public_receipt TEXT NOT NULL, "
            "created_at REAL NOT NULL, "
            "PRIMARY KEY (principal_id, request_key))"
        )

    def _connect(self) -> sqlite3.Connection:
        """Open the proving database with the shared private-SQLite checks."""
        return open_private_sqlite(
            self.state_dir, self._filename, dir_label="recovery proving",
            file_label="recovery proving ledger", timeout=30,
        )

    @staticmethod
    def _begin_write(db: sqlite3.Connection) -> None:
        """Acquire the write lock and require DELETE journal mode."""
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
            raise Unavailable("unsupported proving journal mode")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Run business work in a checked write transaction."""
        try:
            with closing(self._connect()) as db, db:
                self._begin_write(db)
                yield db
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise Unavailable("proving store is busy") from exc
            raise

    def _clock(self, db: sqlite3.Connection, action: str) -> float | None:
        """Return the effective time, or None when the caller must recheck its inputs."""
        sampled = _utc_now()
        row = db.execute("SELECT high_water, quarantined FROM proving_clock_high_water WHERE id=1").fetchone()
        high_water, quarantined = float(row[0]), bool(row[1])
        classified = classify_clock_sample(
            sampled, high_water, quarantined=quarantined, policy=self.policy,
        )
        if classified.kind == "beyond_bound":
            db.execute("INSERT OR REPLACE INTO clock_reconciliation_pending VALUES (1, ?)", (uuid.uuid4().hex,))
            db.execute("UPDATE proving_clock_high_water SET quarantined=1 WHERE id=1")
            db.commit()
            raise ClockRegression("queue authority clock moved backward")

        allowed = in_bound_mutation_allowed(action, self.policy)
        if classified.kind == "in_bound":
            inserted = db.execute(
                "INSERT OR IGNORE INTO clock_reconciliation_pending VALUES (1, ?)", (uuid.uuid4().hex,)
            ).rowcount
            if inserted:
                # A whole-transaction rollback must leave the observation durable.
                db.commit()
            if not allowed:
                raise ClockRegression("in-bound clock refuses new acquisitions until reconciled")
            if inserted:
                self._begin_write(db)
                return None
            return classified.effective_time

        if not allowed and db.execute(
            "SELECT 1 FROM clock_reconciliation_pending WHERE id=1"
        ).fetchone():
            raise ClockRegression("clock requires reconciliation after in-bound regression")
        if classified.kind == "forward":
            db.execute("UPDATE proving_clock_high_water SET high_water=? WHERE id=1", (sampled,))
        return classified.effective_time

    def add(self, task_id: str) -> None:
        """Create a queued task with an empty reservation."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise InvalidRequest("task_id must not be empty")
        with self._transaction() as db:
            while (now := self._clock(db, "add")) is None:
                continue
            db.execute(
                "INSERT INTO tasks (id, state, generation, version, claim_id, incarnation, claimed_at) "
                "VALUES (?, 'queued', 0, 1, NULL, NULL, NULL)",
                (task_id,),
            )
            db.execute(
                "INSERT INTO proving_recovery_meta (task_id, reservation_recipient, reservation_version, "
                "retry_budget, unresolved_effect) VALUES (?, NULL, 1, 1, 0)",
                (task_id,),
            )
            self._audit(db, task_id, "add", 0, 1, now)

    def get(self, task_id: str) -> dict[str, Any]:
        """Return canonical proving state without private acquisition material."""
        with self._transaction() as db:
            row = db.execute(
                "SELECT t.state, t.generation, t.version, m.reservation_recipient, "
                "m.reservation_version, m.retry_budget FROM tasks t "
                "JOIN proving_recovery_meta m ON m.task_id=t.id WHERE t.id=?",
                (task_id,),
            ).fetchone()
        if row is None:
            raise InvalidRequest("task not found")
        return {
            "state": row[0],
            "generation": row[1],
            "version": row[2],
            "reservation_recipient": row[3],
            "reservation_version": row[4],
            "retry_budget": row[5],
        }

    def claim(
        self,
        *,
        authenticate: PrincipalVerifier,
        credential: Any,
        request_key: str,
        task_id: str,
        incarnation: str,
        crash_before_commit: bool = False,
        crash_after_commit: bool = False,
    ) -> dict[str, Any]:
        """Claim or replay a claim under a principal-bearing verifier."""
        principal = verify_principal(authenticate, credential, WRITE_SCOPE)
        self._require_request_key(request_key)
        if not incarnation.strip():
            raise InvalidRequest("incarnation must not be empty")
        args = {"task_id": task_id, "incarnation": incarnation}
        digest = canonical_args_digest(args)
        with self._transaction() as db:
            while True:
                replayed = self._replay(db, principal.principal_id, request_key, "claim", digest)
                if replayed is not None:
                    self._recheck_claim_fence(db, replayed)
                    return json.loads(replayed[0])
                now = self._clock(db, "claim")
                if now is not None:
                    break
            row = db.execute(
                "SELECT state, generation, version FROM tasks WHERE id=?", (task_id,),
            ).fetchone()
            if row is None or row[0] != "queued":
                raise Conflict("task is not claimable")
            generation, version = row[1] + 1, row[2] + 1
            claim_id = hashlib.sha256(f"{task_id}:{now}:{incarnation}".encode()).hexdigest()[:32]
            db.execute(
                "UPDATE tasks SET state='claimed', generation=?, version=?, claim_id=?, "
                "incarnation=?, claimed_at=? WHERE id=?",
                (generation, version, claim_id, incarnation, now, task_id),
            )
            db.execute(
                "UPDATE proving_recovery_meta SET reservation_recipient=? WHERE task_id=?",
                (incarnation, task_id),
            )
            private = {
                "task_id": task_id,
                "claim_id": claim_id,
                "generation": generation,
                "version": version,
                "incarnation": incarnation,
                "claimed_at": now,
            }
            receipt = public_receipt(task_id, "claim", generation, version)
            self._audit(db, task_id, "claim", generation, version, now)
            self._store_replay(db, principal.principal_id, request_key, "claim", digest, private, receipt, now)
            if crash_before_commit:
                os.kill(os.getpid(), 9)
        if crash_after_commit:
            os.kill(os.getpid(), 9)
        return private

    def recover(
        self,
        *,
        authenticate: PrincipalVerifier,
        credential: Any,
        request_key: str,
        task_id: str,
        disposition: str,
        expected_generation: int,
        expected_version: int,
        expected_reservation_version: int,
        expected_recipient: str | None = None,
        target_recipient: str | None = None,
        evidence_retry_ok: bool = False,
        unresolved_effect: bool | None = None,
    ) -> dict[str, Any]:
        """Apply one operator-initiated disposition; identical retries replay the receipt."""
        principal = verify_principal(authenticate, credential, RECONCILE_SCOPE)
        self._require_request_key(request_key)
        if disposition not in DISPOSITIONS:
            raise InvalidRequest("unsupported recovery disposition")
        args = {
            "task_id": task_id,
            "disposition": disposition,
            "expected_generation": expected_generation,
            "expected_version": expected_version,
            "expected_reservation_version": expected_reservation_version,
            "expected_recipient": expected_recipient,
            "target_recipient": target_recipient,
            "evidence_retry_ok": evidence_retry_ok,
            "unresolved_effect": unresolved_effect,
        }
        digest = canonical_args_digest(args)
        with self._transaction() as db:
            while True:
                replayed = self._replay(db, principal.principal_id, request_key, "recover", digest)
                if replayed is not None:
                    return json.loads(replayed[1])
                now = self._clock(db, "recover")
                if now is not None:
                    break
            row = db.execute(
                "SELECT t.state, t.generation, t.version, t.claim_id, m.reservation_recipient, "
                "m.reservation_version, m.retry_budget, m.unresolved_effect "
                "FROM tasks t JOIN proving_recovery_meta m ON m.task_id=t.id WHERE t.id=?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise InvalidRequest("task not found")
            state, generation, version, claim_id, recipient, res_version, budget, held_effect = row
            if (
                generation != expected_generation
                or version != expected_version
                or res_version != expected_reservation_version
                or (expected_recipient is not None and recipient != expected_recipient)
            ):
                raise StaleHolder("stale holder")
            if disposition == "hold":
                db.execute("UPDATE proving_recovery_meta SET unresolved_effect=1 WHERE task_id=?", (task_id,))
                action, new_state, new_version, new_res = "hold", state, version, res_version
            elif disposition == "requeue_same_reservation":
                if not evidence_retry_ok or budget < 1 or recipient is None:
                    raise InvalidRequest("requeue is not permitted")
                if expected_recipient is not None and recipient != expected_recipient:
                    raise StaleHolder("stale holder")
                new_version = version + 1
                db.execute(
                    "UPDATE tasks SET state='queued', version=?, claim_id=NULL, incarnation=NULL, "
                    "claimed_at=NULL WHERE id=?",
                    (new_version, task_id),
                )
                db.execute(
                    "UPDATE proving_recovery_meta SET retry_budget=retry_budget-1 WHERE task_id=?",
                    (task_id,),
                )
                action, new_state, new_res = "requeue_same_reservation", "queued", res_version
            elif disposition == "transfer_reservation":
                if not isinstance(target_recipient, str) or not target_recipient.strip():
                    raise InvalidRequest("target_recipient is required")
                new_version = version + 1
                new_res = res_version + 1
                db.execute(
                    "UPDATE tasks SET state='queued', version=?, claim_id=NULL, incarnation=NULL, "
                    "claimed_at=NULL WHERE id=?",
                    (new_version, task_id),
                )
                db.execute(
                    "UPDATE proving_recovery_meta SET reservation_recipient=?, reservation_version=? WHERE task_id=?",
                    (target_recipient, new_res, task_id),
                )
                action, new_state = "transfer_reservation", "queued"
            else:
                if unresolved_effect or held_effect:
                    raise InvalidRequest("unresolved effect still requires a hold")
                new_version = version + 1
                db.execute(
                    "UPDATE tasks SET state='abandoned', version=?, claim_id=NULL, incarnation=NULL, "
                    "claimed_at=NULL WHERE id=?",
                    (new_version, task_id),
                )
                action, new_state, new_res = "abandon", "abandoned", res_version
            receipt = public_receipt(task_id, action, generation, new_version, disposition)
            self._audit(db, task_id, action, generation, new_version, now)
            private = {"invalidated_claim_id": claim_id, "state": new_state, "reservation_version": new_res}
            self._store_replay(
                db, principal.principal_id, request_key, "recover", digest, private, receipt, now,
            )
            return receipt

    def inspect_clock_incident(
        self, *, authenticate: PrincipalVerifier, credential: Any,
    ) -> dict[str, Any] | None:
        """Read the current durable incident for scoped review."""
        verify_principal(authenticate, credential, RECONCILE_SCOPE)
        with self._transaction() as db:
            row = db.execute(
                "SELECT p.incident_id, h.high_water, h.quarantined "
                "FROM clock_reconciliation_pending p CROSS JOIN proving_clock_high_water h "
                "WHERE p.id=1 AND h.id=1"
            ).fetchone()
        if row is None:
            return None
        return {"incident_id": row[0], "high_water": float(row[1]), "quarantined": bool(row[2])}

    def reconcile_clock(
        self,
        *,
        authenticate: PrincipalVerifier,
        credential: Any,
        accepted_high_water: float,
        evidence_kind: str,
        incident_id: str,
    ) -> dict[str, Any]:
        """Reconcile one reviewed incident, or replay its committed receipt."""
        principal = verify_principal(authenticate, credential, RECONCILE_SCOPE)
        if not isinstance(incident_id, str) or not incident_id.strip():
            raise InvalidRequest("reconciliation requires a clock incident")
        if not isinstance(evidence_kind, str) or not evidence_kind.strip():
            raise InvalidRequest("reconciliation requires evidence")
        if not math.isfinite(accepted_high_water) or accepted_high_water < 0:
            raise InvalidRequest("accepted_high_water must be finite and nonnegative")
        with self._transaction() as db:
            recorded = db.execute(
                "SELECT principal_id, previous_high_water, accepted_high_water, evidence_kind "
                "FROM clock_reconciliations WHERE incident_id=?",
                (incident_id,),
            ).fetchone()
            if recorded is not None:
                if (recorded[0], recorded[2], recorded[3]) != (
                    principal.principal_id, accepted_high_water, evidence_kind,
                ):
                    raise Conflict("reconciliation differs from the recorded decision")
                previous = float(recorded[1])
            else:
                incident = db.execute(
                    "SELECT incident_id FROM clock_reconciliation_pending WHERE id=1"
                ).fetchone()
                if not incident or incident[0] != incident_id:
                    raise Conflict("clock incident no longer current")
                previous = float(db.execute(
                    "SELECT high_water FROM proving_clock_high_water WHERE id=1"
                ).fetchone()[0])
                if accepted_high_water < previous:
                    raise InvalidRequest("accepted_high_water must not step backward")
                db.execute(
                    "UPDATE proving_clock_high_water SET high_water=?, quarantined=0 WHERE id=1",
                    (accepted_high_water,),
                )
                db.execute(
                    "INSERT INTO clock_reconciliations "
                    "(principal_id, previous_high_water, accepted_high_water, evidence_kind, incident_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (principal.principal_id, previous, accepted_high_water, evidence_kind, incident_id),
                )
                db.execute("DELETE FROM clock_reconciliation_pending WHERE id=1")
            return {
                "previous_high_water": previous,
                "accepted_high_water": accepted_high_water,
                "evidence_kind": evidence_kind,
            }

    def _replay(
        self,
        db: sqlite3.Connection,
        principal_id: str,
        request_key: str,
        operation: str,
        digest: str,
    ) -> tuple[str, str] | None:
        """Return stored private/public payloads or refuse a colliding identity."""
        row = db.execute(
            "SELECT operation, args_digest, private_response, public_receipt "
            "FROM request_replay WHERE principal_id=? AND request_key=?",
            (principal_id, request_key),
        ).fetchone()
        if row is None:
            foreign = db.execute(
                "SELECT 1 FROM request_replay WHERE request_key=?", (request_key,),
            ).fetchone()
            if foreign is not None:
                raise Forbidden("scope not permitted")
            return None
        if row[0] != operation or row[1] != digest:
            raise Conflict("request identity is bound to different arguments")
        return row[2], row[3]

    def _recheck_claim_fence(self, db: sqlite3.Connection, replayed: tuple[str, str]) -> None:
        """Reject a stored handle that was renewed or displaced."""
        private = json.loads(replayed[0])
        live = db.execute(
            "SELECT claim_id, generation, version, incarnation, claimed_at, state FROM tasks WHERE id=?",
            (private["task_id"],),
        ).fetchone()
        fence_ok = (
            live is not None
            and live[5] == "claimed"
            and live[0] == private["claim_id"]
            and live[1] == private["generation"]
            and live[2] == private["version"]
            and live[3] == private["incarnation"]
            and live[4] == private["claimed_at"]
        )
        if not fence_ok:
            raise StaleHolder("stale holder")

    def _store_replay(
        self,
        db: sqlite3.Connection,
        principal_id: str,
        request_key: str,
        operation: str,
        digest: str,
        private: Mapping[str, Any],
        receipt: Mapping[str, Any],
        created_at: float,
    ) -> None:
        """Persist replay material inside the caller's write transaction."""
        if PUBLIC_RECEIPT_FORBIDDEN.intersection(receipt):
            raise RuntimeError("public receipt leaked a forbidden key")
        db.execute(
            "INSERT INTO request_replay (request_key, principal_id, operation, args_digest, "
            "private_response, public_receipt, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                request_key, principal_id, operation, digest,
                json.dumps(private, sort_keys=True), json.dumps(receipt, sort_keys=True), created_at,
            ),
        )

    @staticmethod
    def _audit(
        db: sqlite3.Connection,
        task_id: str,
        action: str,
        generation: int,
        version: int,
        observed_at: float,
    ) -> None:
        """Write audit and a redacted outbox row together."""
        db.execute(
            "INSERT INTO audit (task_id, action, generation, version, observed_at) VALUES (?, ?, ?, ?, ?)",
            (task_id, action, generation, version, observed_at),
        )
        db.execute(
            "INSERT INTO outbox (payload) VALUES (?)",
            (json.dumps(public_receipt(task_id, action, generation, version), sort_keys=True),),
        )

    @staticmethod
    def _require_request_key(request_key: str) -> None:
        """Reject empty replay keys before any lookup."""
        if not isinstance(request_key, str) or not request_key.strip():
            raise InvalidRequest("request_key must not be empty")
