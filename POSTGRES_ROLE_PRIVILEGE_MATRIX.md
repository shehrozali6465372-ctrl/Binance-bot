# PostgreSQL Role / Privilege Matrix — Draft for Owner Acceptance

**Status:** Source-derived least-privilege proposal. Not applied to any database. Exact production role names and owner approval remain required.

## Role boundaries

| Role | Intended responsibility | Required boundary |
|---|---|---|
| Migration owner | Owns publication/on-chain tables and sequences; performs reviewed DDL migrations | Must not be SUPERUSER, CREATEDB, CREATEROLE or BYPASSRLS. Runtime role must not be a member. Prefer NOLOGIN ownership with a separately controlled migration principal if the deployment model supports `SET ROLE`. |
| Application runtime | Executes publication, media, event-lifecycle and analytics operations | No SUPERUSER, CREATEDB, CREATEROLE or BYPASSRLS; no table/sequence ownership; schema USAGE only, no schema CREATE; no membership in migration owner. |
| Module 9 scoped worker lease | Serializes provider reads and fences durable ingestion mutations by scope | Application runtime receives SELECT, INSERT, UPDATE only; no DELETE or TRUNCATE. |

## Required table privileges

The matrix below is mirrored by `REQUIRED_TABLE_PRIVILEGES` in `scripts/audit_onchain_postgres_roles.py`. Privileges not listed are not granted to the runtime role. `TRUNCATE`, `REFERENCES`, and `TRIGGER` are never runtime privileges. `DELETE` is restricted to `layer1_run_lease` for lease release and `layer1_identity_proofs` for bounded proof-cache expiry/cleanup. No other runtime table receives DELETE. The Module 9 worker lease uses conditional UPDATE to clear ownership and must not receive DELETE.

| Table | Runtime privileges | Mutability rationale |
|---|---|---|
| `layer1_onchain_asset_mappings` | SELECT, INSERT | Immutable mapping identity and provider metadata |
| `layer1_onchain_observations` | SELECT, INSERT | Append-only mapping observations and validation evidence |
| `layer1_onchain_ingestion_checkpoints` | SELECT, INSERT, UPDATE | Scope checkpoint compare-and-swap and recovery progress |
| `layer1_onchain_ingestion_pages` | SELECT, INSERT, UPDATE | Immutable page material plus reorg invalidation timestamp |
| `layer1_onchain_transfer_events` | SELECT, INSERT, UPDATE | Event insert, canonical/reorg transition and re-inclusion |
| `layer1_onchain_ingestion_blocks` | SELECT, INSERT, UPDATE | Canonical block hash journal and reorg reconciliation |
| `layer1_onchain_solana_slot_journal` | SELECT, INSERT, UPDATE | Finalized slot journal and reorg reconciliation |
| `layer1_onchain_ingestion_page_acceptances` | SELECT, INSERT | Immutable signed page acceptance receipts |
| `layer1_onchain_ingestion_page_acceptance_lifecycle` | SELECT, INSERT | Append-only invalidation lifecycle evidence |
| `layer1_onchain_solana_quarantine` | SELECT, INSERT, UPDATE | Quarantine insertion and replay status transitions |
| `layer1_onchain_project_domain_associations` | SELECT, INSERT | Immutable association evidence |
| `layer1_onchain_project_domain_association_events` | SELECT, INSERT | Append-only association lifecycle events |
| `layer1_event_lifecycle` | SELECT, INSERT, UPDATE | Current event lifecycle state |
| `layer1_event_revisions` | SELECT, INSERT | Immutable revision history |
| `layer1_event_transitions` | SELECT, INSERT | Append-only transition history |
| `layer1_research_package_versions` | SELECT, INSERT | Versioned research evidence |
| `editorial_brief_versions` | SELECT, INSERT | Versioned editorial briefs |
| `content_draft_versions` | SELECT, INSERT | Versioned content drafts |
| `content_draft_validation_results` | SELECT, INSERT | Immutable validation results; SELECT supports deterministic validation reuse |
| `visual_validation_results` | SELECT, INSERT | Immutable visual QA results; SELECT supports deterministic visual-QA reuse |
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
| `layer1_onchain_worker_leases` | SELECT, INSERT, UPDATE | Scoped Module 9 provider-read lease acquire/renew/release and transaction-time fencing; DELETE is not used (release clears ownership conditionally) |
| `layer1_identity_proofs` | SELECT, INSERT, UPDATE, DELETE | Bounded proof-cache persistence and expiry/cleanup; DELETE is explicitly scoped to this cache table |
| `layer1_onchain_provider_quota_buckets` | SELECT, INSERT, UPDATE | Shared account-wide Alchemy throughput-CU token bucket; atomic reservations consume tokens before provider requests |
| `layer1_onchain_provider_request_buckets` | SELECT, INSERT, UPDATE | Operator-configured shared provider request-rate bucket (XRPL egress); no DELETE |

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


## Production role observation — 8 December 2026 (read-only)

Target inspected: Neon project `withered-cherry-74978567`, default branch `br-dry-sun-azrjwevu`, database `binance_publisher_production`. No production role, grant, ownership, schema, or data was changed.

Observed role identities:

| Role | Login | Elevated flags | Observed ownership / relationship |
|---|---:|---|---|
| `binance_publisher_app` | YES | None | Runtime role; not a member of the migrator or owner role |
| `binance_publisher_migration_login` | YES | None | Member of `binance_publisher_migrator` with SET option |
| `binance_publisher_migrator` | NO | None | Owns 3 public tables and the migration ledger |
| `binance_publisher_owner` | YES | CREATEDB, CREATEROLE, REPLICATION, BYPASSRLS | Owns 35 public tables and 6 sequences; administrative/owner role, not acceptable as the proposed least-privilege migration owner |

Additional observed runtime grants:

- `binance_publisher_app` has SELECT, INSERT, UPDATE and DELETE on 35 public tables.
- Default privileges for `binance_publisher_owner` grant the same four table privileges to `binance_publisher_app` for future tables.
- Runtime schema privileges are USAGE=true and CREATE=false.
- PUBLIC has schema USAGE only; no PUBLIC table/sequence ACL rows were returned.
- The role and ownership distribution is inconsistent with the intended matrix: 35 tables are owned by the elevated `binance_publisher_owner`, while only 3 are owned by the NOLOGIN `binance_publisher_migrator`.

Disposition: Blockers #4 and #5 remain OPEN / NO-GO. The new read-only role audit must be run against the exact production target after all required tables exist. A least-privilege migration-owner design, ownership transfer, direct grant reconciliation, and default-privilege correction require a separately approved production change. A disposable clone rehearsal is not production acceptance.
