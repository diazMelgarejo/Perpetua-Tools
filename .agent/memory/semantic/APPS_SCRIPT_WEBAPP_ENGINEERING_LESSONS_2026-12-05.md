# Apps Script web app engineering lessons

Date: 2026-12-05 (UTC)

General practices from local review of a form-backed web app. They contain no project data. Local
test results do not prove behaviour on the live platform.

## Before any remote write

- Confirm the actual document and script identities, and how they relate. A staging folder name or
  an editable page does not show that the remote target is a sandbox.
- Keep a dated, verified backup before replacing remote project files. Compare the staged target
  with the bound script immediately before pushing, and inspect the result afterwards.
- Treat each of these as a separate claim needing its own evidence: document access, script read
  access, API write permission, an existing deployment, and live behaviour.
- A push needs both a fresh consent and the account-level script API setting. A successful pull
  does not prove write permission.
- Require an explicit success response before recording a push.

## Web app behaviour

- Do not assume an active bound document on a web request. Open the target by stored ID, and test
  the configuration and submit paths with no active document.
- Command-line authorization and runtime authorization are separate consent steps.
- A cloned document and script can open while site configuration is still missing. Run the
  configuration in the clone, then check that the page loads its lists and default fields.
- Test identity and authorization in the real execution mode, including a non-owner account.
- Model a paired change as one event: validate both sides against current history, write both rows
  together, and do not let row-by-row corrections split the pair.

## Testing

- Compare both language implementations, and exercise the public form adapter as well as the bare
  rules.
- Use synthetic records for live checks.

## Credentials and records

- Keep OAuth credentials short-lived and out of shared memory.
- Keep private project identifiers, personal addresses and real device identifiers out of portable
  records.
