# INFLUM public-source social collection

## Runtime
The existing INFLUM V3.1 workflow runs every 15 minutes. Its YouTube and public social jobs are separate. The public social job does not receive any YouTube or OAuth secrets. It uses the same restricted PostgreSQL worker role.

- Batch: up to 60 queued handles per platform per run. Wikidata is queried in two light steps (identity, then follower observations for confirmed statements) in 15-handle chunks. TikTok is a Wikidata-confirmed listing only. At least one second between successful requests. One WDQS request at a time. This is a processing ceiling, not a guarantee of new verified accounts.
- A source error pauses the affected batch; 429/503 and blocked responses are not bypassed.
- Claim jobs atomically with SKIP LOCKED and a lease. Revisit completed public-source identities after seven days; unmatched claims retry and eventually block.
- Once a platform reaches 100 distinct source-confirmed identities and its pending queue is below one batch, add a bounded Wikidata discovery page to its queue. The cursor and ON CONFLICT constraints prevent unbounded rediscovery.

## Sources and verification
1. Wikidata public query service: P2003 (Instagram), P7085 (TikTok). Only non-deprecated, non-ended statements are accepted.
2. Explicit Instagram/TikTok profile URLs in authorized YouTube channel descriptions can become leads; a link is not proof of account ownership. The worker verifies these against Wikidata before storing a public-source identity.
3. Public bio links can be extracted from permitted input data. No automated Linktree page fetch, authentication bypass, proxy rotation, or direct restricted-profile scraping is performed.
4. Official platform adapters remain for approved, authorized metric collection; a licensed bulk data provider can be integrated after its permissions and provenance are verified.

## Data rules
- The public reference is not a guarantee the social profile is currently active. Store source QID and statement URI in social_source_observations.
- Never substitute the Wikidata entity ID for a platform ID. If the real platform ID is unobserved, store NULL.
- Deduplicate by platform and normalized username. No cross-platform merge based on matching names.
- Followers require an account-specific, dated, referenced observation. Keep the original observed date separately. Conflicting, undocumented, or stale (>365 days) observations do not populate current followers_count; the observed date stays in social_source_observations.followers_observed_at for display.
- Missing views, engagement, fake penalty, and momentum remain NULL for public-source-only records. Do not produce an influence score for these records.
- Only fixed Wikidata hosts are requested for this source. Social profile URLs are normalized to fixed HTTPS hosts; all Naver-family URLs and unsupported paths are excluded.
- YouTube analytics remains explicitly disabled until actual platform approval is verified. Existing subscriber-only public API is unchanged.

## Validation
The workflow runs test_social_adapters.py before the live collector. Separately verify queue status, distinct profile counts, source statement evidence, observed follower counts, NULL counts, and duplicate counts in Supabase. Report reference confirmations separately from current metric confirmations.
