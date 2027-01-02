from __future__ import annotations

import asyncio
import logging
import os
import shlex
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from orchestrator.connectivity import offline_blocks_url
from orchestrator.control_plane_auth import auth_headers
from orchestrator.dispatch_guard import NotSent
from utils.egress_telemetry import EgressEvent, classify_deny_reason, emit

log = logging.getLogger("orchestrator.orama_bridge")

CONTROL_PLANE_DEPTH_HEADER = "X-Control-Plane-Depth"
MAX_CONTROL_PLANE_DEPTH = 2


OPTIMIZE_FOR_TO_REASONING_DEPTH = {
    "reliability": "ultra",
    "creativity": "deep",
    "speed": "standard",
}

TASK_TYPE_TO_OPTIMIZE_FOR = {
    "deep_reasoning": "reliability",
    "code_analysis": "reliability",
}

TASK_TYPE_TO_HTTP_TASK_TYPE = {
    "deep_reasoning": "analysis",
    "code_analysis": "code",
}


def normalize_oramasys_endpoint(endpoint: str) -> str:
    expanded = os.path.expandvars(str(endpoint or "")).rstrip("/")
    if not expanded:
        return ""
    if expanded.endswith("/oramasys"):
        return expanded
    if expanded.endswith("/ultrathink"):
        return f"{expanded[:-len('/ultrathink')]}/oramasys"
    if expanded.endswith("/orama"):
        return f"{expanded[:-len('/orama')]}/oramasys"
    return f"{expanded}/oramasys"


def resolve_oramasys_endpoint(configured_endpoint: str) -> str:
    """Resolve canonical then v1-compatible endpoint overrides."""
    from utils.model_endpoint_url import ModelEndpointPolicyError, validate_model_endpoint_url

    env_endpoint = (
        os.getenv("ORAMASYS_ENDPOINT", "").strip()
        or os.getenv("ORAMA_ENDPOINT", "").strip()
        or os.getenv("ULTRATHINK_ENDPOINT", "").strip()
    )
    resolved = normalize_oramasys_endpoint(env_endpoint or configured_endpoint)
    if not resolved:
        return resolved
    if env_endpoint:
        try:
            validate_model_endpoint_url(resolved, allow_public=False)
        except ModelEndpointPolicyError as exc:
            raise ValueError(
                "resolved oramasys endpoint is not permitted: %s" % resolved
            ) from exc
    return resolved


def parse_oramasys_timeout(timeout_value: Any, default: float = 120.0) -> float:
    expanded = os.path.expandvars(str(timeout_value or "")).strip()
    try:
        parsed = float(expanded)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def resolve_oramasys_timeout(configured_timeout: Any) -> float:
    """Resolve canonical then v1-compatible timeout overrides."""
    timeout = (
        os.getenv("ORAMASYS_TIMEOUT", "").strip()
        or os.getenv("ORAMA_TIMEOUT", "").strip()
        or os.getenv("ULTRATHINK_TIMEOUT", "").strip()
        or configured_timeout
    )
    return parse_oramasys_timeout(timeout)


def build_oramasys_http_payload(task: str, task_type: str) -> Dict[str, Any]:
    optimize_for = TASK_TYPE_TO_OPTIMIZE_FOR.get(task_type, "reliability")
    reasoning_depth = OPTIMIZE_FOR_TO_REASONING_DEPTH[optimize_for]
    http_task_type = TASK_TYPE_TO_HTTP_TASK_TYPE.get(task_type, "analysis")
    return {
        "task_description": task,
        "task_type": http_task_type,
        "optimize_for": optimize_for,
        "reasoning_depth": reasoning_depth,
    }


def _is_local_oramasys_endpoint(url: str) -> bool:
    """True when ``url`` is loopback/RFC1918 (orama's typical deployment).

    ``allow_public=False`` is explicit here regardless of
    ``ALLOW_PUBLIC_MODEL_ENDPOINTS`` -- this call only classifies routing
    (local vs. remote transport), it never gates a request outright, so it
    must not be swayed by an env var meant for a different policy surface.

    ``require_tls_for_non_loopback=True`` is also explicit here: a private
    (RFC1918) HTTP endpoint would otherwise classify as "local" and route
    through ``_dispatch_oramasys_http``'s direct, unencrypted transport,
    letting a network observer on that LAN read or modify the payload.
    Requiring TLS for any non-loopback target sends such an endpoint down
    the existing SSRF-deny path instead, where it is correctly rejected
    rather than silently trusted.
    """
    from utils.model_endpoint_url import ModelEndpointPolicyError, validate_model_endpoint_url

    try:
        validate_model_endpoint_url(
            url,
            allow_public=False,
            require_tls_for_non_loopback=True,
        )
    except ModelEndpointPolicyError:
        return False
    return True


def _require_https_bearer_url(url: str) -> None:
    """Keep a bearer credential on TLS for every pinned-transport hop."""
    from utils.ssrf_pinned_adapter import SSRFPolicyError, default_url_allowed

    default_url_allowed(url)
    if urlparse(url).scheme.lower() != "https":
        raise SSRFPolicyError("refusing bearer credentials for a non-HTTPS URL")


