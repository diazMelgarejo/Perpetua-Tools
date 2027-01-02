"""ORAMASYS_OFFLINE=1 means no request leaves for a non-local host.

Every test runs behind a socket trap: a lookup of, or a connection to, anything that is not loopback is
recorded and refused, so a missing guard fails the test instead of reaching the network.
"""
from __future__ import annotations

import asyncio
import importlib.util
import ipaddress
import socket
import sys
import types
from pathlib import Path
from typing import ClassVar

import pytest

from orchestrator import connectivity, gate, key_helper

ROOT = Path(__file__).resolve().parents[1]
_REMOTE_URL = "https://api.openai.com/v1"


def _is_local(host) -> bool:
    if host in ("localhost", None, ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def outbound(monkeypatch):
    """Refuse and record every non-loopback lookup or connection."""
    seen: list = []
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def _refuse(target):
        seen.append(target)
        raise AssertionError(f"outbound request to {target!r}")

    def _getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            _refuse(host)
        return real_getaddrinfo(host, *args, **kwargs)

    def _connect(sock, address):
        if isinstance(address, tuple) and not _is_local(address[0]):
            _refuse(address[0])
        return real_connect(sock, address)

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", _connect)
    connectivity._reset_cloud_probe_cache_for_tests()
    connectivity._endpoint_cache.clear()
    yield seen
    connectivity._reset_cloud_probe_cache_for_tests()
    connectivity._endpoint_cache.clear()
    assert seen == []


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")


@pytest.fixture
def ssrf_calls(monkeypatch):
    """Stand in for the pinned remote transport and record what it was asked for."""
    from utils import ssrf_pinned_adapter

    calls: list = []

    def _request(method, url, **kwargs):
        calls.append(url)
        return types.SimpleNamespace(status_code=200)

    monkeypatch.setattr(ssrf_pinned_adapter, "ssrf_request", _request)
    return calls


@pytest.fixture
def local_probes(monkeypatch):
    for name in ("check_ollama", "check_lm_studio", "check_mlx"):
        monkeypatch.setattr(connectivity, name, lambda host: {"ok": True, "status_code": 200, "url": host})


def _load(name: str, *parts: str):
    spec = importlib.util.spec_from_file_location(name, ROOT.joinpath(*parts))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


# ── deprecated app ───────────────────────────────────────────────────────────

def test_deprecated_app_call_perplexity_returns_nothing_offline(offline, monkeypatch):
    class _Session:
        def __init__(self, *args, **kwargs):
            raise AssertionError("opened an HTTP session while offline")

    try:
        import aiohttp
    except ImportError:
        aiohttp = types.ModuleType("aiohttp")
        monkeypatch.setitem(sys.modules, "aiohttp", aiohttp)
    monkeypatch.setattr(aiohttp, "ClientSession", _Session, raising=False)
    app = _load("offline_orchestrator_app", "src", "perpetua_tools", "orchestrator.py")
    monkeypatch.setattr(app, "PERPLEXITY_API_KEY", "placeholder-not-a-key")

    assert asyncio.run(app.call_perplexity("hello")) is None


# ── PerplexityClient and the key helper ──────────────────────────────────────

def test_perplexity_client_makes_no_call_offline(offline, monkeypatch):
    pytest.importorskip("openai")
    from orchestrator import perplexity_client as pc

    def _fail(*args, **kwargs):
        raise AssertionError("key test or prompt ran while offline")

    monkeypatch.setattr(key_helper, "test_perplexity_key", _fail)
    monkeypatch.setattr("builtins.input", _fail)
    monkeypatch.setenv("PERPLEXITY_API_KEY", "placeholder-not-a-key")
    monkeypatch.delenv("PERPLEXITY_AUTH_MODE", raising=False)
    messages = [{"role": "user", "content": "hi"}]

    client = pc.PerplexityClient(validate=True)
    with pytest.raises(RuntimeError, match="ORAMASYS_OFFLINE"):
        client.chat(messages)
    with pytest.raises(RuntimeError, match="ORAMASYS_OFFLINE"):
        client.search("hi")
    with pytest.raises(RuntimeError, match="ORAMASYS_OFFLINE"):
        list(client.stream(messages))
    with pytest.raises(RuntimeError, match="ORAMASYS_OFFLINE"):
        asyncio.run(client.search_async("hi"))
    assert pc.PerplexityClient._test_key("pplx-placeholder") is False
    assert pc.PerplexityClient._prompt_for_key() is None
    status = pc.ensure_credentials(validate=True, interactive=True)
    assert status["configured"] is False
    assert status["ready_for_api"] is False
    assert "offline" in status["message"]


def test_key_helper_makes_no_call_offline(offline, monkeypatch):
    openai = pytest.importorskip("openai")

    def _fail(*args, **kwargs):
        raise AssertionError("client or prompt used while offline")

    monkeypatch.setattr(openai, "OpenAI", _fail)
    monkeypatch.setattr("builtins.input", _fail)

    assert key_helper.test_perplexity_key("pplx-placeholder") is False
    assert key_helper.prompt_for_perplexity_key() is None


# ── setup wizard ─────────────────────────────────────────────────────────────

def test_setup_wizard_skips_key_and_downloads_offline(offline, monkeypatch):
    wizard = _load("offline_setup_wizard", "src", "perpetua_tools", "setup_wizard.py")

    def _fail(*args, **kwargs):
        raise AssertionError("ran a command or prompted for a key while offline")

    monkeypatch.setattr(wizard.subprocess, "run", _fail)
    monkeypatch.setattr(wizard.subprocess, "Popen", _fail)
    monkeypatch.setattr("builtins.input", _fail)

    assert wizard._test_perplexity_key("pplx-placeholder") is False
    assert wizard._resolve_perplexity_key() is None
    assert wizard._install_alphaclaw_interactive() is False


def test_setup_wizard_run_offline_runs_no_installer(offline, monkeypatch, tmp_path):
    wizard = _load("offline_setup_wizard_run", "src", "perpetua_tools", "setup_wizard.py")
    ran: list = []

    def _record(cmd, *args, **kwargs):
        ran.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(wizard.subprocess, "run", _record)
    monkeypatch.setattr(wizard.subprocess, "Popen", _record)
    monkeypatch.setattr("builtins.input", lambda *args: "")
    monkeypatch.setattr(wizard, "detect_ollama", lambda: (False, None))
    monkeypatch.setattr(wizard, "detect_lm_studio", lambda: False)
    monkeypatch.setattr(wizard, "detect_mlx", lambda: False)
    monkeypatch.setattr(wizard, "detect_hardware_profile", lambda: "unknown")
    monkeypatch.setattr(wizard, "ENV_PATH", tmp_path / "wizard.env")
    monkeypatch.setattr(wizard, "_BOOTSTRAP_SCRIPT", tmp_path / "missing.py")

    for alphaclaw in ((False, False), (True, False)):
        monkeypatch.setattr(wizard, "detect_alphaclaw", lambda state=alphaclaw: state)
        wizard.run_wizard(types.SimpleNamespace(skip_scan=False, advanced=False))

    assert ran == []


# ── connectivity probes and /health ──────────────────────────────────────────

_CLOUD = ("perplexity", "openrouter", "anthropic")


@pytest.mark.parametrize("name", _CLOUD)
def test_cloud_probe_reports_offline_without_a_request(offline, ssrf_calls, name):
    result = getattr(connectivity, f"check_{name}")()

    assert result["ok"] is False
    assert result["status_code"] is None
    assert result["url"].startswith("https://")
    assert "offline mode" in result["error"]
    assert ssrf_calls == []


def test_health_map_cache_does_not_cross_modes(monkeypatch, ssrf_calls, local_probes):
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")
    first = connectivity.backend_health_map()
    assert all("offline mode" in first[name]["error"] for name in _CLOUD)
    assert first["ollama"]["ok"] is True
    assert ssrf_calls == []

    monkeypatch.delenv("ORAMASYS_OFFLINE")
    online = connectivity.backend_health_map()
    assert all(online[name]["ok"] for name in _CLOUD)
    assert len(ssrf_calls) == 3

    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")
    again = connectivity.backend_health_map()
    assert all(again[name]["ok"] is False for name in _CLOUD)
    assert len(ssrf_calls) == 3


@pytest.mark.parametrize(
    "base,backend",
    [
        ("https://api.perplexity.ai:443", "perplexity"),
        ("https://open.bigmodel.cn", "bigmodel"),
        ("http://localhost:1234", "online"),
    ],
)
def test_endpoint_online_is_false_offline_and_not_cached(monkeypatch, ssrf_calls, base, backend):
    gets: list = []

    def _get(url, **kwargs):
        gets.append(url)
        return types.SimpleNamespace(status_code=200, json=lambda: {"data": [{"id": "m"}]})

    monkeypatch.setattr(connectivity.httpx, "get", _get)
    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")
    assert connectivity.endpoint_online(base, backend) is False
    assert gets == [] and ssrf_calls == []

    monkeypatch.delenv("ORAMASYS_OFFLINE")
    assert connectivity.endpoint_online(base, backend) is True

    monkeypatch.setenv("ORAMASYS_OFFLINE", "1")
    assert connectivity.endpoint_online(base, backend) is False


def test_endpoint_online_still_probes_a_local_server_offline(offline, monkeypatch):
    monkeypatch.setattr(connectivity, "_served_model_ids", lambda *a, **k: (True, frozenset({"m"})))

    assert connectivity.endpoint_online("http://localhost:1234", "lm-studio", "m") is True


def test_health_route_answers_offline(offline, monkeypatch, ssrf_calls, local_probes):
    testclient = pytest.importorskip("fastapi.testclient")
    fastapi_app = pytest.importorskip("orchestrator.fastapi_app")
    monkeypatch.setattr(fastapi_app, "health_lm_studio_candidates", lambda: ["http://localhost:1234"])
    monkeypatch.setattr(fastapi_app, "check_lm_studio", lambda host: {"ok": True, "url": host})
    monkeypatch.setattr(fastapi_app, "HEALTH_OLLAMA_HOST", "http://localhost:11434")
    monkeypatch.setattr(fastapi_app, "HEALTH_MLX_HOST", "http://localhost:8081")

    response = testclient.TestClient(fastapi_app.app).get("/health")

    assert response.status_code == 200
    backends = response.json()["backends"]
    assert all("offline mode" in backends[name]["error"] for name in _CLOUD)
    assert ssrf_calls == []


# ── backend resolver ─────────────────────────────────────────────────────────

def test_resolver_refuses_remote_override_offline(offline):
    from orchestrator.backend_resolver import resolve_backend_for_spec
    from orchestrator.frugality_router import FrugalityPolicyError
    from perpetua.discovery.registry import BackendRegistry

    with pytest.raises(FrugalityPolicyError, match="ORAMASYS_OFFLINE=1 rejects non-local"):
        resolve_backend_for_spec(BackendRegistry(), {"base_url_override": _REMOTE_URL})


def test_resolver_keeps_local_override_offline_and_remote_online(offline, monkeypatch):
    from orchestrator.backend_resolver import resolve_backend_for_spec
    from perpetua.discovery.registry import BackendRegistry

    local = "http://localhost:1234/v1"
    assert resolve_backend_for_spec(BackendRegistry(), {"base_url_override": local}).base_url == local
    monkeypatch.delenv("ORAMASYS_OFFLINE")
    remote = resolve_backend_for_spec(BackendRegistry(), {"base_url_override": _REMOTE_URL})
    assert remote.base_url == _REMOTE_URL


# ── gate: online models that have no tier ────────────────────────────────────

class _Candidate:
    def __init__(self, name):
        self.name = name
        self.frugality_tier = None


@pytest.fixture
def online_models(monkeypatch, tmp_path):
    (tmp_path / "models.yml").write_text(
        "models:\n  - {name: hosted-x, online: true}\n  - {name: local-y, online: false}\n",
        encoding="utf-8",
    )
    real = gate.load_online_model_names
    monkeypatch.setattr(gate, "load_online_model_names", lambda config_dir=None: real(str(tmp_path)))


def test_offline_refuses_a_known_online_model_without_a_tier(offline, online_models):
    chain = [_Candidate("hosted-x"), _Candidate("local-y"), _Candidate("never-heard-of-it")]

    assert [c.name for c in gate.filter_chain_by_gate(chain)] == ["local-y", "never-heard-of-it"]
    allowed, reason = gate.gate_permits(None, model_name="hosted-x")
    assert allowed is False and "ORAMASYS_OFFLINE" in reason
    decision = gate.consult_gate("reasoning", model_hint="hosted-x")
    assert decision.has_route is False and "hosted-x" in decision.denied_reason


def test_online_mode_keeps_the_no_opinion_answer(monkeypatch, online_models):
    monkeypatch.delenv("ORAMASYS_OFFLINE", raising=False)

    assert gate.gate_permits(None, model_name="hosted-x") == (True, None)
    decision = gate.consult_gate("reasoning", model_hint="hosted-x")
    assert decision.has_route is False and decision.denied_reason is None


# ── configured "local" hosts that are not local ──────────────────────────────

_FAR = "http://gpu.example.invalid:1234"


@pytest.fixture
def public_allowed(monkeypatch):
    """The opt-in that lets a public host through the ordinary endpoint policy."""
    monkeypatch.setenv("ALLOW_PUBLIC_MODEL_ENDPOINTS", "1")


@pytest.fixture
def local_gets(monkeypatch):
    calls: list = []

    def _get(url, timeout):
        calls.append(url)
        return types.SimpleNamespace(status_code=200)

    monkeypatch.setattr(connectivity, "_local_get", _get)
    return calls


@pytest.mark.parametrize("name", ["ollama", "lm_studio", "mlx"])
def test_local_probe_skips_a_non_local_host_offline(offline, public_allowed, local_gets, name):
    check = getattr(connectivity, f"check_{name}")

    result = check(_FAR)
    assert result["ok"] is False and "offline mode" in result["error"]
    assert local_gets == []

    assert check("http://localhost:1234")["ok"] is True
    assert len(local_gets) == 1


class _Recorder:
    """An aiohttp.ClientSession that records what it was asked to send."""

    sent: ClassVar[list] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, url, **kwargs):
        _Recorder.sent.append(url)
        return self

    async def json(self):
        return {"result": "r", "response": "r", "choices": [{"message": {"content": "r"}}]}


