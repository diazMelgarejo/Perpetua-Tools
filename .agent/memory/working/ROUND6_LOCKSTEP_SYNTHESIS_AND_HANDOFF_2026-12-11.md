# Round 6 lockstep synthesis and handoff (2026-12-11)

Pair: orama-system #540 (canonical) and Perpetua-Tools #535 (consumer). Merge approval stays with
the operator. Exclusive ownership of the worktree and its merge state during commit-clean is an
operator precondition the helper does not enforce.

## How the three inputs were combined

| Input | Kept | Changed, and why |
| --- | --- | --- |
| Round-6 finding list | Complete inventory: 10 orama inline roots, 35 orama body items, 2 PT inline roots and 25 PT body items | Nothing dropped; each row closed with a disposition |
| v7 subagent plan | Disjoint file ownership; append-only memory corrections; canonical first, then sync | Sonnet 5.5 medium instead of a fixed Gemini fleet (operator choice); verify the pair before pushing either repo |
| Closure plan | Reconcile against commits pushed after the review; one config interpretation; file-backed merge comparison; false-green tests are defects | Applied as written; packages grouped by behaviour (commit transaction, markdown, shared guards, orama-only, hygiene paths) |

## orama-system r6 commits (on edbe70bc)

Each behaviour commit's new tests were copied onto the base and failed there before integration.

| Commit | Change | Red on base |
| --- | --- | --- |
| `f2d873750` | Lexer: case selector before `in`, ANSI-C decoding, quoted continuation; gate discovery errors | 48 |
| `04a40bdff` | Hook: `env -S` interpreter, top-level `return`; ripgrep and old-awk provenance tests | 18 |
| `9f5886ff1` | Hygiene: complete decoded Git paths before exemptions and redaction | 19 |
| `0ee9a1efd` | Content-free bad-`OPENCLAW_ROOT` errors in gate, hygiene and audit engine | 12 |
| `5a8392bbc`, `3d66cafb4` | Hygiene test split under 499 lines; exemption lists carried to the split modules | refactor |
| `1a043130e` | File-backed merge-state comparison; harness that cannot pass falsely | 11 (merge-state suite) |
| `ac9a49d52` | Manifest entry for the split bash32 lexer tests | n/a |
| `4adb438a3` | Markdown gate: one config interpretation, noProgress via recorder evidence | 141 |
| `69c9d10c5` | Markdown gate Python moved to canonical modules; tests split under 499 | refactor |

Orama suite on 69c9d10c5: 6032 passed; 4 failures identical on the base (IPv6 loopback x2,
markdown gate tests needing node_modules x2). commit-clean harness: all checks passed.

## Perpetua-Tools r6 commits (on 2ac5682a)

Memory corrections (accepted supersessions e331dc20d90a, ca8c848f3d76, a96d41511eda; three inert
provisional rows from a first attempt remain), the hygiene path-contract mirror (29 red on base),
the hygiene test split with exemption lists carried over, the canonical sync from 69c9d10c5
(20 files byte-identical, parity PASS) and six provisional lessons from this round.

## Residuals

- `scripts/git/commit-clean.sh` is 588 lines and PT's `scripts/review/repo_hygiene_core.py` is
  1436 lines; both predate this round's size target and are left for an operator decision.
- `config/vendored/openclaw-defaults/openclaw-defaults.json` and one reference doc still name an
  older OpenAI model id; vendored settings change only through their vendoring process.
- No native Bash 3.2 or the old mawk build was available; both are covered statically or emulated.

## Lessons

`lesson_8614f92313f6`, `lesson_41ea0e2146f4`, `lesson_ad58e49b6acf`, `lesson_f9e27f1e9e9e`,
`lesson_63d442a9497f`, `lesson_cd7b179184d8` (provisional).

## Pre-push base failures and autodream

- The four orama failures that predated this round were environmental. Installing the pinned
  `markdownlint-cli2@0.17.2` (CI already does: `npm install --no-save --no-package-lock
  --ignore-scripts markdownlint-cli2@0.17.2`) clears the two Markdown gate tests. The two IPv6
  loopback cases now skip, with the reason, only on hosts that cannot create AF_INET6 sockets,
  in both repos.
- Autodream ran in a disposable clone. Its one staged candidate was a file-write log line, not a
  lesson. Its episodic decay rewrite is not committed, because the append-only gate forbids it.
