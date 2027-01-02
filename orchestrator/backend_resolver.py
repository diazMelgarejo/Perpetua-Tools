"""Orchestrator-side backend resolver.

Pure policy function: given a launch spec, resolve to a concrete Backend via
the discovery registry. No I/O, no env-file patching, no interactive prompts —
that operational logic lives in the top-level `agent_launcher.py` CLI.

Renamed from `orchestrator/agent_launcher.py` (2026-05-18) to remove naming
collision with the top-level CLI. Same function, same surface.
"""
from __future__ import annotations

# --- IP-aware backend resolution (added 2026-05-17, Task 4b) ---
from perpetua.discovery.registry import BackendRegistry
from perpetua.discovery.selector import select_backend
from perpetua.discovery.backend import Backend

__all__ = ["PolicyUnavailable", "resolve_backend_for_spec"]


class PolicyUnavailable(RuntimeError):
    """Raised when backend resolution violates hard dispatch policy."""


_MIRROR_BACKENDS: frozenset[str] = frozenset({"lmstudio-mac"})
_TIER_HOSTS: dict[str, frozenset[str]] = {
    "mac": frozenset({"ollama-local"}),
    "windows": frozenset({"lmstudio-win"}),
}


def _refuse_remote_override_offline(url: str) -> None:
    """Second check behind the router: offline, a forced URL must be local."""
    # Imported here: frugality_router imports this module when it loads.
    from orchestrator.frugality_router import FrugalityPolicyError, is_offline_mode

    if not is_offline_mode():
        return
    from utils.model_endpoint_url import (
        ModelEndpointPolicyError,
        validate_model_endpoint_url,
    )

    try:
        validate_model_endpoint_url(url, allow_public=False)
    except ModelEndpointPolicyError as exc:
        # Not PolicyUnavailable: the router reads that as "try the next tier".
        raise FrugalityPolicyError(
            "ORAMASYS_OFFLINE=1 rejects non-local tier-1 backend override"
        ) from exc


def resolve_backend_for_spec(registry: BackendRegistry, spec: dict) -> Backend:
    """Resolve a launch spec to a concrete Backend.
    Honors spec['base_url_override'] for caller-forced direct-IP selection.
    Otherwise consults the registry's selector.
    """
    override = spec.get("base_url_override")
    if override:
        _refuse_remote_override_offline(str(override))
        for b in registry.all():
            if b.base_url == override:
                resolved = b
                break
        else:
            # Caller forced a URL we don't know about — synthesize an unverified Backend.
            resolved = Backend(name="adhoc", base_url=override,
                               kind=spec.get("kind", "lmstudio"),  # type: ignore[arg-type]
                               models=(), health="unknown", last_seen=None)  # type: ignore[arg-type]
    else:
        resolved = select_backend(
            registry,
            model_hint=spec.get("model_hint"),
            task_type=spec.get("task_type", "reasoning"),
            target_tier=spec.get("target_tier", "shared"),
        )
    windows_only = getattr(spec, "windows_only", False) or spec.get("windows_only", False)
    if windows_only and resolved.name in _MIRROR_BACKENDS:
        raise PolicyUnavailable(f"windows_only model cannot dispatch to mirror {resolved.name}")
    return resolved
