# AI-CRMP-001 — AI-Only Code Review and Merge Policy

**Project:** Binance Square Write-to-Earn Agent
**Policy ID:** AI-CRMP-001
**Approved by:** Project owner, 2026-12-12
**Implementation status:** Owner-approved 2026-12-12; repository branch-protection change applied; AI-only review/merge policy active.

## 1. Purpose and authority

The project owner authorizes ChatGPT to act as the project's technical code reviewer and, after all gates in this policy pass, to execute pull-request merges. A third-party human reviewer is not required. This policy supersedes earlier project notes that required an independent human approval before merge.

This authority covers technical review and merge execution only. It does not authorize production publishing, CMS ingestion, production migrations, credential changes, or deployment actions that have separate project gates.

## 2. Required AI review for every pull request

Before merging, ChatGPT must review the exact current PR head SHA against its base and record that SHA with the review. The review must cover, where applicable:

1. Correctness, edge cases, failure handling, and idempotency.
2. Security boundaries, authentication, authorization, secret handling, and least privilege.
3. Data integrity, concurrency, transactionality, and rollback behavior.
4. Migration safety, compatibility, and production/disposable-database guards.
5. Workflow permissions, triggers, untrusted input handling, and unintended side effects.
6. Dependency and supply-chain changes.
7. Test coverage, regression risk, and compatibility with the existing architecture.
8. Documentation and operational runbook accuracy.

Findings must be classified as **blocking**, **non-blocking**, or **informational**. A PR with unresolved blocking findings must not be merged. Fixes require review of the new exact head SHA.

## 3. Verification gates

A PR is merge-eligible only when all applicable conditions hold:

- The PR is open, non-draft, and targets the intended base branch.
- The reviewed head SHA is still the current PR head.
- All required GitHub status checks pass on that exact head.
- Strict up-to-date branch checks pass.
- No unresolved blocking AI review findings remain.
- Required review conversations are resolved.
- GitHub reports the PR mergeable and no merge conflict exists.
- The proposed merge method is supported by repository settings.

Skipped jobs are acceptable only when the workflow explicitly defines them as intentionally skipped and the required checks themselves pass. A skipped publishing/agent job must never be treated as evidence that publishing is safe or production-ready.

## 4. Merge execution

Once the gates pass, ChatGPT may merge the PR using the repository-supported merge method and an expected-head-SHA guard. Record the PR number, base SHA, reviewed head SHA, check results, review findings, merge method, merge commit SHA, and timestamp.

The AI review must be recorded as a review report/comment or audit entry. It must not be misrepresented as a GitHub APPROVE review by a separate person or account. No fake reviewer identities, self-approval workarounds, or fabricated approvals are permitted.

## 5. Branch protection baseline

The repository may operate without a required third-party approving review under this owner-approved policy. The required approving-review count is therefore zero. The following protections remain mandatory:

- Strict required status checks remain enabled for all seven configured checks.
- Branch protection remains enforced for administrators.
- Stale review dismissal remains enabled.
- Force pushes remain disabled.
- Branch deletion remains disabled.
- Required CI checks must not be removed or weakened to make a PR mergeable.

GitHub branch protection does not natively attest that a conversational ChatGPT review occurred. The AI-review requirement is therefore an operational merge-control rule for ChatGPT, not a GitHub-enforced identity check. Keep repository write access restricted to the project owner and authorized automation; ChatGPT must not merge without its own recorded exact-SHA review, even though GitHub no longer requires a human approval.

Any future change to these protections must be explicit, narrowly scoped, and recorded. Removing the human approval requirement is not permission to bypass failed checks, merge conflicts, or unresolved blocking findings.

## 6. Production safety boundary

A code merge is not a production release authorization. The following remain independently gated by the project's production readiness process and explicit owner authorization:

- Production database migrations or schema/grant changes.
- Production credential or secret changes.
- Render deployment or service configuration changes.
- CMS ingestion and media recovery activation.
- Binance publishing or agent activation.
- Any live provider operation with production side effects.

`BINANCE_AGENT_ENABLED=false` and `BINANCE_CMS_INGESTION_ENABLED=false` must remain in force until every production gate passes and the owner explicitly authorizes activation.

## 7. Tool fallback and preservation

If a GitHub plugin/integration cannot perform an authorized read or action, use the already-authorized Remote Desktop Commander device and authenticated GitHub CLI. Do not expose secrets in command arguments, output, logs, or chat. If both paths are unavailable, report the exact permission or connectivity blocker; do not claim success.

Preserve existing worktrees, uncommitted changes, migrations, and evidence. Never run `git reset --hard`, `git clean`, force-push, or destructive branch operations as a routine recovery step.

## 8. Audit record

For every reviewed and merged PR, retain:

- PR number and title.
- Base commit SHA and exact reviewed head SHA.
- AI review scope and findings with severity.
- Fixes and re-review result, if applicable.
- Required CI check names and exact conclusions/run IDs.
- Mergeability and conversation-resolution result.
- Merge method, merge commit SHA, and timestamp.
- Remaining non-blocking risks and any separate production gates.

**Operating rule:** ChatGPT performs the technical review; the project owner's approved policy removes the third-party reviewer dependency; automated checks and production safety boundaries remain mandatory.
