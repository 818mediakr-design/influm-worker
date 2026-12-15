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
                        await enqueue(conn, t[0], t[1], t[2], None, None, counts)
    print(f"[BULK] links channels={len(ids)} api_calls={calls} found_tiktok={sum(1 for p,_ in found if p=='tiktok')} found_instagram={sum(1 for p,_ in found if p=='instagram')} queued={dict(counts)}", flush=True)

ID_PROPS = {"instagram": "P2003", "tiktok": "P7085", "youtube": "P2397"}
ID_RE = {"instagram": re.compile(r"^[a-z0-9._]{1,30}$"), "tiktok": re.compile(r"^[a-z0-9._]{2,24}$"),
         "youtube": re.compile(r"^UC[A-Za-z0-9_-]{22}$")}
ID_TOP = int(os.environ.get("BULK_ID_TOP", "12000"))
ID_MIN_SL = int(os.environ.get("BULK_ID_MIN_SL", "3"))
# people and music acts only (no places, institutions, brands)
ID_TYPES = "wd:Q5 wd:Q215380 wd:Q9212979 wd:Q5741069 wd:Q2088357"

def ids_query(prop, offset, size):
    return f"""{WD_PREFIXES}
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?item ?h ?sl ?ko ?en WHERE {{
 {{ SELECT ?item ?h ?sl WHERE {{
   VALUES ?t {{ {ID_TYPES} }}
   ?item wdt:{prop} ?h ; wdt:P31 ?t ; wikibase:sitelinks ?sl .
   FILTER(?sl >= {ID_MIN_SL})
   FILTER NOT EXISTS {{ ?item wdt:P570 ?died }}
   FILTER NOT EXISTS {{ VALUES ?o {{ wd:Q82955 wd:Q372436 wd:Q193391 }} ?item wdt:P106 ?o }}
 }} ORDER BY DESC(?sl) ?item LIMIT {size} OFFSET {offset} }}
 OPTIONAL {{ ?item rdfs:label ?ko FILTER(lang(?ko)="ko") }}
 OPTIONAL {{ ?item rdfs:label ?en FILTER(lang(?en)="en") }}
}}"""

async def wikidata_ids(conn, client, platform):
    """Public Wikidata (CC0) account identifiers for notable people/music acts, ordered by
    sitelink count (fame proxy). Instagram/TikTok: identity rows with no follower count.
    YouTube: channel IDs queued so the normal worker fills subscriber counts."""
    prop, rows, offset, size = ID_PROPS[platform], [], 0, 2000
    while offset < ID_TOP + 4000:
        page = None
        for attempt in range(3):
            try:
                page = await wikidata_query(client, ids_query(prop, offset, size)); break
            except Exception as exc:
                print(f"[BULK] ids {platform} offset={offset} attempt={attempt+1} error={type(exc).__name__}", flush=True)
                await asyncio.sleep(20)
        if page is None: break
        rows += page
        print(f"[BULK] ids {platform} offset={offset} rows={len(page)}", flush=True)
        if len(page) < size: break
        offset += size
        await asyncio.sleep(3)
    by_item, by_handle = {}, {}
    for r in rows:
        q = r["item"]["value"].rsplit("/", 1)[-1]
        h = r["h"]["value"].strip().lstrip("@")
        h = h if platform == "youtube" else h.lower()
        if not ID_RE[platform].match(h): continue
        e = by_item.setdefault(q, {"h": set(), "sl": int(r["sl"]["value"]), "name": None, "en": None})
        e["h"].add(h)
        e["name"] = e["name"] or (r.get("ko") or {}).get("value") or (r.get("en") or {}).get("value")
        e["en"] = e["en"] or (r.get("en") or {}).get("value")
        by_handle.setdefault(h, set()).add(q)
    picked = []
    for q, e in by_item.items():
        if len(e["h"]) != 1: continue          # several accounts for one entity: ambiguous
        h = next(iter(e["h"]))
        if len(by_handle[h]) != 1: continue    # one account claimed by several entities
        picked.append((e["sl"], q, h, e["name"], e["en"]))
    picked.sort(key=lambda x: (-x[0], x[1]))
    picked = picked[:ID_TOP]
    if platform == "youtube":
        keys = [h for _, _, h, *_ in picked]
        known = {r["k"] for r in await conn.fetch("""SELECT platform_user_id k FROM influm_worker.profiles_v31 WHERE platform='youtube' AND platform_user_id = ANY($1)
            UNION SELECT profile_key FROM influm_worker.collection_jobs WHERE platform='youtube' AND profile_key = ANY($1)""", keys)}
        new = [h for h in keys if h not in known]
        print(f"[BULK] ids youtube statements={len(rows)} usable={len(picked)} new_jobs={len(new)} top5={[x[3] for x in picked[:5]]}", flush=True)
        if WRITE:
            if new:
                await conn.execute("""INSERT INTO influm_worker.collection_jobs(platform,profile_key,source_url,provider,priority)
                  SELECT 'youtube',k,'https://www.youtube.com/channel/'||k,'direct',75 FROM unnest($1::text[]) k
                  WHERE NOT EXISTS (SELECT 1 FROM influm_worker.collection_jobs j WHERE j.platform='youtube' AND j.profile_key=k)""", new)
            await world(conn, platform, picked, set(new) | {r['k'] for r in await conn.fetch("SELECT profile_key k FROM influm_worker.collection_jobs WHERE platform='youtube' AND priority=75 AND profile_key = ANY($1)", keys)})
        return
    known = {r["u"] for r in await conn.fetch("SELECT lower(username) u FROM influm_worker.profiles_v31 WHERE platform=$1", platform)}
    # accounts already in the Korean collection queue are not world-only (keep them on the Korean chart)
    queued = {r["u"] for r in await conn.fetch("SELECT lower(ltrim(profile_key,'@')) u FROM influm_worker.collection_jobs WHERE platform=$1", platform)}
    new = [x for x in picked if x[2] not in known]
    print(f"[BULK] ids {platform} statements={len(rows)} usable={len(picked)} already={len(picked)-len(new)} new={len(new)} top5={[x[3] for x in picked[:5]]}", flush=True)
    if not WRITE: return
    url = (lambda h: "https://www.instagram.com/"+h+"/") if platform == "instagram" else (lambda h: "https://www.tiktok.com/@"+h)
    await conn.executemany("""INSERT INTO influm_worker.profiles_v31
      (canonical_id,platform,platform_user_id,username,display_name,profile_url,followers_count,external_links)
      VALUES ($1,$2,NULL,$3,$4,$5,NULL,$6::jsonb) ON CONFLICT(platform,username) DO NOTHING""",
      [("inf_"+hashlib.sha256((platform+":"+h).encode()).hexdigest()[:20], platform, h, n, url(h),
        json.dumps([{"source": "wikidata", "qid": q, "sitelinks": sl}])) for sl, q, h, n, _ in new])
    await world(conn, platform, picked, {x[2] for x in new if x[2] not in queued})
    print(f"[BULK] ids {platform} inserted={len(new)}", flush=True)

