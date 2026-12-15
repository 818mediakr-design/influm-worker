"""One-shot free bulk import (manual workflow).
1) YouTube: queue channels that exist in the site chart but have no subscriber count, so the normal
   YouTube worker fills them (channels.list, 1 quota unit per 50 channels).
2) Instagram/TikTok: sweep every Wikidata follower statement (P8687 qualified by P2003/P7085, dated,
   referenced, not deprecated, within FRESH_DAYS) in pages instead of per-handle lookups.
BULK_WRITE=1 writes; otherwise only counts are printed (dry run)."""
import asyncio, hashlib, json, os
from datetime import datetime, timezone, timedelta
import asyncpg, httpx, re
from collections import Counter
from social_adapters import public_profile_link
from discovery_worker import enqueue
from social_adapters import WD_PREFIXES, WD_PROPERTIES, wikidata_query, parse_wikidata

DATABASE_URL = os.environ["DATABASE_URL"]
WRITE = os.environ.get("BULK_WRITE") == "1"
FRESH_DAYS = int(os.environ.get("BULK_FRESH_DAYS", "365"))
PAGE = 4000

def sweep_query(prop, cutoff, offset):
    return f"""{WD_PREFIXES}
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
SELECT ?item ?handle ?statement ?metricstatement ?followers ?date ?precision ?refurl WHERE {{
 ?item p:P8687 ?metricstatement .
 ?metricstatement ps:P8687 ?followers ; pq:{prop} ?handle ; pq:P585 ?date ; pqv:P585 ?dv ;
   prov:wasDerivedFrom ?ref ; wikibase:rank ?rank .
 FILTER(?rank != wikibase:DeprecatedRank)
 FILTER(?date >= "{cutoff}"^^xsd:dateTime)
 ?dv wikibase:timePrecision ?precision .
 ?ref pr:P854 ?refurl .
 BIND(?metricstatement AS ?statement)
}} ORDER BY ?metricstatement LIMIT {PAGE} OFFSET {offset}"""

async def youtube(conn):
    ids = json.load(open("data/youtube_missing_counts.json"))
    new = await conn.fetchval("""SELECT count(*) FROM unnest($1::text[]) k
      WHERE NOT EXISTS (SELECT 1 FROM influm_worker.collection_jobs j WHERE j.platform='youtube' AND j.profile_key=k)""", ids)
    print(f"[BULK] youtube missing-count channels={len(ids)} new_jobs={new}", flush=True)
    if WRITE and new:
        await conn.execute("""INSERT INTO influm_worker.collection_jobs(platform,profile_key,source_url,provider,priority)
          SELECT 'youtube',k,'https://www.youtube.com/channel/'||k,'direct',70 FROM unnest($1::text[]) k
          WHERE NOT EXISTS (SELECT 1 FROM influm_worker.collection_jobs j WHERE j.platform='youtube' AND j.profile_key=k)""", ids)

