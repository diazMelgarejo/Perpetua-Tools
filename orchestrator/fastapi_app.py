"""Perpetua-Tools orchestrator FastAPI application.

Exposes the control-plane HTTP surface: health, runtime, agents, model routing,
orchestration, gossip, autoresearch and the V1 supervisor job endpoints.
"""

from __future__ import annotations

import asyncio
import collections
import concurrent.futures as _cf
import json
import logging
import re as _re
import os
import platform
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, ValidationError, field_validator

from src.observability.runtime import initialize_observability, shutdown_observability
from orchestrator.contracts import SubagentCall
from orchestrator.control_plane_auth import (
    authenticated_control_plane_lane,
    ensure_control_plane_token,
    redact_runtime_payload,
)
from orchestrator.control_plane_asgi import ControlPlaneAuthMiddleware
from perpetua_tools import local_model_gate

from orchestrator import autoresearch_bridge
from orchestrator import __version__ as _ORCHESTRATOR_VERSION
from orchestrator.agent_tracker import AgentTracker
from orchestrator.connectivity import backend_health_map, check_lm_studio, offline_blocks_url
from utils.endpoint_policy_core import build_transport_url
from utils.model_endpoint_url import ModelEndpointPolicyError, validate_model_endpoint_url
from orchestrator.control_plane import (
    bootstrap_runtime,
    load_runtime_payload,
    resolve_routing_state,
)
from orchestrator.cost_guard import (
    BudgetExceededError,
    CostGuard,
    SubagentCallConflictError,
    TokenCliffExceededError,
    UnknownReservationError,
)
from orchestrator.ecc_tools_sync import ecc_sync_enabled, get_sync_status, sync_ecc_tools
from orchestrator.frugality_router import is_offline_mode
from orchestrator.model_registry import ModelRegistry
from orchestrator.policy_stacks import (
    candidate_dispatch_allowed,
    load_policy as load_free_first_policy,
)
from orchestrator.model_transport import (
    ProviderConfigError,
    ProviderTransportError,
    ProviderTransportRegistry,
)
from orchestrator.orama_bridge import (
    CONTROL_PLANE_DEPTH_HEADER,
    MAX_CONTROL_PLANE_DEPTH,
    call_oramasys_mcp_or_bridge,
    resolve_oramasys_timeout,
)
from orchestrator.tiered_pipeline import (
    PipelineApproval,
    PipelineApprovalError,
    PipelineConfigError,
    PipelineDisabledError,
    PipelineExecutionError,
    PipelinePolicyError,
    TieredPipelineRunner,
    load_pipeline_approval,
    register_pipeline_approval,
    tiered_pipeline_enabled,
    TRACE_ID_MAX_LENGTH,
    TRACE_ID_MIN_LENGTH,
    TRACE_ID_PATTERN,
)
from orchestrator.coordination.topology_hygiene import sanitize_gossip_tail_events
from orchestrator.gossip_bus import GossipBus
from orchestrator.tier5_budget import (
    BudgetConflictError,
    BudgetInsufficientError,
    BudgetUnavailableError,
    Tier5BudgetLedger,
)
from orchestrator.tier5_execution import (
    HMAC_KEY_ENV,
    Tier5ConfigurationError,
    Tier5ExecutionService,
)

_startup_log = logging.getLogger("orchestrator.fastapi_app")
# trace_id becomes a filename component (see tiered_pipeline.py's
# register_pipeline_approval/load_pipeline_approval). Restricting it to
# alphanumeric plus hyphen/underscore rejects path separators and "." (so
# "..") outright, before it ever reaches the filesystem layer -- the second,
# independent containment check there is defense-in-depth, not the only gate.
_TRACE_ID_PATTERN = r"^%s$" % TRACE_ID_PATTERN
_GLM_ORCHESTRATOR_MODEL = "glm-5.3-flash:cloud"
_AUTORESEARCH_TASK_TYPES = {"autoresearch", "autoresearch-coder", "ml-experiment"}
_LOCAL_RUNTIME_BACKENDS = {"ollama", "lm-studio", "mlx"}
def _resolve_health_lm_studio_candidates() -> list[str]:
    """Windows deployments must probe LM_STUDIO_WIN_ENDPOINTS, not the
    Mac-only LM_STUDIO_MAC_ENDPOINT -- otherwise /health silently reports
    status for the wrong backend when the two differ (CodeRabbit finding,
    PT PR #380). Mirrors the existing platform-detection convention
    (alphaclaw_tls_proxy.py's ``platform.system() == "Windows"``) and the
    existing loud-failure convention for an unset Windows endpoint
    (worker_registry.py's LM_STUDIO_WIN_ENDPOINTS resolution).

    Returns every configured candidate, not just the first: worker_registry.py's
    own dispatch path (_lmstudio_win_worker) already fails over to a later
    healthy candidate when the first is down, so /health reporting status for
    only the first configured host -- while a later one is actually healthy --
    would make a load balancer remove a healthy instance (CodeRabbit finding).
    The health route probes each candidate in order and reports the first
    that responds; this only widens what /health *checks*, it still never
    performs the dispatcher's own endpoint selection.
    """
    if platform.system() == "Windows":
        raw = os.getenv("LM_STUDIO_WIN_ENDPOINTS", "").strip()
        if not raw:
            raise RuntimeError(
                "LM_STUDIO_WIN_ENDPOINTS is not set on a Windows deployment. "
                "Set it to the Windows LM Studio URL, e.g. http://127.0.1.1:1234"
            )
        return [c.strip() for c in raw.split(",") if c.strip()]
    return [os.getenv("LM_STUDIO_MAC_ENDPOINT", "http://localhost:1234")]


HEALTH_OLLAMA_HOST: str = os.getenv("OLLAMA_MAC_ENDPOINT", "http://localhost:11434")
HEALTH_MLX_HOST: str = "http://localhost:8081"


def health_lm_studio_candidates() -> list[str]:
    """Resolve LM Studio probe URLs at call time (not import time).

    Windows co-install shims must import ``fastapi_app`` even when
    ``LM_STUDIO_WIN_ENDPOINTS`` is unset; ``/health`` surfaces that gap.
    """
    return _resolve_health_lm_studio_candidates()

# GC guard for fire-and-forget startup tasks (D_GCG-1 from RAG backport 2026-05-22).
# asyncio.create_task() only holds a *weak* reference; without a strong reference
# in this set the task can be collected before it completes.  Each task discards
# itself via done-callback so the set stays bounded.
_bg_startup_tasks: set[asyncio.Task] = set()

# Shared gossip bus singleton — initialized once in lifespan, reused by endpoints.
_gossip_bus: GossipBus | None = None


def _init_gossip_db() -> None:
    """Initialize the shared gossip bus SQLite schema (idempotent).

    This function runs inside an executor worker thread during FastAPI
    lifespan startup. Worker threads do not have a default event loop on
    modern Python, so asyncio.get_event_loop().run_until_complete() would
    raise RuntimeError. asyncio.run() creates and closes the loop in this
    worker thread deterministically.
    """
    global _gossip_bus
    try:
        _gossip_bus = GossipBus()
        asyncio.run(_gossip_bus.init_db())
        _startup_log.info("GossipBus initialized: %s", _gossip_bus.db_path)
    except Exception as exc:  # noqa: BLE001
        _startup_log.warning("GossipBus init failed (non-fatal): %s", exc)


from orchestrator.mesh_auth import require_gossip_auth as _require_gossip_auth

def _run_ecc_sync_bg() -> None:
    """Blocking ECC sync run in a worker thread so startup stays responsive."""
    try:
        ecc_result = sync_ecc_tools(force=False)
        _startup_log.info(
            "ECC Tools sync: %s - %s",
            ecc_result.get("status"),
            ecc_result.get("message", ""),
        )
    except Exception as exc:  # noqa: BLE001
        _startup_log.warning("ECC Tools sync failed (non-fatal): %s", exc)