async def world(conn, platform, picked, added):
    """WORLD chart membership. added=True rows exist only because of this import (hidden from the Korean chart)."""
    await conn.executemany("""INSERT INTO influm_worker.world_members(platform,key,name,fame,added,source,qid,name_en)
      VALUES ($1,$2,$3,$4,$5,'wikidata_ids',$6,$7)
      ON CONFLICT (platform,key) DO UPDATE SET name=coalesce(excluded.name,world_members.name), name_en=coalesce(excluded.name_en,world_members.name_en),
        fame=greatest(excluded.fame,world_members.fame), added=world_members.added OR excluded.added""",
      [(platform, h, n, sl, h in added, q, en) for sl, q, h, n, en in picked])
    print(f"[BULK] ids {platform} world_members={len(picked)} added={len(added)}", flush=True)

# Politicians and statespeople are kept off the WORLD chart (user decision 2026-12-16).
EXCLUDE_OCCUPATIONS = "wd:Q82955 wd:Q372436 wd:Q193391"  # politician, statesperson, diplomat

def exclude_query(prop):
    return f"""PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
SELECT DISTINCT ?item WHERE {{ VALUES ?o {{ {EXCLUDE_OCCUPATIONS} }} ?item wdt:P106 ?o ; wdt:{prop} ?h . }}"""

async def world_exclude(conn, client):
    qids = set()
    for platform, prop in ID_PROPS.items():
        for attempt in range(3):
            try:
                rows = await wikidata_query(client, exclude_query(prop)); break
            except Exception as exc:
                print(f"[BULK] exclude {platform} attempt={attempt+1} error={type(exc).__name__}", flush=True); rows = None
                await asyncio.sleep(30)
        if rows is None:
            print(f"[BULK] exclude {platform} skipped", flush=True); continue
        found = {r["item"]["value"].rsplit("/", 1)[-1] for r in rows}
        qids |= found
        print(f"[BULK] exclude {platform} politicians_with_account={len(found)}", flush=True)
        await asyncio.sleep(5)
    hit = await conn.fetchval("SELECT count(*) FROM influm_worker.world_members WHERE qid = ANY($1) AND NOT excluded", list(qids))
    print(f"[BULK] exclude world_members_to_hide={hit}", flush=True)
    if WRITE and hit:
        await conn.execute("UPDATE influm_worker.world_members SET excluded=true WHERE qid = ANY($1)", list(qids))

async def world_names(conn, client):
    """Fill missing English names of world members from Wikidata labels (wbgetentities, 50 ids per call)."""
    from social_adapters import WD_AGENT
    rows = await conn.fetch("SELECT DISTINCT qid FROM influm_worker.world_members WHERE name_en IS NULL AND qid ~ '^Q[0-9]+$' AND NOT excluded")
    qids, names = [r["qid"] for r in rows], {}
    for i in range(0, len(qids), 50):
        r = await client.get("https://www.wikidata.org/w/api.php", params={"action": "wbgetentities", "ids": "|".join(qids[i:i+50]),
            "props": "labels", "languages": "en", "format": "json"}, headers={"User-Agent": WD_AGENT}, timeout=30)
        if r.status_code != 200:
            print(f"[BULK] names http={r.status_code} stop at {i}", flush=True); break
        for q, ent in (r.json().get("entities") or {}).items():
            v = ((ent.get("labels") or {}).get("en") or {}).get("value")
            if v: names[q] = v
        await asyncio.sleep(1)
    print(f"[BULK] names missing={len(qids)} found={len(names)}", flush=True)
    if WRITE and names:
        await conn.executemany("UPDATE influm_worker.world_members SET name_en=$2 WHERE qid=$1 AND name_en IS NULL", list(names.items()))

async def main():
    print(f"[BULK] mode={'write' if WRITE else 'dry-run'}", flush=True)
    conn = await asyncpg.connect(DATABASE_URL, statement_cache_size=0, timeout=20, command_timeout=60)
    try:
        async with httpx.AsyncClient() as client:
            if os.environ.get("BULK_STEP") == "names":
                await world_names(conn, client)
                return
            if os.environ.get("BULK_STEP") == "exclude":
                await world_exclude(conn, client)
                return
            if os.environ.get("BULK_STEP") == "ids":
                for p in os.environ.get("BULK_ID_PLATFORMS", "youtube,instagram,tiktok").split(","):
                    await wikidata_ids(conn, client, p)
                return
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
