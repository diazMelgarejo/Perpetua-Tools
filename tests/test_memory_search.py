"""Tests for .agent/memory/memory_search.py's index-staleness detection."""

import importlib.util
import json
import sqlite3
import shutil
import sys
import time
from pathlib import Path

import pytest


def _has_fts5():
    """Detect SQLite FTS5 independently of the search module."""
    try:
        with sqlite3.connect(":memory:") as conn:
            conn.execute("CREATE VIRTUAL TABLE test USING fts5(content)")
        return True
    except sqlite3.OperationalError:
        return False


def _load_module(monkeypatch, tmp_path):
    """Load memory_search.py fresh with MEMORY_DIR/INDEX_PATH pointed at tmp_path.

    The module resolves these paths at import time from its own file location,
    so a fresh spec-based import (rather than a plain `import`) lets each test
    get an isolated module object with monkeypatched constants.
    """
    module_path = (
        Path(__file__).parent.parent / ".agent" / "memory" / "memory_search.py"
    )
    spec = importlib.util.spec_from_file_location("memory_search_test", module_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["memory_search_test"] = mod
    spec.loader.exec_module(mod)

    memory_dir = tmp_path / "memory"
    memory_dir.mkdir()
    index_dir = memory_dir / ".index"
    index_dir.mkdir()
    monkeypatch.setattr(mod, "MEMORY_DIR", memory_dir)
    monkeypatch.setattr(mod, "INDEX_DIR", index_dir)
    monkeypatch.setattr(mod, "INDEX_PATH", index_dir / "memory.db")
    return mod, memory_dir


def _build_index(mod, filenames):
    """Write a minimal memories table listing exactly `filenames`."""
    with sqlite3.connect(mod.INDEX_PATH) as conn:
        conn.execute("CREATE TABLE memories (filename TEXT, content TEXT)")
        conn.execute(f"PRAGMA user_version = {mod.INDEX_VERSION}")
        for f in filenames:
            conn.execute("INSERT INTO memories VALUES (?, ?)", (f, ""))


def test_lesson_rollback_failure_reports_original_and_aborts_index(monkeypatch, tmp_path, capsys):
    """Abort indexing and retain the insert error if savepoint rollback fails."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    (semantic / "LESSONS.md").write_text("preamble")
    (semantic / "lessons.jsonl").write_text(json.dumps({"id": "x", "claim": "\ud800"}))
    real_connect = sqlite3.connect

    class BrokenRollback(sqlite3.Connection):
        """Simulate a connection that cannot roll back its savepoint."""
        def execute(self, sql, parameters=()):
            """Fail rollback while delegating other operations to SQLite."""
            if sql.startswith("ROLLBACK TO SAVEPOINT"):
                raise sqlite3.OperationalError("rollback failed")
            return super().execute(sql, parameters)

    monkeypatch.setattr(mod.sqlite3, "connect", lambda *args, **kwargs: real_connect(*args, factory=BrokenRollback, **kwargs))
    with pytest.raises(UnicodeEncodeError):
        mod.build_index()
    assert "rollback failed" in capsys.readouterr().err


def test_needs_rebuild_false_when_index_matches_filesystem(monkeypatch, tmp_path):
    """An up-to-date index with the same files needs no rebuild."""
    mod, memory_dir = _load_module(monkeypatch, tmp_path)
    (memory_dir / "a.md").write_text("hello", encoding="utf-8")
    _build_index(mod, ["a.md"])
    # Index must be newer than the source file's mtime for the fast-path
    # mtime check to pass.
    time.sleep(0.01)
    mod.INDEX_PATH.touch()
    assert mod.needs_rebuild() is False


def test_needs_rebuild_true_when_indexed_file_deleted(monkeypatch, tmp_path):
    """indexed - current: a row exists for a file no longer on disk."""
    mod, memory_dir = _load_module(monkeypatch, tmp_path)
    _build_index(mod, ["deleted.md"])
    mod.INDEX_PATH.touch()
    assert mod.needs_rebuild() is True


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_index_with_old_backslash_rows_is_rebuilt_without_duplicates(monkeypatch, tmp_path):
    """Rows stored with Windows separators are replaced, not kept beside the new ones."""
    mod, memory_dir = _load_module(monkeypatch, tmp_path)
    (memory_dir / "semantic").mkdir()
    (memory_dir / "semantic" / "a.md").write_text("hello", encoding="utf-8")
    _build_index(mod, ["semantic\\a.md"])
    time.sleep(0.01)
    mod.INDEX_PATH.touch()
    assert mod.needs_rebuild() is True
    mod.build_index()
    with sqlite3.connect(mod.INDEX_PATH) as conn:
        assert [row[0] for row in conn.execute("SELECT filename FROM memories")] == ["semantic/a.md"]
    assert mod.needs_rebuild() is False


def test_needs_rebuild_true_when_filesystem_file_never_indexed(monkeypatch, tmp_path):
    """current - indexed: regression case for the CR fix.

    Previously `needs_rebuild()` only checked `indexed - current`, so a file
    present on disk but absent from the index (current - indexed) was
    invisible to staleness detection whenever its mtime happened to be <=
    the index mtime — e.g. an index rebuilt from a narrower glob in an
    older run, or same-tick file creation. The fix (symmetric difference)
    must catch this direction too.
    """
    mod, memory_dir = _load_module(monkeypatch, tmp_path)
    (memory_dir / "untracked.md").write_text("hello", encoding="utf-8")
    _build_index(mod, [])  # index knows about nothing
    # Force the index to be newer than the file, so the mtime fast-path
    # cannot catch this — only the symmetric-difference check can.
    time.sleep(0.01)
    mod.INDEX_PATH.touch()
    assert mod.needs_rebuild() is True


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_search_marks_current_retracted_lesson_and_ignores_old_claim(monkeypatch, tmp_path):
    """Search labels retractions from current JSONL even when markdown is stale."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [
        {"id": "lesson_x", "status": "accepted", "claim": "old obsolete guidance nebula"},
        {"id": "lesson_x", "status": "retracted", "claim": " ".join(["word"] * 50) + " current guidance quasar"},
    ]
    (semantic / "lessons.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    (semantic / "LESSONS.md").write_text("- old obsolete guidance nebula\n- " + rows[-1]["claim"])
    mod.build_index()
    results = mod.search_fts5("quasar")
    assert any("[RETRACTED]" in snippet and "quasar" in snippet for _, snippet in results)
    assert not mod.search_fts5("nebula")


def test_fallback_orders_superseded_lesson_after_the_live_claim(monkeypatch, tmp_path):
    """rg/grep fallback uses the same live-before-superseded order as FTS."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [
        {"id": "old", "status": "accepted", "claim": "uses SSH to GPU_BOX by default sharedtoken"},
        {
            "id": "new",
            "status": "accepted",
            "claim": "auto uses http-local sharedtoken",
            "supersedes": "old",
        },
    ]
    (semantic / "lessons.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n",
        encoding="utf-8",
    )
    (semantic / "LESSONS.md").write_text("preamble\n", encoding="utf-8")
    found = mod.search_fallback("sharedtoken")
    assert found
    assert found[0][1].startswith("[ACCEPTED]")
    assert any(text.startswith("[SUPERSEDED]") for _, text in found[1:])


def test_fallback_search_uses_current_structured_lessons(monkeypatch, tmp_path):
    """Fallback search also labels retracted results and excludes stale markdown."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    (semantic / "lessons.jsonl").write_text(
        json.dumps({"id": "x", "status": "retracted", "claim": "current quasar"}) + "\n"
    )
    (semantic / "LESSONS.md").write_text("old nebula")
    assert any("[RETRACTED]" in snippet for _, snippet in mod.search_fallback("quasar"))
    assert not mod.search_fallback("nebula")


