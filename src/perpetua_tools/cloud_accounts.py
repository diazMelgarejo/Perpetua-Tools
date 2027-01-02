"""Cloud choices that use a signed-in account, tried before the services that use up API keys.

Order: W&B Inference, then the Antigravity account (``agy``), then the Codex account (``codex``).
``agy`` needs PT_ALLOW_DANGEROUS_CLI_WORKERS=1: its sandbox does not limit file writes. The
caller applies these only when every local backend is down and ``ORAMASYS_OFFLINE`` is not set.
No function here returns a credential in a status, a reason or a log line.
"""
from __future__ import annotations

import asyncio
import json
import logging
import netrc
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_log = logging.getLogger(__name__)
_REPO_ROOT = Path(__file__).resolve().parents[2]

ACCOUNT_BACKENDS = ("wandb", "antigravity", "codex")
CLI_BACKENDS = frozenset({"antigravity", "codex"})
WANDB_BASE_URL = "https://api.inference.wandb.ai/v1"
_WANDB_HOST = "api.wandb.ai"
_WANDB_KEY_ENV = "DEEPSEEK_V4_FLASH_WANDB"
_CHECK_TIMEOUT_SECONDS = 15
# Child CLIs must use their own sign-in, and need none of this process's secrets.
_SECRET_ENV = re.compile(r"SECRET|TOKEN|APIKEY|(_|^)(KEY|PAT|PASSWORD|PASS|CREDENTIALS|WANDB)$", re.IGNORECASE)
_SIGNED_OUT = re.compile(r"not (logged|signed) ?in|(sign|log) ?in (to|required)|please (sign|log) ?in|unauthenticated", re.IGNORECASE)
_AUTH_OR_QUOTA = re.compile(
    r"401 unauthorized|403 forbidden|not (logged|signed) in|please (log|sign) ?in"
    r"|authentication (failed|required|error)|(token|session|credentials?) (has |is )?expired"
    r"|usage limit|quota (exceeded|exhausted)|rate limit (reached|exceeded)|too many requests"
    r"|resource_exhausted|unauthenticated",
    re.IGNORECASE,
)


class CloudUnavailable(RuntimeError):
    """This choice did no work for a sign-in or quota reason, so the next one may be tried."""


class CliExitError(RuntimeError):
    """A CLI worker exited with an error. ``stderr`` is kept whole for classification."""

    def __init__(self, message: str, stderr: str) -> None:
        super().__init__(message)
        self.stderr = stderr


def is_auth_or_quota_failure(error: CliExitError, prompt: str) -> bool:
    """True when the last lines of a CLI's stderr report a refused sign-in or a used-up allowance.

    The prompt is removed first: CLIs echo it, and its words must not count.
    """
    text = error.stderr.replace(prompt, "") if prompt else error.stderr
    return bool(_AUTH_OR_QUOTA.search("\n".join(text.strip().splitlines()[-8:])))


def account_env() -> dict[str, str]:
    """This process's environment without API keys and tokens."""
    return {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}


# ── W&B Inference ───────────────────────────────────────────────────────────

def _netrc_paths() -> list[Path]:
    """The netrc files ``wandb login`` may have written, in the order they are read."""
    if os.environ.get("NETRC"):
        return [Path(os.environ["NETRC"]).expanduser()]
    paths = [Path.home() / ".netrc"]
    if sys.platform == "win32":
        paths.append(Path.home() / "_netrc")
    return paths


def wandb_credential() -> str | None:
    """The saved ``wandb login`` key, else ``DEEPSEEK_V4_FLASH_WANDB``. Never log the result."""
    for path in _netrc_paths():
        try:
            entry = netrc.netrc(str(path)).authenticators(_WANDB_HOST)
        except (OSError, netrc.NetrcParseError, UnicodeDecodeError):
            continue
        if entry and entry[2]:
            return entry[2]
    return os.environ.get(_WANDB_KEY_ENV) or None


def wandb_model() -> str:
    """The W&B model named in ``config/openclaw-defaults.json``."""
    config = json.loads((_REPO_ROOT / "config" / "openclaw-defaults.json").read_text(encoding="utf-8"))

    def find(node: object) -> str | None:
        if not isinstance(node, dict):
            return None
        wandb = node.get("providers", {}).get("wandb") if isinstance(node.get("providers"), dict) else None
        if wandb:
            return wandb["models"][0]["id"]
        return next((found for found in map(find, node.values()) if found), None)

    model = find(config)
    if not model:
        raise ValueError("config/openclaw-defaults.json names no wandb model")
    return model


def _spend_gate():
    from orchestrator.spend_gate import SpendGate

    return SpendGate()


def check_wandb() -> tuple[bool, str]:
    """A credential is present and the operator's spend guard would admit a request now.

    The key itself is not verified: a refused key is only found when a request is made.
    """
    if not wandb_credential():
        return False, "no wandb login and DEEPSEEK_V4_FLASH_WANDB is not set"
    try:
        wandb_model()
        gate = _spend_gate()
        pre = gate.preflight(0, _CHECK_TIMEOUT_SECONDS)
        if not pre["ok"]:
            return False, f"spend guard refused: {pre['reason']}"
        gate.release(pre["reservation"])
    except Exception as exc:  # noqa: BLE001 - any failure of the guard is a refusal
        return False, f"spend guard unavailable ({type(exc).__name__})"
    return True, "signed in"


