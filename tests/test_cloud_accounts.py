"""Cloud order for coding when local backends are down: wandb, antigravity, codex, then keyed services.

No test starts agy, codex or a W&B request, and none opens a network connection.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator.dispatch_guard import DispatchPolicy, NotSent
from orchestrator.supervisor import JobSpec, OrchestrationSupervisor
from perpetua_tools import agent_launcher, alphaclaw_bootstrap, cloud_accounts

# Bound at import, before conftest's autouse fixture replaces the module attributes.
_REAL_WHICH = cloud_accounts._which
_REAL_NETRC_PATHS = cloud_accounts._netrc_paths
_REAL_LOCAL_UP = OrchestrationSupervisor.__dict__.get("_local_coder_up")

ENV = ("PERPLEXITY_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_V4_FLASH_WANDB", "ORAMASYS_OFFLINE", "NETRC",
       "PT_ALLOW_DANGEROUS_CLI_WORKERS")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


class Gate:
    """Spend gate double."""

    def __init__(self, refuse: str | None = None):
        self.refuse, self.calls = refuse, []
        self.policy = {"projection": {"chars_per_token": 4}}

    def preflight(self, prompt_chars, hold_seconds, max_tokens=None):
        self.calls.append("preflight")
        if self.refuse:
            return {"ok": False, "reason": self.refuse}
        return {"ok": True, "reservation": "r1"}

    def release(self, reservation):
        self.calls.append("release")

    def settle(self, *args):
        self.calls.append("settle")

    def settle_unknown(self, *args):
        self.calls.append("settle_unknown")


def _accounts(monkeypatch, *, wandb=False, agy=False, codex=False, gate=None, switch=True):
    """Stub every sign-in check. Records which commands a check ran."""
    ran: list[list[str]] = []
    gate = gate or Gate()
    if wandb:
        monkeypatch.setenv("DEEPSEEK_V4_FLASH_WANDB", "test-key")
    monkeypatch.setattr(cloud_accounts, "_spend_gate", lambda: gate)
    if agy and switch:  # agy runs only with the dangerous-workers switch
        monkeypatch.setenv("PT_ALLOW_DANGEROUS_CLI_WORKERS", "1")
    present = {"agy": agy, "codex": codex}
    monkeypatch.setattr(cloud_accounts, "_which", lambda name: f"/bin/{name}" if present.get(name) else None)

    def run_check(cmd, **kwargs):
        ran.append(cmd)
        if cmd[0].endswith("codex"):
            return 0, "Logged in using ChatGPT\n"
        return 0, "model-a\n"

    monkeypatch.setattr(cloud_accounts, "_run_check", run_check)
    return ran


def _route(mac_ok=False, win_ok=False):
    return agent_launcher._build_routing_state(
        mac_ok=mac_ok, mac_lms_ok=False, win_ok=win_ok, lms_ok=False, local_models={},
        mac_lms_is_local=False, local_ips=frozenset({"localhost"}),
    )


# ── credentials and checks ──────────────────────────────────────────────────

def test_netrc_login_comes_before_env_key(monkeypatch, tmp_path):
    netrc_file = tmp_path / "netrc"
    netrc_file.write_text("machine api.wandb.ai\n login user\n password from-netrc\n", encoding="utf-8")
    monkeypatch.setattr(cloud_accounts, "_netrc_paths", _REAL_NETRC_PATHS)
    monkeypatch.setenv("NETRC", str(netrc_file))
    monkeypatch.setenv("DEEPSEEK_V4_FLASH_WANDB", "from-env")

    assert cloud_accounts.wandb_credential() == "from-netrc"
    netrc_file.write_text("machine other.example\n login u\n password p\n", encoding="utf-8")
    assert cloud_accounts.wandb_credential() == "from-env"


def test_netrc_paths_cover_home_files(monkeypatch, tmp_path):
    monkeypatch.setattr(cloud_accounts.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cloud_accounts.sys, "platform", "win32")

    assert _REAL_NETRC_PATHS() == [tmp_path / ".netrc", tmp_path / "_netrc"]


def test_wandb_model_comes_from_repo_config():
    assert cloud_accounts.wandb_model() == "deepseek-ai/DeepSeek-V4.1-Flash-1017"


def test_spend_guard_refusal_skips_wandb(monkeypatch):
    _accounts(monkeypatch, wandb=True, gate=Gate("attestation-required"))

    ok, reason = cloud_accounts.check_wandb()

    assert not ok
    assert "attestation-required" in reason
    assert "test-key" not in reason


def test_passing_spend_check_releases_its_hold(monkeypatch):
    gate = Gate()
    _accounts(monkeypatch, wandb=True, gate=gate)

    assert cloud_accounts.check_wandb()[0]
    assert gate.calls == ["preflight", "release"]


@pytest.mark.parametrize(("code", "output", "ok"), [
    (0, "Logged in using ChatGPT\n", True),
    (0, "Logged in using an API key - redacted\n", False),
    (1, "Not logged in\n", False),
])
def test_codex_counts_only_an_account_login(monkeypatch, code, output, ok):
    monkeypatch.setattr(cloud_accounts, "_which", lambda name: "/bin/codex")
    monkeypatch.setattr(cloud_accounts, "_run_check", lambda cmd, **kw: (code, output))

    assert cloud_accounts.check_codex()[0] is ok


@pytest.mark.parametrize(("code", "output", "ok"), [
    (0, "model-a\n", True),
    (1, "error\n", False),
    (0, "", False),
    (0, "Please sign in to continue\n", False),
])
def test_antigravity_check(monkeypatch, code, output, ok):
    monkeypatch.setenv("PT_ALLOW_DANGEROUS_CLI_WORKERS", "1")
    monkeypatch.setattr(cloud_accounts, "_which", lambda name: "/bin/agy")
    monkeypatch.setattr(cloud_accounts, "_run_check", lambda cmd, **kw: (code, output))

    assert cloud_accounts.check_antigravity()[0] is ok


def test_check_is_bounded_and_has_no_stdin(monkeypatch):
    seen = {}

    def run(cmd, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(cloud_accounts.subprocess, "run", run)
    monkeypatch.setattr(cloud_accounts, "_which", lambda name: "/bin/codex")

    ok, reason = cloud_accounts.check_codex()

    assert not ok and "time" in reason
    assert seen["stdin"] == subprocess.DEVNULL and seen["timeout"] > 0


def test_check_runs_without_api_keys(monkeypatch):
    seen = {}

    def run(cmd, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(cloud_accounts.subprocess, "run", run)
    cloud_accounts._run_check(["x"])

    assert "OPENAI_API_KEY" not in seen["env"] and "GEMINI_API_KEY" not in seen["env"]


def test_missing_command_is_not_installed():
    assert _REAL_WHICH("no-such-command-for-this-test") is None


# ── selection in the launcher ───────────────────────────────────────────────

@pytest.mark.parametrize(("available", "expected"), [
    ({"wandb": True, "agy": True, "codex": True}, "wandb"),
    ({"agy": True, "codex": True}, "antigravity"),
    ({"codex": True}, "codex"),
    ({}, "perplexity"),
])
def test_cloud_order_and_skips(monkeypatch, available, expected):
    _accounts(monkeypatch, **available)
    monkeypatch.setenv("PERPLEXITY_API_KEY", "pplx-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    state = _route()

    assert state["coder_backend"] == expected
    assert "test-key" not in str(state)


def test_anthropic_is_last(monkeypatch):
    _accounts(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    assert _route()["coder_backend"] == "anthropic"


def test_refused_wandb_moves_on(monkeypatch, caplog):
    _accounts(monkeypatch, wandb=True, codex=True, gate=Gate("budget-exhausted"))

    with caplog.at_level("INFO"):
        state = _route()

    assert state["coder_backend"] == "codex"
    assert "budget-exhausted" in caplog.text and "test-key" not in caplog.text


def test_no_account_and_no_key_stays_degraded(monkeypatch):
    _accounts(monkeypatch)

    assert _route()["coder_backend"] == "mac-degraded"


def test_offline_chooses_no_cloud_and_checks_nothing(monkeypatch):
    ran = _accounts(monkeypatch, wandb=True, agy=True, codex=True)
    monkeypatch.setenv("PERPLEXITY_API_KEY", "pplx-test")
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")

    state = _route()

    assert state["coder_backend"] == "mac-degraded"
    assert ran == []


def test_local_backend_wins(monkeypatch):
    ran = _accounts(monkeypatch, agy=True)
    monkeypatch.setattr(agent_launcher, "check_affinity", lambda *a: None)

    assert _route(win_ok=True)["coder_backend"] == "windows-ollama"
    assert ran == []


# ── OpenClaw config ─────────────────────────────────────────────────────────

def _config(backend, model="m", endpoint=""):
    return alphaclaw_bootstrap.build_openclaw_config(
        {"coder_backend": backend, "coder_model": model, "coder_endpoint": endpoint, "manager_model": "mgr"}
    )


def _coder(config):
    return next(a for a in config["agents"]["list"] if a["id"] == "coder")["model"]["primary"]


@pytest.mark.parametrize("backend", ["antigravity", "codex"])
def test_cli_backends_get_no_provider_entry(backend):
    config = _config(backend)

    assert set(config["models"]["providers"]) == {"lmstudio-mac", "lmstudio-win", "ollama-mac", "ollama-win"}
    assert _coder(config) == "lmstudio-mac/mgr"


@pytest.mark.parametrize("env_key", [None, "test-key"])
def test_wandb_is_never_wired_into_the_gateway(monkeypatch, capsys, env_key):
    """Gateway calls would skip the spend guard."""
    if env_key:
        monkeypatch.setenv("DEEPSEEK_V4_FLASH_WANDB", env_key)

    config = _config("wandb", "org/model", cloud_accounts.WANDB_BASE_URL)

    assert "wandb" not in config["models"]["providers"]
    assert _coder(config) == "lmstudio-mac/mgr"
    assert "cloud-coder" in capsys.readouterr().out


def test_offline_writes_no_cloud_provider(monkeypatch):
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")

    config = _config("perplexity", "sonar", "https://api.perplexity.ai")

    assert "perplexity" not in config["models"]["providers"]
    assert _coder(config) == "lmstudio-mac/mgr"


@pytest.mark.parametrize(("backend", "endpoint"), [
    ("wandb", "https://api.inference.wandb.ai/v1"), ("antigravity", ""), ("codex", ""),
])
def test_new_backends_pass_state_validation(backend, endpoint):
    pytest.importorskip("jsonschema")
    state = {"coder_backend": backend, "coder_endpoint": endpoint}

    assert alphaclaw_bootstrap._validate_pt_state(state) == state


def test_empty_coder_endpoint_is_only_for_cli_backends():
    pytest.importorskip("jsonschema")
    with pytest.raises(ValueError, match="empty only"):
        alphaclaw_bootstrap._validate_pt_state({"coder_backend": "mac-degraded", "coder_endpoint": ""})


# ── workers ─────────────────────────────────────────────────────────────────

def _spec(tmp_path, **kw):
    kw.setdefault("metadata", {"workdir": str(tmp_path)})
    return SimpleNamespace(job_id="j1", prompt="--fix it", constraints={}, **kw)


def _spawns(monkeypatch, outcomes):
    """Replace the CLI runner. ``outcomes`` maps backend to output text or an exception."""
    from orchestrator import worker_registry

    seen = []

    async def run(spec, cmd, backend, **kwargs):
        seen.append((backend, cmd, kwargs))
        result = outcomes[backend]
        if isinstance(result, BaseException):
            raise result
        return {"backend": backend, "output": result, "returncode": 0}

    monkeypatch.setattr(worker_registry, "_run_dangerous_cli_subprocess", run)
    return seen


def test_codex_worker_is_sandboxed_without_the_switch(monkeypatch, tmp_path):
    from orchestrator import worker_registry

    seen = _spawns(monkeypatch, {"codex": "done"})

    result = asyncio.run(worker_registry._codex_worker(_spec(tmp_path)))

    _, cmd, kwargs = seen[0]
    assert cmd[:2] == ["codex", "exec"]
    assert cmd[cmd.index("--sandbox") + 1] == "workspace-write"
    assert "sandbox_workspace_write.network_access=false" in cmd
    assert cmd[cmd.index("-C") + 1] == str(tmp_path) == kwargs["cwd"]
    assert cmd[-2:] == ["--", "--fix it"]
    assert not any("dangerously" in a or a in {"--approval-mode", "--quiet"} for a in cmd)
    assert result["output"] == "done"


def test_job_folder_without_a_workdir_is_new_and_ignores_dispatch_scope(monkeypatch, tmp_path):
    from orchestrator import worker_registry

    monkeypatch.setenv("PT_STATE_DIR", str(tmp_path))
    seen = _spawns(monkeypatch, {"codex": "ok"})

    asyncio.run(worker_registry._codex_worker(_spec(tmp_path, metadata={"dispatch_scope": str(tmp_path)})))

    assert Path(seen[0][2]["cwd"]) == tmp_path / "workspaces" / "j1"


@pytest.mark.parametrize("folder", [
    "relative/dir", ".", "HOME", "HOME_PARENT", "ROOT", "OS", "HOME/.ssh", "HOME/.claude/x", "MISSING", 7,
])
def test_unacceptable_workdir_is_refused(monkeypatch, tmp_path, folder):
    from orchestrator import worker_registry

    home = tmp_path / "users" / "u"
    (home / ".ssh").mkdir(parents=True)
    (home / ".claude" / "x").mkdir(parents=True)
    monkeypatch.setattr(worker_registry.Path, "home", lambda: home)
    named = {
        "HOME": home, "HOME_PARENT": home.parent, "ROOT": Path(tmp_path.anchor),
        "OS": Path(os.environ.get("SystemRoot", "/usr")), "HOME/.ssh": home / ".ssh",
        "HOME/.claude/x": home / ".claude" / "x", "MISSING": tmp_path / "absent",
    }
    value = str(named[folder]) if folder in named else folder
    seen = _spawns(monkeypatch, {"codex": "ok"})

    with pytest.raises(NotSent, match="workdir"):
        asyncio.run(worker_registry._codex_worker(_spec(tmp_path, metadata={"workdir": value})))
    assert seen == []


@pytest.mark.parametrize("backend", ["codex", "agy"])
def test_exit_zero_with_no_output_is_not_success(monkeypatch, tmp_path, backend):
    from orchestrator import worker_registry

    _spawns(monkeypatch, {backend: ""})
    monkeypatch.setenv("PT_ALLOW_DANGEROUS_CLI_WORKERS", "1")

    with pytest.raises(RuntimeError, match="no output"):
        asyncio.run(worker_registry.WORKER_REGISTRY[backend](_spec(tmp_path)))


def test_child_environment_drops_secrets_and_keeps_login_paths(monkeypatch):
    dropped = ["AWS_SECRET_ACCESS_KEY", "DB_PASSWORD", "SMTP_PASS", "GOOGLE_APPLICATION_CREDENTIALS",
               "SSH_PRIVATE_KEY", "CLIENT_SECRET_VALUE", "TOKEN_FOR_X", "GITHUB_TOKEN"]
    kept = ["HOME", "USERPROFILE", "APPDATA", "CODEX_HOME", "PATH"]
    for name in dropped + kept:
        monkeypatch.setenv(name, "v")

    env = cloud_accounts.account_env()

    assert not [n for n in dropped if n in env]
    assert all(n in env for n in kept)


def test_antigravity_without_the_switch_is_skipped_before_any_check(monkeypatch):
    ran = _accounts(monkeypatch, agy=True, codex=True, switch=False)

    ready, reason = cloud_accounts.check_antigravity()

    assert not ready and ran == []
    assert reason == "needs PT_ALLOW_DANGEROUS_CLI_WORKERS=1: its sandbox does not limit file writes"
    assert _route()["coder_backend"] == "codex"
    assert [cmd[0] for cmd in ran] == ["/bin/codex"]


def test_cloud_coder_without_the_switch_goes_on_to_codex(monkeypatch, tmp_path):
    ran = _accounts(monkeypatch, agy=True, codex=True, switch=False)
    seen = _spawns(monkeypatch, {"agy": "a", "codex": "c"})

    result = _cloud(_spec(tmp_path))

    assert result["backend"] == "codex"
    assert [s[0] for s in seen] == ["codex"] and [cmd[0] for cmd in ran] == ["/bin/codex"]
    assert any("antigravity: needs PT_ALLOW_DANGEROUS_CLI_WORKERS=1" in line for line in result["skipped"])


@pytest.mark.parametrize("call", ["_agy_worker", "_agy_account_call"])
def test_no_agy_run_without_the_switch(monkeypatch, tmp_path, call):
    from orchestrator import worker_registry

    seen = _spawns(monkeypatch, {"agy": "a"})

    with pytest.raises(RuntimeError, match="PT_ALLOW_DANGEROUS_CLI_WORKERS"):
        asyncio.run(getattr(worker_registry, call)(_spec(tmp_path)))
    assert seen == []


def test_cloud_coder_runs_agy_in_its_sandbox_form(monkeypatch, tmp_path):
    _accounts(monkeypatch, agy=True)
    seen = _spawns(monkeypatch, {"agy": "a"})

    assert _cloud(_spec(tmp_path))["backend"] == "agy"

    cmd = seen[0][1]
    assert "--sandbox" in cmd and "--dangerously-skip-permissions" not in cmd
    assert cmd[cmd.index("--print") + 1] == "--fix it"


def test_agy_worker_with_switch_is_unchanged(monkeypatch, tmp_path):
    from orchestrator import worker_registry

    monkeypatch.setenv("PT_ALLOW_DANGEROUS_CLI_WORKERS", "1")
    seen = _spawns(monkeypatch, {"agy": "ok"})

    asyncio.run(worker_registry._agy_worker(_spec(tmp_path)))

    assert seen[0][1] == ["agy", "--dangerously-skip-permissions", "-p", "--fix it"]


def test_cli_workers_refuse_offline(monkeypatch, tmp_path):
    from orchestrator import worker_registry

    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")

    with pytest.raises(NotSent):
        asyncio.run(worker_registry._codex_worker(_spec(tmp_path)))


def _cloud(spec):
    from orchestrator.worker_registry import WORKER_REGISTRY

    return asyncio.run(WORKER_REGISTRY["cloud-coder"](spec))


def test_cloud_coder_moves_on_after_auth_and_quota_failures(monkeypatch, tmp_path):
    _accounts(monkeypatch, wandb=True, agy=True, codex=True)

    async def wandb_call(*a, **k):
        raise cloud_accounts.CloudUnavailable("http-401")

    monkeypatch.setattr(cloud_accounts, "call_wandb", wandb_call)
    error = cloud_accounts.CliExitError("agy exited 1", "Error: quota exceeded")
    seen = _spawns(monkeypatch, {"agy": error, "codex": "done"})

    result = _cloud(_spec(tmp_path))

    assert result["backend"] == "codex" and result["output"] == "done"
    assert [s[0] for s in seen] == ["agy", "codex"]
    assert [s.split(":")[0] for s in result["skipped"]] == ["wandb", "antigravity"]


def test_cloud_coder_does_not_retry_other_failures(monkeypatch, tmp_path):
    _accounts(monkeypatch, agy=True, codex=True)
    # The word in the echoed prompt must not be read as an auth failure.
    error = cloud_accounts.CliExitError("agy exited 1", "not logged in\nTraceback: bad syntax")
    seen = _spawns(monkeypatch, {"agy": error, "codex": "done"})
    spec = _spec(tmp_path)
    spec.prompt = "not logged in"

    with pytest.raises(cloud_accounts.CliExitError):
        _cloud(spec)
    assert [s[0] for s in seen] == ["agy"]


def test_cloud_coder_with_nothing_signed_in_sends_nothing(monkeypatch, tmp_path):
    _accounts(monkeypatch)

    with pytest.raises(NotSent, match="not installed"):
        _cloud(_spec(tmp_path))


@pytest.mark.parametrize("change", [{"env": "ORAMASYS_OFFLINE"}, {"privacy": True}])
def test_cloud_coder_refuses_offline_and_privacy(monkeypatch, tmp_path, change):
    ran = _accounts(monkeypatch, codex=True)
    spec = _spec(tmp_path)
    if "env" in change:
        monkeypatch.setenv(change["env"], "1")
    else:
        spec.metadata = {"privacy_critical": True}

    with pytest.raises(NotSent):
        _cloud(spec)
    assert ran == []


@pytest.mark.parametrize(("reply", "calls", "raises"), [
    ({"kind": "success", "content": "hi", "completion_tokens": 2}, ["settle"], None),
    ({"kind": "status", "status": 402}, ["release"], "CloudUnavailable"),
    ({"kind": "status", "status": 401}, ["release"], "CloudUnavailable"),
    ({"kind": "status", "status": 500}, ["settle_unknown"], "RuntimeError"),
    ({"kind": "not_sent"}, ["release"], "CloudUnavailable"),
    ({"kind": "unknown"}, ["settle_unknown"], "RuntimeError"),
])
def test_wandb_call_settles_every_outcome(monkeypatch, reply, calls, raises):
    gate = Gate()
    _accounts(monkeypatch, wandb=True, gate=gate)
    sent = {}

    def worker(request, timeout):
        sent.update(request)
        return reply

    monkeypatch.setattr(cloud_accounts, "_run_wandb_child", worker)
    run = cloud_accounts.call_wandb("prompt", max_tokens=16, timeout=5)

    if raises:
        with pytest.raises(RuntimeError) as exc:
            asyncio.run(run)
        assert type(exc.value).__name__ == raises
    else:
        assert asyncio.run(run)["output"] == "hi"
    assert gate.calls == ["preflight", *calls]
    assert sent["api_key"] == "test-key" and sent["base_url"] == cloud_accounts.WANDB_BASE_URL


def test_wandb_child_gets_the_key_on_stdin_only(monkeypatch):
    seen = {}

    def run(cmd, **kwargs):
        seen["cmd"], seen["input"] = cmd, kwargs["input"]
        return SimpleNamespace(returncode=0, stdout=b'{"kind": "not_sent"}')

    monkeypatch.setattr(cloud_accounts.subprocess, "run", run)
    cloud_accounts._run_wandb_child({"api_key": "test-key"}, 1)

    assert "test-key" not in " ".join(seen["cmd"]) and b"test-key" in seen["input"]
    assert os.path.basename(seen["cmd"][-1]) == "wandb_worker.py"


# ── supervisor selection ────────────────────────────────────────────────────

def _supervisor(tmp_path, monkeypatch, *, local_up=False, policy=None):
    """A supervisor with no memory, no Windows pool and a stubbed local probe."""
    monkeypatch.setenv("PT_STATE_DIR", str(tmp_path / "state"))
    sup = OrchestrationSupervisor(state_dir=tmp_path / "state", dispatch_policy=policy)
    probed: list[str] = []

    async def up(backend):
        probed.append(backend)
        return local_up

    async def no_pool():
        return None

    async def local_worker(spec):
        return {"backend": "local", "output": "local"}

    from orchestrator import worker_registry

    monkeypatch.setattr(sup, "_local_coder_up", up, raising=False)
    monkeypatch.setattr(sup, "_get_reachable_windows_coder", no_pool)
    for name in ("lmstudio-win", "ollama"):
        monkeypatch.setitem(worker_registry.WORKER_REGISTRY, name, local_worker)
    return sup, probed


def _job(**kw):
    kw.setdefault("role", "coder")
    kw.setdefault("metadata", {})
    kw["metadata"].setdefault("use_memory", False)
    return JobSpec(prompt="write it", **kw)


def _recording_policy(deny=()):
    seen: list[tuple[str, str]] = []

    def policy(request):
        seen.append((request.provider, request.model))
        return DispatchPolicy(allowed=request.provider not in deny, reason="denied by test")

    return policy, seen


def test_coder_job_goes_to_the_account_when_local_coders_are_down(monkeypatch, tmp_path):
    _accounts(monkeypatch, codex=True)
    _spawns(monkeypatch, {"codex": "done"})
    policy, seen = _recording_policy()
    sup, _ = _supervisor(tmp_path, monkeypatch, policy=policy)

    result = asyncio.run(sup._dispatch(_job()))

    assert result["backend"] == "codex" and result["output"] == "done"
    assert ("codex", "provider-default") in seen
    assert not any(provider == "lmstudio-win" for provider, _ in seen)


def test_policy_sees_the_wandb_model(monkeypatch, tmp_path):
    _accounts(monkeypatch, wandb=True)

    async def wandb_call(*a, **k):
        return {"backend": "wandb", "output": "w"}

    monkeypatch.setattr(cloud_accounts, "call_wandb", wandb_call)
    policy, seen = _recording_policy()
    sup, _ = _supervisor(tmp_path, monkeypatch, policy=policy)

    asyncio.run(sup._dispatch(_job()))

    assert ("wandb", cloud_accounts.wandb_model()) in seen


def test_policy_denial_moves_to_the_next_account(monkeypatch, tmp_path):
    _accounts(monkeypatch, agy=True, codex=True)
    spawned = _spawns(monkeypatch, {"agy": "a", "codex": "c"})
    policy, _ = _recording_policy(deny={"agy"})
    sup, _ = _supervisor(tmp_path, monkeypatch, policy=policy)

    result = asyncio.run(sup._dispatch(_job()))

    assert result["backend"] == "codex"
    assert [s[0] for s in spawned] == ["codex"]
    assert any("antigravity: policy" in line for line in result["skipped"])


def test_explicit_cloud_coder_hint_also_shows_policy_the_real_backend(monkeypatch, tmp_path):
    _accounts(monkeypatch, codex=True)
    spawned = _spawns(monkeypatch, {"codex": "c"})
    policy, _ = _recording_policy(deny={"codex"})
    sup, _ = _supervisor(tmp_path, monkeypatch, policy=policy)

    with pytest.raises(NotSent, match="denied by test"):
        asyncio.run(sup._dispatch(_job(backend_hint="cloud-coder")))
    assert spawned == []


def test_every_account_refused_lists_the_reasons(monkeypatch, tmp_path):
    _accounts(monkeypatch)
    sup, _ = _supervisor(tmp_path, monkeypatch)

    with pytest.raises(NotSent) as exc:
        asyncio.run(sup._dispatch(_job()))
    for text in ("wandb:", "antigravity:", "codex:"):
        assert text in str(exc.value)


@pytest.mark.parametrize("kw", [
    {"metadata": {"privacy_critical": True}},
    {"metadata": {"model": "Qwen3.5-27B-Claude-4.6-Opus-Reasoning-Distilled-v2"}},
    {"backend_hint": "lmstudio-win"},
    {"role": "context-agent"},
])
def test_jobs_that_stay_local(monkeypatch, tmp_path, kw):
    _accounts(monkeypatch, codex=True)
    spawned = _spawns(monkeypatch, {"codex": "c"})
    sup, probed = _supervisor(tmp_path, monkeypatch)

    result = asyncio.run(sup._dispatch(_job(**kw)))

    assert result["backend"] == "local"
    assert spawned == [] and probed == []


def test_offline_coder_job_stays_local(monkeypatch, tmp_path):
    ran = _accounts(monkeypatch, codex=True)
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")
    sup, probed = _supervisor(tmp_path, monkeypatch)

    assert asyncio.run(sup._dispatch(_job()))["backend"] == "local"
    assert ran == [] and probed == []


def test_local_coder_up_stays_local(monkeypatch, tmp_path):
    ran = _accounts(monkeypatch, codex=True)
    sup, probed = _supervisor(tmp_path, monkeypatch, local_up=True)

    assert asyncio.run(sup._dispatch(_job()))["backend"] == "local"
    assert probed == ["lmstudio-win"] and ran == []


@pytest.mark.parametrize("key", ["model", "effort", "fast"])
def test_cloud_coder_rejects_overrides(monkeypatch, tmp_path, key):
    ran = _accounts(monkeypatch, codex=True)
    sup, _ = _supervisor(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="overrides are not supported"):
        asyncio.run(sup._dispatch(_job(backend_hint="cloud-coder", metadata={key: "x"})))
    assert ran == []


@pytest.mark.parametrize(("answers", "up"), [(set(), False), ({"/v1/models"}, True), ({"/api/tags"}, True)])
def test_local_probe_is_live(monkeypatch, answers, up):
    import httpx

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["trust_env"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if any(url.endswith(path) for path in answers):
                return SimpleNamespace(status_code=401)  # a server that wants a token is still up
            raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setenv("WIN_CODER_ENDPOINTS", "http://localhost:1")
    monkeypatch.setattr(agent_launcher, "REMOTE_WINDOWS_URL", "http://localhost:2")

    assert asyncio.run(_REAL_LOCAL_UP.__func__("lmstudio-win")) is up


def test_local_probe_treats_an_unreadable_config_as_up(monkeypatch):
    monkeypatch.setenv("WIN_CODER_ENDPOINTS", "http://8.8.8.8:1234")

    assert asyncio.run(_REAL_LOCAL_UP.__func__("lmstudio-win")) is True
