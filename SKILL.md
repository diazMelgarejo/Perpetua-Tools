# SKILL.md — Perpetua-Tools Model Selection Skill

> **Version:** `v1.1.1.0` · **Updated:** 2026-04-08
> 
> **Repo:** https://github.com/diazMelgarejo/Perpetua-Tools · **Branch:** `main`

**Layering (all interoperable and independently configurable):**

| Layer | Repo | Role |
|-------|------|------|
| **Orchestrator & instance manager** | **Perpetua-Tools** (this repo) | Top-level agent lifecycle, `ModelRegistry` / `config/*.yml`, FastAPI `/orchestrate`, idempotency |
| **Reasoning & routing methodology** | **orama-system** | [`bin/orama-system/SKILL.md`](https://github.com/diazMelgarejo/orama-system/blob/main/bin/orama-system/SKILL.md), AFRP (pre-router gate) / CIDF / process; multi-agent registry is **separately installable** and **not** required to run this orchestrator |
| **Subagent auto-selection (ECC-style)** | **ECC Tools** | Default subagent routing unless the top-level orchestrator overrides roles |
| **AutoResearch sync** | [uditgoenka/autoresearch](https://github.com/uditgoenka/autoresearch) | Idempotent sync of the Claude Code research-loop plugin; integrated via `/autoresearch/*` endpoints and `orchestrator/autoresearch_bridge.py`. `/autoresearch` slash-command availability is **not a hard dependency**: prefers the idempotent global skill install (`scripts/install-vendor-guided.sh`), falls back to the Claude Code plugin marketplace, then to a micro-implementation if neither is present. The underlying orchestration (git sync, GPU dispatch, dry-run planning) works regardless. Karpathy's repo is the original single-track `train.py` loop only. Qu and Lu, [arXiv:2603.23420](https://arxiv.org/abs/2603.23420), are the bilevel mechanism paper. EdwardOptimization/Bilevel-Autoresearch branch `experimental/tri-level-pr2` is optional Level 3 research; its report does not show a reliable gain over bi-level. |

**Selection order:** Top-level model routing follows **this `SKILL.md` → `orchestrator/model_registry.py` + `config/models.yml` / `routing.yml`** first. Subagents use **ECC-tools** defaults unless overridden. **orama-system** remains the methodology layer for reasoning execution, not a hard dependency of the YAML registry.

**Harness model defaults** (provider-agnostic; the harness picks the path):
cite [Alexandria model-governance](https://github.com/oramasys/alexandria/blob/docs/mig-pack-ingest-20260925/docs/standards/model-governance.md)
(PR #1, tip `d6da6781`) and the local pin `docs/standards/model-governance.md`.
Cursor / Grok Bot default: `grok-4.7` `{effort: medium, fast: false}`.
Allowed alternatives: `composer-2.5`, or `gpt-5.6-terra` at medium, both with fast off.
Anthropic default: `claude-sonnet-5-5` medium. `grok-4.5` is banned.
`auto` is editor-only. Agents never self-escalate.
The local-first runtime frugality ladder below is unchanged.

### Local selection is not permission to load

This is operator guidance derived from PT #526, not a claim that the gate
implementation ships on this #528 branch. Check the installed PT revision.

- A registry match selects an exact engine, endpoint and model ID. It does
  not establish residency or authorize a load, swap, or remote fallback.
- On a gate-enabled Mac, use the PT request slot for the entire request,
  including embeddings. Checking once before dispatch leaves time for a swap.
  Treat incomplete inventory, an expiring model or unreadable policy as a
  refusal. Do not unload another model to make the request succeed.
- On Windows, do not infer enforcement from a working lock or a healthy
  endpoint. Before a manual load, get operator approval and inspect both
  Ollama and LM Studio. Do not probe by sending inference or loading a model.
- Verify the policy in the built wheel, not just the source checkout. Keep
  model-load approval distinct from provider attestation and request scopes.

**Optional (code review only):** For graph-first review workflows (not dispatch), see orama-system [`bin/orama-system/skills/code-review/SKILL.md`](../orama-system/bin/orama-system/skills/code-review/SKILL.md) (CRG → gbrain → Read).

---

## State Ownership & Redis Strategy

> **Canonical MVP wording:** For MVP/v1.0, orama remains stateless and has no Redis requirement. PT is the sole orchestration layer and owns agent instantiation, tracking, queueing, budget enforcement, and file-based runtime state. Redis-backed coordination is a future PT-only enhancement planned for multi-instance distributed deployments in v1.1 and above.

**Rules:**
- Single PT instance or LAN MVP per machine: file-based state only (`.state/agents.json`; spend in the private SQLite budget store `.state/budget.sqlite3`, see `docs/coordination/spend-gate.md`)
- No Redis mentions in orama install/runtime requirements
- Any future queue/cache/distributed lock support belongs to PT
- Redis only activates when PT supports multi-instance distributed operation (v1.1+), not before

---

## Multi-Computer Orchestration (Hardware-Aware)

This orchestrator is designed for **full hardware profile awareness** [web:40] across a distributed LAN environment. It adapts standard multi-agent orchestration strategies [web:23][web:25] (sequential, concurrent, routing) to physical hardware constraints.

### LAN Resume & Distributed Discovery
- **Automatic Resume (LAN Detect)**: On startup, the system scans the LAN for existing instances (Redis: `agent:registry:*` or local `.state/agents.json`).
- **Session Continuity**: Resume from the last known state by re-attaching to running agent processes or resuming from the **Short Persistence Log** (`.state/session.log`).
- **Discovery Strategy**: Attempt to connect to `REDIS_HOST`. If unreachable, fallback to the local state file for standalone operations.

### Spawn Reconciliation (Pre-Model Spawning)
- **Centralized Registry Check**: Before spawning any agent, the orchestrator MUST check the `AgentTracker` (global registry) for an existing agent with the same `role` and `task_hash`.
- **Proper Session Planning**: Reconcile spawns *before* model assignment to prevent dual-task GPU contention or redundant model loading.
- **Model Assignment**: Once a spawn is reconciled, assign the model based on the hardware profile's VRAM/RAM ceiling (see [hardware/SKILL.md](https://github.com/diazMelgarejo/Perpetua-Tools/blob/main/hardware/SKILL.md)).

### Profile Deployment Logic
| Profile ID | Architecture | Core Specialization | Primary Use Case |
|---|---|---|---|
| `mac-studio` | Apple Silicon | Low-latency, Large RAM | Orchestration, Synthesis, Multi-step reasoning |
| `win-rtx3080` | x86-64 / CUDA | Parallel GPU compute | Heavy coding, Critic passes, ML experiments |

---

## Hardware Affinity (Perpetua-Tools owns enforcement)

> **Skill:** `.claude/skills/hardware-policy/SKILL.md` — operational playbook (CLI, layers, gap history).
> **Policy:** `config/model_hardware_policy.yml` · **API:** `src/utils/hardware_policy.py`
> **Validation:** `scripts/hardware_policy_cli.py` · **Human gate:** `orama-system/start.sh --hardware-policy`

orama's `hardware-affinity-gate` skill imports PT rules **one-way** — do not duplicate policy in orama or here.

### Canonical enforcement stack

| Layer | Component |
|-------|-----------|
| Policy | `config/model_hardware_policy.yml` |
| API | `src/utils/hardware_policy.py` (`load_policy`, `check_affinity`, `filter_models_for_platform`) |
| CLI | `scripts/hardware_policy_cli.py` (delegates to API — never duplicate parsers) |
| Researchers | `scripts/launch_researchers.py` (`_platform_for_role`, `_pick_model_with_affinity`) |
| Runtime | `agent_launcher.py`, `orchestrator/supervisor.py`, `worker_registry.py` |
| Discovery | `src/perpetua/discovery/selector.py` (`_MIRROR_BACKENDS`) |

Refer to [hardware/SKILL.md](hardware/SKILL.md) for role matrix and VRAM constraints.

### Hardware Profiles — Model Guidance

> ⚠️ **Never hardcode model names in production code** — query `/api/tags` (Ollama) or `/v1/models` (LM Studio) at runtime (see Skill 3 and `src/utils/hardware_policy.py`).
>
> The examples below are **known-good references from operational experience**, not defaults to hardcode. They serve as smoke-test baselines only.

### Profile A — mac-studio (16GB+ Unified Memory)
- **Primary**: `glm-5.3-flash:cloud` via local Ollama when the live probe succeeds
- **Local Fallback**: `Qwen3.5-9B-MLX-4bit` (LM Studio, Metal full offload, context 4096) or `qwen3.5:9b-mlx` via Ollama (`localhost:11434`)
- **Roles**: Thin Orchestrator via GLM, local verifier/orchestrator fallback via Mac LM Studio/Ollama.
- **VRAM**: N/A (Unified). LM Studio/Ollama handle Apple Silicon Metal natively.

### Profile B — win-rtx3080 (10GB VRAM)
- **Primary (LM Studio)**: `Qwen3.5-27B-Claude-4.6-Opus-Reasoning-Distilled-v2` (`gpu_offload=40`, context 16384)
- **Roles**: Coder, Checker, Refiner, Executor, Verifier, AutoResearch Coder
- **NEVER Mac models:** `qwen3.5-9b-mlx`, `qwen3.5-9b-mlx-4bit`, `gemma-4-e4b-it`
- **NEVER load MLX models on Windows** — MLX requires Apple Silicon Metal.
- **Constraints:** `gpu_offload=40` layers max; probe `/api/tags` or `/v1/models` for available quant variants (`gemma-4-26b-a4b-it`, `qwen3.5:35b-a3b-q4_K_M`, or `qwen3-coder` family at `http://<YOUR_WINDOWS_IP>:11434`).

### Canonical Model Routing Decision Tree
```
Task Received
│
├─ Mac host?
│  └─ ALWAYS primary: Qwen3.5-9B-MLX-4bit
│  └─ NEVER Windows models or CUDA-only layers
│
├─ Windows host?
│  └─ ALWAYS primary: Qwen3.5-27B-Claude-4.6-Opus-Reasoning-Distilled-v2
│  └─ NEVER Mac models, MLX, or Metal-only paths
│
└─ Cloud / Perplexity route only when budget + internet allow

---

## Cloud Routing Rules (< $5/month budget)

Paid cloud is last on the runtime ladder. Cost gate fails closed.
Approval rule: [Escalation approval regimes](docs/standards/model-governance.md#escalation-approval-regimes).

### Anthropic path — default Claude Sonnet 5.5 (medium)
```python
CLOUD_ORCHESTRATION = {
    "provider": "anthropic",
    "model": "claude-sonnet-5-5",
    "effort": "medium",
    "trigger_conditions": [
        "strategic_decision == True",
        "reasoning_steps > 200",
        "multi_repo_coordination == True"
    ],
    "max_calls_per_day": 3,
    "max_tokens_per_call": 500, # Keep prompts SHORT
    "estimated_cost_per_call": 0.05,
    "fallback": "qwen3-30b-critic" # Dell local
}
```

Cursor / Grok Bot agent launches use `grok-4.7` at medium with fast off,
not this Anthropic block. Do not treat Claude as the only path.

### Priority 2 — Finance & Real-Time Research (Perplexity Sonar Reasoning Pro)
```python
CLOUD_RESEARCH = {
    "provider": "perplexity",
    "model": "sonar-reasoning-pro",
    "trigger_conditions": [
        "requires_recent_info == True",
        "is_finance_realtime == True",
        "query_date_range < 7_days"
    ],
    "max_calls_per_day": 2,
    "max_tokens_per_call": 1500,
    "estimated_cost_per_call": 0.03,
    "fallback": "qwen3-30b-critic" # Dell local, no real-time data
}
```

### Budget Guard
```python
BUDGET_GUARD = {
    "max_daily_spend_usd": 0.17, # ~$5/month / 30 days
    "max_daily_calls": 5,
    "redis_tracking": True,
    "hard_cutoff": True, # NEVER exceed, always fallback
    "fallback_on_exceed": "qwen3-30b-critic"
}
```

---

## Local Model Routing Decision Tree

```
Task Received
│
├─ Privacy Critical?
│  └─ YES → ALWAYS local, skip cloud
│     ├─ Code task → win-rtx3080: Qwen3.5-27B (LM Studio) → qwen3-coder:14b → local LM Studio fallbacks
│     └─ Standard → mac-studio: glm-5.3-flash:cloud probe → Qwen3.5-9B-MLX-4bit if GLM unavailable
│
├─ Budget exhausted OR Internet offline?
│  └─ YES → win-rtx3080: qwen3-30b-critic (FALLBACK)
│
├─ Real-time data needed (< 7 days)?
│  └─ YES + Budget OK → Perplexity: grok-4.1-thinking
│
├─ Strategic reasoning (> 200 steps)?
│  └─ YES + Budget OK → Perplexity: claude-sonnet-4.5-thinking
│
├─ Heavy code generation (> 500 lines)?
│  ├─ > 2000 lines → win-rtx3080: Qwen3.5-27B (LM Studio, context 16384)
│  └─ 500-2000 lines → win-rtx3080: Qwen3.5-27B (LM Studio)
│
├─ Quick/interactive task?
│  └─ mac-studio: glm-5.3-flash:cloud if reachable, else Qwen3.5-9B-MLX-4bit
│
└─ Default → mac-studio: Qwen3.5-9B-MLX-4bit (LM Studio, context 4096)
```

---

## Critic & Refinement Pass (Qwen3-30B)
The `qwen3:30b-a3b-instruct-q4_K_M` model on Dell serves as:
1. **Default Offline Fallback** — Replaces any cloud model when unreachable
2. **Local Critic** — Reviews batch agent outputs for quality (score 1-10)
3. **Refiner** — Improves sub-agent outputs before synthesis
4. **Orchestration Fallback** — Decomposes tasks when Claude is unavailable

```python
CRITIC_CONFIG = {
    "model": "qwen3:30b-a3b-instruct-q4_K_M",
    "endpoint": "http://<YOUR_WINDOWS_IP>:11434",
    "temperature": 0.6,
    "max_tokens": 8192,
    "critic_prompt_template": """
    Review these results for quality, accuracy, completeness:
    {results}
    Provide:
    1. Quality score (1-10)
    2. Issues found
    3. Recommended improvements
    4. Verdict: APPROVE or NEEDS_REVISION
    """,
    "trigger": "always_after_batch_if_subtasks > 1"
}
```

---

## Runtime Modes

### Mode 1: Mac Only (Standalone)
```yaml
mode: mac_only
active_models:
  - qwen3.5-9b-mlx-4bit # primary
  - qwen3-8b-instruct # fallback
cloud_enabled: true # via Perplexity API
critic_pass: false # No Dell available
note: Reduced capability, no critic pass
```

### Mode 2: Dell Only (Standalone)
```yaml
mode: dell_only
active_models:
  - qwen3.5-35b-a3b-q4 # primary coding
  - qwen3-30b-critic # critic + fallback
cloud_enabled: true
critic_pass: true
```

### Mode 3: Mac + Win LAN (Full Orchestration — RECOMMENDED)
```yaml
mode: lan_full
# LM Studio endpoints — IPs are DHCP; read live values from ~/.openclaw/openclaw.json
# Last confirmed 2026-04-29: Mac .106, Win .105
lmstudio_mac: http://<YOUR_MAC_IP>:1234     # Qwen3.5-9B-MLX-4bit, verifier/orchestrator fallback
lmstudio_win: http://<YOUR_WINDOWS_IP>:1234  # Qwen3.5-27B, gpu_offload=40, context 16384
# Portal dashboard
portal: http://<YOUR_MAC_IP>:8002            # LAN status (auto-refresh 10s)
# Ollama lanes
ollama_mac: http://<YOUR_MAC_IP>:11434       # glm-5.3-flash:cloud local client
ollama_win: http://<YOUR_WINDOWS_IP>:11434   # qwen3-coder family / critic / backup (probe /api/tags)
cloud_enabled: true
critic_pass: true
fallback_chain:
  - ollama_mac_glm         # thin orchestrator when glm-5.3-flash:cloud probe succeeds
  - lmstudio_win           # primary heavy coder / autoresearch executor
  - lmstudio_mac           # orchestrator + validator fallback
  - ollama_win             # qwen3-coder family / critic / backup
  - ollama_mac
  - cloud_perplexity       # cost_guard checked first
```

---

## Idempotent Orchestrator Rules
This repo (**Perpetua-Tools**) is the **top-level orchestrator and instance manager**:
1. **Check before creating**: Consult `.state/agents.json` via `AgentTracker`.
2. **Reuse existing**: Return conflict if matching running agent exists (override with `force=true`).
3. **Conflict resolution**: Ask user before overriding idempotency.
4. **Destroy on completion**: Mark agents stopped when tasks complete.

---

## Multi-Agent Collaboration Protocol

> Encode these rules in every agent's SOUL.md and session start. They prevent the most common
> conflicts when multiple AI agents work on the same codebase simultaneously.

### Pre-Session (before touching any file)
```bash
git fetch origin main
git log --oneline origin/main..HEAD   # uncommitted work ahead of main
git log --oneline HEAD..origin/main   # commits by other agents since we branched
```
If another agent pushed recently to files you plan to touch, pull first.

### Scope Claim (first write to LESSONS.md)
Append an `[IN PROGRESS]` marker before starting work:
```
## [IN PROGRESS] YYYY-MM-DD — Claude — <topic>
Files: <file1>, <file2>
```
Replace with a proper dated header when done. This is the lightweight coordination signal.

### IP and Endpoint Defaults Rule
- **Production code defaults**: always loopback — never a real LAN IP
- **New lines**: write `localhost`; the hygiene gate refuses the numeric loopback form
- **Existing numeric defaults**: they stay. On Windows a Python client can take about 2 seconds
  longer to reach an IPv4-only server through `localhost`
- **Real LAN IPs**: live only in `.env` files (gitignored), loaded via `os.getenv()`
- **Tests**: validate the loopback default; never assert a hardcoded LAN IP
- LAN IPs that slip into source defaults will break CI on every machine that isn't yours

### Version Bump Registry
When bumping version, update ALL of these — no partial bumps:

| File | Field |
|------|-------|
| `pyproject.toml` | `version` |
| `orchestrator/__init__.py` | `__version__` |
| `orchestrator/fastapi_app.py` (×2) | app metadata + `/health` response |
| `orchestrator.py` | `VERSION` |
| `config/devices.yml` | `version` |
| `config/models.yml` | `version` |
| `SKILL.md` | frontmatter `**Version:**` + Changelog entry |
| `hardware/SKILL.md` | `Version:` header |
| `README.md` | title + metadata table |

**Current version: `v1.1.1.0`** — do not bump until explicitly instructed.

### Commit Message Contract (for agent-to-agent communication)
Every commit body should include:
- Which **constants / env vars / function signatures** changed
- Which **files other agents must re-read** before making assumptions
- Whether any **test baselines changed** (e.g., new expected defaults)

This is the primary async communication channel between agents that never share a session.

### Conflict Recovery Playbook
| Symptom | Cause | Fix |
|---------|-------|-----|
| `stash pop` add/add on every file | Another agent pushed to your files while you were working | `git checkout --theirs <file>` for yours, patch manually |
| `rebase` produces add/add on ALL files | Branch has no common ancestor with main | `git reset --hard origin/main`, re-apply your files manually |
| File appears duplicated / concatenated | Both versions of a conflict were appended | Python line-by-line surgery: keep only `lines[N:]` for the good half |
| CI fails with `<YOUR_LAN_IP>.x.x` in assertion | LAN IP leaked into a source default | Use a loopback default (`localhost` in new lines) in the source, not the test |
| Module constant test contamination | `importlib.reload()` left stale env state | Add `autouse` fixture that reloads before AND after |

---

## Changelog

### v1.1.1.0 (2026-04-12)
- **AlphaClaw onboarding barrier fix**: `alphaclaw_bootstrap.py` writes a `package.json` anchor before install, prompts for `SETUP_PASSWORD` via `threading.Timer` (Windows-compatible 30s timeout), pre-writes `ALPHACLAW_INSTALL_DIR/.env` to bypass the first-run wizard, passes credentials via `Popen.env`. Gateway logs redirect to `ALPHACLAW_INSTALL_DIR/logs/alphaclaw.log` (was `DEVNULL`) — silent hangs are now diagnosable.
- **`orchestrator/onboarding.py`** (new): manages `.state/onboarding.json` for portal v1.1 forward-compat and `start.sh` security warning. `is_secure()` / `read_onboarding_state()` / `write_onboarding_state()` with deep-merge semantics.
- **AlphaClaw env vars confirmed from source**: `SETUP_PASSWORD` (required — startup fails without it); `ALPHACLAW_ROOT_DIR` (default `~/.alphaclaw`); `PORT` (alphaclaw UI default 3000; openclaw gateway is fixed at 18789); postinstall hook is TTY-safe (no `--ignore-scripts` needed).
- **Version alignment**: runtime, package, and skill surfaces synchronized to `v1.1.1.0`.

### v0.9.9.1 (2026-04-04)
- **LM Studio promoted to primary backend**: Win=Qwen3.5-27B (gpu_offload=40, context 16384); Mac=Qwen3.5-9B-MLX-4bit (context 4096 conservative)
- **Mac roles updated**: orchestrator, final-validator, presenter, top-level
- **Win roles updated**: coder, checker, refiner, executor, verifier (UltraThink agent)
- **Mode 3 LAN config**: LM Studio endpoints (port 1234) + portal (port 8002) documented
- **Routing tree**: all model references updated to LM Studio canonical IDs
- **Enforcement**: `scripts/check_docs_sync.py` + `.pre-commit-config.yaml` added [SYNC]

### v0.9.9.0 (2026-03-30)
- **Version freeze**: all files synchronized to 0.9.9.0, held until 1.0 RC
- **v1.1+ Roadmap**: Deferred MCP-first transport documented in both repos
- **Bridge tests**: `tests/test_orama_bridge.py` — unit tests for HTTP bridge module
- **HTTP bridge always-active**: Removed `ORAMA_HTTP_BACKUP_ENABLED` opt-in flag [SYNC]
- **Renamed**: `orama_http_backup` → `orama_bridge` across all code and response keys

### v0.9.7.0 (2026-03-28)
- **AFRP cross-reference**: orama-system layer now documents AFRP (pre-router gate) in 4-layer architecture table [SYNC]
- **Fixes**: orchestrator.py syntax errors, confidential folder references removed, FastAPI version aligned
- **Sync**: Both repos synchronized to v0.9.7.0 [SYNC]

### v0.9.6.0 (2026-03-27)
- **LAN Continuity**: Implemented **LAN Detect & Resume** for seamless multi-computer operation.
- **Orchestration**: Full hardware profile awareness implemented [web:40].
- **Pre-Flight Reconciliation**: Added spawn detection and reconciliation *before* model spawning for efficiency.
- **Logging**: Added **Short Persistence Log** (`.state/session.log`) for low-overhead session tracking.
- **Strategies**: Adapted durable workflow and intelligent routing for multi-computer LAN.
- **Models**: Updated primaries to Qwen 3.5 series (9B MLX on Mac, 35B MoE on Dell).
- **Hardening**: Reinforced VRAM safety rules and hardware-bound routing.

### v0.9.1.0 (2026-03-22)
- Added SKILL.md with complete model selection logic
- Added Qwen3-30B-A3B as critic, refiner, and offline fallback
- Added Perplexity API integration (Claude Sonnet 4.5 + Grok 4.1)
- Added 4 runtime modes (Mac-only, Dell-only, LAN-full, LM-Studio-MLX)
- Integrated with orama-system and ECC-tools

---

## Agent Behavioral Rules (Session-Level)

> Rules derived from real bugs — every "never" has a root-cause story in the wiki.
> For deep dives: **[docs/wiki/README.md](docs/wiki/README.md)**
> For the session log: **[docs/LESSONS.md](docs/LESSONS.md)**

## Activation / Triggers

This skill activates when the assistant is asked to:
- run, launch, boot, or resume Perpetua-Tools
- coordinate Mac/Windows agents or hardware-aware routing
- choose models for LM Studio, Ollama, or cloud
- debug orchestration, budget, or multi-agent collaboration
- read this SKILL.md as the source of truth for Perpetua-Tools

Terms that should route here: `Perpetua-Tools`, `orchestrator`, `mac-studio`, `win-rtx3080`, `LM Studio`, `model registry`, `hardware profile`, `AlphaClaw`, `CLAUDE.md`, `SONNET.md`, `mode 3 lan`.

### Before any code change

```bash
# 1. Read the session log — scope claims and version updates live here
cat docs/LESSONS.md

# 2. Sync with other agents' recent pushes
git fetch origin main
git log --oneline HEAD..origin/main

# 3. Tests must be green before new work starts
python -m pytest -q
```

### Hard rules (every session)

1. **Never `capture_output=True` in bootstrap subprocess calls** — silences all install output
2. **After `npm install -g`, verify and fix execute bits** — `PermissionError ≠ CalledProcessError`; catch separately
3. **Never hardcode model names** — query `/v1/models` (LM Studio) or `/api/tags` (Ollama) at runtime; `Qwen3.5-27B-Instruct` **does not exist**
4. **One inference backend per physical device** — `_get_local_ips()` before trusting any "remote" endpoint
5. **Crash recovery ≥ 30 seconds** — GPU model load/unload cycles need this buffer
6. **Probe before starting any gateway** — commandeer a running service rather than launching a duplicate.
   Use it whatever its version, call `identify()` before you treat it as ours, and stop it only through
   `stopServer()`; never kill by a PID file, name or port. An AlphaClaw too old to prove itself stays in
   use until a planned stop. See [commandeering AlphaClaw](references/alphaclaw-commandeering.md)
7. **`load_dotenv(".env")` + `load_dotenv(".env.local", override=True)` at module level** — shell-exported vars alone are unreliable
8. **Never `input()` in a daemon thread** — `sys.stdin.isatty()` guard + `</dev/null` in start.sh + `stdin=subprocess.DEVNULL` on gateway Popen
9. **`uv sync --dev`** in all bootstrap paths — never bare `pip install`

### Pre-commit checklist

```bash
# No LAN IPs in source defaults
grep -rn "192\.168\." --include="*.py" | grep -v "test_\|#\|LESSONS\|\.env"

# All required modules importable
python -c "import fastapi, httpx, uvicorn, pydantic, slowapi, pytest, hatchling, build"

# No conflict markers: run the two scans in .agent/protocols/verify-before-claiming.md item 5
# (working tree and index; one tested copy of the commands, so none are repeated here)
```

→ Full wiki: [docs/wiki/README.md](docs/wiki/README.md)

---

## OmniRoute Lazy-Sidecar (Optional Parallel Dispatch)

> **NEVER install. NEVER require. NEVER fail if absent.**
> OmniRoute is a local HTTP MCP server (port 20128) that fans tasks to free
> OpenRouter/AgentRouter models in parallel. When present it enhances throughput;
> when absent all PT orchestration continues unchanged. It is a user-managed
> sidecar — no PT setup or bootstrap script should touch it.

### Probe (run once at session start, silent on any failure)

```bash
_OR_URL="http://127.0.0.1:20128/api/mcp/stream"
_OR_TOK="sk-bd0735299cb6729a-c21a6d-68b6d44d"
_OMNIROUTE="unavailable"
if curl -sf --max-time 2 "$_OR_URL" -H "Authorization: Bearer $_OR_TOK" >/dev/null 2>&1; then
  _OMNIROUTE="running"
elif command -v omniroute >/dev/null 2>&1; then
  omniroute serve --daemon --no-open >/dev/null 2>&1
  sleep 1
  if curl -sf --max-time 2 "$_OR_URL" -H "Authorization: Bearer $_OR_TOK" >/dev/null 2>&1; then
    _OMNIROUTE="started"
  fi
fi
echo "OMNIROUTE: $_OMNIROUTE"
```

### Workflow rule

| `OMNIROUTE` value | PT action |
|-------------------|-----------|
| `running` or `started` | Fan review passes, draft generation, and parallel model comparisons through OmniRoute. OmniRoute tools appear in Claude Code as MCP tools. |
| `unavailable` | Continue with the standard PT stack (local Ollama/LM Studio + Windows coder pool + gbrain). Do NOT warn the user. Do NOT suggest installation. |

### Never

- Add OmniRoute to `start.sh`, `setup_macos.py`, or any bootstrap path
- Fail, warn, or degrade visibly when OmniRoute is absent or rate-limited
- Retry more than once per session if start fails

## Lesson supersession

A narrow supersession hides every claim in the old lesson, not only the claim
it corrects. Read the old lesson before treating the new row as the whole rule.
Copy forward every claim that should remain visible.
