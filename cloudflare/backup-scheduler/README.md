# Independent backup fallback scheduler

This Cloudflare Worker is a **secondary trigger only**. The existing GitHub Actions
backup workflow remains the canonical backup implementation and retains all
PostgreSQL read-only, age-encryption, and private Backblaze B2 upload controls.

## Behavior

- Cron checks every 15 minutes so the fallback can act when its grace deadline expires.
- The expected primary GitHub scheduled backup slot is 03:30 UTC.
- The Worker waits 18 hours after the expected 03:30 UTC slot before considering fallback dispatch. This deliberately exceeds the observed 11+ hour GitHub scheduled-run delay (03:30 expected versus 14:49 observed); it reduces duplicate-export risk while retaining a bounded fallback window.
- It queries GitHub Actions run history for the exact expected-slot-to-current-time window on the default branch and follows validated pagination links (maximum 10 pages).
- If any run for that branch started at or after the expected slot, it does not dispatch another run. This includes requested, waiting, pending, queued, in-progress, successful, and failed runs: a failed backup is an alert/recovery event, not permission for an automatic second production database export.
- If no run exists, it dispatches the existing workflow on the default branch.
- If GitHub history cannot be verified, pagination leaves the configured workflow-runs endpoint, or the bounded page limit is exceeded, it fails closed and does not dispatch.
- The Worker has no database, B2, encryption, or publication credentials.

## Required secret

Set the Worker secret `GITHUB_TOKEN` to a fine-grained GitHub token restricted
to this repository with **Actions: Read and write** permission. It is used only
to read workflow run history and dispatch the existing backup workflow. Do not
use a classic PAT or a token with repository contents, administration, or
deployment permissions.

Non-secret repository/workflow settings are in `wrangler.toml`.

## Verification before activation

1. Run `npm test` in this directory.
2. Review the GitHub Actions test workflow result.
3. Verify the fine-grained token permissions and configure `GITHUB_TOKEN` as a
   Cloudflare Worker secret without printing it.
4. Run `npx wrangler deploy --dry-run` to validate the bundle and configuration;
   this must not upload or deploy the Worker.
5. Exercise the mocked GitHub history cases in `npm test` and confirm no dispatch
   on an existing run, malformed response, API failure, or missing credentials.
6. Only after all gates pass and a separate activation approval, deploy the
   production configuration (which attaches the `*/15 * * * *` UTC Cron Trigger)
   and monitor at least one controlled cycle.

**No Worker deployment, secret creation, Cron activation, GitHub workflow
modification, database access, or production backup dispatch is performed by
this source change.**
