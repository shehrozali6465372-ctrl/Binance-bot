# Module 9 — Provider response attestation design (AUD-ONCHAIN-001)

**Status:** DESIGN PROPOSAL ONLY — no production trust policy or implementation activated\
**Finding:** AUD-ONCHAIN-001 — HIGH / PARTIALLY REMEDIATED / OPEN\
**Scope:** Provider response provenance from HTTPS transport through normalized on-chain events, acceptance receipts, persistence, and evidence replay.

## 1. Problem statement

The existing version-1 Module 9 HMAC acceptance receipt binds a trusted key holder's signature to an `EligibilityDecision` + `OnChainAssetMapping` + `OnChainObservation` application snapshot. It detects later tampering with that snapshot when the verification key and trusted key ID are configured. It does not establish that the snapshot came from the named upstream provider.

The current provider transport reads bounded HTTP response bytes, parses JSON, returns decoded values, and discards the raw response bytes. `ProviderDataPage` contains provider/network/scope and page/finality metadata but no request digest, response digest, endpoint identity proof, or transport receipt. Worker code normalizes the returned records and persists them. The downstream acceptance engine accepts caller-constructible dataclasses and signs the supplied snapshot if its signing key is configured.

A local HMAC is not an upstream provider signature. Unless a provider publishes a verifiable response-signing protocol, the strongest honest claim is: a controlled ingestion service received these bytes over a verified TLS connection from an explicitly configured provider endpoint, validated the response, and attested to the exact normalized projection.

## 2. Current evidence and limitations

- `layer1/onchain_providers.py:144-167` validates HTTPS URL syntax, configures the default no-redirect opener, and stores the endpoint. This is useful transport hardening, but not a persisted provider response attestation.
- `layer1/onchain_providers.py:183-205` and `:223-255` read bounded raw bytes, decode JSON, validate a basic RPC envelope, and return only the decoded object/result. The raw bytes and request/response association are not carried forward.
- `layer1/onchain_providers.py:270-288` defines `ProviderDataPage` with provider/network/scope/records/pagination/finality fields only; no source-response digest or receipt exists.
- `layer1/onchain_evm_worker.py:195-238`, `layer1/onchain_bitcoin_worker.py:208-251`, `layer1/onchain_solana_worker.py:247-314`, and `layer1/onchain_xrpl_worker.py:225-292` validate response-shaped records and persist normalized events. They do not receive a cryptographically verifiable transport receipt.
- `layer1/onchain.py:72-105` defines `OnChainObservation` and `OnChainValidationResult` without a provider response digest, source request identity, or transport attestation field.
- `layer1/onchain.py:218-252` verifies the HMAC over the observation and validation envelope. `:254-283` signs the supplied eligibility/mapping/observation snapshot. Neither operation verifies a provider response.
- `layer1/onchain_aggregation.py:146-185` checks the shape and age of caller-supplied Binance Spot eligibility fields, then invokes the acceptance engine; it does not independently verify a fetch-bound Spot receipt or raw provider response.
- `tests/test_onchain_intelligence.py:18-29, 43-76` constructs synthetic eligibility, mapping, and observation objects directly. This is valid unit-test isolation, but it demonstrates that the acceptance API's inputs are application objects, not objects whose origin is established by the provider transport.
- Repository search found no `main.py` activation of the four Module 9 workers/aggregator or `evidence_from_onchain_observation`; the lower-level library path is not the deployed runtime's current evidence path.

## 3. Required trust model

1. **Configured source identity:** an operator-approved provider ID, network ID, exact HTTPS hostname, endpoint profile, and allowed RPC method set. Never persist credential-bearing endpoint URLs or raw API keys.
2. **Transport assurance:** use the platform TLS stack with certificate-chain and hostname validation; reject redirects; define proxy/environment trust policy explicitly; do not claim TLS provides a provider-signed payload.
3. **Request binding:** canonicalize and hash the request method and non-secret parameters. Exclude credentials and redact secret-bearing endpoint paths. Bind network, scope, range, page/cursor identity, and protocol version.
4. **Response binding:** hash the exact bounded response bytes before JSON parsing. Preserve the response status, selected non-sensitive headers, byte length, receipt timestamp, and raw-response SHA-256. Do not persist secret-bearing headers or unbounded bodies.
5. **Semantic binding:** hash a deterministic, versioned normalized projection that binds every emitted event/record to the exact request and response receipt. Include the canonical block/ledger header evidence used to derive event block identity and time.
6. **Trusted attestation:** only a narrowly scoped ingestion signer may issue the receipt after transport, schema, scope, finality, and canonical-header validation. The downstream acceptance engine must verify the receipt and derive the observation from the receipt-bound normalized record; it must not accept arbitrary caller-built `OnChainObservation` as trusted source evidence.
7. **Persistence/replay:** persist receipt, normalized projection hash, key ID, authority ID, provider profile ID, and schema version atomically with each event/page/checkpoint. Reverify signatures, allowlists, request/response/projection hashes, and exact event-to-projection binding on restore. Support trusted historical keys during rotation.
8. **Honest provenance labels:** use `TLS_PROVIDER_RESPONSE_ATTESTED` (or equivalent) for the application attestation. Reserve `PROVIDER_SIGNED` for a provider's independently verifiable signature scheme. Do not conflate these states.

## 4. Design boundaries

- A raw-response hash alone is not authentication; an attacker who can replace both payload and hash can recompute it.
- A worker HMAC receipt authenticates the worker's attestation only if signing-key custody and process access are restricted. It does not protect against compromise of that worker or signer.
- HTTPS authenticates the configured endpoint under the trust roots and hostname checks of the runtime. It does not protect against a compromised provider, compromised CA/trust store, compromised local host, or semantically false provider data.
- Multiple RPC methods used to derive one event (transaction page, canonical block header, finalized head) must each have a distinct request/response receipt and be linked into one derivation manifest. A receipt for only the transaction page is insufficient if canonical block time/hash came from a separate call.
- Do not add endpoint hostnames, provider independence groups, TLS pinning, provider response-signature algorithms, or TTLs by guesswork. Obtain owner approval and provider documentation first.

## 5. Proposed implementation sequence (not yet authorized)

1. Approve the source profile matrix: provider IDs, exact hosts, network/method matrix, proxy policy, endpoint identifiers, TLS policy, and credential handling.
2. Define immutable `ProviderRequestIdentity`, `ProviderResponseAttestation`, and `NormalizedRecordAttestation` contracts with strict finite canonical JSON, domain separation, schema versioning, bounded fields, and no secrets.
3. Extend the default transport to return a typed response envelope containing decoded JSON plus raw response digest/length/status/receipt time and a canonical request digest. Keep existing public adapter return shapes backward-compatible only if provenance cannot be silently dropped; otherwise make provenance mandatory for production worker paths.
4. Bind adapter parsing outputs to those envelopes. For every worker, link all relevant response receipts (page, transaction details, canonical block/ledger headers, finalized head) to a versioned derivation manifest.
5. Restrict receipt issuance to the trusted ingestion boundary. Inject signer capability into the transport/adapter worker only; do not make arbitrary library callers able to sign arbitrary observation-shaped objects.
6. Change acceptance to consume verified typed attestation records, not caller-supplied status labels or arbitrary dataclasses. Keep test-only fixtures clearly separated from production acceptance constructors.
7. Persist event/page receipts atomically with canonical event and checkpoint updates; add SQLite and PostgreSQL parity, tamper/replay/fresh-process/key-rotation tests.
8. Add worker-to-aggregator integration tests proving the final normalized event and acceptance evidence are derived from the exact attested response chain.
9. Only after isolated tests pass, separately approve worker runtime wiring and disposable PostgreSQL acceptance. Production activation remains a separate change.

## 6. Required adversarial acceptance tests

- Replace response bytes while retaining an old receipt; reject.
- Replace request method/parameters, network, scope, block range, page cursor, or endpoint profile; reject.
- Change a normalized record while keeping the raw response digest; reject projection/derivation binding.
- Rebind an event to a different canonical block header, block time, transaction index, or contract/mint; reject.
- Supply a caller-constructed `OnChainObservation` and fabricated `ACCEPTED` result without a valid trusted ingestion receipt; remain UNVERIFIED.
- Supply a valid HMAC receipt for a different authority, provider profile, key ID, or schema version; reject.
- Tamper with persisted response receipt, derivation manifest, normalized projection, event row, or checkpoint independently; fail closed on fresh-process restore.
- Rotate keys while preserving verification of previously trusted receipts; reject removed/untrusted key IDs.
- Confirm redirects, untrusted TLS certificates, hostname mismatch, proxy override, malformed content length, oversized response, and invalid RPC envelope fail closed.
- Verify no API key, credential-bearing URL, authorization header, or raw secret is persisted, logged, or included in hashes exposed to users.

