# Virtual versioning for oramasys (pointer)

Canonical design, merged in
[orama-system PR #417](https://github.com/diazMelgarejo/orama-system/blob/c1a0b2b036890b916de3f7538a8691427bb7b5c2/docs/v2/references/m1-virtual-versioning-generations-design-2026-10-18.md):
`m1-virtual-versioning-generations-design-2026-10-18.md`. Decisions and designs live there; this
file only points and summarizes.

Summary: rollback as a move between immutable generations, modelled on browser compatibility
modes, not a repository revert or a package downgrade.

- A generation is an immutable folder of pins, manifest, coverage, registry reference, approval,
  evidence digests, receipt and a sunset rule. One canonical inventory with content digests; a
  later change creates a new generation.
- One reviewed `ACTIVE` pointer names the live generation. Undeclared production, CI and
  installer consumers refuse; they never silently follow `ACTIVE`.
- Retirement is forbidden while a generation is active or declared. A rollback is a reviewed
  pointer-transition receipt, not a generation state.
- Pins decide only what a fresh install gets. Every claim states its fidelity: `declared`,
  `verified-installed` or `reproduced`.
- Where pins live decides how real the rollback is: Option A (pointer as a check) or Option B
  (install-time constraints file). Option A comes first; Option B is a separate G2b path.
- Initial decision: G0 approved by the operator on 2026-10-18; it authorized G1, the data-only
  migration of gen-1 and gen-2 evidence into generation folders.

## Current implementation status (2026-12-14)

- G1 landed through [oramasys #59](https://github.com/oramasys/oramasys/pull/59). The immutable
  [generation records](https://github.com/oramasys/oramasys/tree/adda387e2e7503901a58f0834af5b3ef875a0fce/requirements/generations)
  preserve both installed-set evidence inventories.
- [oramasys #60](https://github.com/oramasys/oramasys/pull/60) landed the Option A pointer check
  and append-only transition receipts in the same merge. The
  [active pointer](https://github.com/oramasys/oramasys/blob/adda387e2e7503901a58f0834af5b3ef875a0fce/requirements/ACTIVE-GENERATION.json)
  names `m1-gen2`. The production dependency remains pinned in `pyproject.toml`.
- Option B requires a separate install-time decision. A pointer check, an accepted hosted-Ubuntu
  evidence set, and a production-serving decision are distinct records.