def test_current_lesson_texts_handles_invalid_utf8_and_malformed_json(monkeypatch, tmp_path):
    """Invalid UTF-8 bytes are decoded with replacement and malformed JSON lines are skipped."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    lessons_file = semantic / "lessons.jsonl"
    valid_row = json.dumps({"id": "l1", "status": "accepted", "claim": "valid lesson claim"}).encode("utf-8")
    malformed_json = b"NOT VALID JSON\n"
    invalid_utf8 = b'{"id": "l2", "status": "accepted", "claim": "broken \xff\xfe byte"}\n'
    lessons_file.write_bytes(valid_row + b"\n" + malformed_json + invalid_utf8)

    texts = mod._current_lesson_texts(lessons_file)
    assert len(texts) == 2
    assert any("valid lesson claim" in t for t in texts)
    assert any("broken \ufffd\ufffd byte" in t for t in texts)


def test_fallback_to_legacy_bullets_when_lessons_jsonl_empty(monkeypatch, tmp_path):
    """When lessons.jsonl exists but is empty, search indexes LESSONS.md legacy bullets."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    (semantic / "lessons.jsonl").write_text("", encoding="utf-8")
    (semantic / "LESSONS.md").write_text("- legacy guidance about starlight\n- legacy rule about photons\n", encoding="utf-8")

    monkeypatch.setattr(mod, "_fallback_command", lambda query, targets: (["fake-search", query, *targets], "stub"))
    monkeypatch.setattr(mod.subprocess, "run", lambda command, **kwargs: type("Result", (), {"stdout": str(semantic / "LESSONS.md")})())
    fallback_results = mod.search_fallback("photons")
    assert any("photons" in snippet or "LESSONS.md" in str(fn) for fn, snippet in fallback_results)


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_index_uses_legacy_bullets_when_lessons_jsonl_empty(monkeypatch, tmp_path):
    """FTS indexes the legacy Markdown when no structured lessons exist."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    (semantic / "lessons.jsonl").write_text("", encoding="utf-8")
    (semantic / "LESSONS.md").write_text("- legacy guidance about starlight\n", encoding="utf-8")
    mod.build_index()
    assert any("starlight" in snippet for _, snippet in mod.search_fts5("starlight"))


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_status_counts_distinct_filenames(monkeypatch, tmp_path, capsys):
    """--status reports COUNT(DISTINCT filename), not total row count."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [
        {"id": "l1", "status": "accepted", "claim": "first lesson"},
        {"id": "l2", "status": "accepted", "claim": "second lesson"},
        {"id": "l3", "status": "accepted", "claim": "third lesson"},
    ]
    (semantic / "lessons.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (semantic / "LESSONS.md").write_text("## Auto-promoted entries will be appended below\n", encoding="utf-8")
    (memory / "other.md").write_text("other text", encoding="utf-8")

    mod.build_index()
    monkeypatch.setattr(mod, "feature_enabled", lambda: True)
    mod.cmd_status()
    captured = capsys.readouterr()
    assert "Index: 3 files indexed" in captured.out


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_preamble_matches_return_snippet_and_structured_rows_return_full_claim(monkeypatch, tmp_path):
    """Preamble matches yield a snippet; structured lesson matches yield the full claim."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    long_preamble = "Preamble intro with special secret galaxy term: " + ("padding " * 50) + "\n## Auto-promoted entries will be appended below\n"
    rows = [
        {"id": "l1", "status": "accepted", "claim": "Claim with special secret galaxy term and " + ("claim details " * 20)},
    ]
    (semantic / "lessons.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (semantic / "LESSONS.md").write_text(long_preamble, encoding="utf-8")

    mod.build_index()
    results = mod.search_fts5("galaxy")
    preamble_res = [snippet for fn, snippet in results if fn == "semantic/LESSONS.md" and not snippet.startswith("[ACCEPTED]")]
    structured_res = [snippet for fn, snippet in results if snippet.startswith("[ACCEPTED]")]
    assert len(structured_res) == 1
    assert structured_res[0] == "[ACCEPTED] " + rows[0]["claim"]
    assert len(preamble_res) == 1 and "galaxy" in preamble_res[0]
    assert len(preamble_res[0]) < len(long_preamble.split("## Auto-promoted")[0])


def test_malformed_ids_and_superseded_lessons(monkeypatch, tmp_path):
    """Malformed identifiers are skipped and accepted replacements label prior claims."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [{"id": [], "claim": "bad"}, {"id": {"bad": 1}, "claim": "bad"},
            {"id": "old", "status": "accepted", "claim": "older quasar"},
            {"id": "new", "status": "accepted", "claim": "newer quasar", "supersedes": "old"}]
    (semantic / "lessons.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    (semantic / "LESSONS.md").write_text("## Auto-promoted entries will be appended below\n", encoding="utf-8")
    assert {text for _, text in mod.search_fallback("quasar")} == {"[SUPERSEDED] older quasar", "[ACCEPTED] newer quasar"}
    if mod.check_fts5():
        mod.build_index()
        assert {text for _, text in mod.search_fts5("quasar")} == {"[SUPERSEDED] older quasar", "[ACCEPTED] newer quasar"}


def test_unicode_fallback_preserves_query_and_snippet_offsets(monkeypatch, tmp_path):
    """Search commands receive original terms and snippets account for casefold expansion."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    (memory / "other.md").write_text("Straße", encoding="utf-8")
    captured = []
    monkeypatch.setattr(mod, "_fallback_command", lambda query, targets: (captured.append(query) or ["fake"], "stub"))
    monkeypatch.setattr(mod.subprocess, "run", lambda *args, **kwargs: type("Result", (), {"stdout": str(memory / "other.md")})())
    assert mod.search_fallback("Straße")
    assert captured == ["Straße"]
    assert "needle" in mod._make_snippet("ß" * 300 + "needle", "needle", window=50)


def test_bad_lesson_insert_does_not_rollback_prior_documents(monkeypatch, tmp_path):
    """A bad lesson row cannot roll back unrelated indexed files."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    other = memory / "other.md"
    other.write_text("independent comet", encoding="utf-8")
    semantic = memory / "semantic"
    semantic.mkdir()
    lessons = semantic / "LESSONS.md"
    lessons.write_text("preamble", encoding="utf-8")
    (semantic / "lessons.jsonl").write_text(json.dumps({"id": "bad", "claim": "\ud800"}), encoding="utf-8")
    monkeypatch.setattr(mod, "_memory_files", lambda: iter([other, lessons]))
    assert mod.build_index() == 1
    with sqlite3.connect(mod.INDEX_PATH) as conn:
        assert conn.execute("SELECT filename FROM memories").fetchall() == [("other.md",)]


def test_search_handles_unhashable_ids_and_superseded_lessons(monkeypatch, tmp_path):
    """Verify search handles unhashable ids and superseded lessons."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [{"id": ["bad"], "claim": "bad"},
            {"id": "old", "status": "accepted", "claim": "old nebula"},
            {"id": "new", "status": "accepted", "claim": "new nebula", "supersedes": "old"}]
    (semantic / "lessons.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    (semantic / "LESSONS.md").write_text("", encoding="utf-8")
    assert any("[SUPERSEDED] old nebula" == s for _, s in mod.search_fallback("nebula"))
    if mod.check_fts5():
        assert any("[SUPERSEDED] old nebula" == s for _, s in mod.search_fts5("nebula"))


def test_snippet_maps_casefold_expansion(monkeypatch, tmp_path):
    """Verify snippet maps casefold expansion."""
    mod, _ = _load_module(monkeypatch, tmp_path)
    assert "needle" in mod._make_snippet("ß" * 400 + " needle", "needle")


def test_fallback_preserves_original_unicode_search_term(monkeypatch, tmp_path):
    """Verify fallback preserves original unicode search term."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not (shutil.which("rg") or shutil.which("grep")):
        pytest.skip("fallback search tool unavailable")
    (memory / "document.md").write_text("Straße", encoding="utf-8")
    assert any(str(fn) == "document.md" for fn, _ in mod.search_fallback("Straße"))


def test_bad_lesson_insert_preserves_previous_document(monkeypatch, tmp_path):
    """Verify bad lesson insert preserves previous document."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    doc = memory / "first.md"
    doc.write_text("first unique", encoding="utf-8")
    semantic = memory / "semantic"
    semantic.mkdir()
    lessons = semantic / "lessons.jsonl"
    lessons.write_text(json.dumps({"id": "a", "claim": "\ud800"}), encoding="utf-8")
    markdown = semantic / "LESSONS.md"
    markdown.write_text("", encoding="utf-8")
    monkeypatch.setattr(mod, "_memory_files", lambda: iter([doc, markdown, lessons]))
    assert mod.build_index() == 2
    with sqlite3.connect(mod.INDEX_PATH) as conn:
        assert conn.execute("SELECT filename FROM memories WHERE filename = 'first.md'").fetchone()
        assert not conn.execute("SELECT filename FROM memories WHERE filename = 'semantic/LESSONS.md'").fetchone()


def test_fallback_search_matches_non_adjacent_terms(monkeypatch, tmp_path):
    """Fallback search finds content where query terms are non-adjacent."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [
        {"id": "l1", "status": "accepted", "claim": "quantum telemetry requires orbital alignment"},
    ]
    (semantic / "lessons.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (semantic / "LESSONS.md").write_text("quantum before\n## Auto-promoted entries will be appended below\n", encoding="utf-8")

    results = mod.search_fallback("quantum orbital")
    assert any("[ACCEPTED]" in snippet and "alignment" in snippet for _, snippet in results)


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
@pytest.mark.parametrize(
    "query, phrase",
    [
        ("60-day validity", "60-day validity"),
        ("glm-4.7-flash", "glm-4.7-flash"),
        ("zebrafish affinity?", "zebrafish affinity"),
    ],
)
def test_punctuated_query_uses_ranked_fts_with_snippet_at_match(monkeypatch, tmp_path, query, phrase):
    """Hyphens, dots and a trailing ? are FTS5 syntax; they must not drop to the file-head LIKE path."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    padding = "filler " * 200
    (semantic / "TARGET.md").write_text(
        f"# Head of file\n{padding}\nThe leaf has 60-day validity; model glm-4.7-flash is current; "
        f"enforce zebrafish affinity per node.\n",
        encoding="utf-8",
    )
    (semantic / "OTHER.md").write_text("unrelated words only\n", encoding="utf-8")
    mod.build_index()
    results = mod.search_fts5(query)
    assert [name for name, _ in results] == ["semantic/TARGET.md"]
    snippet = results[0][1]
    assert ">>>" in snippet  # ranked snippet() output, not the file head
    for token in phrase.replace("-", " ").replace(".", " ").split():
        assert token in snippet
    assert "Head of file" not in snippet


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_like_fallback_snippet_is_centered_on_the_match(monkeypatch, tmp_path):
    """When ranked FTS cannot answer, the LIKE path must not return the file head."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    (semantic / "TARGET.md").write_text("Head of file\n" + "filler " * 200 + "\nneedle-x7 lives here\n", encoding="utf-8")
    mod.build_index()
    results = mod.search_fts5("eedle-x7")  # partial word: no FTS token matches; LIKE still does
    assert [name for name, _ in results] == ["semantic/TARGET.md"]
    assert "Head of file" not in results[0][1]


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_search_ranks_superseded_and_retracted_below_live_rows(monkeypatch, tmp_path):
    """Lifecycle labels order results: live rows first, superseded/retracted last."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [
        {"id": "old", "status": "accepted", "claim": "quasar quasar quasar default"},
        {"id": "gone", "status": "retracted", "claim": "quasar quasar default"},
        {"id": "new", "status": "accepted", "supersedes": "old",
         "claim": "quasar default " + " ".join(["filler"] * 30)},
        {"id": "live", "status": "accepted", "claim": "quasar " + " ".join(["filler"] * 40)},
    ]
    (semantic / "lessons.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8")
    (semantic / "LESSONS.md").write_text("## Auto-promoted entries will be appended below\n", encoding="utf-8")
    mod.build_index()
    labels = [text.split("]")[0] + "]" for _, text in mod.search_fts5("quasar")]
    assert sorted(labels) == ["[ACCEPTED]", "[ACCEPTED]", "[RETRACTED]", "[SUPERSEDED]"]
    assert set(labels[:2]) == {"[ACCEPTED]"}
    assert set(labels[2:]) == {"[RETRACTED]", "[SUPERSEDED]"}


def _topup_module(monkeypatch, tmp_path, docs):
    """Load the search module with controlled top-up fixtures."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    for name, text in docs.items():
        (semantic / name).write_text(text, encoding="utf-8")
    mod.build_index()
    return mod


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_short_and_result_is_topped_up_with_or_rows_after_and_rows(monkeypatch, tmp_path):
    """Verify short and result is topped up with or rows after and rows."""
    docs = {"both.md": "zebra mango together", "z1.md": "zebra zebra zebra only",
            "z2.md": "zebra again", "m1.md": "mango alone", "m2.md": "mango mango more",
            "m3.md": "mango third", "z3.md": "zebra last"}
    mod = _topup_module(monkeypatch, tmp_path, docs)
    names = [n for n, _ in mod.search_fts5("zebra mango")]
    assert names[0] == "semantic/both.md"
    assert len(names) == mod.TOP_UP_TO == 5
    assert len(set(names)) == 5


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_no_and_match_is_not_topped_up(monkeypatch, tmp_path):
    """Verify no and match is not topped up."""
    mod = _topup_module(monkeypatch, tmp_path, {"z.md": "zebra", "m.md": "mango"})
    assert mod.search_fts5("zebra mango") == []


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_full_and_result_is_unchanged(monkeypatch, tmp_path):
    """Verify full and result is unchanged."""
    docs = {f"b{i}.md": "zebra mango" for i in range(6)}
    docs["z.md"] = "zebra only"
    mod = _topup_module(monkeypatch, tmp_path, docs)
    names = [n for n, _ in mod.search_fts5("zebra mango")]
    assert len(names) == 6 and "semantic/z.md" not in names


@pytest.mark.parametrize("query", ['"alpha beta"', "alpha NOT forbidden"])
def test_explicit_constraints_survive_short_results(monkeypatch, tmp_path, query):
    """A short result must still satisfy the caller's FTS expression."""
    mod = _topup_module(monkeypatch, tmp_path, {
        "ok.md": "alpha beta", "excluded.md": "alpha forbidden",
    })
    assert [path for path, _ in mod.search_fts5(query)] == ["semantic/ok.md"]


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_live_candidates_survive_top_up_limit(monkeypatch, tmp_path):
    """Repeated high-ranking retired matches cannot displace an eligible live hit."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    (semantic / "both.md").write_text("kiwi mango")
    (semantic / "live.md").write_text("mango " + "filler " * 80)
    (semantic / "LESSONS.md").write_text("## Auto-promoted entries will be appended below\n")
    retired = [{"id": str(i), "status": "retracted", "claim": f"mango mango mango {i}"} for i in range(6)]
    (semantic / "lessons.jsonl").write_text("\n".join(map(json.dumps, retired)))
    mod.build_index()
    names = [name for name, _ in mod.search_fts5("kiwi mango")]
    assert names[:2] == ["semantic/both.md", "semantic/live.md"]


def test_fallback_ranks_live_document_before_retracted_lesson(monkeypatch, tmp_path):
    """Exercise the real external fallback and its structured lesson results together."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if mod.fallback_tool() == "unavailable":
        pytest.skip("requires rg or grep")
    semantic = memory / "semantic"
    semantic.mkdir()
    (semantic / "live.md").write_text("quasar")
    (semantic / "LESSONS.md").write_text("## Auto-promoted entries will be appended below\n")
    (semantic / "lessons.jsonl").write_text(json.dumps({"id": "old", "status": "retracted", "claim": "quasar"}))
    assert [p.name for p, _ in mod.search_fallback("quasar")] == ["live.md", "LESSONS.md"]


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_punctuation_retry_keeps_not_operator_binding(monkeypatch, tmp_path):
    """A trailing ? forces the quoted retry; NOT must stay an operator, not a literal."""
    mod = _topup_module(monkeypatch, tmp_path, {
        "a.md": "alpha forbidden", "b.md": "alpha other",
    })
    names = [path for path, _ in mod.search_fts5("alpha NOT forbidden?")]
    assert "semantic/a.md" not in names
    assert names == ["semantic/b.md"]


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_operator_query_never_falls_back_to_like(monkeypatch, tmp_path):
    """If the operator retry cannot answer, return nothing: LIKE cannot honour NOT."""
    mod = _topup_module(monkeypatch, tmp_path, {"a.md": "alpha? or more"})
    assert mod.search_fts5("OR alpha?") == []  # operator retry still a syntax error
    assert mod.search_fts5("alph NOT more") == []  # valid FTS, no match: LIKE would hit


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_retired_and_rows_do_not_consume_top_up_slots(monkeypatch, tmp_path):
    """Four retracted AND matches must not leave room for only one live OR row."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    if not mod.check_fts5():
        pytest.skip("SQLite FTS5 unavailable")
    semantic = memory / "semantic"
    semantic.mkdir()
    for i in range(5):
        (semantic / f"live{i}.md").write_text(f"mango {i} " + "filler " * 40)
    (semantic / "LESSONS.md").write_text("## Auto-promoted entries will be appended below\n")
    retired = [{"id": str(i), "status": "retracted", "claim": f"kiwi mango {i}"} for i in range(4)]
    (semantic / "lessons.jsonl").write_text("\n".join(map(json.dumps, retired)))
    mod.build_index()
    rows = mod.search_fts5("kiwi mango")
    names = [name for name, _ in rows]
    live = [name for name, text in rows if not text.startswith(("[SUPERSEDED] ", "[RETRACTED] "))]
    assert sorted(live) == [f"semantic/live{i}.md" for i in range(5)]
    assert names[:5] == live
    assert names[5:] == ["semantic/LESSONS.md"] * 4
    assert mod.search_fts5("kiwi pear") == []


def _raw_fts_names(mod, expression):
    """Filenames from raw ranked FTS5 for a known-valid expression."""
    with sqlite3.connect(mod.INDEX_PATH) as conn:
        return sorted(name for name, _ in conn.execute(mod._RANKED_SQL, (expression,)).fetchall())


_NEAR_DOCS = {
    "both.md": "alpha forbidden", "tail.md": "alpha forbidden near",
    "near.md": "alpha near", "extra.md": "alpha extra", "other.md": "unrelated",
}


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_punctuation_retry_treats_bare_near_as_a_word(monkeypatch, tmp_path):
    """FTS5 NEAR is an operator only as NEAR(...); a bare NEAR is an ordinary term."""
    mod = _topup_module(monkeypatch, tmp_path, _NEAR_DOCS)
    expected = _raw_fts_names(mod, 'alpha NOT "forbidden?" "NEAR"')
    assert expected  # the equivalent valid query is non-empty
    got = sorted(name for name, _ in mod.search_fts5("alpha NOT forbidden? NEAR"))
    assert got == expected


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_punctuation_retry_not_with_trailing_term_contract(monkeypatch, tmp_path):
    """Recovery contract: `alpha NOT forbidden? NEAR` excludes only docs with BOTH terms.

    SQLite rejects the raw query at `?`; the retry `"alpha" NOT "forbidden?" NEAR` reads
    bare NEAR as a word and binds the implicit AND before NOT, so it means
    `alpha NOT (forbidden AND near)`. A caller who needs every `forbidden` excluded must
    not append further terms after the NOT operand.
    """
    mod = _topup_module(monkeypatch, tmp_path, {
        "a.md": "alpha", "af.md": "alpha forbidden",
        "an.md": "alpha near", "afn.md": "alpha forbidden near",
    })
    got = sorted(name for name, _ in mod.search_fts5("alpha NOT forbidden? NEAR"))
    assert got == ["semantic/a.md", "semantic/af.md", "semantic/an.md"]


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_punctuation_retry_preserves_fts5_not_grouping(monkeypatch, tmp_path):
    """FTS5 parses `a NOT b c` as `a NOT (b AND c)`; the retry must not narrow that."""
    mod = _topup_module(monkeypatch, tmp_path, {
        "both.md": "alpha forbidden", "pair.md": "alpha forbidden extra",
        "extra.md": "alpha extra", "other.md": "unrelated",
    })
    expected = _raw_fts_names(mod, 'alpha NOT "forbidden" extra')
    # Only the doc containing BOTH excluded terms is dropped.
    assert expected == ["semantic/both.md", "semantic/extra.md"]
    got = sorted(name for name, _ in mod.search_fts5("alpha NOT forbidden? extra"))
    assert got == expected


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_bare_near_does_not_block_like_fallback(monkeypatch, tmp_path):
    """A bare NEAR is a word, so it must not disable the LIKE fallback."""
    mod = _topup_module(monkeypatch, tmp_path, {"hit.md": "alpha-beta near", "miss.md": "unrelated"})
    # FTS5 finds nothing for the quoted phrase `alpha bet`, so only LIKE can match.
    expected = [name for name, _ in mod.search_fts5("alpha-bet near")]
    assert expected == ["semantic/hit.md"]
    assert [name for name, _ in mod.search_fts5("alpha-bet NEAR")] == expected


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_bare_near_does_not_block_top_up(monkeypatch, tmp_path):
    """Verify bare near does not block top up."""
    docs = {"both.md": "zebra near", "z1.md": "zebra one", "z2.md": "zebra two",
            "n1.md": "near one", "n2.md": "near two", "n3.md": "near three"}
    mod = _topup_module(monkeypatch, tmp_path, docs)
    assert ([n for n, _ in mod.search_fts5("zebra NEAR")]
            == [n for n, _ in mod.search_fts5("zebra near")])


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_punctuation_retry_keeps_parens_outside_quotes(monkeypatch, tmp_path):
    """Grouping parens survive the quoted retry so NOT excludes the whole OR group."""
    mod = _topup_module(monkeypatch, tmp_path, {
        "a.md": "alpha forbidden", "b.md": "beta allowed",
    })
    assert mod._quote_tokens("(alpha OR beta) NOT forbidden?") == (
        '("alpha" OR "beta") NOT "forbidden?"'
    )
    names = [path for path, _ in mod.search_fts5("(alpha OR beta) NOT forbidden?")]
    assert names == ["semantic/b.md"]


def test_quote_tokens_never_emits_empty_string_for_paren_only_tokens(monkeypatch, tmp_path):
    """Verify quote tokens never emits empty string for paren only tokens."""
    mod, _memory = _load_module(monkeypatch, tmp_path)
    assert mod._quote_tokens("( alpha )") == '( "alpha" )'
    assert '""' not in mod._quote_tokens("(( alpha ))")


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_punctuation_retry_keeps_embedded_parens_inside_quotes(monkeypatch, tmp_path):
    """An embedded `)` whose `(` is in the same token stays inside the quoted word."""
    mod = _topup_module(monkeypatch, tmp_path, {"a.md": "alpha beta", "b.md": "gamma"})
    assert mod._quote_tokens("alpha(beta)") == '"alpha(beta)"'
    assert mod._quote_tokens("(alpha OR beta) NOT forbidden?") == '("alpha" OR "beta") NOT "forbidden?"'
    assert [path for path, _ in mod.search_fts5("alpha(beta)")] == ["semantic/a.md"]


@pytest.mark.parametrize("query", ["alpha (NOT beta)", "alpha NOT(beta?)", "alpha AND(beta?)"])
def test_operators_attached_to_parens_never_fall_back_to_like(monkeypatch, tmp_path, query):
    """An operator glued to a paren is still an operator, so LIKE cannot ignore the exclusion."""
    mod = _topup_module(monkeypatch, tmp_path, {"a.md": f"literal text: {query}"})
    if mod.check_fts5():
        assert all(path != "semantic/a.md" or "NOT" not in query
                   for path, _ in mod.search_fts5(query))
    assert mod._query_has_operator(query)


@pytest.mark.parametrize("query", ["alpha (NOT beta) 漢", "alpha NOT(beta?) 漢"])
def test_cjk_fallback_refuses_paren_attached_operators(monkeypatch, tmp_path, query):
    """CJK LIKE must share the operator gate so exclusions never become literal matches."""
    mod = _topup_module(monkeypatch, tmp_path, {"a.md": f"literal text: {query}"})
    assert mod._query_has_operator(query)
    assert [path for path, _ in mod.search_fts5(query)] == []


@pytest.mark.skipif(not _has_fts5(), reason="SQLite FTS5 unavailable")
def test_retry_splits_an_operator_from_its_group(monkeypatch, tmp_path):
    """`NOT(beta?)` is retried as `NOT ("beta?")`, so the exclusion still applies."""
    mod = _topup_module(monkeypatch, tmp_path, {
        "a.md": "alpha beta", "b.md": "alpha gamma",
    })
    assert mod._quote_tokens("alpha NOT(beta?)") == '"alpha" NOT ("beta?")'
    assert [path for path, _ in mod.search_fts5("alpha NOT(beta?)")] == ["semantic/b.md"]


def test_provisional_row_superseded_by_accepted_correction_is_retired(monkeypatch, tmp_path):
    """Search agrees with the rendered view: a provisional row replaced by an accepted one is superseded."""
    mod, memory = _load_module(monkeypatch, tmp_path)
    semantic = memory / "semantic"
    semantic.mkdir()
    rows = [{"id": "old", "status": "provisional", "claim": "older pulsar"},
            {"id": "gone", "status": "retracted", "claim": "retracted pulsar"},
            {"id": "new", "status": "accepted", "claim": "newer pulsar", "supersedes": "old"},
            {"id": "newer", "status": "accepted", "claim": "fix pulsar", "supersedes": "gone"}]
    (semantic / "lessons.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    (semantic / "LESSONS.md").write_text("## Auto-promoted entries will be appended below\n", encoding="utf-8")
    assert {text for _, text in mod.search_fallback("pulsar")} == {
        "[SUPERSEDED] older pulsar", "[RETRACTED] retracted pulsar",
        "[ACCEPTED] newer pulsar", "[ACCEPTED] fix pulsar",
    }
