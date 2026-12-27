"""Rules for the GitHub workflows: event values are data, and one failure hides no other result."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

from test_install_openclaw_runtime import _find_bash

_ROOT = Path(__file__).resolve().parents[1]
_FILES = sorted(
    path
    for pattern in ("workflows/*.yml", "workflows/*.yaml", "actions/**/action.yml", "actions/**/action.yaml")
    for path in (_ROOT / ".github").glob(pattern)
)
_EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)
_SHA_BASE = "1" * 40
_SHA_HEAD = "2" * 40


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _jobs(document: dict[str, Any]) -> dict[str, Any]:
    """Return the jobs of a workflow; a composite action counts as one job."""
    return document.get("jobs") or {"action": document.get("runs") or {}}


def _steps(document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for job in _jobs(document).values():
        yield from job.get("steps") or []


def _ci() -> dict[str, Any]:
    return _load(_ROOT / ".github" / "workflows" / "ci.yml")


def _step(job: str, key: str, value: str) -> dict[str, Any]:
    return next(step for step in _ci()["jobs"][job]["steps"] if step.get(key) == value)


@pytest.mark.parametrize("path", _FILES, ids=lambda path: path.name)
def test_no_expression_is_pasted_into_a_script(path: Path) -> None:
    """GitHub pastes an expression into the source before the shell runs; pass it through env."""
    for step in _steps(_load(path)):
        scripts = [step.get("run") or "", str((step.get("with") or {}).get("script") or "")]
        for script in scripts:
            assert _EXPRESSION.findall(script) == [], step.get("name")


@pytest.mark.parametrize("path", _FILES, ids=lambda path: path.name)
def test_no_condition_takes_base_ref_for_the_direct_base(path: Path) -> None:
    """In a GitHub stack, github.base_ref names the base of the whole stack, for every member."""
    document = _load(path)
    conditions = [str(job.get("if") or "") for job in _jobs(document).values()]
    conditions += [str(step.get("if") or "") for step in _steps(document)]
    assert [text for text in conditions if "github.base_ref" in text] == []


def test_a_stacked_pull_request_gets_no_registry_secrets() -> None:
    """The scanner comes from the pull request, so only one that targets main itself gets them."""
    step = _step("git-hygiene", "name", "Provision verboten-literals for CI")
    assert step["if"] == "github.event_name != 'pull_request' || github.event.pull_request.base.ref == 'main'"
    holders = [
        candidate.get("name")
        for path in _FILES
        for candidate in _steps(_load(path))
        if "OPENCLAW_VERBOTEN_LITERALS" in str(candidate.get("env") or "")
    ]
    assert holders == ["Provision verboten-literals for CI"]


def test_merge_claims_compare_the_exact_event_commits() -> None:
    """Commit ids need no quoting rules, and leave out the merge commit that GitHub makes."""
    step = _step("merge-claims-guard", "id", "range")
    assert step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha || github.event.before }}"
    assert step["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha || github.sha }}"


def test_a_full_checkout_is_not_made_shallow_again() -> None:
    """fetch --depth cuts the history of the base, so old commits look new in base..head."""
    for path in _FILES:
        for name, job in _jobs(_load(path)).items():
            steps = job.get("steps") or []
            full = any((step.get("with") or {}).get("fetch-depth") == 0 for step in steps)
            shallow = [step.get("name") for step in steps if re.search(r"fetch\b.*--depth", step.get("run") or "")]
            assert not (full and shallow), f"{path.name}: {name}: {shallow}"


def test_lint_and_tests_do_not_wait_for_hygiene() -> None:
    """A peer repository that cannot be checked out must not hide this repository's test result."""
    assert "needs" not in _ci()["jobs"]["lint-and-test"]


def test_declared_peer_is_tried_twice_and_never_replaced_by_main() -> None:
    """The branch first, then the same pull request by number, then a failure."""
    first = _step("git-hygiene", "id", "checkout-orama-pr")
    second = _step("git-hygiene", "id", "checkout-orama-pull")
    failure = _step("git-hygiene", "name", "Fail if declared Orama peer checkout failed")
    assert first["continue-on-error"] is True and second["continue-on-error"] is True
    assert second["with"]["ref"] == "${{ steps.orama-policy-ref.outputs.pull_ref }}"
    assert "steps.orama-policy-ref.outputs.pull_ref != ''" in second["if"]
    for outcome in ("steps.checkout-orama-pr.outcome", "steps.checkout-orama-pull.outcome"):
        assert f"{outcome} != 'success'" in failure["if"]
    assert "exit 1" in failure["run"]
    fallback = _step("git-hygiene", "name", "Checkout orama-system (main fallback)")
    assert "steps.orama-policy-ref.outputs.declared != 'true'" in fallback["if"]


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        (_SHA_BASE, f"range={_SHA_BASE}..{_SHA_HEAD}"),
        ("0" * 40, f"range={_SHA_HEAD}~1..{_SHA_HEAD}"),
        ("", f"range={_SHA_HEAD}~1..{_SHA_HEAD}"),
        ("$(touch pasted)`touch pasted`", f"range=$(touch pasted)`touch pasted`..{_SHA_HEAD}"),
    ],
)
def test_range_step_writes_its_input_unchanged(base: str, expected: str, tmp_path: Path) -> None:
    """Run the step itself: a new branch has no base, and shell characters stay plain text."""
    environment = {**os.environ, "BASE_SHA": base, "HEAD_SHA": _SHA_HEAD, "GITHUB_OUTPUT": "output"}
    script = _step("merge-claims-guard", "id", "range")["run"]
    subprocess.run([_find_bash(), "-ec", script], cwd=tmp_path, env=environment, check=True, timeout=30)
    assert (tmp_path / "output").read_text(encoding="utf-8") == expected + "\n"
    assert not (tmp_path / "pasted").exists()
