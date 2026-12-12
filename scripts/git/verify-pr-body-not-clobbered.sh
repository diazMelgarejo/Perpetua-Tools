#!/usr/bin/env bash
# verify-pr-body-not-clobbered.sh — Layer 6: fail if open PR bodies lack ## Summary.
#
# Detects the common clobber pattern: agent replaced entire PR body with only a
# remediation delta, erasing the original Summary and CodeRabbit tail.
#
# Usage:
#   verify-pr-body-not-clobbered.sh [owner/repo] [pr-number]
#   verify-pr-body-not-clobbered.sh                    # all open PRs in current repo
#   verify-pr-body-not-clobbered.sh owner/repo         # all open PRs in repo
#   verify-pr-body-not-clobbered.sh owner/repo 314     # single PR
#
# Exit codes:
#   0 — all checked PRs contain ## Summary (or the listing succeeded and was empty)
#   1 — one or more PR bodies missing ## Summary
#   2 — usage / gh unavailable
#   3 — listing open PRs, or fetching a PR body/title, failed (API/auth error): a failed
#       fetch is never reported as an empty body or as "no open PRs"
#   4 — a PR number argument or the listing output is not a PR number
set -euo pipefail

if ! command -v gh >/dev/null 2>&1; then
  echo "skip: gh not available" >&2
  exit 0
fi

repo="${1:-}"
pr_number="${2:-}"

if [[ -z "$repo" ]]; then
  if ! repo="$(gh repo view --json nameWithOwner -q .nameWithOwner 2>/dev/null)"; then
    echo "error: cannot resolve repo; pass owner/repo" >&2
    exit 2
  fi
fi

# check_pr returns 0 (Summary present), 1 (body lacks Summary or is empty) or 3 (the fetch
# failed: an API failure is distinct from a successful empty body).
check_pr() {
  local num="$1"
  local body title
  if ! body="$(gh pr view "$num" --repo "$repo" --json body -q .body 2>"$fetch_err")"; then
    echo "error: could not fetch body of PR #${num} in ${repo}: $(cat "$fetch_err")" >&2
    return 3
  fi
  if ! title="$(gh pr view "$num" --repo "$repo" --json title -q .title 2>"$fetch_err")"; then
    echo "error: could not fetch title of PR #${num} in ${repo}: $(cat "$fetch_err")" >&2
    return 3
  fi

  if [[ -z "$body" ]]; then
    echo "FAIL PR #${num}: empty body (${title})"
    return 1
  fi

  if grep -qE '^##[[:space:]]+Summary' <<<"$body"; then
    echo "OK  PR #${num}: ## Summary present"
    return 0
  fi

  # Alternate acceptable headers agents sometimes use
  if grep -qE '^#[[:space:]]+Summary' <<<"$body"; then
    echo "OK  PR #${num}: # Summary present"
    return 0
  fi

  echo "FAIL PR #${num}: missing ## Summary — likely delta-only body clobber (${title})"
  echo "      Recovery: .git/pr-body-backups/ + append-pr-body.sh (see lesson_6fff093ccb00)" >&2
  return 1
}

rc=0
api_failed=0
fetch_err="$(mktemp)"
list_err="$(mktemp)"
trap 'rm -f "$fetch_err" "$list_err"' EXIT

# Record one check_pr outcome: 3 (API failure) outranks 1 (missing Summary) in the exit code.
run_check() {
  local status=0
  check_pr "$1" || status=$?
  case "$status" in
    0) ;;
    3) api_failed=1 ;;
    *) rc=1 ;;
  esac
}

if [[ -n "$pr_number" ]]; then
  if [[ ! "$pr_number" =~ ^[0-9]+$ ]]; then
    echo "error: PR number is not numeric: ${pr_number}" >&2
    exit 4
  fi
  run_check "$pr_number"
else
  # Listing is fail-closed: a failed call is an error, only a successful empty list is "no PRs".
  if ! listing="$(gh pr list --repo "$repo" --state open --json number -q '.[].number' 2>"$list_err")"; then
    echo "error: could not list open PRs in ${repo}: $(cat "$list_err")" >&2
    exit 3
  fi
  # while-read, not mapfile: macOS /bin/bash is 3.2 (no mapfile; empty arrays trip set -u).
  open_prs=()
  while IFS= read -r num; do
    [[ -n "$num" ]] || continue
    if [[ ! "$num" =~ ^[0-9]+$ ]]; then
      echo "error: unparseable open-PR listing for ${repo}: ${num}" >&2
      exit 4
    fi
    open_prs+=("$num")
  done <<<"$listing"
  if [[ ${#open_prs[@]} -eq 0 ]]; then
    echo "OK  no open PRs in ${repo}"
    exit 0
  fi
  for num in "${open_prs[@]}"; do
    run_check "$num"
  done
fi

if [[ "$api_failed" -eq 1 ]]; then
  exit 3
fi
exit "$rc"
