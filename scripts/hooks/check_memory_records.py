#!/usr/bin/env python3
"""Validate staged .agent/memory/** records (PT Agentic-Stack memory).

Canonical rule: .agent/AGENTS.md (memory pipeline: learn.py, graduate.py, reviewers).

Checks, in order of what actually failed in the 848da335af02 incident:
1. Strict JSON (duplicate keys and NaN/Infinity are errors, not warnings).
2. JSONL line strictness for episodic/semantic files.
3. Candidate schema: required fields (id, key, name, claim, status,
   decisions[]); known top-level fields only.
4. Id derivation: id must match cluster.pattern_id(claim, conditions)
   (learn.py / auto-dream) or sha256(claim).hexdigest()[:12] (legacy hook
   mint). Random hand-written ids still fail. A claim corrected after
   minting is honoured only via scripts/hooks/memory_id_allowlist.json,
   whose entry must itself prove the id derives from the original claim.
5. Normalized-claim duplicate detection against the tracked corpus (the
   validate.py heuristic, applied at the hook).
6. Supersedes/links must reference records that exist in the tracked
   candidates/graduated set (no dangling supersession).
7. Directly staged candidates under graduated/ or rejected/ must carry a
   decisions[] entry with a non-empty reviewer for the terminal action
   (blocks self-graduation / schema-by-guess at the hook).

Exit 1 lists every failing staged file. Reference cards and working
narratives (.md) are not schema-validated (repo_hygiene covers their
content). This is PT's own memory discipline per the OSSF-1 saga boundary
-- not a copy of the orama OSSF-1 hook, which gates SKILL.md files only.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

MEMORY_ROOT = Path(".agent/memory")
ID_ALLOWLIST = Path(__file__).with_name("memory_id_allowlist.json")
sys.path.insert(0, str(MEMORY_ROOT))
from cluster import pattern_id  # noqa: E402


def _no_duplicate_pairs(pairs):
    """``object_pairs_hook`` that builds a dict but raises ValueError on a repeated key."""
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate JSON key: {key}")
        seen[key] = value
    return seen


def _reject_constant(name):
    """``parse_constant`` hook that raises ValueError for NaN or Infinity."""
    raise ValueError(f"non-finite JSON constant: {name}")


def strict_json(text: str, origin: str):
    """Parse JSON rejecting duplicate keys and non-finite numbers; errors name ``origin``."""
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_pairs,
            parse_constant=_reject_constant,
        )
    except ValueError as exc:
        raise ValueError(f"{origin}: invalid JSON: {exc}") from exc


def staged_files() -> list[Path]:
    """Return staged added/changed/renamed ``.json`` and ``.jsonl`` paths under the memory root.

    ``git diff --cached`` reads the index named by ``GIT_INDEX_FILE`` when it is set.
    """
    raw = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "surrogateescape")
    out = [p for p in raw.split("\0") if p]
    # Git reports "/" on every system; str(Path) would not match on Windows and check nothing.
    prefix = MEMORY_ROOT.as_posix() + "/"
    return [Path(p) for p in out if p.startswith(prefix) and (p.endswith(".json") or p.endswith(".jsonl"))]


def read_index_text(path: Path | str) -> str:
    """Return the staged bytes of ``path`` (``git show :path``, honouring ``GIT_INDEX_FILE``) as text.

    Raises ``ValueError`` naming the path when the index holds no blob for it, so the
    caller reports it as a problem instead of falling back to the worktree copy.
    """
    result = subprocess.run(
        ["git", "show", f":{Path(path).as_posix()}"], capture_output=True,
    )
    if result.returncode != 0:
        raise ValueError(f"{path}: not readable from the index")
    try:
        return result.stdout.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path}: staged content is not UTF-8: {exc}") from exc


def _indexed_candidate_oids() -> list[str]:
    """Full blob OIDs of the indexed candidate paths, in index (encounter) order.

    One ``git ls-files --stage -z`` call (path, mode, stage, OID); honours ``GIT_INDEX_FILE``.
    """
    raw = subprocess.run(
        ["git", "ls-files", "--stage", "-z", "--", (MEMORY_ROOT / "candidates").as_posix()],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "surrogateescape")
    oids: list[str] = []
    for entry in (e for e in raw.split("\0") if e):
        meta, _, _name = entry.partition("\t")
        _mode, oid, _stage = meta.split()
        oids.append(oid)
    return oids


def read_blobs_batch(oids: list[str]) -> dict[str, bytes]:
    """Read every blob in ``oids`` with a single ``git cat-file --batch`` child.

    Returns ``{oid: raw bytes}``. Each response header ``<oid> <type> <size>\\n`` is parsed and
    exactly ``size`` payload bytes plus the trailing LF are consumed (payloads are never split
    on newlines). Raises ``ValueError`` for a missing object, a non-blob type, an echoed OID that
    differs from the request, a truncated payload, extra output, or a non-zero child exit.

    ``communicate()`` feeds all requests at once, which is fine for this corpus (a few MB);
    larger corpora should chunk the requests, or stream with coordinated reads and writes,
    to avoid a stdin/stdout pipe deadlock.
    """
    unique = list(dict.fromkeys(oids))
    if not unique:
        return {}
    proc = subprocess.run(
        ["git", "cat-file", "--batch"],
        input="".join(f"{oid}\n" for oid in unique).encode("ascii"),
        capture_output=True,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"git cat-file --batch failed (exit {proc.returncode}): {detail}")
    out = proc.stdout
    pos = 0
    blobs: dict[str, bytes] = {}
    for oid in unique:
        eol = out.find(b"\n", pos)
        if eol < 0:
            raise ValueError(f"git cat-file --batch: missing response for {oid}")
        header = out[pos:eol].decode("utf-8", "replace")
        pos = eol + 1
        parts = header.split()
        if len(parts) == 2 and parts[1] == "missing":
            raise ValueError(f"git cat-file --batch: object {oid} is missing")
        if len(parts) != 3 or not parts[2].isdigit():
            raise ValueError(f"git cat-file --batch: malformed header for {oid}: {header!r}")
        got, kind, size = parts[0], parts[1], int(parts[2])
        if got != oid:
            raise ValueError(f"git cat-file --batch: requested {oid} but received {got}")
        if kind != "blob":
            raise ValueError(f"git cat-file --batch: object {oid} is a {kind}, not a blob")
        end = pos + size
        if end + 1 > len(out) or out[end:end + 1] != b"\n":
            raise ValueError(f"git cat-file --batch: truncated payload for {oid}")
        blobs[oid] = out[pos:end]
        pos = end + 1
    if pos != len(out):
        raise ValueError("git cat-file --batch: unexpected extra output after the last response")
    return blobs


def tracked_candidate_records() -> dict[str, dict]:
    """Load candidate JSON blobs from the index into a dict keyed by record id.

    Blobs are read in one batched ``git cat-file --batch`` call; semantics are unchanged
    (BOM-tolerant UTF-8 decode, plain ``json.loads``, later records win on a duplicate id).
    """
    oids = _indexed_candidate_oids()
    blobs = read_blobs_batch(oids)
    records: dict[str, dict] = {}
    for oid in oids:
        data = json.loads(blobs[oid].decode("utf-8-sig"))
        if isinstance(data, dict) and data.get("id"):
            records[data["id"]] = data
    return records


def derived_candidate_ids(claim: str, conditions: list | tuple | None = None) -> set[str]:
    """Ids the memory tooling may mint for this claim."""
    return {
        pattern_id(claim, conditions or []),
        hashlib.sha256((claim or "").encode("utf-8")).hexdigest()[:12],
    }


def load_id_allowlist(path: Path = ID_ALLOWLIST, text: str | None = None) -> dict[str, set[str]]:
    """Ids whose claim was corrected after minting, keyed to provable derivations.

    An entry only counts if its id derives from the entry's own recorded
    original claim/conditions, so the list cannot launder an invented id.
    When ``text`` is given it is parsed instead of reading ``path`` from disk.
    """
    if text is None:
        if not path.exists():
            return {}
        text = path.read_text(encoding="utf-8")
    doc = strict_json(text, str(path))
    allowed: dict[str, set[str]] = {}
    for entry in doc.get("entries", []):
        entry_id = entry.get("id")
        original = entry.get("original_claim")
        if not entry_id or not original:
            continue
        if entry_id in derived_candidate_ids(original, entry.get("original_conditions") or []):
            allowed.setdefault(entry_id, set()).add(entry_id)
    return allowed


def normalized(text: str) -> str:
    """Lowercase ``text``, replace punctuation with spaces and collapse whitespace."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (text or "").lower())).strip()


