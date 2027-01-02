"""Subagent cost reporting (v1.1 W3): contract, ledger, routes and router trace fields.

The routes are off unless PT_SUBAGENT_REPORTING=1. No test here uses the network.
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from orchestrator import fastapi_app, frugality_router
from orchestrator.contracts import SubagentCall
from orchestrator.control_plane_auth import (
    control_plane_path_scope,
    pt_path_requires_auth,
)
from orchestrator.cost_guard import CostGuard, SubagentCallConflictError
from orchestrator.frugality_router import ToolCallSpec, resolve_route

_FLAG = "PT_SUBAGENT_REPORTING"
_URL = "/v1/subagents/calls"


def _call(**overrides) -> dict:
    """A valid report body."""
    body = {
        "call_id": "call-1",
        "parent_id": "parent-1",
        "agent_type": "executor",
        "model": "qwen3.5:9b-mlx",
        "tier": 1,
        "est_input_tokens": 100,
        "est_output_tokens": 20,
        "est_cost_usd": 0.25,
        "status": "started",
    }
    body.update(overrides)
    return body


# ── contract ──────────────────────────────────────────────────────────────────


def test_contract_accepts_valid_call():
    call = SubagentCall(**_call(model="deepseek-ai/DeepSeek-V4-Flash"))
    assert call.tier == 1
    assert call.escalation_reason is None


@pytest.mark.parametrize("tier", [3, 4, 5, 6])
@pytest.mark.parametrize("reason", [None, "", "   "])
def test_contract_tier_three_and_above_needs_reason(tier, reason):
    with pytest.raises(ValidationError):
        SubagentCall(**_call(tier=tier, escalation_reason=reason))


def test_contract_tier_three_with_reason_is_accepted():
    assert SubagentCall(**_call(tier=3, escalation_reason="local models down")).tier == 3


@pytest.mark.parametrize(
    "overrides",
    [
        {"prompt": "do the thing"},
        {"parent_request_id": "p"},
        {"tier": -1},
        {"tier": 7},
        {"tier": True},
        {"est_input_tokens": -1},
        {"est_output_tokens": 1.5},
        {"est_input_tokens": 10**13},
        {"est_cost_usd": -0.01},
        {"est_cost_usd": float("nan")},
        {"est_cost_usd": float("inf")},
        {"status": "done"},
        {"call_id": ""},
        {"call_id": "c" * 129},
        {"parent_id": "a/b"},
        {"agent_type": "a" * 65},
        {"agent_type": "two words"},
        {"model": "m" * 129},
        {"model": "/opt/models/x"},
        {"model": "C:/models/x"},
        {"model": "a/../b"},
        {"escalation_reason": "r" * 257},
        {"escalation_reason": "line\nline"},
    ],
)
def test_contract_refuses_bad_values(overrides):
    with pytest.raises(ValidationError):
        SubagentCall(**_call(**overrides))


@pytest.mark.parametrize("field", sorted(_call()))
def test_contract_requires_every_table_field(field):
    body = _call()
    del body[field]
    with pytest.raises(ValidationError):
        SubagentCall(**body)


# ── ledger ────────────────────────────────────────────────────────────────────


def test_ledger_sums_by_parent_and_is_idempotent(tmp_path):
    guard = CostGuard(state_dir=str(tmp_path))
    guard.record_subagent_call(SubagentCall(**_call()))
    guard.record_subagent_call(SubagentCall(**_call()))
    guard.record_subagent_call(SubagentCall(**_call(call_id="call-2", est_cost_usd=0.5)))
    guard.record_subagent_call(SubagentCall(**_call(call_id="other", parent_id="parent-2")))
    assert CostGuard(state_dir=str(tmp_path)).subagent_summary("parent-1") == {
        "parent_id": "parent-1",
        "calls": 2,
        "est_cost_usd": 0.75,
        "est_input_tokens": 200,
        "est_output_tokens": 40,
    }


def test_ledger_status_update_replaces_row_and_stale_start_is_ignored(tmp_path):
    guard = CostGuard(state_dir=str(tmp_path))
    guard.record_subagent_call(SubagentCall(**_call()))
    guard.record_subagent_call(SubagentCall(**_call(status="succeeded", est_cost_usd=0.4)))
    guard.record_subagent_call(SubagentCall(**_call()))  # late retry of the start report
    summary = guard.subagent_summary("parent-1")
    assert (summary["calls"], summary["est_cost_usd"]) == (1, 0.4)


def test_ledger_refuses_call_id_under_another_parent(tmp_path):
    guard = CostGuard(state_dir=str(tmp_path))
    guard.record_subagent_call(SubagentCall(**_call()))
    with pytest.raises(SubagentCallConflictError):
        guard.record_subagent_call(SubagentCall(**_call(parent_id="parent-2")))
    assert guard.subagent_summary("parent-2")["calls"] == 0


def test_ledger_reports_do_not_touch_the_budget(tmp_path):
    guard = CostGuard(state_dir=str(tmp_path))
    before = guard.snapshot()
    guard.record_subagent_call(SubagentCall(**_call(est_cost_usd=1000.0)))
    assert guard.snapshot()["daily_spend"] == before["daily_spend"]
    assert guard.in_flight() == 0.0


# ── routes ────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path, monkeypatch):
    """App client with a throwaway ledger and auth disabled (dev mode)."""
    monkeypatch.setattr(fastapi_app, "cost_guard", CostGuard(state_dir=str(tmp_path)))
    monkeypatch.setenv("ORAMA_INSECURE_DEV", "1")
    monkeypatch.delenv(_FLAG, raising=False)
    return TestClient(fastapi_app.app)


@pytest.mark.parametrize("flag", [None, "0", "true"])
def test_routes_404_when_off_even_for_bad_bodies(client, monkeypatch, flag):
    if flag is not None:
        monkeypatch.setenv(_FLAG, flag)
    assert client.post(_URL, json=_call()).status_code == 404
    assert client.post(_URL, json={"prompt": "x"}).status_code == 404
    assert client.post(_URL, content=b"not json").status_code == 404
    assert client.get("/v1/subagents/parent-1/summary").status_code == 404


def test_routes_record_and_summarise(client, monkeypatch):
    monkeypatch.setenv(_FLAG, "1")
    response = client.post(_URL, json=_call())
    assert (response.status_code, response.json()) == (200, {"ok": True, "call_id": "call-1"})
    client.post(_URL, json=_call(status="succeeded"))
    client.post(_URL, json=_call(call_id="call-2"))
    assert client.get("/v1/subagents/parent-1/summary").json() == {
        "parent_id": "parent-1",
        "calls": 2,
        "est_cost_usd": 0.5,
        "est_input_tokens": 200,
        "est_output_tokens": 40,
    }


def test_route_conflict_is_409(client, monkeypatch):
    monkeypatch.setenv(_FLAG, "1")
    client.post(_URL, json=_call())
    assert client.post(_URL, json=_call(parent_id="parent-2")).status_code == 409


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"[]",
        json.dumps(_call(tier=3)).encode(),
        json.dumps(_call(prompt="secret text")).encode(),
        json.dumps(_call(est_cost_usd=float("nan"))).encode(),
    ],
)
def test_route_rejects_invalid_body_without_echoing_it(client, monkeypatch, content):
    monkeypatch.setenv(_FLAG, "1")
    response = client.post(_URL, content=content)
    assert response.status_code == 422
    assert "secret text" not in response.text


def test_route_oversized_body_is_413(client, monkeypatch):
    monkeypatch.setenv(_FLAG, "1")
    assert client.post(_URL, content=b" " * 8193).status_code == 413


@pytest.mark.parametrize("flag", [None, "1"])
def test_routes_require_the_jobs_bearer_token_first(client, monkeypatch, flag):
    """Without a token both routes answer exactly as /v1/jobs does, whatever the flag says."""
    monkeypatch.setenv("ORAMA_INSECURE_DEV", "0")
    monkeypatch.setenv("ORAMA_CONTROL_PLANE_TOKEN", "test-only-token")
    if flag is not None:
        monkeypatch.setenv(_FLAG, flag)
    jobs = client.get("/v1/jobs")
    assert jobs.status_code == 401
    for response in (
        client.post(_URL, json=_call()),
        client.get("/v1/subagents/parent-1/summary"),
    ):
        assert (response.status_code, response.json()) == (jobs.status_code, jobs.json())
    authed = {"Authorization": "Bearer test-only-token"}
    expected = 200 if flag else 404
    assert client.post(_URL, json=_call(), headers=authed).status_code == expected
    assert client.get("/v1/subagents/parent-1/summary", headers=authed).status_code == expected


# ── router traces ─────────────────────────────────────────────────────────────

_WEEK = 7 * 86_400


def _span(age: float, name: str = "frugality_router.resolve_route") -> str:
    return json.dumps({"timestamp": time.time() - age, "name": name}) + "\n"


def _route(path=None):
    spec = ToolCallSpec(in_context=True, est_tokens=42, parent_id="parent-1")
    return resolve_route(spec, trace_path=path)


def test_trace_carries_estimates(tmp_path):
    path = tmp_path / "trace.jsonl"
    _route(path)
    attributes = json.loads(path.read_text(encoding="utf-8"))["attributes"]
    assert (attributes["parent_id"], attributes["est_tokens"], attributes["est_cost_usd"]) == ("parent-1", 42, 0.0)


def test_trace_off_writes_and_removes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _route()
    assert not list(tmp_path.glob("*.jsonl*"))


def test_trace_rotates_after_seven_days_and_keeps_recent(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text(_span(_WEEK - 60), encoding="utf-8")
    _route(path)
    assert [p.name for p in tmp_path.glob("trace.jsonl*")] == ["trace.jsonl"]

    path.write_text(_span(_WEEK + 60), encoding="utf-8")
    _route(path)
    assert len(list(tmp_path.glob("trace.jsonl.*.rot"))) == 1
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1


def test_trace_removes_only_expired_files_of_its_own(tmp_path):
    path = tmp_path / "trace.jsonl"
    old = int(time.time()) - _WEEK - 60
    expired = tmp_path / f"trace.jsonl.{old}.rot"
    mixed = tmp_path / f"trace.jsonl.{old - 1}.rot"
    fresh = tmp_path / f"trace.jsonl.{int(time.time())}.rot"
    others = [tmp_path / "trace.jsonl.bak", tmp_path / f"other.jsonl.{old}.rot", tmp_path / "trace.jsonl.x.rot"]
    expired.write_text(_span(_WEEK * 2), encoding="utf-8")
    mixed.write_text(_span(_WEEK * 2) + _span(0, "pipeline.stage"), encoding="utf-8")
    fresh.write_text(_span(0), encoding="utf-8")
    for other in others:
        other.write_text(_span(_WEEK * 2), encoding="utf-8")
    _route(path)
    assert not expired.exists()
    assert mixed.exists() and fresh.exists()
    assert all(other.exists() for other in others)


@pytest.mark.parametrize("first_line", ["not json\n", "[1]\n", _span(_WEEK * 2, "pipeline.stage")])
def test_trace_never_rotates_a_file_it_did_not_start(tmp_path, first_line):
    path = tmp_path / "trace.jsonl"
    path.write_text(first_line, encoding="utf-8")
    _route(path)
    assert [p.name for p in tmp_path.glob("trace.jsonl*")] == ["trace.jsonl"]
    assert path.read_text(encoding="utf-8").startswith(first_line)


def test_trace_rotation_failure_does_not_break_routing(tmp_path, monkeypatch):
    def refuse(*_args):
        raise OSError("locked")

    path = tmp_path / "trace.jsonl"
    path.write_text(_span(_WEEK + 60), encoding="utf-8")
    monkeypatch.setattr(frugality_router.os, "replace", refuse)
    assert _route(path).tier == 0
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_summary_auth_lane_cannot_be_chosen_by_the_caller(client, monkeypatch):
    """A PT-lane token must not pass by naming a PT-lane path in the query string."""
    monkeypatch.setenv(_FLAG, "1")
    monkeypatch.setenv("ORAMA_INSECURE_DEV", "0")
    monkeypatch.setenv("ORAMA_CONTROL_PLANE_TOKEN", "orama-lane-test")
    monkeypatch.setenv("PT_CONTROL_PLANE_TOKEN", "pt-lane-test")
    response = client.get(
        "/v1/subagents/parent-1/summary?path=/pipelines",
        headers={"Authorization": "Bearer pt-lane-test"},
    )
    assert response.status_code == 401


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_summary_is_guarded_by_the_auth_middleware(method):
    assert pt_path_requires_auth("/v1/subagents/parent-1/summary", method) is True
    assert control_plane_path_scope("/v1/subagents/parent-1/summary") == control_plane_path_scope("/v1/jobs")
