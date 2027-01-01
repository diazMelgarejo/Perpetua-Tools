"""Batched ``git cat-file --batch`` candidate reads in check_memory_records.

``tracked_candidate_records`` used to spawn one ``git cat-file blob`` per indexed candidate.
These tests pin it to the old result (a private reference implementation lives here only) and
cover the strict response parsing of ``read_blobs_batch``.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CAND = ".agent/memory/candidates"


@pytest.fixture(scope="module")
def mod():
    """Import the checker with the repo root as cwd (it extends sys.path with a relative dir)."""
    old = os.getcwd()
    os.chdir(ROOT)
    try:
        spec = importlib.util.spec_from_file_location(
            "check_memory_records_under_test", ROOT / "scripts/hooks/check_memory_records.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        os.chdir(old)
    return module


def _git(repo: Path, *args: str, env: dict | None = None, data: bytes | None = None) -> str:
    """Run ``git -C repo args`` (extra env merged in, optional stdin) and return stripped stdout."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, input=data,
        env={**os.environ, **(env or {})},
    ).stdout.decode().strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Scratch repo; the process cwd is moved into it so the checker's git calls target it."""
    for name in subprocess.run(
        ["git", "rev-parse", "--local-env-vars"], check=True, capture_output=True, text=True
    ).stdout.split():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    work = tmp_path / "repo"
    work.mkdir()
    _git(work, "init", "-q")
    monkeypatch.chdir(work)
    return work


def _put(repo: Path, name: str, payload: bytes, env: dict | None = None) -> str:
    """Write ``payload`` at candidates/name and stage it; return the blob OID."""
    path = repo / CAND / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    _git(repo, "add", f"{CAND}/{name}", env=env)
    return _git(repo, "rev-parse", f":{CAND}/{name}", env=env)


def _reference(mod) -> dict[str, dict]:
    """The pre-refactor implementation: one ``git cat-file blob`` subprocess per entry."""
    raw = subprocess.run(
        ["git", "ls-files", "-s", "-z", "--", str(mod.MEMORY_ROOT / "candidates")],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "surrogateescape")
    records: dict[str, dict] = {}
    for entry in (e for e in raw.split("\0") if e):
        meta, _, _name = entry.partition("\t")
        _mode, sha, _stage = meta.split()
        blob = subprocess.run(
            ["git", "cat-file", "blob", sha], capture_output=True, check=True
        ).stdout
        data = json.loads(blob.decode("utf-8-sig"))
        if isinstance(data, dict) and data.get("id"):
            records[data["id"]] = data
    return records


def _corpus(repo: Path) -> None:
    """Stage the shared corpus: valid records, a BOM, multi-line JSON, unicode, no-id and list files."""
    _put(repo, "a.json", json.dumps({"id": "aaa", "claim": "one"}).encode())
    _put(repo, "b.json", b'{\n  "id": "bbb",\n  "claim": "multi\\nline",\n  "x": [1,\n 2]\n}\n')
    _put(repo, "c.json", b"\xef\xbb\xbf" + json.dumps({"id": "ccc", "claim": "bom"}).encode())
    _put(repo, "d.json", json.dumps({"id": "ddd", "claim": "unicode é中"}, ensure_ascii=False).encode())
    _put(repo, "noid.json", b'{"claim": "no id"}')
    _put(repo, "list.json", b"[1, 2]")


def test_result_map_equals_reference_implementation(mod, repo: Path) -> None:
    """The batched reader returns the same id-to-record map as the per-blob reference."""
    _corpus(repo)
    got = mod.tracked_candidate_records()
    assert got == _reference(mod)
    assert set(got) == {"aaa", "bbb", "ccc", "ddd"}


def test_raw_payloads_are_byte_identical(mod, repo: Path) -> None:
    """Batched blob bytes (NUL, blank lines, empty) equal what ``git cat-file blob`` returns."""
    payloads = [b'{"id":"x"}', b"line1\nline2\n\n", b"\x00\xff\n\n", b"", b"{\n}\n"]
    oids = [_put(repo, f"p{i}.json", p) for i, p in enumerate(payloads)]
    blobs = mod.read_blobs_batch(oids)
    for oid, payload in zip(oids, payloads):
        assert blobs[oid] == payload
        assert blobs[oid] == subprocess.run(
            ["git", "cat-file", "blob", oid], capture_output=True, check=True
        ).stdout