def validate_candidate(
    path: Path,
    problems: list[str],
    tracked: dict[str, dict],
    tracked_claims: set[str],
    id_allowlist: dict[str, set[str]] | None = None,
    text: str | None = None,
) -> None:
    """Validate one staged candidate record and append any problems to ``problems``.

    Checks schema fields, id derivation (or allowlist), status, duplicate claims, the supersedes
    target, and a reviewer decision for records under graduated/ or rejected/. ``text`` is the
    record content to validate (main passes the staged blob); without it the file is read from disk.
    """
    if text is None:
        text = path.read_text(encoding="utf-8-sig")
    data = strict_json(text, str(path))
    if not isinstance(data, dict):
        problems.append(f"{path}: top-level JSON must be an object")
        return
    required = {"id", "key", "name", "claim", "status", "decisions"}
    missing = sorted(required - data.keys())
    if missing:
        problems.append(f"{path}: missing required fields: {missing}")
        return
    allowed_ids = derived_candidate_ids(data["claim"], data.get("conditions") or [])
    if id_allowlist is None:
        id_allowlist = load_id_allowlist()
    if data["id"] not in allowed_ids and data["id"] not in id_allowlist:
        expected = ", ".join(sorted(allowed_ids))
        problems.append(
            f"{path}: id {data['id']!r} is not a memory-tooling derivation of "
            f"the claim (expected one of: {expected}) -- ids must be minted by "
            f"learn.py or the legacy sha256(claim) helper, never invented"
        )
    if data.get("status") not in {"staged", "accepted", "provisional", "graduated", "rejected"}:
        problems.append(f"{path}: unknown status {data.get('status')!r}")
    if normalized(data["claim"]) in tracked_claims and data["id"] not in tracked:
        problems.append(
            f"{path}: normalized claim duplicates an already-tracked graduated "
            f"record -- supersede via a link to the existing record, never duplicate"
        )
    supersedes = data.get("supersedes")
    if supersedes and supersedes.replace("lesson_", "") not in tracked:
        problems.append(
            f"{path}: supersedes target {supersedes!r} does not exist in the "
            f"tracked graduated corpus"
        )
    # Terminal-lane candidates must show an evidence-backed review decision
    # (author of a record cannot be its only graduation reviewer signal).
    if "graduated" in path.parts or "rejected" in path.parts:
        decisions = data.get("decisions")
        if not isinstance(decisions, list) or not decisions:
            problems.append(
                f"{path}: graduated/rejected candidates require a non-empty "
                f"decisions[] list with a reviewer (no self-graduation)"
            )
        else:
            terminal = {"graduated", "accepted", "rejected"}
            reviewed = [
                d for d in decisions
                if isinstance(d, dict)
                and d.get("action") in terminal
                and isinstance(d.get("reviewer"), str)
                and d.get("reviewer").strip()
            ]
            if not reviewed:
                problems.append(
                    f"{path}: no decisions[] entry with action in "
                    f"{sorted(terminal)} and a non-empty reviewer -- "
                    f"blocks self-graduation at the hook"
                )


