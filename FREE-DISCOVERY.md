# Free discovery and Meta operation
Apify remains hard-disabled. No video metrics are collected. YouTube descriptions and explicit public links are scanned once per 24h in batches of 50; charts run hourly with 12 regions and rotating categories, plus one channel search. Public directory traversal is allowlisted and respects robots, authorization, redirects and throttling. No Naver paths. Source links identify candidates, not shared ownership.

## GitHub Actions secrets
- META_ACCESS_TOKEN: approved Facebook Login / Instagram Business Discovery token
- META_IG_BUSINESS_ID: linked Instagram professional account numeric ID (not Facebook Page ID)
- META_GRAPH_VERSION: supported Graph API version, e.g. the version shown by your Meta app; no guessed version
Existing repository variables for ID/version are supported as fallback. Schedule 7,22,37,52 * * * *; each run repeats 40-handle batches for up to 15 minutes, bounded by rolling 160/h and 3840/24h, stop on auth or rate limit. Actual Meta quotas depend on the app; only eligible professional accounts can be queried.

Meta rate-limit responses may be HTTP 400 with Graph API error codes; known throttling/authorization codes and usage headers at 85% trigger a one-hour pause. There is no automatic proxy, IP rotation, or authenticated scraping fallback.


## YouTube throughput
Each run repeats 50-channel batches for up to 15 minutes (cap 120 batches = 6,000 channels; 1 quota unit per batch). Related-channel discovery is capped at 40 calls per run.
