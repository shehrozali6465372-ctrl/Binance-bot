# Repository-wide Codex review guidance

## Code Review Rules

### Production safety and release boundaries
- Treat production publishing, CMS ingestion, media recovery, database migrations, credential rotation, deployment changes, and scheduler changes as high-risk. Flag any path that can activate or mutate these without explicit, narrowly scoped authorization, independent preflight checks, and a fail-closed rollback/recovery path.
- Never infer production readiness from unit tests, a green CI run, a successful deployment, or a single backup/restore run. Require evidence for the exact production target, identity, configuration, and acceptance criteria; distinguish disposable/staging evidence from production evidence.
- Flag any code that logs, returns, persists insecurely, or exposes API keys, tokens, DSNs, encryption material, signed URLs, private user data, or secret-bearing exception text.

### Data integrity, backup, and recovery
- Trace critical writes end-to-end: authorization, idempotency, concurrency/locking, transaction boundaries, retries, crash recovery, and durable receipts. Flag partial commits, duplicate side effects, unsafe retries, stale authorization snapshots, and race conditions.
- For PostgreSQL and SQLite, inspect role/ownership boundaries, grants, RLS where applicable, TLS verification, migration ordering/checksums, lock semantics, transaction nesting, and compatibility with supported server versions.
- Treat encrypted backup success as distinct from recoverability. Check encryption/decryption identity, object integrity, retention/Object Lock, restore isolation, schema/data/role/ACL validation, measured RPO/RTO, and evidence freshness. Do not treat manual workflow_dispatch runs as proof that native schedules are healthy.
- Ensure backup and recovery monitors fail visibly and accurately; do not silence alerts, weaken slot calculations, or count dispatched/in-flight work as completed recovery.

### Providers, ingestion, and content correctness
- Trace each external provider from configuration and authentication through transport, response validation, freshness, provenance, normalization, fallback, rate limits, retry policy, and failure behavior. Flag unverified or silently degraded data.
- Verify Binance announcement/listing and on-chain evidence is authoritative, time-bounded, deduplicated, provenance-preserving, and resistant to stale, spoofed, malformed, or conflicting inputs.
- Check AI-generated content for unsupported claims, source drift, hallucinated figures, unsafe prompt/data boundaries, disclosure/tag/campaign policy violations, and QA bypasses.

### Security and infrastructure
- Threat-model public endpoints and webhooks for authentication, authorization, replay, SSRF, injection, path traversal, request-size abuse, rate limiting, CORS, and denial of service.
- Verify GitHub Actions permissions are least-privilege, secrets are scoped, untrusted PR code cannot access privileged secrets, artifacts are safe, and workflow triggers/concurrency/cancellation cannot corrupt critical jobs.
- Verify Render and Cloudflare environment separation, ingress restrictions, deployment provenance, secret bindings, cron ownership, health checks, and rollback behavior. Staging proof must never be represented as production proof.
- Check dependencies, lockfiles, pinned actions/images, build provenance, supply-chain exposure, and vulnerable or abandoned packages.

### Review quality
- Follow consequential behavior across module boundaries rather than reviewing changed lines in isolation. Inspect callers, callees, schemas, migrations, configuration, workflows, tests, and operational runbooks where they affect the behavior.
- Prioritize concrete exploitable or production-impacting defects. For each finding, state severity, exact file/line, triggering condition, impact, and a practical remediation. Do not invent findings or report speculative risks as confirmed defects.
- Identify missing tests for failure paths, concurrency, retries, malformed inputs, authorization boundaries, recovery, and production configuration drift.
- Preserve the project's existing architecture and safety constraints. Do not recommend enabling production publishing, CMS ingestion, media recovery, or weakening release gates as a shortcut.
- A review is not a production acceptance certificate. Explicitly list unverified areas and evidence gaps; do not claim exhaustive coverage unless the reviewed source and operational evidence support it.

## Review operating context
This repository is a multi-module Binance Square Write-to-Earn production system. Review the complete system context when relevant: market intelligence; Binance listing/announcement intelligence; on-chain intelligence; event lifecycle; evidence verification; deep research; opportunity evaluation; AI content generation; factual/semantic QA; image generation and visual QA; CMS ingestion; publication authorization; media upload/recovery; PostgreSQL/SQLite persistence; encrypted backups and disaster recovery; GitHub Actions; Render services/cron; Cloudflare Workers; external provider integrations; observability and release gates.

Production publishing and CMS ingestion remain NO-GO unless every documented production gate is independently evidenced and the owner explicitly authorizes activation. Never infer that authorization from this review request.
