"""Lightweight SQLite gossip/event log with FTS5 and optional embeddings."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Literal, Optional

import aiosqlite
from orchestrator.state_dir import _canonical_repo_state_dir, resolve_default_state_dir


def is_default_state_dir_arg(state_dir: Path | str) -> bool:
    """True when the caller left state_dir at the cwd-relative default ``.state``."""
    return Path(state_dir) == Path(".state")


class GossipBusError(Exception):
    """A GossipBus operation failed against the underlying SQLite store.

    Raised by emit()/tail() (and re-raised by the atomic-claim helpers in
    scripts/agent_coordination_core.py for the same class of failure) so
    every caller-facing surface -- CLI, tests -- has one stable exception
    type to catch, instead of letting raw sqlite3/aiosqlite/OSError
    exceptions (lock contention, disk full, corruption) propagate as
    uncaught tracebacks.
    """


def resolve_gossip_db_path(state_dir: Path | str | None = None) -> str:
    """Choose the explicit gossip database or the shared runtime default."""
    explicit = os.environ.get("GOSSIP_DB_PATH", "").strip()
    if explicit:
        return explicit
    if state_dir is not None:
        root = Path(state_dir)
    else:
        root = resolve_default_state_dir()
    return str((root / "perpetua_core.db").resolve())


logger = logging.getLogger(__name__)


def _retries_used(status: str) -> int:
    """How many retries an event's status records."""
    parts = status.split(":")
    position = {"pending": 1, "retrying": 2}.get(parts[0])
    if position is None or len(parts) <= position or not parts[position].isdigit():
        return 0
    return int(parts[position])


_pending_embeds: set[asyncio.Task] = set()
_MAX_PENDING = 500
_RETRY_BATCH = 20  # events retried after one successful embedding
_RETRY_ATTEMPTS = 5  # retries one event gets before it is marked failed
_EMIT_DEADLINE_S = 10.0
_EMIT_BUSY_WAIT_S = 0.05
_EMIT_BACKOFF_S = 0.025


def _is_sqlite_busy(exc: BaseException | None) -> bool:
    """Retry only SQLite busy errors, including extended SQLITE_BUSY codes."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return code & 0xff == sqlite3.SQLITE_BUSY
    # Manually constructed exceptions and older Python versions have no code.
    return str(exc).lower() in {"database is locked", "database is busy"}


async def _configure_emit_busy_timeout(db: aiosqlite.Connection, deadline: float) -> None:
    """Limit SQLite's own busy wait to the remaining emit budget."""
    remaining = max(0.0, deadline - time.monotonic())
    busy_ms = int(min(_EMIT_BUSY_WAIT_S, remaining) * 1000)
    await db.execute(f"PRAGMA busy_timeout = {busy_ms}")


_RETRY_MIN_AGE_S = 900  # longer than a first attempt can take, model load included


