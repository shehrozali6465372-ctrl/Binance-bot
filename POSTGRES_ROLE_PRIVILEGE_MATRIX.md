# PostgreSQL Role / Privilege Matrix — Draft for Owner Acceptance

**Status:** Source-derived least-privilege proposal. Not applied to any database. Exact production role names and owner approval remain required.

## Role boundaries

| Role | Intended responsibility | Required boundary |
|---|---|---|
| Migration owner | Owns publication/on-chain tables and sequences; performs reviewed DDL migrations | Must not be SUPERUSER, CREATEDB, CREATEROLE or BYPASSRLS. Runtime role must not be a member. Prefer NOLOGIN ownership with a separately controlled migration principal if the deployment model supports `SET ROLE`. |
| Application runtime | Executes publication, media, event-lifecycle and analytics operations | No SUPERUSER, CREATEDB, CREATEROLE or BYPASSRLS; no table/sequence ownership; schema USAGE only, no schema CREATE; no membership in migration owner. |
| Legacy `layer1_onchain_worker_leases` | Historical table retained by an old applied migration | No current checked-in source references it; application runtime receives no table privileges until an owner-approved consumer is identified. |

## Required table privileges

The matrix below is mirrored by `REQUIRED_TABLE_PRIVILEGES` in `scripts/audit_onchain_postgres_roles.py`. Privileges not listed are not granted to the runtime role. `TRUNCATE`, `REFERENCES`, and `TRIGGER` are never runtime privileges. `DELETE` is restricted to `layer1_run_lease` for lease release.

| Table | Runtime privileges | Mutability rationale |
|---|---|---|
| `layer1_onchain_project_domain_associations` | SELECT, INSERT | Append-only association evidence |
| `layer1_onchain_project_domain_association_events` | none until a current consumer exists | Migration 0008 defines the append-only table, but current source code has no runtime consumer; keep grants absent until that code path is implemented |
| `layer1_event_lifecycle` | SELECT, INSERT, UPDATE | Current event lifecycle state |
| `layer1_event_revisions` | SELECT, INSERT | Immutable revision history |
| `layer1_event_transitions` | SELECT, INSERT | Append-only transition history |
| `layer1_research_package_versions` | SELECT, INSERT | Versioned research evidence |
| `editorial_brief_versions` | SELECT, INSERT | Versioned editorial briefs |
| `content_draft_versions` | SELECT, INSERT | Versioned content drafts |
| `content_draft_validation_results` | INSERT | Immutable validation results |
| `visual_validation_results` | INSERT | Immutable visual QA results |
| `image_generation_artifacts` | SELECT, INSERT | Persist and retrieve generated image artifacts |
| `opportunity_decisions` | SELECT, INSERT | Durable decision records |
| `layer1_claim_verification_runs` | SELECT, INSERT | Durable claim verification evidence |
| `publication_attempts` | SELECT, INSERT, UPDATE | State-machine transitions and idempotency |
| `publication_authorizations` | SELECT, INSERT | Immutable authorization snapshots |
| `publication_quota_reservations` | SELECT, INSERT, UPDATE | Reservation/finalization lifecycle |
| `publication_reconciliation_events` | INSERT | Append-only reconciliation events |
| `publication_media_upload_intents` | SELECT, INSERT, UPDATE | Ticket issuance, lease and terminal state |
| `publication_media_upload_receipts` | SELECT, INSERT | Immutable storage acknowledgement receipts |
| `publication_acceptance_receipts` | SELECT, INSERT | Immutable provider acceptance receipts |
| `posts` | SELECT, INSERT | Canonical post projection |
| `post_analytics` | SELECT, INSERT, UPDATE | Analytics projection and enrichment |
| `metrics` | INSERT | Runtime metrics append |
| `runs` | INSERT | Runtime execution records |
| `layer1_run_lease` | SELECT, INSERT, DELETE | Lease claim/release lifecycle |
| `layer1_runs` | SELECT, INSERT, UPDATE | Run state lifecycle |
| `layer1_schema_migrations` | SELECT | Runtime migration verification only |
| `layer1_onchain_worker_leases` | none | Legacy table; no current source-code consumer |

## Sequence and schema privileges

- Schema: `USAGE` only; no `CREATE` for application runtime.
- Sequences: `content_draft_validation_sequence_seq`, `layer1_event_transitions_transition_id_seq`, `metrics_id_seq`, `post_analytics_id_seq`, `posts_id_seq`, `publication_attempts_id_seq`, `runs_id_seq`, `visual_validation_sequence_seq` require runtime `USAGE` and `SELECT`; never `UPDATE` (`setval`).
- Migration owner owns tables and sequences. Application runtime must not own them.
- The read-only role audit checks PUBLIC ACLs on tables/sequences and the current schema, plus global/schema-specific PUBLIC default table/sequence privileges. PUBLIC schema USAGE is allowed; PUBLIC schema CREATE and all PUBLIC table/sequence grants are rejected.
- All PostgreSQL audit CLIs require `sslmode=verify-full`, an existing `sslrootcert` CA bundle file, and a read-only transaction before querying.

## Acceptance evidence required

1. Owner approves exact migration-owner and application-runtime role names for the exact production database.
2. The read-only role audit reports PASS for every table, sequence, schema and role-attribute check.
3. The audit also inspects `PUBLIC` ACLs/default privileges and any service-specific role memberships before production acceptance.
4. Runtime integration tests pass under the actual application role; migration verification passes under the runtime role with SELECT-only ledger access.
5. No grants or ownership changes are applied until the owner-approved target and role identities are recorded.

## Current disposable-branch observation

On `binance_onchain_test`, the queried `binance_bot_staging_owner` owns existing tables but has CREATEDB, CREATEROLE and BYPASSRLS; it is not suitable as the proposed production migration owner without a separate reviewed role design. `binance_announcement_worker` has schema USAGE and no CREATE, but no publication table/sequence grants and is not an identified publisher runtime role. The announcement migrator role exists but does not own the tables. These are test-branch observations only; no role or grant was changed.