## 7. Closure criteria

AUD-ONCHAIN-001 cannot close until the approved provider trust profile exists, the raw request/response-to-normalized-event chain is verifiably bound, the signer is isolated at the ingestion boundary, all persistence paths reverify receipts after restart, adversarial tests pass for both stores, and a separately approved disposable PostgreSQL worker/aggregator acceptance run succeeds. No live provider or production database is required for the ordinary unit/integration suite.

**Current disposition remains HIGH / PARTIALLY REMEDIATED / OPEN.** No provider policy, runtime wiring, production key, database, migration, deployment, publication, commit, or push is authorized by this design note.

## 8. Implementation revalidation — 3 December 2026

The original sections above are the design baseline, not a description of the current tree. A repository audit found that several transport and durable-page controls have since been implemented:

- `ReadOnlyJsonRpcTransport` hashes the canonical non-secret request identity and exact bounded raw response bytes before JSON parsing. It records response length/status/time, the canonical HTTPS-origin fingerprint, and the leaf certificate fingerprint observed after the default verified TLS handshake. The default transport rejects redirects and disables environment/system proxies; it uses normal CA-chain and hostname verification. These are transport observations, not provider-signed proofs or certificate pinning.
- Alchemy and XRPL adapters enforce their existing read-only method and endpoint profiles, capture each call's response receipt, and attach ordered receipts to pages/worker runs. Worker capture scopes also retain supporting head/finality/header calls needed for the same ingestion range.
- SQLite and PostgreSQL persist the captured receipts separately from normalized page material, bind each receipt collection to a SHA-256 digest, and reject page-identity replay with different receipt material. The page acceptance signer re-reads the committed page, checks the receipt digest, exact provider/network endpoint profile, page scope, normalized events, canonical block/slot journal and reorg lifecycle, then HMAC-signs the page material and receipt set. Read-after-restart and keyring trust/rotation tests exist.
- 3 Dec 2026 hardening: page-acceptance revalidation now also checks every persisted receipt method against the provider/network read-only method matrix. This closes a gap where a syntactically valid receipt row with a recomputed collection digest could name a non-read RPC method and still reach the signing boundary. SQLite regression: `test_page_acceptance_rejects_persisted_receipt_for_unapproved_rpc_method`.

### Remaining AUD-ONCHAIN-001 gaps

- The raw response bodies are not retained; only digests and bounded metadata are persisted. This supports later integrity comparison only when the trusted ingestion signer and database boundary are intact; it does not permit independent replay of the provider response.
- Receipts are grouped at the ingestion-page/run level. There is not yet a versioned per-event derivation manifest that states exactly which request/response receipts produced each normalized event and each canonical header/time field. Page membership plus canonical journal binding is not equivalent to field-level source derivation.
- The application HMAC is an ingestion-service attestation, not an upstream provider signature. Its assurance depends on signer isolation, runtime integrity, key custody and the trustworthiness of the page material at signing time.
- Exact source contracts for asset mappings, mapping freshness/revalidation, independent corroboration, and project-domain association activation remain unapproved or unimplemented. The separate `MAPPING_SOURCE_AUTHORITY_UNAVAILABLE` guard keeps production mapping acceptance fail-closed.
- PostgreSQL parity must be exercised against a dedicated disposable PostgreSQL instance with the Module 9 migration set and restricted application role. Hosted mocked CI is not live database/provider acceptance.

**Disposition:** The transport receipt and durable page-acceptance slices are implemented and materially reduce the original provenance gap. AUD-ONCHAIN-001 remains HIGH / PARTIALLY REMEDIATED / OPEN until per-event derivation binding, signer isolation, disposable PostgreSQL adversarial acceptance and the remaining approved provider/source policies are demonstrated. No production activation is authorized by this section.

## 9. Per-event derivation implementation boundary — 4 December 2026

**Disposition: IMPLEMENTATION BLOCKED AT THE DATA-CONTRACT BOUNDARY; no incomplete event-to-receipt association is added.** This addendum records a fresh source inspection of the continuation head `60a6b273f7e68b2419bdf0a6e28b2a612716e658`.

### Verified current contract

- `ReadOnlyJsonRpcTransport._record_response_attestation()` computes `request_sha256` from canonical JSON request identity and `response_sha256` from the exact bounded raw response bytes. It returns only digests and bounded metadata; the canonical request identity and raw response bytes are not retained in `ProviderResponseReceipt`.
- `ProviderResponseReceipt` persists sequence, provider, network, method label, request/response digests, response byte count, HTTP status, receive time, endpoint-profile fingerprint and observed TLS leaf-certificate fingerprint. It has no typed request identity, response-record selector, parser/schema version or normalized-record digest.
- `_capture_provider_page_receipts()` and `_capture_provider_run_receipts()` collect ordered receipts. Worker `commit_page()` calls drain the run collector and persist the resulting batch with normalized events and canonical block/slot journals. This is page/run membership, not an explicit per-event dependency graph.
- SQLite and PostgreSQL expose the same `commit_page()` contract. Any derivation manifest must be validated and persisted atomically by both adapters and included in page-acceptance material/revalidation; storing it only in worker memory or an auxiliary unbound file would not close the finding.
- Network derivation is not one-receipt-per-event. EVM events can depend on an `eth_getLogs`/`eth_getBlockByNumber` pair plus finalized-height evidence. Bitcoin can depend on address-history, transaction-detail and one or more canonical block-header responses plus tip/confirmation evidence. Solana can depend on address-signature/transaction, block/slot and finalized-slot/produced-slot calls. XRPL can depend on `account_tx`, ledger-header and validated-head/server-info calls. Exact dependencies vary by adapter and event; page receipt order alone cannot infer them safely.

### Why a safe implementation cannot be inferred from current data

1. `request_sha256` is one-way. A verifier cannot inspect which method parameters, address/contract, block/slot/ledger range, cursor or transaction identifier were requested from the persisted receipt alone.
2. `response_sha256` is one-way and the raw response is discarded. A verifier cannot independently locate a transaction/log/signature record within the response or replay the parser from durable evidence.
3. There is no stable typed record locator contract across EVM logs, Bitcoin transactions, Solana transaction instructions and XRPL payment metadata.
4. Parser version and normalized projection canonicalization version are not recorded alongside an event-to-response dependency.
5. A canonical block/ledger journal proves current canonical consistency under the existing application acceptance model; it does not, by itself, prove which response supplied each event field or timestamp.

A manifest containing only receipt sequence numbers, page IDs, event IDs or hashes of the already-normalized event would be a correlation record, not a verifiable derivation proof. It must not be represented as closing AUD-ONCHAIN-001.

### Minimum next contract (proposal; not yet implemented or policy-approved)

A versioned per-event manifest should bind, at minimum:

- `manifest_version`, `canonicalization_version`, and a stable parser/normalizer identifier;
- immutable event identity and digest of the complete canonical normalized event projection;
- one or more response receipt content IDs (derived deterministically from the full immutable receipt contract, not sequence alone);
- typed, bounded request identity sufficient to verify method + non-secret parameters + network + scope + range/cursor/transaction selector against the request digest;
- typed response record locator(s), such as JSON-RPC result path plus log index/transaction index, REST transaction ID, Solana signature/instruction index, or XRPL transaction hash/metadata selector;
- explicit field dependency groups distinguishing event payload fields from canonical block/slot/ledger header fields and finality evidence;
- a deterministic canonical header digest/reference and the exact receipt(s) that supplied it.

The ingestion boundary must derive this manifest from adapter/transport-produced typed envelopes; callers must not be allowed to fabricate arbitrary manifests. Both stores must validate scope/provider/network consistency, event uniqueness, receipt existence, request/record selector consistency, canonical projection hashes and atomic page association. Page HMAC material and fresh-process revalidation must include the complete manifest. SQLite/PostgreSQL parity, tamper/replay tests and a disposable PostgreSQL acceptance run are required.

### Required engineering decisions before coding

- Whether bounded canonical request identities and response record locators may be persisted (they must exclude API keys, credential-bearing URLs, authorization headers and secret query/path values).
- Whether exact raw response bytes may be retained in bounded encrypted/object storage for parser replay, or whether the approved claim is intentionally limited to digest-bound, non-replayable application attestation. These are materially different assurance levels.
- The canonical JSON/projection rules and parser version lifecycle, including compatibility and migration behavior for historical pages.
- The exact typed locator and field-dependency contracts for each of the four chain adapters, including supporting head/finality/header calls.
- Signer isolation/key custody and the authority permitted to issue manifests. An in-process Python capability object is not a process isolation boundary.