async def _resolve_routing_bg() -> None:
    """Resolve routing state in background — non-blocking startup."""
    try:
        routing = await resolve_routing_state()
        _startup_log.info(
            "Routing: manager=%s coder=%s (%s) distributed=%s",
            routing["manager_endpoint"],
            routing["coder_endpoint"],
            routing.get("coder_backend", "?"),
            routing["distributed"],
        )
    except Exception as exc:  # noqa: BLE001
        _startup_log.warning("Backend detection failed (non-fatal): %s", exc)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """App lifespan: initialize observability and the control-plane token, kick off background startup work, then shut observability down on exit."""
    observability_state = initialize_observability()
    if observability_state.enabled:
        _startup_log.info("OTel runtime initialized")
    elif observability_state.reason not in {"endpoint_absent", "dependency_absent"}:
        _startup_log.warning("OTel runtime disabled: %s", observability_state.reason)

    token = ensure_control_plane_token()
    if token:
        _startup_log.info(
            "Control-plane bearer auth active; token persisted to .state/control_plane_token"
        )
    # GossipBus init runs in executor so it never blocks port binding.
    asyncio.get_event_loop().run_in_executor(None, _init_gossip_db)
    # ECC updates can rewrite tracked harness files. They are an explicit
    # operator action, not an application-startup side effect.
    if ecc_sync_enabled():
        asyncio.get_event_loop().run_in_executor(None, _run_ecc_sync_bg)
    # Hold a strong reference so GC cannot collect the task before it runs (D_GCG-1).
    _routing_task = asyncio.create_task(_resolve_routing_bg(), name="routing-bg")
    _bg_startup_tasks.add(_routing_task)
    _routing_task.add_done_callback(_bg_startup_tasks.discard)
    try:
        yield
    finally:
        shutdown_observability(timeout_ms=2000)


app = FastAPI(
    title="Perpetua-Tools Orchestrator",
    version=_ORCHESTRATOR_VERSION,
    description=(
        "Top-level idempotent multi-agent orchestrator. "
        "Repo #1 complements orama-system with routing, runtime "
        "reconciliation, and control-plane state."
    ),
    lifespan=_lifespan,
)

# ``add_middleware`` inserts at the outside of the current stack.  Register
# auth first so CORS remains outermost and rejected browser requests retain
# the policy headers needed by a legitimate frontend.
app.add_middleware(ControlPlaneAuthMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:8002",  # portal
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


tracker = AgentTracker()
registry = ModelRegistry()
cost_guard = CostGuard()
_ORAMASYS_TASK_TYPES = {"deep_reasoning", "code_analysis"}

# ── User-input queue ──────────────────────────────────────────────────────────
# Shared in-process queue; agents poll GET /user-input/next to consume tasks.
# Portal or CLI can push via POST /user-input.
_USER_INPUT_QUEUE: collections.deque[Dict[str, Any]] = collections.deque(maxlen=50)


class OrchestrateRequest(BaseModel):
    """Request body for ``POST /orchestrate``."""
    task: str
    task_type: str = "default"
    preferred_device: Optional[str] = None
    estimated_cost: float = 0.0
    parent_agent_id: Optional[str] = None
    force: bool = False
    # Caller-supplied input token count for the 199k billing-cliff check
    # (05-ORAMASYS-UNIFIED-ACTION-PLAN-2026-08-18.md Phase 4). Advisory only
    # -- the endpoint floors this against a server-side chars/4 estimate of
    # `task`, so a caller cannot bypass the gate by under-reporting. `ge=0`
    # rejects a negative value at the request boundary (422) instead of
    # letting check_token_cliff()'s ValueError escape as an unhandled 500.
    input_tokens: Optional[int] = Field(default=None, ge=0)


class TieredPipelineRequest(BaseModel):
    """Explicit request body for an authenticated, paid pipeline execution.

    Carries only a reference (``trace_id``) to a previously-registered
    approval artifact, never inline approval fields. A single endpoint that
    accepted either an artifact reference OR inline approval data would let a
    caller pick whichever is easier to satisfy, silently downgrading the
    approval boundary to its weakest supported form -- so this is the only
    shape accepted.
    """

    prompt: str = Field(min_length=1, max_length=32768)
    trace_id: str = Field(
        min_length=TRACE_ID_MIN_LENGTH, max_length=TRACE_ID_MAX_LENGTH, pattern=_TRACE_ID_PATTERN
    )
    privacy_critical: bool = False
    override_confirmed: bool = False
    override_reason: Optional[str] = None

    @field_validator("prompt")
    @classmethod
    def _validate_prompt(cls, v: str) -> str:
        """Reject an empty or whitespace-only prompt; return it unchanged otherwise."""
        if not v or not v.strip():
            raise ValueError("prompt cannot be empty or whitespace only")
        return v


class PipelineApprovalRequest(BaseModel):
    """Registers one approval artifact -- a distinct, prior step from execution.

    Deliberately the only place inline approval fields are accepted. Once
    registered, execution (POST /pipelines/{recipe_name}/run) can only
    reference the artifact by trace_id -- never re-supply or override its
    fields inline.
    """

    trace_id: str = Field(
        min_length=TRACE_ID_MIN_LENGTH, max_length=TRACE_ID_MAX_LENGTH, pattern=_TRACE_ID_PATTERN
    )
    approved_by: str = Field(min_length=1, max_length=256)
    purpose: str = Field(min_length=1, max_length=1024)
    recipe: str = Field(min_length=1, max_length=128)
    route_tier: int
    max_tokens: int = Field(gt=0)
    max_cost_usd: float = Field(gt=0)
    expires_at: str
    scope: List[str] = Field(min_length=1)


class ConflictResponse(BaseModel):
    """Response model for ``GET /agents/conflicts``."""
    conflict: bool
    message: str
    existing_agents: List[Dict[str, Any]]


def get_tiered_pipeline_runner() -> TieredPipelineRunner:
    """Construct the policy-only runner; no provider credentials are read here."""
    return TieredPipelineRunner()


def get_provider_transport() -> ProviderTransportRegistry:
    """Construct the PT-owned native transport at the execution boundary."""
    return ProviderTransportRegistry()


DEFAULT_TIER5_LEDGER_PATH = Path(__file__).resolve().parent.parent / ".state" / "tier5_budget.db"
DEFAULT_TIER5_DAILY_LIMIT_MICROUSD = 10_000_000


def get_tier5_budget_ledger() -> Tier5BudgetLedger:
    """Build the Tier-5 budget ledger from environment config; raise HTTP 500 when the daily limit is not a positive integer."""
    ledger_path = os.getenv("PT_TIER5_LEDGER_PATH", str(DEFAULT_TIER5_LEDGER_PATH))
    try:
        raw_limit = os.getenv("PT_TIER5_DAILY_LIMIT_MICROUSD", str(DEFAULT_TIER5_DAILY_LIMIT_MICROUSD))
        daily_limit = int(raw_limit)
        if daily_limit <= 0:
            raise ValueError("daily limit must be positive")
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=500,
            detail="Invalid PT_TIER5_DAILY_LIMIT_MICROUSD configuration",
        ) from exc
    return Tier5BudgetLedger(ledger_path, daily_limit_microusd=daily_limit)


def get_tier5_execution_service(
    ledger: Tier5BudgetLedger = Depends(get_tier5_budget_ledger),
    runner: TieredPipelineRunner = Depends(get_tiered_pipeline_runner),
) -> Tier5ExecutionService:
    """Build the Tier-5 execution service from the injected ledger and runner plus the optional HMAC key from the environment."""
    hmac_key = os.getenv(HMAC_KEY_ENV)
    return Tier5ExecutionService(ledger=ledger, runner=runner, hmac_key=hmac_key)


def _runtime_summary() -> dict[str, Any]:
    """Summarize runtime state as availability, gateway readiness and distributed routing flags (all False when no runtime payload exists)."""
    runtime_state = load_runtime_payload()
    if runtime_state is None:
        return {"available": False, "gateway_ready": False, "distributed": False}
    return {
        "available": True,
        "gateway_ready": bool(runtime_state.get("gateway", {}).get("gateway_ready")),
        "distributed": bool(runtime_state.get("routing", {}).get("distributed")),
    }


def _candidate_base_url(host: str, port: int) -> str:
    """Build a candidate's base URL from host and port, falling back to plain host:port joining when the policy builder rejects it."""
    # Route through the shared endpoint_policy_core boundary so a malformed
    # host string (bad port syntax/range) can never raise a bare ValueError
    # here — parse_transport_identity/build_transport_url swallow ValueError
    # internally and fall back to the plain host:port reconstruction below.
    built = build_transport_url(host, port)
    if built is not None:
        return built
    return f"{host.rstrip('/')}:{port}"


def _normalize_model_name(value: str) -> str:
    """Lowercase, trim and map underscores to dashes so model names compare loosely."""
    return value.strip().lower().replace("_", "-")


def _model_matches(available: str, expected: str) -> bool:
    """Return True when two model names are equal, prefixes of one another, or substrings of one another after normalization."""
    lhs = _normalize_model_name(available)
    rhs = _normalize_model_name(expected)
    return lhs == rhs or lhs.startswith(rhs) or rhs.startswith(lhs) or rhs in lhs or lhs in rhs


def _is_local_candidate(model: Any) -> bool:
    """Return True for a non-cloud candidate served by a local runtime backend."""
    return getattr(model, "backend", "") in _LOCAL_RUNTIME_BACKENDS and getattr(model, "device", "") != "cloud"