def test_deprecated_app_local_calls_skip_non_local_hosts_offline(offline, monkeypatch):
    try:
        import aiohttp
    except ImportError:
        aiohttp = types.ModuleType("aiohttp")
        monkeypatch.setitem(sys.modules, "aiohttp", aiohttp)
    monkeypatch.setattr(aiohttp, "ClientSession", _Recorder, raising=False)
    monkeypatch.setattr(aiohttp, "ClientTimeout", lambda **kwargs: None, raising=False)
    monkeypatch.setattr(_Recorder, "sent", [])
    app = _load("offline_orchestrator_hosts", "src", "perpetua_tools", "orchestrator.py")
    monkeypatch.setattr(app, "ORAMASYS_ENDPOINT", _FAR)

    assert asyncio.run(app.call_oramasys("t")) is None
    assert asyncio.run(app.call_ollama("t", "m", _FAR)) is None
    assert asyncio.run(app.call_lmstudio("t", endpoint=_FAR, model="m")) is None
    assert _Recorder.sent == []

    monkeypatch.setattr(app, "ORAMASYS_ENDPOINT", "http://localhost:8001")
    assert asyncio.run(app.call_oramasys("t")) == "r"
    assert _Recorder.sent == ["http://localhost:8001/oramasys"]


@pytest.mark.parametrize("source", ["pre-probed", "pool"])
def test_windows_worker_sends_nothing_to_a_non_local_host_offline(
    offline, public_allowed, monkeypatch, source
):
    import httpx

    from orchestrator import worker_registry
    from orchestrator.dispatch_guard import NotSent

    def _fail(*args, **kwargs):
        raise AssertionError("opened an HTTP client for a non-local host while offline")

    monkeypatch.setattr(httpx, "AsyncClient", _fail)
    monkeypatch.setenv("LM_STUDIO_WIN_ENDPOINTS", _FAR)
    metadata = {"_win_endpoint": _FAR} if source == "pre-probed" else {}
    spec = types.SimpleNamespace(metadata=metadata, prompt="hi", constraints={}, role=None, specialization=None)

    with pytest.raises(NotSent, match="ORAMASYS_OFFLINE"):
        asyncio.run(worker_registry._lmstudio_win_worker(spec))