No endpoint allowlist, provider-authenticity claim, signer authority, retention rule, TTL, source policy or production configuration is inferred by this addendum. Until these contracts and owner decisions are approved, preserve the current fail-closed behavior and keep AUD-ONCHAIN-001 HIGH / PARTIALLY REMEDIATED / OPEN. No schema, runtime, provider, secret, database, deployment or publication change is authorized here.

## 10. Encrypted evidence and isolated signer contract slice — 4 December 2026

**Disposition: PROVIDER-NEUTRAL SECURITY PRIMITIVES IMPLEMENTED LOCALLY; NOT WIRED TO A PRODUCTION KMS, OBJECT STORE OR SIGNER SERVICE.**

The approved design choices are encrypted raw-response retention and an isolated signing authority. A narrow reusable contract slice was implemented in `layer1/onchain_evidence_security.py`:

- `EncryptedProviderEvidenceStore` enforces a non-empty bounded raw response (maximum 8 MiB), obtains a 32-byte key by key ID from an injected key provider, encrypts with AES-256-GCM and random 96-bit nonce, and writes ciphertext only through an injected immutable `put_if_absent` object-store contract. Associated authenticated data binds provider, network, method, scope, request digest and key ID. Object identity binds the same request identity and raw-response SHA-256. Reads revalidate the receipt, identity, GCM tag, byte length and response digest. Historical keys remain readable when the injected key provider retains them. Missing keys fail closed; no local key generation or plaintext fallback exists.
- `IsolatedManifestSignerClient` accepts only an injected signer transport and a trusted Ed25519 public key. It sends a canonical manifest to that transport with domain separation and key/authority context, holds no private signing key, and verifies the returned signature before returning a `SignedEventManifest`. `verify_signed_event_manifest()` verifies canonical payload encoding, trusted key ID, expected authority ID and Ed25519 signature.
- TDD regression coverage includes ciphertext-at-rest, round-trip, identity substitution, response-size cap, ciphertext tampering, historical key retention, missing-key fail-closed behavior, signer transport usage, invalid signatures, invalid manifests and authority mismatch.
- RED was observed before the implementation (`ModuleNotFoundError` for the new module); GREEN: **9 focused tests passed**. `compileall` and `git diff --check` passed at this checkpoint.

### Explicit limitations — no production certification

- The object-store and KMS/key-provider are protocols only. No cloud provider, bucket, KMS key, IAM policy, retention/immutability lock, lifecycle, backup, egress policy or credentials have been configured or verified.
- The signer transport is a protocol only. The test transport is in-process and intentionally does not demonstrate isolation. Production must implement authenticated local IPC or mutually authenticated RPC to a separately deployed signer process/service; private key material must exist only inside that signer boundary, ideally backed by KMS/HSM. The signer must independently validate authorization and manifest semantics before signing; a generic signing oracle is not acceptable.
- These primitives do not yet capture canonical request identity/response locators in the provider adapters, construct per-event dependency manifests, persist evidence references atomically with both SQLite/PostgreSQL pages, or include manifests in page-acceptance revalidation.
- No raw response is retained by current production ingestion paths until a real object-store/key-provider adapter is configured and explicitly integrated. No production signer is activated.

The implementation is a reusable security boundary, not closure of AUD-ONCHAIN-001. Continue with per-chain typed derivation contracts and adapter integration only after provider-neutral manifest schema and storage lifecycle decisions are reviewed. Module 9 remains NOT ACTIVATED / NOT PRODUCTION-READY / NO-GO.

### Typed event derivation contract — 4 December 2026

The same module now defines immutable-by-snapshot typed contracts:

- `ProviderRequestIdentity` carries provider/network/method/scope, the endpoint-profile digest, the existing transport-observed request SHA-256, and bounded canonical non-secret parameters. Secret-bearing parameter keys are rejected; the typed identity has its own deterministic SHA-256. The two digests are deliberately distinct: current `ReadOnlyJsonRpcTransport` hashes its HTTP/RPC request envelope (`http_method` plus `rpc_request`, or `relative_path` plus query), while this typed contract hashes semantic provider/scope/parameter identity. Adapter integration must explicitly prove the semantic-to-transport digest bridge; no equivalence is assumed.
- `ProviderResponseReference` binds that request identity to a bounded response digest/status/length/timestamp, encrypted evidence object ID + encryption key ID, and a typed record locator (`kind` + `selector`). Its stable reference ID is derived from the canonical full reference.
- `EventFieldDependency` names a field group (`EVENT_PAYLOAD`, `CANONICAL_HEADER`, `FINALITY`, or `TRANSACTION_IDENTITY`), exact normalized fields and response-reference IDs.
- `EventDerivationManifest` binds event identity, provider/network, parser ID/version, canonicalization version, complete normalized-event projection digest, response references and field dependencies. It rejects provider/network mismatch, duplicate references and missing/unreferenced dependencies. Canonical bytes and manifest SHA-256 are deterministic.
- Request parameter and record-locator inputs are snapshotted at construction so later caller mutation cannot silently change their canonical representation.

Additional adversarial tests cover manifest dependency closure, source/provider mismatch, secret-field rejection, caller mutation, and idempotent object writes across encryption-key rotation. The focused security suite is now **15/15 PASS**. Each response reference now also carries the encrypted evidence object ID and encryption key ID, and a cross-contract regression verifies that the manifest points to the exact encrypted response object.

**Still not integrated:** existing provider adapters do not yet construct these request identities/record locators, workers do not yet derive manifests from actual parser outputs, and neither store persists manifest records with event rows/page acceptance. Chain-specific locator semantics must be implemented against each adapter's actual response shape, then verified with replay/tamper tests. The typed schema is a contract slice, not proof that current events have acquired manifests.

### Final local verification checkpoint — 4 December 2026

- Focused security contract suite: **15 passed, 0 failures**.
- Full repository suite on the final code state: **1,810 tests passed, 104 skipped, 0 failures** (`unittest discover`, 115.300 seconds).
- `python -m compileall -q layer1 tests`: PASS.
- `git diff --check`: PASS.
- Work remains local and uncommitted. No push, PR update, merge, production database, provider request, secret read, KMS/object-store configuration, signer deployment, worker activation or publication occurred.
- This verification proves the local provider-neutral contract slice only. It does not prove hosted CI for these uncommitted changes, real KMS/object-store semantics, authenticated signer IPC, adapter-level request-digest bridging, SQLite/PostgreSQL persistence of manifests, or production runtime acceptance.

### Optional encrypted evidence capture seam — 4 December 2026

A provider-neutral opt-in seam was added to `ReadOnlyJsonRpcTransport`:

- Construction requires `evidence_store` and `evidence_identity_factory` together; supplying only one is rejected. Existing callers remain unchanged when both are absent.
- The identity factory receives only the transport attestation metadata, not the raw request object or URL (which may contain provider credentials). It must return a provider/network/method/scope identity whose `request_sha256` exactly equals the transport's canonical request-envelope digest.
- The exact bounded raw response bytes are passed to the injected encrypted store only after JSON decoding and the REST-object or JSON-RPC envelope checks succeed. Invalid RPC IDs/envelopes are not retained through this seam.
- The returned encrypted receipt must expose object ID, encryption key ID and the exact raw-response SHA-256. Any identity, key, object-store or receipt failure raises `ENCRYPTED_EVIDENCE_WRITE_FAILED`; there is no plaintext-only fallback. The most recent encrypted receipt is cleared at the beginning of each request.
- Focused regressions verify raw-byte capture, exact transport request-digest binding, no capture for invalid RPC envelopes, fail-closed object-store errors and rejection of a mismatched request digest.

**Boundary:** this is an optional transport seam, not yet wired into the Alchemy, Chainstack or XRPL Cluster adapter constructors, and it does not yet extend `ProviderResponseReceipt`, persist encrypted object references in SQLite/PostgreSQL, or build per-event manifests. No live provider request or cloud storage call was made. The next safe step is adapter-scoped identity construction and receipt propagation, followed by transactional persistence and replay tests; the seam alone does not change the production readiness disposition.

### Alchemy JSON-RPC adapter propagation — 4 December 2026

The opt-in encrypted-capture seam is now connected to the Alchemy JSON-RPC adapter path:

- `AlchemyReadOnlyAdapter` accepts an optional encrypted evidence store. Before the RPC call, it configures the returned transport with an adapter-owned identity factory. A custom transport that cannot expose the configuration boundary is rejected before the provider call (`ENCRYPTED_EVIDENCE_TRANSPORT_UNSUPPORTED`).
- The identity binds provider=`alchemy`, exact network ID, RPC method, a method-scoped label and the exact `request_sha256` computed by `ReadOnlyJsonRpcTransport` over its canonical HTTP/RPC request envelope. The semantic method/scope labels do not pretend to reconstruct the request parameters; the request-envelope digest is the binding value.
- `ProviderResponseReceipt` now optionally carries the encrypted evidence object ID and encryption key ID as a pair. Partial or malformed references are rejected. The existing receipt remains backward-compatible when both are absent.
- The adapter's collected page/run receipt receives the encrypted object reference only after the encrypted write has succeeded. A write failure aborts the provider operation; it cannot silently degrade to the legacy digest-only receipt.
- Regression coverage proves adapter-to-transport capture, exact digest propagation, durable object/key reference propagation, rejection of unsupported custom transports and receipt-pair validation.