async def cancel_pending_embeddings_for_current_loop() -> None:
    """Cancel and drain background embeddings before a one-shot loop closes.

    A CLI command persists its event before scheduling optional embedding. If
    `asyncio.run()` closes immediately afterward, an embedding's aiosqlite
    worker can still attempt to resolve a future against the closed loop. Only
    tasks created on the current loop are ours to stop; tasks owned by another
    long-lived runtime must remain untouched.
    """
    loop = asyncio.get_running_loop()
    pending = [
        task
        for task in _pending_embeds
        if task.get_loop() is loop and not task.done()
    ]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    _pending_embeds.difference_update(pending)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS gossip (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uuid   TEXT    NOT NULL,
    ts           REAL    NOT NULL,
    event_type   TEXT    NOT NULL,
    payload_json TEXT    NOT NULL,
    embed_status TEXT    NOT NULL DEFAULT 'pending'
)
"""
_CREATE_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS gossip_fts
USING fts5(event_type, payload_json, content='gossip', content_rowid='id')
"""
_CREATE_FTS_AI = """
CREATE TRIGGER IF NOT EXISTS gossip_fts_ai
AFTER INSERT ON gossip BEGIN
  INSERT INTO gossip_fts(rowid, event_type, payload_json)
  VALUES (new.id, new.event_type, new.payload_json);
END
"""
_CREATE_FTS_AD = """
CREATE TRIGGER IF NOT EXISTS gossip_fts_ad
AFTER DELETE ON gossip BEGIN
  INSERT INTO gossip_fts(gossip_fts, rowid, event_type, payload_json)
  VALUES ('delete', old.id, old.event_type, old.payload_json);
END
"""
_CREATE_EMBED_IDX = """
CREATE INDEX IF NOT EXISTS idx_gossip_embed_status
ON gossip(embed_status) WHERE embed_status != 'embedded'
"""
_CREATE_UUID_IDX = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_gossip_event_uuid
ON gossip(event_uuid)
"""

_FTS5_OPERATOR_RE = re.compile(r'[\"\':\*\+\-\(\)\[\]\{\}\^]')
_FTS5_KEYWORDS = {"AND", "OR", "NOT", "NEAR"}


def _sanitize_fts_query(query: str) -> str:
    """Remove FTS operators and neutralize uppercase query keywords."""
    if not query:
        return ""
    cleaned = _FTS5_OPERATOR_RE.sub(" ", query)
    tokens = [token.lower() if token in _FTS5_KEYWORDS else token for token in cleaned.split()]
    return " ".join(tokens).strip()


EventType = Literal[
    "dispatch",
    "route",
    "result",
    "error",
    "heartbeat",
    "fleet_topology_transition",
    "fleet_topology_stale",
    "fleet_topology_recovered",
    "split_brain_detected",
    "split_brain_resolved",
]


class GossipBus:
    """Append-only event log.

    ``insert_event()`` is the public transaction primitive for callers that must
    make an event atomic with another SQLite mutation. The caller owns commit or
    rollback and schedules embedding only after a successful commit.

    A bus created with no ``db_path`` resolves to the canonical
    ``.state/perpetua_core.db`` path. Public read/write methods lazily
    initialize the schema, so endpoint fallbacks and tests cannot accidentally
    touch an uninitialized SQLite file.
    """

    def __init__(self, db_path: str | None = None, *, embeddings_enabled: bool = True):
        """Bind the database path and configure optional embedding scheduling."""
        self._db_path = db_path if db_path is not None else resolve_gossip_db_path()
        self._initialized = False
        self._embeddings_enabled = embeddings_enabled

    @property
    def db_path(self) -> str:
        """Public database path for compatibility with transaction callers."""
        return self._db_path

    def connect(self):
        """Return an aiosqlite connection context manager for this bus."""
        return aiosqlite.connect(self._db_path)

    async def init_db(self, *, deadline: float | None = None) -> None:
        """Create or migrate the event and search schema idempotently."""
        try:
            async with self.connect() as db:
                if deadline is not None:
                    await _configure_emit_busy_timeout(db, deadline)
                await db.execute(_CREATE_TABLE)
                # Schema migration: add event_uuid to existing tables (idempotent).
                try:
                    await db.execute("ALTER TABLE gossip ADD COLUMN event_uuid TEXT")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise
                # Schema migration: add embed_status to legacy tables (idempotent).
                try:
                    await db.execute(
                        "ALTER TABLE gossip ADD COLUMN embed_status TEXT NOT NULL DEFAULT 'pending'"
                    )
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise
                # Backfill any rows missing event_uuid (legacy rows pre-migration).
                cursor = await db.execute("SELECT id FROM gossip WHERE event_uuid IS NULL")
                rows = await cursor.fetchall()
                for (row_id,) in rows:
                    await db.execute(
                        "UPDATE gossip SET event_uuid = ? WHERE id = ?",
                        (uuid.uuid4().hex, row_id),
                    )
                await db.execute(_CREATE_FTS)
                await db.execute(_CREATE_FTS_AI)
                await db.execute(_CREATE_FTS_AD)
                await db.execute(_CREATE_EMBED_IDX)
                await db.execute(_CREATE_UUID_IDX)
                await db.commit()
                cursor = await db.execute("SELECT COUNT(*) FROM gossip_fts")
                (fts_count,) = await cursor.fetchone()
                cursor = await db.execute("SELECT COUNT(*) FROM gossip")
                (row_count,) = await cursor.fetchone()
                if row_count > 0 and fts_count == 0:
                    await db.execute(
                        "INSERT INTO gossip_fts(rowid, event_type, payload_json) "
                        "SELECT id, event_type, payload_json FROM gossip"
                    )
                    await db.commit()
        except (aiosqlite.Error, sqlite3.Error, OSError) as exc:
            raise GossipBusError(
                f"failed to initialize the coordination database: {exc}"
            ) from exc
        self._initialized = True

    async def _ensure_initialized(self) -> None:
        """Create/migrate the backing schema before public reads and writes."""
        if not self._initialized:
            await self.init_db()

    async def insert_event(
        self,
        db: aiosqlite.Connection,
        event_type: EventType,
        payload: dict,
        *,
        timestamp: Optional[float] = None,
        event_uuid: Optional[str] = None,
    ) -> tuple[int, str, dict, bool]:
        """Insert an event using a connection the caller already owns.

        ``event_uuid`` is optional for local callers and required for faithful
        LAN replay. Supplying it lets a receiving peer store the same logical
        event under its own local row id while preserving a stable global event
        identity for merge/deduplication.

        Returns:
            ``(row_id, event_uuid, durable_payload, inserted)``. ``inserted`` is
            ``True`` for a fresh row and ``False`` when the event_uuid already
            existed (duplicate forwarded event). Callers should pass ``row_id``
            and ``durable_payload`` to ``schedule_embedding()`` only when
            ``inserted`` is ``True``.
        """

        from orchestrator.memory_governance import classify_and_redact

        safe_payload, _memory_class = classify_and_redact(
            payload, event_type=event_type
        )
        durable_payload = dict(safe_payload)
        durable_payload.pop("_memory_class", None)
        durable_payload.pop("_redaction_applied", None)
        event_uuid = event_uuid or uuid.uuid4().hex
        cursor = await db.execute(
            "INSERT OR IGNORE INTO gossip "
            "(event_uuid, ts, event_type, payload_json, embed_status) "
            "VALUES (?, ?, ?, ?, 'pending')",
            (
                event_uuid,
                time.time() if timestamp is None else timestamp,
                event_type,
                json.dumps(durable_payload),
            ),
        )
        if cursor.rowcount == 0:
            # Duplicate event_uuid — fetch existing row for idempotent return.
            # Legacy rows may still contain private governance markers, so apply
            # the same durable-payload sanitization used for fresh writes.
            existing = await db.execute(
                "SELECT id, payload_json FROM gossip WHERE event_uuid = ?",
                (event_uuid,),
            )
            row = await existing.fetchone()
            if row is not None:
                duplicate_payload = json.loads(row[1])
                if isinstance(duplicate_payload, dict):
                    duplicate_payload = dict(duplicate_payload)
                    duplicate_payload.pop("_memory_class", None)
                    duplicate_payload.pop("_redaction_applied", None)
                return int(row[0]), event_uuid, duplicate_payload, False
        return int(cursor.lastrowid), event_uuid, durable_payload, True

    def schedule_embedding(self, row_id: int, safe_payload: dict) -> None:
        """Schedule optional embedding after the containing transaction commits."""
        if not self._embeddings_enabled or len(_pending_embeds) >= _MAX_PENDING:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(
            self._embed_and_store(row_id, safe_payload), name=f"embed-{row_id}"
        )
        _pending_embeds.add(task)
        task.add_done_callback(_pending_embeds.discard)

    def _extract_forwarded_uuid(
        self, payload: dict, event_uuid: Optional[str]
    ) -> tuple[dict, Optional[str]]:
        """Read and strip the private LAN transport UUID envelope if present.

        Current FastAPI endpoint models ignore unknown top-level fields, so LAN
        peers also include ``_gossip_uuid`` inside the payload. The storage layer
        strips that transport-only marker before persistence and uses it only as
        the global event identity. This keeps old endpoint code compatible while
        preventing envelope metadata from becoming searchable event content.
        """
        if event_uuid is not None or not isinstance(payload, dict):
            return payload, event_uuid
        forwarded_uuid = payload.get("_gossip_uuid")
        if not isinstance(forwarded_uuid, str) or not forwarded_uuid:
            return payload, event_uuid
        clean_payload = dict(payload)
        clean_payload.pop("_gossip_uuid", None)
        return clean_payload, forwarded_uuid

    async def emit(
        self,
        event_type: EventType,
        payload: dict,
        *,
        event_uuid: Optional[str] = None,
    ) -> str:
        """Persist an event locally and return its globally unique UUID.

        Embedding is only scheduled for genuinely new events; duplicate
        forwarded events (detected via INSERT OR IGNORE) skip embedding to
        avoid redundant work.
        """
        deadline = time.monotonic() + _EMIT_DEADLINE_S
        payload, event_uuid = self._extract_forwarded_uuid(payload, event_uuid)
        stable_uuid = event_uuid or uuid.uuid4().hex
        while True:
            try:
                if not self._initialized:
                    await self.init_db(deadline=deadline)
                async with self.connect() as db:
                    # Bound each SQLite wait as well as the overall retry window.
                    await _configure_emit_busy_timeout(db, deadline)
                    row_id, stored_uuid, safe_payload, inserted = await self.insert_event(
                        db, event_type, payload, event_uuid=stable_uuid
                    )
                    await db.commit()
            except (GossipBusError, aiosqlite.Error, sqlite3.Error, OSError) as exc:
                remaining = deadline - time.monotonic()
                cause = exc.__cause__ if isinstance(exc, GossipBusError) else exc
                if not _is_sqlite_busy(cause) or remaining <= 0:
                    if isinstance(exc, GossipBusError):
                        raise
                    raise GossipBusError(
                        f"failed to write event to the coordination database: {exc}"
                    ) from exc
                await asyncio.sleep(min(remaining, random.uniform(0, _EMIT_BACKOFF_S)))
                if time.monotonic() >= deadline:
                    raise GossipBusError(
                        f"failed to write event to the coordination database: {exc}"
                    ) from exc
                continue
            if inserted:
                self.schedule_embedding(row_id, safe_payload)
            return stored_uuid

    async def tail(
        self, limit: int = 20, event_type: Optional[str] = None
    ) -> list[dict]:
        """Return recent events, optionally filtered by event type."""
        await self._ensure_initialized()
        try:
            async with self.connect() as db:
                if event_type:
                    cursor = await db.execute(
                        "SELECT id, event_uuid, ts, event_type, payload_json FROM gossip "
                        "WHERE event_type = ? ORDER BY id DESC LIMIT ?",
                        (event_type, limit),
                    )
                else:
                    cursor = await db.execute(
                        "SELECT id, event_uuid, ts, event_type, payload_json FROM gossip "
                        "ORDER BY id DESC LIMIT ?",
                        (limit,),
                    )
                rows = await cursor.fetchall()
        except (aiosqlite.Error, sqlite3.Error, OSError) as exc:
            raise GossipBusError(
                f"failed to read events from the coordination database: {exc}"
            ) from exc
        return [
            {
                "row_id": row[0],
                "uuid": row[1],
                "ts": row[2],
                "event_type": row[3],
                "payload": json.loads(row[4]),
            }
            for row in rows
        ]

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        event_type: Optional[str] = None,
    ) -> list[dict]:
        """Search indexed event payloads using a sanitized query."""
        await self._ensure_initialized()
        safe_query = _sanitize_fts_query(query)
        if not safe_query:
            return []
        try:
            async with self.connect() as db:
                if event_type:
                    cursor = await db.execute(
                        """SELECT g.id, g.event_uuid, g.ts, g.event_type, g.payload_json
                           FROM gossip_fts f
                           JOIN gossip g ON g.id = f.rowid
                           WHERE gossip_fts MATCH ? AND g.event_type = ?
                           ORDER BY rank LIMIT ?""",
                        (safe_query, event_type, limit),
                    )
                else:
                    cursor = await db.execute(
                        """SELECT g.id, g.event_uuid, g.ts, g.event_type, g.payload_json
                           FROM gossip_fts f
                           JOIN gossip g ON g.id = f.rowid
                           WHERE gossip_fts MATCH ?
                           ORDER BY rank LIMIT ?""",
                        (safe_query, limit),
                    )
                rows = await cursor.fetchall()
            return [
                {
                    "row_id": row[0],
                    "uuid": row[1],
                    "ts": row[2],
                    "event_type": row[3],
                    "payload": json.loads(row[4]),
                }
                for row in rows
            ]
        except Exception:
            return []

    async def _embed_and_store(self, row_id: int, payload: dict) -> None:
        """Embed a new event if nobody else owns it. A success also retries a bounded batch of events the gate
        refused earlier."""
        claim = f"retrying:{int(time.time())}:0"
        try:
            owned = await self._claim(row_id, "pending", claim)
        except (aiosqlite.Error, sqlite3.Error, OSError) as exc:
            logger.debug("gossip: event %s was not claimed for embedding: %s", row_id, exc)
            return
        if owned and await self._embed_one(row_id, payload, claim) == "embedded":
            try:
                await self._retry_pending()
            except (aiosqlite.Error, sqlite3.Error, OSError) as exc:
                logger.debug("gossip: pending embeddings were not retried: %s", exc)

    async def _claim(self, row_id: int, seen: str, claim: str) -> bool:
        """Take an event by compare-and-set: True only for the one caller that saw ``seen`` and wrote ``claim``."""
        async with self.connect() as db:
            taken = await db.execute(
                "UPDATE gossip SET embed_status = ? WHERE id = ? AND embed_status = ?", (claim, row_id, seen),
            )
            await db.commit()
        return taken.rowcount == 1

    async def _embed_one(self, row_id: int, payload: dict, claim: str, if_refused: str = "pending") -> str:
        """Embed one event under ``claim``, record its status and return ``embedded``, ``refused`` or ``failed``,
        or ``superseded`` when another holder took the event over: then nothing is written."""
        from perpetua_tools import local_model_gate
        from perpetua_tools.file_lock import LockTimeout

        try:
            from orchestrator.memory_embed import get_embedding
            from orchestrator.memory_store import get_lance_store

            text = json.dumps(payload)
            embedding = await get_embedding(text)
            store = get_lance_store(dim=len(embedding))  # the vector says its own size: no second probe
            if not await self._holds(row_id, claim):
                return "superseded"
            await store.add(row_id=row_id, text=text, embedding=embedding)
            # A takeover between the hold check and the vector write must not mark us embedded or retry others.
            if not await self._holds(row_id, claim):
                return "superseded"  # a takeover won after the vector write; status stays with the owner
            outcome = status = "embedded"
        except (local_model_gate.LocalModelRefused, LockTimeout):
            outcome, status = "refused", if_refused  # model admission or storage is temporarily unavailable
        except Exception:
            outcome = status = "failed"
        await self._update_embed_status(row_id, status, claim)
        return outcome

    async def _holds(self, row_id: int, claim: str) -> bool:
        """True while the event still carries this holder's claim."""
        async with self.connect() as db:
            cursor = await db.execute("SELECT 1 FROM gossip WHERE id = ? AND embed_status = ?", (row_id, claim))
            return await cursor.fetchone() is not None

    async def _retry_pending(self) -> None:
        """Embed up to one batch of older ``pending`` events.

        Runs only after a success, so a gate that keeps refusing causes no retries; the first refusal ends the
        batch. One event gets a limited number of retries and is then ``failed``; those tried least go first.
        Every attempt, the first included, claims its event before embedding, so two never work on one, and a
        claim is taken over only once it is old (its owner died), judged by when it was claimed and never by the
        event's own time. Unowned events newer than the age limit wait.

        Statuses: ``pending``, ``pending:<retries>``, ``retrying:<claim time>:<retries>`` (``0``: first attempt).
        """
        now = int(time.time())
        async with self.connect() as db:
            cursor = await db.execute(
                "SELECT id, payload_json, embed_status FROM gossip "
                "WHERE embed_status != 'embedded' AND ("
                "((embed_status = 'pending' OR embed_status LIKE 'pending:%') AND ts <= ?) OR "
                "(embed_status LIKE 'retrying:%' AND CAST(substr(embed_status, 10) AS INTEGER) <= ?)) "
                "ORDER BY CASE WHEN embed_status = 'pending' THEN 0 WHEN embed_status LIKE 'pending:%' "
                "THEN CAST(substr(embed_status, 9) AS INTEGER) ELSE 1 END, id LIMIT ?",
                (now - _RETRY_MIN_AGE_S, now - _RETRY_MIN_AGE_S, _RETRY_BATCH),
            )
            rows = await cursor.fetchall()
        for row_id, payload_json, seen in rows:
            used = _retries_used(seen)
            attempt = used + 1
            taken = "failed" if used >= _RETRY_ATTEMPTS else f"retrying:{int(time.time())}:{attempt}"
            if not await self._claim(row_id, seen, taken) or taken == "failed":
                continue  # another process took it, or it has used every retry
            try:
                payload = json.loads(payload_json)
            except ValueError:
                await self._update_embed_status(row_id, "failed", taken)  # it can never be embedded
                continue
            if_refused = "failed" if attempt >= _RETRY_ATTEMPTS else f"pending:{attempt}"
            if await self._embed_one(row_id, payload, taken, if_refused) == "refused":
                return

    async def _update_embed_status(self, row_id: int, status: str, claim: str) -> None:
        """Persist the embedding status for one event, only while ``claim`` is still the one on it."""
        async with self.connect() as db:
            await db.execute(
                "UPDATE gossip SET embed_status = ? WHERE id = ? AND embed_status = ?",
                (status, row_id, claim),
            )
            await db.commit()
