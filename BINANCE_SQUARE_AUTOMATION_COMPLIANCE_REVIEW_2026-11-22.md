# Binance Square OpenAPI / Automation Compliance Review

**Original review date:** 2026-11-22
**Compatibility re-verification:** 2026-11-29
**Scope:** Official Binance Square Posting OpenAPI and Binance Skills Hub square-post workflow, compared with the current continuation worktree.
**Code/runtime effect:** Documentation only. No publisher/gateway behavior, credentials, schedules, account, database, or live post was touched.

## Corrected executive finding

The earlier interpretation that automated posting is categorically blocked was incomplete and is withdrawn.

Binance documents an official Square Posting OpenAPI key and an official Binance Skills Hub square-post skill specifically for programmatic publishing through compatible AI agents. Binance's own official tutorial demonstrates connecting the posting key to OpenClaw and publishing through that skill. Therefore, the project may use this documented, account-authorized OpenAPI route subject to its actual constraints and Binance policies.

This does not authorize browser automation, undocumented endpoints, credential sharing, bypassing limits, spam, or unsupported actions. Use the official posting API/skill contract and keep content quality, policy, account authorization and rate limits as hard controls.

## Verified official product facts

1. Dedicated posting key: created by the creator in Binance Square Creator Center; one dedicated Square posting API key per creator account; posting-only permission, no asset/trading operations; keep secret and regenerate if compromised. Sources: https://www.binance.com/en/square/post/298569766519442 and https://www.binance.com/square/creator-center/home
2. Limits: 100 successful posts/day per posting API key (default documented limit); 400 uploads/day in the official Skills Hub contract. Errors include 220009 (daily post limit exceeded) and 220014 (daily upload limit exceeded). Source: https://www.binance.com/en/skills/detail/binance/square-post
3. Supported formats in the retrieved Skills Hub contract: text-only short posts; image posts with up to 4 images; long-form article with optional single cover; video with automatically generated cover. Images and video are mutually exclusive in one post.
4. Skill scope: creates new posts only; does not read/list/search existing posts, edit/delete, comment/like, manage profiles, or schedule/draft. Source: https://www.binance.com/en/skills/detail/binance/square-post
5. Official agent integration: Binance's official tutorial demonstrates creating a Square posting key, installing binance/binance-skills-hub/skills/binance/square-post, configuring OpenClaw and publishing. Source: https://www.binance.com/en/square/post/298569766519442

## Engineering disposition

- Use the dedicated Binance Square Posting OpenAPI key and official square-post skill/API contract. Do not substitute browser automation or undocumented endpoints.
- Enforce a durable per-account daily successful-post counter and a safety margin below the documented 100-post cap; reconcile uncertain outcomes before retrying to avoid duplicates.
- Enforce the 400 uploads/day limit independently.
- Respect supported media constraints. Do not assume scheduling exists: the retrieved skill explicitly excludes scheduling/drafts.
- Keep the key in secret storage/environment injection only. Never print it, place it in CLI arguments, commit it, or expose it in logs.
- Keep quality, evidence verification, duplicate detection, platform policy, user authorization and human review controls. API availability is not permission to spam or publish unsupported/misleading content.
- Do not activate live publishing during diagnostics. Activation remains subject to explicit owner approval and end-to-end acceptance.

## Reconciliation with general Community Guidelines

General Square Community Guidelines contain broad prohibitions concerning abusive bot activity, spam, mass-similar posts and high-frequency abuse. The dedicated official Posting OpenAPI and Binance's own agent skill/tutorial establish a specific supported programmatic publishing path. Correct interpretation: use only that documented, account-owned API workflow and comply with content/anti-spam controls—not that all automation is prohibited.

Guidelines: https://www.binance.com/en/support/faq/detail/ecb50ef2012f40b2a2c4f72eaa5b569f

## Evidence boundary and status

The sources establish the official posting API, key scope, limits, skill-supported formats and skill boundaries. They do not guarantee that every account has the feature enabled in every region, guarantee every content item will publish, or grant scheduling/read/edit capabilities. Current account eligibility and key validity must be checked by the account owner in Creator Center. This review did not access the user's account, inspect/retrieve any key, call the posting API, or publish anything.

**OFFICIAL API PATH VERIFIED.** Project integration and production acceptance remain separate engineering tasks. No code/runtime change is made by this document.

## Existing repository publisher compatibility audit — re-verified 2026-11-29

