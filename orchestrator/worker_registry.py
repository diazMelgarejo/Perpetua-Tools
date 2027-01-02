"""Static worker registry for the V1 OrchestrationSupervisor.

No dynamic registration at runtime — security boundary per Anthropic pattern §3
(v2/5-Anthropic-agent-design.md §3 anti-patterns table).

Each worker is ``async (spec: JobSpec) -> dict``.

Model instantiation rules (from user session instructions):
  - Always use POST /api/chat (Ollama) or POST /v1/chat/completions (LM Studio/OpenAI).
  - NEVER use ``ollama run`` in a shared shell (spawns untracked subprocess, blocks GPU).
  - Max 1 instance per model per physical device at a time.
  - Safest simultaneous LAN pair: Mac Ollama (localhost:11434) + Windows LM Studio
    (remote IP:1234 via LM Link).  Never load two models on the Windows GPU at once.

Token-efficiency pattern from B2-ai-cli-mcp.md:
  - File-system-first: pass artifact file paths, not raw content, through MCP/CLI calls.
  - Always use --json / --format=json for CLI workers to strip ANSI artifacts.
  - Background polling: fire-and-collect, never stream raw CLI stdout into LLM context.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Optional, Tuple

WINDOWS_QWEN_PRIORITY_MODEL = "qwen3.5-27b-claude-4.6-opus-reasoning-distilled-v2"

_log = logging.getLogger(__name__)


# ── Constraint helper ─────────────────────────────────────────────────────────

def _get_constraint(spec: Any, key: str, default: Any = None) -> Any:
    """Return spec.constraints[key] safely for both dict and list constraint shapes.

    JobSpec.constraints is typed as Union[List[str], Dict[str, Any]]:
      - dict  → key-value pairs (e.g. {"max_seconds": 300, "max_tokens": 4096})
      - list  → constraint tags only (e.g. ["gpu-required", "no-streaming"])

    Calling ``.get()`` directly on a list raises ``AttributeError``.  Use this
    helper in every worker instead of the raw ``.get()`` pattern.
    """
    constraints = getattr(spec, "constraints", None) or {}
    if isinstance(constraints, dict):
        return constraints.get(key, default)
    # list = tag-only shape — no key-value pairs; always return the default
    return default


# ── § 5.3  ROLE_BACKEND_MAP — authoritative role-to-backend routing ────────────
# Source: unified-absorption-plan.md § 5.3 (Ollama-first for Mac roles).
# resolve_backend() priority order per § 5.2:
#   1. backend_hint — explicit override (highest priority)
#   2. role + specialization → ROLE_BACKEND_MAP
#   3. intent → _INTENT_BACKEND_MAP (below)
#   4. "echo" — catch-all default
#
# Mac fallback chain: "ollama" → "lmstudio-mac" (only when Ollama port 11434 unreachable).
# All candidates pass through policy.validate_or_raise() — fail-closed on affinity.
#
# ANTI-MIRROR (lmstudio-mac): never POST model="". LM Studio would use whatever is
# loaded locally (often a windows_only LAN proxy). Use utils.dispatch_models.

ROLE_BACKEND_MAP: Dict[Tuple[str, Optional[str]], Tuple[str, str]] = {
    # (role, specialization)                   → (backend,        model)
    ("coder",            None):                 ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("priority-subagent", None):                ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("subagent",         None):                 ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("executor-agent",   "python-coding"):      ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("executor-agent",   "test-writing"):       ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("executor-agent",   None):                 ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("context-agent",    "market-research"):    ("ollama",        "qwen3.5:9b-mlx"),
    ("context-agent",    "m&a-research"):       ("ollama",        "qwen3.5:9b-mlx"),
    ("context-agent",    None):                 ("ollama",        "qwen3.5:9b-mlx"),
    ("verifier-agent",   None):                 ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("crystallizer-agent", None):               ("ollama",        "qwen3.5:9b-mlx"),
    ("architect-agent",  None):                 ("lmstudio-win",  WINDOWS_QWEN_PRIORITY_MODEL),
    ("refiner-agent",    None):                 ("ollama",        "qwen3.5:9b-mlx"),
}


def resolve_role_backend(role: str, specialization: Optional[str] = None) -> Optional[Tuple[str, str]]:
    """Return (backend, model) for a given role + specialization, or None if not in map.

    Looks up specific specialization first, then falls back to (role, None) default.
    """
    specific = ROLE_BACKEND_MAP.get((role, specialization))
    if specific is not None:
        return specific
    if specialization is not None:
        return ROLE_BACKEND_MAP.get((role, None))
    return None


# ── Intent → backend routing table (fallback layer 2) ─────────────────────────
_INTENT_BACKEND_MAP: Dict[str, str] = {
    "code-review":    "codex",
    "debug":          "codex",
    "ml-experiment":  "gemini",
    "research":       "gemini",
    "freeform":       "ollama",
    "echo":           "echo",
    # agy — Antigravity CLI (use when Gemini is offline; same intent surface)
    "agy-research":   "agy",
    "agy-freeform":   "agy",
}


def resolve_backend(spec: Any) -> str:
    """Resolve backend using priority order from § 5.2.

    1. backend_hint — explicit override (highest priority when non-empty/non-auto)
    2. role + specialization → ROLE_BACKEND_MAP
    3. intent → _INTENT_BACKEND_MAP (fallback)
    4. "echo" — catch-all default
    """
    # Explicit override (highest priority when set)
    hint = getattr(spec, "backend_hint", None)
    if hint and hint not in {"auto", None, ""}:
        return hint

    # Role-based lookup
    role = getattr(spec, "role", None)
    specialization = getattr(spec, "specialization", None)
    if role:
        result = resolve_role_backend(role, specialization)
        if result is not None:
            return result[0]   # backend name

    # Intent fallback
    return _INTENT_BACKEND_MAP.get(getattr(spec, "intent", ""), "echo")


# ── Worker implementations ────────────────────────────────────────────────────

async def _echo_worker(spec: Any) -> dict:
    """Smoke-test / stub worker — returns the prompt as its own output.

    Used by: test_supervisor_smoke.py, any job with backend_hint='echo'.
    """
    await asyncio.sleep(0)   # yield to event loop; instant success
    return {
        "backend": "echo",
        "intent": getattr(spec, "intent", ""),
        "output": f"[echo] {getattr(spec, 'prompt', '')}",
        "tokens": 0,
    }


@asynccontextmanager
async def _local_request(engine: str, model: str, url: str) -> AsyncIterator[None]:
    """The gate slot for one worker request. A refusal here comes before anything is sent, and says so."""
    from orchestrator.dispatch_guard import NotSent
    from perpetua_tools import local_model_gate

    entered = False
    try:
        async with local_model_gate.local_slot_async(engine, model, url):
            entered = True
            yield
    except local_model_gate.LocalModelRefused as exc:
        if entered:
            raise
        raise NotSent(str(exc)) from exc


async def _ollama_mac_worker(spec: Any) -> dict:
    """Mac Ollama worker — POST /api/chat.

    Model instantiation rules:
      - POST /api/chat endpoint, never ``ollama run``.
      - 1 active model per host at a time among callers of perpetua_tools.local_model_gate, enforced on macOS
        only. A program that calls an engine directly is not coordinated by it.
      - Default endpoint: http://localhost:11434/api/chat
    """
    import httpx

    from utils.dispatch_models import resolve_dispatch_model

    endpoint = "http://localhost:11434/api/chat"
    metadata = getattr(spec, "metadata", {}) or {}
    model = resolve_dispatch_model(
        "ollama-mac",
        metadata,
        role=getattr(spec, "role", None),
        specialization=getattr(spec, "specialization", None),
    )
    prompt = getattr(spec, "prompt", "")
    timeout = float(_get_constraint(spec, "max_seconds", 120))

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
    }
    async with _local_request("ollama", model, endpoint):
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(endpoint, json=payload)
            resp.raise_for_status()
            data = resp.json()

    return {
        "backend": "ollama-mac",
        "model": model,
        "output": data.get("message", {}).get("content", ""),
        "tokens": data.get("eval_count", 0),
    }


async def _lmstudio_mac_worker(spec: Any) -> dict:
    """Mac LM Studio worker — POST /v1/chat/completions (OpenAI-compatible).

    Default endpoint: http://localhost:1234/v1/chat/completions
    Use this for Mac-tier local models (e.g., qwen3.5-9b-mlx).

    Anti-mirror: always sends an explicit ``model`` id (never ``""``). See
    ``utils.dispatch_models`` and ``config/model_hardware_policy.yml``.
    This is a thinking model — set max_tokens ≥ 500 in constraints.
    """
    import httpx

    from utils.dispatch_models import resolve_dispatch_model

    endpoint = "http://localhost:1234/v1/chat/completions"
    metadata = getattr(spec, "metadata", {}) or {}
    model = resolve_dispatch_model(
        "lmstudio-mac",
        metadata,
        role=getattr(spec, "role", None),
        specialization=getattr(spec, "specialization", None),
    )
    prompt = getattr(spec, "prompt", "")
    timeout = float(_get_constraint(spec, "max_seconds", 120))
    max_tokens = int(_get_constraint(spec, "max_tokens", 2048))

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
    }
    async with _local_request("lm-studio", model, endpoint):
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(endpoint, json=payload)
            resp.raise_for_status()
            data = resp.json()

    return {
        "backend": "lmstudio-mac",
        "model": model,
        "output": data["choices"][0]["message"]["content"],
        "tokens": data.get("usage", {}).get("completion_tokens", 0),
    }


async def _run_dangerous_cli_subprocess(
    spec: Any,
    cmd: list[str],
    backend: str,
    **spawn_kwargs: Any,
) -> dict:
    """Spawn a direct CLI child, register it with the supervisor, and collect output.

    ``cmd[0]`` is resolved to an absolute path and argv-checked on Windows
    (see ``orchestrator.cli_launch``) and started via ``spawn_cli`` (Job Object on
    Windows); on timeout the job is killed and the containment status (plus the
    job-scope note on Windows) is appended to the error text.
    """
    from orchestrator.supervisor import (
        CONTAINMENT_TIMEOUT_SECONDS,
        current_orchestration_supervisor,
        wait_process_exit,
    )

    from orchestrator.cli_launch import (
        WinExecError,
        containment_note,
        prepare_cli_command,
        spawn_cli,
        terminate_cli_tree,
    )

    _refuse_cloud_when_offline(backend)
    timeout = float(_get_constraint(spec, "max_seconds", 300))
    job_id = getattr(spec, "job_id", "")
    try:
        # Windows: absolute executable (never cwd/bare name) + cmd-shim arg check.
        cmd = prepare_cli_command(cmd)
    except WinExecError as exc:
        raise RuntimeError(f"{backend} launch refused: {exc}") from exc
    # Shield creation so a cancel during create_subprocess_exec still registers
    # the direct child for supervisor containment (narrow race window).
    creation = asyncio.create_task(
        spawn_cli(cmd, **spawn_kwargs)
    )
    cancelled_during_creation = False
    try:
        proc = await asyncio.shield(creation)
    except asyncio.CancelledError:
        cancelled_during_creation = True
        proc = await creation

    sup = current_orchestration_supervisor()
    if sup is not None and job_id:
        sup.note_child(job_id, proc)
    cancelled = cancelled_during_creation
    try:
        if cancelled_during_creation:
            # Retain registration; supervisor containment terminates and records.
            raise asyncio.CancelledError() from None
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.CancelledError:
        # communicate() can set returncode before the pipe reads finish.
        # Keep the mapping so containment does not record in-process.
        cancelled = True
        raise
    except asyncio.TimeoutError:
        status = await terminate_cli_tree(proc, CONTAINMENT_TIMEOUT_SECONDS)
        await wait_process_exit(proc, CONTAINMENT_TIMEOUT_SECONDS)
        raise RuntimeError(
            f"{backend} worker timed out after {timeout}s{containment_note(status)}"
        ) from None
    finally:
        if (
            not cancelled
            and proc.returncode is not None
            and sup is not None
            and job_id
        ):
            sup.clear_child(job_id, proc)

    if proc.returncode != 0:
        from perpetua_tools.cloud_accounts import CliExitError

        error = stderr.decode(errors="replace")
        raise CliExitError(f"{backend} exited {proc.returncode}: {error[:500]}", error)

    return {
        "backend": backend,
        "output": stdout.decode(errors="replace").strip(),
        "returncode": proc.returncode,
    }


def _refuse_cloud_when_offline(backend: str) -> None:
    """Stop before anything is sent when ORAMASYS_OFFLINE=1."""
    from orchestrator.dispatch_guard import NotSent
    from orchestrator.frugality_router import is_offline_mode

    if is_offline_mode():
        raise NotSent(f"ORAMASYS_OFFLINE=1: {backend} is a cloud service")


def _refused_folder(folder: Path) -> bool:
    """True for home, anything above it, a root, an OS folder, or a dot-folder directly under home."""
    home = Path.home().resolve()
    if folder == folder.parent or home.is_relative_to(folder):
        return True
    if folder.is_relative_to(home):
        first = folder.relative_to(home).parts[0]
        return first.startswith(".") or (sys.platform == "darwin" and first == "Library")
    if sys.platform == "win32":
        names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
        system = [os.environ[n] for n in names if os.environ.get(n)]
    else:
        system = ["/bin", "/sbin", "/usr", "/etc", "/boot", "/dev", "/proc", "/sys", "/lib", "/lib64",
                  "/System", "/Library", "/private/etc"]
        if folder == Path("/var").resolve():  # macOS keeps temporary folders below /var
            return True
    return any(folder.is_relative_to(Path(p).resolve()) for p in system)


def _job_folder(spec: Any) -> str:
    """The folder a CLI worker may work in: ``metadata["workdir"]``, else a new one for this job.

    ``dispatch_scope`` is a claim namespace, not a path, so it is not used here. A given folder that
    is not acceptable is refused (``NotSent``), never replaced.
    """
    from orchestrator.dispatch_guard import NotSent

    workdir = (getattr(spec, "metadata", None) or {}).get("workdir")
    if workdir not in (None, ""):
        if not isinstance(workdir, str) or not Path(workdir).is_absolute():
            raise NotSent("workdir must be an absolute path")
        folder = Path(workdir).resolve()
        if not folder.is_dir() or _refused_folder(folder):
            raise NotSent("workdir must be an existing folder outside home's dot-folders, "
                          "and not home, a folder above it, a root or an OS folder")
        return str(folder)
    name = re.sub(r"[^A-Za-z0-9_-]", "_", str(getattr(spec, "job_id", "") or "job"))
    folder = Path(os.environ.get("PT_STATE_DIR") or ".state").resolve() / "workspaces" / name
    folder.mkdir(parents=True, exist_ok=True)
    return str(folder)


def _require_output(result: dict, backend: str) -> dict:
    """An agent CLI that exits 0 and says nothing has not done the job."""
    if not str(result.get("output") or "").strip():
        raise RuntimeError(f"{backend} exited 0 with no output")
    return result


async def _codex_account_call(spec: Any) -> dict:
    """``codex exec`` on the account login, sandboxed to writes in the job's folder.

    The sandbox also lets it write to the system temp folder.
    """
    from perpetua_tools.cloud_accounts import account_env

    folder = _job_folder(spec)
    with tempfile.TemporaryDirectory() as scratch:
        last = Path(scratch) / "last-message.txt"
        cmd = [
            "codex", "exec",
            "--sandbox", "workspace-write",
            # The user's own Codex settings may allow it. Not a hard block on Windows (see SECURITY.md).
            "-c", "sandbox_workspace_write.network_access=false",
            "--skip-git-repo-check",
            "--ephemeral",
            "-C", folder,
            "-o", str(last),
            "--", getattr(spec, "prompt", ""),
        ]
        result = await _run_dangerous_cli_subprocess(spec, cmd, "codex", cwd=folder, env=account_env())
        if last.is_file():
            result["output"] = last.read_text(encoding="utf-8", errors="replace").strip()
    return {**_require_output(result, "codex"), "workdir": folder}


async def _agy_account_call(spec: Any) -> dict:
    """``agy --print`` on the account login, without --dangerously-skip-permissions.

    It still needs PT_ALLOW_DANGEROUS_CLI_WORKERS=1: ``agy --sandbox`` does not limit file
    writes to the job's folder, and it writes without asking for approval.
    """
    from orchestrator.dangerous_workers import assert_dangerous_cli_worker_allowed
    from perpetua_tools.cloud_accounts import account_env

    assert_dangerous_cli_worker_allowed("agy")

    folder = _job_folder(spec)
    cmd = ["agy", "--sandbox", "--disable-slash-commands", "--print", getattr(spec, "prompt", "")]
    result = await _run_dangerous_cli_subprocess(spec, cmd, "agy", cwd=folder, env=account_env())
    return {**_require_output(result, "agy"), "workdir": folder}


async def _codex_worker(spec: Any) -> dict:
    """Codex CLI worker: headless and sandboxed, so it needs no dangerous-workers switch."""
    return await _codex_account_call(spec)


async def run_cloud_coder(spec: Any, through: Callable[..., Awaitable[dict]] | None = None) -> dict:
    """Coding in the cloud on signed-in accounts: wandb, then antigravity, then codex.

    ``through(backend, model, effect)`` runs one attempt; the supervisor uses it so policy and the
    dispatch guard see the real backend before anything is sent. A choice that is not ready, that
    policy refuses, or that fails for a sign-in or quota reason is skipped. Any other failure stops
    the job, because the work may already have been done. Perplexity and Anthropic have no PT
    worker, so this never spends their keys.
    """
    from orchestrator.dispatch_guard import NotSent
    from perpetua_tools import cloud_accounts

    _refuse_cloud_when_offline("cloud-coder")
    if (getattr(spec, "metadata", None) or {}).get("privacy_critical"):
        raise NotSent("privacy_critical jobs are not sent to a cloud coder")
    prompt = getattr(spec, "prompt", "")
    skipped: list[str] = []
    attempted = False

    async def attempt(backend: str) -> dict:
        if backend == "wandb":
            return await cloud_accounts.call_wandb(
                prompt,
                max_tokens=int(_get_constraint(spec, "max_tokens", 4096)),
                timeout=float(_get_constraint(spec, "max_seconds", 300)),
            )
        return await (_agy_account_call if backend == "antigravity" else _codex_account_call)(spec)

    for backend in cloud_accounts.ACCOUNT_BACKENDS:
        ready, reason = await asyncio.to_thread(cloud_accounts.check_backend, backend)
        if ready:
            started = False

            async def effect(backend: str = backend) -> dict:
                nonlocal started
                started = True
                return await attempt(backend)

            try:
                if through is None:
                    result = await effect()
                else:
                    result = await through(
                        "agy" if backend == "antigravity" else backend,
                        cloud_accounts.wandb_model() if backend == "wandb" else None,
                        effect,
                    )
                return {**result, "skipped": skipped}
            except PermissionError as exc:
                if started:  # the CLI or the system refused, not the policy
                    raise
                reason = f"policy refused: {exc}"
            except NotSent as exc:
                if not attempted:
                    raise
                raise RuntimeError(f"{exc} (after: {'; '.join(skipped)})") from exc
            except cloud_accounts.CloudUnavailable as exc:
                attempted, reason = True, str(exc)
            except cloud_accounts.CliExitError as exc:
                if not cloud_accounts.is_auth_or_quota_failure(exc, prompt):
                    raise
                attempted, reason = True, "sign-in or quota refused"
        _log.warning("cloud-coder: skipping %s: %s", backend, reason)
        skipped.append(f"{backend}: {reason}")
    message = "no cloud account could take the job (" + "; ".join(skipped) + ")"
    raise (RuntimeError if attempted else NotSent)(message)


async def _cloud_coder_worker(spec: Any) -> dict:
    """``cloud-coder`` outside the supervisor's per-account guard."""
    return await run_cloud_coder(spec)


