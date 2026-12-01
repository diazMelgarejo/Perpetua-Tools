"""tests/test_memory_store.py

Tests for orchestrator/memory_store.py — LanceDB EmbeddingStore.
Skips if lancedb is not installed (optional dependency).
Tests dim parameterization and probe_embed_dim resolution (Gap 1 fix).
"""
from __future__ import annotations

import asyncio
import os
import pytest


lancedb = pytest.importorskip("lancedb", reason="lancedb not installed — skipping vector store tests")


from orchestrator.memory_store import EmbeddingStore, get_lance_store, _lance_stores


@pytest.fixture(autouse=True)
def clear_store_singletons():
    """Ensure no cross-test leakage in the path-keyed singleton dict."""
    _lance_stores.clear()
    yield
    _lance_stores.clear()


@pytest.mark.asyncio
async def test_store_add_and_search(tmp_path):
    """Add a row, search for it by embedding."""
    store = EmbeddingStore(str(tmp_path / "test.lance"), dim=4)
    embedding = [0.1, 0.2, 0.3, 0.4]
    await store.add(row_id=1, text="blue widget task", embedding=embedding)
    results = await store.search(embedding, limit=5)
    assert len(results) >= 1
    assert results[0]["row_id"] == 1


@pytest.mark.asyncio
async def test_adding_the_same_row_again_keeps_one_vector(tmp_path):
    """A retry or a late first attempt must not store a second vector for one event."""
    store = EmbeddingStore(str(tmp_path / "once.lance"), dim=4)
    embedding = [0.1, 0.2, 0.3, 0.4]
    await asyncio.gather(*(store.add(row_id=7, text="first", embedding=embedding) for _ in range(3)))
    await store.add(row_id=7, text="again", embedding=embedding)
    await store.add(row_id=8, text="other", embedding=embedding)

    results = await store.search(embedding, limit=10)

    assert sorted(r["row_id"] for r in results) == [7, 8]


def _write_vector_row(db_path: str, label: str) -> None:
    async def run() -> None:
        store = EmbeddingStore(db_path, dim=4)
        await store.add(row_id=7, text=label, embedding=[0.1, 0.2, 0.3, 0.4])

    asyncio.run(run())


def test_concurrent_processes_keep_one_vector_per_row(tmp_path):
    """Separate processes writing the same row_id must still leave one vector for that row."""
    import multiprocessing as mp
    from collections import Counter

    db_path = str(tmp_path / "procs.lance")
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_write_vector_row, args=(db_path, f"p{i}")) for i in range(4)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=60)
        assert proc.exitcode == 0

    table = lancedb.connect(db_path).open_table("embeddings")
    row_ids = table.to_arrow().column("row_id").to_pylist()
    assert Counter(row_ids)[7] == 1


@pytest.mark.asyncio
async def test_store_search_empty_returns_empty(tmp_path):
    """Search on empty store returns empty list."""
    store = EmbeddingStore(str(tmp_path / "empty.lance"), dim=4)
    results = await store.search([0.0, 0.0, 0.0, 0.0], limit=5)
    assert results == []


@pytest.mark.asyncio
async def test_store_search_never_raises(tmp_path):
    """Malformed embedding → empty list, no exception."""
    store = EmbeddingStore(str(tmp_path / "bad.lance"), dim=4)
    try:
        results = await store.search([], limit=5)
        assert isinstance(results, list)
    except Exception as e:
        pytest.fail(f"store.search raised: {e}")


# ---------------------------------------------------------------------------
# Gap 1: dim parameterization via get_lance_store + EMBED_DIM env var
# ---------------------------------------------------------------------------

def test_get_lance_store_env_dim(tmp_path, monkeypatch):
    """EMBED_DIM env var controls the store dimension."""
    monkeypatch.setenv("EMBED_DIM", "768")
    store = get_lance_store(str(tmp_path / "env.lance"))
    assert store._dim == 768


def test_get_lance_store_explicit_dim(tmp_path):
    """Explicit dim kwarg takes highest priority."""
    store = get_lance_store(str(tmp_path / "explicit.lance"), dim=384)
    assert store._dim == 384


def test_get_lance_store_returns_singleton(tmp_path):
    """Same path+dim returns same object."""
    path = str(tmp_path / "singleton.lance")
    s1 = get_lance_store(path, dim=16)
    s2 = get_lance_store(path, dim=16)
    assert s1 is s2


def test_get_lance_store_different_dims_are_different(tmp_path):
    """Different dims → different singletons (schema isolation)."""
    path = str(tmp_path / "multi.lance")
    s1024 = get_lance_store(path, dim=1024)
    s768 = get_lance_store(path, dim=768)
    assert s1024 is not s768
