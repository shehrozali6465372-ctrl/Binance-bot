# Independent backup fallback scheduler

This Cloudflare Worker is a **secondary trigger only**. The existing GitHub Actions
backup workflow remains the canonical backup implementation and retains all
PostgreSQL read-only, age-encryption, and private Backblaze B2 upload controls.

## Behavior

- Cron checks every 15 minutes so the fallback can act when its grace deadline expires.
- The expected primary GitHub scheduled backup slot is 03:30 UTC.
- The Worker waits 18 hours after the expected 03:30 UTC slot before considering fallback dispatch. This deliberately exceeds the observed 11+ hour GitHub scheduled-run delay (03:30 expected versus 14:49 observed); it reduces duplicate-export risk while retaining a bounded fallback window.
- It queries GitHub Actions run history for the exact expected-slot-to-current-time window on the default branch and follows validated pagination links (maximum 10 pages).
- If any run for that branch started at or after the expected slot, it does not dispatch another run. This includes requested, waiting, pending, queued, in-progress, successful, and failed runs: a failed backup is an alert/recovery event, not permission for an automatic second production database export. An in-flight run is reported as `run_pending`; a terminal run that did not prove the encrypted backup job succeeded is reported as `run_observed`. Both outcomes suppress another automatic export and require operator review.
- The Worker keeps a durable active-slot pointer in a singleton Cloudflare Durable Object. If the previous UTC day's 18-hour grace deadline passed just before midnight, the first post-midnight invocation activates that overdue slot rather than forgetting it when the date changes. A temporary GitHub API failure leaves the active slot persisted for the next invocation.
- Recovery dispatch passes the original `recovery_slot_utc` into the daily backup workflow and runner. The completion marker is written for that original slot date, not the later execution date, so a post-midnight recovery cannot mark the new UTC day as already backed up. The independent hourly workflow keeps its current-day marker behavior.
- Before dispatching a fallback export, the Worker also checks the hourly backup workflow (`457310778`) for the same UTC calendar day. One verified `Read-only encrypted off-site backup` job is sufficient coverage; an in-flight hourly backup keeps the fallback pending. Failed or skipped hourly runs do not count as coverage. Hourly history is bounded to the slot's UTC day so a backup from the next day cannot satisfy yesterday's slot.
- Daily workflow history is also bounded by the expected slot's UTC date. A recovery run created after midnight is accepted for the prior slot only when GitHub's workflow-run `display_title` matches the exact `Encrypted PostgreSQL backup recovery [YYYY-MM-DDT03:30:00Z]` slot label. A next-day scheduled run cannot accidentally satisfy yesterday's slot.
- If the scheduler first runs after a UTC-day transition, it checks overdue slots in order using each slot's Durable Object state. It catches up the oldest unobserved slot within a seven-day window, preserves the newest `last_completed_slot`, and fails closed when the backlog exceeds that window rather than silently skipping older slots.
- The Worker source implements an authenticated read-only operator probe at `POST /__production/backup-slot-status`. It requires `x-production-probe-key` (`PRODUCTION_PROBE_KEY`) and JSON `{"slot":"YYYY-MM-DDT03:30:00Z"}`; it returns the per-slot dispatch state plus active and last-completed slots and never mutates a claim. **The currently inspected production Worker has workers.dev disabled and no custom-domain route, so this HTTP probe is not externally reachable in the current deployment.** Until an approved route exists, use the scheduled decision logs for state inspection; do not enable a route solely for this PR.
- If no run exists, it atomically claims that UTC slot in a per-slot Durable Object, then dispatches the existing workflow on the default branch.
- The durable slot claim prevents a second Cron invocation from dispatching again while GitHub has accepted the first dispatch but has not yet exposed its run in workflow history. A claim remains fail-closed until a matching run is observed; an ambiguous dispatch/API failure therefore requires operator reconciliation rather than an automatic duplicate export.
- When the matching GitHub run becomes visible, the per-slot Durable Object records it as observed and the singleton coordinator marks the slot complete. A completed previous-day slot is not reactivated during the remainder of the pre-03:30 UTC window.
- If GitHub history cannot be verified, pagination leaves the configured workflow-runs endpoint, or the bounded page limit is exceeded, it fails closed and does not dispatch.
- The Worker has no database, B2, encryption, or publication credentials.

## Required secret

Set the Worker secret `GITHUB_TOKEN` to a fine-grained GitHub token restricted
to this repository with **Actions: Read and write** permission. It is used only
to read workflow run history and dispatch the existing backup workflow. Do not
use a classic PAT or a token with repository contents, administration, or
deployment permissions.

Non-secret production repository/workflow settings are in `wrangler.toml`.

## Isolated staging configuration