def _staged_allowlist_text() -> str:
    """Return the staged id-allowlist text; an index without the file yields an empty allowlist."""
    probe = subprocess.run(
        ["git", "cat-file", "-e", f":{_allowlist_repo_path()}"], capture_output=True,
    )
    if probe.returncode != 0:
        return '{"entries": []}'
    return read_index_text(_allowlist_repo_path())


def _allowlist_repo_path() -> str:
    """Repo-relative POSIX path of the id allowlist file."""
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True,
    ).stdout.strip()
    return ID_ALLOWLIST.resolve().relative_to(Path(top).resolve()).as_posix()


def main() -> int:
    """Validate all staged memory records; print problems to stderr and return the exit code."""
    paths = staged_files()
    if not paths:
        return 0
    problems: list[str] = []
    try:
        tracked = tracked_candidate_records()
    except ValueError as exc:
        problems.append(f"tracked corpus: {exc}")
        tracked = {}
    tracked_claims = {
        normalized(record["claim"]) for record in tracked.values() if record.get("claim")
    }
    try:
        id_allowlist = load_id_allowlist(text=_staged_allowlist_text())
    except ValueError as exc:
        problems.append(f"id allowlist: {exc}")
        id_allowlist = {}
    for path in paths:
        try:
            text = read_index_text(path)
            if path.suffix == ".jsonl":
                for number, line in enumerate(text.splitlines(), 1):
                    if line.strip():
                        try:
                            strict_json(line, f"{path}:{number}")
                        except ValueError as exc:
                            problems.append(str(exc))
            elif "candidates" in path.parts:
                validate_candidate(
                    path, problems, tracked, tracked_claims, id_allowlist, text=text
                )
            else:
                strict_json(text, str(path))
        except ValueError as exc:
            problems.append(str(exc))
    for problem in problems:
        print(f"MEMORY-RECORDS: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