def test_duplicate_oids_are_read_once_and_every_entry_resolves(mod, repo: Path) -> None:
    """Entries sharing one blob OID are requested once and still all resolve."""
    same = json.dumps({"id": "dup1", "claim": "same bytes"}).encode()
    o1 = _put(repo, "one.json", same)
    o2 = _put(repo, "two.json", same)
    assert o1 == o2
    assert mod.read_blobs_batch([o1, o2, o1]) == {o1: same}
    assert mod.tracked_candidate_records() == _reference(mod) == {"dup1": json.loads(same)}


def test_duplicate_ids_last_encountered_wins_like_reference(mod, repo: Path) -> None:
    """Two records with the same id resolve to the later index entry, as in the reference."""
    _put(repo, "a.json", json.dumps({"id": "same", "claim": "first"}).encode())
    _put(repo, "b.json", json.dumps({"id": "same", "claim": "second"}).encode())
    got = mod.tracked_candidate_records()
    assert got == _reference(mod)
    assert got["same"]["claim"] == "second"


def test_malformed_record_raises_value_error_like_reference(mod, repo: Path) -> None:
    """A malformed JSON record raises ValueError, in the reader and the reference alike."""
    _put(repo, "ok.json", b'{"id": "ok"}')
    _put(repo, "bad.json", b'{"id": ')
    with pytest.raises(ValueError):
        mod.tracked_candidate_records()
    with pytest.raises(ValueError):
        _reference(mod)


def test_non_utf8_record_raises_value_error(mod, repo: Path) -> None:
    """A record that is not valid UTF-8 raises ValueError rather than being skipped."""
    _put(repo, "bad.json", b'{"id": "\xff"}')
    with pytest.raises(ValueError):
        mod.tracked_candidate_records()


def test_empty_candidate_directory_yields_empty_map(mod, repo: Path) -> None:
    """With no staged candidates the reader returns an empty map."""
    assert mod.tracked_candidate_records() == {}


def test_alternate_index_is_honoured(mod, repo: Path, tmp_path: Path) -> None:
    """GIT_INDEX_FILE is honoured: the alternate index, not the default one, is read."""
    _put(repo, "default.json", b'{"id": "indefault"}')
    alt = {"GIT_INDEX_FILE": str(tmp_path / "alt-index")}
    _put(repo, "alt.json", b'{"id": "inalt"}', env=alt)
    os.environ["GIT_INDEX_FILE"] = alt["GIT_INDEX_FILE"]
    try:
        got = mod.tracked_candidate_records()
        ref = _reference(mod)
    finally:
        del os.environ["GIT_INDEX_FILE"]
    assert got == ref
    assert set(got) == {"inalt"}  # the alternate index holds only the file added to it
    assert set(mod.tracked_candidate_records()) == {"indefault"}


def test_encounter_order_is_index_order(mod, repo: Path) -> None:
    """Records come back in git index (path-sorted) order, not insertion order."""
    for name, rid in [("z.json", "zz"), ("a.json", "aa"), ("m.json", "mm")]:
        _put(repo, name, json.dumps({"id": rid}).encode())
    assert list(mod.tracked_candidate_records()) == ["aa", "mm", "zz"]  # git index is path-sorted


# --- strict response parsing, driven through an injected child -------------------------------

def _fake(monkeypatch, mod, stdout: bytes, returncode: int = 0, stderr: bytes = b"") -> None:
    """Replace ``subprocess.run`` for ``git cat-file --batch`` with a canned result; others run for real."""
    real = subprocess.run

    def run(cmd, *a, **k):
        """Return the canned batch result for ``git cat-file --batch``, else delegate to the real run."""
        if cmd[:3] == ["git", "cat-file", "--batch"]:
            return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
        return real(cmd, *a, **k)

    monkeypatch.setattr(mod.subprocess, "run", run)


OID = "a" * 40
OID2 = "b" * 40


def test_missing_object_is_rejected(mod, monkeypatch) -> None:
    """A ``missing`` response for a requested OID is rejected."""
    _fake(monkeypatch, mod, f"{OID} missing\n".encode())
    with pytest.raises(ValueError, match="missing"):
        mod.read_blobs_batch([OID])