**Remaining scope:** this is only Alchemy JSON-RPC. Alchemy Bitcoin REST calls, Chainstack XRPL, XRPL Cluster, Solana/EVM chain-specific semantic parameter snapshots, typed response locators, worker manifest construction and SQLite/PostgreSQL atomic persistence are not yet wired. No real KMS/object store or live provider was used. Production readiness remains NO-GO.

### Provider adapter coverage and worker dependency injection — 4 December 2026

Encrypted evidence capture now has an opt-in path through all current adapter request surfaces:

- Alchemy JSON-RPC (BTC, ETH, BNB and SOL read methods).
- Alchemy Bitcoin REST transaction-detail and address-history endpoints.
- Chainstack XRPL `account_tx`, `ledger` and `server_info` calls.
- XRPL public-cluster adapter inherits the same injection and provider-specific identity labels.
- `AlchemyReadOnlyAdapter.from_env`, both XRPL `from_env` factories and `xrpl_read_only_adapter_from_env` accept an injected evidence store. `scripts.run_onchain_worker.build_worker(..., evidence_store=...)` forwards that dependency into the selected provider adapter.
- Every adapter receipt now carries the encrypted object ID and encryption key ID pair. The existing SQLite/PostgreSQL page receipt JSON persistence and digest verification already preserve all dataclass fields; an SQLite reopen regression now verifies the encrypted references survive a commit/reopen/read cycle.
- Evidence encryption identity now additionally binds the endpoint-profile fingerprint when the transport supplies it. The endpoint profile is not inferred from the secret-bearing URL; it comes from the transport's approved-profile hash.
- Integration tests use the real AES-GCM evidence store and an in-memory immutable object-store test double for Bitcoin REST and XRPL JSON-RPC. They assert ciphertext-at-rest and successful authenticated decryption under the exact identity. Adapter tests also prove unsupported custom transports fail closed.

**Operational boundary:** the CLI's default `main()` still does not construct a KMS key provider or immutable cloud object store; it calls `build_worker` without an evidence-store dependency. This is intentional fail-closed behavior until a concrete KMS/object-store provider, retention/immutability configuration, IAM policy, key rotation/revocation procedure and budget are approved. Evidence capture remains opt-in, not silently enabled with local plaintext or generated keys.

**Remaining provenance gap:** provider response receipts are now persisted with encrypted object references, but the event derivation manifest has not yet been generated from each real parser output or atomically committed alongside the event/page. Exact record locators and field-level dependency mappings must be added at each chain parser boundary; attaching a whole page's receipts indiscriminately to every event would overstate provenance and is not accepted.

### Semantic request snapshot binding — 4 December 2026

The encrypted evidence identity now includes bounded, canonical, non-secret semantic request parameters in addition to the exact transport-envelope digest and approved endpoint-profile fingerprint. Adapter snapshots cover the RPC parameter array, Bitcoin transaction ID and address/query scope, XRPL account/range/marker, exact ledger index, and server-info request. Secret-bearing parameter names are rejected before any immutable object-store write, and semantic parameters are included in the authenticated encryption identity/AAD and content-addressed object identity. Tests cover parameter substitution and secret-field rejection. This does not claim that the typed semantic identity has replaced the transport digest: both are retained as distinct pieces of evidence.

### Typed manifest validation at the signer boundary — 4 December 2026

`EventDerivationManifest.from_dict()` now reconstructs and validates every nested typed request identity, response reference, encrypted evidence locator and field-dependency edge. It rejects unknown/missing fields and noncanonical typed forms. `IsolatedManifestSignerClient.sign()` accepts a typed manifest or reconstructs one from a complete dictionary before making any signer transport call; a partial `{event_id, manifest_version}` object is no longer signable. `verify_signed_event_manifest()` performs the same full typed reconstruction before Ed25519 verification. This closes the previous gap where a generic dictionary with only an event ID could be signed despite the typed manifest contract requiring evidence references and field-level dependencies.

The signer remains an injected transport contract. Passing local fake-signer tests does not establish process isolation, KMS/HSM custody, remote authentication, authorization-policy enforcement, key revocation, or operational availability.

### Exact chain-native event record locators — 4 December 2026

The encrypted-evidence security layer now exposes a strict `event_record_locator()` helper for normalized events. It derives only chain-native selectors already encoded by the parser's stable event identity:

- Ethereum / BNB Smart Chain: exact `transaction_hash` + block-global `log_index`.
- Bitcoin: exact `txid` + `vout` index; transaction-only references are insufficient because one transaction can produce multiple normalized outputs.
- Solana: exact transaction `signature` + parsed outer or inner instruction trace coordinates (`outer:i` / `inner:i:j`). Unknown trace formats are rejected.
- XRPL: exact transaction hash + ledger index, plus `TransactionIndex` when the parser has it.

The helper rejects unsupported networks/providers, malformed or inconsistent event IDs, missing output/instruction indexes, and ambiguous Solana trace identities. Five TDD regressions cover all four chain families and fail-closed ambiguity handling.

**Scope limitation:** this is the chain-specific locator primitive only. It does not yet connect provider response receipt batches to each event, generate complete field-level manifests, or persist/sign those manifests atomically with event/page acceptance. Existing page-level acceptance still attests the complete page and receipts, not a per-event derivation. Do not treat this helper as closing the event-provenance production gate.

### Semantic request parameters retained in durable provider receipts — 4 December 2026

`ProviderResponseReceipt` now carries an optional bounded canonical `request_parameters` object alongside the transport request digest. Provider adapters populate it from the same semantic parameter snapshot supplied to encrypted-evidence capture, including Alchemy RPC parameter arrays, Bitcoin REST address/query and transaction selectors, and XRPL account/range/marker or exact ledger selectors. It is retained even when encrypted evidence is not enabled, so later manifest construction can reason about the request without trying to reverse a transport hash. Secret-bearing keys, non-finite/non-JSON values, nesting beyond 16 levels and payloads above 16 KiB are rejected. The encrypted object identity continues to bind this same semantic snapshot separately from the raw transport digest. SQLite receipt commit/reopen coverage now asserts these parameters survive durable persistence.

This makes semantic request parameters available to the future manifest builder; it does not by itself prove which record within a multi-record response produced a particular event. Chain-native locators remain a separate exact binding requirement.

### Durable receipt → typed response-reference conversion — 4 December 2026

The durable receipt now also retains the bounded request scope used by the adapter. `ProviderResponseReference.from_receipt()` converts a receipt into the typed manifest request/response reference only when all required fields are present: provider/network/method, exact request scope, semantic request parameters, transport digest, approved endpoint-profile digest, response digest/status/size/time, and encrypted evidence object/key IDs. Legacy or unencrypted receipts are rejected rather than silently upgraded to provenance-grade references. The caller must still provide a chain-specific record locator; the factory never guesses one.

### AWS KMS + S3 Object Lock adapter slice — 4 December 2026

**Disposition: LOCAL ADAPTERS AND FAKE-CLIENT TESTS IMPLEMENTED; NO AWS ACCOUNT, KMS KEY, BUCKET OR PRODUCTION RUNTIME CONFIGURED.** The project owner approved AWS KMS + S3 Object Lock as the infrastructure direction. The implementation remains injected and opt-in; no cloud resources or credentials were created/read.

New module: `layer1/onchain_aws_evidence.py`.

