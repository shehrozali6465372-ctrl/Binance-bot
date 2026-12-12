# BINANCE SQUARE WRITE-TO-EARN — PROJECT BACKBONE
**Version:** 1.21
**Audit cut-off:** 2026-12-12 (Asia/Karachi)
**Repository:** https://github.com/shehrozali6465372-ctrl/Binance-bot  
**Canonical role:** This is the continuation control document. Future project work must follow this file's ordered gates and update its evidence ledger.  
**Project decision:** **PARTIAL — NOT PRODUCTION-READY — NO-GO**  
**Scope:** Existing locked 21-logical-module architecture. GitHub code review and PR merge are governed by AI-CRMP-001. This document does not authorize production database mutation, deployment, production workflow dispatch, publishing, ingestion activation, secrets changes or paid services.

---

## Authoritative production and governance update — 2026-12-12

This dated update supersedes older topology and branch-protection observations in the historical audit sections below. Those older entries are retained for traceability and must not be used as the current production target.

- **Dedicated production Neon project:** account `Binance bot only production`; project `Binance-bot-production-only`; project ID `billowing-wildflower-89660878`; region `aws-ap-southeast-1`; PostgreSQL 18.7; production branch `production` (`br-damp-bird-bi3ouq70`).
- **Single current production database:** `binance_publisher_production`; direct endpoint `ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech`. The publisher app, announcement importer, and announcement worker runtime roles all target this same dedicated production database. This supersedes the 2026-11-29 historical note describing separate CMS and publisher production projects.
- **Verified database foundation from the 2026-12-12 handoff:** 15 on-chain and 13 curated publication migrations plus 3 CMS migrations; 31/31 recorded migration checksums match source; 54 tables and 10 sequences owned by `binance_publisher_migrator`. Runtime roles are `binance_publisher_app`, `binance_announcement_importer_prod`, and `binance_announcement_worker`. External GitHub-runner connectivity/TLS/role acceptance is still pending until the approved read-only workflow completes.
- **GitHub governance:** `main` is protected with seven strict required checks, administrator enforcement, stale-review dismissal, force-push prohibition, and branch-deletion prohibition. Required third-party approvals are zero under owner-approved AI-CRMP-001. Only the repository owner account currently has collaborator access. ChatGPT must perform and record an exact-head technical review before any PR merge.
- **PR #62** was merged on 2026-12-12 as `c4be466ae02036bbfe257f369b699e2f6c942b91`. PR #63 remains subject to exact-head review and hosted checks.
- `BINANCE_AGENT_ENABLED=false` and `BINANCE_CMS_INGESTION_ENABLED=false` remain mandatory. External DB acceptance, HMAC compatibility, latest-backup restore, measured RPO/RTO, Render deployment verification, and all production activation gates remain open. Overall status remains **NO-GO**.

---

## 0. Executive truth — what is live now

This project is an existing Python-first 21-module content-intelligence and publishing system, not 21 independent microservices. Source code and test files exist across all 21 logical modules, but implementation presence and unit tests do not equal operational acceptance. **0 of 21 modules is certified production-ready** on the evidence available at this audit cut-off. Some modules have strong local or disposable-PostgreSQL coverage; several remain partially implemented, fail-closed, unactivated, or blocked by policy/provider/operational acceptance.

**Current hard release blockers (highest priority):**
1. GitHub default branch main remains unchanged and is not certified safe. A minimal safety-only port based on exact main SHA 641c28d88c00c132a414801d07ac7b0a3f720f8c is committed on `safety/main-publisher-kill-switch-2026-11-29` as `8859b094525cf52890fa6840281e62230d1d813b`; Draft PR #16 is OPEN and hosted safety CI passed. It is NOT merged or deployed. The patch reduces workflow permissions, removes Square/Git write credentials, adds a default-off publisher kill switch, and gates Git history writes. PR #14 is historical. Branch protection API returned 403; do not infer protection status. Never dispatch this workflow as part of diagnostics.
2. The live production Neon database `binance_bot_production` on default `production` branch currently has only three CMS announcement-ledger tables. Its Layer 1/publication migration ledger and media-recovery tables are absent. The 47-table `binance_onchain_test` is disposable test DB, not production. A second project `Binance-bot-publisher-production` has a separate 38-table schema but lacks the newer media upload receipt tables. These databases are not interchangeable.
3. Module 9 is not activated as a normal scheduled runtime. Provider-origin authenticity, mapping authority/freshness, full worker composition, XRPL/network coverage and monitoring remain open gates despite extensive local ingestion code and disposable DB acceptance.
4. Module 14 scoring is fail-closed pending approved/calibrated evidence-based scoring policy. Raw numeric factor mappings were changed to DEFER locally, but policy approval and decision-store integrity still require acceptance.
5. CMS announcement worker exists on its feature branch and Render service; live logs show regular heartbeat pong messages, but Neon CMS worker state says DEGRADED and latest persisted announcement was 2026-11-28 06:00:03Z. Heartbeat log is not proof of fresh ingestion. CMS stream has no guaranteed historical replay.
6. Module 21 has substantial disposable PostgreSQL lifecycle and media recovery acceptance, but production migration, backup/restore/PITR drills, RPO/RTO, operator workflow, hosted CI and production key custody are incomplete. Recovery maps pending, provider failure and transport errors to unresolved `None`; durable typed failure/alerting is missing.
7. No authenticated live DeepSeek inference, Cloudflare image-generation acceptance, Binance media upload or live Binance Square publication was verified in this audit. No production publish is permitted.
8. Current machine cannot run fresh pytest: system Python 3.11.2 has no pytest; no Binance-specific venv or root dev dependency manifest was found. A historical broad regression is documented (1,472 passed, 0 failures/errors, 78 skipped) but it is not a new run for this audit.
9. Render has a live CMS worker only; no Binance Square publisher/agent service was found in the checked Render accounts/workspaces. The CMS worker is deployed on Free plan; prior $7/month worker offer remains declined.

**Do not call this project complete or production-ready.** The final acceptance criteria in Sections 6–9 are mandatory.

## 1. Truth and evidence rules

Every future finding and module status must be marked:
- **VERIFIED:** direct current evidence collected from code, tests, a real DB query, GitHub API, Render logs, or explicit tool result.
- **HISTORICAL:** evidence from a dated prior audit/test; must not be presented as fresh.
- **LOCAL ONLY:** present on the dirty local worktree but not yet on a verified remote commit.
- **HOSTED VERIFIED:** exact immutable GitHub commit/run and successful job evidence.
- **DISPOSABLE DB VERIFIED:** actual isolated test database evidence; never production evidence.
- **UNVERIFIED / BLOCKED:** not tested, missing secrets, no access, unavailable credentials, no deployment, or a required human policy decision.
- **ASSUMPTION:** explicit and never promoted to fact without verification.

Status levels:
- `NOT PRESENT` — no relevant code/runtime evidence.
- `IMPLEMENTED / NOT ACCEPTED` — code/test files exist but acceptance is incomplete.
- `PARTIAL` — a slice has evidence, at least one required contract remains open.
- `FAIL / BLOCKED` — known failing trust, safety, persistence, policy or operational gate.
- `READY FOR RELEASE REVIEW` — all module tests, exact hosted CI and staging operational acceptance pass; still not permission to publish.
- `PRODUCTION ACCEPTED` — only after explicit owner release sign-off and all criteria below pass.

No test run that skips a guarded integration can label that integration PASS. No synthetic adapter test proves an external provider. No process heartbeat proves data freshness. No schema in a test database proves production migrations are applied. Hash integrity alone is not source authenticity.

## 2. Immutable continuation baseline (read before every change)

**Local workstation**
- Device: `bea0c4f9-9cd8-45c0-b4a0-37fe96b5ee93`
- Working directory: `/tmp/binance-w2e-continuation`
- Local branch: `work/module9-continuation-local`
- Local HEAD: `536dd352c98333a152de8f2c15ebff3c112bc947`
- At audit: 52 modified tracked paths, 23 untracked paths, 0 staged; 8,064 insertions / 259 deletions in tracked diff.
- Preserve every existing edit. No reset, clean, checkout-overwrite, stash, staging, commit or push without explicit step-specific approval.

**GitHub remote (read-only confirmed)**
- `main`: `641c28d88c00c132a414801d07ac7b0a3f720f8c` (2026-11-29 auto-save record).
- `work/module9-continuation-local`: `536dd352c98333a152de8f2c15ebff3c112bc947` — matches local committed base; all 52+23 local changes are not in that remote branch.
- PR #14: OPEN / DRAFT / UNMERGED; base `layer-1/module9-onchain-intelligence`; head `layer-1/module9-onchain-continuation` at `34bbe5b959ea6196b750529e67129af8c68b7590`; 263 commits, 127 changed files. Its description still carries 18-Nov verification details. PR #14 is not the dirty local continuation.
- PR #13: Module 9; PR #12: Module 8; PR #14: Modules 11–21; PR #2/#3 are CMS worker workstreams. Treat each as separate stack until commit ancestry and merge order are verified.
- 16 remote branches were listed on 2026-11-29. Branch names do not prove merge/deployment.
- GitHub combined commit status for 29-Nov main HEAD returned no status checks. Do not call hosted CI PASS without current run IDs.

**Neon account**
- Main project: `Binance-bot-production`, project ID `orange-glade-36037611`.
- Production branch: `production`, branch ID `br-rough-mud-az28jpxs`; database `binance_bot_production`.
- Disposable branch: `module9-pg-lease-fencing-disposable`, branch ID `br-falling-butterfly-az03rryi`; DB `binance_onchain_test` plus `binance_bot_staging`.
- Separate project: `Binance-bot-publisher-production`, project ID `withered-cherry-74978567`; default branch `br-dry-sun-azrjwevu`, DB `binance_publisher_production`.
- Production DB current public schema: exactly 3 tables — `binance_announcement_events`, `binance_announcement_schema_migrations`, `binance_announcement_worker_state`. `schema_migrations`, `layer1_schema_migrations`, `publication_media_upload_intents`, `publication_acceptance_receipts` are absent.
- Disposable `binance_onchain_test`: 47 public application tables, including Layer1, opportunity, publication and media upload objects. Publication migration 0009 was previously applied there only.
- Separate publisher DB: 38 public tables, including core content/publication tables, but media upload intents/acceptance receipts from 0009 absent.
- Main production endpoint: `ep-falling-hill-azvljlhr.c-3.ap-southeast-1.aws.neon.tech`. Disposable endpoint: `ep-autumn-frost-azvk3fj4.c-3.ap-southeast-1.aws.neon.tech`.
- Client-to-Neon-proxy TLS with verify-full and channel_binding=require had been verified for the disposable acceptance; proxy-to-Postgres-backend TLS is not independently proven.
- No production SQL writes/migrations were executed in this audit.

**Render**
- Render primary account workspace `tea-dab1hup42hec739jk24g`: no Binance service among four listed services.
- Alternate “3rd render 3500” workspace `tea-db8u854s728c73b3pr60` contains `binance-cms-announcement-worker`, service ID `srv-dbrr6ctg1s2s73dbi0cg`, region Singapore, Free plan, branch `feature/binance-cms-announcement-worker`, autoDeploy=yes on commit, URL `https://binance-cms-announcement-worker.onrender.com`, IP allowlist `0.0.0.0/0`.
- Latest successful deploy: `dep-dbtp6nralhtc73fho520`, commit `55ff3e6a409a6f2b7b944c43772140b788556223`, Nov 16 2026. Earlier Nov14 deploy attempts include update_failed.
- 29-Nov logs show recurring “Binance CMS heartbeat pong received” about every 30 seconds through 12:54Z.
- CMS announcement table has 29 rows in last 7 days, latest published_at 2026-11-28T06:00:02.545Z and observed_at 2026-11-28T06:00:03.676Z. Worker-state row says `DEGRADED`; last error “Binance CMS connection is not open during heartbeat check”; state updated 2026-11-29T12:55:24Z.
- Interpretation: heartbeat pongs continue to log, but persisted data is stale and worker control state is degraded. Service liveness is not ingestion health.
- This is a CMS ingestion worker, NOT a Square publishing/agent runtime. Public IP allow-list is security review item; do not change it without network contract assessment.
- $7/month separate Render worker was declined; do not provision paid service.

## 3. Locked 21-module map and current disposition

All modules below have source and one or more associated test files in the local tree. That proves code/test presence only, not acceptance. **0 modules production-certified.**

| # | Module | Source/test evidence | Current disposition | Main acceptance blockers |
|---|---|---|---|---|
| 1 | Configuration & Orchestration | `main.py`, `layer1/foundation.py`; foundation, scheduled safety, end-to-end tests | PARTIAL | Reconcile main vs dirty continuation; exact production config, run lease, hosted current-SHA tests and orchestration/DB runtime |
| 2 | Market Data Intelligence | `main.py`, provider adapters; market/source-contract tests | PARTIAL | Timestamped durable multi-run history, source authenticity through persisted evidence, provider semantics/rate budgets and live acceptance |
| 3 | Binance Listing Eligibility | foundation/main; Spot receipt integration tests | PARTIAL | End-to-end eligibility receipt/source evidence and exact current provider acceptance; no live production proof |
| 4 | Announcement Intelligence | `layer1/announcement_importer.py`, foundation; Node worker/PG/importer tests on separate feature branch | PARTIAL / OPERATIONALLY DEGRADED | CMS worker no replay guarantee; stale ledger; Render worker state DEGRADED; importer activation/dependency/secret mapping not certified; receipt to EvidenceRecord incomplete |
| 5 | Trending & Narrative | main.py; trend provenance tests | PARTIAL | one-shot wiring local fix needs current hosted verification; source provenance and history baseline gaps |
| 6 | Candidate Discovery & Filtering | foundation; candidate tests | PARTIAL | full event→candidate path, source coverage and live-provider acceptance |
| 7 | Relevance & Scoring | foundation; opportunity tests | PARTIAL / DEFERRED | active heuristic coefficients not policy-justified; separate from Module 14 scoring policy |
| 8 | Market Analysis | main.py; market analysis tests | PARTIAL | durable timestamped same-asset/provider/currency history for 1h/24h baselines; no synthetic values |
| 9 | Blockchain & On-chain Intelligence | `layer1/onchain*.py`; 14 dedicated on-chain test modules | FAIL / PARTIAL / NOT ACTIVATED | trusted raw provider response provenance, mapping-source host/path/freshness and project-domain approval, explicit runtime composition/supervision, XRPL/asset coverage limits, operator budgets and alerts; 0008 migration unapproved |
| 10 | Event Intelligence Graph | `layer1/event_graph.py`; graph tests | PARTIAL | cross-source lifecycle acceptance and hosted CI; equal-timestamp relationship precedence fixed locally only |
| 11 | Evidence Verification | `layer1/evidence_verification.py`; evidence/source receipt tests | PARTIAL | caller-trusted evidence flags and market/trend synthetic origin gap; CMS receipt not propagated into EvidenceRecord; semantic breadth |
| 12 | Event Lifecycle | lifecycle SQLite/Postgres; tests | PARTIAL | typed resolution/withdrawal proof; current end-to-end recovery and production DB parity |
| 13 | Deep Research | `layer1/research_package.py`; research tests | PARTIAL | complete verifier-issued provenance and multi-event/source acceptance; provider/evidence trust still upstream |
| 14 | Opportunity Evaluation | `layer1/opportunity.py`; scoring/claim/registry tests | FAIL / DEFER | owner-approved calibrated factor policy; raw numeric mappings must never PROCEED; decision-store can accept caller-crafted PROCEED digest unless hardened |
| 15 | AI Decision / DeepSeek | `layer1/deepseek_client.py`, main; client/generator tests | PARTIAL | authenticated live inference, byte/token limits, model entitlement/latency/cost, retries and provider output acceptance |
| 16 | Editorial Strategy | `layer1/editorial_strategy.py`; strategy tests | PARTIAL | end-to-end brief integrity and policy enforcement across DB backends/hosted CI |
| 17 | Content Generation | `layer1/content_generation.py`, main; content generation tests | PARTIAL | deep provider acceptance; canonical draft order/hash, chronology and output-quality safety |
| 18 | Content Verification & Safety | `layer1/content_verification.py`; tests | PARTIAL | semantic entailment/ambiguous language and complete PostgreSQL + editorial attribution acceptance |
| 19 | Cloudflare Image Generation | `image_engine.py`; Cloudflare contract tests | PARTIAL | authenticated live Workers AI acceptance, cost/quota, upload/URL/byte authenticity and production key custody |
| 20 | Visual Quality & Consistency | `layer1/visual_quality.py`; visual QA tests | FAIL / PARTIAL | pixel-level overlay checks locally fixed, but hosted CI pending; persisted validation/upload atomicity and complete real image QA |
| 21 | Publishing, Persistence & Autonomous Operations | authorization/PG/runtime/reconciliation/scripts; multiple suites | FAIL / PARTIAL | live main workflow is not on safe PR gate; production schema missing; media migrations/key custody/workflow not activated; DR/restore/operator/RPO/RTO/alerts; image receipt/projection recovery and exact outbound canonical bytes |

## 4. Consolidated blockers and gaps (ordered)

### P0 — do not operate publishing until closed
- **BLK-001 — main workflow trust boundary:** default main `run_bot.yml` at blob SHA `cf5f6224b08f2248495f740602a3bb31186be4ae` runs every 5 min plus manual dispatch. Workflow job has `contents: write`, `actions: write`, checkout with `GITHUB_TOKEN`, `DRY_RUN=1` but no explicit `PUBLISHER_ENABLED=0`. PR-only job runs tests; schedule/manual route runs agent. This main branch is ahead of local safeguards, PR #14 not merged. Earlier audit showed main branch unprotected=false. Dry-run is not a second independent code-level publishing gate and does not remove Git write side effects.
- **BLK-002 — code lineage divergence:** GitHub main = `641c28d…`; local continuation = `536dd352…` with 52 modified + 23 untracked. PR #14 head = `34bbe5b…`, another code lineage. Do not blend or push without a reconciliation plan and reviewed patch/commit provenance.
- **BLK-003 — production DB missing app schema:** live production `binance_bot_production` contains only CMS tables; app Layer1/publication schema and migration ledger missing. Do not run migration on production without explicit target approval, backup/PITR rehearsal and ordered migration review.
- **BLK-004 — publication exact-body/receipt boundary:** legacy audit identifies hashtag canonicalization after validation/authorization, verifier claim-set persistence, typed media upload receipt and visual-check/upload TOCTOU boundaries. Confirm current local implementation against Section 147 and test both SQLite/Postgres before any publisher enablement.
- **BLK-005 — live publisher acceptance absent:** no authenticated Binance media ticket/upload or actual publication acceptance by this audit. Maintain default-off; do not publish during tests.