async def social(conn, client, platform):
    prop = WD_PROPERTIES[platform]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=FRESH_DAYS)).strftime("%Y-%m-%dT00:00:00Z")
    rows, offset = [], 0
    while True:
        page = await wikidata_query(client, sweep_query(prop, cutoff, offset))
        rows += page
        print(f"[BULK] {platform} page offset={offset} rows={len(page)}", flush=True)
        if len(page) < PAGE:
            break
        offset += PAGE
        await asyncio.sleep(2)
    parsed = parse_wikidata(platform, rows)
    best = {}
    for handle, entry in parsed.items():
        if len(entry["items"]) != 1:
            continue  # same handle claimed by several entities: skip, never merge
        metrics = {m for v in entry["statements"].values() for m in v["metrics"]}
        if not metrics:
            continue
        latest = max(d for _, d in metrics)
        counts = {c for c, d in metrics if d == latest}
        if len(counts) == 1 and next(iter(counts)) > 0:
            best[handle] = (next(iter(counts)), latest)
    existing = await conn.fetch("SELECT lower(username) u, platform_user_id, followers_count FROM influm_worker.profiles_v31 WHERE platform=$1", platform)
    known = {r["u"]: r for r in existing}
    inserts = [h for h in best if h not in known]
    updates = [h for h in best if h in known and known[h]["platform_user_id"] is None]
    print(f"[BULK] {platform} statements={len(rows)} handles_with_count={len(best)} new={len(inserts)} refresh={len(updates)}", flush=True)
    if not WRITE:
        return
    for h in inserts:
        c, d = best[h]
        url = "https://www.instagram.com/"+h+"/" if platform == "instagram" else "https://www.tiktok.com/@"+h
        await conn.execute("""INSERT INTO influm_worker.profiles_v31
          (canonical_id,platform,platform_user_id,username,profile_url,followers_count,collected_at)
          VALUES ($1,$2,NULL,$3,$4,$5,$6) ON CONFLICT(platform,username) DO NOTHING""",
          "inf_"+hashlib.sha256((platform+":"+h).encode()).hexdigest()[:20], platform, h, url, c, d)
    for h in updates:
        c, d = best[h]
        await conn.execute("""UPDATE influm_worker.profiles_v31 SET followers_count=$3, collected_at=greatest(collected_at,$4)
          WHERE platform=$1 AND lower(username)=$2 AND platform_user_id IS NULL
            AND median_view_count IS NULL AND engagement_rate IS NULL""", platform, h, c, d)

LINK = re.compile(r"(?:https?://)?(?:www\.)?((?:tiktok\.com/@[A-Za-z0-9._]{2,24})|(?:instagram\.com/[A-Za-z0-9._]{1,30}))", re.I)

async def youtube_links(conn, client):
    """Read every collected YouTube channel's public description once (channels.list, 1 unit per 50)
    and queue explicit Instagram/TikTok profile links as identities (no follower lookup)."""
    key = os.environ["YOUTUBE_API_KEY"]
    ids = [r["platform_user_id"] for r in await conn.fetch(
        "SELECT DISTINCT platform_user_id FROM influm_worker.profiles_v31 WHERE platform='youtube' AND platform_user_id ~ '^UC[A-Za-z0-9_-]{22}$'")]
    found, counts, calls = set(), Counter(), 0
    for i in range(0, len(ids), 50):
        r = await client.get("https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "id": ",".join(ids[i:i+50]), "maxResults": "50", "key": key}, timeout=20)
        calls += 1
        if r.status_code != 200:
            print(f"[BULK] links youtube_http={r.status_code} stop", flush=True); break
        for item in r.json().get("items", []):
            src = "https://www.youtube.com/channel/" + item.get("id", "")
            for m in LINK.findall(item.get("snippet", {}).get("description", "") or ""):
                t = public_profile_link("https://www." + m.lower().rstrip("."))
                if t and (t[0], t[1]) not in found:
                    found.add((t[0], t[1]))
                    if WRITE:
                        await enqueue(conn, t[0], t[1], t[2], src, "description_link", counts)
    print(f"[BULK] links channels={len(ids)} api_calls={calls} found_tiktok={sum(1 for p,_ in found if p=='tiktok')} found_instagram={sum(1 for p,_ in found if p=='instagram')} queued={dict(counts)}", flush=True)

async def main():
    print(f"[BULK] mode={'write' if WRITE else 'dry-run'}", flush=True)
    conn = await asyncpg.connect(DATABASE_URL, statement_cache_size=0, timeout=20, command_timeout=60)
    try:
        async with httpx.AsyncClient() as client:
            if os.environ.get("BULK_STEP") == "links":
                await youtube_links(conn, client)
                return
            await youtube(conn)
            for p in ("instagram", "tiktok"):
                await social(conn, client, p)
    finally:
        await conn.close()

if __name__ == "__main__":
    asyncio.run(main())
