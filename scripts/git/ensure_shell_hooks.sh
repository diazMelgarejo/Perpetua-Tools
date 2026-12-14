#!/usr/bin/env bash
# ensure_shell_hooks.sh — install the shell-hygiene Claude Code hooks in enforce mode, idempotently.
# Canonical rule: bin/orama-system/skills/shell-hygiene/SKILL.md ("Enforced by hooks").
#
# Usage: scripts/git/ensure_shell_hooks.sh [repo-root]
#
# Called by install-local-hooks.sh, the per-clone first-use step, so every machine that sets up
# orama-system or a repo that syncs its guard scripts gets the same hooks, blocking (`deny`) rules
# enforced. Finds orama-system's installer in this order: the repo itself, $ORAMA_SYSTEM_PATH, then
# an orama-system checkout beside the repo or one level up. Re-running changes nothing once in sync.
#
# Skips (exit 0) in CI (GITHUB_ACTIONS or CI set) and when OPENCLAW_SKIP_SHELL_HOOKS=1, so runners
# and opted-out machines keep their user configuration untouched. Never fails the caller: a missing
# installer or an installer problem is reported on stderr with the command to run.
# This file is orama-system canonical and byte-identical downstream (guard-sync-manifest.sh).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="${1:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
rel="bin/orama-system/scripts/install-shell-hooks.sh"
run_hint="bash <orama-system>/$rel --apply --mode enforce"

if [[ -n "${GITHUB_ACTIONS:-}" || -n "${CI:-}" ]]; then
  echo "ensure_shell_hooks: CI detected; skip user-level shell hooks"
  exit 0
fi
if [[ "${OPENCLAW_SKIP_SHELL_HOOKS:-0}" == "1" ]]; then
  echo "ensure_shell_hooks: OPENCLAW_SKIP_SHELL_HOOKS=1; skip"
  exit 0
fi

installer=""
if [[ -f "$repo_root/$rel" ]]; then
  installer="$repo_root/$rel"
elif [[ -n "${ORAMA_SYSTEM_PATH:-}" && -f "${ORAMA_SYSTEM_PATH}/$rel" ]]; then
  installer="${ORAMA_SYSTEM_PATH}/$rel"
elif [[ -f "$SCRIPT_DIR/resolve_sibling_git_repo.sh" ]]; then
  # shellcheck source=resolve_sibling_git_repo.sh
  source "$SCRIPT_DIR/resolve_sibling_git_repo.sh"
  parent="$(dirname "$repo_root")"
  for search_root in "$parent" "$(dirname "$parent")"; do
    if found="$(resolve_sibling_repo_root "orama-system" "$rel" "$search_root" 2 2>/dev/null)" \
      && [[ -n "$found" && -f "$found/$rel" ]]; then
      installer="$found/$rel"
      break
    fi
  done
fi

if [[ -z "$installer" ]]; then
  echo "ensure_shell_hooks: orama-system installer not found; to enforce the shell hooks run:" >&2
  echo "  $run_hint   (or set ORAMA_SYSTEM_PATH)" >&2
  exit 0
fi

if bash "$installer" --apply --mode enforce; then
  exit 0
fi
echo "ensure_shell_hooks: install-shell-hooks.sh reported a problem (non-fatal); rerun:" >&2
echo "  bash \"$installer\" --apply --mode enforce" >&2
exit 0