### P1 — module activation/data trust/operations
- **BLK-006 — Module 9 source authenticity:** page/provider receipts need complete raw response binding and supported derivation chain for every worker call. Some direct source receipt path exists, but trusted signing key and provider origin/authenticity do not automatically prove upstream source truth.
- **BLK-007 — Module 9 mapping proof:** approved project-domain evidence standard exists in later audit; verify every mapping against exact authority, host/path, chain, canonical contract/mint, date/expiry, review and revocation. Old `VERIFIED` labels are not sufficient by themselves.
- **BLK-008 — Module 9 runtime activation:** ingestion workers/aggregator have extensive SQLite/PG contracts but normal scheduled pipeline’s aggregation injection is default NOT_PROVIDED; worker lifecycle, supervision, safe checkpoints, concurrency limits and metrics/alerts still need end-to-end acceptance.
- **BLK-009 — Module 14 policy:** six-factor opportunity policy needs independent owner approval, data availability/provenance, point-in-time reproducibility, out-of-time validation and independent human labels. Do not reuse Module 7 heuristics. Store-level forged PROCEED state needs guard.
- **BLK-010 — Module 4 live feed degraded:** Render CMS service is up and emits heartbeat log, yet DB worker state DEGRADED and latest persisted message 28-Nov 06:00Z. 29 rows in last 7 days only; no historical replay guarantee. Need diagnose connection-state/heartbeat mismatch and fresh end-to-end persistence evidence.
- **BLK-011 — CMS receipt trust propagation:** worker/importer receipt support exists in feature branch; downstream importer does not yet bind CMS receipts into EvidenceRecord authority. Legacy duplicate NULL-receipt rows cannot be silently upgraded on ON CONFLICT DO NOTHING.
- **BLK-012 — Module 2/5/8 temporal data:** historical same-asset/provider/currency durable baselines absent or insufficient; missing 24h baseline returns partial, correctly not synthesized. Need scheduled multi-run test.
- **BLK-013 — Module 11 evidence authority:** raw market/trend objects with caller-asserted provider labels can obtain ACCEPTED verifier proofs in synthetic reproduction; registry SHA256 is integrity, not authenticity. CMS receipt and Binance Spot receipt paths don't by themselves close general source authenticity.
- **BLK-014 — Module 12 lifecycle trust:** typed resolution/withdrawal proof remains open where a caller-supplied resolution evidence string could be accepted. Verify current caller boundary.
- **BLK-015 — Module 21 projection recovery:** attempt/quota ledger durable, but post row, analytics, JSONL projections can be missing after crash; canonical-row recovery/JSONL single-writer/PG parity still pending.
- **BLK-016 — Module 21 terminal media failures:** pending and permanent provider failure/transient network errors converge to unresolved None. Safe (no false receipt/no second PUT), but no durable terminal reason and no alert.
- **BLK-017 — DR/ops:** backup restore, PITR, RPO/RTO, operator proof/runbook, crash recovery and reconciliation drills not accepted on production-like isolated resources.
- **BLK-018 — Render CMS security/observability:** IP allowlist is open to 0.0.0.0/0; review least exposure. Current app logs must be correlated with DB state, not mistaken for actual ingestion.
- **BLK-019 — hosted CI:** exact current main commit has no combined status checks; local changes and PR #14 state differ. Need run on exact reconciled commit, with PostgreSQL 16 acceptance and skipped-test accounting.
- **BLK-020 — scheduled SLO/catch-up:** five-minute one-shot schedule's missed-tick cadence has historical gaps; no owner-defined catch-up SLO and alert policy. Don't add queuing/catch-up before defining idempotent bounded semantics.
- **BLK-021 — production key/config custody:** GitHub secrets/vars and Render env vars were not enumerated or values inspected. Historical audit requires `POSTGRES_DSN`, `POSTGRES_ALLOWED_HOST`, `SQUARE_API_KEY`, `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY`, and key ID for media recovery. Never share values in chat. Also DeepSeek/Cloudflare/CMS secrets and keyrings need owner-managed provisioning and rotations.
- **BLK-022 — duplicate DB/project ambiguity:** two Neon production-named projects have materially different schemas. Need documented source-of-truth architecture and read/write roles for CMS, agent and publisher. Never infer which one is active publisher DB solely from name.
- **BLK-023 — test environment reproducibility:** local machine lacks project dev dependency manifest and pytest. Reconstruct a reproducible test environment via documented lock/requirements/CI image before future code acceptance; do not use unrelated Pinterest or model2 venv.
- **BLK-024 — chain coverage declaration:** PR #13 documents intentional gaps: Bitcoin address-seeded only, Solana native SOL/Token-2022 unsupported, XRPL Payment scope only; avoid claiming network-wide whale feed or full-chain coverage. Confirm all supported mappings and exclusions explicitly.

**Known fixed/local improvements (do not redo blindly):**
- Module 9 many parser/protocol and worker normalization issues AUD-ONCHAIN-039 through 107 recorded fixed locally with TDD. Some tests are focused/synthetic adapter-level; final hosted exact-SHA proof still required.
- Provider response byte bounds and bounded status recovery; `Pillow` added to recovery requirements.
- Migration 0009 media-ticket AES-GCM encryption and fencing accepted in disposable `binance_onchain_test`.
- Recovery selects UPLOAD_IN_FLIGHT even where PUT ack is NULL; status-only poll; no repeat PUT/presign; 3 attempts/3s recovery budget.
- `AUD-M14-002` raw numeric mappings locally return DEFER; hosted CI pending.
- `AUD-MAIN-002` one-shot HotSearchEngine wiring reported fixed locally; hosted CI pending.
- `AUD-MKT-001` turnover metric semantics fixed locally; historical surge baseline remains unavailable.
- `AUD-WF-002` immutable fixed-key history cache restore/save removed in earlier historical commit `5c0a320`; verify main separately.
- `AUD-PUB-001/002` atomicity fixes hosted-verified on historical run `45041348631`, but production multiprocess/SLO still open.
- Never use historical fix list as substitute for latest source inspection and exact current commit test.

## 5. Dependency-ordered execution workflow — do not reorder

Each item is a gate. Complete one item with TDD/source review, exact acceptance test, evidence update and blocker status before opening the next dependent item. Preserve 21-module boundaries and locked architecture.

### Phase 0 — Preserve and reconcile source-of-truth baseline
0.1 Capture cryptographic inventory/hash of dirty worktree (tracked + untracked) and retain a recoverable local copy without altering original files.  
0.2 Reconcile GitHub main, PR #12/#13/#14, CMS feature branch, and local continuation commit ancestry. Produce exact file-level branch delta matrix.  
0.3 Identify authoritative branch/merge order and obtain owner approval before any Git mutation.  
0.4 Establish reproducible Python/Node test environment and lock dependencies; no project-wide test command until dependency source is documented.

### Phase 1 — Disable unsafe production side-effect paths (highest priority)
1.1 Review exact GitHub main workflow + app Git history path at SHA 641c28d.  
1.2 Remove/restrict scheduled workflow Git write token/permissions and history mutation side effects until audited current branch code is integrated through reviewed PR. No direct main edit.  
1.3 Add independent application-level default-off publisher gate on main via PR; explicit workflow `PUBLISHER_ENABLED=0`.  
1.4 Confirm branch protection/status checks using GitHub evidence; if connector cannot read, mark UNVERIFIED and request owner action.  
1.5 Prove dry-run cannot trigger Binance post, media upload, image-provider paid inference or unsafe Git write. Hosted CI on exact SHA.

### Phase 2 — Canonical persistence and Neon ownership
2.1 Owner identifies authoritative production DB/project for CMS, Layer1/agent, publisher and analytics; map read/write roles and DSN ownership.  
2.2 Inspect backup/PITR and restore to isolated branch; record RPO/RTO.  
2.3 Review publication migrations 0001–0009 and Layer1 migrations including on-chain 0008 in order, checksums, advisory locks, grants, schema ownership and lock time.  
2.4 Test the full production schema migration plan on a disposable branch cloned from exact production baseline.  
2.5 Only after a separate explicit approval may production migration be scheduled; this document itself is not migration approval.

### Phase 3 — Secrets, key custody and network boundaries
3.1 Verify presence/owner/rotation metadata only; never read/print values.  
3.2 Dedicated least-privilege Postgres roles for migration, worker and importer; TLS verify-full + channel binding requirements; prove all hops including proxy→backend.  
3.3 Validate Render inbound allowlist/network necessity; reduce exposure only after confirmed Binance platform contract and approved maintenance window.  
3.4 Verify key rotation, AES-GCM AAD/key IDs, no log leakage, no env/DSN file leakage.

### Phase 4 — Module 9 on-chain authenticity and safe activation
4.1 Approve exact provider profiles for Alchemy/Chainstack per network, HTTP path, RPC method, credentials and request limits.  
4.2 Bind raw response digests and request/response attestation for every worker call; distinguish TLS peer identity, configured host and signed provider payload.  
4.3 Complete mapping authority + project-domain association lifecycle, source host/path/asset identity, expiry, approval, reviewer, revoke and tamper-proof event receipt.  
4.4 Verify all supported networks, exclusions and normalizers; XRPL classic address support, Bitcoin and Solana scope declarations.  
4.5 Compose workers/aggregator in a bounded supervised runtime; persistent lease/fencing, per-network budget, reorg handling, dead letter/operator queue, metrics and alerting.  
4.6 Run real disposable PostgreSQL tests for all worker families, concurrency, crash/restart, reorg, provider errors, quotas and restart replay.  
4.7 Verify normal scheduled pipeline receives only verified eligible aggregation. No live provider until a separately approved bounded provider acceptance.

### Phase 5 — Module 14 scoring policy
5.1 Lock the six factors, definitions, source requirements, weights/rubric, vetoes and missing-data behavior with owner.  
5.2 Validate point-in-time source coverage, evidence lineage, transformations, freshness and baselines.  
5.3 Create independent human labelled validation set, chronological out-of-time calibration and shadow-mode metrics.  
5.4 Harden SQLite and PostgreSQL persistence against caller-crafted PROCEED decisions and unkeyed digest substitution.  
5.5 Keep all ambiguous or unsupported evidence in DEFER; never reuse M7 heuristic scores.

### Phase 6 — Modules 2/4/5/8 temporal and CMS source integrity
6.1 Correlate Render heartbeat, WebSocket transport state, persisted worker state, `last_message_at`, `last_persisted_at`, CMS row freshness and importer counts.  
6.2 Diagnose why DB says DEGRADED while logs say heartbeat pong; capture sanitized cause and reconnect state.  
6.3 Document no-replay coverage limitation, bounded session gap, alert and recovery/backfill semantics.  
6.4 Propagate authenticated CMS receipt to downstream EvidenceRecord; handle legacy duplicate rows with NULL receipt through explicit auditable repair.  
6.5 Prove multi-run durable timestamped market data (1h/24h) and signal windows across process restarts; missing baselines remain PARTIAL.

### Phase 7 — Modules 10–13 and evidence authority
7.1 Harden evidence issuance/restoration to require trusted authenticated source receipts, not caller-controlled source labels or unkeyed SHA alone.  
7.2 Complete ClaimRegistry asset binding, semantic/temporal claim correctness, independent corroboration and disputed/unknown treatment.  
7.3 Complete typed lifecycle resolution/withdrawal evidence and deterministic graph conflict resolution.  
7.4 Run end-to-end event → evidence → lifecycle → research using persistent PostgreSQL and restart tests.

### Phase 8 — Modules 15–20 AI content and image boundary
8.1 Verify DeepSeek live API/model only in approved non-production account with bounded payload/response/time/token/cost and redacted logs.  
8.2 Verify editorial brief allow-list and exact approved claims through content generation, text verification and persisted validation.  
8.3 Canonicalize final text exactly once before validation, authorization, idempotency and submit; no post-authorization rewrite.  
8.4 Verify Cloudflare live image generation only with explicit cost approval, model, quota and no secret leakage.  
8.5 Bind exact generated image bytes/hash, artifact, visual PASS version, upload receipt and outbound URL; close TOCTOU between visual approval and upload.  
8.6 Pixel-level QA, actual rendered text/font/format consistency, prompt safety and image provider failure outcomes.

### Phase 9 — Module 21 publishing and operations acceptance (still dry-run)
9.1 PostgreSQL end-to-end run with one exact approved draft and fake Binance transport; test lease/fence, quota, duplicate, timeout/unknown, accepted response without ID, remote ID save, analytics and JSONL projection recovery.  
9.2 Verify media ticket expiry, crash before PUT, PUT-before-ack, provider pending/failure, no repeat PUT and no false receipt. Add typed terminal-failure/alert contract without inventing DB state.  
9.3 Complete backup/restore/PITR, crash/restart/operator drills; measure and approve RPO/RTO, concurrency/SLO and retention.  
9.4 Live publisher remains OFF. No real POST while this phase is acceptance testing.

### Phase 10 — Release certification
10.1 Merge stack in approved dependency order only after branch lineage, tests and reviews are exact.  
10.2 Run all Python and Node tests, all PostgreSQL tests, all hosted workflows on final exact SHA; no hidden skips; report each skip and rationale.  
10.3 Rehearse on isolated staging with prod-like permissions/secrets and no real Square POST.  
10.4 Security and reliability review: secret rotation, TLS, access, idempotency, alerting, recovery, DR, budget, quota, provider TOS and policy.  
10.5 Produce a module-by-module sign-off sheet and owner approval.  
10.6 Production publishing requires a separate explicit user authorization that names the exact target, final SHA, credential boundary and intended action. No implicit consent.

## 6. Per-module Definition of Done

For each M1–M21, all checks below must pass before status changes to READY FOR RELEASE REVIEW:
1. Architecture contract documented and no silent scope drift.
2. Code path traced from runtime entrypoint to external side effects; exact callers and dependency injection identified.
3. TDD regression tests prove RED then GREEN for every relevant defect; unit, integration, concurrency, negative and property/boundary tests.
4. SQLite and PostgreSQL parity where both backends are supported, with real disposable PostgreSQL integration.
5. Provider contract acceptance on approved account; no mock-only claim.
6. Persisted evidence, hashes, source identity, timestamps, freshness, quotas and failure state validated.
7. Restart/crash/reorg/timeout/duplicate/unknown outcome handling demonstrated.
8. Authz, secret boundaries, TLS, least privilege, logging redaction and resource limits checked.
9. End-to-end downstream consumer sees correct typed result; no caller-controlled untrusted data promotion.
10. Hosted CI passes against exact reviewed commit SHA; release gate and branch are explicit.
11. Monitoring, alert thresholds, operator runbook and rollback plan exist.
12. Findings are linked and closed with exact evidence; no open critical/high finding blocks module certification.

## 7. Final production certification checklist

Project remains NO-GO while any item is false or unverified:
- [ ] one canonical release commit/branch; local work safely reconciled; no unreviewed dirty code
- [ ] main branch protection and safe publisher/Git permissions verified
- [ ] all 21 module DoD rows accepted with traceable evidence
- [ ] all critical/high blockers closed or explicitly owner-accepted with a compensating control
- [ ] production and staging Neon database ownership, migrations, grants, backup/PITR, restore and RPO/RTO verified
- [ ] Module 9 mapping/provider/runtime coverage approved and accepted
- [ ] Module 14 scoring policy approved and calibrated out-of-time
- [ ] CMS importer source receipts, replay/coverage limitations and worker healthy/freshness verified
- [ ] DeepSeek and Cloudflare approved live provider acceptance; costs/quotas/latency measured
- [ ] image bytes and final text are immutable through authorization/upload/publish
- [ ] Module 21 PostgreSQL lease/quota/idempotency/media/reconciliation/recovery and DR acceptance
- [ ] alerts, logs, runbooks, on-call/operator ownership and scheduled SLO verified
- [ ] all exact-SHA hosted workflows and full tests pass; no ambiguous test skips
- [ ] staging release rehearsal passes
- [ ] user provides separate explicit production release approval

## 8. Immediate next action and human gates

**Phases 0.1–0.3 are complete to the documented scope. The work-branch scheduled workflow now installs the complete declared runtime manifest, proven by TDD and a 1,472-pass full suite. Phase 1.1 confirms default main remains unsafe and has unrelated Git history. Continue local-only work; a human decision is required before any main-branch integration or remote Git write.**

Human actions that will eventually be required:
- Decide canonical Neon database/project responsibilities (the two production-named projects are not identical).
- Confirm intended Render account/workspace for any Square publisher service; currently verified Render service is CMS worker only.
- Approve Module 14 scoring policy and unresolved Module 9 source trust/mapping policy details.
- Manage GitHub secrets/vars and production key custody directly in platform settings (never paste values into chat).
- Separately approve any production migration, Git write, merge, deployment, workflow activation, paid service or real Binance Square POST.

## 9. Audit provenance and historic verification (not fresh certification)

- Existing 29-Nov Section 393 record: focused recovery + production target guard 20 passed; broad local suite 1,472 passed, 0 failures/errors, 78 deliberately skipped; guarded disposable PostgreSQL selected acceptance 121 passed across two selected batches. `compileall`, workflow YAML parse and `git diff --check` passed. These results belong to the historical worktree/test run and do not prove GitHub main or production.
- Disposable PostgreSQL migration 0009 and media-ticket lifecycle were accepted on `binance_onchain_test`; production migration status remains absent.
- Current audit's attempt to run `python -m pytest -q` failed because `/usr/bin/python3` has no pytest module. No unrelated virtualenv used.
- GitHub main latest combined commit status returned empty checks. PR #14 is DRAFT/unmerged. Current local continuation is not included in PR #14 or main.
- Render CMS recent logs had 30-second heartbeat pongs, but database reports DEGRADED and latest persisted event 28-Nov. Do not treat these as conflicting evidence; report both.
- Historic detailed audit sources retained in repository:
  - `BINANCE_SQUARE_W2E_MASTER_CODE_AUDIT.md` (detailed dated findings and sections)
  - `PROJECT_CONTEXT.md` (continuation context)
  - `MODULES_11_21_GAP_REGISTER.md` (older/overlapping module gap ledger; verify latest override before relying)
  - `Binance_Square_W2E_20x_LOCKED_Architecture.md` (locked logical architecture)
  - `ONCHAIN_INTELLIGENCE.md`, `ONCHAIN_MAPPING_SOURCE_MATRIX_REVIEW_2026-11-26.md`, Module 14 policy/source audits and announcement pipeline docs.
- This file supersedes older workflow order/continuation ambiguity, but does not delete or rewrite the historical detailed audit. Future work must update this document with timestamp, SHA, proof and changed statuses when a gate is actually accepted.


## 11. Phase 0.1 — preserved baseline and branch divergence (2026-11-29)

### 11.1 Preservation evidence

- Repository: /tmp/binance-w2e-continuation
- Branch: work/module9-continuation-local
- HEAD: 536dd352c98333a152de8f2c15ebff3c112bc947
- Worktree: 52 modified tracked paths, 24 untracked paths, 0 staged paths.
- Snapshot directory: /tmp/binance-w2e-phase0-snapshot-2026-11-29
- Snapshot includes worktree-manifest.json, tracked-working-diff.patch, and changed-and-untracked-files.tar.gz.
- Snapshot coverage: 76/76 modified/untracked paths, 0 sensitive-name exclusions.
- Snapshot artifact SHA-256:
  - manifest: 0b1b78ce5edb0b031076f692133b4d117bf5051e49c5d928d08368764e8d411d
  - tracked diff patch: fa2ac005095fe496a006335f11a92b67fab27f7d94304d222726e7f16cf90f30
  - changed/untracked archive: b105fd5261c2850a047b6021858362993a7704985af10b3c664ce49069ab2968
