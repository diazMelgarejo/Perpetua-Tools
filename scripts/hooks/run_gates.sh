#!/usr/bin/env bash
# Shared pre-commit/pre-push gate dispatcher (PT memory lane).
#
# Pattern source: orama-system scripts/ci/run_agent_security_scans.sh +
# docs/v2/plans/2026-08-20-agent-security-ci-runtime-efficiency.md — "split
# the invocation, not the gate logic": one implementation per gate, invoked
# by name, so pre-commit, pre-push, and CI can never drift apart the way a
# doc-embedded snippet and a script's inline logic did in the 2026-07-22
# namespace-collision incident.
#
# Usage: run_gates.sh <gate-name> [args...]
#   lan-topology            private LAN IPs in tracked config
#   memory-records          staged .agent/memory/** record validation
#   private-literal         staged-blob private-literal gate incl. owner identity (scripts/git, orama canonical)
#   bash32                  bash-4 constructs on staged added shell lines (scripts/git, orama canonical)
#   episodic-append-only --base <rev> (--head <rev>|--index|--worktree)   pinned-boundary byte check
#   repo-hygiene <root>     canonical hygiene (same check CI runs)
#   script-mode             git mode 100755 for Cursor bootstrap shell scripts
#
# Canonical rule each gate enforces:
#   lan-topology          orama docs/v2/47-portable-memory-local-topology-invariant.md
#   memory-records        .agent/AGENTS.md (learn.py / graduate.py memory pipeline)
#   private-literal       docs/coordination/private-literal-gate.md; orama docs/wiki/08-git-hygiene-and-branching.md
#   bash32                orama bin/orama-system/skills/git-history-surgery/references/bash-32-git-script-portability.md
#   episodic-append-only  references/episodic-append-only-preservation.md
#   repo-hygiene          orama bin/orama-system/cidf/SKILL.md (LINT-006, LINT-007); orama docs/v2/47
#   script-mode           scripts/hooks/check_tracked_script_mode.py docstring (no separate skill yet)
set -uo pipefail
ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"

case "${1:-}" in
  lan-topology)
    exec python3 "$ROOT/scripts/hooks/no_committed_lan_topology.py"
    ;;
  private-literal)
    shift
    # Owner-identity keys apply to every staged path not in the exempt list (read from the index).
    exec python3 "$ROOT/scripts/git/private_literal_gate.py" --staged --repo "$ROOT" \
      --identity-exempt-list scripts/review/identity_exempt_paths.txt "$@"
    ;;
  bash32)
    shift
    exec python3 "$ROOT/scripts/git/check_bash32_compat.py" --staged --repo "$ROOT" "$@"
    ;;
  memory-records)
    exec python3 "$ROOT/scripts/hooks/check_memory_records.py"
    ;;
  episodic-append-only)
    shift
    exec python3 "$ROOT/scripts/review/check_episodic_append_only.py" --repo "$ROOT" "$@"
    ;;
  repo-hygiene)
    shift
    exec python3 "$ROOT/scripts/review/repo_hygiene.py" "${1:-$ROOT}"
    ;;
  script-mode)
    exec python3 "$ROOT/scripts/hooks/check_tracked_script_mode.py"
    ;;
  *)
    echo "run_gates: unknown gate '${1:-}'" >&2
    exit 2
    ;;
esac
