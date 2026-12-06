"""When another model holds the host, callers carry on without one: memory search answers from keywords."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from orchestrator import memory_node
from orchestrator.gossip_bus import GossipBus
from perpetua_tools import local_model_gate as gate

ROOT = Path(__file__).resolve().parents[1]
POSTS = re.compile(r"""/api/(generate|chat|embed|embeddings)\b|/v1/(chat/completions|embeddings)\b""")
# These name an endpoint path for a remote provider and never send a request to this host themselves.
PATH_ONLY = {"orchestrator/model_registry.py"}


def busy(*args, **kwargs):
    raise gate.LocalModelBusy("another model is loaded (ollama:chat)", "ollama:chat")


@pytest.fixture()
def host_is_busy(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    asked: list[tuple] = []

    @asynccontextmanager
    async def refuse(engine: str, model: str, url: str):
        asked.append((engine, model, url))
        busy()
        yield

    monkeypatch.setattr(gate, "local_slot_async", refuse)
    monkeypatch.setattr(gate, "local_slot", busy)
    return asked


@pytest.mark.asyncio
async def test_embedding_asks_the_gate_before_any_request(host_is_busy, monkeypatch: pytest.MonkeyPatch) -> None:
    from orchestrator import memory_embed

    def no_network(*args, **kwargs):
        raise AssertionError("no request may be sent when the gate refuses")

    monkeypatch.setattr(memory_embed.httpx, "AsyncClient", no_network)

    with pytest.raises(gate.LocalModelBusy):
        await memory_embed.get_embedding("hello")
    assert host_is_busy[0][:2] == ("ollama", "bge-m3")


@pytest.mark.asyncio
async def test_memory_search_still_answers_from_keywords_when_the_host_is_busy(
    host_is_busy, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Bus:
        async def search(self, query: str, limit: int = 10):
            return [{"row_id": 1, "uuid": "u1", "ts": "t", "event_type": "note", "payload": {"text": "keyword hit"}}]

    class Store:
        async def search(self, vector, limit: int = 10):
            raise AssertionError("the vector store cannot be searched without an embedding")

    async def ready(bus) -> None:
        return None

    monkeypatch.setattr(memory_node, "ensure_gossip_db_ready", ready)
    monkeypatch.setattr("orchestrator.memory_store.lancedb_available", lambda: True)

    hits = await memory_node.retrieve_context("keyword", top_n=3, use_gbrain=False, gossip_bus=Bus(), lance_store=Store())

    assert hits and "keyword hit" in str(hits[0])
    assert host_is_busy, "the vector path must have tried the gate"


@pytest.mark.asyncio
async def test_an_event_skipped_because_the_host_is_busy_stays_pending(
    host_is_busy, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = GossipBus(str(tmp_path / "bus.db"))
    await bus._ensure_initialized()
    with sqlite3.connect(tmp_path / "bus.db") as db:  # the event exists before its embedding is scheduled
        db.execute("INSERT INTO gossip (event_uuid, ts, event_type, payload_json) VALUES ('u1', 1, 'note', '{}')")

    await bus._embed_and_store(1, {"text": "x"})

    assert _statuses(tmp_path / "bus.db") == ["pending"], "a busy host is not a failed embedding"


def test_every_file_that_talks_to_a_model_endpoint_goes_through_the_gate() -> None:
    listed = subprocess.run(["git", "ls-files", "-z", "--", "orchestrator/*.py", "src/*.py", "scripts/*.py",
                             "utils/*.py", "packages/*.py"], cwd=ROOT, capture_output=True, text=True, check=True)
    ungated = []
    for name in listed.stdout.split("\0"):
        path = ROOT / name
        if not name or "/tests/" in f"/{name}" or name in PATH_ONLY or name.endswith("local_model_gate.py"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if POSTS.search(text) and "local_slot" not in text:
            ungated.append(name)
    assert ungated == []


def test_only_the_swap_command_may_change_the_loaded_model() -> None:
    listed = subprocess.run(["git", "grep", "-lE", r"\.swap\(", "--", "orchestrator", "src", "scripts", "utils"],
                            cwd=ROOT, capture_output=True, text=True, check=False).stdout.split()
    users = [name for name in listed if "local_model_gate" in (ROOT / name).read_text(encoding="utf-8")]
    assert users == ["src/perpetua_tools/local_model_gate.py"]


# --------------------------------------------------------------- events the gate refused are embedded later, boundedly


class _Store:
    def __init__(self) -> None:
        self.added: list[int] = []

    async def add(self, *, row_id: int, text: str, embedding: list[float]) -> None:
        self.added.append(row_id)


def _late_holder_after_takeover(db_file: str, lance_file: str, old_claim: str, is_ready, may_write) -> None:
    """Child process: resume a stale claim after takeover and attempt the vector/status writes."""
    from orchestrator.memory_store import EmbeddingStore, _lance_stores

    _lance_stores.clear()
    store = EmbeddingStore(lance_file, dim=4)
    is_ready.set()
    assert may_write.wait(10)
    asyncio.run(store.add(row_id=1, text="late", embedding=[0.1, 0.2, 0.3, 0.4]))
    with sqlite3.connect(db_file) as db:
        db.execute(
            "UPDATE gossip SET embed_status = ? WHERE id = 1 AND embed_status = ?",
            ("failed", old_claim),
        )
        db.commit()


def _bus_with(tmp_path: Path, statuses: list[str], *, age_s: float = 3600) -> GossipBus:
    """A database holding one old event per status, ids 1..n, plus a fresh trigger event as the last row."""
    path = tmp_path / "bus.db"
    bus = GossipBus(str(path))
    asyncio.run(bus._ensure_initialized())
    now = time.time()
    with sqlite3.connect(path) as db:
        for number, status in enumerate([*statuses, "pending"], start=1):
            ts = now if number > len(statuses) else now - age_s
            db.execute("INSERT INTO gossip (event_uuid, ts, event_type, payload_json, embed_status) "
                       "VALUES (?, ?, 'note', '{\"n\": 1}', ?)", (f"u{number}", ts, status))
    return bus


def _statuses(bus_path: Path) -> list[str]:
    with sqlite3.connect(bus_path) as db:
        return [row[0] for row in db.execute("SELECT embed_status FROM gossip ORDER BY id")]


@pytest.fixture()
def embeds(monkeypatch: pytest.MonkeyPatch):
    """An embedder that succeeds ``allowed`` times and is refused by the gate afterwards."""
    state = {"allowed": 10_000, "calls": 0, "dims": []}
    store = _Store()

    async def embed(text: str) -> list[float]:
        state["calls"] += 1
        await asyncio.sleep(0)
        if state["calls"] > state["allowed"]:
            busy()
        return [0.0] * 7

    def get_store(*args, dim=None, **kwargs):
        state["dims"].append(dim)
        return store

    monkeypatch.setattr("orchestrator.memory_embed.get_embedding", embed)
    monkeypatch.setattr("orchestrator.memory_store.get_lance_store", get_store)
    state["store"] = store
    return state


def test_a_success_retries_older_pending_events_and_sizes_the_store_from_the_vector(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, ["pending", "failed", "pending", "embedded"])

    asyncio.run(bus._embed_and_store(5, {"n": 1}))

    assert _statuses(tmp_path / "bus.db") == ["embedded", "failed", "embedded", "embedded", "embedded"]
    assert embeds["store"].added == [5, 1, 3] and set(embeds["dims"]) == {7}


def test_one_success_retries_at_most_one_batch(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, ["pending"] * 25)

    asyncio.run(bus._embed_and_store(26, {"n": 1}))

    assert embeds["calls"] == 21 and _statuses(tmp_path / "bus.db").count("pending") == 5


def test_a_refusal_during_a_retry_ends_it(tmp_path, embeds) -> None:
    embeds["allowed"] = 2
    bus = _bus_with(tmp_path, ["pending"] * 4)

    asyncio.run(bus._embed_and_store(5, {"n": 1}))

    assert embeds["calls"] == 3
    assert _statuses(tmp_path / "bus.db") == ["embedded", "pending:1", "pending", "pending", "embedded"]


def test_a_refused_event_starts_no_retry(tmp_path, embeds) -> None:
    embeds["allowed"] = 0
    bus = _bus_with(tmp_path, ["pending"] * 4)

    asyncio.run(bus._embed_and_store(5, {"n": 1}))

    assert embeds["calls"] == 1 and _statuses(tmp_path / "bus.db") == ["pending"] * 5


def test_a_recent_pending_event_is_left_to_whoever_is_embedding_it(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, ["pending"] * 3, age_s=60)

    asyncio.run(bus._embed_and_store(4, {"n": 1}))

    assert embeds["calls"] == 1


def test_two_processes_never_retry_the_same_event_and_an_abandoned_claim_is_taken_over(tmp_path, embeds) -> None:
    abandoned = f"retrying:{int(time.time()) - 7200}"
    live = f"retrying:{int(time.time())}"
    bus = _bus_with(tmp_path, ["pending"] * 6 + [abandoned, live])
    other = GossipBus(str(tmp_path / "bus.db"))

    async def both() -> None:
        await asyncio.gather(bus._retry_pending(), other._retry_pending())

    asyncio.run(both())

    assert sorted(embeds["store"].added) == [1, 2, 3, 4, 5, 6, 7]
    assert _statuses(tmp_path / "bus.db")[6:8] == ["embedded", live]


def test_one_event_is_retried_a_limited_number_of_times(tmp_path, embeds) -> None:
    embeds["allowed"] = 0
    bus = _bus_with(tmp_path, ["pending"])
    seen: list[str] = []

    for _ in range(8):
        asyncio.run(bus._retry_pending())
        seen.append(_statuses(tmp_path / "bus.db")[0])

    assert seen == ["pending:1", "pending:2", "pending:3", "pending:4"] + ["failed"] * 4
    assert embeds["calls"] == 5


def test_an_event_already_retried_does_not_delay_one_never_tried(tmp_path, embeds) -> None:
    embeds["allowed"] = 1
    bus = _bus_with(tmp_path, ["pending:2", "pending"])

    asyncio.run(bus._retry_pending())

    assert embeds["store"].added == [2] and _statuses(tmp_path / "bus.db")[:2] == ["pending:3", "embedded"]


def test_an_abandoned_claim_that_used_its_last_attempt_is_not_retried(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, [f"retrying:{int(time.time()) - 7200}:5"])

    asyncio.run(bus._retry_pending())

    assert embeds["calls"] == 0 and _statuses(tmp_path / "bus.db")[0] == "failed"


def test_an_unreadable_old_event_is_marked_failed_and_does_not_block_the_rest(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, ["pending", "pending"])
    with sqlite3.connect(tmp_path / "bus.db") as db:
        db.execute("UPDATE gossip SET payload_json = '{torn' WHERE id = 1")

    asyncio.run(bus._embed_and_store(3, {"n": 1}))

    assert _statuses(tmp_path / "bus.db") == ["failed", "embedded", "embedded"]


# ---------------------------------------------------------------- the vector size is never guessed from a refusal


def test_a_refused_probe_leaves_the_size_unknown_and_builds_no_store(host_is_busy, monkeypatch) -> None:
    from orchestrator import memory_embed, memory_store

    monkeypatch.setattr(memory_embed, "_PROBED_DIM", None)
    monkeypatch.delenv("EMBED_DIM", raising=False)
    monkeypatch.setattr(memory_store, "_lance_stores", {})

    with pytest.raises(gate.LocalModelRefused):
        memory_store.get_lance_store("unused.lance")

    assert memory_embed._PROBED_DIM is None and memory_store._lance_stores == {}


# --------------------------------------------------------------------------- requests are sent while the gate is held


@pytest.fixture()
def tracked_slot(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []

    @asynccontextmanager
    async def slot(engine: str, model: str, url: str):
        events.append("held")
        try:
            yield
        finally:
            events.append("released")

    class Reply:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"embedding": [0.0], "message": {"content": "ok"}, "choices": [{"message": {"content": "ok"}}]}

    class Client:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None:
            return None

        async def post(self, *args, **kwargs):
            events.append("sent")
            return Reply()

    monkeypatch.setattr(gate, "local_slot_async", slot)
    monkeypatch.setattr("httpx.AsyncClient", Client)
    return events


def test_the_embedding_request_is_sent_while_the_gate_is_held(tracked_slot) -> None:
    from orchestrator import memory_embed

    asyncio.run(memory_embed.get_embedding("hello"))

    assert tracked_slot == ["held", "sent", "released"]


@pytest.mark.parametrize("worker", ["_ollama_mac_worker", "_lmstudio_mac_worker"])
def test_a_local_worker_sends_while_the_gate_is_held(tracked_slot, monkeypatch, worker: str) -> None:
    from orchestrator import worker_registry

    monkeypatch.setattr("utils.dispatch_models.resolve_dispatch_model", lambda *a, **k: "some-model")

    class Spec:
        prompt = "hi"
        metadata: dict = {}
        constraints: dict = {}

    asyncio.run(getattr(worker_registry, worker)(Spec()))

    assert tracked_slot == ["held", "sent", "released"]


def test_no_caller_asks_the_gate_without_holding_it() -> None:
    listed = subprocess.run(["git", "grep", "-nE", r"local_slot(_async)?\(", "--", "orchestrator", "src", "scripts"],
                            cwd=ROOT, capture_output=True, text=True, check=False).stdout.splitlines()
    loose = [line for line in listed
             if "local_model_gate.py" not in line and not re.search(r":\s*(async )?with ", line)]
    assert listed and loose == []


# ------------------------------------------------------------------- one owner per embedding attempt


def test_a_first_attempt_is_claimed_so_a_retry_sweep_cannot_take_it(tmp_path, embeds, monkeypatch) -> None:
    bus = _bus_with(tmp_path, [])
    with sqlite3.connect(tmp_path / "bus.db") as db:
        db.execute("UPDATE gossip SET ts = ? WHERE id = 1", (time.time() - 7200,))  # an old, forwarded event
    seen: list[str] = []

    async def embed(text: str) -> list[float]:
        seen.append(_statuses(tmp_path / "bus.db")[0])
        if len(seen) == 1:
            await bus._retry_pending()
        return [0.0] * 7

    monkeypatch.setattr("orchestrator.memory_embed.get_embedding", embed)

    asyncio.run(bus._embed_and_store(1, {"n": 1}))

    assert len(seen) == 1, "nothing else embedded the event while it was owned"
    claim, claimed_at, attempt = seen[0].split(":")
    assert (claim, attempt) == ("retrying", "0") and abs(int(claimed_at) - time.time()) < 60
    assert _statuses(tmp_path / "bus.db") == ["embedded"]


@pytest.mark.parametrize("status", ["retrying:{now}:0", "retrying:{now}:2", "embedded", "failed"])
def test_an_event_that_is_owned_or_finished_is_not_embedded_again(tmp_path, embeds, status: str) -> None:
    status = status.format(now=int(time.time()))
    bus = _bus_with(tmp_path, [status])

    asyncio.run(bus._embed_and_store(1, {"n": 1}))

    assert embeds["calls"] == 0 and _statuses(tmp_path / "bus.db")[0] == status


def test_a_first_attempt_whose_owner_died_is_taken_over_after_the_lease(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, [f"retrying:{int(time.time()) - 7200}:0"])

    asyncio.run(bus._retry_pending())

    assert _statuses(tmp_path / "bus.db")[0] == "embedded"


def test_the_default_store_is_built_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from orchestrator import memory_node

    threads: list[bool] = []
    monkeypatch.setattr(memory_node, "_get_default_store",
                        lambda: threads.append(threading.current_thread() is threading.main_thread()))

    class _Bus:
        async def search(self, query, limit):
            return []

    async def ready(_bus):
        return None

    monkeypatch.setattr(memory_node, "ensure_gossip_db_ready", ready)

    asyncio.run(memory_node.retrieve_context("q", gossip_bus=_Bus(), use_gbrain=False))

    assert threads == [False]


def test_an_expired_claim_is_taken_over_however_recent_the_event_says_it_is(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, [f"retrying:{int(time.time()) - 7200}:0"], age_s=-7200)  # a forwarded, future stamp

    asyncio.run(bus._retry_pending())

    assert _statuses(tmp_path / "bus.db")[0] == "embedded"


def test_a_recent_unowned_event_still_waits(tmp_path, embeds) -> None:
    bus = _bus_with(tmp_path, ["pending"], age_s=0)

    asyncio.run(bus._retry_pending())

    assert embeds["calls"] == 0 and _statuses(tmp_path / "bus.db")[0] == "pending"


def test_concurrent_first_calls_share_one_default_store(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from orchestrator import memory_node

    built: list[object] = []

    def build() -> object:
        time.sleep(0.05)
        built.append(object())
        return built[-1]

    monkeypatch.setattr("orchestrator.memory_store.get_lance_store", build)
    monkeypatch.setattr(memory_node, "_default_store", None)
    got: list[object] = []
    threads = [threading.Thread(target=lambda: got.append(memory_node._get_default_store())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(built) == 1 and got == [built[0]] * 8


@pytest.mark.parametrize("late_result", ["succeeds", "fails"])
def test_a_holder_that_resumes_after_a_takeover_changes_nothing(tmp_path, monkeypatch, late_result: str) -> None:
    from orchestrator import gossip_bus

    bus = _bus_with(tmp_path, ["pending"])
    store, calls = _Store(), []
    monkeypatch.setattr("orchestrator.memory_store.get_lance_store", lambda *_a, **_k: store)

    async def scenario() -> None:
        started, release = asyncio.Event(), asyncio.Event()

        async def embed(_text: str) -> list[float]:
            calls.append(None)
            if len(calls) == 1:
                started.set()
                await release.wait()
                if late_result == "fails":
                    raise RuntimeError("stalled")
            return [0.0] * 7

        monkeypatch.setattr("orchestrator.memory_embed.get_embedding", embed)
        first = asyncio.create_task(bus._embed_and_store(1, {"n": 1}))
        await started.wait()
        monkeypatch.setattr(gossip_bus, "_RETRY_MIN_AGE_S", -1)  # the first holder's lease has run out
        await bus._retry_pending()
        release.set()
        await first

    asyncio.run(scenario())

    assert store.added.count(1) == 1
    assert _statuses(tmp_path / "bus.db")[0] == "embedded"


def test_a_takeover_between_the_hold_check_and_the_vector_write_changes_nothing(tmp_path, monkeypatch) -> None:
    """The former holder must not keep status when the claim is taken over after ``_holds`` and before ``add``."""
    from orchestrator import gossip_bus

    bus = _bus_with(tmp_path, ["pending"])
    store = _Store()
    monkeypatch.setattr("orchestrator.memory_store.get_lance_store", lambda *_a, **_k: store)

    async def embed(_text: str) -> list[float]:
        return [0.0] * 7

    monkeypatch.setattr("orchestrator.memory_embed.get_embedding", embed)

    async def scenario() -> None:
        gate, release = asyncio.Event(), asyncio.Event()
        calls = {"n": 0}

        async def add(*, row_id: int, text: str, embedding: list[float]) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                gate.set()
                await release.wait()
            if row_id not in store.added:  # merge_insert keeps one row per id
                store.added.append(row_id)

        store.add = add  # type: ignore[method-assign]
        first = asyncio.create_task(bus._embed_and_store(1, {"n": 1}))
        await gate.wait()
        monkeypatch.setattr(gossip_bus, "_RETRY_MIN_AGE_S", -1)
        await bus._retry_pending()
        release.set()
        await first

    asyncio.run(scenario())

    assert store.added.count(1) == 1
    assert _statuses(tmp_path / "bus.db")[0] == "embedded"


def test_separate_processes_keep_one_vector_row_after_a_takeover(tmp_path: Path) -> None:
    """A late first holder and the takeover writer must leave one Lance row and the owner's status."""
    pytest.importorskip("lancedb", reason="lancedb not installed — skipping vector store tests")
    import multiprocessing as mp

    from orchestrator.memory_store import EmbeddingStore, _lance_stores

    db_path = tmp_path / "bus.db"
    lance_path = tmp_path / "vectors.lance"
    _bus_with(tmp_path, ["pending"])
    claim = f"retrying:{int(time.time())}:0"
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE gossip SET embed_status = ? WHERE id = 1", (claim,))
        db.commit()

    ctx = mp.get_context("spawn")
    ready = ctx.Event()
    go = ctx.Event()
    proc = ctx.Process(
        target=_late_holder_after_takeover,
        args=(str(db_path), str(lance_path), claim, ready, go),
    )
    proc.start()
    assert ready.wait(10)
    takeover = f"retrying:{int(time.time())}:1"
    with sqlite3.connect(db_path) as db:
        taken = db.execute(
            "UPDATE gossip SET embed_status = ? WHERE id = 1 AND embed_status = ?",
            (takeover, claim),
        )
        db.commit()
        assert taken.rowcount == 1
    _lance_stores.clear()
    owner = EmbeddingStore(str(lance_path), dim=4)
    asyncio.run(owner.add(row_id=1, text="owner", embedding=[0.1, 0.2, 0.3, 0.4]))
    with sqlite3.connect(db_path) as db:
        db.execute(
            "UPDATE gossip SET embed_status = ? WHERE id = 1 AND embed_status = ?",
            ("embedded", takeover),
        )
        db.commit()
    go.set()
    proc.join(10)
    assert proc.exitcode == 0

    _lance_stores.clear()
    rows = asyncio.run(EmbeddingStore(str(lance_path), dim=4).search([0.1, 0.2, 0.3, 0.4], limit=10))
    assert [row["row_id"] for row in rows] == [1]
    assert _statuses(db_path)[0] == "embedded"


@pytest.mark.parametrize(("state", "expected"), [("pending:1", "pending:2"), ("pending:4", "failed")])
def test_vector_lock_timeout_retains_bounded_retry(
    tmp_path: Path, embeds: dict, monkeypatch: pytest.MonkeyPatch, state: str, expected: str,
) -> None:
    """Storage contention remains retryable until the same retry cap."""
    from perpetua_tools.file_lock import LockTimeout

    async def add(**_kwargs: object) -> None:
        raise LockTimeout("vector writer busy")

    monkeypatch.setattr(embeds["store"], "add", add)
    bus = _bus_with(tmp_path, [state])
    asyncio.run(bus._retry_pending())
    assert _statuses(tmp_path / "bus.db") == [expected, "pending"]