- git diff --check: PASS.
- Post-snapshot git status: unchanged at 52 modified, 24 untracked, 0 staged.
- No project source file was edited in Phase 0.1. Explicit remote fetch created local-only refs/audit/* references; no GitHub branch, PR, or commit was written.

### 11.2 Exact fetched remote refs

| Ref | SHA | Date | Meaning |
|---|---|---|---|
| refs/audit/main | 641c28d88c00c132a414801d07ac7b0a3f720f8c | 2026-11-29 | GitHub default branch |
| refs/audit/work-module9 | 536dd352c98333a152de8f2c15ebff3c112bc947 | 2026-11-28 | exact match for local committed HEAD |
| refs/audit/layer1-module9 | 34bbe5b959ea6196b750529e67129af8c68b7590 | 2026-11-27 | Module 9 branch |
| refs/audit/cms-feature | 9f91646a398d95765072b300c462987f4350fc5e | 2026-11-25 | CMS worker feature branch |
| refs/audit/pr12 | f7e6fc511e146b6bfb6f25afb0009c369d8afd4a | 2026-11-11 | PR #12 head |
| refs/audit/pr13 | 3afed37192b66c57aba2f17ba841a84a60227cda | 2026-11-12 | PR #13 head |
| refs/audit/pr14 | 34bbe5b959ea6196b750529e67129af8c68b7590 | 2026-11-27 | PR #14 head |

### 11.3 Commit and file divergence

Important: git merge-base reports NO COMMON ANCESTOR between main and each of work-module9, layer1-module9, cms-feature, PR #12, PR #13 and PR #14. Therefore git rev-list --left-right --count values below are counts of commits unique to each unrelated history, NOT conventional ahead/behind counts:

| Remote ref | Commits unique to local HEAD history | Commits unique to remote history | Remote tree paths changed vs local HEAD | Overlap with 52 dirty tracked paths |
|---|---:|---:|---:|---:|
| main | 734 | 14 | 147 | 51 |
| work-module9 | 0 | 0 | 0 | 0 |
| layer1-module9 | 2 | 0 | 23 | 20 |
| cms-feature | 297 | 68 | 160 | 51 |
| PR #12 | 287 | 0 | 132 | 51 |
| PR #13 | 265 | 0 | 129 | 50 |
| PR #14 | 2 | 0 | 23 | 20 |

Important interpretation:
- work/module9-continuation-local is the exact committed base for the current local continuation. The 52 modifications and 24 untracked files are still uncommitted and not in that remote branch.
- main is not a safe merge/checkout target: it has no common ancestor with local HEAD. The rev-list comparison counts 734 commits unique to local history and 14 unique to main history; these are not ahead/behind counts. The direct tree comparison has 147 changed paths. Of the 52 locally modified tracked paths, 48 do not exist in the current main tree; the other 4 exist but their local working contents differ. Path overlap does not mean compatible history.
- PR #14 / layer1-module9 is the nearest older Module 9 stack. It has no common ancestor with main; relative to local HEAD its own history contains 2 unique commits and local HEAD contains 0 additional commits not in that PR head, but the two trees still differ in 23 committed paths. All 52 dirty local tracked files differ from the PR #14 tree. PR #14 is not the complete current local state.
- PR #12, PR #13 and the CMS feature branch also have no common ancestor with main. They are separate historical stacks, not interchangeable bases. Their path inventories omit many local files and/or contain distinct code.
- All 24 untracked local paths have no same-path tracked counterpart in any of the seven fetched refs. They must be reviewed and preserved as local-only additions.
- No branch has been selected as a merge target. No cherry-pick, merge, rebase, checkout, reset, clean, stash, stage, commit or push was performed.

### 11.4 Main workflow risk reconfirmed from fetched GitHub tree

Current main:.github/workflows/run_bot.yml:
- scheduled every five minutes and manually dispatchable;
- PR event runs isolated tests, but non-PR events enter run-agent;
- run-agent has contents: write and actions: write;
- uses GITHUB_TOKEN for checkout and passes GH_TOKEN;
- sets DRY_RUN=1 but does not independently set PUBLISHER_ENABLED=0;
- executes python main.py on schedule/manual event.

This is a fail-closed workflow/authorization gap, not evidence that a live Square post occurred. Do not activate or dispatch this workflow. Phase 1 remains blocked until a separate, independently enforced publisher kill switch and least-privilege GitHub permissions are verified on the canonical branch.

### 11.5 Phase 0.1 exit criteria

- [x] Dirty local worktree fingerprinted before any code mutation.
- [x] All 76 modified/untracked paths archived with SHA-256 manifest.
- [x] Local-only audit refs fetched for main, Module 9, CMS and PR #12–#14.
- [x] Commit counts and path-level divergence compared.
- [x] Worktree remained unchanged; whitespace check passed.
- [x] Path-level ownership/reconciliation matrix and interim continuation-base decision (Phase 0.2).
- [x] Runtime/test dependency and environment ownership inventory (Phase 0.3 audit).
- [ ] Resolve dependency version mismatch and establish a reproducible supported runtime (Phase 0.3 acceptance).

Phase 0.1 is complete. Project remains NO-GO. The next safe work is read-only Phase 0.2 classification; no code or database mutation is authorized by this record.


## 12. Phase 0.2 — path ownership and continuation-base classification (2026-11-29)

### 12.1 Complete path-level matrix

- Full 76-path matrix: /tmp/binance-w2e-phase0-snapshot-2026-11-29/phase0.2-path-ownership-matrix.tsv
- Matrix SHA-256: e29c682ba285e356aa5cc633c9e5cd3fbeb1e01a6233e6abc05a87d91a7cc859
- Every row records path, modified/untracked state, subsystem owner, worktree SHA-256, which fetched refs contain the same path, and whether any remote blob is byte-identical to the current worktree file.
- 76/76 rows classified; no path was silently dropped.
- 52 modified tracked files and 24 untracked files. No changed local file is byte-identical to any checked remote branch tree; this is expected for modified working files and does not imply every remote base is semantically unrelated.
- The exact remote work-module9 branch contains all 52 modified tracked paths at the committed base; it contains none of the 24 new untracked paths. The current worktree modifications/additions are therefore local-only work layered on that exact remote base.

### 12.2 Subsystem ownership counts

| Subsystem / owner | Paths |
|---|---:|
| CI/workflow safety | 3 |
| Project audit/context documentation | 13 |
| Module 9 / on-chain implementation | 9 |
| Module 9 / PostgreSQL tests | 16 |
| Module 9 / on-chain schema | 3 |
| Module 21 / publication recovery | 9 |
| Module 21 / publishing tests | 8 |
| Module 21 / publication schema | 4 |
| Modules 17–20 / content-image tests | 3 |
| Operational audit/recovery tooling | 5 |
| Runtime dependency manifests | 2 |
| Shared test infrastructure | 1 |
| **Total** | **76** |

The path matrix is the authoritative complete list. This ownership classification is a routing aid, not permission to modify a subsystem or approve its policy.

### 12.3 Remote path presence

| Ref | Dirty tracked paths with same path | Untracked paths with same path |
|---|---:|---:|
| GitHub main | 4 | 0 |
| work/module9-continuation-local | 52 | 0 |
| layer-1/module9-onchain-continuation | 52 | 0 |
| CMS feature branch | 8 | 0 |
| PR #12 head | 8 | 0 |
| PR #13 head | 27 | 0 |
| PR #14 head | 52 | 0 |

The four main-tree path matches are not identical to the current worktree contents. The other 48 modified tracked paths do not exist in the current main tree. All 24 untracked additions are absent by path from all seven fetched refs. PR #14 contains the 52 base paths, but not the current modified file contents or the 24 untracked additions.

### 12.4 Architecture and context authority

- Re-read the locked architecture specification, beginning with its lock declaration and 21-module scope. It explicitly says architecture is a target design baseline, not implementation proof; the module scope, hard invariants and engineering rules cannot be silently changed. A discovered impossibility/contradiction requires a versioned change proposal and explicit approval.
- The architecture's modular-monolith preference and no-duplicate-authority rules remain in force. No redesign or service split is proposed by this continuation.
- The first override in PROJECT_CONTEXT.md still reports the 27-Nov HEAD 34bbe5b... and 15 modified paths. That is stale relative to the later dated Section 393 in BINANCE_SQUARE_W2E_MASTER_CODE_AUDIT.md, which records HEAD 536dd352... and the 52 modified / 23 untracked baseline. Use the latest dated audit section plus the freshly captured Phase 0.1 manifest as current state; do not treat the stale top override as current.
- The backbone is the current operational continuation index. The detailed audit, locked architecture and historical context remain source documents; their history is preserved and not rewritten here.

### 12.5 Continuation-base decision (read-only)

- **Interim development base:** keep working in the existing local worktree on work/module9-continuation-local, whose committed HEAD exactly matches the remote branch at 536dd352c98333a152de8f2c15ebff3c112bc947.
- **Not selected:** GitHub main as merge/checkout target; PR #12/#13 or CMS feature branch as target; PR #14 as complete current state.
- **Release/canonical integration target:** UNDECIDED. The interim base decision only avoids discarding or misplacing the current work. It does not authorize creating a release branch, changing a branch ref, opening/updating a PR, staging, committing, pushing, rebasing, merging or deploying.
- Why no merge is safe now: main and all checked feature/PR refs have unrelated histories; main omits most local path inventory; PR #14 is a distinct history and lacks all current uncommitted changes; the untracked files have no remote counterpart; the locked architecture requires controlled change proposals and exact evidence. Never use --allow-unrelated-histories as a shortcut.
- Continue read-only Phase 0.3 on the existing worktree. A human decision is required before any future branch canonicalization or remote Git write, not before further local/read-only verification.

### 12.6 Phase 0.2 exit criteria

- [x] All 76 changed/untracked paths have explicit subsystem ownership.
- [x] Path presence and exact content identity checked against main, work branch, Module 9 branch, CMS branch and PR #12–#14.
- [x] Locked architecture and latest audit/context checkpoint conflict identified.
- [x] Interim continuation base selected without branch mutation.
- [x] Release/integration target explicitly left undecided rather than guessed.
- [ ] Phase 0.3 runtime/test dependency reproducibility and environment ownership.

Phase 0.2 is complete. Overall project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


## 13. Phase 0.3 — runtime, dependency and environment ownership audit (2026-11-29)

### 13.1 Runtime inventory

- System interpreter: Python 3.11.2.
- Full-test interpreter: /tmp/binance-fulltest-venv/bin/python, Python 3.11.2.
- Full-test virtualenv is outside the repository. Historical full-suite command also requires external PYTHONPATH=/tmp/binance-w2e-test-deps:.; this external directory contains Pillow 13.0.0 and psycopg 3.3.9 distributions. It is not a reproducible dependency artifact checked into the repository.
- Static AST import inventory for main.py, image_engine.py, layer1 top-level modules and scripts identified non-stdlib top-level dependencies PIL, cryptography and psycopg. All three import successfully in the full-test venv.
- Full-test venv pip check reports no broken installed-package metadata dependencies. This does not validate the repository's explicit version constraints.
- The repository test suite is run with unittest. pytest is not installed in the full-test venv; no pytest dependency/configuration is declared. Do not interpret that as a test failure.

### 13.2 Manifest and reproducibility findings

- Only two Python dependency manifests exist in the current worktree:
  - requirements-announcement-importer.txt: psycopg[binary]>=3.2,<4 and cryptography>=42,<47.
  - requirements-onchain-postgres.txt: includes the above and Pillow>=10,<13.
- No root requirements.txt, requirements-dev.txt, pyproject.toml, setup.py, setup.cfg, Pipfile, poetry.lock, uv.lock, tox.ini, pytest.ini, package.json or package lockfile is present in this worktree.
- The main GitHub workflow on refs/audit/main installs Pillow without a version bound. The manual provider-verification workflow also installs unpinned Pillow and uses mutable checkout/setup-python tags and ubuntu-latest. The media recovery workflow is better constrained: Ubuntu 24.04, immutable checkout/setup-python commit pins, credentials not persisted, and installs the optional on-chain requirements file.
- **Confirmed version mismatch:** current full-test venv has Pillow 13.0.0, while requirements-onchain-postgres.txt explicitly requires Pillow >=10,<13. This environment therefore does not satisfy the declared optional runtime dependency constraint, even though pip check passes. psycopg 3.3.9 satisfies >=3.2,<4; cryptography 46.0.7 satisfies >=42,<47.
- Historical 1,472-test full-suite result is valid as an observation of that exact test environment, but does not prove the declared Pillow constraint or a clean reproducible install. Do not call dependency reproducibility accepted until this mismatch and lock/pinning strategy are resolved.

### 13.3 Environment ownership and safe-target preflight (no connection made)

- The context-referenced file /tmp/binance-deepseek-verify/.env exists, owned by root, mode 0600. Its only key names are TEST_POSTGRES_DSN and TEST_POSTGRES_ALLOWED_HOST. Values were not printed or persisted.
- In-process, non-connecting parse established: DSN is non-empty; database name is binance_onchain_test; configured host exactly matches TEST_POSTGRES_ALLOWED_HOST; channel_binding=require; no hostaddr/service override.
- **TLS guard mismatch:** the DSN file currently specifies sslmode=require. The shared remote PostgreSQL target guard requires sslmode=verify-full (plus channel_binding=require and the OS CA bundle). Therefore the file's DSN must not be used unchanged for a new guarded remote test. Section 392 previously succeeded only after a process-local strict verify-full + OS CA override. The .env file was not edited and no DB connection was made in Phase 0.3.
- This file is a disposable-test connection source only; it does not contain the production POSTGRES_DSN, Square key, media-ticket encryption key, DeepSeek key or Cloudflare credentials.
- Workflow references to GitHub secrets/variables were inspected in source, but their existence/value/configuration in GitHub settings was not verifiable through the available read-only GitHub actions. Treat them as NOT VERIFIED; never paste secret values into chat.

### 13.4 Phase 0.3 disposition

- [x] Python runtimes and test interpreter identified.
- [x] Current third-party imports and installed versions identified.
- [x] All dependency manifests/lockfiles inventoried.
- [x] Test environment and external PYTHONPATH dependency identified.
- [x] Disposable environment file owner/mode/key names and target metadata inspected without revealing values.
- [x] Strict TLS requirement compared with the current env-file DSN.
- [x] Pillow constraint reconciled by creating a clean environment from requirements-onchain-postgres.txt; the legacy full-test venv remains out-of-spec and is no longer the preferred runner.
- [x] All non-stdlib imports found across source/tests are covered by the optional requirements manifests and install successfully in a clean Python 3.11 environment.
- [ ] Pinned lockfile/hash strategy established for deterministic installs.
- [ ] GitHub Actions secret/variable presence verified by an authorized owner through platform settings.

Phase 0.3 audit is complete; its acceptance criteria are not. No dependency was installed, no requirements file changed, no environment file was modified, and no database connection was made. Continue with read-only Phase 1.1 while keeping dependency reproducibility as an explicit release blocker.


## 14. Phase 1.1 — default-main workflow and publisher safety audit (2026-11-29)

### 14.1 Exact default-main workflow

Audited the fetched GitHub default branch at SHA 641c28d88c00c132a414801d07ac7b0a3f720f8c, specifically .github/workflows/run_bot.yml and the exact main.py/image_engine.py blobs.

- The active workflow is .github/workflows/run_bot.yml. A second copy exists at github/workflows/run_bot.yml, but that directory is not GitHub Actions' active workflow directory.
- Triggers: cron every five minutes and workflow_dispatch. Pull requests run a separate test job; schedule/manual events run run-agent.
- run-agent has contents: write and actions: write.
- It checks out with GITHUB_TOKEN and passes the same token as GH_TOKEN to the application.
- It uses mutable actions/checkout@v4 and actions/setup-python@v5 and ubuntu-latest.
- It installs Pillow without a version bound.
- It passes GEMINI_API_KEY, SQUARE_API_KEY and GH_TOKEN; sets LIVE_MARKET_DATA=1 and DRY_RUN=1. It does not set PUBLISHER_ENABLED=0, and default-main main.py has no independent PUBLISHER_ENABLED control.
- No workflow was dispatched and no provider, Binance, GitHub write or publication request was made during this audit.

### 14.2 Verified default-main behavior and risks

1. **No independent publisher kill switch.** Default-main Config reads DRY_RUN only. PostPublisher.publish skips the Square POST when DRY_RUN is true, but if DRY_RUN is false it can call the Square content/add endpoint using SQUARE_API_KEY. There is no separate PUBLISHER_ENABLED gate in that code version.

2. **Dry-run is not side-effect-free.** Default-main _generate_image_list does skip image generation and Binance media upload when DRY_RUN is true. PostPublisher.publish also skips the Square POST, but it writes a local post/SQLite record. The caller then appends to published_posts.jsonl and invokes _try_git_push. The workflow supplies GH_TOKEN and contents:write, so a scheduled/manual DRY_RUN run can still commit and push post-history/posts artifacts. _retry_pending_push is also called before scanning and may push pending history. This is a repository write even though no Square post is sent.

3. **Credential persistence risk in Git helpers.** Default-main main.py _try_git_push sets origin to a token-bearing HTTPS URL before git push and does not restore the previous URL in the inspected path. Default-main image_engine.py _git_push_image also writes a token-bearing URL using git remote set-url. This can persist credentials in .git/config. The current work branch has a separate implementation using ephemeral Git HTTP extra-header configuration and explicit branch/ref checks; its security tests assert that remote set-url is never used.

4. **Persistence guard fails open.** Default-main _verify_persistence_integrity returns True on timeout/unexpected exceptions in several branches, despite its fail-closed comment. _check_jsonl_cooldown also returns False on unexpected errors. A history integrity/cooldown failure can therefore permit the pipeline to continue instead of blocking.

5. **Static asset-list fallback violates the locked architecture.** Default-main _get_binance_listed falls back to a large hard-coded symbol set if exchangeInfo is unavailable. This can treat an unverified/stale asset universe as acceptable. The committed work-module9 implementation instead requires a complete, schema-validated, fresh official exchangeInfo snapshot with explicit Spot permissions and does not contain that static fallback.

6. **Provider cost is still possible in dry-run.** The default-main workflow supplies GEMINI_API_KEY and LIVE_MARKET_DATA=1. The run_once path performs research/content generation before the publisher dry-run branch, so DRY_RUN prevents Square publication but does not establish a zero-provider-cost run. Actual secret presence, workflow executions and spend were not verified.

### 14.3 Safer controls verified on the separate work branch

The remote branch work/module9-continuation-local at SHA 536dd352c98333a152de8f2c15ebff3c112bc947 contains materially stronger controls:

- Config parses PUBLISHER_ENABLED with default false and rejects live mode unless explicitly enabled.
- PostPublisher refuses before authorization/network when publisher_enabled is false.
- The media-upload entry point independently requires publisher_enabled.
- .github/workflows/run_bot.yml has contents: read only, persist-credentials: false, DRY_RUN=1, PUBLISHER_ENABLED=0, no GH_TOKEN environment variable, and an explicit PostgreSQL-backend/DSN presence check that exits rather than falling back to ephemeral SQLite.
- The workflow file is tracked at the exact remote work-module9 HEAD; it is not a dirty local-only change.
- The committed work-module9 _get_binance_listed validates the complete official Binance exchangeInfo schema, serverTime freshness, trading status, quote allowlist and Spot permission; no static symbol fallback was found.
- The committed work-module9 Git history push path refuses main/detached/unknown branches, requires exact workflow-ref allowlisting in GitHub Actions, uses an ephemeral HTTP extra-header for authentication, and avoids mutating origin URL. Tests in tests/test_git_push_security.py enforce these boundaries.
- The committed work-module9 persistence-integrity guard validates local/committed JSONL history and returns false on Git, timeout, parsing or unexpected errors rather than fail-open.

These controls exist on the work branch, not on default main. The work branch is not the default branch, and its relationship to main is highly divergent (734 local-only commits and 14 main-only commits from the Phase 0.1 comparison). Do not merge the entire branch or assume these controls are active on the default branch.

### 14.4 Focused local regression evidence

Ran against the current preserved worktree using the existing full-test venv and external test dependency path. All tests were local/mocked or used temporary Git repositories; no live remote, provider or database operation:

- Publisher kill-switch/config/no-network tests: 3 passed.
- Git push security suite: 16 passed.
- Persistence integrity suite: 11 passed.
- Combined selected tests: **30 passed, 0 failures/errors**.
- git diff --check: PASS.
- Post-test worktree unchanged: 52 modified tracked paths, 24 untracked paths, 0 staged paths.

This is focused local test evidence, not hosted GitHub CI or production acceptance.

### 14.5 Phase 1.1 disposition and human gate

- Default-main remains **NO-GO** for live publishing or autonomous write-enabled scheduled operation.
- The safer workflow and publisher guards on work/module9 are not active on default main.
- A safe integration strategy is not a routine merge: main and work/module9 have 734/14 commit divergence, 48 of the 52 dirty tracked paths are absent from main, and 24 untracked additions are local-only.
- No branch protection change, PR creation/update, branch ref mutation, cherry-pick, merge, rebase, push, workflow dispatch, secret change, deployment or publication was performed.
- **Human approval is required before any integration/write to main.** The decision must specify whether to prepare a minimal reviewed safety-only PR/port or to authorize a broader branch-integration plan. Do not push the full work branch to main by default.
- Until that decision, continue only with local/read-only audits and tests. Phase 0.3 dependency/TLS blockers remain open.

Phase 1.1 read-only audit is complete. Overall project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 14.6 Expanded repository-lineage check

A direct git merge-base check was run for default main against every fetched work/PR/CMS ref:

| Compared ref | Common ancestor with main? | Direct tree comparison |
|---|---|---|
| work/module9-continuation-local | NO | 147 files changed; 75,055 insertions; 2,396 deletions |
| layer-1/module9-onchain-continuation | NO | 146 files changed; 68,784 insertions; 2,396 deletions |
| feature/binance-cms-announcement-worker | NO | 42 files changed; 7,097 insertions; 816 deletions |
| PR #12 head | NO | 28 files changed; 7,686 insertions; 1,013 deletions |
| PR #13 head | NO | 52 files changed; 17,140 insertions; 1,014 deletions |
| PR #14 head | NO | 146 files changed; 68,784 insertions; 2,396 deletions |

Because these histories have no common ancestor, rev-list left/right counts are counts of commits unique to each history, not normal branch ahead/behind metrics. A routine PR/merge from any of these refs into main is not a safe integration mechanism. Any future main update must be a separately reviewed port onto a branch created from main, with only explicitly selected files/changes, followed by branch-specific tests and human approval. Do not use --allow-unrelated-histories, force-push, or merge an entire feature history.


## 15. Phase 0.3 — clean declared-dependency environment and full regression (2026-11-29)

### 15.1 Clean environment created outside the repository

- New isolated venv: /tmp/binance-w2e-declared-venv
- Python: 3.11.2
- Installed from the repository's existing requirements-onchain-postgres.txt only; no source or requirements file was changed.
- Resolved packages:
  - Pillow 12.3.0 (satisfies >=10,<13)
  - psycopg 3.3.9 (satisfies >=3.2,<4)
  - cryptography 46.0.7 (satisfies >=42,<47)
  - psycopg-binary 3.3.9
  - cffi 2.1.1
  - pycparser 3.12
  - typing_extensions 4.16.0
- pip check: PASS, no broken requirements.
- Static AST import inventory across all repository Python source and tests found only three non-stdlib top-level dependencies: PIL, cryptography and psycopg. All are covered by the existing requirements manifests.
- Exact resolved environment snapshot: /tmp/binance-w2e-phase0-snapshot-2026-11-29/declared-venv-pip-freeze.txt
- Freeze SHA-256: ba0947eb679622ec9f8a70498b0406d5e8664f786cc0f715e0e85095b70afe9c
- The older /tmp/binance-fulltest-venv still has Pillow 13.0.0 and does not satisfy the declared <13 constraint. Do not use that legacy venv for future dependency-constrained acceptance; use /tmp/binance-w2e-declared-venv.

### 15.2 Full local regression in the clean environment

Command:
env -u TEST_POSTGRES_DSN -u TEST_POSTGRES_ALLOWED_HOST PYTHONPATH=. /tmp/binance-w2e-declared-venv/bin/python -m unittest discover -s tests -p 'test_*.py' -q

Result: **1,472 tests, 0 failures, 0 errors, 78 skipped**, 114.566 seconds, exit code 0.

- The 78 skips are PostgreSQL runtime/integration tests intentionally excluded because TEST_POSTGRES_DSN and TEST_POSTGRES_ALLOWED_HOST were removed from the process environment.
- This is a clean declared-dependency local regression, not live PostgreSQL acceptance. The separately guarded disposable DB acceptance remains the 121-pass result recorded in Section 392.
- No production/disposable database connection was made during this full-suite run. No live provider request, media upload, Square publication, Git remote write or workflow dispatch was performed.
- compileall for main.py, image_engine.py, layer1, scripts and tests: PASS.
- git diff --check: PASS.
- Worktree after tests: 52 modified tracked paths, 24 untracked paths, 0 staged paths. No source path was changed by the test run.

### 15.3 Updated Phase 0.3 disposition

- [x] Fresh Python 3.11 environment installs from the existing declared optional runtime manifest.
- [x] All repository Python source/test non-stdlib imports are covered by declared requirements.
- [x] Version constraints are satisfied in the new clean environment.
- [x] Full local suite passes in that clean environment.
- [ ] A committed, hash-pinned lockfile/complete install strategy is still absent.
- [ ] The current disposable .env DSN still uses sslmode=require and must not be used unchanged with the strict remote test guard; process-local verify-full + OS CA override is required for future DB tests.
- [ ] GitHub Actions secret/variable existence remains unverified.

Phase 0.3 dependency acceptance is **PASS for the existing requirements-onchain-postgres.txt clean install and local regression**, but overall environment/release readiness remains partial because lockfile, strict DSN handling and GitHub secret/variable verification remain open.


## 16. Phase 1.2 — scheduled workflow dependency alignment (2026-11-29)

### 16.1 Change made locally on the existing work branch

The worktree .github/workflows/run_bot.yml previously installed Pillow unpinned, then installed requirements-announcement-importer.txt separately. That left the scheduled agent outside the Pillow <13 constraint declared by requirements-onchain-postgres.txt.

Changed only the local worktree:
- Removed separate unpinned pip install Pillow.
- Removed direct pip install -r requirements-announcement-importer.txt.
- Replaced both with pip install -r requirements-onchain-postgres.txt.
- The existing full manifest already includes requirements-announcement-importer.txt and Pillow>=10,<13, so it installs the complete discovered Python runtime dependency set consistently.
- Updated tests/test_module4_announcement_importer.py to assert the scheduled workflow installs the complete manifest, that the manifest includes the importer requirements, and that the Pillow upper bound is preserved.

### 16.2 TDD evidence

- RED: updated the dependency contract test first; it failed because the workflow did not install requirements-onchain-postgres.txt.
- GREEN: changed the workflow install step; both AnnouncementImporterDependencyTests passed.
- Full regression after the change, using /tmp/binance-w2e-declared-venv and with PostgreSQL DSN/allowlist unset: **1,472 tests, 0 failures, 0 errors, 78 skipped**, 116.154 seconds.
- Workflow YAML parse using system PyYAML 6.0.3: PASS; job name run-agent.
- compileall: PASS.
- git diff --check: PASS.
- No database, provider, Binance media or Square call was made. No GitHub workflow was dispatched.

### 16.3 Snapshot after the local change

- Snapshot directory: /tmp/binance-w2e-phase1.2-snapshot-2026-11-29
- Coverage: 54 modified tracked paths + 24 untracked paths = 78 files; 0 sensitive-name exclusions; 0 staged paths.
- worktree-manifest.json SHA-256: 0f5cfb55eeff42fa06f8b397f246e93dae05526b2a04344933f3041aed66ea1a
- tracked-working-diff.patch SHA-256: 5bf8d8267936c54013e39651eb5562d5cd938a67a5a3ebe967ad1b7a7044581a
- changed-and-untracked-files.tar.gz SHA-256: e26ba083760b128479287b75952d11c90afde5dbc71121002aaa52c334f27db5

### 16.4 Scope and deployment status

- This workflow dependency change is LOCAL and UNCOMMITTED. The fetched GitHub work/module9 remote ref at 536dd352... has not been updated. Default main is also untouched.
- This change improves the worktree's scheduled workflow dependency contract; it does not make that workflow active on the default branch and does not fix default-main's separate unpinned Pillow workflow.
- The worktree now has 54 modified tracked files, 24 untracked files and 0 staged files. Existing project changes remain preserved.
- No commit, push, PR, branch mutation, deployment, secret mutation, workflow dispatch, migration or live publication was performed.

Phase 1.2 local dependency alignment is complete. Phase 1.3 cannot integrate the safe worktree into main by routine merge because there is no common ancestor. A human decision is required before creating a main-based port workspace or making any remote write.


## 17. Phase 1.3 — isolated main-based publisher safety port (2026-11-29)

### 17.1 Approval and isolation

- User explicitly approved preparing a minimal publisher-safety port on the exact current GitHub main SHA, in an isolated workspace, without push, merge, deployment or live publishing.
- Workspace: /tmp/binance-main-safety-port
- Base HEAD: 641c28d88c00c132a414801d07ac7b0a3f720f8c (verified exact).
- Workspace is a detached Git worktree. No branch was created or changed. Original dirty worktree remains on work/module9-continuation-local at 536dd352c98333a152de8f2c15ebff3c112bc947.
- Original worktree remained 54 modified tracked paths, 24 untracked paths, 0 staged paths after this work. No original source files were changed by the isolated port.

### 17.2 Minimal safety changes prepared

1. Add Config.publisher_enabled from PUBLISHER_ENABLED; default false.
2. PostPublisher.publish blocks immediately if publisher_enabled is false, before Square network calls, draft/local file writes or DB publication writes.
3. _generate_image_list blocks image generation and Binance media upload while publisher_enabled is false.
4. run_once skips publication JSONL/history and analytics writes while publisher_enabled is false.
5. _try_git_push and _retry_pending_push both require GIT_HISTORY_PUSH_ENABLED=1; default false and checked before token lookup or Git subprocess.
6. run-agent workflow permission reduced to contents:read; actions:write removed.
7. checkout sets persist-credentials:false and removes explicit token override/fetch-depth.
8. Remove SQUARE_API_KEY and GH_TOKEN from the scheduled workflow environment.
9. Explicit workflow flags DRY_RUN=1, PUBLISHER_ENABLED=0, GIT_HISTORY_PUSH_ENABLED=0.
10. Add tests/test_publisher_kill_switch.py; update existing image safety tests to specify publisher_enabled explicitly when exercising the live-image path.

### 17.3 TDD and verification

- RED: all 7 newly added kill-switch/workflow tests failed against unmodified main, with expected failures for missing Config flag, publisher/image guards, Git-history guard and workflow permissions.
- GREEN: after the minimum code/workflow changes, all 7 new tests passed.
- Existing dry-run tests updated to specify publisher_enabled=True for the dry-run and mocked live-image paths.
- Final isolated workspace suite: **10 passed, 0 failures, 0 errors**.
- Python compileall main.py/tests: PASS.
- GitHub Actions YAML parse and exact run-agent permissions assertion: PASS (contents:read only).
- git diff --check: PASS.
- Reverse patch applicability check: PASS.

### 17.4 Patch artifact and exact identity

- Patch: /tmp/binance-main-safety-port.patch
- Patch SHA-256: f972a143540cfc28c8a08e3a4b5575a14cbf12ddd689e0bba12a97cf06fd6f1a
- Patch size: 227 lines / 10,023 bytes.
- Review report: /tmp/binance-main-safety-port-report.md
- Report SHA-256: 4b62aa1629b2045dadad491d48dc96cee9c113103ed858c36eef8cc1b3921e2f
- Modified tracked files in isolated workspace: .github/workflows/run_bot.yml, main.py, tests/test_main_dry_run_safety.py.
- New untracked test: tests/test_publisher_kill_switch.py.
- No commit or push. GitHub main remains at the audited SHA.

### 17.5 Explicit limitations

- This is a narrow safety port, not production certification or a complete merge of the safeguarded work branch.
- Default-main's fail-open persistence-integrity implementation is not fixed in this patch.
- If GIT_HISTORY_PUSH_ENABLED is explicitly turned on with credentials, the old token-bearing remote URL behavior remains; this workflow removes the credentials and keeps the flag off, but a future Git history-write feature needs a separate safe-auth implementation.
- Default-main's static Binance asset fallback remains.
- Workflow action versions remain mutable tags and dependency pinning/lockfile work remains open.
- Gemini/live market-data processing remains enabled in the scheduled workflow and may incur provider cost even though Square publishing/media uploads are blocked. This is not a zero-cost dry-run.
- The port does not enable Square publication. PUBLISHER_ENABLED must remain 0 until separate production authorization and operational acceptance.

### 17.6 Status and next human gate

- Phase 1.3 local safety-only port: **PREPARED / TESTED / NOT INTEGRATED**.
- Default remote main: **UNCHANGED / NO-GO**.
- Next work is review of this exact patch and decide whether to authorize a main-based PR/remote write. Any such write requires separate explicit approval naming the patch SHA and target branch/PR. Do not push or merge automatically.
- No GitHub write, PR creation/update, workflow dispatch, database connection, provider request, Binance media upload, Square publication, deployment or secret mutation occurred.

---

## 10. Change/evidence log

| Version/date | Change |
|---|---|
| 1.0 — 2026-11-29 | Created current project backbone from local source inventory, GitHub refs/PR metadata/workflow, Neon read-only schema inventory, Render service/deploy/logs and Neon CMS ledger health query. |
| 1.1 — 2026-11-29 | Completed Phase 0.1: preserved 76 changed/untracked paths, recorded SHA-256 snapshot artifacts, fetched local audit refs, and measured exact branch/path divergence. |
| 1.2 — 2026-11-29 | Completed Phase 0.2: classified all 76 paths, generated the path ownership matrix, re-read the locked architecture, identified stale context override, and selected only an interim local continuation base. |
| 1.3 — 2026-11-29 | Completed Phase 0.3 inventory: identified the test venv, missing root lock/manifests, Pillow constraint mismatch, external test dependency path, disposable DSN metadata and strict TLS mismatch. |
| 1.4 — 2026-11-29 | Completed Phase 1.1 read-only audit: traced default-main workflow, dry-run side effects, missing independent publisher gate, token-bearing Git remote URL mutation, fail-open history checks and static asset fallback; compared safer work-branch controls and ran 30 focused local safety tests. |
| 1.5 — 2026-11-29 | Expanded lineage audit: confirmed no common ancestor between main and any checked Module 9/CMS/PR refs; recorded direct tree diff sizes and corrected rev-list interpretation. |
| 1.6 — 2026-11-29 | Built a clean Python 3.11 venv from requirements-onchain-postgres.txt, recorded exact package freeze, and reran full local regression: 1,472 passed, 78 expected PostgreSQL skips. |
| 1.7 — 2026-11-29 | Aligned the local scheduled workflow to install requirements-onchain-postgres.txt; added/updated the dependency contract test using RED/GREEN, reran the full 1,472-test suite, parsed workflow YAML, and captured a new 78-file snapshot. Local-only; no remote workflow execution or Git write. |
| 1.8 — 2026-11-29 | Prepared isolated main-based publisher safety port at exact main SHA 641c28d... using TDD; 10 tests, YAML/compile/diff checks PASS. Patch SHA f972a143...; no remote write or deployment. |
| 1.9 — 2026-11-29 | Committed/pushed the approved safety-only port to a dedicated branch, opened Draft PR #16, verified hosted CI (10/10 focused tests; agent skipped), rechecked main SHA unchanged and PR merge state CLEAN, completed independent limitations review, and recorded the new evidence/next human gate. |
| 1.10 — 2026-11-29 | Independently reviewed PR #16 and prepared a local-only follow-up: add an early AGENT_ENABLED execution gate, prevent disabled publisher DB construction, gate scheduled workflow on explicit repository variable BINANCE_AGENT_ENABLED, and make CI whitespace validation inspect the actual PR diff. TDD: 6 new regression tests; isolated suite 16 passed. Not committed or pushed; PR #16 unchanged. |
| 1.11 — 2026-11-29 | With explicit user approval, committed/pushed the follow-up to the existing safety branch and updated Draft PR #16. New commit b269dc2...; hosted PR CI run 46276638558 succeeded (tests, compile, actual diff whitespace check); run-agent skipped. Reverified remote main SHA unchanged and branch/worktree clean. No merge, approval, deployment, DB/provider action or publishing. |
| 1.12 — 2026-11-29 | Continued locally on the same isolated safety branch: reproduced fail-open Git/I/O errors, hardened JSONL integrity checks and restore validation, made JSONL parsing reject corruption rather than skip it, and moved complete history loading ahead of provider scanning with a hard stop on read/parse failure. TDD suite: 30 passed; current tracked history read-only validated (232 records / 64,250 bytes). Local uncommitted patch only; no push/PR update. |
| 1.13 — 2026-11-29 | Extended fail-closed validation to reject whitespace-only nonempty history; final focused persistence suite 15 passed and full suite 31 passed. Patch SHA-256 c680a802...; current tracked history remains valid at 232 records / 64,250 bytes. Still local/uncommitted/unpushed. |
| 1.14 — 2026-11-29 | User approved the exact persistence patch. Committed and pushed to existing safety branch as d5f638662abe368388e100de88e0751077cfec1b; PR #16 body updated, remains OPEN/DRAFT/UNMERGED. Hosted PR CI run 46277628740 succeeded; dry-run-safety-tests success, run-agent skipped. Remote main remains 641c28d88c00c132a414801d07ac7b0a3f720f8c. Isolated worktree clean. No deployment, database or provider operation. |
| 1.15 — 2026-11-29 | Recovered the explicit approval for on-chain 0007 + publication 0008 on disposable binance_onchain_test; confirmed 17 migration ledger entries, exact checksums, and on-chain 0008_project_domain_association_events remains unapplied. Reproduced and cleared both historical PostgreSQL fixture errors; 70 selected real-PostgreSQL tests pass with zero skips. compileall and diff-check pass. No production DB/provider/publication/Git write. |
| 1.16 — 2026-11-29 | TDD typed media-ticket polling: provider status 2 is terminal failure, completed/pending/poll-error outcomes are distinct, per-ticket poll exceptions are counted, and recovery workflow exits nonzero on terminal/poll errors. Legacy uploader Optional[str] contract preserved. 160 related regression tests and 1 guarded PostgreSQL recovery integration test pass. No schema/migration or live provider operation. |

**End of canonical project backbone v1.18.**


## 18. Phase 1.3 — PR #16 hosted verification and independent safety review (2026-11-29)

### 18.1 Remote integration boundary

- User explicitly approved committing and pushing the exact reviewed safety patch to `safety/main-publisher-kill-switch-2026-11-29` and opening a Draft PR against `main`.
- PR: https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/16
- Branch: `safety/main-publisher-kill-switch-2026-11-29`
- Commit: `8859b094525cf52890fa6840281e62230d1d813b`
- Base `main` SHA at push and latest recheck: `641c28d88c00c132a414801d07ac7b0a3f720f8c` (unchanged).
- PR state: OPEN, DRAFT; GitHub `mergeStateStatus=CLEAN`; no reviews or approvals recorded.
- Branch worktree clean after commit. Original worktree on `work/module9-continuation-local` was not changed by the safety port.
- No merge, deployment, workflow dispatch, DB operation, secret mutation, provider request, Binance media upload or Square publication occurred.

### 18.2 Hosted CI evidence

- Workflow run: https://github.com/shehrozali6465372-ctrl/Binance-bot/actions/runs/46272155388
- Immutable tested head commit: `8859b094525cf52890fa6840281e62230d1d813b`; GitHub checked merge ref `b2fcf6a3cdda0944b800d9f43b0f13be4a25324b` based on the exact `main` SHA above.
- `dry-run-safety-tests`: SUCCESS; all 10 tests passed, compileall passed, whitespace check passed.
- `run-agent`: SKIPPED because this was a pull_request event; expected and safer than executing the scheduled agent during PR validation.
- Latest PR merge state is CLEAN, not the earlier transient UNSTABLE status. CLEAN is not review approval or production acceptance.
- Hosted runner emitted Node.js 20 deprecation warnings for `actions/checkout@v4` and `actions/setup-python@v5`; action versions remain mutable tags.

### 18.3 Independent review findings / remaining limitations

- This PR tests only the 10 focused safety tests on the main-based port. The historical 1,472-test full suite was run on the separate local worktree, not on this main-based PR commit; do not conflate the evidence.
- `PUBLISHER_ENABLED=0` blocks `PostPublisher.publish`, image generation/media upload, publication JSONL/history writes, and post analytics writes in `run_once`. It does NOT disable market scanning, announcement/research work, Gemini inference, live market-data requests (`LIVE_MARKET_DATA=1`), database initialization, `.last_scan_check` marker writes, workflow cache save, or artifact upload. Scheduled execution may still incur provider costs and local/cache/artifact writes. This is intentionally not a zero-cost/offline mode.
- The scheduled workflow still installs unpinned `Pillow`; the separate dependency-manifest alignment exists only in the dirty local worktree and is not part of this PR.
- The PR test job's checkout uses the default persisted read-only `GITHUB_TOKEN`; job permissions are read-only. The scheduled run-agent checkout explicitly disables credential persistence.
- Default-main fail-open persistence integrity, static Binance asset fallback, safe token handling if Git history writes are ever re-enabled, action SHA pinning, and full dependency lock/pinning remain unresolved.
- No PostgreSQL integration tests or production operational acceptance were run as part of PR #16.

### 18.4 Current release decision and next gate

- PR #16: **OPEN / DRAFT / HOSTED SAFETY CI PASS / NOT REVIEW-APPROVED / NOT MERGED**.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.
- Do not convert to ready-for-review, approve, merge, or deploy automatically. Human review must decide whether this narrow safety-only patch is acceptable despite the explicitly documented provider-cost and persistence limitations. Any follow-up code changes require a separate scoped review and updated tests.

---


## 19. Phase 1.4 — independent review follow-up fixes (2026-11-29)

### 19.1 Findings addressed locally

- Added `Config.agent_enabled`, controlled by `AGENT_ENABLED` (default `1` to preserve existing direct/local behavior). `run_once`, `main`, and `main_loop` now return before scanner/provider/database construction when disabled.
- Added an explicit workflow activation boundary: `run-agent` executes only when repository variable `BINANCE_AGENT_ENABLED` is exactly `true`. The workflow passes that value into `AGENT_ENABLED`; unset/default means the scheduled agent job is skipped entirely. This prevents routine cron runs from installing dependencies or calling market/Gemini providers unless an owner explicitly enables the repository variable.
- `PostPublisher` no longer eagerly creates a database when publisher is disabled. Its database property initializes lazily only if the pipeline explicitly needs tracking DB access; normal enabled-publisher behavior remains eager. The top-level agent-disabled path exits before the main pipeline's own DB construction.
- CI whitespace validation now fetches full history and runs `git diff --check "${BASE_SHA}...HEAD"` using the PR base SHA, rather than checking an empty clean working-tree diff.

### 19.2 TDD and verification evidence

- RED: added tests first; confirmed missing `agent_enabled`, disabled-agent early return, disabled-publisher DB side effect, and ineffective workflow diff check failed against the previous PR branch state.
- GREEN: after implementation, isolated workspace `python -m unittest discover -s tests -v`: **16 passed, 0 failures, 0 errors**.
- `python -m compileall -q main.py tests`: PASS.
- PyYAML parse of `.github/workflows/run_bot.yml`: PASS; `run-agent` condition parsed as `github.event_name != 'pull_request' && vars.BINANCE_AGENT_ENABLED == 'true'`.
- `git diff --check`: PASS.
- Changed files in isolated workspace: `.github/workflows/run_bot.yml`, `main.py`, `tests/test_publisher_kill_switch.py` (89 insertions, 5 deletions at verification).
- Isolated branch remains `safety/main-publisher-kill-switch-2026-11-29` at prior commit `8859b094525cf52890fa6840281e62230d1d813b`, with these follow-up changes uncommitted. PR #16 remains unchanged.
- Original dirty worktree `work/module9-continuation-local` was not modified by this implementation. Only this canonical backbone document was updated there; its existing dirty/untracked project files were preserved.

### 19.3 Remaining blockers and boundaries

- These fixes are **LOCAL ONLY / NOT HOSTED VERIFIED**. They have not been committed, pushed, or added to PR #16; GitHub main and PR #16 remain unchanged.
- `BINANCE_AGENT_ENABLED=true` is a deliberate operator activation and can incur live market-data/Gemini costs because `LIVE_MARKET_DATA=1` remains configured. Publisher and Git history writes remain independently disabled (`PUBLISHER_ENABLED=0`, `GIT_HISTORY_PUSH_ENABLED=0`).
- Workflow cache save and artifact upload are skipped when the `run-agent` job itself is skipped; when explicitly activated, those workflow actions still operate.
- Existing fail-open persistence-integrity behavior remains a separate release blocker for any future live publishing. No fix for it is included here.
- No database operation, provider request, media upload, Square publication, deployment, GitHub write, commit, push, approval or merge was performed during this follow-up.

### 19.4 Current decision

- Local follow-up patch: **IMPLEMENTED / TESTED / NOT COMMITTED**.
- PR #16: **OPEN / DRAFT / UNCHANGED** pending explicit approval to update the remote branch.
- Default `main`: **UNCHANGED**.
- Project: **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


## 20. Phase 1.5 — approved follow-up pushed and hosted verification (2026-11-29)

### 20.1 Approved remote change

- User explicitly approved pushing the exact isolated follow-up patch to the existing PR branch.
- Repository: `shehrozali6465372-ctrl/Binance-bot`.
- Branch: `safety/main-publisher-kill-switch-2026-11-29`.
- Parent commit: `8859b094525cf52890fa6840281e62230d1d813b`.
- New commit: `b269dc273ce641f9ef9666c145bec086afe78e34`.
- Commit message: `Add agent execution kill switch and tighten CI`.
- PR #16: https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/16 (same existing PR; head branch advanced).
- Remote branch SHA verified by `git ls-remote`: `b269dc273ce641f9ef9666c145bec086afe78e34`.
- Default `main` reverified unchanged at `641c28d88c00c132a414801d07ac7b0a3f720f8c`.
- Isolated branch worktree clean after push.

### 20.2 Hosted CI evidence

- GitHub Actions run ID: `46276638558`.
- Run URL: https://github.com/shehrozali6465372-ctrl/Binance-bot/actions/runs/46276638558
- `dry-run-safety-tests`: SUCCESS. Steps Set up job, Checkout, Set up Python, isolated safety regression tests, compile changed Python modules, and actual PR diff whitespace check all completed successfully.
- `run-agent`: SKIPPED (expected for pull_request event). No scheduled agent execution or provider cost incurred by this PR CI run.
- Local TDD suite before push: **16 passed, 0 failures, 0 errors**; compileall and `git diff --check` passed; PyYAML workflow parse passed.

### 20.3 Current remote and release boundaries

- PR #16 head now points to `b269dc273ce641f9ef9666c145bec086afe78e34`; it remains a Draft PR and has not been marked ready, approved, or merged by this action.
- `main` remains unchanged at `641c28d88c00c132a414801d07ac7b0a3f720f8c`.
- Repository variable `BINANCE_AGENT_ENABLED` must be explicitly set to exact string `true` before the scheduled run-agent job can execute. Unset or other values cause the job to be skipped. Do not enable it without separate explicit operational approval; enabling it permits live market-data and Gemini processing/costs. Publisher and Git history writes remain separately disabled in workflow (`PUBLISHER_ENABLED=0`, `GIT_HISTORY_PUSH_ENABLED=0`).
- Disabled `PostPublisher` now defers DB construction until tracking DB is explicitly requested; fully disabled top-level agent exits before provider and DB initialization.
- Fail-open persistence-integrity behavior remains unresolved and blocks any future live publication.
- No merge, GitHub approval, deployment, workflow dispatch, database operation, secret change, external provider request, media upload or Square publication was performed.

### 20.4 Decision

- Follow-up patch: **COMMITTED / PUSHED / HOSTED CI PASS**.
- PR #16: **OPEN / DRAFT / UPDATED / NOT MERGED**.
- Default `main`: **UNCHANGED**.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


## 21. Phase 1.6 — persistence-integrity fail-closed fix (2026-11-29)

### 21.1 TDD findings and implementation

- Confirmed the prior `_verify_persistence_integrity()` returned `True` on `subprocess.TimeoutExpired`, general exceptions, Git failures, and failed `git show` commands.
- Confirmed `_load_post_history()` silently skipped malformed JSONL lines and rewrote an unreadable history file to empty, allowing an incomplete cooldown history to continue downstream.
- Added `_validate_post_history_content()` to validate every nonblank JSONL record as a JSON object with a nonempty string symbol and parseable ISO timestamp.
- `_verify_persistence_integrity()` now fails closed on filesystem errors, Git timeouts, nonzero Git exit codes, failed restores, UTF-8 decode errors, and malformed/incomplete JSONL. Git restoration is accepted only after successful command exit and content validation.
- `_load_post_history()` now raises on unreadable or malformed data and never truncates/recreates an unreadable file.
- `run_once()` now loads complete JSONL history immediately after integrity verification and before scanner/provider work; any load/parse exception logs CRITICAL and returns `False`. SQLite cooldown data remains supplemental only.

### 21.2 TDD / verification evidence

- RED: 5 initial regression tests failed against the old implementation for Git timeout, read errors, Git errors, and failed restore commands. Expanded RED tests exposed malformed JSONL acceptance and destructive loader fallback.
- GREEN: focused persistence suite **14 passed**.
- Full suite: `python -m unittest discover -s tests -v` — **30 passed, 0 failures, 0 errors**.
- `python -m compileall -q main.py tests`: PASS.
- `git diff --check`: PASS.
- Workflow YAML parse: PASS; workflow unchanged in this follow-up.
- Read-only validation of current tracked `published_posts.jsonl`: **232 valid records, 64,250 bytes**. The function that mutates/restores the file was not invoked against the real repository file.
- New test file: `tests/test_persistence_integrity.py` (14 focused tests).
- Isolated branch base remains `b269dc273ce641f9ef9666c145bec086afe78e34`; modified `main.py` and new test file remain **uncommitted**.
- No live provider requests, media upload, database writes, publishing, deployment, GitHub mutation, commit or push performed for this phase.

### 21.3 Remaining caveats

- This fix validates JSONL structure and prevents partial parsing, but it does not prove semantic completeness against an external authoritative ledger. Git history is still the recovery source for tracked-file restore.
- Current repository history passed local read-only structural validation; no production runtime test or PostgreSQL integration test was run.
- PR #16 remains at commit `b269dc273ce641f9ef9666c145bec086afe78e34` until this new patch is separately approved and pushed.

### 21.4 Current decision

- Persistence-integrity local patch: **IMPLEMENTED / TDD VERIFIED / NOT COMMITTED / NOT PUSHED**.
- PR #16: **OPEN / DRAFT / UNCHANGED**.
- Default `main`: **UNCHANGED** at `641c28d88c00c132a414801d07ac7b0a3f720f8c`.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


## 22. Phase 1.7 — final persistence hardening verification (2026-11-29)

- Added explicit rejection of whitespace-only but nonzero-length JSONL history; an actually empty file remains distinct and can be accepted only in the verified first-run/tracked-empty cases.
- Focused persistence suite: **15 passed**. Full repository unit suite: **31 passed, 0 failures, 0 errors**.
- Python compileall: PASS. Workflow YAML parse: PASS. `git diff --check`: PASS.
- Read-only validation of tracked `published_posts.jsonl`: **232 valid records / 64,250 bytes**.
- Exact local patch artifact: `/tmp/binance-main-safety-port-persistence.patch`; SHA-256 `c680a802461f2fd441553fb324598a544c81ac65e60455aaa799e751b0c4a1b9`; 571 lines / 27,952 bytes.
- Isolated branch HEAD remains `b269dc273ce641f9ef9666c145bec086afe78e34`; `main.py` modified and `tests/test_persistence_integrity.py` untracked. No commit/push or PR update was made for this patch.
- Backbone v1.13 updated; original worktree's pre-existing code changes remain untouched.
- No production database, PostgreSQL integration, provider request, publishing, deployment, GitHub mutation or remote workflow dispatch was performed.
- Next gate: explicit user approval is required to commit and push this exact persistence patch to the existing safety branch / PR #16.


## 23. Phase 1.8 — approved persistence patch pushed (2026-11-29)

- User explicitly approved committing and pushing the exact TDD-verified persistence-integrity patch.
- Commit: `d5f638662abe368388e100de88e0751077cfec1b` — `Fail closed on persistence history integrity errors`.
- Parent: `b269dc273ce641f9ef9666c145bec086afe78e34`.
- Branch: `safety/main-publisher-kill-switch-2026-11-29`; remote `git ls-remote` verified branch SHA equals the commit.
- Changed files in this commit: `main.py`, `tests/test_persistence_integrity.py` only.
- Full local suite rerun immediately before commit/push: **31 passed**; compileall and cached diff checks passed.
- PR #16 body updated to describe the complete combined scope and current validation. PR remains **OPEN / DRAFT / NOT MERGED**; no ready-for-review transition or merge was performed.
- Hosted GitHub Actions run `46277628740` for head SHA `d5f638662abe368388e100de88e0751077cfec1b`: overall **SUCCESS**; `dry-run-safety-tests` **SUCCESS**; `run-agent` **SKIPPED** (expected on pull_request).
- PR URL: https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/16
- Default `main` remote SHA remains `641c28d88c00c132a414801d07ac7b0a3f720f8c`.
- Isolated worktree clean after push. Original worktree preserved; only canonical backbone file updated.
- No production database access/write, migration, provider request, live publishing, deployment, workflow dispatch, secret mutation, PR approval, or merge.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


## 24. Phase 1.9 — disposable PostgreSQL regression recovery (2026-11-29)

- Recovered the exact prior user approval (2026-11-29): apply only `layer1/migrations/postgresql/0007_project_domain_association_registry.sql` and `layer1/migrations/publication_postgresql/0008_media_upload_intents.sql` to the guarded disposable `binance_onchain_test`, then run PostgreSQL integration tests. No production target was authorized.
- Read-only preflight: `.env` remains mode `0600`; target guard verified exact database identity `binance_onchain_test`, host allowlist and TLS `verify-full` with `channel_binding=require` and OS CA bundle. Secret values were never printed.
- Migration ledger has 17 applied entries. Both approved migrations are present with matching checksums. All publication migrations 0001–0009 are present with matching checksums. The separate on-chain `0008_project_domain_association_events.sql` is still missing/unapplied; it was not applied by this continuation.
- Historical 143-test run (141 pass / 2 errors) was traced to two fixture/provenance cases. Current equivalents both pass: `PostgresAdapterAtomicityTests.test_verified_onchain_observation_failure_rolls_back_mapping_insert` and `PublicationPostgresDraftTests.test_text_and_visual_validation_are_idempotent_and_queryable`.
- Fresh guarded PostgreSQL run: complete `tests.test_publication_postgres` plus `tests.test_postgres_adapter_atomicity` — **70 passed, 0 failures, 0 errors, 0 skipped**. Includes publication authorization/draft/validation, durable receipt recovery, media intent migration/fencing contracts, concurrency, crash recovery, and atomic rollback.
- `python -m compileall -q layer1 scripts tests`: PASS. `git diff --check`: PASS. Post-run read-only migration audit: ledger remains 17 entries; no publication migration missing or checksum drift; on-chain 0008 remains unapplied.
- Post-run read-only row counts found existing rows in authorization/attempt/quota/draft/research/editorial/validation tables. No pre-run row-count baseline was captured, so no cleanup or deletion was attempted; those rows may predate this run.
- The full `tests.test_onchain_postgres` module was deliberately not invoked because its `setUpClass` calls the broad on-chain migration runner, which would apply the unapproved `0008_project_domain_association_events.sql`. The approved on-chain 0007 and publication 0008 remain the only new migrations in scope.
- Original worktree preserved at branch `work/module9-continuation-local`, HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`; 54 tracked modified paths, 24 untracked paths, 0 staged before documentation append. No reset, staging, commit, push, merge or deployment.
- No production database access/write/migration, provider request, media PUT/poll, Binance Square publication, secret mutation, workflow dispatch or paid resource. PR #16 remains OPEN/DRAFT/UNMERGED at `d5f638662abe368388e100de88e0751077cfec1b`; main remains `641c28d88c00c132a414801d07ac7b0a3f720f8c`.
- Next unresolved technical gate remains provider poll outcome classification: `status=2`, ordinary pending and transient transport/API errors still converge to unresolved `None`. Do not invent a persisted terminal state or apply another migration without a separately approved state/alerting design.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


## 25. Phase 1.10 — typed media-ticket poll outcomes (2026-11-29)

- Confirmed the upstream Binance Square Skill implementation: `imageStatus.status === 1` means complete, `status === 2` throws a processing failure, and other statuses continue polling. Official source: `binance/binance-skills-hub/skills/binance/square-post/scripts/lib.mjs` (`pollImageStatus`).
- TDD RED: eight new tests failed before the typed result type and recovery exit-status contract existed.
- Added `layer1/media_ticket_polling.py` with immutable typed outcomes: `COMPLETED`, `PENDING`, `FAILED`, `ERROR`; reason codes are constrained and raw provider `failedReason` is not copied to logs or durable storage.
- `ImageUploader.poll_media_upload_ticket_for_recovery()` now requests detailed outcomes. Provider status 2 maps to `FAILED`; successful status without an image URL and repeated API/HTTP/transport failures map to `ERROR`; polling budget exhaustion with successful processing responses maps to `PENDING`. Unknown nonterminal statuses remain pending, matching the official skill's behavior. The ordinary upload path retains its original Optional[str] contract.
- `reconcile_in_flight_media_uploads()` now counts `failed` and `poll_errors` separately, catches a poll exception per ticket and continues the batch, and never writes a receipt for pending/failed/error outcomes. Only a completed image URL reaches the existing fenced receipt write.
- `scripts/recover_media_upload_tickets.py` returns exit code 1 if any terminal provider failure or poll error occurred, making the scheduled workflow run visibly fail. This is an operational signal only; it is not a guaranteed notification and does not persist a new terminal state.
- Validation: `tests.test_media_ticket_polling` + `tests.test_media_upload_receipts`: 25 passed. Related image/publisher/runtime/guard suites: **160 passed, 0 failures**. The guarded real-PostgreSQL receipt/media recovery integration test passed (1/1) on `binance_onchain_test`; it asserts FAILED leaves the row `UPLOAD_IN_FLIGHT`, preserves the encrypted ticket, and writes no receipt; PENDING also writes no receipt; COMPLETED writes the fenced receipt. Its poller was deterministic fake, so no Binance API or storage PUT occurred. `compileall` and `git diff --check` pass.
- Post-integration read-only audit: database guard PASS, TLS verify-full, migration ledger remains 17 entries; all publication migrations present with matching checksums; only on-chain `0008_project_domain_association_events.sql` remains unapplied. No new migration was created or applied.
- No live provider polling, media PUT, Binance Square publication, workflow dispatch, production DB access, secret mutation, deploy, commit or push. Existing PR #16 remains open/draft/unmerged; remote main unchanged.
- Known limitation: provider `FAILED` and poll `ERROR` are now observable and fail the recovery job, but their database rows remain `UPLOAD_IN_FLIGHT`; the next scheduled run can poll them again. Recommended migration 0010 for review: add terminal `FAILED`, `failure_code`, and `failed_at`; add a fenced `mark_media_upload_failed` transition requiring current `UPLOAD_IN_FLIGHT` owner/fence; clear the encrypted ticket envelope on terminal failure while preserving PUT acknowledgement evidence; never auto-reclaim FAILED; any retry must use a new explicit authorization. Transport/API errors remain in-flight and retryable. This design needs explicit approval before implementation or migration application. No new persisted state was invented.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


## 26. Phase 1.11 — approved terminal media failure persistence (2026-11-29)

- User approved implementation of the exact proposed migration 0010 design. Approval scope is implementation/TDD only; **no migration application was authorized**. Do not apply 0010 to `binance_onchain_test` or production without separate approval.
- Added local migration `layer1/migrations/publication_postgresql/0010_media_upload_terminal_failure.sql`: extend intent state CHECK with terminal `FAILED`; add `failure_code` and `failed_at`; replace PUT-ack CHECK to preserve `put_acknowledged_at` for FAILED rows; enforce FAILED rows have valid uppercase reason code/timestamp and no encrypted ticket/key/issued-at metadata. No table/column/index deletion, row cleanup or destructive DDL.
- Added `PostgresPublicationStore.mark_media_upload_failed()`: strict 64-hex identities, positive non-bool fence, uppercase reason-code validation, transaction and exact current `UPLOAD_IN_FLIGHT` + owner + fence + encrypted-ticket predicate. Transition clears encrypted ticket envelope/key metadata and records failure code/time while leaving `put_acknowledged_at` untouched. Stale fence returns False.
- `claim_media_upload_intent()` now returns `FAILED` for terminal rows; it does not reclaim or reset them even after lease expiry. Existing receipt writer remains restricted to `UPLOAD_IN_FLIGHT`, and recoverable query continues selecting only `UPLOAD_IN_FLIGHT`, so FAILED rows cannot be polled or completed again. New retries require a new explicit authorization.
- `reconcile_in_flight_media_uploads()` now persists a provider FAILED outcome using the current row owner/fence. A lost fence or persistence error increments `poll_errors`, not `failed`; only a successful terminal transition increments `failed`. PENDING/ERROR remain retryable in-flight and do not write receipts. Recovery workflow exit code remains nonzero on terminal failure or poll error.
- TDD RED observed: four new migration/store/state tests failed before implementation (missing migration, missing transition, unknown FAILED state). GREEN: 4/4 pass. Focused publication migration + media ticket + runtime + image + recovery guard suite: **102 passed, 0 failures/errors**.
- Added guarded PostgreSQL integration coverage to exercise a second authorized image: provider failure after PUT acknowledgement must persist FAILED, clear the encrypted ticket envelope, preserve PUT acknowledgement timestamp, disappear from recovery selection, refuse automatic reclaim, and reject receipt finalization. **Not run yet** because migration 0010 is intentionally unapplied.
- Full local repository suite: `python -m unittest discover -s tests -p 'test_*.py' -q` — **1,487 passed, 0 failures/errors, 78 skipped** (111.35s), with `TEST_POSTGRES_DSN` and `TEST_POSTGRES_ALLOWED_HOST` unset. The 78 PostgreSQL tests were skipped by design; the new real-PostgreSQL terminal-failure lifecycle assertions remain unverified until 0010 is separately approved and applied to the disposable DB. The focused suite rerun after the final test/comment changes passed **102 tests**.
- `python -m compileall -q image_engine.py layer1 scripts tests`: PASS. `git diff --check`: PASS. Migration static safety check: PASS (no DROP TABLE/COLUMN/INDEX, DELETE or TRUNCATE). Recovery workflow YAML parse: PASS. No PostgreSQL DDL was executed, no DB connection or row mutation occurred during this phase, no provider call/media PUT/poll, no Square publication, workflow dispatch, deployment, commit or push.
- Current worktree remains original branch `work/module9-continuation-local`, HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`; 54 tracked modified, 27 untracked, 0 staged. All pre-existing dirty files preserved. PR #16 remains open/draft/unmerged at `d5f638662abe368388e100de88e0751077cfec1b`; remote main remains `641c28d88c00c132a414801d07ac7b0a3f720f8c`.
- Next gate: separate user approval is required to apply only migration 0010 to the guarded disposable `binance_onchain_test`, then run the newly extended real PostgreSQL lifecycle integration. Production application remains unauthorized.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


## 27. Phase 1.11 — terminal media failure persistence: disposable PostgreSQL acceptance (2026-11-29)

**Disposition: MIGRATION 0010 APPLIED ONLY TO GUARDED DISPOSABLE `binance_onchain_test`; REAL POSTGRESQL LIFECYCLE INTEGRATION PASS; NO PRODUCTION CHANGE.**

- User explicitly approved applying exactly `layer1/migrations/publication_postgresql/0010_media_upload_terminal_failure.sql` to guarded disposable `binance_onchain_test`, followed by the PostgreSQL integration test. Production and all other migrations remained out of scope.
- Private env file `/tmp/binance-deepseek-verify/.env` remained mode 0600 and was not edited. DSN was parsed only in process memory. The original DSN lacked `sslmode=verify-full`; a process-local DSN was tightened to `sslmode=verify-full`, `channel_binding=require`, and `/etc/ssl/certs/ca-certificates.crt`. The shared target guard passed exact host allowlist, exact connected DB identity `binance_onchain_test`, and client TLS. No credential/host/DSN value was printed.
- Read-only preflight verified publication migration checksums 0001–0009 and confirmed 0010 was not already applied. The migration runner received a temporary directory containing **only** `0010_media_upload_terminal_failure.sql`; result was exactly one applied migration. SHA-256: `e5adc52577e7a795b81ff7e3bc194e976971700221cc00365845c2f1f1cc9afe`.
- Post-apply read-only verification passed for publication migrations 0006–0010.
- First integration attempt exercised the test but cleanup failed with FK violation because the test deleted only the completed image intent while the same authorization also owned a terminal-failed intent. The failed cleanup transaction rolled back. A read-only audit found exactly one interrupted synthetic fixture; it was deleted using its exact generated research key/authorization/attempt identifiers and dependency order. No unrelated rows were touched.
- Fixed integration-test cleanup to delete all media receipts/intents under the unique fixture authorization and both generated image artifact/visual-validation rows. Re-ran the same real PostgreSQL integration test: **1 passed, 0 failures, 0 errors** (33.4s). It exercised provider terminal FAILED after storage PUT acknowledgement; verified failure code/time persisted, encrypted ticket/key/ticket-issued metadata cleared, PUT acknowledgement retained, failed intent excluded from recovery, no auto-reclaim, and receipt finalization rejected. Poll outcome was deterministic fake; no Binance API request or storage PUT was made.
- Read-only post-test fixture audit: **0** remaining `pg-receipt-runtime:` fixture packages.
- Focused local regression after cleanup patch: **102 passed, 0 failures/errors**. `compileall` PASS; `git diff --check` PASS. Prior full local suite remains **1,487 passed, 0 failures/errors, 78 skipped** (111.35s); it ran before this test-only cleanup refinement.
- Private `.env` was not modified. No production database access/write, other migration, provider call, media upload, Square publication, workflow dispatch, deployment, commit, push or merge.
- Original worktree remains `work/module9-continuation-local`, HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`; 54 tracked modified, 27 untracked, 0 staged at last verification. PR #16 remains open/draft/unmerged; do not merge or mark ready without separate approval.
- Overall project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Production key custody/runtime, publisher readiness, live Binance gateway validation, monitoring/reconciliation, and release authorization remain outstanding.

## 28. Phase 1.12 — media recovery per-ticket fault isolation (2026-11-29)

**Disposition: LOCAL TDD HARDENING PASS; NO DATABASE SCHEMA CHANGE; NO EXTERNAL ACTION.**

- Audited the media recovery lifecycle against the Phase 1.11 handoff: expired TICKET_ISSUED is pre-PUT and may be fenced back to CLAIMED with its obsolete encrypted ticket cleared; UPLOAD_IN_FLIGHT is never automatically reclaimed and recovery only polls its persisted ticket. No recovery path repeats the storage PUT.
- Found two batch-isolation gaps: a single ticket decrypt/key error or a single receipt-persistence exception escaped the per-ticket loop and aborted processing of later rows. Also, malformed JSON envelope text or a DB/envelope key-ID mismatch could abort load_recoverable_media_uploads() before the per-ticket handler ran.
- TDD RED reproduced four cases: decrypt/key error isolation, receipt persistence error isolation, malformed envelope isolation, and DB/envelope key-ID mismatch isolation.
- Implemented local hardening only:
  - Recovery counts decrypt/key-ID, polling, terminal-transition, and receipt-persistence exceptions as poll_errors and continues the bounded batch.
  - Receipt completion is counted only after the fenced persistence call succeeds.
  - Recoverable-row loading preserves malformed envelope text for the per-ticket decrypt boundary rather than aborting the entire query result.
  - Recovery verifies the persisted DB ticket_key_id matches the encrypted envelope before decryption. A mismatch is isolated to that row; the recovery job still exits nonzero for operator review.
  - No plaintext ticket, key, raw exception, or secret is logged or stored by this change.
- Focused recovery + SQL-contract tests: **9 passed**. Broader Phase 1.11 focused regression selection: **106 passed, 0 failures/errors**.
- Fresh full local repository suite after the hardening: **1,491 passed, 0 failures, 0 errors, 78 skipped** (101.810s). TEST_POSTGRES_DSN and TEST_POSTGRES_ALLOWED_HOST were explicitly unset; the 78 guarded PostgreSQL tests were skipped by design. No PostgreSQL connection was made in this broad run.
- compileall -q image_engine.py layer1 scripts tests PASS; git diff --check PASS. Migration 0010 checksum remains e5adc52577e7a795b81ff7e3bc194e976971700221cc00365845c2f1f1cc9afe; no migration was changed or applied in this phase.
- No fresh PostgreSQL integration run was performed after these Python-only changes. The earlier guarded disposable PostgreSQL acceptance for migration 0010 remains the prior verified result; do not misrepresent it as a new run.
- GitHub read-only verification: main remains 641c28d88c00c132a414801d07ac7b0a3f720f8c and reports branch protection false. Original work branch work/module9-continuation-local remains at 536dd352c98333a152de8f2c15ebff3c112bc947. PR #16 remains OPEN / DRAFT / UNMERGED at head d5f638662abe368388e100de88e0751077cfec1b; base main SHA unchanged. Hosted check-runs for that PR head: dry-run-safety-tests SUCCESS; run-agent SKIPPED (expected for PR).
- Original dirty worktree preserved: **54 tracked modified, 27 untracked, 0 staged**. HEAD and branch unchanged. No reset, stash, broad staging, commit, push, merge, deployment, workflow dispatch, secret mutation, provider request, media PUT/poll, Square publication, production DB access, or paid infrastructure.
- Workflow review remains static/local only. .github/workflows/media-upload-recovery.yml is unpushed and undispatched; it targets the production database contract and must not be activated until production schema, key custody, credentials, operational alerting, and separate authorization are resolved.
- Remaining blockers: production schema/migrations and least-privilege roles; production key custody and old-key rotation/keyring; GitHub secret/variable provisioning; actual recovery alert delivery (a failed Actions run is not a guaranteed notification); workflow activation/hosted verification; live Binance media acceptance and Square publication protocol; backups/restore/PITR, RPO/RTO, monitoring, reconciliation and operator runbook. No production-readiness claim.
- Next: continue the adjacent lifecycle and workflow/observability audit (Sections C–E of the 29-Nov handoff), preserving all external-action gates. Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.

## 29. Phase 1.13 — idempotent receipt replay, recovery kill switch, and remote workflow audit (2026-11-29)

**Disposition: LOCAL TDD HARDENING PASS; GUARDED DISPOSABLE POSTGRESQL INTEGRATION PASS; REMOTE WORKFLOW RISK IDENTIFIED; NO REMOTE MUTATION.**

- TDD RED reproduced a receipt replay failure: calling save_media_upload_receipt again for the same completed authorization/image/fencing identity raised 'media upload receipt identity is immutable' because a fresh uploaded_at changed the receipt digest.
- Implemented idempotent receipt finalization: INSERT ... ON CONFLICT ... RETURNING distinguishes a new insert from an existing receipt; existing receipt payload is revalidated using its persisted uploaded_at; only an exact immutable match plus the same owner/fencing identity may replay a COMPLETED intent. Concurrent independent PostgreSQL connections now return the same receipt ID.
- Guarded disposable PostgreSQL integration: exact env file regular-file/mode-0600 check; exact database binance_onchain_test and allowlisted host; sslmode=verify-full, channel_binding=require, system CA bundle; shared target guard passed. The real integration test passed in 40.900s, including sequential replay and two concurrent retries on independent connections. Test cleanup ran. No production DB connection and no migration application.
- Added a dedicated MEDIA_RECOVERY_ENABLED gate to the local recovery script and workflow. Missing/false does a clean skip before database target validation, cipher initialization, provider access, or store creation. The workflow passes vars.MEDIA_RECOVERY_ENABLED. TDD verified disabled path makes no external calls; enabled path still requires the existing exact production DB/host/TLS and credential guards.
- Media recovery target-guard + receipt/recovery tests: **25 passed**. Broader Phase 1.11 focused regression selection: **106 passed**.
- Fresh full local repository suite after all Phase 1.12/1.13 changes: **1,492 passed, 0 failures, 0 errors, 78 skipped** (111.583s). TEST_POSTGRES_DSN and TEST_POSTGRES_ALLOWED_HOST were unset for this broad run; 78 guarded PostgreSQL tests skipped by design. The single real disposable PostgreSQL integration above was run separately with strict target/TLS guard.
- compileall -q image_engine.py layer1 scripts tests PASS; git diff --check PASS. Migration 0010 checksum unchanged: e5adc52577e7a795b81ff7e3bc194e976971700221cc00365845c2f1f1cc9afe. No schema or migration change.
- Critical remote evidence: GitHub Actions scheduled run #1848 (run ID 46246996751), main, 2026-11-29 09:21:27Z, succeeded. Its job log shows LIVE_MARKET_DATA=1 and DRY_RUN=1; it performed live market-data retrieval and a Gemini Phase 2 content-generation request. It explicitly logged [DRY-RUN] skipping image generation/Binance media upload and [DRY-RUN] would publish, so the log does not evidence a Binance Square publication request.
- Despite DRY_RUN, the same remote run wrote posts/post_SSV_20261129_092151.md and updated published_posts.jsonl, then successfully pushed a Git commit to main (a2c7163..641c28d). It logged 'Done — post published' and pipeline status 'published'. Therefore remote DRY_RUN is not zero-side-effect: it still makes external provider calls and writes to GitHub. This is an observed remote workflow behavior, not an action performed by this continuation.
- The scheduled run used GEMINI_API_KEY, SQUARE_API_KEY and GH_TOKEN; GitHub job permissions included contents:write and actions:write. No SQUARE publication or media upload was evidenced in its log. Gemini billing status cannot be inferred from logs.
- PR #16's live diff contains the prepared mitigation: run-agent requires vars.BINANCE_AGENT_ENABLED == 'true'; AGENT_ENABLED is passed explicitly; PUBLISHER_ENABLED=0 and GIT_HISTORY_PUSH_ENABLED=0; GH_TOKEN removed; workflow contents permission reduced to read. Hosted PR checks remain dry-run-safety-tests SUCCESS and run-agent SKIPPED. PR #16 remains OPEN / DRAFT / UNMERGED and has no effect on main until separately approved and merged.
- GitHub main branch protection API reports false. Remote main SHA is 641c28d88c00c132a414801d07ac7b0a3f720f8c. No workflow disable, PR status change, commit, push, merge, schedule change, or secret/variable mutation was performed. Do not perform any of those without explicit approval.
- The new MEDIA_RECOVERY_ENABLED variable is only referenced by the local/unpushed media recovery workflow. If absent/false, the script skips safely. No recovery workflow dispatch or provider polling occurred.
- Current worktree remains branch work/module9-continuation-local, HEAD 536dd352c98333a152de8f2c15ebff3c112bc947, 54 tracked modified, 27 untracked, 0 staged. All dirty work preserved.
- Remaining human decision: authorize PR #16 to be marked ready/merged, or separately authorize disabling/changing the remote scheduled workflow. Until then, remote main remains on the old scheduled workflow behavior. Do not silently take either action.
- Remaining engineering blockers: keyring/old-key rotation and custody; production schema and least-privilege roles; GitHub variable/secret provisioning; guaranteed alert delivery; live Binance media acceptance; Square publication acceptance; backups/restore/PITR, RPO/RTO, monitoring, reconciliation and operator runbook. Overall remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.

## 30. PR #16 authorized merge completed (2026-11-29)

**Disposition: PR READY + SQUASH MERGED; POST-MERGE MAIN VERIFIED; PRODUCTION NO-GO REMAINS.**

- User explicitly approved marking PR #16 ready and merging it. PR #16 moved to Ready for Review; exact head `d5f638662abe368388e100de88e0751077cfec1b` had hosted `dry-run-safety-tests` SUCCESS and `run-agent` SKIPPED; GitHub reported mergeable=true. No reviews or inline review threads were outstanding.
- Squash merge succeeded. PR #16 CLOSED / MERGED at 2026-11-29T17:31:50Z. Merge commit/new main SHA: `895b42403aa676f2b509aba8d0e31321a14a1e4f`. Remote main independently verified at this SHA.
- Exact merged workflow verified from the merge commit: run-agent requires non-PR event AND `vars.BINANCE_AGENT_ENABLED == 'true'`; AGENT_ENABLED passed explicitly; PUBLISHER_ENABLED=0; GIT_HISTORY_PUSH_ENABLED=0; SQUARE_API_KEY and GH_TOKEN removed; checkout persist-credentials=false; contents:read only. The scheduled workflow path therefore has publisher and Git-history push disabled.
- The initial GitHub connector could not read the Actions variable. Follow-up authenticated GitHub CLI verification returned HTTP 404 for `BINANCE_AGENT_ENABLED`, confirming the variable is absent; the merged scheduled agent job skips. Do not create this variable unless separately authorized.
- Main branch protection remains false per GitHub repository metadata. No branch protection changes, variable/secret mutation, deployment, workflow dispatch, Square publication, media upload, or production DB access.
- No post-merge scheduled workflow run appeared in the run list at verification time. Previous run #1848 predates merge.
- Local continuation worktree intentionally remains separate and untouched by remote merge: branch `work/module9-continuation-local`, HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, 54 tracked modified, 27 untracked, 0 staged; `git diff --check` PASS.
- Latest local full suite: 1,492 tests OK, 78 skipped (111.583s); DB test credentials unset in broad run. Separate strict disposable PostgreSQL integration for idempotent receipt replay and concurrent independent-connection retries passed. compileall PASS. Migration 0010 unchanged.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**. Remaining: keep BINANCE_AGENT_ENABLED absent until separately authorized; enable branch protection; production DB schema/roles; encryption key custody/keyring/rotation; recovery workflow variable/secrets and guaranteed alerts; live Binance media and Square acceptance; backup/restore/PITR, RPO/RTO, monitoring, reconciliation and operator runbook.
- Follow-up authenticated GitHub CLI verification: `GET /repos/.../actions/variables/BINANCE_AGENT_ENABLED` returned HTTP 404 Not Found using a logged-in repository-scoped CLI session. The repository variable is absent, not merely unreadable. Therefore the merged scheduled run-agent condition evaluates false and skips; no Gemini or market-data provider activity will run via this workflow unless the variable is deliberately created/set to `true` later.


### Continuation checkpoint — 29 November 2026 (recovery workflow / operational safety audit)
- Continued in the existing local worktree `/tmp/binance-w2e-continuation`, branch `work/module9-continuation-local`, HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`. Re-verified 54 tracked modified paths, 27 untracked paths, 0 staged; no reset, checkout, stash, stage, commit, push, merge, deployment, workflow dispatch, or external service call.
- Static review of local `.github/workflows/media-upload-recovery.yml`: checkout and setup-python actions are pinned to full 40-character commit SHAs; checkout uses `persist-credentials: false`; workflow permission is `contents: read`; no write permissions are granted; concurrency is serialized; bounded recovery command uses `--limit 5`; enablement is passed via `MEDIA_RECOVERY_ENABLED` and script exits before DB target validation/provider/store creation unless the value is exactly true (case/whitespace normalized).
- Workflow has no explicit job-level `if` condition and no notification/alert delivery step. Script failure can mark a GitHub Actions run failed, but this does not guarantee delivery to an accountable operator. Do not add a third-party alert integration or grant write permissions without owner selection and explicit authorization.
- Re-read `layer1/media_ticket_crypto.py`: current `media_ticket_cipher_from_env` accepts one `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY` and one key ID (defaults the ID to `media-ticket-v1` if omitted). There is no multi-key decrypt keyring/old-key rotation path in this module. Therefore rotation while outstanding encrypted tickets exist is not yet proven safe; production key custody, key retention/retirement policy, and rotation ownership remain release blockers. Do not infer or invent a KMS/HSM provider or rotation contract.
- Test attempt with the default system Python: 36 targeted tests discovered; 17 errored at import because that interpreter lacks `psycopg` and Pillow. This is an environment/dependency selection failure, not evidence of an application regression. No package installation was attempted. Re-run in the repository's correctly provisioned Python environment before treating these tests as verified.
- `git diff --check` PASS after audit. No source code or workflow files changed during this audit. Worktree counts remain 54 tracked modified, 27 untracked, 0 staged.
- Next safe work: locate/reuse the project test interpreter and rerun focused media recovery tests; continue reviewing rotation/alert/runbook requirements without provisioning credentials or activating workflows. Human input is required to select the approved secret-manager/key-custody provider and guaranteed alert destination/owner. Overall remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.


### Verification addendum — 29 November 2026
- Recovered the repository's existing test interpreter from prior Desktop Commander history: `/tmp/binance-module11-test-venv/bin/python`. Re-ran `tests.test_media_recovery_target_guard`, `tests.test_media_ticket_polling`, and `tests.test_media_upload_receipts` with that interpreter: **36 passed, 0 failures, 0 errors** (2.664s). The earlier 17 import errors were solely from invoking the wrong system Python; they are superseded by this successful run.
- No source code or workflow change was made. This focused suite is unit/static-contract coverage; it does not constitute a new live Binance provider, workflow-hosted, or production PostgreSQL acceptance.

## Media-ticket encryption key rotation — 2026-11-29 continuation

The media-ticket cipher now accepts a versioned keyring. Configure `BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS` as a JSON object of key IDs to standard-base64 32-byte AES keys and `BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID` as the active encryption key ID. New tickets use the active key; existing tickets decrypt with the key matching their envelope key ID. Unknown key IDs and invalid configuration fail closed. The legacy single-key environment variables remain supported when the keyring JSON variable is absent.

Render Secret Environment was approved for storage/configuration, not as a KMS/HSM. Render documents AES-256 encryption at rest for environment variables and secret files, and TLS 1.2+ for dashboard/API traffic. Keep old key material configured until a verified query of `publication_media_upload_intents` proves no non-null `encrypted_ticket` rows reference its `ticket_key_id`. No Render values were provisioned, no production DB queried, and no deployment performed in this continuation. Key lifecycle/recovery owner and operational provisioning remain production gates.

## Key lifecycle / hosting-boundary checkpoint — 2026-11-29

See `MEDIA_TICKET_KEY_LIFECYCLE_RUNBOOK.md` for the full key rotation and retirement procedure. Important schema fact: persisted key identifier is `publication_media_upload_intents.ticket_key_id`; the JSONB envelope repeats it as `encrypted_ticket->>'key_id'`. Key retirement counts every non-null encrypted envelope across every state, including `COMPLETED`.

Hosting audit found a mismatch: the unactivated GitHub Actions recovery workflow reads GitHub Secrets, while the approved custody provider is Render Environment. GitHub Actions cannot implicitly read Render service environment variables. The third Render account has a Node CMS announcement worker for this repo, not a Python recovery Cron Job. Do not repurpose it or duplicate production keys into GitHub Secrets without approval. A separate Python Render Cron Job is the likely compatible execution target, but creation/deployment is a new billable infrastructure change and remains unapproved. No Render or production DB changes were made.


## 25. Phase 1.14 — isolated media-recovery deployment approval and decision ledger (2026-11-29)

### 25.1 User approval and scope
- User explicitly approved a separate isolated deployment branch containing only reviewed media-recovery code and strictly required dependencies/migrations, with the isolated branch to be committed and pushed to GitHub.
- User explicitly instructed that every important decision be added to `PROJECT_CONTEXT.md`. This requirement is now standing: record material decisions, approvals, safety boundaries, verification outcomes, Git mutations, hosting actions and remaining gates in `PROJECT_CONTEXT.md`; mirror material release decisions in this backbone. Never include secret values, credentials, DSNs, access tokens or other sensitive values.
- This approval does **not** authorize merging, PR creation/merge, production activation, production DB access or migrations, production secret generation/provisioning/rotation, `MEDIA_RECOVERY_ENABLED=true`, live Binance provider polling/media PUT, Square publication, changes to existing Render services, or unrelated repository/branch settings.

### 25.2 Immutable source worktree and remote baseline
- Original worktree to preserve: `/tmp/binance-w2e-continuation`; branch `work/module9-continuation-local`; HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`; verified at approval with 54 tracked modified, 28 untracked, 0 staged. Do not stage, commit, push, reset, stash, clean, checkout-overwrite or otherwise mutate this original worktree.
- Current read-only `git ls-remote` evidence: remote `main` = `895b42403aa676f2b509aba8d0e31321a14a1e4f`; remote `work/module9-continuation-local` = `536dd352c98333a152de8f2c15ebff3c112bc947`.
- Local recovery code is not present in either remote ref. `image_engine.py` and `layer1/publication_postgres.py` contain media-recovery edits mixed with unrelated changes; do not copy or commit their complete dirty versions. Isolate only the reviewed required hunks/dependencies and verify resulting diff.

### 25.3 Render target and execution boundary
- Approved account target from prior read-only inventory: third Render account `3500highpoee`, workspace `tea-db8u854s728c73b3pr60`.
- Existing `binance-cms-announcement-worker` is a Node web service on `feature/binance-cms-announcement-worker`; never repurpose it for Python recovery.
- Separate Python Render Cron Job creation/deployment was explicitly approved in the immediately preceding approval exchange, but only after the isolated branch is complete and pushed. `MEDIA_RECOVERY_ENABLED` must remain unset/false by default. Production secret provisioning and actual recovery activation remain separately gated.
- Render Environment is approved for secret custody/configuration. It is not an application-callable KMS/HSM. Do not duplicate Render production keys into GitHub Actions Secrets as a workaround.

### 25.4 Current state at this ledger entry
- The approval and constraints have been recorded in both project documents.
- No isolated worktree/branch has yet been created; no source files copied; no commit or push made; no Render Cron Job created or deployed; no production secrets provisioned; no production DB or provider access.
- Next: create an isolated worktree from a verified remote base, reconstruct only the required media-recovery scope, inspect every included diff/file, run relevant tests and static checks, then commit/push only the isolated branch. Preserve the original worktree byte-for-byte apart from the two context/backbone documentation appends just recorded.
- Project remains **PARTIAL — NOT PRODUCTION-READY — NO-GO**.

### 25.5 Base-selection correction and isolated worktree creation
- Verified that the remote default `main` commit `895b42403aa676f2b509aba8d0e31321a14a1e4f` does not contain the Python publication persistence stack or `layer1/migrations`; it is therefore not a valid source base for this recovery runtime. A temporary clean main-based scratch worktree/branch was removed without source changes.
- Correct isolated base is remote `work/module9-continuation-local` at `536dd352c98333a152de8f2c15ebff3c112bc947`, which contains the required Python publication stack and migrations 0001–0005. Created a separate clean worktree `/tmp/binance-media-recovery-deploy`, branch `deploy/media-ticket-recovery-2026-11-29`, from that exact remote commit. This branch is not `main` and is not merged.
- Scope refined to the recovery worker plus only the required DB adapter/poller dependencies, tests, migration chain, runtime requirements and runbook. Exclude the GitHub Actions recovery workflow (it consumes GitHub Secrets, not approved Render custody) and unrelated publisher/provider-acceptance/on-chain changes. Recovery remains disabled and cannot function against production until separately approved producer/runtime and schema gates are closed.

### 25.6 Recovery database identity guard correction
- Pre-deployment review found the local recovery script hard-coded `binance_bot_production`, but the verified project inventory identifies that DB as the CMS-only schema (three tables). The separate `binance_publisher_production` DB contains the publication schema (38 tables) but lacks the new media-recovery migrations. Neither is ready for recovery activation today.
- Do not silently retarget the script. Isolated implementation will require explicit non-secret `POSTGRES_ALLOWED_DATABASE`; validate the DSN database and connected `current_database()` against that exact value, alongside host allowlist, TLS verify-full and channel binding. This is a safety/configuration correction, not permission to choose or access a production DB.
- Create/deploy the Cron Job disabled (`MEDIA_RECOVERY_ENABLED=false`) with no DB DSN, Binance API key, or encryption key. Future enablement requires separate confirmation of the publication DB target, production schema/migrations, least-privilege role, secret custody and operator owner. No production DB connection has been made.

### 25.7 Isolated recovery branch committed and pushed
- Isolated worktree `/tmp/binance-media-recovery-deploy`, branch `deploy/media-ticket-recovery-2026-11-29`, based on remote `work/module9-continuation-local` SHA `536dd352c98333a152de8f2c15ebff3c112bc947`.
- Commit `cb9439b385020398decffb534c86ae4307f4f99f` (`Add isolated durable media upload recovery worker`) includes exactly 19 reviewed paths: recovery worker, AES-GCM keyring, typed poller, receipt validator, required Postgres media methods, image-engine status poller, migrations 0006–0010, requirements, tests, runbook and context. Excludes the GitHub Actions workflow, publisher runtime wiring, provider-acceptance implementation, Module 9 changes and unrelated dirty worktree edits.
- Push succeeded; `git ls-remote` independently confirmed remote branch SHA equals `cb9439b385020398decffb534c86ae4307f4f99f`. Isolated worktree clean. No PR, merge, or main update.
- RED/GREEN target-guard test: initial implementation failed the new explicit DB allowlist contract; after requiring `POSTGRES_ALLOWED_DATABASE`, 6 target-guard tests passed. Focused suite 37 passed; full isolated suite **1,377 passed, 72 skipped**. All 72 skipped were guarded PostgreSQL tests. `compileall`, `git diff --check`, and migration 0006–0010 static destructive-DDL scan passed. No production DB DSN, Square key, or media encryption key was present in the test environment; no DB/provider operation performed.
- Render third account workspace was reverified: `tea-db8u854s728c73b3pr60`; current service inventory has no Cron Job. Existing CMS Node service was not modified. Render's current Cron billing is active-seconds based with a $1/month service minimum; smallest `starter` plan is 0.5 CPU / 512 MB. Proposed schedule: every 15 minutes UTC, `--limit 5`.
- Next approved action: create a new Python Cron Job from this pushed branch with `autoDeploy=no`, manually deploy the exact branch, and configure only `MEDIA_RECOVERY_ENABLED=false`. No DSN, host/database allowlist, Square API key, encryption keys, manual run, or production activation. Verify deployment only. The publication DB candidate `binance_publisher_production` remains unapproved and lacks the media migrations/least-privilege role. The isolated recovery service does not include the producer upload orchestration and cannot yet reconcile real tickets. Project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### 25.8 Dedicated Render Cron Job deployed with recovery disabled
- Created `binance-media-upload-recovery`, service ID `crn-dc67756c6qcc73bao9gg`, in the third account/workspace `tea-db8u854s728c73b3pr60`; dashboard https://dashboard.render.com/cron/crn-dc67756c6qcc73bao9gg.
- Config: repository `shehrozali6465372-ctrl/Binance-bot`; branch `deploy/media-ticket-recovery-2026-11-29`; Python 3.14.10; Singapore; `starter` Cron (0.5 CPU / 512 MB); `*/15 * * * *` UTC; build `pip install -r requirements-onchain-postgres.txt`; start `python scripts/recover_media_upload_tickets.py --limit 5`; autoDeploy disabled.
- Only environment variable set at creation: `MEDIA_RECOVERY_ENABLED=false`. No DB DSN, allowed host/database, Square API key or encryption key set/read. The worker returns before DB/keyring/provider setup while disabled. No manual run.
- Both observed builds/deploys succeeded at source commit `244dd17e9e1269ea2dce3e764e01c82bf1c6ed54`: `dep-dc6775ec6qcc73baob4g` and `dep-dc6776ko3iic73dojbug`. First deployment was initiated by service creation; a second identical deployment was queued by the subsequent explicit trigger before the first status appeared. Both reached LIVE. No differences. Render build logs show dependencies installed successfully (psycopg 3.3.9, Pillow 12.3.0, cryptography 46.0.7). Event history showed successful build/deploy events and no Cron run event at verification time.
- The isolated GitHub branch now has a docs-only follow-up commit `6b9577e21f355f718624176bfd84f2fdb2ed4dbd` recording this deployment; remote branch SHA independently verified. Because Render autoDeploy is off, the live service remains on code commit `244dd17e9e1269ea2dce3e764e01c82bf1c6ed54`. No PR/merge/main mutation.
- Render Cron billing is active-seconds based with a $1/month service minimum; selected smallest `starter` plan. Sources: https://render.com/docs/cronjobs and https://render.com/docs/compute-plans.
- This is disabled hosted deployment only, not a successful recovery run. No production DB, migrations, secrets, Binance API, media upload or Square publication touched. Producer-side ticket creation is not included; production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 2026-11-30 — First scheduled disabled recovery tick verified
- Render recorded scheduled Cron run `crn-dc67756c6qcc73bao9gg-29932980`: started `2026-11-29T19:00:21Z` and ended `successful` at `2026-11-29T19:00:48.105137Z` (2026-11-30 00:00:48 PKT). This was the scheduled `*/15 * * * *` tick; no manual run was triggered.
- Hosted application log confirms command `python scripts/recover_media_upload_tickets.py --limit 5` started at `19:00:26.145Z`, then emitted `media recovery disabled: MEDIA_RECOVERY_ENABLED is not true` at `19:00:27.872Z`. Render subsequently reported the Cron run successful.
- This verifies the hosted Python 3.14.10 worker starts, imports/executes the recovery entry point, observes the disabled flag, and exits successfully without entering recovery. It is a disabled-path smoke check only—not DB connectivity, migrations, keyring, provider polling, upload, or Square publication acceptance.
- `MEDIA_RECOVERY_ENABLED` remains false; no DB/API/encryption secrets were added. Production remains **NO-GO**; all existing human approval gates remain in force.


### 2026-11-30 — Producer/recovery deployment boundary re-verified
- Read-only inspection of the original dirty worktree confirms the producer-side staged upload integration is present locally: `main.py` wires `upload_authorized_image()` with the PostgreSQL media intent/receipt callbacks, encrypted ticket persistence, presigned storage PUT acknowledgement, and ticket polling; `image_engine.py` contains the staged producer flow.
- The related original-worktree files remain modified and uncommitted: `main.py`, `image_engine.py`, `layer1/publication_runtime.py`, `layer1/publication_postgres.py`, and `layer1/content_generation.py`. These changes were not copied into, committed to, or pushed with the isolated recovery branch. The isolated branch's deployed commit therefore does not include the current local producer implementation.
- Consequence: the deployed Cron Job can safely execute the disabled guard, but it cannot yet reconcile producer-created tickets from this local-only publisher code. Producer integration deployment is a separate review/approval step. Preserve the original dirty worktree exactly; no reset, stash, stage, commit, or push was performed there.
- No live publisher run, media upload, Binance API request, database connection, migration, Square publication, or secret provisioning occurred. Production remains **NO-GO**.


### 2026-11-30 — Local producer/recovery regression validation
- Ran the original dirty worktree's focused unittest regression set across `test_cloudflare_image_generation`, `test_publisher_safety`, `test_publication_runtime`, `test_publication_postgres`, `test_media_ticket_polling`, `test_media_upload_receipts`, and `test_media_recovery_target_guard`.
- Result: **238 tests passed, 29 skipped, 0 failures/errors**. The test process explicitly had `POSTGRES_DSN`, `TEST_POSTGRES_DSN`, `SQUARE_API_KEY`, and media-ticket encryption key variables unset; no database/provider operation was authorized or performed. The skipped tests were left skipped; no PostgreSQL integration acceptance is claimed.
- The first attempt on the host's bare Python failed only because Pillow and psycopg were not installed there. A disposable validation virtual environment at `/tmp/w2e-validation-venv` was then created from the project's existing `requirements-onchain-postgres.txt`; no project dependencies or source files were changed by this setup.
- Original worktree remains unchanged by validation: HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, 54 tracked modified files, 28 untracked files, 0 staged. No source file was staged, committed, reset, stashed, or pushed.


### 2026-11-30 — Approved isolated producer-side media-ticket integration extraction
- User explicitly approved extracting only the producer-side media-ticket integration from the original dirty worktree into a separate isolated review branch. Approval does not authorize deployment, production activation, production DB access/migrations, secret provisioning, Binance live calls, Square publication, PR creation, or merge.
- New isolated worktree: `/tmp/binance-media-producer-deploy`; branch: `deploy/media-ticket-producer-2026-11-30`; base: recovery branch commit `719b33bacd5f23fbdafce3f88f1b99a7b09a5a92` (the recovery branch itself is six commits ahead of `work/module9-continuation-local`). Original worktree remains `/tmp/binance-w2e-continuation` and was not staged, committed, reset, stashed, or pushed.
- Extracted producer scope: `image_engine.py` (validated presign request, allowlisted storage PUT, typed ticket polling, durable staged upload sequence and receipt reuse); `main.py` (production caller wiring plus exact persisted image-receipt verification before publishing); `layer1/publication_postgres.py` (PostgreSQL-fenced media intent claim, including safe pre-PUT `TICKET_ISSUED` lease reclamation); `layer1/publication_runtime.py` (PostgresDraftStore adapter contract and forwarding methods); new `layer1/authorization_snapshot.py` (standalone snapshot-integrity verifier, separated from provider-acceptance implementation to avoid pulling unrelated provider-acceptance work into this branch).
- `PostgresDraftStore` had a real integration gap: publisher wiring called `save_media_upload_ticket` and `mark_media_upload_put_acknowledged`, but the adapter did not expose them. Added a failing adapter contract test first (RED: `AttributeError` for `save_media_upload_ticket`), then added required-method validation and both forwarding methods (GREEN).
- Added explicit fail-closed behavior for image publishing when the durable PostgreSQL media receipt store is unavailable. A test was strengthened to require the explicit PostgreSQL guard; it failed before the guard (RED) and passed after implementation (GREEN). SQLite media-ticket production persistence was intentionally not extracted; image publication without the PostgreSQL receipt store is refused.
- Added focused media producer tests for encrypted ticket persistence before PUT, durable PUT acknowledgement before polling, receipt reuse, upload fencing, PostgreSQL claim/lease behavior, adapter forwarding, exact persisted receipt enforcement, and authorization-snapshot integrity. Provider-acceptance receipt/recovery implementation and unrelated dirty hunks were excluded. No migrations were changed; the isolated recovery branch already contains the required media migrations 0006–0010.
- Verification on the isolated producer branch: `python -m unittest discover -s tests` — **1,398 passed, 72 skipped, 0 failures/errors**. The 72 skips are guarded PostgreSQL integration tests; this does not establish live PostgreSQL acceptance. `compileall`, `git diff --check`, and static migration destructive-DDL scan passed (no DROP/TRUNCATE/DELETE matches). Test environment explicitly unset PostgreSQL DSNs, Square API key, and media-ticket encryption secrets.
- No PostgreSQL connection, migration, secret access/provisioning, Binance API call, media upload, or Square publication occurred. No Render deployment/redeploy, manual Cron run, PR, or merge occurred. The deployed recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`.
- Original dirty worktree rechecked unchanged after extraction and tests: HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, 54 tracked modified files, 28 untracked files, 0 staged. Preserve it exactly.
- Producer branch is a review-only candidate pending commit/push verification; project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Production DB target, migrations/role, key custody, alert owner, and live publication approvals remain outstanding.