async def _probe_openai_compatible(
    base_url: str,
    expected_model: str,
    *,
    timeout: float,
    token: str = "",
) -> tuple[bool, str]:
    """Query an OpenAI-compatible ``/v1/models`` listing; return ``(ready, detail)``, ready when the model is listed or nothing is listed to compare against."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(f"{base_url}/v1/models", headers=headers)
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}"
        payload = resp.json()
        models = payload.get("data", []) if isinstance(payload, dict) else []
        ids = [
            item.get("id") or item.get("name") or ""
            for item in models
            if isinstance(item, dict)
        ]
        if ids and any(_model_matches(model_id, expected_model) for model_id in ids):
            return True, "model-available"
        if ids:
            return False, f"model-not-loaded:{expected_model}"
        return True, "reachable"


async def _probe_ollama_model(
    base_url: str,
    expected_model: str,
    *,
    timeout: float,
) -> tuple[bool, str]:
    """Query Ollama ``/api/tags``; return ``(ready, detail)``, ready when the model is listed or nothing is listed to compare against."""
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(f"{base_url}/api/tags")
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}"
        payload = resp.json()
        models = payload.get("models", []) if isinstance(payload, dict) else []
        names = [
            item.get("name") or item.get("model") or ""
            for item in models
            if isinstance(item, dict)
        ]
        if names and any(_model_matches(name, expected_model) for name in names):
            return True, "model-available"
        if names:
            return False, f"model-not-loaded:{expected_model}"
        return True, "reachable"


async def _probe_glm_cloud_candidate(model: Any) -> tuple[bool, str]:
    """Send a one-token generate request to the GLM cloud candidate; return ``(ready, detail)`` with rate-limit and error responses reported as not ready."""
    timeout = float(os.getenv("GLM_PROBE_TIMEOUT", "8"))
    base_url = _candidate_base_url(model.host, model.port)
    payload = {
        "model": model.name,
        "prompt": "ping",
        "stream": False,
        "options": {"num_predict": 1},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with local_model_gate.local_slot_async("ollama", model.name, base_url):
            resp = await client.post(f"{base_url}/api/generate", json=payload)
        if resp.status_code == 429:
            return False, "rate-limited"
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}"
        data = resp.json()
        if isinstance(data, dict) and data.get("error"):
            return False, str(data["error"])
        if isinstance(data, dict) and (data.get("response") is not None or data.get("done") is not None):
            return True, "glm-ready"
        return False, "empty-response"


def _load_policy_snapshot() -> tuple[dict[str, Any] | None, str]:
    """Load ONE validated free-first policy snapshot for this request.

    Returns ``(policy, "")`` on success or ``(None, reason)`` when the
    snapshot cannot be obtained. The caller must fail secure on ``None``:
    unavailable security configuration must not become permission, so the
    handler refuses policy-dependent dispatch instead of disabling the gate.
    """
    try:
        policy = load_free_first_policy()
    except (OSError, ValueError) as exc:
        logging.error("free-first policy unavailable (%s); refusing dispatch", exc)
        return None, f"{type(exc).__name__}: {exc}"
    if not isinstance(policy, dict):
        logging.error("free-first policy is not a JSON object; refusing dispatch")
        return None, "policy document is not a JSON object"
    return policy, ""


def _dispatch_allowed_by_qualification(policy: dict[str, Any] | None, candidate: Any) -> bool:
    """Consult the free-first qualification gate for a production candidate.

    Catalog membership is not permission to call the model. A candidate the
    catalog knows about must pass ``candidate_dispatch_allowed`` and must not
    be marked ``online: false`` in the catalog before the production path may
    resolve it or fall back to it. Candidates absent from the catalog are not
    free-first chain members and stay under the registry's own trust rules,
    so local-model behavior is unchanged.

    ``policy=None`` is a legacy direct-caller contract (no catalog configured);
    the /orchestrate handler never reaches this helper without a validated
    snapshot -- it fails secure with 503 first.
    """
    if not policy:
        return True
    # NOTE: the registry ModelTarget.online flag is a live-derived reachability
    # signal, not a qualification verdict -- reachability stays the probe's
    # job (and the probe-failure fallback exists for it). Only the catalog
    # row's explicit online flag is a dispatch kill switch here.
    name = getattr(candidate, "name", None)
    rows = policy.get("ordered_candidates") or []
    row = next(
        (r for r in rows if isinstance(r, dict) and r.get("model_id") == name),
        None,
    )
    if row is None:
        return True
    if row.get("online") is False:
        return False
    return candidate_dispatch_allowed(policy, row, {})


async def _candidate_availability(model: Any) -> tuple[bool, str]:
    """Probe one candidate by backend type; return ``(ready, detail)``. Non-local backends are not probed and count as ready, and probe errors count as not ready."""
    backend = getattr(model, "backend", "")
    name = getattr(model, "name", "")
    if backend not in _LOCAL_RUNTIME_BACKENDS:
        return True, "not-probed"

    try:
        base_url = _candidate_base_url(model.host, model.port)
        timeout = float(os.getenv("MODEL_PROBE_TIMEOUT", "3"))
        # The GLM candidate is a cloud model behind a local Ollama: the host check alone would pass it.
        if offline_blocks_url(base_url) or (name == _GLM_ORCHESTRATOR_MODEL and is_offline_mode()):
            return False, "offline mode: probe not sent (ORAMASYS_OFFLINE=1)"
        if name == _GLM_ORCHESTRATOR_MODEL:
            return await _probe_glm_cloud_candidate(model)
        if backend == "ollama":
            return await _probe_ollama_model(base_url, name, timeout=timeout)
        if backend in {"lm-studio", "mlx"}:
            return await _probe_openai_compatible(
                base_url,
                name,
                timeout=timeout,
                token=os.getenv("LM_STUDIO_API_TOKEN", ""),
            )
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    return True, "unhandled-backend"


async def _resolve_candidates(
    candidates: List[Any],
    task_type: str,
    policy: dict[str, Any] | None = None,
) -> tuple[list[Any], dict[str, dict[str, Any]]]:
    """Return dispatchable candidates in registry order and their probe results.

    A candidate is dispatchable only when the free-first qualification gate
    allows it (catalog membership is not permission) and its availability
    probe passes. Autoresearch requires reachable local candidates; other
    tasks retain the configured chain of *dispatchable* candidates when every
    probe fails -- gate-blocked candidates are never executable fallbacks.
    """
    resolved: list[Any] = []
    availability: dict[str, dict[str, Any]] = {}
    allowed: dict[str, bool] = {}

    for candidate in candidates:
        key = f"{getattr(candidate, 'name', 'unknown')}@{getattr(candidate, 'device', 'unknown')}"
        allowed[key] = _dispatch_allowed_by_qualification(policy, candidate)
        if not allowed[key]:
            # Gate-denied: record the blocked entry and skip the probe
            # entirely -- a denied candidate must not touch its backend
            # (a denied Ollama-backed GLM cloud candidate would otherwise
            # reach the one-shot cloud probe).
            availability[key] = {
                "ready": False,
                "detail": "qualification-gate-blocked",
                "backend": getattr(candidate, "backend", ""),
                "device": getattr(candidate, "device", ""),
                "dispatch_allowed": False,
            }
            continue
        ready, detail = await _candidate_availability(candidate)
        availability[key] = {
            "ready": ready,
            "detail": detail,
            "backend": getattr(candidate, "backend", ""),
            "device": getattr(candidate, "device", ""),
            "dispatch_allowed": True,
        }
        if ready:
            resolved.append(candidate)

    def _fallback() -> list[Any]:
        """Return the candidates the qualification gate allows, used when probing resolved none."""
        # Probe-failure fallback retains only candidates the qualification
        # gate allows: a blocked catalog entry can never become an executable
        # fallback just because the probe path would have kept the chain.
        return [c for c in candidates if allowed.get(
            f"{getattr(c, 'name', 'unknown')}@{getattr(c, 'device', 'unknown')}")]

    if task_type in _AUTORESEARCH_TASK_TYPES:
        local_ready = [candidate for candidate in resolved if _is_local_candidate(candidate)]
        if not local_ready:
            return [], availability
        return local_ready, availability

    if task_type in _ORAMASYS_TASK_TYPES:
        return resolved or _fallback(), availability

    return resolved or _fallback(), availability


@app.get("/ecc/status", tags=["ecc"])
def ecc_status() -> Dict[str, Any]:
    """Report the current ECC tooling sync status."""
    return get_sync_status()


@app.post("/ecc/sync", tags=["ecc"])
def ecc_sync(force: bool = Query(False)) -> Dict[str, Any]:
    """Run an ECC tooling sync (``force`` runs it even when ECC sync is disabled by configuration); failures are returned as an error payload rather than raised."""
    try:
        return sync_ecc_tools(force=force)
    except Exception as exc:  # noqa: BLE001
        _startup_log.exception("ECC sync endpoint error")
        return {"status": "error", "message": str(exc)}


class UserInputRequest(BaseModel):
    """Request body for ``POST /user-input``: a message and its source (portal or cli)."""
    message: str = Field(..., min_length=1, max_length=4000)
    source: str = "portal"  # "portal" | "cli"


@app.post("/user-input", tags=["user-input"])
def post_user_input(req: UserInputRequest) -> Dict[str, Any]:
    """Queue a task message from the portal or CLI for researchers to pick up."""
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message is required")
    entry = {"message": message, "source": req.source, "ts": time.time()}
    _USER_INPUT_QUEUE.appendleft(entry)
    return {"status": "queued", "queue_depth": len(_USER_INPUT_QUEUE), "entry": entry}


@app.get("/user-input/next", tags=["user-input"])
def get_user_input_next() -> Dict[str, Any]:
    """Return and remove the next queued user message.

    Empty queue: ``{"message": null}`` only (no ``source`` / ``ts`` keys).
    When a message is available, returns the enqueued ``message`` and, when
    present on the queued entry, ``source`` and ``ts`` (via ``dict.get``).

    Implementation uses two complementary guards (additive, not either/or):
    - ``if not _USER_INPUT_QUEUE`` — fast path for idle queue; preserves the
      historical empty response shape used by portal researchers and CLI pollers.
    - ``try`` / ``except IndexError`` on ``pop()`` — covers concurrent
      ``GET /user-input/next`` callers that race between the emptiness check
      and the pop; treated as empty, not a server error.

    Returns:
        dict: ``{"message": None}`` if no entry is available (empty queue or
        concurrent race); otherwise
        ``{"message": str, "source": str | None, "ts": int | float | None}``.
    """
    if not _USER_INPUT_QUEUE:
        return {"message": None}
    try:
        entry = _USER_INPUT_QUEUE.pop()
    except IndexError:
        # Another poller drained the queue after our check — same contract as empty.
        return {"message": None}
    return {
        "message": entry["message"],
        "source": entry.get("source"),
        "ts": entry.get("ts"),
    }


@app.get("/user-input/status", tags=["user-input"])
def get_user_input_status() -> Dict[str, Any]:
    """Return queue depth and all pending messages (without consuming them)."""
    return {
        "queue_depth": len(_USER_INPUT_QUEUE),
        "pending": list(_USER_INPUT_QUEUE),
    }


# LM Studio candidate probes for /health. Module-level and bounded (no ``with``
# block, so an abandoned slow probe cannot block the request). The deadline is
# kept below connectivity's fan-out deadline so both stages fit in the Portal's
# 3 s timeout.
_HEALTH_LM_POOL = _cf.ThreadPoolExecutor(max_workers=6, thread_name_prefix="health-lms")
_HEALTH_LM_DEADLINE_S = 1.0


@app.get("/health", tags=["system"])
def health() -> Dict[str, Any]:
    """Report orchestrator status, version, runtime summary and a concurrent probe of every backend, bounded by a short deadline so slow backends cannot stall the response."""
    def _validated(raw: str, default: str) -> str:
        """Return the endpoint URL (falling back to ``default`` when empty) after policy validation; an invalid URL becomes HTTP 400."""
        candidate = (raw or default).strip()
        try:
            return validate_model_endpoint_url(candidate)
        except ModelEndpointPolicyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _select_healthy_lm_studio_host() -> str:
        """Probe every configured candidate in order, same failover
        semantics as worker_registry.py's _lmstudio_win_worker: return the
        first that responds, so a down first candidate doesn't make /health
        report the backend as unhealthy while a later candidate is actually
        up. Falls back to the last-probed candidate's host when none
        respond, so backend_health_map's own probe below still reports a
        real (if failing) endpoint rather than a silently wrong one.
        """
        try:
            candidates = health_lm_studio_candidates()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        validated = [
            _validated(c, "http://localhost:1234") for c in candidates
        ]
        last = validated[-1]
        # Probe all candidates concurrently, then pick "first healthy in
        # order" so failover semantics are unchanged. check_lm_studio is
        # resolved here (module global) so tests can monkeypatch it.
        probe = check_lm_studio
        futs = [_HEALTH_LM_POOL.submit(probe, c) for c in validated]
        deadline = time.monotonic() + _HEALTH_LM_DEADLINE_S
        try:
            for candidate, fut in zip(validated, futs):
                try:
                    result = fut.result(timeout=max(0.0, deadline - time.monotonic()))
                except Exception:  # noqa: BLE001 -- timeout or probe error == unhealthy
                    continue
                if result.get("ok"):
                    return candidate
            return last
        finally:
            for pending in futs:
                pending.cancel()

    safe_ollama = _validated(HEALTH_OLLAMA_HOST, "http://localhost:11434")
    safe_lm = _select_healthy_lm_studio_host()
    safe_mlx = _validated(HEALTH_MLX_HOST, "http://localhost:8081")
    return {
        "status": "ok",
        "version": _ORCHESTRATOR_VERSION,
        "runtime": _runtime_summary(),
        "backends": backend_health_map(
            ollama_host=safe_ollama,
            lm_studio_host=safe_lm,
            mlx_host=safe_mlx,
        ),
    }


class _GossipEmitRequest(BaseModel):
    """Request body for ``POST /gossip/emit``: event type, payload and optional event UUID."""
    event_type: str
    payload: Dict[str, Any]
    uuid: Optional[str] = None


@app.post("/gossip/emit", tags=["gossip"])
async def gossip_emit(req: _GossipEmitRequest, request: Request):
    """Accept a gossip event from a LAN peer and persist it locally."""
    _require_gossip_auth(request)
    bus = _gossip_bus if _gossip_bus is not None else GossipBus()
    event_uuid = await bus.emit(req.event_type, req.payload, event_uuid=req.uuid)
    return {"ok": True, "uuid": event_uuid}


@app.get("/gossip/tail", tags=["gossip"])
async def gossip_tail(
    request: Request,
    limit: int = Query(20, ge=1, le=1000),
    event_type: Optional[str] = Query(None),
):
    """Return newest local gossip events for LAN peer replication.

    ``/gossip/tail`` is not a defined export boundary. Rows are still
    scrubbed with topology hygiene; unclassified payloads are withheld.
    """
    _require_gossip_auth(request)
    bus = _gossip_bus if _gossip_bus is not None else GossipBus()
    events = sanitize_gossip_tail_events(
        await bus.tail(limit=limit, event_type=event_type)
    )
    # Keep the legacy response field while retaining configured peer URLs locally.
    return {"events": events, "peers": []}


@app.get("/budget", tags=["cost"])
def budget() -> Dict[str, Any]:
    """Return the current cost-guard budget snapshot."""
    return cost_guard.snapshot()


@app.get("/runtime", tags=["runtime"])
def runtime_state() -> Dict[str, Any]:
    """Return the redacted runtime payload, or an unavailable marker when none exists."""
    payload = load_runtime_payload()
    if payload is None:
        return {"available": False, "runtime": None}
    return {"available": True, "runtime": redact_runtime_payload(payload)}


@app.post("/runtime/bootstrap", tags=["runtime"])
async def runtime_bootstrap(
    force_gateway: bool = Query(False),
    autoresearch: bool = Query(True),
    run_tag: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """Run the non-interactive runtime bootstrap and return its stages plus the redacted runtime payload."""
    payload = await bootstrap_runtime(
        interactive=False,
        force_gateway=force_gateway,
        run_autoresearch_preflight=autoresearch,
        run_tag=run_tag,
        print_progress=False,
    )
    return {
        "schema_version": payload.get("schema_version"),
        "generated_at": payload.get("generated_at"),
        "stages": payload.get("stages"),
        "autoresearch": payload.get("autoresearch"),
        "runtime": redact_runtime_payload(payload),
    }


@app.get("/agents", tags=["agents"])
def list_agents(status: Optional[str] = None) -> Dict[str, Any]:
    """List tracked agents, optionally filtered by status."""
    agents = tracker.list_agents(status=status)
    return {"agents": [asdict(a) for a in agents]}


@app.get("/agents/conflicts", tags=["agents"])
def detect_conflicts() -> ConflictResponse:
    """Report duplicate-role agents that would conflict with a new orchestration request."""
    conflicts = tracker.detect_conflicts()
    if conflicts:
        return ConflictResponse(
            conflict=True,
            message=(
                f"{len(conflicts)} duplicate-role agent(s) detected. "
                "Resolve or pass force=true on /orchestrate to override."
            ),
            existing_agents=[asdict(a) for a in conflicts],
        )
    return ConflictResponse(conflict=False, message="No conflicts", existing_agents=[])


@app.delete("/agents/{agent_id}", tags=["agents"])
def destroy_agent(agent_id: str) -> Dict[str, Any]:
    """Destroy one tracked agent by id; HTTP 404 when it does not exist."""
    ok = tracker.destroy(agent_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Agent not found")
    return {"destroyed": agent_id}


@app.delete("/agents/gc/stopped", tags=["agents"])
def gc_stopped() -> Dict[str, Any]:
    """Remove every stopped agent from the tracker and report the removed count."""
    removed = tracker.destroy_stopped()
    return {"removed": removed}


@app.get("/activity", tags=["agents"])
def get_activity(limit: int = Query(50, ge=1, le=200)) -> Dict[str, Any]:
    """Return the newest researcher activity events (up to ``limit``), most recent first; empty when no activity log exists."""
    from json import JSONDecodeError

    path = Path(".state/researcher_activity.jsonl")
    if not path.exists():
        return {"events": [], "count": 0}

    raw_lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    events: List[Dict[str, Any]] = []
    for line in raw_lines[-limit:]:
        try:
            events.append(json.loads(line))
        except JSONDecodeError:
            pass
    events.sort(key=lambda event: event.get("ts", 0), reverse=True)
    return {"events": events, "count": len(events)}


@app.get("/models", tags=["models"])
def list_models() -> Dict[str, Any]:
    """List every registered model."""
    return {"models": [model.__dict__ for model in registry.list_models()]}


class ModelsRouteRequest(BaseModel):
    """Body the orama portal already POSTs during swarm preview.

    ``objective`` is accepted and ignored: routing is hardware/role based,
    not prompt inspection. Extra keys stay ignored so the portal can grow
    preview fields without a lockstep PT bump.
    """

    objective: str = ""
    task_type: str = "default"
    role: Optional[str] = None
    specialization: Optional[str] = None
    preferred_device: Optional[str] = None


def _normalize_preferred_device(value: Optional[str]) -> Optional[str]:
    """Map portal device aliases (mac, windows, shared) to registry device names; auto, none, default and empty become None."""
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned or cleaned.lower() in {"auto", "none", "default"}:
        return None
    portal_aliases = {
        "mac": "mac-studio",
        "windows": "win-rtx3080",
        "win": "win-rtx3080",
        "shared": "shared-ollama",
    }
    return portal_aliases.get(cleaned.lower(), cleaned)


def _backend_hint_from_target(target: Any) -> Optional[str]:
    """Normalize a target backend, selecting the LM Studio device or None if unset."""
    backend = str(getattr(target, "backend", "") or "").strip().lower()
    device = str(getattr(target, "device", "") or "").strip().lower()
    if backend in {"lm-studio", "lmstudio", "lm_studio"}:
        return "lmstudio-win" if "win" in device else "lmstudio-mac"
    return backend or None


def _model_hint_from_target(target: Any) -> Optional[str]:
    """Return the target's ``api_model`` or ``name`` as a string, or None when neither is set."""
    for attr in ("api_model", "name"):
        value = getattr(target, attr, None)
        if value:
            return str(value)
    return None