def test_non_blob_type_is_rejected(mod, monkeypatch) -> None:
    """A response whose object type is not ``blob`` is rejected."""
    _fake(monkeypatch, mod, f"{OID} tree 2\nxx\n".encode())
    with pytest.raises(ValueError, match="not a blob"):
        mod.read_blobs_batch([OID])


def test_echoed_oid_mismatch_is_rejected(mod, monkeypatch) -> None:
    """A response echoing a different OID than requested is rejected."""
    _fake(monkeypatch, mod, f"{OID2} blob 2\nxx\n".encode())
    with pytest.raises(ValueError, match="requested"):
        mod.read_blobs_batch([OID])


@pytest.mark.parametrize("body", [b"x", b"xx", b"xxy"])
def test_truncated_or_misframed_payload_is_rejected(mod, monkeypatch, body: bytes) -> None:
    """A payload shorter or longer than its declared size, or unframed, is rejected as truncated."""
    _fake(monkeypatch, mod, f"{OID} blob 3\n".encode() + body)
    with pytest.raises(ValueError, match="truncated"):
        mod.read_blobs_batch([OID])


def test_missing_response_is_rejected(mod, monkeypatch) -> None:
    """Fewer responses than requested OIDs is rejected."""
    _fake(monkeypatch, mod, f"{OID} blob 1\nx\n".encode())
    with pytest.raises(ValueError, match="missing response"):
        mod.read_blobs_batch([OID, OID2])


def test_extra_response_is_rejected(mod, monkeypatch) -> None:
    """More responses than requested OIDs is rejected as extra output."""
    _fake(monkeypatch, mod, f"{OID} blob 1\nx\n{OID2} blob 1\ny\n".encode())
    with pytest.raises(ValueError, match="extra output"):
        mod.read_blobs_batch([OID])


def test_malformed_header_is_rejected(mod, monkeypatch) -> None:
    """A response header that does not parse is rejected."""
    _fake(monkeypatch, mod, b"garbage\n")
    with pytest.raises(ValueError, match="malformed header"):
        mod.read_blobs_batch([OID])


def test_nonzero_child_exit_is_rejected_with_stderr(mod, monkeypatch) -> None:
    """A nonzero child exit is rejected and carries the child's stderr."""
    _fake(monkeypatch, mod, b"", returncode=3, stderr=b"fatal: boom\n")
    with pytest.raises(ValueError, match=r"exit 3.*fatal: boom"):
        mod.read_blobs_batch([OID])


def test_failing_real_child_via_stub_git_is_reported_by_main(repo: Path, tmp_path: Path) -> None:
    """A git whose ``cat-file --batch`` dies makes the gate fail with a clear message."""
    # Windows starts only a real git.exe, so the stub sits in the interpreter, not on PATH: the
    # one command is replaced by a real child that dies.
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import subprocess, sys\n"
        "real_init = subprocess.Popen.__init__\n"
        "dying = \"import sys; print('stub: induced failure', file=sys.stderr); sys.exit(5)\"\n"
        "def init(self, args, *rest, **kwargs):\n"
        "    if args == ['git', 'cat-file', '--batch']:\n"
        "        args = [sys.executable, '-S', '-c', dying]\n"
        "    real_init(self, args, *rest, **kwargs)\n"
        "subprocess.Popen.__init__ = init\n",
        encoding="utf-8",
    )
    _put(repo, "tracked.json", b'{"id": "t"}')
    memdir = repo / ".agent/memory"
    for rel in ("scripts/hooks/check_memory_records.py", "scripts/hooks/memory_id_allowlist.json",
                ".agent/memory/cluster.py", ".agent/harness/text.py", ".agent/harness/salience.py"):
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((ROOT / rel).read_bytes())
    staged = memdir / "semantic" / "s.jsonl"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text('{"a": 1}\n')
    _git(repo, "add", ".agent/memory/semantic/s.jsonl")
    done = subprocess.run(
        [sys.executable, "scripts/hooks/check_memory_records.py"], cwd=repo, capture_output=True,
        text=True, env={**os.environ, "PYTHONPATH": str(site_dir)},
    )
    assert done.returncode == 1
    assert "tracked corpus" in done.stderr and "exit 5" in done.stderr and "induced failure" in done.stderr