### 2026-11-30 — Producer review branch commit/push verified
- Implementation and its test/context updates were committed in the isolated producer worktree as `7599cc79a96f6d3ebfd3241fa2b801e729542a0c` (`Add isolated media-ticket producer integration`).
- Branch `deploy/media-ticket-producer-2026-11-30` was pushed to origin. GitHub independently resolved the remote commit SHA to the same value; comparison against `deploy/media-ticket-recovery-2026-11-29` reports exactly 1 commit ahead and 0 behind.
- The producer branch is review-only. No PR was created, no merge occurred, and Render was not redeployed. The existing recovery Cron remains disabled (`MEDIA_RECOVERY_ENABLED=false`).
- Isolated producer worktree is clean after push. Original dirty worktree remains at HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, with 54 tracked modified and 28 untracked files; it remains untouched.

### 2026-11-30 — Producer branch review fixes: runtime callback wiring and receipt fencing
- Detailed review of `deploy/media-ticket-producer-2026-11-30` found the production `main.py` call created an `ImageUploader` and ticket cipher but did not pass the staged presign/PUT/poll callbacks or durable PostgreSQL receipt/intent callbacks into `upload_authorized_image()`. The helper therefore failed closed before any media upload. Added `_upload_persisted_authorized_image()` and wired the complete callback set from the actual `publisher.postgres_store`.
- Review caught a second interface mismatch while validating the first fix: `publisher.postgres_store` is the raw `PostgresPublicationStore`, not `PostgresDraftStore`; the raw store exposes `load_latest_visual_validation()`, while `visual_validation_is_current_pass()` exists only on the adapter. The production helper now reads the raw store's latest validation and returns true only for `status == PASS` and `validation_version == visual-quality-v3`. Regression coverage uses the raw-store contract and verifies missing PostgreSQL storage fails before uploader/key setup.
- Review also found `save_media_upload_receipt()` could insert a receipt even when no durable upload-intent row existed. It now rejects missing intent rows and requires the persisted intent's owner/fencing token to match before finalizing an `UPLOAD_IN_FLIGHT` intent or accepting an idempotent `COMPLETED` receipt. The transaction rolls back on a missing intent. It deliberately does not require `put_acknowledged_at` for recovery finalization: a storage PUT may have succeeded while its acknowledgement write was lost, and the persisted provider ticket is the recovery evidence.
- TDD coverage: production callback wiring, fail-closed missing-store behavior, and receipt-without-intent rejection. Focused regression tests: **3 passed**. Final isolated-branch full suite after the raw-store contract correction: `python -m unittest discover -s tests` — **1,401 passed, 72 skipped, 0 failures/errors**. The 72 skips are guarded PostgreSQL integration tests; no live PostgreSQL acceptance is claimed. `compileall` and `git diff --check` passed.
- The full test process explicitly unset `POSTGRES_DSN`, `TEST_POSTGRES_DSN`, `SQUARE_API_KEY`, `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY`, and `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID`. No database connection, migration, secret access/provisioning, Binance API request, media upload, or Square publication occurred.
- This is still an isolated review branch only. No PR, merge, Render deploy/redeploy, Cron activation, or production database action is authorized. Recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Preserve the original dirty worktree `/tmp/binance-w2e-continuation` unchanged.