Read-only re-verification of the current continuation worktree (`main.py`, `image_engine.py`, `layer1/publication_authorization.py`, `layer1/publication_runtime.py`, and `tests/test_publisher_safety.py`) against Binance's official `binance/binance-skills-hub` files (`skills/binance/square-post/SKILL.md` and its text/image/video scripts) found the following. Official skill metadata reports version 2.0.0. The inspected official repository `main` ref resolved to commit `7d1b1f78d525f9e653b96819f91a549302fda1da` (2026-11-12). No publisher code or runtime behavior was changed.

1. `PostPublisher.API_URL` points to `https://www.binance.com/bapi/composite/v1/public/pgc/openApi/content/add`; requests use `X-Square-OpenAPI-Key` and `clienttype: binanceSkill`. This confirms endpoint/header alignment, not full helper-workflow compatibility.
2. The project constructs the `/content/add` request inside `PostPublisher` rather than invoking Binance's maintained `post-text.mjs`, `post-image.mjs`, or `post-video.mjs`. The official skill says not to hand-code normal posting requests. A direct script invocation would, however, bypass the project's required single controlled gateway unless wrapped behind it. This remains an integration/maintenance gap; it is not evidence that the existing endpoint or key scope is unauthorized.
3. The publisher currently sends only `contentType: 1`, `bodyTextOnly`, and optional `imageList`. Separately, `image_engine.py` implements the image presign/PUT/status-poll flow and the current code requires durable authorized media receipts before image URLs can be submitted. Therefore the earlier statement that the project had no image upload flow was too broad and is corrected. The project still does not implement the official article (`contentType: 2`, title/cover) or video (`contentType: 3`, video ticket/cover/duration) publication modes. Full compatibility with Binance's maintained scripts remains NOT VERIFIED.
4. The previous claim that `_limit_hashtags(content)` mutates publisher text is stale and withdrawn. No `_limit_hashtags` symbol or call exists in the current `main.py`/tests search. The dedicated test `test_outbound_text_is_exactly_the_authorized_content_without_rewriting` passes and asserts that `bodyTextOnly` equals the exact authorized content. This verifies the inspected SQLite publisher path; the PostgreSQL payload is also built directly from the exact `content` argument, but its own equivalent exact-text regression assertion was not identified in this pass.
5. Runtime configuration reads `SQUARE_API_KEY`; the official skill resolves `BINANCE_SQUARE_OPENAPI_KEY` or `~/.config/binance-square/openapi-key`. No verified mapping between those configurations was established. Do not inspect, print, or copy environment values as part of this audit.
6. The official helper's `api()` function special-cases HTTP 504 from `/content/add` and returns `{id:null, shareLink:null, publishStatus:"success_without_post_id"}`; its CLI then prints `Success!` with ID/link unavailable. The project's current publisher instead retains `PUBLICATION_UNKNOWN` and blocks blind resubmission. This is an intentional safety divergence required by the locked architecture, which says never to assume success without supported external identity/evidence. Do not map this helper result directly to `PUBLISHED_CONFIRMED`; at most preserve it as provider-reported submission/acceptance ambiguity with no remote ID, remaining non-terminal and non-retryable pending approved reconciliation policy.
7. Existing immutable authorization, durable attempt/quota fencing, acceptance receipts, and no-blind-retry protections must remain behind the one gateway. The architecture explicitly prohibits direct publisher bypasses and requires unknown outcomes to remain unresolved when supported proof is unavailable.

### Required next engineering decision

Before changing publisher behavior or installing the skill, approve a scoped adapter design that calls or faithfully reuses the official maintained helper operations *behind* the existing single publication gateway. It must preserve immutable authorization, durable quota reservation/consumption, idempotency, secret injection, media upload checkpoints, unknown-outcome fencing, and no-live-post test isolation. The design must explicitly keep the official 504 `success_without_post_id` result non-terminal/unknown unless a documented, authorized read/reconciliation capability supplies external identity evidence. Owner approval is required before publisher/gateway behavior changes or skill installation.

**Status:** Official API/skill route verified; text-only request path and exact-text preservation are verified in the inspected SQLite path; durable image-upload path exists but complete official helper compatibility is not verified; article/video modes are absent; configuration-name mapping is unverified; 504 outcome remains an unresolved compatibility boundary. No credentials inspected, no skill installed, no publisher/gateway behavior changed, and no live post made.