- `AwsKmsEvidenceKeyProvider` uses a symmetric KMS key with `GenerateDataKey(KeySpec=AES_256)` and a non-secret encryption context containing the evidence object ID and purpose. The returned plaintext data key encrypts the provider response with the existing AES-256-GCM core; the encrypted data key is persisted in the version-2 evidence envelope. Reads call KMS `Decrypt` with the exact same context before AES-GCM verification. Historical logical key IDs can map to retained KMS key identifiers; absent mappings fail closed. This is envelope encryption, not a KMS operation on the full response body.
- The envelope reader remains backward-compatible with the previous static-key `M9EV1` format. New writes use `M9EV2`, storing the wrapped data key alongside the ciphertext; the existing receipt still identifies the logical encryption key ID.
- `AwsKmsManifestSigningTransport` uses an asymmetric KMS key with `KeySpec=ECC_NIST_EDWARDS25519` and `KeyUsage=SIGN_VERIFY`. It calls `Sign` with `ED25519_SHA_512` and `MessageType=RAW`, and checks that `GetPublicKey` returns an Ed25519 `SIGN_VERIFY` key. The existing Ed25519 public-key verifier and manifest domain-separation contract remain unchanged. This transport is the signer-side KMS backend and must be instantiated only within the separately authorized signer service/role; the general ingestion worker must not receive `kms:Sign` permission.
- AWS KMS `Sign` accepts at most 4,096 bytes per message. The adapter explicitly rejects larger signing inputs before making a KMS request. Do not switch to `ED25519_PH_SHA_512` without a separate protocol change: it is Ed25519ph, not interchangeable with the current Ed25519 verification contract. If production manifests exceed the limit, manifest compaction or a separately reviewed signature-protocol change is required.
- `S3ImmutableEvidenceObjectStore` targets general-purpose S3 buckets. It refuses writes until a read-only preflight confirms both bucket versioning and Object Lock are enabled. Each object write uses a content SHA-256 checksum, `ChecksumAlgorithm=SHA256` (required by the Object Lock upload checksum contract), `IfNoneMatch='*'`, an explicit per-object retention mode/date, and optional SSE-KMS as a second encryption layer. HTTP 412 is treated as an existing object (the core then reads and validates its exact contents); HTTP 409 is retried up to three attempts. It never overwrites an existing object.
- Retention days and mode are mandatory constructor configuration. No duration or Compliance/Governance mode has been selected for production. Compliance mode has irreversible retention consequences; bucket Object Lock enablement is also not disableable after activation. A dedicated general-purpose bucket must be provisioned only after retention, region, account, access policy, backup/replication, and cost controls are approved.
- Optional AWS runtime dependency is isolated in `requirements-onchain-aws.txt` (`boto3>=1.44.18,<2`); no AWS SDK is imported by the provider-neutral core or required by unit tests.

TDD verification: **13 AWS adapter tests PASS**, including wrapped-key persistence/round-trip, exact encryption-context reuse, historical KMS key mapping, KMS Ed25519 signature verification through the existing manifest client, 4 KiB signer bound, S3 bucket preflight, required retention settings, checksum/conditional writes, duplicate-object non-overwrite and 409 retry. Tests use injected fake clients only; no live AWS API was called.

**Remaining before any cloud integration:** production AWS account/region and role identities, distinct evidence-encryption/signing/S3 SSE-KMS keys, key policies and IAM separation, explicit retention mode/duration, bucket provisioning and preflight, authenticated signer IPC/RPC, CloudTrail/monitoring, recovery/backup/replication and budget approval. Provider parser outputs still need per-event field-level manifests and atomic SQLite/PostgreSQL acceptance persistence. This adapter slice does not close AUD-ONCHAIN-001 or authorize worker activation. Module 9 remains NOT ACTIVATED / NOT PRODUCTION-READY / NO-GO.

### Per-event provenance and atomic page binding foundation — 4 December 2026

**Disposition: GENERIC BUILDER + SIGNED ENVELOPE SERIALIZATION + SQLITE/POSTGRES PAGE-MATERIAL CONTRACT IMPLEMENTED; WORKER INTEGRATION STILL BLOCKED ON MAPPING-RECORD PROVENANCE.**

- `build_event_derivation_manifest` accepts only explicit `(durable_receipt, record_locator)` bindings per field group. It does not infer a relationship from all receipts in a page. It requires exact event-payload, canonical-header, finality and transaction-identity groups; enforces chain/event locator consistency; rejects cross-provider/network receipts and receipts without encrypted evidence; and hashes the canonical normalized event projection.
- `SignedEventManifest` now has strict canonical `to_dict`/`from_dict` persistence. `validate_signed_event_manifest_for_event` rebuilds the typed manifest from the exact normalized event and exact durable page receipts, rejecting response substitution, missing/duplicate dependencies and projection mismatch. `validate_event_manifest_page` enforces one-to-one event coverage and rejects encrypted-evidence pages containing events but no signed manifests.
- SQLite and PostgreSQL `commit_page` accept optional `event_derivation_manifests`; the canonical manifest envelope list is included in the same `page_material` whose SHA-256 determines `page_id`. The existing page acceptance signature therefore binds the event manifests atomically with events, checkpoint, canonical evidence and receipts. Read-side page-material reconstruction revalidates the event manifests against the persisted event projections and receipts. No new SQL migration is needed because the manifest list is inside the existing bounded page-material JSON.
- SQLite regression verifies signed manifest persistence and validation after closing/reopening the database. A separate fail-closed test proves an encrypted-evidence page with events cannot commit without complete signed manifests. The provider-receipt persistence test was made event-free because it specifically tests receipt durability, not event provenance.
- **Important remaining gap:** the current field-group schema does not yet carry a separate typed reference to the exact approved asset-mapping record and its owner/source attestation. `asset_id`, `mapping_id`, token contract/issuer and decimals are not all derivable from the raw transfer response. The mapping-source proposal is still unapproved and production mapping rows remain empty. The EVM worker must not manufacture this provenance or label local mapping context as provider evidence. Therefore the generic builder is not yet wired into any production worker; evidence-enabled event pages deliberately fail closed until the mapping-record reference and worker-level exact receipt selection are completed.
- PostgreSQL page-material logic has been updated, but live PostgreSQL integration tests remain skipped when `TEST_POSTGRES_DSN` is absent. A disposable-Postgres run is still required before treating that path as verified.

### Event-manifest trust and page-signing hardening — 4 December 2026

- Added `layer1/onchain_event_manifest_config.py` for a separate, public-only Ed25519 trust keyring. It requires all three explicit settings together: `ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON` (key ID to base64 DER SubjectPublicKeyInfo), `ONCHAIN_EVENT_MANIFEST_TRUSTED_KEY_IDS` (independent comma-separated allowlist), and `ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID`. Duplicate JSON IDs, malformed DER/base64, non-Ed25519 keys, partial configuration and untrusted IDs fail closed. Empty configuration leaves event-manifest trust disabled.
- `OnChainIntelligenceEngine.from_env` loads this trust configuration. Before creating the existing HMAC page-acceptance receipt, the engine verifies every embedded Ed25519 event-manifest signature and the exact authority ID. Page-acceptance replay verifies the event signatures again; a missing/revoked trust key makes replay invalid. The store independently revalidates manifest payloads and receipt/event bindings, but it does not itself own trust policy.
- Tests cover trusted/untrusted page signing, replay, revoked trust, signature tampering, keyring parsing and engine environment loading. A page with structurally valid but cryptographically invalid event-manifest signature cannot receive the outer page HMAC acceptance.
- The provider-derived field group intentionally does not claim token decimals, asset ID or mapping ID came from the raw transfer response. Those fields require a distinct mapping-record reference and owner/source attestation. The current builder remains a provider-provenance foundation and is not yet used by a production worker.

### Final local verification checkpoint — 4 December 2026

- Full repository suite: **1,866 passed, 104 skipped, 0 failures** (`/tmp/binance-full-suite-20261204-event-trust-final.log`, 122.206s test runtime).
- `compileall`: PASS. `git diff --check`: PASS.
- New focused suites: 13 AWS adapter tests; 11 event-manifest builder/trust-binding tests; 7 event-manifest trust-config tests; SQLite atomic persistence/reopen and fail-closed tests included in the full suite.
- AWS SDK clients are fake/injected in tests. No live AWS API call, AWS account mutation, KMS key creation, S3 bucket creation, secret change, production database migration, Render deployment, worker activation, Git commit or push was performed.
- PostgreSQL live integration remains unverified in this run because the disposable `TEST_POSTGRES_DSN` gate was not supplied. Module 9 remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### Mapping-context references and EVM worker wiring — 4 December 2026

- `MappingRecordReference` now embeds the exact canonical `OnChainAssetMapping` payload, its SHA-256 digest, and the immutable marker `source_attestation_status=NOT_ESTABLISHED`. It is a distinct manifest dependency (`MAPPING_CONTEXT`) with its own digest; it is not represented as a provider-response reference and carries no provider receipt IDs.
- The builder requires a typed mapping record and verifies mapping ID, asset ID, network ID and decimal precision against the normalized event. The strict manifest decoder checks the full mapping payload digest and refuses attempts to promote the source-attestation marker. This proves which local mapping snapshot was used for normalization; it does **not** prove that the mapping's claimed source URL is authoritative or owner-approved.
- EVM worker integration now constructs one signed manifest per normalized event from the exact `eth_getLogs` receipt, that event's exact canonical block-header receipt, the page's exact finality-checkpoint receipt, and the mapping snapshot. Header transaction identity is cross-checked against the independently fetched canonical header's transaction list. The worker drains the collector-issued receipt batch once and commits the signed manifests in the same page transaction as events/checkpoint/receipts.
- When encrypted provider evidence exists but no isolated signer is injected, the EVM worker fails before page commit. A new end-to-end fake-provider test verifies signed manifests persist, pass Ed25519 trust verification, and receive the outer page acceptance. The manifest still marks source attestation as `NOT_ESTABLISHED`.
- Added `build_aws_kms_manifest_signer` to bind the KMS key's actual public key to the independently configured trust pin before creating the existing signer client. `build_event_manifest_signer_from_env` loads the logical key ID, KMS key ID, authority ID and AWS region; it requires the key to exist in the engine's trusted-key allowlist. `build_worker` refuses encrypted-evidence capture for Bitcoin, Solana and XRPL until their per-event manifest builders exist; this avoids silently persisting raw evidence without event-level provenance. No live AWS call was made; KMS clients remain injectable for tests.
- Production source authority remains NO-GO: `OFFICIAL_NETWORK`/`OFFICIAL_REGISTRY` exact source contracts and reproducible attestation are still not approved/implemented; `OFFICIAL_PROJECT` remains fail-closed. Production mappings remain empty. The mapping snapshot reference is not an owner/source attestation.