def _models_route_payload(
    *,
    task_type: str,
    preferred_device: Optional[str] = None,
    role: Optional[str] = None,
    specialization: Optional[str] = None,
) -> Dict[str, Any]:
    """Shared GET/POST /models/route body for the orama portal facade.

    Orama's swarm preview POSTs JSON and reads ``backend_hint`` / ``model_hint``
    (with ``backend`` / ``model`` / ``model_id`` aliases). GET keeps the
    historical ``fallback_chain`` and adds the same hint keys additively.

    When a backend hint is present, ``provider`` is a copy of ``backend_hint``
    (routing backend id for the portal, not an LLM vendor name).
    """
    from orchestrator.worker_registry import resolve_role_backend

    preferred = _normalize_preferred_device(preferred_device)
    resolved_task = (task_type or "default").strip() or "default"
    chain = registry.route_task(resolved_task, preferred_device=preferred)
    payload: Dict[str, Any] = {
        "fallback_chain": [model.__dict__ for model in chain],
        "routing_source": "pt:/models/route",
    }
    hint_backend: Optional[str] = None
    hint_model: Optional[str] = None
    cleaned_role = (role or "").strip() or None
    cleaned_specialization = (specialization or "").strip() or None
    if cleaned_role:
        mapped = resolve_role_backend(cleaned_role, cleaned_specialization)
        if mapped is not None:
            hint_backend, hint_model = mapped
            payload["role"] = cleaned_role
    if hint_backend is None and chain:
        hint_backend = _backend_hint_from_target(chain[0])
        hint_model = _model_hint_from_target(chain[0])
    if hint_backend:
        payload["backend_hint"] = hint_backend
        payload["backend"] = hint_backend
        payload["provider"] = hint_backend
    if hint_model:
        payload["model_hint"] = hint_model
        payload["model"] = hint_model
        payload["model_id"] = hint_model
    return payload


