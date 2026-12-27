"""Tests for the explicit cross-repository endpoint-policy stack resolver."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "review"
    / "resolve_orama_policy_ref.py"
)
_SPEC = importlib.util.spec_from_file_location("resolve_orama_policy_ref", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

_PT_BRANCH = "fix/pt-pipeline-endpoint-tls-20260917"
_ORAMA_PEER_BRANCH = "cursor/tiered-pipeline-runtime-fb76"


def test_open_peer_pull_uses_orama_branch_not_pt_name() -> None:
    """A declared open stack selects its peer branch rather than the PT branch."""
    assert (
        _MODULE.resolve_orama_policy_ref(_PT_BRANCH, pull_merged=False)
        == _ORAMA_PEER_BRANCH
    )


def test_quoted_ci_head_ref_still_matches_stack_key() -> None:
    """Quoted CI input resolves to the same declared stack key."""
    quoted = f'"{_PT_BRANCH}"'
    resolution = _MODULE.resolve_orama_policy_stack(quoted, pull_merged=False)
    assert resolution.head_ref == _PT_BRANCH
    assert resolution.peer_ref == _ORAMA_PEER_BRANCH
    assert resolution.declared is True
    assert resolution.source == "open-pr"


def test_merged_peer_pull_uses_main() -> None:
    """A merged peer switches the declared stack to main."""
    resolution = _MODULE.resolve_orama_policy_stack(_PT_BRANCH, pull_merged=True)
    assert resolution.peer_ref == "main"
    assert resolution.declared is True
    assert resolution.merged is True
    assert resolution.source == "merged-main"


def test_uses_same_named_ref_when_no_stack_is_declared() -> None:
    """Undeclared stacks retain same-name resolution without a guessed mapping."""
    resolution = _MODULE.resolve_orama_policy_stack("feature/shared-policy")
    assert resolution.peer_ref == "feature/shared-policy"
    assert resolution.declared is False
    assert resolution.source == "same-named-ref"


def test_records_live_orama_pr_363_peer_equivalents() -> None:
    """Historical explicit peer metadata remains available after new stack entries."""
    data = _MODULE.load_policy_stacks()
    entry = data["orama_system_refs"][_PT_BRANCH]
    assert entry["peer_ref"] == _ORAMA_PEER_BRANCH
    assert entry["peer_pull"] == 363
    assert entry["equivalents"] == ["refs/pull/363/head"]


def test_github_output_writes_unquoted_peer_ref(tmp_path: Path) -> None:
    """GitHub output contains clean resolver fields rather than JSON quoting."""
    output = tmp_path / "github_output"
    resolution = _MODULE.resolve_orama_policy_stack(_PT_BRANCH, pull_merged=False)
    _MODULE.write_github_output(resolution, str(output))
    text = output.read_text(encoding="utf-8")
    assert "peer_ref=cursor/tiered-pipeline-runtime-fb76\n" in text
    assert "declared=true\n" in text
    assert "source=open-pr\n" in text
    assert '"' not in text


def test_windows_process_stack_selects_peer_with_shared_win_exec() -> None:
    """PT #475 selects Orama #466 (win_exec mirror after #464 merged) while keeping missing-file parity fail-closed."""
    branch = "2026-11-02-001-windows-process-and-acl-hardening"
    resolution = _MODULE.resolve_orama_policy_stack(branch, pull_merged=False)
    assert resolution.peer_ref == "2026-11-03-002-win-exec-pathext-skip"
    assert resolution.declared is True
    entry = _MODULE.load_policy_stacks()["orama_system_refs"][branch]
    assert entry["peer_pull"] == 466
    assert entry["equivalents"] == ["refs/pull/466/head"]
    assert _MODULE.resolve_orama_policy_stack(branch, pull_merged=True).peer_ref == "main"


def test_memory_review_stack_pins_reviewed_orama_peer() -> None:
    """The parent review pairs with its exact Orama tree, never main fallback."""
    branch = "2026-11-08-001-memory-48h-lan-c6-fleet-synthesis"
    resolution = _MODULE.resolve_orama_policy_stack(branch, pull_merged=False)
    assert resolution.declared is True
    assert resolution.peer_ref == "e38098e57915d59d5adda65315396b99a9c0e14f"
    entry = _MODULE.load_policy_stacks()["orama_system_refs"][branch]
    assert entry["peer_pull"] == 481
    assert _MODULE.resolve_orama_policy_stack(branch, pull_merged=True).peer_ref == "main"


def test_gemini_review_stack_pins_reviewed_orama_peer() -> None:
    """The child policy pairs with the matching reviewed Google policy tree."""
    branch = "feat/gemini-3.8-flash-governance"
    resolution = _MODULE.resolve_orama_policy_stack(branch, pull_merged=False)
    assert resolution.declared is True
    assert resolution.peer_ref == "6d7cc3b0092cefa3bb20d477986d1b46d0997160"
    entry = _MODULE.load_policy_stacks()["orama_system_refs"][branch]
    assert entry["peer_pull"] == 482
    assert _MODULE.resolve_orama_policy_stack(branch, pull_merged=True).peer_ref == "main"


def test_open_peer_offers_its_pull_request_ref() -> None:
    """The ref by number still exists after the peer branch was deleted or renamed."""
    resolution = _MODULE.resolve_orama_policy_stack(_PT_BRANCH, pull_merged=False)
    assert resolution.pull_ref == "refs/pull/363/head"


def test_only_an_open_peer_branch_has_a_second_ref(tmp_path: Path) -> None:
    """A reviewed commit, main and an undeclared branch have no equivalent to fall back to."""
    pinned = _MODULE.resolve_orama_policy_stack("feat/gemini-3.8-flash-governance", pull_merged=False)
    merged = _MODULE.resolve_orama_policy_stack(_PT_BRANCH, pull_merged=True)
    undeclared = _MODULE.resolve_orama_policy_stack("feature/shared-policy")
    assert [item.pull_ref for item in (pinned, merged, undeclared)] == ["", "", ""]
    output = tmp_path / "github_output"
    _MODULE.write_github_output(pinned, str(output))
    assert "pull_ref=\n" in output.read_text(encoding="utf-8")


def test_every_declared_peer_records_its_own_pull_request() -> None:
    """The number and the recorded ref must name the same pull request, in the repository CI uses."""
    for branch, entry in _MODULE.load_policy_stacks()["orama_system_refs"].items():
        assert f"refs/pull/{entry['peer_pull']}/head" in entry["equivalents"], branch
        assert entry["peer_repository"] == "diazMelgarejo/orama-system", branch


@pytest.mark.parametrize(
    ("payload", "state"),
    [
        ({"state": "open", "merged": False}, "open"),
        ({"state": "closed", "merged": True}, "merged"),
        ({"state": "closed", "merged": False}, "closed"),
        ({}, "closed"),
    ],
)
def test_pull_state_is_open_only_when_github_says_so(
    payload: dict[str, object], state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anything GitHub does not report as open or merged is not a live peer."""
    monkeypatch.setattr(_MODULE, "_fetch_pull", lambda _repository, _number: payload)
    assert _MODULE.fetch_pull_state("owner/name", 1) == state


def test_a_closed_peer_gets_no_second_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub keeps the ref of an abandoned pull request; that is not the agreed peer."""
    monkeypatch.setattr(_MODULE, "fetch_pull_state", lambda _repository, _number: "closed")
    resolution = _MODULE.resolve_orama_policy_stack(_PT_BRANCH)
    assert (resolution.peer_ref, resolution.pull_ref) == (_ORAMA_PEER_BRANCH, "")
    assert (resolution.declared, resolution.source) == (True, "closed-pr")
