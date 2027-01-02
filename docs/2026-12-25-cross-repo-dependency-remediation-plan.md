# Cross-repo dependency remediation plan

**Date:** 2026-12-25
**Status:** plan only. No dependency has been changed yet.
**Supersedes for current state:** [the 2026-06-17 triage](2026-06-17-dependabot-vulnerability-triage.md),
which stays as the record of that round.

## How this was checked

- GitHub Dependabot alerts, where they are enabled.
- OSV.dev, queried with the exact versions in each lockfile. This also covers the repositories
  where alerts are off.
- For pnpm, only the `packages:` section counts. Reading the overrides as packages gives false hits.
- "Fix" is the smallest version that clears every advisory OSV lists for the installed version.
- Not covered: GitHub Actions, vendored submodules, and requirements without exact pins.
- "Vulnerable" means the installed version is affected. Nobody has checked yet whether our code
  reaches the affected function.

Repositories that are not public are tracked in the operator's local plan, not here.

## State per repository

| Repository | Alerts on | Vulnerable packages (OSV) | Worst |
| --- | --- | --- | --- |
| Perpetua-Tools | yes, 4 open | `vite`, `hono` | critical, dev only |
| orama-system | yes, 1 open | 5 in `web/`; GitHub auto-dismissed 3 | critical, dev only |
| oramasys/oramasys | no | 11 in the frozen oracle environment | critical, tests only |
| oramasys/agate | no | `fast-uri` in the TypeScript binding | moderate |
| oramasys/Claude-Desktop-LLM (fork) | no | 11 | critical |
| AlphaClaw (fork), `main` | yes, 394 open | not rescanned | critical |
| AlphaClaw (fork), `clean/macos-26` | not the default branch | 31 | critical |
| periscope (fork) | yes, 58 open | frontend 14, desktop 27, Go 3 | critical |
| Skill_Seekers (fork) | yes, 89 open | 11 packages in GitHub's alerts | critical |
| gbrain (fork) | yes, 6 open | 16 in the root lock, 8 in `admin/` | critical |
| gstack (fork) | no | 21 | critical |
| ECC (fork) | no | npm 14, yarn 17, opencode 2, Rust 14 | critical |
| agentic-stack (fork) | no | 15, all in `docs/demo` | critical |
| Claude-Desktop-LLM (fork) | no | the same 9 in each of 3 lockfiles | critical |
| agent-scripts (fork) | no | `zod` | high |

`uv.lock` in Perpetua-Tools (106 packages) and orama-system (49 packages) is clean.

`oramasys/phylax`, `perpetua-core`, `telos`, `anamnesis` and `oramasys` have no Python lockfile, so
an exact check of what they install is not possible today.

## Fixes that repeat across repositories

| Package | Fix | Note |
| --- | --- | --- |
| `cross-spawn` 7.0.6 | 7.1.1 | Command injection on Windows, so it matters on the Windows host |
| `proxy-addr` 2.0.7 | 2.0.8 | IP spoofing through a trusted-proxy subnet |
| `@modelcontextprotocol/sdk` | 1.32.0 | Update it first; it pulls in many of the others |
| `fast-uri` 3.x | 3.1.9 | Same major version |
| `hono` 4.x | 4.13.26 | Same major version |
| `body-parser` 2.x | 2.4.0 | Same major version |
| `ws` 8.x | 8.23.0 | Same major version |
| `undici` 7.x / 8.x | 7.30.1 / 8.12.2 | Stay on the installed major version |
| `source-map-js` | 1.2.2 | Development only |
| `zod` 3.x | 4.6.6 | Major upgrade; needs code changes and tests |
| `tar` 7.x | 8.0.2 | Major upgrade; check the callers |

## Order of work

### Wave 1: our own repositories, small changes

1. **orama-system:** use the open Dependabot PR 547 (`vite` 6.4.6, CI green).
2. **Perpetua-Tools `packages/local-agents`:** Dependabot PR 543 raises `vite` to 8.4.4. Its only
   failed check is the PR-body guard. Fixing that guard is deferred until the open stack merges.