@app.get("/models/route", tags=["models"])
def route(
    task_type: str = Query("default"),
    preferred_device: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """Return the fallback chain and routing hints for a task type and optional preferred device."""
    return _models_route_payload(
        task_type=task_type, preferred_device=preferred_device
    )


@app.post("/models/route", tags=["models"])
def route_post(req: ModelsRouteRequest) -> Dict[str, Any]:
    """Accept the orama portal swarm-preview POST that GET cannot satisfy."""
    return _models_route_payload(
        task_type=req.task_type,
        preferred_device=req.preferred_device,
        role=req.role,
        specialization=req.specialization,
    )


@app.post("/orchestrate", tags=["orchestrate"])
async def orchestrate(req: OrchestrateRequest) -> Dict[str, Any]:
    """Run one orchestration request: duplicate-agent conflict check, token-cliff gate, budget reservation, model-candidate resolution and agent registration, returning the routing outcome or a conflict or needs-user-action payload; the reservation is rolled back on any failure."""
    task_hash = sha256(f"{req.task_type}:{req.task}".encode()).hexdigest()

    existing = tracker.find_existing(role=req.task_type, task_hash=task_hash)
    if existing and not req.force:
        return {
            "status": "conflict",
            "message": (
                "A running agent already exists for this role and task. "
                "Pass force=true to override, or use the existing agent below."
            ),
            "existing_agent": asdict(existing),
        }

    # req.input_tokens is advisory only -- flooring it against a server-side
    # estimate of `task` (the same string actually sent downstream) means a
    # caller cannot bypass the cliff gate by under-reporting (e.g. sending
    # input_tokens=0 alongside a large task).
    server_estimated_tokens = len(req.task) // 4
    effective_input_tokens = (
        max(req.input_tokens, server_estimated_tokens)
        if req.input_tokens is not None
        else server_estimated_tokens
    )
    try:
        token_cliff_warning = cost_guard.check_token_cliff(effective_input_tokens)
    except TokenCliffExceededError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from None

    try:
        reservation_id = await cost_guard.reserve(req.estimated_cost)
    except BudgetExceededError as exc:
        # exc's own message already breaks down settled + in-flight + budget --
        # a stale snapshot taken before reserve() would under-report
        # "remaining" whenever OTHER in-flight reservations (not yet
        # settled to disk) are what caused this rejection.
        raise HTTPException(
            status_code=402,
            detail=f"Daily budget exceeded: {exc}",
        ) from None

    # committed tracks whether we reached cost_guard.commit() below. The
    # finally block rolls back whenever we didn't -- covering every early
    # return, every raised exception, AND asyncio.CancelledError (a client
    # disconnect during the awaits below cancels this task; CancelledError
    # derives from BaseException, so a bare `except Exception` never saw it
    # and the reservation leaked until process restart). asyncio.shield()
    # protects the cleanup call itself from being cut short by a second,
    # immediate cancellation racing the first. reserve() already holds
    # estimated_cost against the budget for every other concurrent caller
    # during the awaits below (_resolve_candidates), closing the
    # check-then-act race the old can_spend()/record_spend() split left
    # open across that same await point.
    committed = False
    try:
        budget_warning = None
        if cost_guard.alert_approaching():
            budget_state = cost_guard.snapshot()
            budget_warning = (
                f"Budget at {budget_state['daily_spend']:.2f} / "
                f"{budget_state['daily_budget']:.2f} (>=80%)"
            )

        policy, policy_error = _load_policy_snapshot()
        if policy is None:
            # Fail-secure: unavailable security configuration must not become
            # permission. Route assembly reads the same catalog, so a snapshot
            # failure refuses dispatch instead of silently disabling the gate.
            raise HTTPException(
                status_code=503,
                detail=(
                    f"Qualification policy unavailable ({policy_error}); "
                    "refusing model dispatch."
                ),
            )

        route_candidates = registry.route_task(
            req.task_type, preferred_device=req.preferred_device, policy=policy
        )
        if not route_candidates:
            raise HTTPException(
                status_code=404,
                detail=f"No model candidates found for task_type='{req.task_type}'",
            )

        candidates, availability = await _resolve_candidates(
            route_candidates, req.task_type, policy=policy
        )
        if req.task_type in _AUTORESEARCH_TASK_TYPES and not candidates:
            return {
                "status": "needs_user_action",
                "message": (
                    "No viable local coder backend is reachable for autoresearch. "
                    "Start Windows LM Studio (Qwen3.5-27B-Claude-4.6-Opus-Reasoning-Distilled-v2) "
                    "or a reachable local LM Studio fallback, then retry."
                ),
                "runtime": _runtime_summary(),
                "availability": availability,
            }
        if not candidates:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"No qualified candidate available for task_type='{req.task_type}': "
                    "the free-first qualification gate refused every candidate."
                ),
            )

        selected = candidates[0]
        route_cfg = registry.routing_cfg.get("routes", {}).get(req.task_type, {})

        agent = tracker.register(
            role=req.task_type,
            model=selected.name,
            backend=selected.backend,
            host=selected.host,
            port=selected.port,
            task_hash=task_hash,
            parent_agent_id=req.parent_agent_id,
            metadata={
                "reasoning": selected.reasoning,
                "device": selected.device,
                "online": selected.online,
            },
            status="idle",
        )
        try:
            await cost_guard.commit(reservation_id, actual_cost=req.estimated_cost)
        except UnknownReservationError:
            # commit() records the spend even when the sweep already released the
            # hold (a late commit), so this fires only for an id that was never
            # reserved or was already settled. tracker.register() above already
            # created the agent, so we still don't raise an uncaught 500 -- but the
            # cost must not be silently dropped: fall back to record_spend().
            cost_guard.record_spend(req.estimated_cost)
        committed = True
    finally:
        if not committed:
            try:
                await asyncio.shield(cost_guard.rollback(reservation_id))
            except UnknownReservationError:
                # RESERVATION_TTL_SECONDS already reclaimed it -- benign,
                # the phantom budget hold is already gone either way.
                pass

    response: Dict[str, Any] = {
        "status": "created",
        "agent": asdict(agent),
        "selected_model": {
            "name": selected.name,
            "backend": selected.backend,
            "device": selected.device,
            "host": _candidate_base_url(selected.host, selected.port),
            "online": selected.online,
            "reasoning": selected.reasoning,
        },
        # Response fallback_chain must mirror the gated executable chain:
        # gate-denied catalog entries are never advertised as fallbacks even
        # though they remain in route_candidates for availability reporting.
        "fallback_chain": [
            {
                "priority": index + 2,
                "name": model.name,
                "backend": model.backend,
                "device": model.device,
                "online": model.online,
            }
            for index, model in enumerate(
                [
                    model
                    for model in route_candidates
                    if model is not selected
                    and availability.get(
                        f"{getattr(model, 'name', 'unknown')}@"
                        f"{getattr(model, 'device', 'unknown')}",
                        {},
                    ).get("dispatch_allowed", False)
                ][:5]
            )
        ],
        "runtime": _runtime_summary(),
        "availability": availability,
    }
    if budget_warning:
        response["budget_warning"] = budget_warning
    if token_cliff_warning:
        response["token_cliff_warning"] = token_cliff_warning

    if req.task_type in _ORAMASYS_TASK_TYPES and route_cfg.get("endpoint"):
        timeout = resolve_oramasys_timeout(route_cfg.get("timeout"))
        try:
            bridge_result = {
                "enabled": True,
                **await call_oramasys_mcp_or_bridge(
                    endpoint=str(route_cfg["endpoint"]),
                    timeout=timeout,
                    task=req.task,
                    task_type=req.task_type,
                ),
            }
            response["oramasys_bridge"] = bridge_result
            response["ultrathink_bridge"] = bridge_result
        except Exception as exc:  # noqa: BLE001
            _startup_log.warning("oramasys bridge call failed: %s", exc)
            bridge_error = {
                "enabled": True,
                "error": str(exc),
                "endpoint": os.path.expandvars(str(route_cfg["endpoint"])),
            }
            response["oramasys_bridge"] = bridge_error
            response["ultrathink_bridge"] = bridge_error
    return response


