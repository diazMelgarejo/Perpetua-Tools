"""D17 phase 1: an opt-in, in-process replay of an answer whose claim already succeeded."""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from orchestrator import worker_registry
from orchestrator.dispatch_guard import DispatchGuard, DispatchPolicy, DispatchRequest, DuplicateDispatch
from orchestrator.supervisor import JobSpec, JobStatus, OrchestrationSupervisor

SETTINGS = ("PT_RESULT_CACHE", "PT_RESULT_CACHE_BACKENDS", "PT_RESULT_CACHE_TTL_SECONDS",
            "PT_RESULT_CACHE_MAX_ENTRIES")
SECRET = "sk-" + "a" * 24


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Start with the cache unset, no LAN probe and a private state directory."""
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PT_STATE_DIR", str(tmp_path))

    async def no_windows() -> None:
        """No reachable pool unless a test says so."""
        return None

    async def same(self: object, spec: JobSpec) -> JobSpec:
        """No memory store."""
        return spec

    monkeypatch.setattr(OrchestrationSupervisor, "_get_reachable_windows_coder", staticmethod(no_windows))
    monkeypatch.setattr(OrchestrationSupervisor, "_inject_memory_context", same)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[JobSpec]:
    """Replace the provider workers with one that records what reached it."""
    seen: list[JobSpec] = []

    async def worker(spec: JobSpec) -> dict:
        """Answer without any I/O."""
        seen.append(spec)
        return {"backend": "fixture", "output": f"answer {len(seen)}", "tokens": 1}

    for name in ("ollama", "lmstudio-win", "codex"):
        monkeypatch.setitem(worker_registry.WORKER_REGISTRY, name, worker)
    return seen


def _spec(**changes: object) -> JobSpec:
    """One ordinary local job with a synthetic model."""
    fields: dict = {"job_id": "job-a", "prompt": "review this", "intent": "freeform",
                    "backend_hint": "ollama", "metadata": {"model": "fixture-model"}}
    fields.update(changes)
    return JobSpec(**fields)


def _on(monkeypatch: pytest.MonkeyPatch, state: Path, **kwargs: object) -> OrchestrationSupervisor:
    """A supervisor with the cache enabled."""
    monkeypatch.setenv("PT_RESULT_CACHE", "1")
    return OrchestrationSupervisor(state, **kwargs)


def _run(supervisor: OrchestrationSupervisor, spec: JobSpec) -> dict:
    return asyncio.run(supervisor._dispatch(spec))


def test_off_by_default_builds_nothing_and_refuses_duplicates(tmp_path: Path, calls: list) -> None:
    supervisor = OrchestrationSupervisor(tmp_path)
    assert supervisor._result_cache is None
    assert "replayed" not in _run(supervisor, _spec())
    with pytest.raises(DuplicateDispatch):
        _run(supervisor, _spec())
    assert len(calls) == 1


def test_replay_returns_a_marked_copy_without_a_second_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    supervisor = _on(monkeypatch, tmp_path)
    first = _run(supervisor, _spec())
    second = _run(supervisor, _spec(job_id="job-b", session_id="other"))
    assert second == {**first, "replayed": True}
    second["output"] = "changed by a caller"
    assert _run(supervisor, _spec())["output"] == "answer 1"
    assert len(calls) == 1


def test_authorization_is_checked_before_a_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    allowed = [True]
    supervisor = _on(monkeypatch, tmp_path,
                     dispatch_policy=lambda request: DispatchPolicy(allowed=allowed[0], reason="revoked"))
    _run(supervisor, _spec())
    allowed[0] = False
    with pytest.raises(PermissionError, match="revoked"):
        _run(supervisor, _spec())
    assert len(calls) == 1


def test_expiry_gives_duplicate_not_a_second_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    now = [100.0]
    monkeypatch.setenv("PT_RESULT_CACHE_TTL_SECONDS", "10")
    supervisor = _on(monkeypatch, tmp_path)
    supervisor._result_cache.clock = lambda: now[0]
    _run(supervisor, _spec())
    now[0] = 109.0
    assert _run(supervisor, _spec())["replayed"] is True
    now[0] = 110.0  # a replay must not have extended the entry
    with pytest.raises(DuplicateDispatch):
        _run(supervisor, _spec())
    assert len(calls) == 1


@pytest.mark.parametrize("outcome", ["failed-result", "raised", "started"])
def test_claims_that_did_not_succeed_always_raise(tmp_path: Path, outcome: str) -> None:
    guard = DispatchGuard(tmp_path)
    request = DispatchRequest(scope="a", provider="ollama", model="fixture-model", goal="g", prompt="p")
    hooked: list[str] = []

    def replay() -> dict:
        hooked.append("asked")
        return {"output": "stale"}

    async def effect() -> dict:
        if outcome == "raised":
            raise RuntimeError("ack lost")
        if outcome == "started":
            with pytest.raises(DuplicateDispatch):
                await guard.execute(request, effect, replay=replay)
        return {"status": "failed"}

    if outcome == "raised":
        with pytest.raises(RuntimeError, match="ack lost"):
            asyncio.run(guard.execute(request, effect))
    else:
        asyncio.run(guard.execute(request, effect))
    with pytest.raises(DuplicateDispatch):
        asyncio.run(guard.execute(request, effect, replay=replay))
    assert hooked == []


def test_a_failing_replay_hook_is_a_miss(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    guard = DispatchGuard(tmp_path)
    request = DispatchRequest(scope="a", provider="ollama", model="fixture-model", goal="g", prompt="p")

    async def effect() -> dict:
        return {"ok": True}

    def broken() -> dict:
        raise KeyError("private words")

    asyncio.run(guard.execute(request, effect))
    with pytest.raises(DuplicateDispatch):
        asyncio.run(guard.execute(request, effect, replay=broken))
    assert "KeyError" in caplog.text and "private words" not in caplog.text


@pytest.mark.parametrize("changes", [
    {"constraints": {"max_tokens": 9}},
    {"metadata": {"model": "fixture-model-2"}},
    {"metadata": {"model": "fixture-model", "temperature": 1}},
    {"prompt": "review that"},
])
def test_changed_request_never_gets_the_old_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list, changes: dict
) -> None:
    supervisor = _on(monkeypatch, tmp_path)
    _run(supervisor, _spec())
    try:
        result = _run(supervisor, _spec(**changes))
    except DuplicateDispatch:
        return  # same claim, different routed request: a miss
    assert result["output"] == "answer 2"  # a new claim, so an ordinary first call


def test_grown_memory_context_still_replays_the_same_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    """Every finished job adds to memory, so a key with that context would never match again."""
    context = ["one"]

    async def inject(self: object, spec: JobSpec) -> JobSpec:
        return spec.model_copy(update={"prompt": f"[{context[0]}] {spec.prompt}"})

    monkeypatch.setattr(OrchestrationSupervisor, "_inject_memory_context", inject)
    supervisor = _on(monkeypatch, tmp_path)
    _run(supervisor, _spec())
    context[0] = f"two, mail person@example.invalid, {SECRET}"  # unrelated memory must not block it either
    assert _run(supervisor, _spec()) == {"backend": "fixture", "output": "answer 1", "tokens": 1, "replayed": True}
    assert len(calls) == 1


def test_a_secret_from_memory_in_the_answer_is_not_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    async def inject(self: object, spec: JobSpec) -> JobSpec:
        return spec.model_copy(update={"prompt": f"[{SECRET}] {spec.prompt}"})

    async def echoes(spec: JobSpec) -> dict:
        calls.append(spec)
        return {"output": spec.prompt}

    monkeypatch.setattr(OrchestrationSupervisor, "_inject_memory_context", inject)
    monkeypatch.setitem(worker_registry.WORKER_REGISTRY, "ollama", echoes)
    supervisor = _on(monkeypatch, tmp_path)
    _run(supervisor, _spec())
    with pytest.raises(DuplicateDispatch):
        _run(supervisor, _spec())
    assert len(calls) == 1


@pytest.mark.parametrize("changes", [
    {"prompt": f"use {SECRET}"},
    {"constraints": {"note": "mail person@example.invalid"}},
    {"metadata": {"model": "fixture-model", "token": "abc"}},
    {"metadata": {"model": "fixture-model", "privacy_critical": True}},
    {"metadata": {"model": "fixture-model", "opaque": object()}},
    {"metadata": {"model": "fixture-model", "pair": (1, 2)}},
    {"backend_hint": "codex", "metadata": {}},
])
def test_requests_that_are_never_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list, changes: dict
) -> None:
    supervisor = _on(monkeypatch, tmp_path)
    try:
        _run(supervisor, _spec(**changes))
    except PermissionError:
        return  # refused before any effect, so there is nothing to cache
    with pytest.raises(DuplicateDispatch):
        _run(supervisor, _spec(**changes))
    assert len(calls) == 1


def test_an_unattested_cli_backend_is_cached_only_when_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    monkeypatch.setenv("PT_RESULT_CACHE_BACKENDS", "codex")
    supervisor = _on(monkeypatch, tmp_path)
    _run(supervisor, _spec(backend_hint="codex", metadata={}))
    assert _run(supervisor, _spec(backend_hint="codex", metadata={}))["replayed"] is True
    assert len(calls) == 1


@pytest.mark.parametrize("result", [
    {"output": SECRET},
    {"status": "failed"},
    {"ok": False},
    {"status": "truncated"},
    {"output": "a", "truncated": True},
    {"output": "a", "finish_reason": "length"},
    {"status": "ok", "skill_envelope": {}},
    {"output": "x" * (2 * 1024 * 1024)},
    {"output": object()},
    {"output": float("nan")},
    "not a dict",
])
def test_answers_that_are_never_stored(result: object) -> None:
    from orchestrator.result_cache import ResultCache

    cache = ResultCache()
    cache.put("k", result, "fixture-model")
    assert cache.get("k") is None


def test_least_recently_used_entry_leaves_and_purges_work() -> None:
    from orchestrator.result_cache import ResultCache

    cache = ResultCache(max_entries=2)
    cache.put("a", {"output": "a"}, "one")
    cache.put("b", {"output": "b"}, "two")
    assert cache.get("a")
    cache.put("c", {"output": "c"}, "two")
    assert cache.get("b") is None and cache.get("a")
    cache.purge("a")
    assert cache.get("a") is None and cache.get("c")
    cache.put("a", {"output": "a"}, "one")
    cache.purge_model("two")
    assert cache.get("c") is None and cache.get("a")
    cache.purge_all()
    assert cache.get("a") is None


def test_threads_share_the_bound() -> None:
    from orchestrator.result_cache import ResultCache

    cache = ResultCache(max_entries=8)
    errors: list[BaseException] = []

    def work(n: int) -> None:
        try:
            for i in range(200):
                cache.put(f"{n}-{i}", {"output": str(i)}, "m")
                cache.get(f"{n}-{i - 1}")
                cache.purge_model("other")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and len(cache._entries) == 8


def test_concurrent_tasks_call_the_provider_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    supervisor = _on(monkeypatch, tmp_path)

    async def slow(spec: JobSpec) -> dict:
        calls.append(spec)
        await asyncio.sleep(0.05)  # keep the claim ``started`` while the second task arrives
        return {"output": "one"}

    monkeypatch.setitem(worker_registry.WORKER_REGISTRY, "ollama", slow)

    async def both() -> list:
        return await asyncio.gather(supervisor._dispatch(_spec()), supervisor._dispatch(_spec()),
                                    return_exceptions=True)

    results = asyncio.run(both())
    assert len(calls) == 1
    assert sorted(type(item).__name__ for item in results) == ["DuplicateDispatch", "dict"]


def test_cancellation_in_flight_still_leaves_an_unknown_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = _on(monkeypatch, tmp_path)

    async def scenario() -> None:
        started = asyncio.Event()

        async def hang(spec: JobSpec) -> dict:
            started.set()
            await asyncio.Event().wait()
            return {}

        monkeypatch.setitem(worker_registry.WORKER_REGISTRY, "ollama", hang)
        task = asyncio.create_task(supervisor._dispatch(_spec()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(DuplicateDispatch):
            await supervisor._dispatch(_spec())

    asyncio.run(scenario())
    assert not supervisor._result_cache._entries


def test_a_new_process_with_an_old_succeeded_claim_still_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    _run(_on(monkeypatch, tmp_path), _spec())
    with pytest.raises(DuplicateDispatch):
        _run(OrchestrationSupervisor(tmp_path), _spec())
    assert len(calls) == 1


def test_windows_replay_names_no_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    url = ["http://pool-a.invalid:9"]

    async def reachable() -> str:
        return url[0]

    monkeypatch.setattr(OrchestrationSupervisor, "_get_reachable_windows_coder", staticmethod(reachable))
    supervisor = _on(monkeypatch, tmp_path)
    first = _run(supervisor, _spec())
    assert first["routed_to_windows"] is True and first["windows_endpoint"] == url[0]
    url[0] = "http://pool-b.invalid:9"  # another pool member answers the probe now
    second = _run(supervisor, _spec())
    assert second["replayed"] is True
    assert "windows_endpoint" not in second and "routed_to_windows" not in second
    assert len(calls) == 1


def test_replayed_job_writes_the_marker_to_its_result_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list
) -> None:
    supervisor = _on(monkeypatch, tmp_path)

    async def run(spec: JobSpec) -> dict:
        job_id = await supervisor.submit_job(spec)
        await supervisor._active[job_id]
        return await supervisor.get_status(job_id)

    async def both() -> dict:
        await run(_spec(job_id="one"))
        return await run(_spec(job_id="two"))

    status = asyncio.run(both())
    assert status["status"] == JobStatus.SUCCEEDED.value
    assert status["result"]["replayed"] is True
    assert len(calls) == 1


@pytest.mark.parametrize("name,value", [
    ("PT_RESULT_CACHE", "maybe"),
    ("PT_RESULT_CACHE_BACKENDS", "echo"),
    ("PT_RESULT_CACHE_BACKENDS", "ollama,nonsense"),
    ("PT_RESULT_CACHE_BACKENDS", ","),
    ("PT_RESULT_CACHE_TTL_SECONDS", "0"),
    ("PT_RESULT_CACHE_TTL_SECONDS", "inf"),
    ("PT_RESULT_CACHE_TTL_SECONDS", "soon"),
    ("PT_RESULT_CACHE_MAX_ENTRIES", "-1"),
    ("PT_RESULT_CACHE_MAX_ENTRIES", "1.5"),
])
def test_invalid_settings_disable_the_cache_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str, value: str
) -> None:
    monkeypatch.setenv("PT_RESULT_CACHE", "1")
    monkeypatch.setenv(name, value)
    assert OrchestrationSupervisor(tmp_path)._result_cache is None
    assert "result cache disabled" in caplog.text and name in caplog.text
