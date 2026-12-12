# Instagram and TikTok collection preparation

The YouTube workflow remains unchanged (25 jobs per run, 15-minute schedule).
Derived analytics remain disabled pending approval.

## Instagram
Use Meta Graph API Business Discovery with a connected professional account and approved app permissions. Configure a supported Graph API version, business account ID and access token in a protected server environment. This does not cover every personal/private account.
Provider: meta_business_discovery. Only accept a verified username and stable API-returned identity.

## TikTok
Use Display API for creators who individually authorize the app with user.info.basic, user.info.profile and user.info.stats scopes. Store tokens encrypted server-side with revocation and refresh handling. Do not reuse one creator's access token for another account. Research API is not a substitute for commercial permission; bulk discovery needs a separately authorized provider or API.
Provider: tiktok_display_oauth.

## Queue rollout (not enabled)
1. Verify approved use cases and app credentials. Add per-platform jobs only when their authorized provider and account identity are verified.
2. Restrict queue and profile RLS to the relevant provider and platforms. A worker should never have access to OAuth secrets via a public endpoint.
3. Claim ready jobs using SKIP LOCKED and a lease. Use conservative per-provider concurrency (2 each initially); handle 429/403 and stop on credential failures. Revoke jobs when consent is withdrawn.
4. Save stable platform identity and official follower count, retaining NULL for any unavailable metric. Keep derived score NULL without all required metrics and applicable permissions. Do not automatically merge cross-platform identities based on usernames.
5. Maintain source and collection timestamps, retention/deletion, and consent evidence. Enable only after live integration tests.
6. Only fixed official hosts are called by social_adapters.py. No Naver domains, redirect chasing, login bypass, or unapproved scraping.

## Validation
Mock HTTP tests should check missing count -> NULL, real zero -> 0, account identity mismatch -> error, non-200 -> provider error, no credentials -> no request. Live tests require authorized accounts and credentials.