### KMS Ed25519 message-size compatibility — 4 December 2026

- The canonical event manifest is retained in full (bounded at 256 KiB), but the KMS Ed25519 signature input is now a domain-separated SHA-256 digest of the canonical payload plus the key/authority context. This keeps the actual `Sign` message comfortably below AWS KMS's 4 KiB raw-message limit while still binding the complete canonical manifest through collision-resistant SHA-256.
- The signing domain explicitly names the SHA-256 mode. Signing and verification use the same deterministic digest input. Tests exercise a canonical manifest larger than 4 KiB through the AWS KMS transport contract and verify the complete original payload after signature validation; a separate test enforces the manifest size ceiling.
- EVM event provenance additionally requires the exact ERC-20 `Transfer` topic in the captured `eth_getLogs` request, not merely the correct address and block range. The finality locator records the exact page finalized height and refuses any height below the event block; mapping scope must match the mapping's exact EVM contract address.

### Verification after EVM provenance hardening — 4 December 2026

- Full repository suite: **1,877 passed, 104 skipped, 0 failures** (`/tmp/binance-full-suite-20261204-final-final.log`, 125.555s test runtime).
- `compileall`: PASS. `git diff --check`: PASS.
- This verification includes the mapping-context manifest dependency, EVM worker signed-manifest commit path, no-signer fail-closed behavior, exact ERC-20 Transfer topic selection, finalized-height binding, AWS KMS digest-signing size compatibility, and KMS trust-key pinning.
- Live PostgreSQL integration remains unverified because `TEST_POSTGRES_DSN` is not configured. No AWS resources, production database changes, deployments, worker activations, commits or pushes were performed.

### Bitcoin UTXO event provenance and worker wiring — 4 December 2026

- Added Bitcoin-specific manifest validation for `txid:vout` output identity, exact transaction-detail REST request, exact monitored-address history page and transaction row, both independent canonical-header RPC calls (`getblockhash` + `getblockheader`), and the captured `getblockcount` tip with the configured minimum-confirmation policy.
- The Bitcoin worker now builds one signed manifest per normalized output. Multiple outputs from the same transaction can share the exact transaction-detail receipt while retaining distinct `vout` locators. The mapping snapshot is separately bound as `MAPPING_CONTEXT` and remains explicitly `NOT_ESTABLISHED` for source attestation.
- `build_worker` now permits encrypted evidence capture for EVM and Bitcoin only; Solana and XRPL remain explicitly blocked until their chain-specific per-event provenance builders are complete. Missing signer blocks Bitcoin event-page commit before persistence.

### Solana and XRPL event provenance; all four worker paths — 4 December 2026

- Solana: each instruction event is bound to the exact finalized `getTransactionsForAddress` page and instruction trace, canonical `getBlock` header/signature order, `getBlocks` produced-slot range, mainnet genesis hash, finalized `getSlot`, and exact SPL mapping snapshot. The builder cross-checks the transaction index in the address-history record against the canonical block signature position. Encrypted-evidence mode fails closed when no signer is configured. Pending Solana quarantine replay is explicitly blocked in encrypted-evidence mode until the original transaction-page receipt can be reattached; this avoids silently accepting replayed events without their original source proof.
- XRPL: each validated Payment is bound to the exact `account_tx` page/transaction, the matching validated `ledger` header (hash, parent and close time), `server_info` validated head, and exact issued-currency mapping snapshot. Both `chainstack` and `xrplcluster` provider identities are preserved. Encrypted-evidence mode fails closed without a signer.
- `build_worker` now permits encrypted-evidence wiring for EVM, Bitcoin, Solana and XRPL only; each has a chain-specific event-manifest builder. Unsupported chains remain rejected. The KMS signer factory pins the actual KMS public key against the engine's separately configured allowlist before use.
- All mapping snapshots continue to carry `source_attestation_status=NOT_ESTABLISHED`. This is a signed reference to the local mapping record, not proof that its source URL, project ownership or registry authority has been independently verified. Production mapping-source policy and concrete asset mappings remain unapproved/unseeded.
- XRPL event manifests additionally require the exact `account_tx` transaction's `validated=true` marker, the validated ledger-header flag and its ledger close-time match to the normalized event timestamp. Account-history records are selected uniquely; duplicate transaction identities fail closed.

### AWS evidence runtime factory and explicit activation gate — 4 December 2026

- Added `build_aws_evidence_store_from_env`. It requires an explicit AWS region, existing S3 bucket, symmetric KMS key ID, logical evidence key ID, Object Lock retention days and retention mode. Optional historical KMS key mappings support decryption after key rotation; optional S3 SSE-KMS can add a second storage-layer encryption boundary.
- The factory creates SDK clients lazily, performs only read-only `GetBucketVersioning` and `GetObjectLockConfiguration` preflight, and returns the encrypted evidence store. It never creates a bucket, KMS key, alias, policy, or object. First evidence write uses AES-256-GCM, a KMS-wrapped per-object data key, S3 conditional creation, checksum and explicit Object Lock retention.
- `scripts/run_onchain_worker.py` now activates this factory only when `ONCHAIN_EVIDENCE_CAPTURE_ENABLED=true`; any other value except explicit `false` is rejected. The worker builder then requires the independent Ed25519 trust keyring and KMS signing key/authority configuration before provider use. Evidence capture remains off by default.
- Retention days and `GOVERNANCE` versus `COMPLIANCE` mode have deliberately not been selected. S3 Object Lock is a bucket-level irreversible enablement choice; do not create or enable it until the bucket, region, retention duration and mode are explicitly configured and reviewed.

**Runtime configuration names (values intentionally not provisioned):**

- Evidence activation/storage: `ONCHAIN_EVIDENCE_CAPTURE_ENABLED`, `AWS_REGION` (or `AWS_DEFAULT_REGION`), `ONCHAIN_EVIDENCE_S3_BUCKET`, `ONCHAIN_EVIDENCE_KMS_KEY_ID`, `ONCHAIN_EVIDENCE_KEY_ID`, `ONCHAIN_EVIDENCE_S3_RETENTION_DAYS`, `ONCHAIN_EVIDENCE_S3_RETENTION_MODE`; optional `ONCHAIN_EVIDENCE_S3_SSE_KMS_KEY_ID` and `ONCHAIN_EVIDENCE_KMS_HISTORICAL_KEYS_JSON`.
- Manifest signing/trust: `ONCHAIN_EVENT_MANIFEST_KMS_KEY_ID`, `ONCHAIN_EVENT_MANIFEST_KEY_ID`, `ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON`, `ONCHAIN_EVENT_MANIFEST_TRUSTED_KEY_IDS`, `ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID`.
- No secret values or live AWS identifiers are recorded in this design file. The independent public-key allowlist must match the KMS signing key's actual `GetPublicKey` result before worker construction succeeds.

### Final verification checkpoint after all-chain provenance and AWS runtime factory — 4 December 2026

- Full repository suite: **1,889 passed, 104 skipped, 0 failures** (`/tmp/binance-full-suite-20261204-runtime-factory-final.log`, 125.835s test runtime).
- `compileall`: PASS. `git diff --check`: PASS.
- Coverage includes all four chain-specific event-manifest builders and worker paths, exact provider request/response binding, mapping snapshot dependency, Ed25519/KMS signer trust pinning, SHA-256 digest signing for KMS's 4 KiB raw message bound, AWS S3 Object Lock preflight factory, explicit runtime activation flag, and fail-closed missing-signer/quarantine cases.
- PostgreSQL live integration remains unverified: `TEST_POSTGRES_DSN` is not configured and no local disposable PostgreSQL service is available. AWS bucket/KMS resources were not created or mutated. No production migrations, secret changes, Render deployments, worker activations, Git commits or pushes were performed.
- Project status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO** until PostgreSQL integration, source/mapping attestation, AWS provisioning and IAM policy, production migrations/roles, runtime budgets/monitoring and deployment verification are completed.

