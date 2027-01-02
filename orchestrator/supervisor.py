"""Perpetua-Tools V1 OrchestrationSupervisor — file-based persistence only.

No DB, no SQLite.  All state lives in two artefacts:
  .state/jobs.jsonl          — append-only event log (one JSON line per transition)
  .state/jobs/<id>/result.json — per-job result artifact

Dispatch shape (Anthropic pattern): coordinator → worker, depth ≤ MAX_DEPTH=1.
Workers never spawn sub-workers (hard-enforced at submit_job time).

References:
  - Anthropic pattern synthesis: v2/5-Anthropic-agent-design.md §1, §2, §4
  - Brainstorm doc: orama-system/docs/2026-05-08-v1-supervisor-brainstorm.md §4
  - SKILL.md rules: no auto-retry on HardwareAffinityError; fail-closed
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import sys
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Union
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

from utils.dispatch_models import backend_requires_dispatch_model
from utils.hardware_policy import HardwareAffinityError, check_affinity
from orchestrator.cost_guard import subagent_report
from orchestrator.dispatch_guard import DispatchGuard, DispatchRequest, PolicyEvaluator, ApprovalVerifier


# ── Constants ─────────────────────────────────────────────────────────────────
MAX_DEPTH = 1       # Anthropic hard constraint: depth > 1 rejected
MAX_THREADS = 25    # Anthropic spec ceiling — 25 concurrent workers max
STATE_DIR = Path(".state")
JOBS_JSONL = STATE_DIR / "jobs.jsonl"
CANCEL_CONFIRM_TIMEOUT_SECONDS = 5.0
# Direct-child terminate wait. Separate from cancel confirmation; v1 uses the
# same duration. Worst-case HTTP cancel is confirm (5s) + containment (5s) +
# annotation retries. Orama's portal cancel timeout (~15s) covers that budget.
CONTAINMENT_TIMEOUT_SECONDS = CANCEL_CONFIRM_TIMEOUT_SECONDS
CONTAINMENT_ANNOTATION_ATTEMPTS = 3
CONTAINMENT_ANNOTATION_RETRY_DELAY_SECONDS = 0.05
CONTAINMENT_VERIFIED = "verified"
CONTAINMENT_UNRESOLVED = "unresolved"
CONTAINMENT_NOT_APPLICABLE = "not-applicable"
CLI_TREE_CONTAINED = "contained"  # equals utils.win_exec.CONTAINED
WORKER_KIND_CLI = "cli"
WORKER_KIND_IN_PROCESS = "in-process"

_supervisor_ctx: contextvars.ContextVar["OrchestrationSupervisor | None"] = (
    contextvars.ContextVar("orchestration_supervisor", default=None)
)


def current_orchestration_supervisor() -> "OrchestrationSupervisor | None":
    """Return the supervisor executing the current worker task, if any."""
    return _supervisor_ctx.get()


async def wait_process_exit(proc: asyncio.subprocess.Process, timeout: float) -> None:
    """Wait until ``proc`` exits or the monotonic deadline passes.

    ``verified`` is decided only from ``returncode``. Calling ``terminate()``
    is not itself proof of exit. The deadline uses ``loop.time()`` so a wall
    clock step cannot stretch or shrink the containment window.
    """
    if timeout <= 0 or proc.returncode is not None:
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while proc.returncode is None:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            return

# Backends that run entirely on the Mac GPU.  The Windows coder pool preempts
# these when a healthy Windows endpoint is available.  "mlx" is included so a
# future MLX worker (Apple Silicon accelerated) is also preempted correctly.
# Must stay in sync with worker_registry.WORKER_REGISTRY key names.
_MAC_LOCAL_BACKENDS: frozenset = frozenset(
    {"ollama", "ollama-mac", "lmstudio-mac", "mlx"}
)


# Jobs that write code; only these may be moved to a cloud coder when local coders are down.
_CODER_SPECIALIZATIONS: frozenset = frozenset({"python-coding", "test-writing"})
# Workers that take none of the model, effort or fast options.
_NO_OVERRIDE_BACKENDS: frozenset = frozenset({"codex", "gemini", "agy", "cloud-coder"})


def _refuse_overrides(backend: str, metadata: dict) -> None:
    """Reject options the worker would ignore."""
    if backend in _NO_OVERRIDE_BACKENDS and any(
        metadata.get(key) is not None for key in ("model", "effort", "fast")
    ):
        raise ValueError("CLI model, effort and fast overrides are not supported by this worker")


# ── Enums ─────────────────────────────────────────────────────────────────────
class JobStatus(str, Enum):
    """Lifecycle states for a supervisor job."""
    QUEUED        = "queued"
    RUNNING       = "running"
    WAITING_INPUT = "waiting_input"
    SUCCEEDED     = "succeeded"
    FAILED        = "failed"
    CANCELLED     = "cancelled"


def _new_id_default() -> str:
    """Implement new id default."""
    return str(uuid.uuid4())


def _now_iso_default() -> str:
    """Implement now iso default."""
    return datetime.now(timezone.utc).isoformat()


class JobSpec(BaseModel):
    """Immutable job descriptor submitted to the supervisor.

    New fields added in § 5.1 of the unified absorption plan:
      role, specialization, session_id, parent_orchestrator_id,
      artifact_policy, depth.
    All existing fields remain backward-compatible (job_id and prompt
    now have sensible defaults so old call sites that omit them still work).
    """
    model_config = ConfigDict(frozen=True)

    # Core (all optional with safe defaults for backward compat)
    job_id:       str  = Field(default_factory=_new_id_default)
    intent:       str  = ""
    prompt:       str  = ""
    backend_hint: Optional[str] = None   # "auto"|"codex"|"gemini"|…
    constraints:  Union[List[str], Dict[str, Any]] = Field(default_factory=dict)   # max_seconds/tokens (dict) or constraint tags (list)
    metadata:     Dict[str, Any] = Field(default_factory=dict)   # model, …
    created_at:   str  = Field(default_factory=_now_iso_default)

    # New worker-role fields (§ 5.1)
    role:                    Optional[str] = None
    specialization:          Optional[str] = None
    session_id:              Optional[str] = None
    parent_orchestrator_id:  Optional[str] = None
    artifact_policy:         Optional[str] = None   # "default" | None | custom tag

    # Provenance for §5.1 lineage: HTTP auth lane ≠ session ownership.
    authenticated_lane: Optional[str] = None
    lineage_trust: Literal["caller_reported", "verified"] = "caller_reported"

    # V1 depth invariant: workers do NOT spawn sub-workers
    depth: int = Field(default=0, ge=0)

    # Skill routing: maps to openclaw-skills SKILL_MAP when set
    task_type: str = ""

    @field_validator("depth", mode="before")
    @classmethod
    def no_sub_workers(cls, v: Any) -> int:
        """Implement no sub workers."""
        val = int(v)
        if val != 0:
            raise ValueError(
                "Workers cannot spawn sub-workers in V1. depth must be 0."
            )
        return val

    def to_dict(self) -> dict:
        """Implement to dict."""
        return self.model_dump()


def caller_reported_lineage_metadata(
    metadata: Dict[str, Any] | None,
    *,
    session_id: Optional[str],
    parent_orchestrator_id: Optional[str],
) -> Dict[str, Any]:
    """Label persisted session lineage as caller-reported; never persist ``verified``.

    The control-plane bearer admits the submitter; it does not prove ownership
    of ``session_id`` or ``parent_orchestrator_id``. Downstream code must not
    treat those fields as PT-verified provenance.

    Submit and replay copy those ids as correlation metadata only. They are not
    authorization grants. ``lineage_trust="verified"`` is reserved and is not
    produced here.
    """
    stamped = dict(metadata) if isinstance(metadata, dict) else {}
    stamped.pop("lineage_trust", None)
    if session_id or parent_orchestrator_id:
        stamped["lineage_trust"] = "caller_reported"
    return stamped


# ── Pure persistence helpers ──────────────────────────────────────────────────
def _new_id() -> str:
    """Implement new id."""
    return str(uuid.uuid4())


def _now_iso() -> str:
    """Implement now iso."""
    return datetime.now(timezone.utc).isoformat()


def _ensure_state_dir(state_dir: Path) -> None:
    """Implement ensure state dir."""
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "jobs").mkdir(exist_ok=True)


def _append_event(jobs_file: Path, job_id: str, event: dict) -> None:
    """
    Append a single JSONL event record for a job to the given jobs file.
    
    The written record combines an ISO UTC timestamp (`ts`), the provided `job_id`, and the key/value pairs from `event` (any `JobStatus` values are serialized to their `.value`). The append is performed under an exclusive file lock and flushed to stable storage to avoid interleaved lines and to make the entry durable on disk.
    """
    import os as _os
    # Serialise JobStatus values to their string form
    serialisable = {
        k: (v.value if isinstance(v, JobStatus) else v)
        for k, v in event.items()
    }
    line = json.dumps({"ts": _now_iso(), "job_id": job_id, **serialisable}) + "\n"
    with jobs_file.open("a+", encoding="utf-8") as fh:
        lock_release = _lock_jobs_file(fh)
        try:
            fh.seek(0, _os.SEEK_END)
            fh.write(line)
            fh.flush()
            _os.fsync(fh.fileno())
        finally:
            lock_release()


def _lock_jobs_file(fh):
    """Take an exclusive append lock with Unix and Windows stdlib primitives."""
    try:
        import fcntl as _fcntl

        _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX)

        def _release() -> None:
            """Implement release."""
            try:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
            except OSError:
                pass  # lock release on a closing fh is non-fatal

        return _release
    except ImportError:
        import msvcrt as _msvcrt

        fh.seek(0)
        _msvcrt.locking(fh.fileno(), _msvcrt.LK_LOCK, 1)

        def _release() -> None:
            """Implement release."""
            try:
                fh.seek(0)
                _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
            except OSError:
                pass  # lock release on a closing fh is non-fatal

        return _release


def _load_events(jobs_file: Path) -> list[dict]:
    """
    Load persisted job event records from a JSONL file.
    
    Ignores empty lines and silently skips lines that fail JSON decoding (tolerates truncated or corrupt trailing lines).
    
    Returns:
        list[dict]: Parsed event objects in file order; an empty list if the file does not exist.
    """
    if not jobs_file.exists():
        return []
    events: list[dict] = []
    for raw in jobs_file.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if raw:
            try:
                events.append(json.loads(raw))
            except json.JSONDecodeError:
                pass
    return events


def _latest_status_per_job(events: list[dict]) -> dict[str, dict]:
    """Fold the event log → last-known event per job_id."""
    states: dict[str, dict] = {}
    for evt in events:
        jid = evt.get("job_id")
        if jid:
            states[jid] = evt
    return states


_REPLAYABLE_STATUSES = frozenset(
    {
        JobStatus.SUCCEEDED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }
)


class ReplayJobNotFoundError(ValueError):
    """Raised when replay targets a job id that has no lifecycle events."""


class ReplayJobNotReplayableError(ValueError):
    """Raised when the job's latest status is not a terminal replayable state."""


