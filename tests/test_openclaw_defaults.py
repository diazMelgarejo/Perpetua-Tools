"""One reviewed source of truth for the OpenClaw defaults, with invariants, renderers and stale-copy protection."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from perpetua_tools import openclaw_defaults as od

ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = ROOT / "config" / "openclaw-defaults.json"
W_AND_B = "wandb/deepseek-ai/DeepSeek-V4.1-Flash-1017"
DENY = {"exec", "process", "browser", "canvas", "nodes", "cron", "gateway"}


@pytest.fixture()
def data() -> dict:
    return copy.deepcopy(od.load(DATA_PATH))


def test_the_shipped_defaults_validate_cleanly(data: dict) -> None:
    assert od.validate(data) == []


def test_the_default_chain_has_the_agreed_order_and_no_mac_lm_studio(data: dict) -> None:
    chain = od.chain_for(data)
    assert chain == [W_AND_B, "google/gemini-3.8-flash", "google/gemini-4-hydrogen", "ollama/qwen3.5:9b-mlx",
                     "openrouter/free"]
    assert not any(m.startswith("lmstudio-mac/") for m in chain)


def test_both_seats_start_on_terra_then_the_default_chain_so_wandb_is_never_dropped(data: dict) -> None:
    for seat in ("biafra", "autoresearcher"):
        chain = od.chain_for(data, seat)
        assert chain[0] == "openai/gpt-6.1-terra"
        assert chain[1:] == od.chain_for(data)
        assert W_AND_B in chain


def test_the_seats_deny_the_agreed_tools_and_biafra_may_delegate_to_autoresearcher(data: dict) -> None:
    for seat in ("biafra", "autoresearcher"):
        assert DENY <= set(data["seats"][seat]["tools_deny"])
    assert data["seats"]["biafra"]["subagents_allow"] == ["autoresearcher"]
    assert data["seats"]["biafra"]["alias"] == "MetaResearcher"


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d["chain"]["default"].append("lmstudio-mac/qwen3.5-9b-mlx"), "lmstudio-mac"),
        (lambda d: d["chain"]["default"].remove(W_AND_B), "W&B"),
        (lambda d: d["chain"]["default"].insert(1, "openai/gpt-6.2-sol"), "human-gated"),
        (lambda d: d["seats"]["autoresearcher"].__setitem__("model", "openai/gpt-6.2-astra"), "human-gated"),
        (lambda d: d["seats"]["biafra"]["tools_deny"].remove("exec"), "exec"),
        (lambda d: d["manual_only"]["lmstudio-mac"].__setitem__("enabled", True), "manual_only"),
        (lambda d: d["providers"]["wandb"].__setitem__("api_key", "sk-" + "a" * 40), "secret"),
        (lambda d: d["providers"]["wandb"].__setitem__("api_key_env", "not-an-env-name"), "env name"),
        (lambda d: d["seats"]["biafra"].__setitem__("subagents_allow", ["ghost"]), "unknown seat"),
    ],
)
def test_each_invariant_is_enforced(data: dict, mutate, needle: str) -> None:
    mutate(data)
    problems = od.validate(data)
    assert problems, "the broken defaults must be rejected"
    assert any(needle.lower() in p.lower() for p in problems), problems


def test_the_data_file_holds_names_only_never_a_value_that_looks_like_a_secret() -> None:
    text = DATA_PATH.read_text(encoding="utf-8")
    assert not re.search(r"sk-[A-Za-z0-9]{20,}|[0-9a-f]{40,}", text)
    assert "/Users/" not in text and not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text)


def test_entries_patch_uses_env_secret_refs_and_the_agreed_models(data: dict) -> None:
    patch = od.render_patch(data, shape="entries")
    assert patch["agents"]["defaults"]["model"]["primary"] == W_AND_B
    assert patch["agents"]["defaults"]["model"]["fallbacks"] == od.chain_for(data)[1:]
    wandb = patch["models"]["providers"]["wandb"]
    assert wandb["apiKey"] == {"source": "env", "provider": "default", "id": "WANDB_API_KEY"}
    assert patch["models"]["providers"]["openai"]["agentRuntime"] == {"id": "codex"}
    assert patch["plugins"]["entries"]["codex"] == {"enabled": True}
    biafra = patch["agents"]["entries"]["biafra"]
    assert biafra["model"]["primary"] == "openai/gpt-6.1-terra"
    assert biafra["thinkingDefault"] == "medium"
    assert biafra["tools"]["deny"] == data["seats"]["biafra"]["tools_deny"]
    assert biafra["subagents"] == {"allowAgents": ["autoresearcher"]}
    assert "lmstudio-mac" not in json.dumps(patch)


def test_list_patch_is_the_legacy_shape_with_the_same_models(data: dict) -> None:
    patch = od.render_patch(data, shape="list")
    ids = {a["id"]: a for a in patch["agents"]["list"]}
    assert set(ids) == {"biafra", "autoresearcher"}
    assert ids["autoresearcher"]["model"]["primary"] == "openai/gpt-6.1-terra"
    assert "entries" not in patch["agents"]
    assert "lmstudio-mac" not in json.dumps(patch)


def test_drift_is_empty_for_a_config_that_matches_and_names_the_path_when_it_does_not(data: dict) -> None:
    config = od.render_patch(data, shape="entries")
    assert od.drift(data, config) == []
    config["agents"]["defaults"]["model"]["fallbacks"].insert(0, "lmstudio-mac/qwen3.5-9b-mlx")
    found = od.drift(data, config)
    assert [d["path"] for d in found] == ["agents.defaults.model.fallbacks"]


def test_hydrogen_backs_up_3_8_flash_so_a_retired_model_still_has_its_replacement(data: dict) -> None:
    chain = od.chain_for(data)
    assert chain.index("google/gemini-4-hydrogen") == chain.index("google/gemini-3.8-flash") + 1


def test_drift_ignores_fields_openclaw_adds_to_a_model_entry_but_catches_a_real_change(data: dict) -> None:
    config = od.render_patch(data, shape="entries")
    config["models"]["providers"]["google"]["models"][0]["thinkingLevelMap"] = {}  # normalized by OpenClaw itself
    assert od.drift(data, config) == []
    config["models"]["providers"]["google"]["models"][0]["maxTokens"] = 1
    found = od.drift(data, config)
    assert len(found) == 1 and found[0]["path"].endswith("gemini-3.8-flash.maxTokens")


def test_only_biafra_renders_an_identity_because_the_live_autoresearcher_has_none(data: dict) -> None:
    entries = od.render_patch(data, shape="entries")["agents"]["entries"]
    assert entries["biafra"]["identity"] == {"name": "Biafra (MetaResearcher)"}
    assert "identity" not in entries["autoresearcher"]


def test_drift_never_prints_a_secret_value(data: dict) -> None:
    config = od.render_patch(data, shape="entries")
    config["models"]["providers"]["wandb"]["apiKey"] = "sk-" + "b" * 40
    found = od.drift(data, config)
    assert found and "sk-" + "b" * 10 not in json.dumps(found)


def test_fingerprint_ignores_key_order_and_the_vendor_stamp(data: dict) -> None:
    shuffled = json.loads(json.dumps(data, sort_keys=True))
    assert od.fingerprint(shuffled) == od.fingerprint(data)
    stamped = dict(data, _vendor={"source_sha256": "x"})
    assert od.fingerprint(stamped) == od.fingerprint(data)
    changed = copy.deepcopy(data)
    changed["chain"]["default"].reverse()
    assert od.fingerprint(changed) != od.fingerprint(data)


NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


def test_the_vendored_copy_carries_a_self_checking_stamp(data: dict) -> None:
    text = od.vendored_copy(data, now=NOW)
    stamp = json.loads(text)["_vendor"]
    assert stamp["source_sha256"] == od.fingerprint(data)
    assert stamp["source_updated"] == data["updated"] and stamp["vendored_at"].startswith("2026-11-27")
    assert od.verify_vendored(text, live_fingerprint=od.fingerprint(data), now=NOW)["status"] == "ok"


def test_a_stale_copy_warns_visibly_when_the_live_file_has_moved_on(data: dict) -> None:
    text = od.vendored_copy(data, now=NOW)
    verdict = od.verify_vendored(text, live_fingerprint="0" * 64, now=NOW)
    assert verdict["status"] == "stale"
    assert "differs from the live" in verdict["message"] and "sync" in verdict["message"].lower()


def test_an_old_copy_warns_when_the_live_file_cannot_be_reached(data: dict) -> None:
    text = od.vendored_copy(data, now=NOW)
    verdict = od.verify_vendored(text, live_fingerprint=None, now=NOW + timedelta(days=45), max_age_days=30)
    assert verdict["status"] == "old"
    assert "45 days" in verdict["message"] and "cannot verify" in verdict["message"].lower()


def test_a_hand_edited_copy_is_rejected(data: dict) -> None:
    obj = json.loads(od.vendored_copy(data, now=NOW))
    obj["chain"]["default"].append("lmstudio-mac/qwen3.5-9b-mlx")
    verdict = od.verify_vendored(json.dumps(obj), live_fingerprint=None, now=NOW)
    assert verdict["status"] == "tampered"


def test_the_cli_validates_renders_checks_and_fingerprints(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert od.main(["--validate"]) == 0
    assert od.main(["--fingerprint"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()[-1]) == 64
    assert od.main(["--render-patch", "--shape", "entries"]) == 0
    patch = json.loads(capsys.readouterr().out)
    assert patch["agents"]["defaults"]["model"]["primary"] == W_AND_B
    good = tmp_path / "good.json"
    good.write_text(json.dumps(patch), encoding="utf-8")
    assert od.main(["--check", str(good)]) == 0
    patch["agents"]["defaults"]["model"]["primary"] = "openai/gpt-6.2-sol"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(patch), encoding="utf-8")
    assert od.main(["--check", str(bad)]) == 1


def test_drift_ignores_any_field_openclaw_adds_in_either_shape(data: dict) -> None:
    """OpenClaw normalizes entries on write (thinkingLevelMap, agentDir, workspace ...): extras are never drift."""
    config = od.render_patch(data, shape="entries")
    config["agents"]["entries"]["biafra"]["agentDir"] = "/x"
    config["agents"]["entries"]["biafra"]["workspace"] = "/y"
    config["agents"]["entries"]["biafra"]["model"]["thinkingLevelMap"] = {}
    config["agents"]["defaults"]["bootstrapMaxChars"] = 5000
    config["models"]["providers"]["wandb"]["models"][0]["thinkingLevelMap"] = {}
    config["models"]["providers"]["wandb"]["extraProviderField"] = True
    assert od.drift(data, config) == []
    legacy = od.render_patch(data, shape="list")
    for agent in legacy["agents"]["list"]:
        agent["agentDir"] = "/x"
        agent["model"]["thinkingLevelMap"] = {}
    assert od.drift(data, legacy) == []


def test_drift_still_reports_a_changed_or_missing_expected_field_next_to_extras(data: dict) -> None:
    config = od.render_patch(data, shape="entries")
    config["agents"]["entries"]["biafra"]["thinkingLevelMap"] = {}
    config["agents"]["entries"]["biafra"]["model"]["primary"] = "openai/gpt-6.2-astra"
    del config["agents"]["entries"]["autoresearcher"]["tools"]
    paths = {d["path"] for d in od.drift(data, config)}
    assert paths == {"agents.entries.biafra.model.primary", "agents.entries.autoresearcher.tools.deny"}


def test_the_stamp_also_covers_the_vendored_module(data: dict) -> None:
    source = "def f():\n    return 1\n"
    text = od.vendored_copy(data, now=NOW, module_source=source)
    assert json.loads(text)["_vendor"]["module_sha256"]
    assert od.verify_vendored(text, live_fingerprint=od.fingerprint(data), now=NOW, module_source=source)["status"] == "ok"
    edited = od.verify_vendored(text, live_fingerprint=od.fingerprint(data), now=NOW, module_source=source + "# hand edit\n")
    assert edited["status"] == "tampered" and "module" in edited["message"]
    bare = od.vendored_copy(data, now=NOW)  # stamped without a module hash
    assert od.verify_vendored(bare, now=NOW, module_source=source)["status"] == "invalid"


GATED_GOOGLE = {"gemini-main/gemini-pro-latest", "openrouter/google/gemini-4-argon"}


def test_the_pinned_google_providers_keep_their_names_keys_and_bare_model_ids(data: dict) -> None:
    expected = {
        "gemini-main": ("OPENCLAW_MODELS_PROVIDERS_GEMINI_MAIN_APIKEY",
                        ["gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-pro-latest"]),
        "gemini-fallback": ("OPENCLAW_MODELS_PROVIDERS_GEMINI_FALLBACK_APIKEY", ["gemini-flash-latest"]),
    }
    for name, (key_name, ids) in expected.items():
        provider = data["providers"][name]
        assert provider["api"] == "google-generative-ai"
        assert provider["api_key_env"] == key_name
        assert [model["id"] for model in provider["models"]] == ids


def test_every_pinned_google_model_is_allowed_for_explicit_selection(data: dict) -> None:
    allowed = od.render_patch(data)["agents"]["defaults"]["models"]
    for name in ("gemini-main", "gemini-fallback"):
        for model in data["providers"][name]["models"]:
            assert f"{name}/{model['id']}" in allowed
    assert "openrouter/google/gemini-4-argon" in allowed


def test_gemini_pro_and_argon_are_human_gated(data: dict) -> None:
    assert GATED_GOOGLE <= set(data["human_gated_models"])


@pytest.mark.parametrize("model", sorted(GATED_GOOGLE))
def test_a_gated_google_model_can_never_become_a_default(data: dict, model: str) -> None:
    data["chain"]["default"].append(model)
    assert any("human-gated" in problem and model in problem for problem in od.validate(data))
    data["chain"]["default"].remove(model)
    data["seats"]["autoresearcher"]["model"] = model
    assert any("human-gated" in problem and model in problem for problem in od.validate(data))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["chain"]["default"].insert(3, "ollama/second:7b"),
        lambda d: d["seats"]["autoresearcher"]["heartbeat"].__setitem__("model", "ollama/second:7b"),
        lambda d: d["seats"]["biafra"].__setitem__("model", "ollama/second:7b"),
    ],
)
def test_routes_may_name_only_one_local_model(data: dict, mutate) -> None:
    """One barrel: two local routes would ask one host to hold two models."""
    mutate(data)

    assert any("one local model" in problem for problem in od.validate(data))


def test_a_cloud_model_served_through_ollama_does_not_count_as_local(data: dict) -> None:
    data["chain"]["default"].insert(3, "ollama/glm-5.3-flash:cloud")

    assert not any("one local model" in problem for problem in od.validate(data))


# Assembled so that no tracked line looks like a credential.
GOOGLE_STYLE_KEY = "AIza" + "Sy" + "Q" * 33


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["providers"]["google"].__setitem__("apiKey", GOOGLE_STYLE_KEY),
        lambda d: d["providers"]["google"].__setitem__("apiKey", {"source": "env", "provider": "default",
                                                                 "id": GOOGLE_STYLE_KEY}),
        lambda d: d["providers"]["google"].__setitem__("apiKey", {"source": "file", "id": "GEMINI_API_KEY"}),
        lambda d: d["providers"]["ollama"].__setitem__("api_key_placeholder", GOOGLE_STYLE_KEY),
        lambda d: d["manual_only"]["lmstudio-mac"].__setitem__("api_key_placeholder", "hunter2-real"),
        lambda d: d["providers"]["google"].__setitem__(
            "apiKey", {"source": "env", "provider": GOOGLE_STYLE_KEY, "id": "GEMINI_API_KEY"}),
        lambda d: d["providers"]["google"].__setitem__(
            "apiKey", {"source": "env", "provider": "sk-" + "a" * 24, "id": "GEMINI_API_KEY"}),
        lambda d: d["providers"]["google"].__setitem__(
            "apiKey", {"source": "env", "provider": {"value": GOOGLE_STYLE_KEY}, "id": "GEMINI_API_KEY"}),
    ],
)
def test_a_literal_credential_in_any_key_field_is_a_problem(data: dict, mutate) -> None:
    mutate(data)

    assert any("apiKey" in problem or "api_key" in problem for problem in od.validate(data))


@pytest.mark.parametrize(
    "reference",
    ["${GEMINI_API_KEY}", "${env:GEMINI_API_KEY}", "ollama-local",
     {"source": "env", "provider": "default", "id": "GEMINI_API_KEY"}],
)
def test_references_and_local_placeholders_stay_allowed(data: dict, reference) -> None:
    data["providers"]["google"]["apiKey"] = reference

    assert od.validate(data) == []


def test_a_human_gated_model_may_not_be_a_heartbeat(data: dict) -> None:
    data["seats"]["autoresearcher"]["heartbeat"]["model"] = "gemini-main/gemini-pro-latest"
    assert "gemini-main/gemini-pro-latest" in data["human_gated_models"]

    assert any("human-gated" in p and "heartbeat" in p for p in od.validate(data))


@pytest.mark.parametrize(
    "path",
    [
        ("model_aliases",), ("baseline",), ("thinking",), ("plugins",), ("env",), ("chain", "default"),
        ("thinking", "default"), ("baseline", "update", "auto"), ("env", "shell_import", "timeout_ms"),
        ("seats", "biafra", "model"), ("seats", "biafra", "tools_deny"), ("seats", "autoresearcher", "heartbeat", "target"),
        ("providers", "wandb", "base_url"), ("providers", "wandb", "models", 0, "context_window"),
        ("model_aliases", "*", "alias"),
    ],
)
def test_validation_names_anything_the_renderer_needs_before_it_renders(data: dict, path: tuple) -> None:
    node = data
    for part in path[:-1]:
        node = node[next(iter(node)) if part == "*" else part]
    del node[path[-1]]

    assert od.validate(data), path


@pytest.mark.parametrize("section", ["providers", "seats", "model_aliases", "baseline"])
def test_a_section_of_the_wrong_type_is_a_problem_not_a_crash(data: dict, section: str) -> None:
    data[section] = ["not", "a", "mapping"]

    assert od.validate(data)


def test_a_credential_under_a_key_field_is_never_printed_by_drift(data: dict) -> None:
    config = od.render_patch(data)
    config["models"]["providers"]["google"]["apiKey"]["id"] = GOOGLE_STYLE_KEY

    found = od.drift(data, config)

    assert [item["actual"] for item in found] == [od.REDACTED] and GOOGLE_STYLE_KEY not in repr(found)


def test_a_vendor_stamp_without_an_offset_is_read_as_utc(data: dict) -> None:
    text = od.vendored_copy(data, now=datetime(2026, 11, 27))

    assert od.verify_vendored(text)["status"] in ("ok", "old")
    assert od.verify_vendored(text, now=datetime(2027, 6, 1))["status"] == "old"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.pop("updated"),
        lambda d: d["chain"]["default"].append(7),
        lambda d: d["human_gated_models"].append({"model": "x"}),
    ],
    ids=["no-updated-date", "non-text-route", "non-text-gated-model"],
)
def test_validation_rejects_what_would_crash_the_renderer_or_the_stamp(data: dict, mutate) -> None:
    mutate(data)

    assert od.validate(data)


def test_defaults_that_are_not_a_mapping_are_a_problem_not_a_crash() -> None:
    assert od.validate(["not", "a", "mapping"])


def _copied_module(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "openclaw_defaults.py"
    target.write_text(Path(od.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("openclaw_defaults_copied", target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_vendored_copy_reads_the_data_file_beside_it(tmp_path: Path) -> None:
    folder = tmp_path / "config" / "vendored" / "openclaw-defaults"
    folder.mkdir(parents=True)
    (folder / "openclaw-defaults.json").write_text(od.vendored_copy(od.load(DATA_PATH)), encoding="utf-8")

    module = _copied_module(folder)

    assert module.DEFAULT_PATH == (folder / "openclaw-defaults.json").resolve()
    assert module.validate(module.load()) == []


def test_the_live_layout_still_reads_the_config_folder() -> None:
    assert od.DEFAULT_PATH == DATA_PATH.resolve()


@pytest.mark.parametrize("field, value", [("note", "sk-" + "a" * 40), ("source_sha256", "sk-" + "a" * 40), ("extra", "b" * 64)])
def test_only_the_stamp_hashes_are_exempt_from_the_secret_scan(data: dict, field: str, value: str) -> None:
    stamped = json.loads(od.vendored_copy(data, module_source="x"))
    assert od.validate(stamped) == []
    stamped["_vendor"][field] = value

    assert od.validate(stamped), field


def test_an_accepted_api_key_reference_is_rendered(data: dict) -> None:
    provider = data["providers"]["wandb"]
    provider.pop("api_key_env", None)
    provider["apiKey"] = {"source": "env", "provider": "default", "id": "WANDB_API_KEY"}
    assert od.validate(data) == []

    rendered = od.render_patch(data)["models"]["providers"]["wandb"]["apiKey"]

    assert rendered == provider["apiKey"] and rendered is not provider["apiKey"]


def test_the_env_name_takes_precedence_over_an_api_key_reference(data: dict) -> None:
    data["providers"]["wandb"]["apiKey"] = "${env:OTHER_KEY}"

    assert od.render_patch(data)["models"]["providers"]["wandb"]["apiKey"]["id"] == data["providers"]["wandb"]["api_key_env"]


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d["seats"]["biafra"].__setitem__("subagents_allow", 7), "subagents_allow"),
        (lambda d: d["seats"]["biafra"].__setitem__("subagents_allow", ["autoresearcher", 3]), "subagents_allow"),
        (lambda d: d["providers"]["wandb"]["models"][0].__setitem__("cost", None), "cost"),
        (lambda d: d["providers"]["wandb"]["models"][0].__setitem__("cost", [1]), "cost"),
    ],
)
def test_an_optional_field_of_the_wrong_type_is_a_problem_not_a_crash(data: dict, mutate, needle: str) -> None:
    mutate(data)

    assert any(needle in problem for problem in od.validate(data))


def test_omitted_optional_fields_stay_valid(data: dict) -> None:
    data["seats"]["biafra"].pop("subagents_allow")
    for model in data["providers"]["wandb"]["models"]:
        model.pop("cost", None)

    assert od.validate(data) == [] and od.render_patch(data)


@pytest.mark.parametrize(
    "value",
    [["sk-" + "a" * 40], {"nested": ["x", "sk-" + "a" * 40]}, [{"apiKey": "plain-looking-value"}], {"token": "plain-looking-value"}],
    ids=["list", "deep", "key-in-list", "key-in-mapping"],
)
def test_drift_never_prints_a_credential_held_inside_a_container(data: dict, value) -> None:
    config = od.render_patch(data)
    config["agents"]["defaults"]["model"]["fallbacks"] = value

    shown = json.dumps(od.drift(data, config))

    assert "sk-" + "a" * 40 not in shown and "plain-looking-value" not in shown and od.REDACTED in shown


def test_drift_redacts_a_google_style_key_sitting_in_the_fallbacks_list(data: dict) -> None:
    config = od.render_patch(data)
    config["agents"]["defaults"]["model"]["fallbacks"] = [GOOGLE_STYLE_KEY]

    shown = json.dumps(od.drift(data, config))

    assert GOOGLE_STYLE_KEY not in shown and od.REDACTED in shown


def test_the_vendor_copy_command_prints_a_copy_a_consumer_accepts(capsys: pytest.CaptureFixture[str]) -> None:
    assert od.main(["--vendor-copy"]) == 0

    stamp = json.loads(capsys.readouterr().out)["_vendor"]

    assert stamp["module_sha256"] == hashlib.sha256(Path(od.__file__).read_text(encoding="utf-8").encode("utf-8")).hexdigest()


# Each is assembled so that no tracked line looks like a credential.
VENDOR_SHAPED_KEYS = [
    GOOGLE_STYLE_KEY,
    "gh" + "p_" + "a1B2" * 9,
    "sk-" + "proj-" + "a1B2_c3D4-" * 4,
    "x" + "oxb-" + "1234567890-abcdefABCDEF",
    "h" + "f_" + "a1B2" * 9,
    "Zk9" + "qT4mPb7Wc2Rn8Vx5Ld1Hs6Yg3",  # no known prefix: long, mixed case and digits
]


@pytest.mark.parametrize("key", VENDOR_SHAPED_KEYS, ids=["google", "github", "openai-project", "slack", "hf", "unknown"])
@pytest.mark.parametrize("place", ["list", "scalar", "inside-text"])
def test_drift_never_prints_a_key_shaped_string_wherever_it_sits(data: dict, key: str, place: str) -> None:
    config = od.render_patch(data)
    model = config["agents"]["defaults"]["model"]
    if place == "list":
        model["fallbacks"] = [key]
    else:
        model["primary"] = key if place == "scalar" else f"Bearer {key}"

    found = od.drift(data, config)

    assert found and key not in json.dumps(found) and od.REDACTED in json.dumps(found)


@pytest.mark.parametrize(
    "name",
    ["lmstudio-mac/qwen3.5-9b-mlx", "wandb/deepseek-ai/DeepSeek-V4.1-Flash-1017",
     "anthropic/claude-haiku-4-5-20251001", "lmstudio-win/Qwen3-Coder-30B-A3B-Instruct",
     "ollama/task-coordinator-and-reporting-model"],
)
def test_drift_still_names_an_unexpected_model(data: dict, name: str) -> None:
    config = od.render_patch(data)
    config["agents"]["defaults"]["model"]["fallbacks"] = [name]

    assert name in json.dumps(od.drift(data, config))


def test_validation_cli_does_not_echo_input_derived_diagnostics(
    data: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Invalid input cannot put its credential material in CLI diagnostics."""
    secret = "sk-" + "Z9" * 15
    data["manual_only"][secret] = {"enabled": True}
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    assert od.main(["--data", str(path), "--validate"]) == 1
    report = capsys.readouterr()
    assert report.out == "invalid OpenClaw defaults\n"
    assert report.err == ""
    assert od.main(["--data", str(path), "--render-patch"]) == 2
    report = capsys.readouterr()
    assert report.out == ""
    assert report.err == "refusing: the defaults are invalid\n"


def test_task_like_text_is_valid_and_prefixed_key_is_rejected(data: dict) -> None:
    """Distinguish an embedded word from a key prefix at a real boundary."""
    data["updated"] = "task-documentationstandardization"
    assert not od.validate(data)
    data["updated"] = "credential " + "sk-" + "X9" * 15
    assert od.validate(data)


def test_both_gemini_38_flash_routes_render_with_medium_thinking(data: dict) -> None:
    """The route alias must not inherit the global high-effort setting."""
    routes = od.render_patch(data)["agents"]["defaults"]["models"]
    for route in ("google/gemini-3.8-flash", "gemini-main/gemini-3.8-flash"):
        assert routes[route]["params"]["thinking"] == "medium"