# ── points of sending ────────────────────────────────────────────────────────

_LAN = "http://" + ".".join(["192", "168", "1", "9"]) + ":1234"


def test_cloud_dispatch_is_refused_before_a_key_or_client_and_is_not_sent(offline, monkeypatch):
    from orchestrator import model_transport
    from orchestrator.dispatch_guard import NotSent

    registry = model_transport.ProviderTransportRegistry()
    name = next(
        key for key, target in registry._models.items()
        if target.frugality_tier == model_transport.PIPELINE_TIER and target.device == "cloud"
    )

    def _touched(*args, **kwargs):
        raise AssertionError("credential or client touched offline")

    monkeypatch.setattr(registry, "_credential", _touched)
    monkeypatch.setattr(registry, "_post", _touched)
    marks: list = []

    with pytest.raises(NotSent) as caught:
        asyncio.run(registry.dispatch(name, "hi", 8, "stage", commit=lambda: marks.append(1)))

    assert caught.value.fallback_safe is False
    assert marks == []


def test_candidate_probe_of_a_public_host_is_not_sent_offline(offline, monkeypatch):
    from orchestrator import fastapi_app

    async def _probe(*args, **kwargs):
        raise AssertionError("probe sent")

    for name in ("_probe_openai_compatible", "_probe_ollama_model", "_probe_glm_cloud_candidate"):
        monkeypatch.setattr(fastapi_app, name, _probe)
    far = types.SimpleNamespace(backend="ollama", name="m", host="gpu.example.invalid", port=11434)
    glm = types.SimpleNamespace(
        backend="ollama", name=fastapi_app._GLM_ORCHESTRATOR_MODEL, host="localhost", port=11434,
    )

    for model in (far, glm):
        ready, detail = asyncio.run(fastapi_app._candidate_availability(model))
        assert ready is False
        assert "offline" in detail


