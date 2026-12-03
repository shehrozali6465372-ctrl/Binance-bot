# Binance Spot Read-Only Provider Acceptance — 2026-12-01

**Disposition: PARTIAL PASS — public Binance Spot exchange-info endpoint and ephemeral source-receipt verification passed. This is not full Binance provider, production-key, durable receipt, media upload or Square publication acceptance.**

## Execution boundary

- Performed a single read-only request through the repository's existing `main._get_binance_listed(force_refresh=True)` provider path.
- No authenticated trading endpoint, order placement, account endpoint, media upload, Square publication, credential provisioning or persistent database write was performed.
- No production HMAC key was used. A fresh 32-byte ephemeral HMAC key and test key ID were created in process memory only; they were not written to disk or emitted in output.

## Observed result

| Check | Result |
|---|---|
| Provider status | `AVAILABLE` |
| Eligible base assets | 532 |
| Verified Spot pairs | 532 |
| Ephemeral signed source receipts generated | 532 |
| Sample receipt signature verification | PASS |
| Ephemeral key persisted | No |

The receipt was verified against the expected authority `binance_spot_exchange_info`, with the ephemeral key ID in the trusted-key set. The check exercises live response parsing and source-receipt signing/verification for the public exchange-info response.

## What this closes / does not close

- Blocker #24 advances from `NOT ACCEPTED` to **PARTIAL** for the Binance Spot exchange-info read path only. Other Binance data endpoints/providers and controlled live failure handling remain unaccepted.
- Blocker #25 advances only for live source-ingestion receipt generation/verification. The durable provider-acceptance receipt and exact publication authorization snapshot still require end-to-end live evidence.
- Production key ownership, secure secret provisioning, key rotation/retirement, and persisted receipt acceptance remain open.
- No live media upload, production publication DB receipt acceptance, Square API credential provisioning, or Square post was attempted.
