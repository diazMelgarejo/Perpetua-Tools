"""PT's own dispatch points report subagent calls (v1.1 W3) without ever affecting the work."""
from __future__ import annotations

import asyncio
import threading
import uuid

import pytest
from test_tiered_pipeline import _approval, _runner, pipeline_files  # noqa: F401  (fixture)

from orchestrator import gate
from orchestrator import tiered_pipeline as tp
from orchestrator.cost_guard import CostGuard, flush_subagent_reports, subagent_report
from orchestrator.supervisor import JobSpec, JobStatus, OrchestrationSupervisor
from orchestrator.worker_registry import WORKER_REGISTRY

_FLAG = "PT_SUBAGENT_REPORTING"
_FIELDS = {"parent_id": "parent-1", "agent_type": "executor", "model": "m1", "tier": 1}


@pytest.fixture
def sent(monkeypatch):
    """Capture every report that reaches the ledger, with reporting on."""
    calls: list = []
    monkeypatch.setenv(_FLAG, "1")
    monkeypatch.setattr(CostGuard, "record_subagent_call", lambda self, call: calls.append(call))
    return calls


def _statuses(calls) -> list[str]:
    flush_subagent_reports()
    return [c.status for c in calls]


# ── helper ────────────────────────────────────────────────────────────────────


def test_off_by_default_nothing_is_written(tmp_path, monkeypatch):
    monkeypatch.delenv(_FLAG, raising=False)
    with subagent_report(state_dir=tmp_path / "state", **_FIELDS):
        pass
    flush_subagent_reports()
    assert not (tmp_path / "state").exists()


def test_start_then_success_in_the_real_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv(_FLAG, "1")
    with subagent_report(state_dir=tmp_path, **_FIELDS) as report:
        report["est_cost_usd"] = 0.5
    flush_subagent_reports()
    summary = CostGuard(state_dir=str(tmp_path)).subagent_summary("parent-1")
    assert (summary["calls"], summary["est_cost_usd"], summary["est_input_tokens"]) == (1, 0.5, 0)


@pytest.mark.parametrize("error", [ValueError, asyncio.CancelledError])
def test_failure_and_cancellation_are_recorded_and_reraised(sent, error):
    with pytest.raises(error), subagent_report(**_FIELDS):
        raise error
    assert _statuses(sent) == ["started", "failed"]


@pytest.mark.parametrize(
    "overrides",
    [{"tier": 5}, {"tier": None}, {"parent_id": None}, {"model": "two words"}],
)
def test_unreportable_call_is_dropped_and_the_work_still_runs(sent, overrides):
    ran = []
    with subagent_report(**{**_FIELDS, **overrides}):
        ran.append(True)
    assert ran and _statuses(sent) == []


def test_ledger_errors_never_reach_the_work(monkeypatch):
    def broken(self, call):
        raise OSError("disk full")

    monkeypatch.setenv(_FLAG, "1")
    monkeypatch.setattr(CostGuard, "record_subagent_call", broken)
    with subagent_report(**_FIELDS):
        result = 7
    flush_subagent_reports()
    assert result == 7


def test_slow_ledger_does_not_hold_up_the_caller(monkeypatch):
    release, done = threading.Event(), []

    def slow(self, call):
        release.wait(10)
        done.append(call.status)

    monkeypatch.setenv(_FLAG, "1")
    monkeypatch.setattr(CostGuard, "record_subagent_call", slow)
    with subagent_report(**_FIELDS):
        pass
    assert done == []
    release.set()
    flush_subagent_reports()
    assert done == ["started", "succeeded"]


# ── supervisor ────────────────────────────────────────────────────────────────


async def _run_job(tmp_path, monkeypatch, worker, **metadata) -> str:
    monkeypatch.setattr(gate, "load_frugality_tier_by_name", lambda *a: {"m1": 1, "m5": 5})
    monkeypatch.setitem(WORKER_REGISTRY, "echo", worker)
    sup = OrchestrationSupervisor(state_dir=tmp_path)
    spec = JobSpec(
        job_id=str(uuid.uuid4()), intent="echo", prompt=str(uuid.uuid4()), backend_hint="echo",
        parent_orchestrator_id="parent-1", metadata={"use_memory": False, **metadata},
    )
    await sup.submit_job(spec)
    await sup._active[spec.job_id]
    return (await sup.get_status(spec.job_id))["status"]


@pytest.mark.parametrize(
    ("result", "final"),
    [({"status": "ok"}, "succeeded"), ({"status": "error"}, "failed"), ({"ok": False}, "failed")],
)
async def test_supervisor_reports_the_worker_run(tmp_path, monkeypatch, sent, result, final):
    async def worker(spec):
        return result

    assert await _run_job(tmp_path, monkeypatch, worker, model="m1") == JobStatus.SUCCEEDED.value
    assert _statuses(sent) == ["started", final]
    call = sent[-1]
    assert (call.parent_id, call.agent_type, call.model, call.tier) == ("parent-1", "echo", "m1", 1)
    assert (call.est_input_tokens, call.est_output_tokens, call.est_cost_usd) == (0, 0, 0.0)


async def test_supervisor_worker_crash_is_reported_and_unchanged(tmp_path, monkeypatch, sent):
    async def worker(spec):
        raise RuntimeError("boom")

    assert await _run_job(tmp_path, monkeypatch, worker, model="m1") == JobStatus.FAILED.value
    assert _statuses(sent) == ["started", "failed"]


@pytest.mark.parametrize("metadata", [{}, {"model": "m5"}])
async def test_supervisor_skips_unknown_tier_or_missing_reason(tmp_path, monkeypatch, sent, metadata):
    async def worker(spec):
        return {"status": "ok"}

    assert await _run_job(tmp_path, monkeypatch, worker, **metadata) == JobStatus.SUCCEEDED.value
    assert _statuses(sent) == []


# ── tiered pipeline ───────────────────────────────────────────────────────────


async def test_pipeline_reports_each_dispatched_stage(pipeline_files, monkeypatch, sent):  # noqa: F811
    monkeypatch.setenv(tp.PIPELINE_FLAG, "1")
    monkeypatch.delenv("ORAMASYS_OFFLINE", raising=False)

    async def dispatch(model, prompt, max_tokens, stage):
        if stage == "generate":
            raise RuntimeError("boom")
        return tp.DispatchResult(text="ok", total_tokens=9, cost_usd=0.01)

    with pytest.raises(RuntimeError):
        await _runner(pipeline_files).run(
            "classify_then_generate", "hello", approval=_approval(), dispatch=dispatch
        )
    assert _statuses(sent) == ["started", "succeeded", "started", "failed"]
    first = sent[1]
    assert (first.parent_id, first.model, first.tier, first.agent_type) == (
        "trace-abc123", "paid-fast", tp.PIPELINE_TIER, "pipeline-stage")
    assert (first.est_output_tokens, first.est_cost_usd) == (10, 0.01)
    assert first.est_input_tokens > 0 and first.escalation_reason
    assert sent[0].call_id == first.call_id != sent[2].call_id