`wrangler.staging.toml` targets the existing `binance-backup-fallback-scheduler-staging` Worker in the verified Cloudflare account. It provisions its own `BACKUP_DISPATCH_LOCK` Durable Object migration, uses a non-production workflow identifier/branch, and deliberately has **no Cron Trigger**. It introduces no new secret; the existing staging secret bindings are preserved without reading their values. The `GITHUB_BACKUP_WORKFLOW_ID=0` and `GITHUB_DEFAULT_BRANCH=staging` settings fail closed against production dispatch. This lets us verify the staging Worker and isolated Durable Object binding without dispatching the production backup workflow.

The authenticated `POST /__staging/github-repo-access` probe uses the same staging key and makes one read-only `GET /repos/shehrozali6465372-ctrl/Binance-bot` request. It returns only a boolean repository-access result and sanitized status metadata; it does not dispatch workflows or access backup data.

The authenticated `POST /__staging/github-auth` probe uses the existing `STAGING_PROBE_KEY` request header and makes one read-only `GET https://api.github.com/user` request with the staging Worker's `GITHUB_TOKEN`. A successful response returns only `{ ok: true, authenticated: true }`; it does not expose the GitHub account identity or token. Invalid probe credentials are hidden as 404, and upstream failures return sanitized status metadata. This endpoint is staging-only and does not dispatch workflows or access backup data.

## Production dispatch-lock inspection

The production Worker has no public HTTP hostname or custom-domain route in the inspected account configuration, so dispatch-lock inspection is surfaced through the existing scheduled Worker decision logs rather than a new HTTP endpoint. When a per-slot claim already exists, the Worker performs a read-only Durable Object status read and emits a `backup_fallback_scheduler_decision` record with `action: "dispatch_pending"`, the exact `expected_backup_at` slot, and a minimal `dispatch_status` containing the state (`pending`, `accepted`, or `observed`) and its timestamp. No secret or backup data is logged.

Reconciliation procedure:
1. Find the `backup_fallback_scheduler_decision` record for the exact `expected_backup_at` slot and inspect `dispatch_status`.
2. Independently inspect GitHub Actions history for workflow `441503108`, that exact slot, and the `Read-only encrypted off-site backup` job.
3. If a matching run exists, allow the scheduler to observe it and mark the slot complete. Confirm subsequent decision logs stop reporting `dispatch_pending` for that slot.
4. If the claim is `accepted`, or if GitHub/B2 evidence is ambiguous, **do not clear the claim or dispatch another backup**. Escalate for controlled operator review. Claims never expire automatically.
5. A stale `pending` claim may be released only after an authorized operator independently verifies both (a) no matching GitHub Actions run for that exact slot and (b) no `backup-complete-YYYYMMDD.txt` marker in the private B2 prefix. The Worker does not independently verify those two external facts; the endpoint relies on the operator's explicit attestation. If either check is inconclusive, do not release.
6. The owner-only manual release endpoint is `POST /__production/release-pending-backup-slot`. It requires a separate `PRODUCTION_RECONCILIATION_KEY` secret of at least 32 bytes in the `x-production-reconciliation-key` header, plus JSON fields `slot`, `confirmation: "I_VERIFIED_NO_MATCHING_GITHUB_RUN_AND_NO_B2_MARKER"`, and a 10–500 character `operator_reason`. It only accepts a `pending` claim at least 30 minutes old, for the active slot, within the seven-day reconciliation window; it refuses `accepted` or `observed` claims. A successful request releases the per-slot pending claim and deactivates that slot so the next scheduled invocation can re-check history before considering dispatch. This is a manual state mutation, not an automatic retry or expiry mechanism. Keep the reconciliation secret separate from `PRODUCTION_PROBE_KEY` and do not configure or use it without explicit production-owner approval.

## Verification before activation

1. Run `npm test` in this directory.
2. Review the GitHub Actions test workflow result.
3. Verify the fine-grained token permissions and configure `GITHUB_TOKEN` as a
   Cloudflare Worker secret without printing it.
4. Confirm the `BACKUP_DISPATCH_LOCK` Durable Object binding and `v1` SQLite
   class migration are included in the dry-run bundle; the first deployment must
   apply this migration before the Cron Trigger is activated. The same class
   stores the singleton active-slot pointer and per-slot dispatch claims.
5. Run `npx wrangler deploy --dry-run` to validate the bundle and configuration;
   this must not upload or deploy the Worker.
6. Exercise the mocked GitHub history cases in `npm test` and confirm no dispatch
   on an existing run, malformed response, API failure, or missing credentials.
7. Only after all gates pass and a separate activation approval, deploy the
   production configuration (which attaches the `*/15 * * * *` UTC Cron Trigger)
   and monitor at least one controlled cycle.

**No Worker deployment, secret creation, Durable Object migration application,
Cron activation, GitHub workflow modification, database access, or production
backup dispatch is performed by this source change.**
