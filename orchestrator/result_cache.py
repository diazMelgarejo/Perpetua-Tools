"""Opt-in, in-process replay of answers whose dispatch claim already succeeded (decision D17, phase 1).

The cache never claims, releases or renews anything and never causes a provider call. ``DispatchGuard``
asks it only after authorization passed and found a ``succeeded`` claim; every other case, including a
miss, behaves as it does without a cache. Entries live in this process only.

The key covers the claim and the caller's own request, not the memory context added to the prompt. The supervisor
records each finished job to memory, so that context grows after every run; the claim ignores it, and the only
alternative to a replay is ``DuplicateDispatch``. A replay therefore means "what this same dispatch answered", not
"what a new call would answer now". A caller who wants a new answer uses a new ``dispatch_scope``.

Settings, read once when a supervisor is built. It is off by default, and an invalid value disables it:

* ``PT_RESULT_CACHE``: ``1``, ``true``, ``yes`` or ``on`` to enable.
* ``PT_RESULT_CACHE_BACKENDS``: comma list; the default is the local HTTP backends. The CLI backends do not
  attest their model, so they are cached only when named here.
* ``PT_RESULT_CACHE_TTL_SECONDS``: default 3600.
* ``PT_RESULT_CACHE_MAX_ENTRIES``: default 128.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from orchestrator.dispatch_guard import DispatchGuard, DispatchRequest, clearly_successful
from orchestrator.redaction import redact_text, redact_value

_log = logging.getLogger(__name__)

MAX_ANSWER_BYTES = 2 * 1024 * 1024  # the supervisor's result.json ceiling
_DEFAULT_BACKENDS = ("ollama", "ollama-mac", "lmstudio-mac", "lmstudio-win")
_KNOWN_BACKENDS = frozenset(_DEFAULT_BACKENDS) | {"codex", "gemini", "agy"}
_DEFAULT_TTL_SECONDS = 3600.0
_DEFAULT_MAX_ENTRIES = 128
# Correlation ids and endpoints: they differ between identical requests and never reach the model.
_VOLATILE_METADATA = frozenset({"_win_endpoint", "job_id", "session_id", "parent_orchestrator_id"})
_ROUTE_KEYS = frozenset({"routed_to_windows", "windows_endpoint"})


def _canonical(value: Any) -> str:
    """Serialize for identity; raise for anything JSON would silently reshape (tuples, non-string keys)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if json.loads(text) != value:
        raise ValueError("not canonically serializable")
    return text


def _redaction_would_change(value: Any) -> bool:
    text = _canonical(value)  # also catches a secret used as a mapping key
    return redact_value(value) != value or redact_text(text) != text


class ResultCache:
    """Thread-safe bounded LRU of serialized answers with a time limit."""

    def __init__(
        self,
        *,
        max_entries: int = _DEFAULT_MAX_ENTRIES,
        ttl_seconds: float = _DEFAULT_TTL_SECONDS,
        backends: frozenset[str] = frozenset(_DEFAULT_BACKENDS),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self.backends = backends
        self.clock = clock
        self._secret = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[float, str, str]] = OrderedDict()  # key -> expiry, model, JSON

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ResultCache | None":
        """Build from the environment; None when off or when any setting is invalid."""
        env = os.environ if environ is None else environ
        name = "PT_RESULT_CACHE"
        try:
            switch = env.get(name, "").strip().lower()
            if switch in {"", "0", "false", "no", "off"}:
                return None
            if switch not in {"1", "true", "yes", "on"}:
                raise ValueError
            name = "PT_RESULT_CACHE_BACKENDS"
            backends = frozenset(_DEFAULT_BACKENDS)
            raw = env.get(name, "").strip()
            if raw:
                backends = frozenset(part.strip() for part in raw.split(",") if part.strip())
                if not backends or not backends <= _KNOWN_BACKENDS:
                    raise ValueError
            name = "PT_RESULT_CACHE_TTL_SECONDS"
            ttl = float(env.get(name, "").strip() or _DEFAULT_TTL_SECONDS)
            if not math.isfinite(ttl) or ttl <= 0:
                raise ValueError
            name = "PT_RESULT_CACHE_MAX_ENTRIES"
            max_entries = int(env.get(name, "").strip() or _DEFAULT_MAX_ENTRIES)
            if max_entries <= 0:
                raise ValueError
        except ValueError:
            _log.warning("result cache disabled: invalid %s", name)
            return None
        return cls(max_entries=max_entries, ttl_seconds=ttl, backends=backends)

    def key_for(self, request: DispatchRequest, routed: Any) -> str | None:
        """Keyed hash of the claim plus the settings it leaves out; None means this request is not cacheable."""
        try:
            if request.provider not in self.backends or request.privacy_critical:
                return None
            envelope = {
                "backend": request.provider,
                "model": request.model,
                "goal": request.goal,
                "prompt": request.prompt,  # as the caller sent it: memory context is not part of the claim
                "constraints": routed.constraints,
                "role": routed.role,
                "lane": routed.authenticated_lane,  # one lane is never handed another lane's answer
                "extra": {k: v for k, v in (routed.metadata or {}).items() if k not in _VOLATILE_METADATA},
            }
            if _redaction_would_change(envelope):
                return None
            payload = _canonical([request.fingerprint(), envelope])
            return hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        except Exception as exc:  # any doubt is a miss; never log request content
            _log.warning("result cache skipped a request: %s", type(exc).__name__)
            return None

    def get(self, key: str) -> dict[str, Any] | None:
        """A fresh copy of a live entry, or None."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self.clock() >= entry[0]:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
        return json.loads(entry[2])

    def put(self, key: str, result: Any, model: str) -> None:
        """Keep one clearly successful, complete, secret-free answer. Never raises."""
        try:
            if (
                not isinstance(result, dict)
                or not clearly_successful(result)
                or result.get("status") == "truncated"
                or result.get("truncated")
                or result.get("finish_reason") == "length"
                or "skill_envelope" in result
            ):
                return
            answer = {k: v for k, v in result.items() if k not in _ROUTE_KEYS}
            if _redaction_would_change(answer):
                return
            answer["replayed"] = True
            text = json.dumps(answer, ensure_ascii=False, indent=2)  # measured as result.json is written
            if len(text.encode("utf-8")) > MAX_ANSWER_BYTES:
                return
            with self._lock:
                self._entries[key] = (self.clock() + self.ttl_seconds, model, text)
                self._entries.move_to_end(key)
                while len(self._entries) > self.max_entries:
                    self._entries.popitem(last=False)
        except Exception as exc:
            _log.warning("result cache did not store an answer: %s", type(exc).__name__)

    def purge(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def purge_model(self, model: str) -> None:
        with self._lock:
            for key in [k for k, entry in self._entries.items() if entry[1] == model]:
                del self._entries[key]

    def purge_all(self) -> None:
        with self._lock:
            self._entries.clear()

    async def execute(
        self,
        guard: DispatchGuard,
        request: DispatchRequest,
        routed: Any,
        effect: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        """``guard.execute`` with storing and replay. A replay never runs ``effect``, so it extends nothing."""
        key = self.key_for(request, routed)
        if key is None:
            return await guard.execute(request, effect)

        async def stored() -> dict[str, Any]:
            result = await effect()
            self.put(key, result, request.model)  # unreachable for replay until the guard records success
            return result

        return await guard.execute(request, stored, replay=lambda: self.get(key))