### 2026-11-30 — Final producer review verification and handoff
- Producer callback/receipt guard fix commit: `e891a5e67bc9ba45dfc9eec9ead559200d3b84b2` (`Fix producer media upload callback wiring`). The follow-up contract-test commit `4216d04d88579c9da5abf4ff70cf14e06e068b52` (`Test producer wiring against raw PostgreSQL store`) strengthened the production wiring test to instantiate the actual raw `PostgresPublicationStore` class rather than an adapter-shaped fake.
- After that final test change, local validation again passed: **1,401 tests passed, 72 skipped, 0 failures/errors**; `compileall` and `git diff --check` passed. The test process explicitly unset PostgreSQL DSNs, Square API key, and media-ticket encryption key variables. No live PostgreSQL integration acceptance is claimed because the 72 guarded DB tests were skipped.
- Remote producer branch was independently verified at `4216d04d88579c9da5abf4ff70cf14e06e068b52` immediately after the test commit push. GitHub compare against `deploy/media-ticket-recovery-2026-11-29` reported **4 commits ahead, 0 behind**. GitHub pull-request lookup for this branch returned no PR; GitHub commit check-runs and Actions workflow-runs both returned zero, so no hosted CI result exists. Remote `main` remains `895b42403aa676f2b509aba8d0e31321a14a1e4f`.
- The producer worktree was clean after the test commit push. This branch remains review-only; no PR was created, no merge or Render deployment/redeploy occurred, and the recovery Cron remains disabled (`MEDIA_RECOVERY_ENABLED=false`).
- Original worktree `/tmp/binance-w2e-continuation` remains at HEAD `536dd352c98333a152de8f2c15ebff3c112bc947` with **54 tracked modified files, 28 untracked files, and 0 staged files**. It was not reset, stashed, staged, committed, or pushed.
- Outstanding human gates remain unchanged: select/approve the exact publication DB target; approve migrations and least-privilege DB role; assign key owner and independent recovery custodian; provision/rotate secrets; set alert destination/operator; approve any production enablement, live Binance media upload, Square publication, PR, merge, or Render redeploy. Until these are explicitly approved and validated, project status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### 2026-11-30 — PostgreSQL media failure propagation and quota safety
- Continued producer-branch review found that `upload_authorized_image()` sanitized PostgreSQL `OperationalError`/`InterfaceError` from visual-validation lookup, receipt lookup, intent claim, ticket persistence and intent-start callbacks into generic `ValueError`. That hid durable-store outages from the scheduler. The main upload exception handler also released quota without first classifying PostgreSQL transport/session failures.
- TDD RED reproduced all five wrapped-callback failures and both missing quota-handler tests. GREEN now preserves psycopg transport/session exception types from those media callbacks, and `main.py` routes upload failures through `_handle_media_upload_failure()`: PostgreSQL connection loss propagates to the scheduler before quota release, leaving the reservation RESERVED for supervised reconciliation; ordinary provider/policy failures continue to release quota. The direct PUT-ack and receipt-store callbacks already propagate their database errors and are covered by the same main handler.
- Focused regression: **3 tests passed** (the media callback test exercises five distinct persistence failure points; two quota tests verify PostgreSQL preserve-vs-SQLite release behavior). Final full suite after this change: **1,404 passed, 72 skipped, 0 failures/errors**. `compileall` and `git diff --check` passed.
- The full test process explicitly unset `POSTGRES_DSN`, `TEST_POSTGRES_DSN`, `SQUARE_API_KEY`, `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY`, and `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID`. No database connection, migration, secret access/provisioning, Binance API request, media upload, or Square publication occurred. The 72 guarded PostgreSQL integration tests remain skipped; no live DB acceptance is claimed.
- This is still an isolated review branch only. No PR, merge, Render deploy/redeploy, Cron activation, or production DB action is authorized. Recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Preserve the original dirty worktree `/tmp/binance-w2e-continuation` unchanged.