3. **Perpetua-Tools `hono`:** raise to 4.13.26 in `packages/local-agents` and in both lockfiles of
   `packages/alphaclaw-mcp`. No PR covers this yet.
4. **orama-system `web/`:** `ws` 8.23.0, `postcss-selector-parser` 6.1.6 and `semver` 6.3.2.
   `parse5` needs 8.1.1, a major upgrade, so update its parent package instead of forcing it.
5. **oramasys/agate:** `fast-uri` 3.1.9 in `bindings/typescript`.

### Wave 2: AlphaClaw and periscope

1. **AlphaClaw:** work only on `clean/macos-26`. It has 31 affected packages, while GitHub reports
   394 alerts for `main`. Fix `cross-spawn`, `proxy-addr` and `vite` (8.1.7) first.
2. **periscope, ready now:** Dependabot PRs 84 (`handlebars`, `source-map-js`), 85 (`rustls`) and
   86 (`klauspost/compress`) are mergeable with green CI.
3. **periscope, new work:** `vite-plus` 1.5.1 together with its `vite` alias, `dompurify` 3.5.0,
   `undici` 7.30.1, `es-toolkit` 1.53.1, `golang.org/x/net` 0.64.0 and Rust `zip` 9.0.5. The `zip`
   step goes up from 4.6.1, so test the desktop build.
4. **periscope, no fix exists:** `openapi-typescript-codegen` has no fixed release. Until it is
   replaced, run it only on API descriptions we wrote ourselves.

### Wave 3: the oramasys oracle environment

`requirements/compatibility-oracles-py312.txt` is a frozen test environment and is never shipped.
Changing it can change what the compatibility tests prove.

1. Start after the open stack (112, 110, 108, 111) has merged.
2. Raise `certifi` to 2026.10.18, `Authlib` to 1.9.1 and `joserfc` to 1.7.6 first.
3. Treat `langgraph`, `langgraph-checkpoint`, `langgraph-sdk`, `langchain-core`, `pydantic-ai-slim`,
   `starlette` and `opentelemetry-api` as one refresh. Record new oracle results next to the old.
4. `orjson` 3.13.0 is affected and has no fixed release. Check again before the refresh.

### Wave 4: other forks

1. Take the original project's fix first. Patch the fork only if there is none.
2. **Skill_Seekers:** Dependabot PR 2 is not enough. It stops at `mcp` 1.28.1 and `pillow` 12.3.0;
   the alerts need 1.30.0 and 13.0.0. It also lacks `certifi`, `anyio` and `urllib3`.
3. **gbrain, gstack, both Claude-Desktop-LLM forks, ECC:** start with the shared table above.
4. **agentic-stack `docs/demo`:** `remotion` 4.0.410 and `cross-spawn` 7.1.1 first.
5. `extract-zip` 2.0.1 (gstack, agentic-stack) has no fixed release. Remove or replace it.
6. Archive or stop installing a fork that nobody uses, instead of patching it.

## Rules for every change

1. One PR per repository and wave. Keep it a draft, commit in logical batches, and push once.
2. Change the parent package before adding an override. Give each override its advisory id.
3. Regenerate the lockfile with the repository's own package manager. Do not edit it by hand.
4. Run the full test suite, then repeat the OSV check on the new lockfile.
5. A major upgrade gets its own commit and a note on what changed for our code.
6. The operator merges.

## Decisions for the operator

- [ ] Approve package downloads for Wave 1, so that the lockfiles can be regenerated.
- [ ] Merge orama-system 547 and periscope 84, 85 and 86.
- [ ] Make `clean/macos-26` the default branch of AlphaClaw, so that its alerts describe the
      branch in use.
- [ ] Turn on Dependabot alerts for the oramasys repositories and the forks that stay in use.
- [ ] Say which forks are still used.

## Done when

- [ ] Every repository in use shows no critical or high finding that has a fix.
- [ ] Every finding without a fix has a written reason and a date for the next check.
- [ ] Alerts are on for every repository in use.
