#!/usr/bin/env bash
# Install mandatory repo-local git hooks (non-negotiable for all commits in this repo).
# Usage: install-local-hooks.sh [--operator-machine] [repo]
#   --operator-machine  opt in to the fail-closed private-literal gate (global git config)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

operator_machine=0
positional=()
for arg in "$@"; do
  case "$arg" in
    --operator-machine) operator_machine=1 ;;
    *) positional+=("$arg") ;;
  esac
done
set -- "${positional[@]+"${positional[@]}"}"

if [[ -n "${1:-}" ]]; then
  if ! REPO_ROOT="$(git -C "$1" rev-parse --show-toplevel 2>/dev/null)"; then
    echo "ERROR: not a git repository: $1" >&2
    exit 1
  fi
fi

cd "$REPO_ROOT"

hooks_dir="$REPO_ROOT/.githooks"
mkdir -p "$hooks_dir" "$REPO_ROOT/scripts/git/hooks"

for hook in pre-commit commit-msg pre-push; do
  src="$hooks_dir/$hook"
  if [[ ! -f "$src" ]]; then
    echo "ERROR: missing $src (expected tracked hook in .githooks/)" >&2
    exit 1
  fi
  chmod +x "$src"
done

chmod +x "$REPO_ROOT/scripts/git/check_identity.sh" 2>/dev/null || true
chmod +x "$REPO_ROOT/scripts/git/check_commit_message.sh" 2>/dev/null || true
chmod +x "$REPO_ROOT/scripts/git/check_tdd_commit.sh" 2>/dev/null || true
chmod +x "$REPO_ROOT/scripts/git/check_no_pending_merge.sh" 2>/dev/null || true
chmod +x "$REPO_ROOT/scripts/git/check_file_deletion_guard.sh" 2>/dev/null || true
chmod +x "$REPO_ROOT/scripts/git/ensure_hooks_installed.sh" 2>/dev/null || true
chmod +x "$REPO_ROOT/scripts/git/verify-git-guards.sh" 2>/dev/null || true
chmod +x "$REPO_ROOT/scripts/git/hooks/commit-msg.strip-coauthor" 2>/dev/null || true

# Disable Cursor cloud co-author injection; keep core.hooksPath on .githooks.
if [[ -x "$SCRIPT_DIR/disable-cursor-commit-attribution.sh" ]]; then
  bash "$SCRIPT_DIR/disable-cursor-commit-attribution.sh" "$REPO_ROOT"
fi

git config --local core.hooksPath .githooks

if ! bash "$REPO_ROOT/scripts/git/ensure_hooks_installed.sh"; then
  echo "ERROR: hook installation verification failed" >&2
  exit 1
fi

# Claude Code shell-hygiene hooks (user-level, enforce mode). Idempotent; skips in CI; never fatal.
if [[ -f "$SCRIPT_DIR/ensure_shell_hooks.sh" ]]; then
  bash "$SCRIPT_DIR/ensure_shell_hooks.sh" "$REPO_ROOT" || true
fi

if [[ "$operator_machine" -eq 1 ]]; then
  # Opt-in only (never the default: cloud agents run this script). Marks this machine so
  # scripts/git/private_literal_gate.py fails closed when the local registry is absent.
  git config --global openclaw.privateLiteralsRequired true
  echo "OK: --operator-machine: set global git config openclaw.privateLiteralsRequired=true"
  echo "    commits now fail unless the local private-literal registry is provisioned"
fi

echo "OK: mandatory hooks active — core.hooksPath=$(git config --local --get core.hooksPath)"
echo "Approved authors: cyre <Lawrence@cyre.me|diazMelgarejo@gmail.com>, Codex <codex@openai.com>"
echo "Hooks: pre-commit (identity), commit-msg (strip + policy), pre-push (block banned trailers on push)"
echo "Verify: bash scripts/git/verify-git-guards.sh"