### 2026-11-30 — Approved producer integration merge and safe integration target
- User replied **“Approved all”** to the pending approval list. Opened producer review PR `#17` (`deploy/media-ticket-producer-2026-11-30` → `deploy/media-ticket-recovery-2026-11-29`) and verified it was mergeable. PR #17 was successfully merged using the expected head SHA `dff6d112f5ce4cef28227d9ede98aa7e9749cf50`; merge commit is `03c2de9536c435fa31067c22966394947ed765d3`. The producer changes are now part of the isolated recovery branch. No merge to `main` and no deployment occurred.
- The recovery branch now has a clean 13-commit delta over `work/module9-continuation-local` (base SHA `536dd352c98333a152de8f2c15ebff3c112bc947`), with the media recovery foundation plus producer integration. GitHub compare reports 13 ahead / 0 behind.
- Direct PR from the recovery branch to `main` is **not safe**: GitHub compare reports the recovery branch and `main` are diverged, with 378 commits ahead and 46 behind from merge base `1daf19b132a5bef4ed6bd0b0f485483b92249258`. Do not create a recovery-to-main PR or attempt to merge/rebase/cherry-pick this history without a deliberate baseline/integration plan.
- `work/module9-continuation-local` remains remotely at base SHA `536dd352c98333a152de8f2c15ebff3c112bc947`. The local original worktree `/tmp/binance-w2e-continuation` still has 54 tracked modified files, 28 untracked files and 0 staged files. A PR from recovery to the work branch is the narrow review target; do not merge it into the work branch while the local original worktree is dirty, because that would move the remote base out from under the uncommitted local work.
- Operational gates remain unchanged: production DB target/migrations/role, key ownership and recovery custodian, secret provisioning/rotation, alert operator, live Binance/Square activity, Render redeploy and Cron activation remain unperformed. Cron remains `MEDIA_RECOVERY_ENABLED=false`; production status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### 2026-11-30 — Work-branch integration PR opened
- Created PR `#18` (`deploy/media-ticket-recovery-2026-11-29` → `work/module9-continuation-local`): https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/18. It proposes the 14-commit recovery + producer delta against the exact original remote work-branch base `536dd352c98333a152de8f2c15ebff3c112bc947`. GitHub PR metadata currently reports open and mergeable; no review submissions and no associated Actions workflow runs are present.
- PR #18 has intentionally **not** been merged. The original local worktree still contains 54 tracked modifications and 28 untracked files; merging the remote work branch underneath that dirty local checkout would create avoidable divergence/conflict risk. Keep the local worktree unchanged and review/reconcile its outstanding work before merging the remote PR.
- PR #17 is closed/merged into the isolated recovery branch only. The recovery branch is still not being proposed directly to `main`: compare against `main` remains 378 ahead / 46 behind from a different merge base. No main PR, main merge, production migration, secrets, live Binance/Square action, Render redeploy or Cron activation occurred.
- Recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; production status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 2026-11-30 — Recovery + original dirty-worktree integration review
- Created isolated review worktree `/tmp/binance-integration-review` on branch `integration/review-original-dirty-2026-11-30`, based on `work/module9-continuation-local` at `536dd352c98333a152de8f2c15ebff3c112bc947`. Captured the original dirty snapshot as sandbox-only commit `13013b8`; this includes exactly the original 54 tracked modifications and 28 untracked files (82 paths total). The original worktree was not staged, committed, reset, stashed, or edited.
- Merged `origin/deploy/media-ticket-recovery-2026-11-29` at `0c4cd98ba33ba77982b472b189f748099db951e0` into the isolated sandbox. Resolved source/test/documentation conflicts by preserving the local on-chain, publication-acceptance, projection-recovery and context work while retaining the reviewed recovery/producer changes. Removed the stale GitHub Actions media-recovery workflow from this integration candidate because it consumed GitHub Secrets while the approved recovery runtime uses Render-owned secret custody; the dedicated Render Cron remains disabled.
- Integration fixes retained: `PostgresDraftStore` now forwards encrypted ticket persistence and PUT-ack methods; production upload wiring uses the raw `publisher.postgres_store`; psycopg transport/session failures propagate to scheduler supervision without releasing reserved quota; media publication requires PostgreSQL receipts (SQLite-only receipts cannot authorize an image POST); receipt completion requires an existing upload-intent row and exact owner/fencing-token binding; recovery target validation requires an explicit `POSTGRES_ALLOWED_DATABASE` plus exact host/TLS checks.
- A first focused test run exposed a verifier-mocking contract mismatch after introducing `layer1.authorization_snapshot`; regression tests were updated to patch the canonical verifier. A separate publisher test was corrected to assert that a SQLite-only receipt cannot authorize production image publication. These were actual integration defects, not skipped tests.
- Focused suites passed, including image/producer, target guard, receipt lifecycle, runtime adapter, publication PostgreSQL, publisher safety, recovery runtime contract, authorization snapshot and scheduler safety tests. Full repository suite: **1,503 passed, 78 skipped, 0 failures/errors**. `compileall` and `git diff --check` passed. All 78 skipped tests are guarded PostgreSQL integration tests; no live PostgreSQL acceptance is claimed. Test process explicitly unset PostgreSQL DSNs, Square API key and media-ticket encryption-key variables.
- No DB connection/migration/role change, secret retrieval/provisioning, Binance API request, storage PUT, Square publication, Render deploy/redeploy, or Cron activation occurred. Render recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`. No GitHub push, PR merge, or main-branch action has yet occurred from this sandbox.
- Original worktree rechecked unchanged: HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, **54 tracked modifications, 28 untracked files, 0 staged**. Recovery worktree/branch is preserved separately. PR #18 remains open and unmerged; it has no submitted reviews or GitHub Actions checks. This sandbox is the candidate for a replacement integration PR after final diff review.
- Project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Outstanding production gates remain exact publication DB approval, media migrations and least-privilege role acceptance, key owner and independent recovery custodian, secret provisioning/backup, alert destination/operator, and separate live provider/publication authorization.


### 2026-11-30 — Work-branch integration merge completed and verified
- Reconciled integration PR **#19** (`integration/review-original-dirty-2026-11-30` → `work/module9-continuation-local`) was merged successfully by GitHub. Merge commit: `8216db1cfc796bed76dffb9f460785850c0b552e`; PR head: `0f022687a00156576eafa131370764395032788d`; base before merge: `536dd352c98333a152de8f2c15ebff3c112bc947`.
- Earlier PR **#18** was also marked merged/closed after PR #19; its head `0c4cd98ba33ba77982b472b189f748099db951e0` is an ancestor of the merged work-branch commit. Its merge commit SHA is PR #19's head `0f022687...`, so it adds no duplicate code beyond the reconciled merge already contained in PR #19.
- GitHub API and direct Git remote verification both report `work/module9-continuation-local` at `8216db1cfc796bed76dffb9f460785850c0b552e`. PR #19 was `mergeable_state=clean`; no GitHub check-runs or workflow runs existed, and the branch had no protection/rulesets. Local full-suite validation remains the available test evidence: **1,503 passed, 78 skipped, 0 failures/errors**. The 78 skipped are guarded PostgreSQL integration tests.
- The isolated integration worktree `/tmp/binance-integration-review` was fast-forwarded to the canonical remote work-branch merge commit and is clean. The original worktree `/tmp/binance-w2e-continuation` remains deliberately untouched at old base SHA `536dd352c98333a152de8f2c15ebff3c112bc947` with 54 tracked modifications, 28 untracked files and 0 staged; do not pull/rebase it until its dirty snapshot is deliberately reconciled against the merged branch.
- Remote `main` was not a target and remains unchanged. No DB connection/migration/role change, secret provisioning, Binance API call, storage PUT, Square publication, Render deploy/redeploy or Cron activation occurred. Render recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 2026-11-30 — Latest post-merge continuation checkpoint
- Remote work branch `work/module9-continuation-local` is at `420b7c0488f3fa828cedc30b75a6d07181f3204f`; clean canonical worktree is `/tmp/binance-integration-review`. The original dirty worktree remains preserved separately at old base `536dd352c98333a152de8f2c15ebff3c112bc947` with 54 modified + 28 untracked, 0 staged. Do not resume from that stale checkout.
- PR #19 merged the reconciled original snapshot + media recovery/producer integration into the work branch. PR #18 was subsequently closed/marked merged because its recovery head is an ancestor of the PR #19 merge. Main remains unchanged at `895b42403aa676f2b509aba8d0e31321a14a1e4f`.
- Full suite on reconciled code: 1,503 passed, 78 skipped, 0 failures/errors; skips are guarded PostgreSQL integration tests. `compileall` and `git diff --check` pass. Typed provider terminal failure handling and migration 0010 are present; the older Section 393 unresolved-status note is superseded.
- Render recovery Cron remains on older recovery branch with auto-deploy disabled and `MEDIA_RECOVERY_ENABLED=false`; latest retrieved logs show only the disabled guard. No branch switch, redeploy, DB migration, secret provisioning or live provider/publication action was done.
- Master audit Section 394 records the reconciliation and current deployment boundary. Overall status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Continue with local/static review until DB, key custody, alert ownership and deployment approvals are explicitly resolved.

### 2026-11-30 — Render branch-aligned redeploy and EVM finality audit addendum
- Render Cron `binance-media-upload-recovery` now has a live deployment at commit `c8760021508dd3881158bc72a2f0d43aa04b9a59` from `work/module9-continuation-local`. Deploy ID `dep-dc6cm4t6e07s73dhup30` reached `live` at `2026-11-30T01:02:31.850975Z`; build logs confirm the exact branch/commit checkout and successful dependency install/build.
- Service schedule, plan, region, commands, auto-deploy-off setting and environment configuration were not changed. No environment variables were updated. The 01:00Z scheduled run before deployment logged the disabled guard; verify the first post-deploy scheduled run separately. No manual run, DB/provider/upload/publication action or Cron activation.
- Static EVM worker audit found canonical header cross-checks already exist (parent continuity, transaction index/hash binding, event block hash normalization and canonical journal binding). No new issue or code change was justified; avoid duplicating existing findings.
- GitHub Actions workflow runs for `c876002...`: none. Deployment success is not CI or production acceptance. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**; DB target/roles, key custody/backup/rotation, alert operator and live provider/publication gates remain open.

### 2026-11-30 blocker-closure checkpoint — CI branch alignment
- The existing safety workflow's push and PR filters now include `work/module9-continuation-local`; commit `921fdecdd2f167f00ac9bda98b8f47d5272666ae` is pushed and remote-verified.
- This removes the branch-filter exclusion only. Hosted run success, required-check enforcement and branch protection remain unaccepted until separately verified.
- Render recovery remains disabled; post-deploy scheduled smoke is not verified. No production or live publishing operation is authorized by this checkpoint.

## Continuation update — 2026-11-30 (post media/EVM safety review)

- Current working integration tree: `/tmp/binance-integration-review`, branch `integration/review-original-dirty-2026-11-30`; last committed/pushed SHA before current uncommitted EVM changes is `4ac74d5a712d42d007537523e14e4ea33a86b845`.
- `db48d8c`: SQLite media receipt finalization now requires a persisted `UPLOAD_IN_FLIGHT` intent with exact owner/fencing token. Full local suite at that checkpoint: 1,504 passed, 78 skipped.
- `4ac74d5`: media upload start now rechecks latest visual PASS under SQLite `BEGIN IMMEDIATE` or PostgreSQL shared validation advisory lock before the durable `UPLOAD_IN_FLIGHT` transition. Full local suite: 1,505 passed, 78 skipped; hosted run `46405736209` passed. AUD-IMG-002 remains partially remediated because post-transition rejection can still orphan an already authorized in-flight media object; cleanup/cost policy remains open.
- Current uncommitted AUD-ONCHAIN-031 fix: old-fork `removed=true` logs are not bound to replacement canonical transaction indexes and are never normalized as canonical events. Previously persisted events are tombstoned by canonical block reorg reconciliation; unknown removed identities are ignored; contradictory canonical block hash/removed flag and duplicate removed positions fail closed. Mixed removed/canonical, old-fork index movement, unknown identity, reorg tombstone and restart/replay tests are covered. EVM worker/provider suite: 165 passed. Full repository suite: 1,508 passed, 78 skipped; the restart-only assertion was then rerun in the focused EVM suite.
- AUD-ONCHAIN-013 current status reconciled: shared validator and EVM worker restrict supported token standard to ERC20/ERC-20. Intelligence tests: 48 passed.
- No production/disposable DB, live provider, secret, migration, media upload, Square post, Render configuration, Cron activation, deployment or main-branch change occurred during this continuation. Main remains separate; no production certification is implied.
- Release decision remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Remaining human/operational gates include production target/roles/migrations/TLS, media key custody and recovery, alert/operator ownership, source authenticity and mapping freshness, approved cursor/response budgets, controlled provider/media/Square acceptance, and repository governance.

## Continuation update — 2026-11-30 (opportunity decision persistence hardening)

- Current branch/worktree: `/tmp/binance-integration-review`, `integration/review-original-dirty-2026-11-30`; last pushed SHA before current uncommitted change `91b859a05e956d74b2df4c37b8ab724405d5d76f`.
- `db48d8c`: SQLite media receipt requires persisted fenced upload intent. `4ac74d5`: visual PASS revalidation at durable upload-start linearization point; hosted CI passed run `46405736209`. AUD-IMG-002 remains partial because post-start rejection may orphan in-flight media.
- `91b859a`: removed EVM old-fork logs are ignored before canonical transaction-index binding; prior events are tombstoned through canonical reorg reconciliation. EVM worker/provider suite 165 passed; full local suite 1,508 passed/78 skipped; hosted CI run `46406735037` passed.
- AUD-ONCHAIN-013's shared mapping validator and worker both restrict EVM token standards to ERC20/ERC-20; tests 48 passed.
- Current AUD-M14-003: both SQLite/PostgreSQL opportunity-decision save/load boundaries reject PROCEED until authenticated evaluator-issued proof exists. This is a defensive DEFER-only persistence guard, not scoring-policy approval. Four new regressions pass; combined opportunity/publication tests 158 passed, 31 skipped. Full isolated repository suite 1,512 passed, 78 skipped, 0 failures/errors; hosted CI remains pending.
- Production release remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. No production DB, migration, live provider, secrets, media PUT, Square publication, Render setting or Cron activation occurred.

## Continuation update — 2026-11-30 (PostgreSQL projection apply)

- Last pushed SHA before current uncommitted change: `13b5dc784f66bb41e68a9972d438a8a729375656` on `work/module9-continuation-local`; current worktree `/tmp/binance-integration-review` contains uncommitted PostgreSQL projection apply/CLI work.
- PostgreSQL `recover_postgres_publication_projections(apply=True)` now locks canonical `posts` and secondary `post_analytics`, re-reads under lock, rebuilds missing analytics, then appends JSONL under the shared cross-process lock. DB/file split commit remains recoverable by rerun.
- CLI PostgreSQL apply is restricted to explicit DSN / `TEST_POSTGRES_DSN` validated against `binance_onchain_test`, host allowlist, verify-full TLS and channel binding; generic `POSTGRES_DSN` is dry-run only.
- Guarded disposable DB acceptance: combined publication PG + projection recovery tests 90 passed, 0 failed, 0 skipped. New real test rebuilt one analytics row and JSONL projection, reran idempotently and cleaned up. Read-only cleanup check: 0 matching posts, 0 matching analytics. No migrations applied. Full local suite after apply/CLI changes: 1,516 passed, 79 skipped, 0 failures/errors; compileall and diff-check pass.
- Remaining AUD-PUB-005 work: recovery scheduling, alerting/operator, backup/restore and untested network filesystem/Windows/power-loss behaviors. Overall project remains PARTIAL / NOT PRODUCTION-READY / NO-GO.

## Continuation update — 2026-11-30 (XRPL/Solana cursor budgets)

- Last pushed SHA before current uncommitted cursor-budget work: `651ff2214b56bf07ac16a5a8ac698a3e757fb226` on `work/module9-continuation-local`; hosted CI run `46410206222` passed.
- User approved all remaining blocker fixes. Opaque cursor budgets are now standardized: 4 KiB per marker/token, 1 MiB serialized checkpoint, 10,000 cumulative seen markers/tokens. New shared `MAX_ONCHAIN_OPAQUE_CURSOR_HISTORY_ENTRIES` is enforced in both XRPL and Solana; persisted over-limit histories fail before provider calls and newly over-limit tokens fail before page/checkpoint commit.
- TDD: four new XRPL/Solana history-limit regressions; combined XRPL/Solana/SQLite ingestion suites 147 passed. PostgreSQL + SQLite 1 MiB checkpoint contract tests 2 passed. Full suite after these latest changes remains pending.
- Over-limit fixed ranges are left unchanged and require reviewed operator recovery/replay; no automatic cursor reset/skip. AUD-ONCHAIN-030/032 partially remediated, not closed. Overall project remains PARTIAL / NOT PRODUCTION-READY / NO-GO.


## 2026-12-12 — Production database topology supersession (PR #62/#63)

The 2026-11-29 audit sections above describe the then-existing split topology (binance_bot_production for CMS and a separate publisher candidate). That topology is historical and is superseded by the 2026-12-11 production-only bootstrap recorded in PR #62: the production-only Neon project Binance-bot-production-only (billowing-wildflower-89660878), primary branch br-damp-bird-bi3ouq70, database binance_publisher_production, now contains both the publisher schema and the CMS announcement-worker ledger schema. The CMS worker and importer production roles were provisioned in this same database; the Render CMS worker was moved to its production worker role on this target.

For the read-only production DB connection acceptance workflow, each secret has its own explicit approved target entry even though the current intended database and direct endpoint are the same for all three roles:

- POSTGRES_DSN → binance_publisher_app on binance_publisher_production.
- ANNOUNCEMENT_DATABASE_URL → binance_announcement_importer_prod on binance_publisher_production.
- BINANCE_ANNOUNCEMENT_DATABASE_URL → binance_announcement_worker on binance_publisher_production.

The ANNOUNCEMENT_DATABASE_URL repository secret was previously recorded as still pointing at its older target and requiring replacement. Its current value is not read or assumed by this audit; acceptance must fail closed until the secret is confirmed to target the production-only database and exact approved host. Do not expose connection strings in logs or documentation. This topology note does not authorize secret changes, database writes, publishing, or CMS ingestion.