### S3 evidence read-bound hardening — 4 December 2026

- Security review found that `S3ImmutableEvidenceObjectStore.get` used an unbounded `Body.read()`. Although the encrypted evidence layer validates the decrypted response size and digest, an oversized or malicious S3 object could consume excessive memory before those checks ran.
- Added a strict maximum S3 envelope size derived from the 8 MiB raw-response ceiling, maximum wrapped KMS data-key length (65,535 bytes), and bounded envelope overhead. S3 reads now require a valid `ContentLength`, reject declared lengths outside the bound before reading, request at most `max+1` bytes, and require the actual byte count to match `ContentLength`.
- TDD evidence: the new oversized-object and content-length mismatch tests failed against the old unbounded reader; implementation then made all focused AWS adapter tests pass. A separate regression test confirms the body read remains bounded even if the declared content length understates the actual body.
- Verification: full repository suite **1,892 passed, 104 skipped, 0 failures** (`/tmp/binance-full-suite-20261204-s3-read-bound.log`, 146.855s); focused AWS adapter suite **18 passed** before the additional bounded-body regression test; the added regression test passed independently. `compileall` and `git diff --check` both PASS after the implementation.
- No AWS calls/resources, production settings, database changes, deployment, worker activation, commit or push were performed. PostgreSQL integration remains blocked because `TEST_POSTGRES_DSN` is not configured.

### Neon clone migration-ledger verification and live integration gate — 4 December 2026

- Read-only Neon inspection targeted project `Binance-bot-publisher-production`, branch `module9-production-clone-validation-2026-12-02` (non-default clone branch), database `binance_publisher_production`. The branch is `ready`; no SQL writes were issued.
- Compared the branch's `public.layer1_schema_migrations` ledger against the checked-in `layer1/migrations/postgresql` and `layer1/migrations/publication_postgresql` files using SHA-256 of the exact file bytes: **25 source migrations / 25 ledger entries, no missing entries, no orphaned entries, no checksum mismatches**.
- This is a migration-ledger audit of the clone branch only; it is not the destructive PostgreSQL integration acceptance suite and does not establish the production runtime role boundary.
- Remote Desktop Commander environment inspection found no AWS credentials/profile/region or Module 9 AWS resource configuration, no `TEST_POSTGRES_DSN`, and no local PostgreSQL server accepting connections. The AWS SDK package is also not installed in the local venv. Secret values were not read or printed.
- The PostgreSQL test harness deliberately requires a separate database named `binance_onchain_test`; several tests TRUNCATE synthetic tables and create/drop temporary triggers/schemas. Do not point these tests at the production database or the production-clone validation database. A dedicated disposable test database and its TLS/hostname/channel-binding allowlist must be provisioned before live integration tests can run.
- No new Neon branch/database, role, AWS resource, Render service, deployment, secret, migration, commit or push was created as part of this verification.


### AWS-to-Backblaze B2 migration implementation — 4 December 2026

- Added `layer1/onchain_b2_evidence.py`: B2 S3-compatible private-bucket adapter, read-only versioning/Object Lock preflight, bounded object reads, SHA-256 request checksum, conditional create (`If-None-Match: *`) and explicit per-object retention. Runtime evidence capture now selects this B2 factory; it no longer imports or constructs AWS KMS/S3 clients.
- Replaced the worker's KMS signing factory with `UnixSocketManifestSigningTransport`. Added `scripts/run_onchain_manifest_signer.py`, a separate Unix-domain signer daemon that reads an owner-only Ed25519 PEM key, accepts bounded JSON signing requests, and exposes only a mode-0600 socket inside a mode-0700 directory. The worker retains only the independently pinned public key and verifies every returned signature.
- Replaced KMS-wrapped data keys with per-object random AES-256 data keys wrapped to an age X25519 recipient. `AgeEvidenceKeyProvider` uses the `age` executable, enforces an owner-only identity file, and never stores the private identity in source control. The evidence payload remains AES-256-GCM encrypted before upload.
- Added `requirements-onchain-b2.txt`; B2 uses the S3-compatible API with AWS Signature V4 and the official regional HTTPS endpoint. The existing database-backup bucket and its 14-day hard-delete policy are not reused for evidence.
- New tests cover age key wrapping/unwrapping, B2 versioning/Object Lock preflight, conditional writes, checksum/retention request construction, bounded reads, endpoint validation, Unix-socket signing and worker trust-pin checks.
- **Not yet production accepted:** no B2 evidence bucket, dedicated application key, age identity, isolated signer private key, socket service, or runtime secrets have been provisioned. B2's live `If-None-Match: *` behavior has not been exercised against the user's account; the mock test proves request semantics only. The S3-compatible API supports Object Lock and versioning, but this migration remains NO-GO until a disposable B2 bucket verifies conditional create, conflict response, retention retrieval, readback, and restore. Do not enable Object Lock on the existing backup bucket.
- No cloud resources, secrets, database writes, production deployment, worker activation, commit or push were performed. Existing uncommitted changes were preserved.

### B2 conditional-write acceptance blocker — 4 December 2026

- Follow-up against Backblaze's S3 `PutObject` API reference shows the documented request headers include Object Lock mode/retention, but do not list `If-None-Match`. The general S3 compatibility page does not establish that conditional PUT semantics are implemented. The current fake-client tests validate our request construction and 412 handling only; they do not prove B2 honors the condition.
- Therefore `B2ImmutableEvidenceObjectStore.put_if_absent` is **not accepted for production** until a disposable, Object-Lock-enabled B2 bucket proves a concurrent two-writer race yields exactly one successful create and one precondition failure, with the original object unchanged. If B2 does not support this operation, replace the persistence coordination design rather than dropping the condition or relying on a HEAD-then-PUT race.
- The AWS runtime path is no longer selected by `scripts/run_onchain_worker.py`; legacy AWS adapter code and tests are retained unmodified as historical implementation/reference while the B2 path is evaluated. Do not delete them until migration and historical-envelope compatibility are accepted.

### Render signer transport fail-closed guard — 4 December 2026

- TDD regression test reproduces that the current Unix-domain signer socket can be selected when the worker is running as a Render service. The test failed before the fix.
- `build_event_manifest_signer_from_env` now detects Render's `RENDER=true` or `RENDER_SERVICE_ID` runtime markers and refuses the Unix-domain transport, including when a transport object is injected by a caller. It requires a future authenticated mutually TLS transport before evidence capture can be enabled on Render.
- This is a safety guard, not a completed signer deployment. No mTLS transport, signer service, certificates, Render private-network configuration, or service deployment has been provisioned. Local same-host Unix-socket tests remain valid for development only.

## Render signer mTLS transport implementation — 4 December 2026

The isolated signer now supports a mutually authenticated TLS transport for separate Render services. The worker validates the signer server certificate against `ONCHAIN_EVENT_MANIFEST_SIGNER_CA_FILE`, enforces hostname/SAN verification for `ONCHAIN_EVENT_MANIFEST_SIGNER_HOST`, and presents a client certificate/key. The signer daemon can run in mTLS mode with a server certificate/key and a client CA; it requires a trusted client certificate before accepting a signing request. Requests remain bounded, Ed25519 signatures remain verified against the engine's pinned public key, and the Render runtime refuses injected transports so it can only construct the mTLS transport from explicit environment configuration.

Render worker environment contract: `ONCHAIN_EVENT_MANIFEST_SIGNER_HOST`, `ONCHAIN_EVENT_MANIFEST_SIGNER_PORT`, `ONCHAIN_EVENT_MANIFEST_SIGNER_CA_FILE`, `ONCHAIN_EVENT_MANIFEST_SIGNER_CLIENT_CERT_FILE`, and `ONCHAIN_EVENT_MANIFEST_SIGNER_CLIENT_KEY_FILE`. Signer service requires its private Ed25519 key plus TLS server certificate/key and a client-CA bundle. Private key files must be owner-only. No Render service, certificate, secret, private-network DNS entry, or production key has been provisioned in this code-only change. Deployment remains blocked until the signer service and worker are provisioned with distinct certificates, the private-network connection is verified, and a live signing/verification acceptance test passes.

## B2 provider constraints and acceptance boundary — 4 December 2026

Backblaze's current Object Lock documentation limits retention periods to 1–3,000 days; the B2 adapter now enforces that provider limit locally. Backblaze documents S3 Object Lock, versioning, and Put Object support, but its published S3-compatible operation list does not explicitly establish `If-None-Match: *` conditional-write behavior. Therefore the adapter continues to fail closed on any conditional PUT error and never falls back to a HEAD-then-PUT sequence. Mock concurrency tests establish our client-side contract only; they do not establish provider-side atomicity. A disposable live B2 bucket race test remains a mandatory acceptance gate before evidence capture is enabled.