@app.post("/pipelines/approvals", tags=["pipelines"])
async def register_tiered_pipeline_approval(
    request: PipelineApprovalRequest,
) -> Dict[str, Any]:
    """Register one Tier-5 approval artifact, distinct from execution.

    This endpoint is the ONLY code path that constructs a ``PipelineApproval``
    from inline fields. It never executes a pipeline; execution
    (``POST /pipelines/{recipe_name}/run``) can only reference the resulting
    artifact by ``trace_id``, keeping "who approved this" a separate action
    from "run it now" rather than a parameter of the same request.
    """
    try:
        expires_at = datetime.fromisoformat(request.expires_at)
        if expires_at.tzinfo is None:
            raise ValueError("expires_at must include a UTC offset")
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="expires_at must be a timezone-aware ISO-8601 timestamp"
        ) from exc

    approval = PipelineApproval(
        trace_id=request.trace_id,
        approved_by=request.approved_by,
        purpose=request.purpose,
        recipe=request.recipe,
        route_tier=request.route_tier,
        max_tokens=request.max_tokens,
        max_cost_usd=request.max_cost_usd,
        expires_at=expires_at,
        scope=tuple(request.scope),
    )
    try:
        register_pipeline_approval(approval)
    except PipelineApprovalError as exc:
        raise HTTPException(status_code=422, detail="Unable to register approval") from exc
    # Deliberately not returning the artifact's filesystem path -- an API
    # response is not the place to expose internal server directory layout.
    return {"status": "registered", "trace_id": approval.trace_id}


@app.post("/pipelines/{recipe_name}/run", tags=["pipelines"])
async def run_tiered_pipeline(
    recipe_name: str,
    request: TieredPipelineRequest,
    http_request: Request,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    runner: TieredPipelineRunner = Depends(get_tiered_pipeline_runner),
    transport: ProviderTransportRegistry = Depends(get_provider_transport),
    execution_service: Tier5ExecutionService = Depends(get_tier5_execution_service),
) -> Dict[str, Any]:
    """Run one configured Tier-5 recipe through guarded native transport.

    Authentication is applied by ``ControlPlaneAuthMiddleware`` before this
    handler. The body never selects a provider, model, price, or endpoint;
    those are immutable configuration and the canonical frugality gate owns
    cloud eligibility.
    """
    if not idempotency_key or not _UUID4_RE.match(idempotency_key.strip()):
        raise HTTPException(
            status_code=422,
            detail="Idempotency-Key header is required and must be a valid canonical UUIDv4",
        )
    depth_raw = http_request.headers.get(CONTROL_PLANE_DEPTH_HEADER, "").strip()
    if depth_raw:
        # Digits-only, not int()-with-except: int() accepts "-1" (skips the
        # ceiling gate below since a negative depth never exceeds MAX), "+1"
        # (PEP 3127 sign), and "1_0" (PEP 515 underscore, silently becomes
        # 10) -- none of these are the canonical unsigned decimal this
        # header is defined as. Matches orama's own digits-only contract on
        # the sending side (lockstep heal, PR 363/395).
        if _re.fullmatch(r"^[0-9]+$", depth_raw) is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "CONTROL_PLANE_DEPTH_INVALID",
                    "detail": "X-Control-Plane-Depth must be an unsigned decimal integer",
                },
            )
        # Digit-only strings can still exceed sys.int_max_str_digits, which
        # makes int() raise ValueError (a 500). Compare significant length
        # against MAX first; oversize is a ceiling hit, not a parse failure.
        significant = depth_raw.lstrip("0") or "0"
        if len(significant) > len(str(MAX_CONTROL_PLANE_DEPTH)):
            depth = MAX_CONTROL_PLANE_DEPTH + 1
        else:
            depth = int(depth_raw)
        if depth > MAX_CONTROL_PLANE_DEPTH:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "CONTROL_PLANE_LOOP",
                    "detail": "Control-plane call depth exceeded",
                },
            )
    clean_idempotency_key = idempotency_key.strip()
    run_id = f"run-{clean_idempotency_key}"

    try:
        recipe = runner.recipe(recipe_name)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=404, detail="Unknown pipeline recipe") from exc

    if not tiered_pipeline_enabled(getattr(runner, "config_path", None)):
        raise HTTPException(status_code=409, detail="Tier-5 pipelines are disabled")

    # A missing, unreadable, or malformed approval artifact and a genuinely
    # absent approval are intentionally indistinguishable here -- both
    # surface as the same PipelineApprovalError below.
    try:
        approval = load_pipeline_approval(request.trace_id)
    except PipelineApprovalError as exc:
        raise HTTPException(
            status_code=403, detail="Pipeline approval invalid, expired, or revoked"
        ) from exc

    try:
        result, reservation = await execution_service.execute(
            run_id=run_id,
            idempotency_key=clean_idempotency_key,
            recipe_name=recipe_name,
            prompt=request.prompt,
            approval=approval,
            dispatch=transport.dispatch,
            privacy_critical=request.privacy_critical,
            override_confirmed=request.override_confirmed,
            override_reason=request.override_reason,
        )
    except BudgetConflictError as exc:
        raise HTTPException(
            status_code=409, detail="Idempotency key conflicts with an existing run"
        ) from exc
    except BudgetInsufficientError as exc:
        raise HTTPException(
            status_code=402, detail="Daily budget cannot cover this pipeline run"
        ) from exc
    except BudgetUnavailableError as exc:
        raise HTTPException(
            status_code=503, detail="Budget ledger is temporarily unavailable"
        ) from exc
    except PipelineDisabledError as exc:
        raise HTTPException(status_code=409, detail="Tier-5 pipelines are disabled") from exc
    except PipelineApprovalError as exc:
        raise HTTPException(
            status_code=403, detail="Pipeline approval invalid, expired, or revoked"
        ) from exc
    except PipelinePolicyError as exc:
        raise HTTPException(status_code=403, detail="Pipeline execution denied by policy") from exc
    except ProviderTransportError as exc:
        status = 503 if exc.retryable else 502
        raise HTTPException(
            status_code=status, detail="Configured provider could not complete the pipeline"
        ) from exc
    except (ProviderConfigError, PipelineExecutionError, PipelineConfigError) as exc:
        raise HTTPException(status_code=503, detail="Pipeline transport is not ready") from exc
    except Tier5ConfigurationError as exc:
        raise HTTPException(status_code=500, detail="Tier-5 configuration error") from exc

    return {
        "status": "completed" if reservation.state == "SETTLED" else reservation.state.lower(),
        "run_id": reservation.run_id,
        "recipe": result.recipe or recipe_name,
        "output": result.output,
        "replay": result.replay,
        "requested_tokens": result.requested_tokens,
        "models_used": dict(result.models_used),
        "held_microusd": reservation.held_microusd,
        "settled_microusd": reservation.settled_microusd,
        "cost_reservation_usd": recipe.cost_reservation_usd,
    }