async def _gemini_worker(spec: Any) -> dict:
    """Gemini CLI worker — requires --yolo for non-interactive dispatch.

    SKILL.md rule: always pass --yolo before -p; without it the subprocess
    hangs on the first tool-prompt gate (confirmed 2026-05-08 session).

    B2-ai-cli-mcp.md patterns:
      - File-system-first: if spec.prompt references a file path, Gemini writes
        its result to disk; the MCP response is a status + file path, not content.
      - stdin=DEVNULL prevents interactive hangs.
    """
    from orchestrator.dangerous_workers import assert_dangerous_cli_worker_allowed

    assert_dangerous_cli_worker_allowed("gemini")
    prompt = getattr(spec, "prompt", "")
    cmd = ["gemini", "--yolo", "-p", prompt]
    return await _run_dangerous_cli_subprocess(spec, cmd, "gemini")


async def _agy_worker(spec: Any) -> dict:
    """Antigravity CLI worker — replaces Gemini CLI for non-interactive dispatch.

    Requires PT_ALLOW_DANGEROUS_CLI_WORKERS=1 and runs
    ``agy --dangerously-skip-permissions -p <prompt>`` (headless, no gate).
    stdin=DEVNULL prevents interactive hangs.
    """
    from orchestrator.dangerous_workers import assert_dangerous_cli_worker_allowed

    assert_dangerous_cli_worker_allowed("agy")
    prompt = getattr(spec, "prompt", "")
    cmd = ["agy", "--dangerously-skip-permissions", "-p", prompt]
    return _require_output(await _run_dangerous_cli_subprocess(spec, cmd, "agy"), "agy")