def _dispatch_oramasys_http(url: str, payload: Dict[str, Any], timeout: float) -> Any:
    """The one HTTP-call implementation for both sync and async callers.

    orama runs on loopback/RFC1918 by default (``ORAMA_ENDPOINT`` typically
    ``http://localhost:8001``) -- ``ssrf_request``'s Layer-2 transport denies
    exactly those ranges by design, so routing every call through it would
    make the default local deployment permanently unreachable. Mirrors
    ``connectivity.py``'s ``_probe``/``_probe_local`` split: local endpoints
    (validated via ``validate_model_endpoint_url``, never weakened) use a
    direct request; only remote endpoints go through the deny-by-default
    pinned transport, where a private-range target would itself be the
    suspicious case worth denying.

    Both ``call_oramasys_bridge()`` (sync) and ``call_oramasys_mcp_or_bridge()``
    (async, via ``asyncio.to_thread``) call this SAME function -- a single
    source of truth for the local/remote classification and dispatch, so the
    two code paths cannot drift into different transports or different
    policy decisions for the same URL. Returns the raw, not-yet-raised
    response object; callers call ``response.raise_for_status()`` themselves.
    """
    if offline_blocks_url(url):
        raise NotSent("offline mode: oramasys request not sent (ORAMASYS_OFFLINE=1)")
    parsed = urlparse(url)
    hostname = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    is_local = _is_local_oramasys_endpoint(url)
    started = time.monotonic()
    try:
        headers = {
            **auth_headers(),
            CONTROL_PLANE_DEPTH_HEADER: "1",
        }
        if (
            not is_local
            and parsed.scheme == "http"
            and headers.get("Authorization", "").startswith("Bearer ")
        ):
            raise ValueError("refusing remote HTTP endpoint with bearer credentials")
        if is_local:
            import httpx

            response = httpx.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout,
            )
        else:
            from utils.ssrf_pinned_adapter import ssrf_request

            request_kwargs: dict[str, Any] = {
                "json": payload,
                "headers": headers,
                "timeout": timeout,
            }
            if headers.get("Authorization", "").startswith("Bearer "):
                request_kwargs["url_checker"] = _require_https_bearer_url
            response = ssrf_request(
                "POST",
                url,
                **request_kwargs,
            )
    except Exception as exc:
        if not getattr(exc, "_egress_telemetry_emitted", False):
            emit(
                EgressEvent(
                    event_kind="complete",
                    endpoint_class="local" if is_local else "remote",
                    host=hostname,
                    port=port,
                    scheme=parsed.scheme,
                    deny_reason=classify_deny_reason(exc),
                    duration_ms=(time.monotonic() - started) * 1000,
                )
            )
        raise
    emit(
        EgressEvent(
            event_kind="complete",
            endpoint_class="local" if is_local else "remote",
            host=hostname,
            port=port,
            scheme=parsed.scheme,
            duration_ms=(time.monotonic() - started) * 1000,
            status_code=getattr(response, "status_code", None),
        )
    )
    return response


def call_oramasys_bridge(
    *,
    endpoint: str,
    timeout: float,
    task: str,
    task_type: str,
) -> Dict[str, Any]:
    """Synchronous HTTP bridge kept for direct callers."""
    url = resolve_oramasys_endpoint(endpoint)
    payload = build_oramasys_http_payload(task, task_type)
    response = _dispatch_oramasys_http(url, payload, timeout)
    response.raise_for_status()
    return {
        "endpoint": url,
        "request": payload,
        "response": response.json(),
    }


def _mcp_server_cmd() -> Optional[List[str]]:
    """Return parsed server command from env, or None if unset."""
    raw = (
        os.getenv("ORAMASYS_MCP_SERVER_CMD", "").strip()
        or os.getenv("ULTRATHINK_MCP_SERVER_CMD", "").strip()
    )
    return shlex.split(raw) if raw else None


async def call_oramasys_mcp_or_bridge(
    *,
    endpoint: str,
    timeout: float,
    task: str,
    task_type: str,
) -> Dict[str, Any]:
    """Try MCP transport first; fall back to async HTTP on any failure.

    MCP is attempted only when ORAMASYS_MCP_SERVER_CMD or the legacy
    ULTRATHINK_MCP_SERVER_CMD is set as a deprecated alias. The HTTP fallback
    wraps ``_dispatch_oramasys_http()`` -- the exact same function
    ``call_oramasys_bridge()`` calls directly -- in a worker thread via
    ``asyncio.to_thread`` so it doesn't block the event loop. This is
    deliberately NOT a separate ``httpx.AsyncClient`` implementation: the
    local/remote classification and both transports live in one place, so
    the sync and async paths cannot drift into different decisions for the
    same URL (GitHub issue #361).
    """
    from orchestrator.orama_mcp_client import OramasysMCPClient

    cmd = _mcp_server_cmd()
    if cmd:
        try:
            async with OramasysMCPClient(cmd, timeout=timeout) as client:
                result = await asyncio.wait_for(
                    client.call_solve(task, task_type),
                    timeout=timeout,
                )
            return {"transport": "mcp", "result": result}
        except Exception as exc:
            log.warning("MCP transport failed (%s), falling back to HTTP", exc)

    url = resolve_oramasys_endpoint(endpoint)
    payload = build_oramasys_http_payload(task, task_type)
    response = await asyncio.to_thread(_dispatch_oramasys_http, url, payload, timeout)
    response.raise_for_status()
    return {"transport": "http", "endpoint": url, "request": payload, "response": response.json()}


# Backward-compatible aliases for one v1.x release.
normalize_ultrathink_endpoint = normalize_oramasys_endpoint
resolve_ultrathink_endpoint = resolve_oramasys_endpoint
parse_ultrathink_timeout = parse_oramasys_timeout
resolve_ultrathink_timeout = resolve_oramasys_timeout
build_ultrathink_http_payload = build_oramasys_http_payload
call_ultrathink_bridge = call_oramasys_bridge
call_ultrathink_mcp_or_bridge = call_oramasys_mcp_or_bridge