@app.get("/pipelines/runs/{run_id}", tags=["pipelines"])
async def get_pipeline_run_status(
    run_id: str,
    ledger: Tier5BudgetLedger = Depends(get_tier5_budget_ledger),
) -> Dict[str, Any]:
    """Inspect the durable settlement status of a Tier-5 pipeline run.

    Never exposes prompt bytes, completion output, or internal digests.
    """
    reservation = ledger.get_reservation(run_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    return {
        "run_id": reservation.run_id,
        "state": reservation.state,
        "policy_cap_microusd": reservation.policy_cap_microusd,
        "held_microusd": reservation.held_microusd,
        "settled_microusd": reservation.settled_microusd,
    }


@app.post("/autoresearch/sync", tags=["autoresearch"])
def autoresearch_sync(run_tag: Optional[str] = Query(None)) -> Dict[str, Any]:
    """Run the autoresearch preflight sync; HTTP 500 when the sync fails."""
    result = autoresearch_bridge.preflight(run_tag=run_tag)
    if not result["sync_ok"]:
        raise HTTPException(
            status_code=500,
            detail=f"Autoresearch sync failed: {result['error']}",
        )
    return result


@app.get("/autoresearch/gpu_status", tags=["autoresearch"])
def autoresearch_gpu_status() -> Dict[str, Any]:
    """Report whether the autoresearch GPU is idle together with the current swarm state."""
    state = autoresearch_bridge.read_swarm_state()
    return {
        "gpu_idle": state.gpu_status.upper() == "IDLE",
        "swarm_state": {
            "gpu_status": state.gpu_status,
            "baseline_val_bpb": state.baseline_val_bpb,
            "baseline_sha": state.baseline_sha,
            "orchestrator_directive": state.orchestrator_directive,
            "evaluator_findings": state.evaluator_findings,
        },
    }


# ── V1 Supervisor endpoints ───────────────────────────────────────────────────
# Thin HTTP surface over OrchestrationSupervisor — handlers ≤ 10 lines each.
# Brainstorm ref: orama-system/docs/2026-05-08-v1-supervisor-brainstorm.md §5
# Legacy /orchestrate route (orchestrator.py) stays intact — backwards compatible.

from orchestrator.supervisor import (  # noqa: E402
    CONTAINMENT_UNRESOLVED,
    JobSpec,
    JobStatus,
    OrchestrationSupervisor,
    ReplayJobNotFoundError,
    ReplayJobNotReplayableError,
    ReplayNoQueuedSpecError,
    WORKER_KIND_CLI,
    _new_id,
    caller_reported_lineage_metadata,
)

_JOB_SUBMIT_ERROR_DETAIL = "Job submission could not be completed"

# Security: job_id flows into filesystem paths (.state/jobs/<id>/result.json)
# via OrchestrationSupervisor. Validate the format at the HTTP boundary so a
# path-traversal payload (e.g. ".." or absolute paths) never reaches disk I/O.
# _new_id() generates uuid.uuid4() — accept only that exact shape.
_UUID4_RE = _re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    _re.IGNORECASE,
)


def _validate_job_id(job_id: str) -> str:
    """
    Validate that job_id is a server-issued UUIDv4.
    
    Raises:
        HTTPException: 400 with a fixed detail message if `job_id` does not match the strict UUIDv4 pattern.
    
    Returns:
        str: The validated `job_id` unchanged.
    """
    if not _UUID4_RE.match(job_id):
        raise HTTPException(
            status_code=400,
            detail="job_id must be a uuid4-formatted server-issued identifier",
        )
    return job_id


def _replay_value_error_to_http(exc: ValueError) -> HTTPException:
    """Map supervisor replay failures to client-safe HTTP status codes.

    The fixed details are the orama portal allowlist: ``Job not found`` (404),
    ``Job is not replayable`` (409), and ``Job has no queued specification``
    (422). Any other ``ValueError`` stays a generic 400.
    """
    if isinstance(exc, ReplayJobNotFoundError):
        return HTTPException(status_code=404, detail="Job not found")
    if isinstance(exc, ReplayJobNotReplayableError):
        return HTTPException(status_code=409, detail="Job is not replayable")
    if isinstance(exc, ReplayNoQueuedSpecError):
        return HTTPException(
            status_code=422,
            detail="Job has no queued specification",
        )
    return HTTPException(status_code=400, detail="Replay request could not be completed")


_supervisor: OrchestrationSupervisor | None = None


def _get_supervisor() -> OrchestrationSupervisor:
    """Return the process-wide OrchestrationSupervisor, creating it on first use."""
    global _supervisor
    if _supervisor is None:
        _supervisor = OrchestrationSupervisor()
    return _supervisor


class _JobSubmitRequest(BaseModel):
    """Request body for ``POST /v1/jobs``."""
    intent:       str = "freeform"
    prompt:       str
    backend_hint: Optional[str] = None
    constraints:  Dict[str, Any] = {}
    metadata:     Dict[str, Any] = {}
    # Skill routing: maps to openclaw-skills SKILL_MAP when non-empty.
    # Without this field the skill gate in _dispatch() is never triggered
    # for API-submitted jobs.
    task_type:    str = ""
    # Unified absorption plan §5.1. Orama may send these top-level or inside
    # metadata. Top-level wins when present. session_id and
    # parent_orchestrator_id are caller-reported lineage, not PT-verified identity.
    role: Optional[str] = None
    specialization: Optional[str] = None
    session_id: Optional[str] = Field(default=None, max_length=256)
    parent_orchestrator_id: Optional[str] = Field(default=None, max_length=256)
    artifact_policy: Optional[str] = None


def _optional_meta_str(metadata: Dict[str, Any], key: str) -> Optional[str]:
    """Return ``metadata[key]`` as a stripped string, or None when absent or blank."""
    value = metadata.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@app.post("/v1/jobs", tags=["supervisor"])
