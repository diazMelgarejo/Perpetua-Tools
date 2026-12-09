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
    """Return staged added/changed/renamed ``.json`` and ``.jsonl`` paths under the memory root."""
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    return [Path(p) for p in out if p.startswith(str(MEMORY_ROOT)) and (p.endswith(".json") or p.endswith(".jsonl"))]


def tracked_candidate_records() -> dict[str, dict]:
    """Load tracked candidate JSON files into a dict keyed by record id."""
    out = subprocess.run(
        ["git", "ls-files", str(MEMORY_ROOT / "candidates")],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    records: dict[str, dict] = {}
    for line in out:
        data = json.loads(Path(line).read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and data.get("id"):
            records[data["id"]] = data
    return records


def derived_candidate_ids(claim: str, conditions: list | tuple | None = None) -> set[str]:
    """Ids the memory tooling may mint for this claim."""
    return {
        pattern_id(claim, conditions or []),
        hashlib.sha256((claim or "").encode("utf-8")).hexdigest()[:12],
    }


def load_id_allowlist(path: Path = ID_ALLOWLIST) -> dict[str, set[str]]:
    """Ids whose claim was corrected after minting, keyed to provable derivations.

    An entry only counts if its id derives from the entry's own recorded
    original claim/conditions, so the list cannot launder an invented id.
    """
    if not path.exists():
        return {}
    doc = strict_json(path.read_text(encoding="utf-8"), str(path))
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
) -> None:
    """Validate one staged candidate record and append any problems to ``problems``.

    Checks schema fields, id derivation (or allowlist), status, duplicate claims, the supersedes
    target, and a reviewer decision for records under graduated/ or rejected/.
    """
    data = strict_json(path.read_text(encoding="utf-8-sig"), str(path))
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
    for path in paths:
        if path.suffix == ".jsonl":
            for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
                if line.strip():
                    try:
                        strict_json(line, f"{path}:{number}")
                    except ValueError as exc:
                        problems.append(str(exc))
        elif path.suffix == ".json" and "candidates" in path.parts:
            try:
                validate_candidate(path, problems, tracked, tracked_claims)
            except ValueError as exc:
                problems.append(str(exc))
        elif path.suffix == ".json":
            try:
                strict_json(path.read_text(encoding="utf-8-sig"), str(path))
            except ValueError as exc:
                problems.append(str(exc))
    for problem in problems:
        print(f"MEMORY-RECORDS: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