Provider references checked 4 December 2026: Backblaze Object Lock documentation (https://www.backblaze.com/docs/en/cloud-storage-object-lock), S3-compatible API supported calls (https://www.backblaze.com/docs/cloud-storage-call-the-s3-compatible-api), and S3 Object Lock configuration (https://www.backblaze.com/apidocs/s3-get-object-lock-configuration).

### Latest local verification — 4 December 2026 (mTLS/B2 hardening)

- Added a real-process mTLS integration test that launches `scripts/run_onchain_manifest_signer.py` with a server certificate, client CA, and owner-only Ed25519 private key; the worker client completes a mutually authenticated TLS request and verifies the returned Ed25519 signature.
- Worker-side mTLS client private-key files must now be regular owner-only files. Signer responses require the exact two-field schema and canonical base64 Ed25519 signature bytes. The daemon suppresses TLS handshake exception detail from logs.
- B2 Object Lock retention is constrained to the documented 1–3,000 day provider limit. Added concurrent conditional-writer contract coverage and explicit fail-closed behavior when `If-None-Match` is unsupported; no HEAD-then-PUT fallback.
- Focused signer/B2/runtime set: **38 passed**. Latest full repository suite after these changes: **1,911 passed, 104 skipped, 0 failures/errors**. `compileall` and `git diff --check`: PASS.
- This remains local validation only. No B2 bucket/key, Render signer service/certificates, private-network DNS, Neon migration/role/mapping, GitHub push, deployment, or production activation was performed.

### CI/runtime dependency correction — 4 December 2026

The first hosted CI run on commit `9625e41` exposed an environment gap: GitHub's Ubuntu runners did not have the external `age` / `age-keygen` executable, so the B2 envelope-encryption integration test failed before exercising the adapter. The Module 9, Phase 1 mocked safety, and CMS Python test workflows now install and verify the Debian `age` package before running Python suites. This is a CI dependency correction, not a code-test bypass.

The dedicated future Render B2 worker build must also install the OS-level `age` executable; the existing CMS Node service and media-recovery cron are not the B2 worker and were not changed. Render's native runtimes do not list `age` among preinstalled tools, so use an explicit build step such as `apt-get update && apt-get install -y age` before Python dependency installation, and verify `age --version` during build. No current Render service was redeployed or reconfigured.

### Age evidence key rotation and historical restore — 4 December 2026

- `AgeEvidenceKeyProvider` now separates the active write recipient from the historical decrypt keyring. New evidence is wrapped only to the current `B2_EVIDENCE_KEY_ID` / `B2_EVIDENCE_AGE_RECIPIENT`; old envelopes resolve their recorded key ID to an explicitly configured retired identity file.
- Configure `B2_EVIDENCE_AGE_RESTORE_IDENTITIES_JSON` as a JSON object mapping retired logical key IDs to mounted identity-file paths, for example `{"age-v1":"/run/secrets/age-v1.txt"}`. The active key ID is reserved and must not appear in the restore map. Every active and retired identity must be a regular file with no group/other permissions (0600 or stricter).
- Keep retired identity material available for the entire evidence-retention period, including backup/restore and disaster-recovery copies. Do not remove a retired identity merely because writes have rotated to a new recipient. A key can be retired from the restore map only after all evidence envelopes using that key have expired and deletion/retention obligations have been satisfied.
- TDD coverage proves a newly rotated provider can decrypt an existing envelope under `age-v1` while its active write key is `age-v2`, and rejects malformed restore IDs or insecure identity files. This is local software verification; key backup custody, restore drill, rotation schedule and actual secret mounts remain operational acceptance gates.

### Real Backblaze B2 conditional-write acceptance harness — 4 December 2026

- `scripts/accept_b2_conditional_writes.py` performs a two-thread race against one unpredictable object ID using two distinct payloads, then reads the immutable object bytes and per-object retention back. It requires exactly one successful `IfNoneMatch="*"` write and one HTTP 412/precondition rejection, verifies the stored bytes match the winning payload, and checks the retention mode plus a future retain-until date.
- It is deliberately non-production-only: the target bucket must be set in `B2_EVIDENCE_ACCEPTANCE_BUCKET`, must be distinct from `B2_EVIDENCE_BUCKET`, and its name must end in `-acceptance`. The operator must pass `--confirm-nonproduction` and set `B2_EVIDENCE_ACCEPTANCE_ACK=I_UNDERSTAND_THIS_WRITES_A_LOCKED_TEST_OBJECT`.
- Required configuration: `B2_EVIDENCE_S3_ENDPOINT`, `B2_EVIDENCE_APPLICATION_KEY_ID`, `B2_EVIDENCE_APPLICATION_KEY`, `B2_EVIDENCE_RETENTION_DAYS`, and `B2_EVIDENCE_RETENTION_MODE`. The application key must be scoped only to the dedicated acceptance bucket and must not be the backup or production application key. The script verifies bucket versioning and Object Lock before writing.
- The script intentionally does not delete its test object: Object Lock retention is the immutability acceptance being exercised. Use a dedicated disposable bucket and a short, approved retention interval. Output includes only the bucket, random object ID, writer counts, payload hash, UTC time and PASS status; it does not print credentials or payload content.
- Run with `python scripts/accept_b2_conditional_writes.py --confirm-nonproduction`. A PASS from the local fake-store unit test is not a provider acceptance. Only a successful execution against the real dedicated B2 bucket closes the provider atomic conditional-write gate.

- SDK model verification: the installed Botocore S3 `PutObject` service model exposes `IfNoneMatch`; the runtime requirement is pinned to boto3/botocore `>=1.44.18`. This proves the SDK can serialize the parameter, not that Backblaze honors it.
- Provider documentation caveat: Backblaze's published [S3 Put Object reference](https://www.backblaze.com/apidocs/s3-put-object) enumerates supported request headers but does not list `If-None-Match`; its [S3-compatible operation index](https://www.backblaze.com/docs/cloud-storage-api-operations) lists Put Object but does not establish conditional-write semantics. Therefore the live two-writer acceptance run is still required; documentation and SDK model alone are not evidence of B2 atomicity.


### B2 application-key least-privilege provisioning matrix — 4 December 2026

Backblaze's S3-compatible app-key capability mapping was checked against its current documentation. For the current acceptance harness and adapter calls, provision a **standard, non-master application key** restricted to the dedicated bucket and (where the console/API supports it) the `evidence/v1/` file-name prefix:

| Adapter operation | Backblaze app-key capability |
| --- | --- |
| `GetBucketVersioning` preflight | `readBuckets` |
| `GetObjectLockConfiguration` preflight | `readBucketRetentions` |
| `PutObject` with Object Lock retention | `writeFiles` |
| `GetObject` read-back | `readFiles` |
| `GetObjectRetention` retention verification | `readFileRetentions` |

Do not grant `deleteFiles`, `bypassGovernance`, `writeBucketRetentions`, `writeBuckets`, `deleteBuckets`, `writeKeys`, or master-key/account-wide access to the acceptance or runtime evidence key. The code does not call `ListBuckets`; therefore do not add `listAllBucketNames` solely for this adapter. Backblaze notes that bucket-restricted keys may need `listAllBucketNames` for integrations that invoke the S3 List Buckets operation; that is not a call in this code path.

Use a separate acceptance key and production runtime key, each restricted to its own bucket. The acceptance bucket name must end in `-acceptance`, and the key must not be the existing database-backup key. Keep the Object Lock configuration enabled at bucket level. The operator should record the bucket name, region/endpoint, key capability set, prefix restriction, and expiry date in the deployment record, but never record the secret key value in source control or logs.

This matrix is based on Backblaze's documented S3-compatible capability mapping: `readBuckets` grants Get Bucket Versioning; `readBucketRetentions` grants Get Object Lock Configuration; `writeFiles` grants Put Object; and `readFiles` grants Get Object. The live acceptance harness now calls Get Object Retention after the race and payload read-back, and fails closed unless the returned mode matches the configured mode and the retain-until date is timezone-aware and still in the future. Therefore `readFileRetentions` is a required capability for the acceptance key. The production runtime key should also receive it if production health checks or restore audits are expected to independently verify object retention.

Official references checked 4 December 2026: [S3-compatible app-key capability mapping](https://www.backblaze.com/docs/cloud-storage-s3-compatible-app-keys), [application key capabilities](https://www.backblaze.com/docs/cloud-storage-application-key-capabilities), and [S3-compatible API operations](https://www.backblaze.com/docs/cloud-storage-api-operations).

This is an operator provisioning specification only. No B2 bucket, application key, secret, or live acceptance object was created by this change.