async def _ollama_worker(spec: Any) -> dict:
    """Canonical Ollama worker (first-class Mac backend).

    Uses POST /api/chat at localhost:11434. Always prefer this over lmstudio-mac
    for Mac-affinity roles. See CLAUDE.md § 0 hardware routing invariants.
    """
    return await _ollama_mac_worker(spec)


async def _lmstudio_win_worker(spec: Any) -> dict:
    """Windows LM Studio worker — POST /v1/chat/completions via LM Link (LAN).

    Endpoint resolution (in priority order):
      1. ``spec.metadata["_win_endpoint"]`` — pre-probed URL injected by
         ``OrchestrationSupervisor._dispatch()`` so the dispatcher and the
         worker always hit the same host.
      2. ``LM_STUDIO_WIN_ENDPOINTS`` env var — fallback when the worker is
         called directly (not via the supervisor dispatch path).  In that case
         the worker probes the pool itself, identical to the old behaviour.

    GPU lock: one heavy model at a time (enforced in LMStudioWinBackend; here
    the worker trusts the caller to serialize via the backend class).

    Model: qwen3.5-27b-claude-4.6-opus-reasoning-distilled-v2 (default).
    """
    import os
    import httpx
    import logging

    from orchestrator.connectivity import offline_blocks_url
    from orchestrator.dispatch_guard import NotSent

    _log = logging.getLogger(__name__)

    from utils.dispatch_models import resolve_dispatch_model

    metadata: dict = getattr(spec, "metadata", {}) or {}
    model = resolve_dispatch_model(
        "lmstudio-win",
        metadata,
        role=getattr(spec, "role", None),
        specialization=getattr(spec, "specialization", None),
        target_platform="win",
    )
    prompt = getattr(spec, "prompt", "")
    timeout = float(_get_constraint(spec, "max_seconds", 300))
    max_tokens = int(_get_constraint(spec, "max_tokens", 4096))

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
    }

    from utils.model_endpoint_url import (
        ModelEndpointPolicyError,
        parse_model_endpoint_list,
        redact_endpoint_for_log,
        validate_model_endpoint_url,
    )

    # ── Endpoint resolution ──────────────────────────────────────────────────
    # Priority 1: dispatcher already probed and selected an endpoint.
    pre_probed = metadata.get("_win_endpoint")
    if pre_probed:
        endpoint = validate_model_endpoint_url(str(pre_probed))
        if offline_blocks_url(endpoint):
            raise NotSent("ORAMASYS_OFFLINE=1: the Windows LM Studio host is not local")
        _log.debug(
            "lmstudio-win: using pre-probed endpoint %s",
            redact_endpoint_for_log(endpoint),
        )
    else:
        # Priority 2: direct invocation — probe LM_STUDIO_WIN_ENDPOINTS ourselves.
        raw_endpoints = os.getenv("LM_STUDIO_WIN_ENDPOINTS", "REQUIRED_SET_IN_ENV")
        try:
            candidates = parse_model_endpoint_list(raw_endpoints)
        except ModelEndpointPolicyError as exc:
            raise RuntimeError(f"LM_STUDIO_WIN_ENDPOINTS policy violation: {exc}") from exc
        if not candidates:
            raise RuntimeError(
                "LM_STUDIO_WIN_ENDPOINTS is not set. "
                "Set it to the Windows LM Studio URL, e.g. http://127.0.1.1:1234"
            )
        candidates = [c for c in candidates if not offline_blocks_url(c)]
        if not candidates:
            raise NotSent("ORAMASYS_OFFLINE=1: no Windows LM Studio host is local")
        endpoint = None
        async with httpx.AsyncClient(timeout=5.0) as probe_client:
            for candidate in candidates:
                try:
                    r = await probe_client.get(f"{candidate}/v1/models")
                    if r.status_code < 400:
                        endpoint = candidate
                        break
                except Exception as exc:
                    _log.warning(
                        "win_coder_pool: %s offline (%s), trying next",
                        redact_endpoint_for_log(candidate),
                        exc,
                    )
        if endpoint is None:
            raise RuntimeError(
                f"No Windows coder available in pool ({len(candidates)} endpoints). "
                "Ensure LM Studio is running and a model is loaded."
            )

    # ── Request ──────────────────────────────────────────────────────────────
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{endpoint}/v1/chat/completions", json=payload)
        resp.raise_for_status()
        data = resp.json()

    return {
        "backend": "lmstudio-win",
        "model": model,
        "output": data["choices"][0]["message"]["content"],
        "tokens": data.get("usage", {}).get("completion_tokens", 0),
    }


# ── Registry ──────────────────────────────────────────────────────────────────
WORKER_REGISTRY: Dict[str, Callable[[Any], Awaitable[dict]]] = {
    "echo":           _echo_worker,
    "ollama":         _ollama_worker,       # canonical Mac Ollama (first-class)
    "ollama-mac":     _ollama_mac_worker,   # alias kept for backward compat
    "lmstudio-mac":   _lmstudio_mac_worker,
    "lmstudio-win":   _lmstudio_win_worker, # Windows via LM Link (LAN)
    "codex":          _codex_worker,
    "gemini":         _gemini_worker,
    "agy":            _agy_worker,          # Antigravity CLI (replaces Gemini when offline)
    "cloud-coder":    _cloud_coder_worker,  # signed-in cloud accounts, in order
}