def test_oramasys_http_to_a_public_host_is_not_sent_offline(offline, ssrf_calls):
    from orchestrator import orama_bridge
    from orchestrator.dispatch_guard import NotSent

    with pytest.raises(NotSent):
        orama_bridge._dispatch_oramasys_http("https://oramasys.example.invalid/run", {}, 1.0)
    assert ssrf_calls == []


def test_embedding_on_a_public_host_is_not_sent_offline(offline, monkeypatch):
    from orchestrator import memory_embed
    from perpetua_tools import local_model_gate

    def _post(*args, **kwargs):
        raise AssertionError("embedding sent")

    monkeypatch.setattr(memory_embed.httpx, "post", _post)
    monkeypatch.setattr(memory_embed.httpx, "AsyncClient", _post)
    monkeypatch.setattr(memory_embed, "_OLLAMA_URL", _FAR)
    monkeypatch.setattr(memory_embed, "_PROBED_DIM", None)
    monkeypatch.delenv("EMBED_DIM", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", _FAR)

    assert memory_embed.probe_embed_dim() == 1024
    assert memory_embed._PROBED_DIM is None
    with pytest.raises(local_model_gate.LocalModelRefused):
        asyncio.run(memory_embed.get_embedding("text"))


def test_provider_limit_pages_are_not_fetched_offline(offline, monkeypatch):
    from orchestrator import provider_limits

    def _urlopen(*args, **kwargs):
        raise AssertionError("page fetched")

    monkeypatch.setattr(provider_limits.urllib.request, "urlopen", _urlopen)
    policy = {"official_references": [{
        "id": "r", "url": "https://docs.example.invalid/limits", "facts": [{"name": "f", "pattern": "x"}],
    }]}

    with pytest.raises(OSError, match="offline"):
        provider_limits._default_fetch("https://docs.example.invalid/limits", 1.0)
    assert policy["official_references"][0]["url"].startswith("https://")


def test_supervisor_pool_probe_skips_public_hosts_offline(offline, public_allowed, monkeypatch):
    import httpx

    from orchestrator import supervisor

    sent: list = []

    class _Client(_Recorder):
        def __init__(self, **kwargs):
            pass

        async def get(self, url, **kwargs):
            sent.append(url)
            return types.SimpleNamespace(status_code=200)

    owner = next(
        value for value in vars(supervisor).values()
        if isinstance(value, type) and "_get_reachable_windows_coder" in vars(value)
    )
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    monkeypatch.setenv("WIN_CODER_ENDPOINTS", _FAR)

    assert asyncio.run(owner._get_reachable_windows_coder()) is None
    assert sent == []


def test_lan_scan_does_not_probe_a_public_host_offline(offline, monkeypatch):
    from orchestrator import lan_discovery

    def _client(*args, **kwargs):
        raise AssertionError("probe sent")

    monkeypatch.setattr(lan_discovery.httpx, "AsyncClient", _client)
    discovery = lan_discovery.LANDiscovery(subnet="192.0.2.0/24")

    assert asyncio.run(discovery._probe_endpoint("gpu.example.invalid", 1234)) is None


def test_gossip_sends_only_to_local_peers_offline(offline, monkeypatch, tmp_path):
    from orchestrator import coordination, lan_gossip_bridge  # noqa: F401 - coordination first: import cycle

    sent: list = []

    class _Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, **kwargs):
            sent.append(url)

        async def get(self, url, **kwargs):
            sent.append(url)
            raise RuntimeError("no reply")

    monkeypatch.setattr(lan_gossip_bridge.httpx, "AsyncClient", _Client)
    bridge = lan_gossip_bridge.LanGossipBridge(
        db_path=str(tmp_path / "g.db"), peers=["https://peer.example.invalid", _LAN],
    )

    async def _run():
        await bridge.local.init_db()
        await bridge.forward_committed("agent_note", {}, "uuid-1")
        await bridge.tail(limit=1)

    asyncio.run(_run())

    assert sent == [f"{_LAN}/gossip/emit", f"{_LAN}/gossip/tail"]