class ReplayNoQueuedSpecError(ValueError):
    """Raised when no durable QUEUED event carries the job's JobSpec."""


def _first_queued_event(events: list[dict], job_id: str) -> dict | None:
    """Return the first QUEUED lifecycle event for one job, if any."""
    for event in events:
        if (
            event.get("job_id") == job_id
            and event.get("status") == JobStatus.QUEUED.value
        ):
            return event
    return None


def _queued_spec_for_job(events: list[dict], job_id: str) -> dict | None:
    """Return the original persisted spec for one job's QUEUED transition.

    Lifecycle events intentionally record only state-specific data. Replay must
    therefore recover its source from the first QUEUED event, rather than the
    latest terminal event selected by ``_latest_status_per_job``.
    """
    event = _first_queued_event(events, job_id)
    if event is None:
        return None
    spec = event.get("spec")
    return spec if isinstance(spec, dict) else None


_LIST_SPEC_COLUMNS = ("intent", "role", "backend_hint")


def _list_records_per_job(events: list[dict]) -> list[dict]:
    """Project lifecycle events into safe list rows without changing status authority.

    The queued event is the durable source of submitted intent and start time;
    the latest event remains authoritative for lifecycle status and update time.
    Full specs remain available to replay through ``_queued_spec_for_job`` but
    are deliberately not copied to terminal list rows.
    """
    states = _latest_status_per_job(events)
    queued_events: dict[str, dict] = {}
    for event in events:
        job_id = event.get("job_id")
        if (
            isinstance(job_id, str)
            and event.get("status") == JobStatus.QUEUED.value
        ):
            queued_events.setdefault(job_id, event)

    records: list[dict] = []
    for job_id, latest in states.items():
        row = dict(latest)
        queued = queued_events.get(job_id)
        if queued is not None:
            if row.get("created_at") is None and queued.get("ts") is not None:
                row["created_at"] = queued["ts"]
            spec = queued.get("spec")
            if isinstance(spec, dict):
                for key in _LIST_SPEC_COLUMNS:
                    if row.get(key) is None and spec.get(key) is not None:
                        row[key] = spec[key]
        if row.get("updated_at") is None and row.get("ts") is not None:
            row["updated_at"] = row["ts"]
        records.append(row)
    return records