async def supervisor_submit_job(req: _JobSubmitRequest, http_request: Request):
    """Submit a job to the V1 OrchestrationSupervisor (file-based persistence).

    The orama portal swarm launcher sends worker identity (role, session_id,
    artifact_policy, …) inside ``metadata`` and sometimes top-level. Hoist those
    strings onto JobSpec. ``session_id`` and ``parent_orchestrator_id`` stay
    caller-reported: ``JobSpec.lineage_trust`` is ``caller_reported`` and
    ``metadata.lineage_trust`` mirrors that label. Neither field is an auth grant.
    """
    authenticated_lane = authenticated_control_plane_lane(http_request)
    meta = req.metadata or {}
    constraints = req.constraints if isinstance(req.constraints, dict) else {}
    task_type = req.task_type.strip() or str(constraints.get("task_type") or "").strip()

    def _field(explicit: Optional[str], key: str) -> Optional[str]:
        """Prefer the explicit non-blank value, otherwise fall back to the same key in metadata."""
        if explicit is not None and str(explicit).strip():
            return str(explicit).strip()
        return _optional_meta_str(meta, key)

    session_id = _field(req.session_id, "session_id")
    parent_orchestrator_id = _field(req.parent_orchestrator_id, "parent_orchestrator_id")
    spec = JobSpec(
        job_id=_new_id(),
        intent=req.intent,
        prompt=req.prompt,
        backend_hint=req.backend_hint,
        constraints=req.constraints,
        metadata=caller_reported_lineage_metadata(
            meta,
            session_id=session_id,
            parent_orchestrator_id=parent_orchestrator_id,
        ),
        task_type=task_type,
        role=_field(req.role, "role"),
        specialization=_field(req.specialization, "specialization"),
        session_id=session_id,
        parent_orchestrator_id=parent_orchestrator_id,
        artifact_policy=_field(req.artifact_policy, "artifact_policy"),
        authenticated_lane=authenticated_lane,
        lineage_trust="caller_reported",
    )
    try:
        job_id = await _get_supervisor().submit_job(spec)
        return {"job_id": job_id, "state": JobStatus.QUEUED.value}
    except (ValueError, RuntimeError) as exc:
        _startup_log.warning("job submit rejected: %s", exc)
        raise HTTPException(status_code=400, detail=_JOB_SUBMIT_ERROR_DETAIL)


@app.get("/v1/jobs", tags=["supervisor"])
async def supervisor_list_jobs(status: Optional[str] = None):
    """List all known jobs, optionally filtered by status string."""
    try:
        filter_status = JobStatus(status) if status else None
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Unknown status: {status}") from None
    return {"jobs": _get_supervisor().list_jobs(status=filter_status)}


@app.get("/v1/jobs/{job_id}", tags=["supervisor"])
async def supervisor_get_job(job_id: str):
    """
    Retrieve the last-known state for the specified supervisor job.
    
    Parameters:
        job_id (str): Job identifier (must be a UUIDv4).
    
    Returns:
        dict: The job's last-known status as returned by the supervisor.
    
    Raises:
        HTTPException: 400 if `job_id` fails UUIDv4 validation.
        HTTPException: 404 if no job with `job_id` exists.
    """
    _validate_job_id(job_id)
    result = await _get_supervisor().get_status(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return result


@app.post("/v1/jobs/{job_id}/cancel", tags=["supervisor"])
async def supervisor_cancel_job(job_id: str):
    """
    Request cancellation of a running job identified by its job ID.

    Parameters:
        job_id (str): UUIDv4 job identifier. Must match the server's UUIDv4 format; otherwise an HTTPException(400) is raised.

    Returns:
        dict with:
            job_id: the requested identifier
            cancel_requested: True if a cancellation was requested
            terminal_state: persisted lifecycle state after the request
                completes; callers that must avoid duplicate dispatches
                require it to be ``cancelled``, rather than treating the
                acknowledgement as proof
            worker_kind / containment_state: copied from last-known status
                when present. If both are absent after a requested cancel
                but ``has_registered_child(job_id)`` is true, the body uses
                the fail-closed pair ``cli`` / ``unresolved`` so a retained
                direct CLI child is never reported as a legacy cancel.

        The handler never reads private supervisor maps. The JSON body
        never includes pid, argv, cwd, env, stdout, or stderr.
    """
    _validate_job_id(job_id)
    sup = _get_supervisor()
    cancel_requested, terminal_state = await sup.cancel_with_terminal_state(job_id)
    body: dict[str, Any] = {
        "job_id": job_id,
        "cancel_requested": cancel_requested,
        "terminal_state": terminal_state,
    }
    if cancel_requested:
        status = await sup.get_status(job_id)
        if status is not None:
            if status.get("worker_kind") is not None:
                body["worker_kind"] = status["worker_kind"]
            if status.get("containment_state") is not None:
                body["containment_state"] = status["containment_state"]
            if status.get("containment_detail") is not None:
                # Honest tree-kill result (contained|escaped:<n>|unknown).
                body["containment_detail"] = status["containment_detail"]
        # A failed containment-event append must not look like a legacy
        # cancellation. The direct-child map is retained until that annotation
        # is durable; while it remains present, report the conservative pair
        # expected by portal rollback policy.
        if (
            "worker_kind" not in body
            and "containment_state" not in body
            and sup.has_registered_child(job_id)
        ):
            body["worker_kind"] = WORKER_KIND_CLI
            body["containment_state"] = CONTAINMENT_UNRESOLVED
    return body


class _ReplayRequest(BaseModel):
    """Optional fresh dispatch scope for a reconciled replay."""

    dispatch_scope: str | None = Field(default=None, min_length=1, pattern=r".*\S.*")


@app.post("/v1/jobs/{job_id}/replay", tags=["supervisor"])
async def supervisor_replay_job(job_id: str, http_request: Request, body: _ReplayRequest | None = None):
    """
    Replay a completed, failed, or cancelled job by creating a new job with a fresh job_id.
    
    Validates that `job_id` is a UUIDv4; on success requests the supervisor to replay the job and returns the new job's id and queued state.
    
    Parameters:
        job_id (str): The UUIDv4 identifier of the existing job to replay.
    
    Returns:
        dict: {
            "original_job_id": <original id>,
            "new_job_id": <newly issued job id>,
            "state": JobStatus.QUEUED.value
        }
    
    Raises:
        HTTPException: 400 if `job_id` is not a valid UUIDv4.
        HTTPException: 404 if the original job cannot be found.
        HTTPException: 409 if the job exists but is not in a replayable state
            (supersedes the earlier single 404 for all replay failures).
        HTTPException: 422 if the job has no queued specification to replay.
    """
    _validate_job_id(job_id)
    try:
        new_id = await _get_supervisor().replay(
            job_id,
            overrides={
                "authenticated_lane": authenticated_control_plane_lane(http_request),
                **({"dispatch_scope": body.dispatch_scope} if body and body.dispatch_scope is not None else {}),
            },
        )
        return {"original_job_id": job_id, "new_job_id": new_id, "state": JobStatus.QUEUED.value}
    except ValueError as exc:
        raise _replay_value_error_to_http(exc) from None


# ── Subagent cost reports (v1.1 W3) ──────────────────────────────────────────
# Off unless PT_SUBAGENT_REPORTING=1. Auth runs before the flag, and the flag before
# the body is read, so neither answer says anything about the other.

_SUBAGENT_BODY_LIMIT = 8192


def _require_subagent_reporting() -> None:
    """404 unless subagent reporting is switched on."""
    if os.getenv("PT_SUBAGENT_REPORTING") != "1":
        raise HTTPException(status_code=404, detail="Not Found")


@app.post("/v1/subagents/calls", tags=["subagents"])
async def subagent_record_call(http_request: Request):
    """Record one SubagentCall report; idempotent by ``call_id``."""
    _require_subagent_reporting()
    raw = bytearray()
    async for chunk in http_request.stream():
        raw.extend(chunk)
        if len(raw) > _SUBAGENT_BODY_LIMIT:
            raise HTTPException(status_code=413, detail="Request body too large")
    try:
        call = SubagentCall.model_validate_json(bytes(raw))
    except ValidationError as exc:
        # Never echo input values back: a refused field may carry prompt text.
        # An unknown field's name is caller text too.
        detail = [{"type": e["type"], "msg": e["msg"],
                   "loc": [] if e["type"] == "extra_forbidden" else list(e["loc"])}
                  for e in exc.errors(include_url=False, include_input=False, include_context=False)]
        raise HTTPException(status_code=422, detail=detail) from None
    try:
        cost_guard.record_subagent_call(call)
    except SubagentCallConflictError:
        raise HTTPException(status_code=409, detail="call_id belongs to another parent_id") from None
    return {"ok": True, "call_id": call.call_id}


@app.get("/v1/subagents/{parent_id}/summary", tags=["subagents"])
async def subagent_summary(parent_id: str):
    """Count and estimated cost and tokens of the calls reported under ``parent_id``."""
    _require_subagent_reporting()
    return cost_guard.subagent_summary(parent_id)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("orchestrator.fastapi_app:app", host="localhost", port=8000, reload=True)