@pytest.fixture
def bootstrap(monkeypatch, tmp_path):
    """alphaclaw_bootstrap with home and install folder in tmp, and every command recorded, not run."""
    from perpetua_tools import alphaclaw_bootstrap as module

    ran: list = []
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(module, "ALPHACLAW_INSTALL_DIR", tmp_path / "alphaclaw")
    monkeypatch.setattr(module.subprocess, "run", lambda cmd, *a, **k: ran.append(list(cmd)))
    monkeypatch.setattr(module.subprocess, "Popen", lambda cmd, *a, **k: ran.append(list(cmd)))
    monkeypatch.setattr(module.shutil, "which", lambda name: name)

    async def _none(*args, **kwargs):
        return None

    async def _ready(*args, **kwargs):
        return True

    monkeypatch.setattr(module, "_find_any_gateway", _none)
    monkeypatch.setattr(module, "_bootstrap_via_bare_openclaw", _none)
    monkeypatch.setattr(module, "_wait_for_gateway", _ready)
    monkeypatch.setattr(module, "_find_npx_v22plus", lambda: "npx")
    monkeypatch.setattr(module, "_is_openclaw_installed", lambda: False)
    monkeypatch.setattr(module, "_load_pt_state", dict)
    monkeypatch.setattr(module, "_write_openclaw_config", lambda *a: {})
    monkeypatch.setattr(module, "_ensure_agent_workspaces", lambda *a: None)
    monkeypatch.setattr(module, "_check_runtime_link", lambda: None)
    monkeypatch.setattr(module, "build_role_routing", lambda state: {})
    monkeypatch.setattr(
        module, "_gather_alphaclaw_credentials", lambda **k: {"password": "x", "is_default": True},
    )
    monkeypatch.setenv("OPENCLAW_GATEWAY_URL", "")
    from orchestrator import onboarding

    monkeypatch.setattr(onboarding, "write_onboarding_state", lambda state: None)
    return module, ran


def test_bootstrap_clones_and_installs_nothing_offline(offline, bootstrap, monkeypatch):
    module, ran = bootstrap
    monkeypatch.setattr(module, "_is_alphaclaw_installed", lambda: False)

    module._ensure_autoresearch()
    result = asyncio.run(module.bootstrap_alphaclaw())

    assert ran == []
    assert result["ok"] is False
    assert "offline" in result["error"]


def test_bootstrap_still_starts_an_installed_gateway_offline(offline, bootstrap, monkeypatch):
    module, ran = bootstrap
    monkeypatch.setattr(module, "_is_alphaclaw_installed", lambda: True)

    result = asyncio.run(module.bootstrap_alphaclaw())

    assert ran == [["npx", "--offline", "alphaclaw", "start"]]
    assert result["ok"] is True
