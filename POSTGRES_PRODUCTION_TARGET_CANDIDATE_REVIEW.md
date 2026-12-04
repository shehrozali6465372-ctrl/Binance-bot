# PostgreSQL Production Target Candidate — Read-Only Review

**Disposition: CANDIDATE IDENTIFIED; TARGET NOT OWNER-APPROVED. No database connection or mutation was performed.**

## Candidate project metadata

Read-only Neon account used for the Binance bot project: `Binance bot`.

| Field | Observed value |
|---|---|
| Project name | `Binance-bot-publisher-production` |
| Project ID | `withered-cherry-74978567` |
| Default branch | `production` |
| Branch ID | `br-dry-sun-azrjwevu` |
| Branch state | `ready` |
| Branch protected | `false` |
| PostgreSQL version | 16 |
| Region | `aws-ap-southeast-1` |
| Proxy host | `c-3.ap-southeast-1.aws.neon.tech` |
| Default compute | fixed 0.25 CU min/max; suspend timeout 0 |
| History retention | 21,600 seconds (6 hours) |
| Branch logical-size limit | 1 GiB |
| Project `block_public_connections` | `false` |
| Project IP allowlist | empty |
| `protected_branches_only` | `false` |
| Account subscription | `free_v3` |

The same account also contains separate projects `Binance-bot-production` (used for disposable integration testing) and `Binance-bot-production-empty-archive`. Do not treat the disposable test project as the production target.

## Interpretation

- This is the project-name candidate consistent with the blocker register's `binance_publisher_production` candidate. The actual database name, schema, connection target and owner approval were not established by this metadata-only inspection.
- Project-level settings currently permit public connections, have no IP allowlist, and do not restrict settings to protected branches. The default branch itself is not protected. These are security-hardening items to review before production acceptance; no settings were changed.
- Six-hour history retention and a 1 GiB branch logical-size limit are observed project settings, not evidence of a production-grade backup/PITR or restore plan.
- Client-side `sslmode=verify-full` does not prove proxy-to-PostgreSQL backend encryption. No backend TLS claim is made.

## Required owner decision

1. Confirm whether project `withered-cherry-74978567` and branch `production` are the intended production target.
2. Confirm exact database name (the register's `binance_publisher_production` remains only a candidate), schema, migration owner and runtime role.
3. Approve the intended public-access/IP allowlist/branch-protection policy, backup/PITR retention and restore procedure.

Until these are approved, do not run production migrations, change role grants, alter project settings, provision secrets, or enable recovery.

## Owner approval record — exact production target identity (5 December 2026)

**Approved by project owner:** The owner explicitly approved the exact Module 9 production target identity presented for confirmation:

- Neon project: `Binance-bot-publisher-production` (`withered-cherry-74978567`)
- Branch: `production` (`br-dry-sun-azrjwevu`)
- Database: `binance_publisher_production`
- Observed proxy host: `c-3.ap-southeast-1.aws.neon.tech`

**Approval scope:** This approval establishes the intended production connection target identity only. It does not approve production migrations, schema changes, role/grant changes, public-access or IP-allowlist settings, branch protection, backup/PITR policy, restore procedures, runtime secret provisioning, deployment, provider activation, or publication. Those remain separate acceptance gates and are not changed by this record.

**Blocker register effect:** Blocker #1 (formal owner approval of the exact production connection target) is **CLOSED / PASS** based on this explicit approval and the previously recorded read-only target evidence. Blockers #2–#30 are outside this change and were not modified or re-evaluated.

**Safety:** No production database connection, query, migration, grant, setting change, secret operation, deployment, or publication was performed as part of recording this approval.