# ── Main supervisor class ─────────────────────────────────────────────────────
class OrchestrationSupervisor:
    """
    V1 durable orchestration supervisor.

    File-based persistence — no DB, no SQLite.
    All state transitions append to .state/jobs.jsonl.
    Per-job results land in .state/jobs/<id>/result.json.

    Public API (wired to FastAPI in orchestrator/fastapi_app.py):
      submit_job(spec)       → job_id (str)
      get_status(job_id)     → dict | None
      cancel(job_id)         → bool
      cancel_with_terminal_state(job_id) → (requested, terminal state)
      has_registered_child(job_id) → bool (HTTP cancel fail-closed path)
      note_child / clear_child → direct-child map (workers; not HTTP)
      replay(job_id, …)      → new job_id (str)
      list_jobs(status?)     → list[dict]
    """

    MAX_DEPTH   = MAX_DEPTH
    MAX_THREADS = MAX_THREADS

    def __init__(self, state_dir: Path | str = STATE_DIR, *, dispatch_policy: PolicyEvaluator | None = None, approval_verifier: ApprovalVerifier | None = None) -> None:
        """
        Initialize the OrchestrationSupervisor and prepare on-disk state and runtime caches.
        
        Parameters:
            state_dir (Path | str): Directory used to persist supervisor state (jobs.jsonl and per-job artifacts). Defaults to the module-level STATE_DIR.
        
        Side effects:
            - Ensures the state directory and its jobs subdirectory exist.
            - Sets the process environment variable `PT_STATE_DIR` to the resolved state directory path.
            - Initializes in-memory runtime fields (active task map, cached gossip bus handle, and gossip failure flag).
        """
        from orchestrator.gossip_bus import is_default_state_dir_arg, resolve_default_state_dir

        if is_default_state_dir_arg(state_dir):
            self._state_dir = resolve_default_state_dir()
        else:
            self._state_dir = Path(state_dir)
        self._jobs_file = self._state_dir / "jobs.jsonl"
        self._active: dict[str, asyncio.Task] = {}
        self._children: dict[str, asyncio.subprocess.Process] = {}
        # Supervisor-owned containment. A cancelled HTTP request must not
        # abandon a direct child after cancellation is already durable.
        self._containment_tasks: dict[str, asyncio.Task] = {}
        # A callback-owned cleanup may finish before another cancellation
        # caller observes it. Remember that bounded attempt so one lifecycle
        # cannot launch a second set of annotation retries.
        self._containment_cleanup_finished: set[str] = set()
        # Cached GossipBus (set on first _record_to_gossip; reused per
        # supervisor instance to avoid re-running CREATE TABLE IF NOT EXISTS
        # schema DDL on every job completion). Lazy because GossipBus opens an
        # aiosqlite connection — we don't pay for that if no jobs ever emit.
        self._gossip_bus = None
        # Once-per-process rate limit for gossip emit failures. First failure
        # logs at WARNING (so ops sees memory recall is broken); subsequent
        # failures drop back to DEBUG to avoid log spam.
        self._gossip_warned = False
        _ensure_state_dir(self._state_dir)
        self._dispatch_guard = DispatchGuard(self._state_dir, policy=dispatch_policy, approval_verifier=approval_verifier)
        # Process-global PT_STATE_DIR mutation — load-bearing for memory_node's
        # module-level `_default_bus` singleton. memory_node._get_default_bus()
        # is called from request paths that don't have a supervisor handle and
        # resolves the DB path via this env var. Single supervisor per process
        # in production; tests use monkeypatch.setenv for isolation.
        # Colocate GossipBus with jobs.jsonl so memory recall sees completed work.
        os.environ["PT_STATE_DIR"] = str(self._state_dir.resolve())

    # ── Public API ─────────────────────────────────────────────────────────────

    async def submit_job(self, spec: JobSpec) -> str:
        """Validate → persist QUEUED → fire async worker task → return job_id."""
        # Only the dispatcher may set _win_endpoint (injected after pool probe).
        if spec.metadata and "_win_endpoint" in spec.metadata:
            meta = {k: v for k, v in spec.metadata.items() if k != "_win_endpoint"}
            spec = spec.model_copy(update={"metadata": meta})

        # Depth guard — workers cannot spawn sub-workers
        if spec.depth > self.MAX_DEPTH:
            raise ValueError(
                f"Depth {spec.depth} exceeds MAX_DEPTH={self.MAX_DEPTH}. "
                "Worker spawning sub-workers is forbidden."
            )
        # Thread ceiling
        if len(self._active) >= self.MAX_THREADS:
            raise RuntimeError(
                f"Thread ceiling {self.MAX_THREADS} reached; cannot accept new job."
            )
        # Hardware affinity + explicit model ids BEFORE any LLM call (Anthropic Pattern 4).
        # Uses resolved backend (not only backend_hint) so role/intent paths cannot skip policy.
        from orchestrator.worker_registry import resolve_backend

        backend = resolve_backend(spec)
        if backend_requires_dispatch_model(backend):
            # Affinity gate only — do not inject metadata.model here. Injection at
            # QUEUED time pins Mac defaults so Windows pool preemption would POST the
            # wrong model id to lmstudio-win (see test_submit_then_win_preempt_*).
            from utils.dispatch_models import resolve_dispatch_model

            plat = OrchestrationSupervisor._backend_to_platform(backend)
            model_id = resolve_dispatch_model(
                backend,
                spec.metadata or {},
                role=spec.role,
                specialization=spec.specialization,
            )
            check_affinity(model_id, plat)

        self._append_lifecycle_event(
            spec,
            JobStatus.QUEUED,
            spec=spec.to_dict(),
        )
        task = asyncio.create_task(
            self._run_worker(spec),
            name=f"worker-{spec.job_id}",
        )
        self._active[spec.job_id] = task
        # The worker owns the durable cancellation transition. Its done
        # callback starts direct-child containment after that transition even
        # when the caller used the legacy acknowledgement-only ``cancel()`` or
        # its request task disappeared before it could await cleanup.
        task.add_done_callback(
            lambda finished, job_id=spec.job_id: self._on_cancelled_worker_done(
                job_id, finished
            )
        )
        return spec.job_id

    async def get_status(self, job_id: str) -> dict | None:
        """Return last-known event for job_id, augmented with artifact path."""
        events = _load_events(self._jobs_file)
        states = _latest_status_per_job(events)
        raw = states.get(job_id)
        if raw is None:
            return None

        result_path = self._state_dir / "jobs" / job_id / "result.json"
        result = None
        if result_path.exists():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except Exception:
                pass

        return {
            **raw,
            "artifact": str(result_path) if result_path.exists() else None,
            "result": result,
        }

    async def cancel(self, job_id: str) -> bool:
        """Cancel a running job.  Returns True if cancellation was requested."""
        task = self._active.get(job_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    def _on_cancelled_worker_done(self, job_id: str, task: asyncio.Task) -> None:
        """Persist a pre-start cancellation and schedule its owned cleanup.

        A running worker writes ``cancelled`` before it re-raises
        ``CancelledError``. A task cancelled before its coroutine begins has
        no opportunity to write that event, so the completion callback writes
        it here. In both cases containment begins independently of the API
        request that initiated cancellation.
        """
        if not task.cancelled():
            return

        try:
            if self._active.get(job_id) is task:
                self._active.pop(job_id, None)

            latest = _latest_status_per_job(_load_events(self._jobs_file)).get(job_id)
            if latest is None or latest.get("status") != JobStatus.CANCELLED.value:
                self._append_event(job_id, {"status": JobStatus.CANCELLED.value})
                latest = _latest_status_per_job(_load_events(self._jobs_file)).get(job_id)

            # ``cancel_with_terminal_state`` may already have completed fast direct
            # child containment before this callback runs. Do not append a second
            # in-process annotation after that cleanup cleared the child mapping.
            if not self._has_containment_annotation(latest):
                self._ensure_containment_task(job_id)
        except Exception as exc:
            # Done callbacks otherwise surface only as event-loop diagnostics.
            # Durable cancellation is already preserved; make the containment
            # scheduling failure visible without crashing an unrelated task.
            import logging

            logging.getLogger(__name__).warning(
                "failed to schedule containment for cancelled job %s: %s",
                job_id,
                exc,
            )

    @staticmethod
    def _has_containment_annotation(event: dict | None) -> bool:
        """Return whether a terminal event already records containment."""
        return (
            event is not None
            and event.get("status") == JobStatus.CANCELLED.value
            and "worker_kind" in event
            and "containment_state" in event
        )

    def _ensure_containment_task(self, job_id: str) -> asyncio.Future[None]:
        """Return the supervisor-owned cleanup task for one cancelled job.

        The task is created once and stored on this supervisor. Cancelling the
        caller that is awaiting it does not cancel the cleanup.
        """
        existing = self._containment_tasks.get(job_id)
        if existing is not None and not existing.done():
            return existing

        latest = _latest_status_per_job(_load_events(self._jobs_file)).get(job_id)
        if self._has_containment_annotation(latest):
            # A completed cleanup task is removed from the in-memory registry.
            # Re-read the durable event so a later waiter cannot emit a second
            # ``in-process/not-applicable`` annotation after a fast CLI exit.
            completed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            completed.set_result(None)
            return completed
        if job_id in self._containment_cleanup_finished:
            completed = asyncio.get_running_loop().create_future()
            completed.set_result(None)
            return completed

        task = asyncio.create_task(
            self._run_containment_cleanup(job_id),
            name=f"containment-{job_id}",
        )
        self._containment_tasks[job_id] = task

        def _drop(done: asyncio.Task, jid: str = job_id) -> None:
            """Implement drop."""
            if self._containment_tasks.get(jid) is done:
                self._containment_tasks.pop(jid, None)

        task.add_done_callback(_drop)
        return task

    async def _run_containment_cleanup(self, job_id: str) -> None:
        """Persist direct-child containment without tying it to the caller.

        A failed annotation retains the child mapping, so a bounded retry can
        preserve the CLI classification rather than falling back to the
        legacy in-process interpretation.  After the final failure the
        mapping deliberately remains available for operator recovery and for
        the HTTP cancellation response to report an unresolved CLI child.
        """
        import logging

        logger = logging.getLogger(__name__)
        try:
            for attempt in range(1, CONTAINMENT_ANNOTATION_ATTEMPTS + 1):
                try:
                    await self._record_direct_child_containment(job_id)
                    return
                except Exception as exc:
                    if attempt == CONTAINMENT_ANNOTATION_ATTEMPTS:
                        logger.warning(
                            "containment annotation failed for job %s after %d attempts: %s",
                            job_id,
                            attempt,
                            exc,
                        )
                        return
                    logger.warning(
                        "containment annotation failed for job %s on attempt %d/%d; retrying: %s",
                        job_id,
                        attempt,
                        CONTAINMENT_ANNOTATION_ATTEMPTS,
                        exc,
                    )
                    if CONTAINMENT_ANNOTATION_RETRY_DELAY_SECONDS > 0:
                        await asyncio.sleep(CONTAINMENT_ANNOTATION_RETRY_DELAY_SECONDS)
        finally:
            self._containment_cleanup_finished.add(job_id)

    async def _await_containment(self, job_id: str) -> None:
        """Await this job's cleanup without letting caller cancellation stop it."""
        await asyncio.shield(self._ensure_containment_task(job_id))

    async def cancel_with_terminal_state(self, job_id: str) -> tuple[bool, str | None]:
        """Request cancellation and report the durable terminal state, if reached.

        ``cancel()`` keeps its legacy acknowledgement-only behavior.  Callers
        that need to decide whether it is safe to reuse a dispatch approval use
        this method instead: it waits a bounded interval for the task's
        cancellation checkpoint and returns ``cancelled`` only after that
        checkpoint is persisted. A task cancelled before its coroutine starts
        needs an explicit event because it cannot write the checkpoint itself.

        Direct-child containment runs on a supervisor-owned task. Callers await
        that task, including a later cancel after the worker is already
        terminal. Cancelling the caller does not cancel containment.
        """
        inflight = self._containment_tasks.get(job_id)
        if inflight is not None and not inflight.done():
            await asyncio.shield(inflight)
            status = await self.get_status(job_id)
            terminal_state = status.get("status") if status is not None else None
            return True, terminal_state

        task = self._active.get(job_id)
        if task is None or task.done() or not task.cancel():
            status = await self.get_status(job_id)
            terminal_state = status.get("status") if status is not None else None
            if terminal_state == JobStatus.CANCELLED.value and job_id in self._children:
                await self._await_containment(job_id)
                return True, terminal_state
            return False, terminal_state

        worker_done = asyncio.Event()

        def _mark_worker_done(_finished: asyncio.Task) -> None:
            """Implement mark worker done."""
            worker_done.set()

        task.add_done_callback(_mark_worker_done)
        try:
            await asyncio.wait_for(worker_done.wait(), timeout=CANCEL_CONFIRM_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            pass
        finally:
            task.remove_done_callback(_mark_worker_done)

        status = await self.get_status(job_id)
        terminal_state = status.get("status") if status is not None else None
        if task.cancelled():
            if self._active.get(job_id) is task:
                self._active.pop(job_id, None)
            if terminal_state != JobStatus.CANCELLED.value:
                self._append_event(job_id, {"status": JobStatus.CANCELLED})
                terminal_state = JobStatus.CANCELLED.value
        if terminal_state == JobStatus.CANCELLED.value:
            await self._await_containment(job_id)
        return True, terminal_state

    def note_child(self, job_id: str, proc: asyncio.subprocess.Process) -> None:
        """Register a direct CLI child for ``job_id`` (identity-safe).

        If a different still-running process is already mapped for ``job_id``,
        the existing entry is kept (v1 identity policy). A later registration
        replaces only when the prior child has exited or is the same object.
        HTTP cancel does not read this map; it calls ``has_registered_child``.
        """
        existing = self._children.get(job_id)
        if (
            existing is not None
            and existing is not proc
            and existing.returncode is None
        ):
            return
        self._children[job_id] = proc

    def has_registered_child(self, job_id: str) -> bool:
        """Return whether this supervisor still owns a direct child for ``job_id``.

        True while a ``note_child`` mapping remains. Containment keeps that
        mapping when the annotation write fails so HTTP cancel can report
        ``cli`` / ``unresolved`` through this method instead of a private map.
        """
        return job_id in self._children

    def clear_child(self, job_id: str, proc: asyncio.subprocess.Process) -> None:
        """Remove a registered child only when it is still the mapped object."""
        if self._children.get(job_id) is proc:
            self._children.pop(job_id, None)

    async def _record_direct_child_containment(self, job_id: str) -> None:
        """After durable cancel, terminate the direct CLI child and persist outcome.

        ``worker_kind`` is derived here from whether this supervisor registered a
        child. Callers cannot supply it. ``verified`` requires ``returncode``
        and a ``contained`` tree-kill status (Windows kills the whole process
        tree; the honest status is stored as ``containment_detail``); a
        successful ``terminate()`` call is not enough.
        """
        proc = self._children.get(job_id)
        if proc is None:
            self._append_event(
                job_id,
                {
                    "status": JobStatus.CANCELLED.value,
                    "worker_kind": WORKER_KIND_IN_PROCESS,
                    "containment_state": CONTAINMENT_NOT_APPLICABLE,
                },
            )
            return

        from orchestrator.cli_launch import terminate_cli_tree

        # Always run the tree kill, even when the root already exited: its
        # orphaned descendants may still be alive inside the job.
        tree_status = await terminate_cli_tree(proc, CONTAINMENT_TIMEOUT_SECONDS)
        if proc.returncode is None:
            await wait_process_exit(proc, CONTAINMENT_TIMEOUT_SECONDS)
        # verified needs BOTH the direct child's returncode and a status that is
        # exactly ``contained`` (job-scoped on Windows); escaped/unknown is unresolved.
        containment_state = (
            CONTAINMENT_VERIFIED
            if proc.returncode is not None and tree_status == CLI_TREE_CONTAINED
            else CONTAINMENT_UNRESOLVED
        )
        self._append_event(
            job_id,
            {
                "status": JobStatus.CANCELLED.value,
                "worker_kind": WORKER_KIND_CLI,
                "containment_state": containment_state,
                "containment_detail": tree_status,
            },
        )
        # Preserve the direct-child identity until the durable annotation is
        # written. If that write fails, a later cancellation can retry CLI
        # containment rather than falsely falling back to in-process.
        self.clear_child(job_id, proc)

    async def replay(self, job_id: str, overrides: dict | None = None) -> str:
        """Re-run a failed or cancelled job under a new job_id.

        Rebuilds the queued specification (not the terminal event), restamps
        ``lineage_trust`` as ``caller_reported``, and never promotes stored or
        override trust to ``verified``.
        """
        events = _load_events(self._jobs_file)
        states = _latest_status_per_job(events)
        raw = states.get(job_id)
        if raw is None:
            raise ReplayJobNotFoundError(f"Job {job_id} not found")
        if raw.get("status") not in _REPLAYABLE_STATUSES:
            raise ReplayJobNotReplayableError(f"Job {job_id} is not replayable")

        queued_spec = _queued_spec_for_job(events, job_id)
        if queued_spec is None:
            raise ReplayNoQueuedSpecError(f"Job {job_id} has no queued specification")

        spec_dict = {**queued_spec, **(overrides or {})}
        metadata = dict(spec_dict.get("metadata") or {})
        if overrides and overrides.get("dispatch_scope") is not None:
            metadata["dispatch_scope"] = overrides["dispatch_scope"]
        session_id = spec_dict.get("session_id")
        parent_orchestrator_id = spec_dict.get("parent_orchestrator_id")
        new_spec = JobSpec(
            job_id=_new_id(),
            intent=spec_dict.get("intent", "freeform"),
            prompt=spec_dict.get("prompt", ""),
            backend_hint=spec_dict.get("backend_hint"),
            constraints=spec_dict.get("constraints", {}),
            metadata=caller_reported_lineage_metadata(
                metadata,
                session_id=session_id,
                parent_orchestrator_id=parent_orchestrator_id,
            ),
            role=spec_dict.get("role"),
            specialization=spec_dict.get("specialization"),
            session_id=session_id,
            parent_orchestrator_id=parent_orchestrator_id,
            artifact_policy=spec_dict.get("artifact_policy"),
            authenticated_lane=spec_dict.get("authenticated_lane"),
            lineage_trust="caller_reported",
            # Preserve skill-routing field so retries follow the same path.
            task_type=spec_dict.get("task_type", ""),
        )
        return await self.submit_job(new_spec)

    def list_jobs(self, status: Optional[JobStatus] = None) -> list[dict]:
        """Return safe list projections with queued intent and lifecycle timestamps."""
        events = _load_events(self._jobs_file)
        jobs = _list_records_per_job(events)
        if status is not None:
            jobs = [j for j in jobs if j.get("status") == status.value]
        return jobs

    # ── Internal ───────────────────────────────────────────────────────────────

    async def _run_worker(self, spec: JobSpec) -> None:
        """
        Execute a job, persist its result artifact, record lifecycle events, and emit gossip notifications.
        
        Appends a RUNNING event, calls the dispatch pipeline, writes the job artifact to .state/jobs/<job_id>/result.json (the serialized UTF-8 payload is capped at 2 MiB; if exceeded a truncated marker object is written), then appends a SUCCEEDED event and emits a "result" gossip. On HardwareAffinityError records a FAILED event with `policy: True` and emits an "error" gossip; on any other exception records a FAILED event and emits an "error" gossip. On cancellation records a CANCELLED event before re-raising the cancellation. Always removes the job from the active task map when finished.
        
        Parameters:
            spec (JobSpec): Immutable descriptor of the job to run; its `job_id` is used for event records and artifact path.
        
        Raises:
            asyncio.CancelledError: Re-raised after recording a CANCELLED event when the running task is cancelled.
        """
        self._append_lifecycle_event(spec, JobStatus.RUNNING)
        job_dir = self._state_dir / "jobs" / spec.job_id
        job_dir.mkdir(parents=True, exist_ok=True)

        ctx_token = _supervisor_ctx.set(self)
        try:
            result = await self._dispatch(spec)
            # Write result artifact BEFORE persisting final state.
            # Critical ordering from Anthropic spec: write checkpoint then kill,
            # never kill then write (data loss on crash during termination).
            #
            # Security (2026-05-28 v1 audit, HIGH 5): cap result size at 2 MiB.
            # An LLM running away (or a prompt-injected loop) can return many MB
            # of text per job; without a cap this fills .state/ and degrades the
            # supervisor. Truncated marker lets _dispatch tests assert the cap.
            _MAX_RESULT_BYTES = 2 * 1024 * 1024  # 2 MiB
            serialized = json.dumps(result, ensure_ascii=False, indent=2)
            serialized_bytes = serialized.encode("utf-8")
            if len(serialized_bytes) > _MAX_RESULT_BYTES:
                truncated = {
                    "status": "truncated",
                    "reason": f"result exceeded {_MAX_RESULT_BYTES} bytes",
                    "original_size_bytes": len(serialized_bytes),
                }
                serialized = json.dumps(truncated, ensure_ascii=False, indent=2)
            (job_dir / "result.json").write_text(serialized, encoding="utf-8")
            self._append_lifecycle_event(
                spec,
                JobStatus.SUCCEEDED,
                artifact=str(job_dir / "result.json"),
            )
            await self._record_to_gossip("result", spec)
            self._maybe_emit_periscope_job(
                spec,
                assistant_text=serialized[:4000],
            )

        except asyncio.CancelledError:
            # Write CANCELLED checkpoint BEFORE propagating cancellation
            self._append_lifecycle_event(spec, JobStatus.CANCELLED)
            self._maybe_emit_periscope_job(spec, assistant_text="cancelled")
            raise

        except HardwareAffinityError as exc:
            # Fail-closed — SKILL.md rule: no auto-retry on policy errors
            self._append_lifecycle_event(
                spec,
                JobStatus.FAILED,
                error=str(exc),
                policy=True,
            )
            await self._record_to_gossip("error", spec, {"detail": str(exc), "policy": True})
            self._maybe_emit_periscope_job(spec, assistant_text=str(exc)[:2000])

        except Exception as exc:
            self._append_lifecycle_event(
                spec,
                JobStatus.FAILED,
                error=str(exc),
            )
            await self._record_to_gossip("error", spec, {"detail": str(exc)})
            self._maybe_emit_periscope_job(spec, assistant_text=str(exc)[:2000])

        finally:
            _supervisor_ctx.reset(ctx_token)
            self._active.pop(spec.job_id, None)

    async def _record_to_gossip(
        self,
        event_type: str,
        spec: JobSpec,
        extra: dict | None = None,
    ) -> None:
        """
        Emit a job-related event to the GossipBus for downstream memory and gossip.
        
        Builds a payload containing `job_id`, `prompt`, `intent`, and `role` when present, merges `extra` if provided, lazily initializes the GossipBus, ensures the gossip DB is ready, and emits the event. All exceptions are suppressed: the first emission failure is logged at WARNING and subsequent failures are logged at DEBUG.
        
        Parameters:
            extra (dict | None): Additional key/value pairs to merge into the emitted payload.
        """
        import logging

        payload: dict = {
            "job_id": spec.job_id,
            "prompt": spec.prompt,
            "intent": spec.intent,
            "lineage_trust": spec.lineage_trust,
        }
        if spec.role:
            payload["role"] = spec.role
        if extra:
            payload.update(extra)
        # The immutable JobSpec owns this provenance label.  An error/result
        # detail may add context, but cannot relabel the job it reports.
        payload["lineage_trust"] = spec.lineage_trust
        try:
            from orchestrator.memory_node import ensure_gossip_db_ready  # noqa: PLC0415

            if self._gossip_bus is None:
                from orchestrator.gossip_bus import GossipBus, resolve_gossip_db_path  # noqa: PLC0415
                self._gossip_bus = GossipBus(resolve_gossip_db_path(self._state_dir))

            await ensure_gossip_db_ready(self._gossip_bus)
            await self._gossip_bus.emit(event_type, payload)  # type: ignore[arg-type]
        except Exception as exc:  # pragma: no cover
            log = logging.getLogger(__name__)
            if not self._gossip_warned:
                log.warning(
                    "_record_to_gossip: gossip emit failed — memory recall will not see "
                    "this job. Further failures suppressed to DEBUG. (%s)",
                    exc,
                )
                self._gossip_warned = True
            else:
                log.debug("_record_to_gossip: skipped — %s", exc)

    def _maybe_emit_periscope_job(self, spec: JobSpec, *, assistant_text: str) -> None:
        """Emit optional Periscope observation for a terminal supervisor job."""

        import logging

        log = logging.getLogger(__name__)
        try:
            from orchestrator.periscope_adapter import (
                emitter_enabled,
                maybe_emit_job_observation,
            )

            if not emitter_enabled():
                return

            started_at = None
            for evt in reversed(_load_events(self._jobs_file)):
                if evt.get("job_id") != spec.job_id:
                    continue
                if evt.get("status") == JobStatus.RUNNING.value:
                    started_at = evt.get("ts")
                    break
            maybe_emit_job_observation(
                state_dir=self._state_dir,
                job_id=spec.job_id,
                user_text=spec.prompt or spec.intent or "",
                assistant_text=assistant_text,
                started_at=started_at,
                model=str((spec.metadata or {}).get("model") or ""),
            )
        except Exception as exc:  # pragma: no cover
            log.debug("_maybe_emit_periscope_job: skipped — %s", exc)

    async def _inject_memory_context(self, spec: JobSpec) -> JobSpec:
        """
        Injects retrieved memory snippets into the job prompt when memory is enabled.
        
        If memory retrieval yields one or more text hits, a numbered "[MEMORY CONTEXT]" block
        is prepended to the existing prompt and a new JobSpec with the enriched prompt is returned.
        If memory is disabled via spec.metadata["use_memory"] == False, or retrieval returns no
        usable hits, the original spec is returned unchanged. This function never raises; on error
        it returns the original spec.
        
        Returns:
            JobSpec: the updated JobSpec with an injected memory context when available, otherwise the original spec.
        """
        if (spec.metadata or {}).get("use_memory", True) is False:
            return spec
        try:
            from orchestrator.memory_node import retrieve_context  # noqa: PLC0415
            hits = await retrieve_context(spec.prompt or spec.intent or "")
            if not hits:
                return spec
            context_block = "\n".join(
                f"[{i + 1}] {h.get('text', '')}" for i, h in enumerate(hits) if h.get("text")
            )
            if not context_block.strip():
                return spec
            enriched_prompt = (
                f"[MEMORY CONTEXT]\n{context_block}\n[END MEMORY CONTEXT]\n\n"
                + (spec.prompt or "")
            )
            return spec.model_copy(update={"prompt": enriched_prompt})
        except Exception as exc:  # pragma: no cover
            import logging  # noqa: PLC0415
            logging.getLogger(__name__).debug(
                "_inject_memory_context: error (ignored) — %s", exc
            )
            return spec

    async def _dispatch(self, spec: JobSpec) -> dict:
        """Route spec to the correct backend worker and return its result dict.

        Priority:
          0. Memory context injection (RAG — item 7) — enriches prompt when store
             has relevant context; degrades silently if store is empty or unavailable.
          1. openclaw-skills primary path (deterministic, zero-LLM)
          2. resolve_backend — compute the intended backend from role/intent/hint
          3. Windows coder pool probe — two cases:
             a. Mac-local backends (ollama, ollama-mac, lmstudio-mac, mlx):
                Windows preempts entirely when pool is reachable.
             b. Explicit ``lmstudio-win`` (via role map or backend_hint):
                Pool is probed to inject ``_win_endpoint``; without it the worker
                falls back to ``LM_STUDIO_WIN_ENDPOINTS`` which may not be set in
                environments that only configure ``WIN_CODER_ENDPOINTS``.
             Non-Windows backends (echo, codex, gemini) are never probed.
          4. Normal backend routing via WORKER_REGISTRY
        """
        import logging
        _log = logging.getLogger(__name__)
        original_spec = spec

        # 0. Memory context injection — enriches prompt before any routing decision.
        #    Degrades silently: empty store, missing dependencies → original spec unchanged.
        spec = await self._inject_memory_context(spec)

        # 1. Spawning gate — check if this task maps to a known openclaw-skills ID
        skill_envelope = self._try_skill_envelope(spec)
        if skill_envelope is not None:
            _log.info(
                "spawn_gate: routing job %s to skill %s",
                spec.job_id, skill_envelope.skill_id,
            )
            # SkillEnvelope is a @dataclass, not a Pydantic model — use to_dict().
            return {"status": "ok", "skill_envelope": skill_envelope.to_dict()}

        # 2. Resolve the intended backend first so the Windows override can
        #    inspect it. Must happen before any probe to avoid hijacking jobs
        #    whose backend_hint or intent points at non-Mac-local workers.
        from orchestrator.worker_registry import WORKER_REGISTRY, resolve_backend
        backend = resolve_backend(spec)

        # 3. Windows coder pool probe.
        # Probe whenever the job is destined for any Windows LM Studio path:
        #   • Mac-local backends → pool preempts routing (override)
        #   • explicit lmstudio-win → pool injects _win_endpoint (no routing change)
        # Skipped entirely for echo/codex/gemini/cloud so no unnecessary LAN probe.
        _needs_win_probe = backend in _MAC_LOCAL_BACKENDS or backend == "lmstudio-win"
        if _needs_win_probe:
            win_url = await self._get_reachable_windows_coder()
            if win_url is not None:
                from utils.model_endpoint_url import redact_endpoint_for_log

                _log.info(
                    "windows_coder_pool: dispatching job %s to %s",
                    spec.job_id,
                    redact_endpoint_for_log(win_url),
                )
                # Re-validate affinity for Windows + inject explicit model id (never "").
                spec_for_win = self._prepare_spec_for_inference(
                    spec, "lmstudio-win", affinity_platform="win"
                )
                worker_fn = WORKER_REGISTRY.get("lmstudio-win", WORKER_REGISTRY["echo"])
                spec_for_win = spec_for_win.model_copy(
                    update={
                        "metadata": {
                            **(spec_for_win.metadata or {}),
                            "_win_endpoint": win_url,
                        }
                    }
                )
                result = await self._guarded_worker(original_spec, spec_for_win, "lmstudio-win", worker_fn)
                if backend in _MAC_LOCAL_BACKENDS:
                    # Mac-local preempted by Windows — flag for callers/tests.
                    return {**result, "routed_to_windows": True, "windows_endpoint": win_url}
                # Explicit lmstudio-win: no preemption flag; endpoint was injected above.
                return result
            # Pool unreachable: Mac-local falls through to normal routing (may fail);
            # explicit lmstudio-win falls through to worker's LM_STUDIO_WIN_ENDPOINTS.

        # Coder jobs move to a cloud account only after a live probe finds the local coders
        # down. original_spec: retrieved memory is not sent to a cloud service this way.
        if self._may_use_cloud_coder(original_spec, backend) and not await self._local_coder_up(backend):
            _log.warning("job %s: local coders are down, using cloud-coder", spec.job_id)
            return await self._dispatch_cloud_coder(original_spec, original_spec)

        # 4. Normal backend routing (resolve_backend already called above)
        if backend == "cloud-coder":
            return await self._dispatch_cloud_coder(original_spec, spec)
        worker_fn = WORKER_REGISTRY.get(backend, WORKER_REGISTRY["echo"])
        if backend_requires_dispatch_model(backend):
            spec = self._prepare_spec_for_inference(spec, backend)
        return await self._guarded_worker(original_spec, spec, backend, worker_fn)

    async def _guarded_worker(self, original: JobSpec, routed: JobSpec, backend: str, worker: Any) -> dict:
        """Enforce policy after routing, rejecting unsupported CLI model/effort/fast overrides.

        CLI defaults remain unattested; even explicit false ``fast`` is rejected
        because these workers do not pass any of these options to the process.
        """
        metadata = routed.metadata or {}
        _refuse_overrides(backend, metadata)
        request = self._dispatch_request(original, backend, metadata)

        def tier() -> Optional[int]:
            from orchestrator import gate

            return gate.load_frugality_tier_by_name().get(request.model)

        async def reported_worker() -> dict:
            reason = metadata.get("escalation_reason")
            with subagent_report(
                state_dir=self._state_dir,
                parent_id=original.parent_orchestrator_id,
                agent_type=original.role or backend,
                model=request.model,
                tier=tier,
                escalation_reason=reason if isinstance(reason, str) else None,
            ) as report:
                result = await worker(routed)
                if isinstance(result, dict) and (
                    not result.get("ok", True) or result.get("status") in {"failed", "error", "cancelled"}
                ):
                    report["outcome"] = "failed"
            return result

        return await self._dispatch_guard.execute(request, reported_worker)

    @staticmethod
    def _dispatch_request(original: JobSpec, backend: str, metadata: dict) -> DispatchRequest:
        """The envelope that policy and the dispatch guard judge."""
        return DispatchRequest(
            scope=str((original.metadata or {}).get("dispatch_scope") or Path(__file__).resolve().parent.parent),
            provider=backend,
            model=str(metadata.get("model") or ("echo" if backend == "echo" else "provider-default")),
            goal=original.intent,
            prompt=original.prompt,
            role=original.role or "",
            constraints=json.dumps(original.constraints, sort_keys=True),
            task_type=original.task_type or "reasoning",
            privacy_critical=bool(metadata.get("privacy_critical", False)),
            effort=metadata.get("effort"),
            fast=metadata.get("fast"),
        )

    async def _dispatch_cloud_coder(self, original: JobSpec, routed: JobSpec) -> dict:
        """Run ``cloud-coder`` with a claim for the job and a second one for each real backend tried."""
        from orchestrator.worker_registry import run_cloud_coder

        _refuse_overrides("cloud-coder", routed.metadata or {})

        async def through(backend: str, model: str | None, effect: Any) -> dict:
            spec = routed
            if model:
                spec = routed.model_copy(update={"metadata": {**(routed.metadata or {}), "model": model}})
            return await self._guarded_worker(original, spec, backend, lambda _spec: effect())

        # The job's own claim: a repeat of the same job is refused whichever account answered first.
        request = self._dispatch_request(original, "cloud-coder", routed.metadata or {})
        return await self._dispatch_guard.execute(request, lambda: run_cloud_coder(routed, through))

    @staticmethod
    def _may_use_cloud_coder(spec: JobSpec, backend: str) -> bool:
        """A coder job bound for a local coder, whose caller named no backend or model."""
        from orchestrator.frugality_router import is_offline_mode

        metadata = spec.metadata or {}
        if spec.backend_hint not in (None, "", "auto") or is_offline_mode():
            return False
        if metadata.get("privacy_critical") or any(
            metadata.get(key) not in (None, "") for key in ("model", "effort", "fast")
        ):
            return False
        if backend != "lmstudio-win" and backend not in _MAC_LOCAL_BACKENDS:
            return False
        return (
            spec.role == "coder"
            or (spec.role == "executor-agent" and spec.specialization in _CODER_SPECIALIZATIONS)
            or spec.task_type == "coding"
        )

    @staticmethod
    async def _local_coder_up(backend: str) -> bool:
        """Probe the local coders now; saved routing state is never consulted.

        The launcher's trigger: the Windows LM Studio and Ollama coders. A Mac-local job also
        counts its own server. Any HTTP answer is "up", and so is a setting that cannot be read,
        so that doubt never sends code to the cloud.
        """
        import httpx

        from utils.model_endpoint_url import (
            parse_model_endpoint_list,
            validate_model_endpoint_url,
        )

        try:
            from perpetua_tools import agent_launcher

            urls = []
            for name in ("WIN_CODER_ENDPOINTS", "LM_STUDIO_WIN_ENDPOINTS"):
                urls += [f"{u}/v1/models" for u in parse_model_endpoint_list(os.environ.get(name, ""))]
            for url, path in (
                (agent_launcher.REMOTE_WINDOWS_LMS_URL, "/v1/models"),
                (agent_launcher.REMOTE_WINDOWS_URL, "/api/tags"),
            ):
                if urlparse(url).hostname:  # no host means no Windows address is configured
                    urls.append(validate_model_endpoint_url(url) + path)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("local coder settings unreadable (%s)", type(exc).__name__)
            return True
        if sys.platform == "win32":
            urls += ["http://localhost:1234/v1/models", "http://localhost:11434/api/tags"]
        if backend == "lmstudio-mac":
            urls.append("http://localhost:1234/v1/models")
        elif backend in _MAC_LOCAL_BACKENDS:
            urls.append("http://localhost:11434/api/tags")

        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            async def answers(url: str) -> bool:
                try:
                    await client.get(url)
                except httpx.HTTPError:
                    return False
                return True

            return any(await asyncio.gather(*(answers(u) for u in dict.fromkeys(urls))))

    @staticmethod
    def _try_skill_envelope(spec: "JobSpec"):
        """Return a SkillEnvelope if this task maps to a known openclaw-skills ID, else None.

        Routing invariant (fail-closed): if ``task_type`` IS mapped to a skill,
        any resolver failure raises ``RuntimeError`` — it never silently degrades
        to a lower-priority backend.  This prevents a misconfigured or missing
        openclaw-skills tree from routing privileged tasks to the wrong model.
        """
        from orchestrator.openclaw_skill_resolver import (
            RecursionBudgetExceeded,
            SkillResolutionError,
            resolve_skill,
        )

        _SKILL_MAP = {
            "new_agent": "openclaw-new-agent",
            "add_channel": "openclaw-add-channel",
            "add_cron": "openclaw-add-cron",
            "dream_setup": "openclaw-dream-setup",
            "add_script": "openclaw-add-script",
            "add_secret": "openclaw-add-secret",
            "status": "openclaw-status",
            "restart": "openclaw-restart",
            "stow": "openclaw-stow",
        }
        task_type = getattr(spec, "task_type", None) or ""
        skill_id = _SKILL_MAP.get(task_type)
        if not skill_id:
            return None
        try:
            args = getattr(spec, "metadata", {}) or {}
            return resolve_skill(skill_id, args, agent_id=spec.job_id)
        except RecursionBudgetExceeded:
            # Fail-closed: recursion budget is a hard safety guard, not a routing
            # hint. Re-raise so _run_worker marks the job FAILED rather than
            # silently falling through to a lower-priority dispatch path.
            raise
        except SkillResolutionError as exc:
            # task_type IS mapped → the skill MUST resolve or the job FAILS.
            # Never silently degrade to a lower-priority backend when the caller
            # explicitly requested a skill-routed task_type.
            raise RuntimeError(
                f"Skill routing failed for task_type={task_type!r} "
                f"(skill_id={skill_id!r}): {exc}"
            ) from exc
        # Do NOT catch generic Exception here — unmapped bugs should propagate
        # and be caught by _run_worker, not swallowed inside the skill gate.

    @staticmethod
    async def _get_reachable_windows_coder() -> "str | None":
        """Return the first reachable Windows coder URL from WIN_CODER_ENDPOINTS, or None.

        Uses an async httpx probe so slow/offline endpoints never block the event
        loop.  Each endpoint is tried in order with a short timeout (2.5 s).
        Returns None silently when the pool is empty or all endpoints are offline.
        """
        import os
        import httpx

        from utils.model_endpoint_url import (
            ModelEndpointPolicyError,
            parse_model_endpoint_list,
            redact_endpoint_for_log,
        )

        raw = os.environ.get("WIN_CODER_ENDPOINTS", "")
        try:
            pool = parse_model_endpoint_list(raw)
        except ModelEndpointPolicyError as exc:
            log = __import__("logging").getLogger(__name__)
            log.error("windows_coder_pool: invalid WIN_CODER_ENDPOINTS — %s", exc)
            return None
        from orchestrator.connectivity import offline_blocks_url

        pool = [url for url in pool if not offline_blocks_url(url)]
        if not pool:
            return None

        log = __import__("logging").getLogger(__name__)
        async with httpx.AsyncClient(timeout=2.5) as client:
            for url in pool:
                try:
                    r = await client.get(f"{url}/v1/models")
                    if r.status_code < 400:
                        log.info(
                            "windows_coder_pool: %s is reachable",
                            redact_endpoint_for_log(url),
                        )
                        return url
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "windows_coder_pool: probe failed for %s — %s",
                        redact_endpoint_for_log(url),
                        exc,
                    )
        log.warning(
            "windows_coder_pool: no reachable Windows coder in pool (%d endpoints)",
            len(pool),
        )
        return None

    def _append_event(self, job_id: str, event: dict) -> None:
        """Implement append event."""
        _append_event(self._jobs_file, job_id, event)

    def _append_lifecycle_event(
        self,
        job_spec: JobSpec,
        lifecycle_status: JobStatus,
        **fields: Any,
    ) -> None:
        """Append one monitorable lifecycle event with supervisor-owned state."""
        self._append_event(
            job_spec.job_id,
            {
                **fields,
                "status": lifecycle_status,
                "lineage_trust": job_spec.lineage_trust,
            },
        )

    @staticmethod
    def _prepare_spec_for_inference(
        spec: JobSpec,
        backend: str,
        *,
        affinity_platform: str | None = None,
    ) -> JobSpec:
        """Resolve explicit model id, run affinity gate, inject metadata.model when missing.

        lmstudio-mac must never rely on LM Studio's "loaded model" fallback (anti-mirror).
        """
        if not backend_requires_dispatch_model(backend):
            return spec

        from utils.dispatch_models import ensure_metadata_model, resolve_dispatch_model

        plat = affinity_platform or OrchestrationSupervisor._backend_to_platform(backend)
        win_target = plat if plat == "win" else None
        meta = ensure_metadata_model(
            backend,
            spec.metadata or {},
            role=spec.role,
            specialization=spec.specialization,
            target_platform=win_target,
        )
        model_id = resolve_dispatch_model(
            backend,
            meta,
            role=spec.role,
            specialization=spec.specialization,
            target_platform=win_target,
        )
        check_affinity(model_id, plat)
        if meta != (spec.metadata or {}):
            return spec.model_copy(update={"metadata": meta})
        return spec

    @staticmethod
    def _backend_to_platform(backend_hint: str) -> str:
        """Implement backend to platform."""
        h = backend_hint.lower()
        if "win" in h:
            return "win"
        return "mac"  # ollama, lmstudio-mac, codex (runs on Mac), gemini (cloud)