def _run_wandb_child(request: dict, timeout: float) -> dict:
    """Run ``wandb_worker.py`` for one request. The key travels on stdin only."""
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().with_name("wandb_worker.py"))],
        input=json.dumps(request, allow_nan=False).encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError("W&B worker failed")
    return json.loads(proc.stdout)


async def call_wandb(prompt: str, *, max_tokens: int, timeout: float) -> dict:
    """One W&B completion behind the spend guard, settling every outcome.

    Raises ``CloudUnavailable`` when nothing was billed and another choice may be tried.
    """
    key = wandb_credential()
    if not key:
        raise CloudUnavailable("no wandb credential")
    model = wandb_model()
    gate = _spend_gate()
    pre = gate.preflight(len(prompt), timeout + 60, max_tokens=max_tokens)
    if not pre["ok"]:
        raise CloudUnavailable(f"spend guard refused: {pre['reason']}")
    reservation = pre["reservation"]
    request = {"api_key": key, "base_url": WANDB_BASE_URL, "timeout": timeout, "model": model,
               "system": "You are a coding assistant.", "user": prompt,
               "temperature": 0.3, "max_tokens": max_tokens}
    input_chars = len(request["system"]) + len(prompt)
    seat = ("cloud-coder", "worker")
    try:
        result = await asyncio.to_thread(_run_wandb_child, request, timeout + 10)
    except OSError:
        gate.release(reservation)
        raise CloudUnavailable("W&B worker failed to start") from None
    except BaseException:
        gate.settle_unknown(reservation, input_chars, "request-failed", *seat)
        raise
    kind = result.get("kind")
    if kind == "not_sent":
        gate.release(reservation)
        raise CloudUnavailable("W&B worker could not initialize")
    if kind == "status" and type(result.get("status")) is int and result["status"] < 500:
        gate.release(reservation)
        if result["status"] in (401, 402, 403, 429):
            raise CloudUnavailable(f"http-{result['status']}")
        raise RuntimeError(f"W&B returned HTTP {result['status']}")
    if kind != "success" or not isinstance(result.get("content"), str):
        gate.settle_unknown(reservation, input_chars, "request-failed", *seat)
        raise RuntimeError("invalid or unavailable W&B response")
    tokens = result.get("completion_tokens") or 0
    output_chars = max(len(result["content"]), tokens * gate.policy["projection"]["chars_per_token"])
    gate.settle(reservation, input_chars, output_chars, "ok", *seat)
    return {"backend": "wandb", "model": model, "output": result["content"], "tokens": tokens}


# ── Account CLIs ────────────────────────────────────────────────────────────

def _which(name: str) -> str | None:
    """Absolute path of *name* on PATH, or None. On Windows the current directory is never used."""
    found = shutil.which(name)
    if found is None or sys.platform != "win32":
        return found
    from orchestrator.cli_launch import prepare_cli_command

    try:
        return prepare_cli_command([name])[0]
    except ValueError:
        return None


def _run_check(cmd: list[str]) -> tuple[int, str]:
    """Run a read-only status command: closed stdin, no API keys, bounded time.

    Output goes to a file, so a grandchild holding a pipe cannot outlast the timeout.
    """
    with tempfile.TemporaryFile() as out:
        code = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
            timeout=_CHECK_TIMEOUT_SECONDS, env=account_env(), check=False,
        ).returncode
        out.seek(0)
        return code, out.read().decode("utf-8", errors="replace")


def _check_cli(name: str, args: list[str]) -> tuple[int, str] | str:
    """The status command's (exit code, output), or the reason it could not run."""
    exe = _which(name)
    if exe is None:
        return f"{name} is not installed"
    try:
        return _run_check([exe, *args])
    except subprocess.TimeoutExpired:
        return f"{name} sign-in check timed out"
    except OSError as exc:
        return f"{name} could not start ({type(exc).__name__})"


def check_antigravity() -> tuple[bool, str]:
    """``agy models`` lists models only for a signed-in account. Nothing runs without the switch."""
    from orchestrator.dangerous_workers import dangerous_cli_workers_enabled

    if not dangerous_cli_workers_enabled():
        return False, "needs PT_ALLOW_DANGEROUS_CLI_WORKERS=1: its sandbox does not limit file writes"
    result = _check_cli("agy", ["models"])
    if isinstance(result, str):
        return False, result
    code, output = result
    if code != 0 or not output.strip() or _SIGNED_OUT.search(output):
        return False, "agy is not signed in"
    return True, "signed in"


def check_codex() -> tuple[bool, str]:
    """Only a ChatGPT account login counts; an API-key login does not."""
    result = _check_cli("codex", ["login", "status"])
    if isinstance(result, str):
        return False, result
    code, output = result
    if code != 0 or "Logged in using ChatGPT" not in output:
        return False, "codex has no account login"
    return True, "signed in"


def check_backend(backend: str) -> tuple[bool, str]:
    """(ready, reason) for one of ``ACCOUNT_BACKENDS``."""
    return {"wandb": check_wandb, "antigravity": check_antigravity, "codex": check_codex}[backend]()


def select_account_backend() -> str | None:
    """The first account that is ready, or None. Each skip is logged with its reason."""
    for backend in ACCOUNT_BACKENDS:
        ready, reason = check_backend(backend)
        if ready:
            _log.info("cloud coder: %s (%s)", backend, reason)
            return backend
        _log.info("cloud coder: skipping %s: %s", backend, reason)
    return None
