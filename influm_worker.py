import asyncio
import hashlib
import json
import os
import re
import statistics
import uuid
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

import asyncpg
import httpx
from social_adapters import links_from_public_text

DATABASE_URL = os.environ.get("DATABASE_URL")
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY")
EXPECTED_PROJECT = "wqbljllasakmzrxmfozp"
BATCH_SIZE = 50
ANALYTICS_APPROVED = False  # follower-only policy; do not alter the stored repository variable
DISCOVERY_LIMIT = 5
DISCOVERY_FANOUT = 25
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
HANDLE = re.compile(r"@[A-Za-z0-9._-]{1,100}")
YT_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com"}

class CollectionError(Exception):
    def __init__(self, code, status=None):
        super().__init__(code)
        self.status = status

# 403 reasons that concern one channel only (private sections, closed channels) — skip that channel and keep going.
PER_RESOURCE_403 = {"channelSectionForbidden", "channelForbidden", "channelClosed", "channelSuspended", "playlistForbidden"}
# Quota or rate limits: stop for this run and rest quietly (no failed run).
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded", "RESOURCE_EXHAUSTED"}

def api_reason(exc):
    return str(exc).split("_", 4)[-1] if str(exc).startswith("youtube_api_http_") else ""

def is_quota(exc):
    return isinstance(exc, CollectionError) and (exc.status == 429 or api_reason(exc) in QUOTA_REASONS)

def is_key_failure(exc):
    """True only when the API key itself is rejected (not one channel, not quota)."""
    if not isinstance(exc, CollectionError) or exc.status not in (401, 403):
        return False
    return not is_quota(exc) and api_reason(exc) not in PER_RESOURCE_403

def validate_target():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL missing")
    u = urlsplit(DATABASE_URL)
    host = (u.hostname or "").lower()
    user = unquote(u.username or "")
    if host == f"db.{EXPECTED_PROJECT}.supabase.co":
        return
    if host.endswith(".pooler.supabase.com") and user.endswith("." + EXPECTED_PROJECT):
        return
    raise RuntimeError("DATABASE_URL does not identify the required Supabase project; correct the repository secret")

def integer(value):
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        return int(value)
    return None

def walk(obj, key):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            yield from walk(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v, key)

def verify_url(url, handle):
    u = urlsplit(url)
    if (u.scheme != "https" or u.hostname not in YT_HOSTS or u.username or
        u.password or u.port not in (None, 443) or u.path.rstrip("/").lower() != "/" + handle.lower()):
        raise CollectionError("invalid_youtube_source")

async def api(client, resource, **params):
    response = await client.get(
        "https://youtube.googleapis.com/youtube/v3/" + resource,
        params={**params, "key": YOUTUBE_API_KEY.strip()},
        follow_redirects=False,
        auth=None,
    )
    if response.status_code != 200:
        reason = "unknown"
        try:
            error = response.json().get("error", {})
            candidates = [d.get("reason") for d in error.get("details", []) if isinstance(d, dict)]
            candidates += [d.get("reason") for d in error.get("errors", []) if isinstance(d, dict)]
            candidates += [error.get("status")]
            reason = next((v for v in candidates if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", v)), "unknown")
        except (ValueError, TypeError, AttributeError):
            pass
        raise CollectionError("youtube_api_http_" + str(response.status_code) + "_" + reason, response.status_code)
    return response.json()

async def official(client, handle):
    selector = {"id": handle} if CHANNEL_ID.fullmatch(handle) else {"forHandle": handle}
    data = await api(client, "channels", part="snippet,statistics,contentDetails", **selector)
    items = data.get("items", [])
    if len(items) != 1 or not CHANNEL_ID.fullmatch(items[0].get("id", "")):
        raise CollectionError("youtube_channel_not_verified")
    ch = items[0]
    st = ch.get("statistics", {})
    result = {
        "id": ch["id"],
        "name": ch.get("snippet", {}).get("title"),
        "followers": None if st.get("hiddenSubscriberCount") else integer(st.get("subscriberCount")),
        "median": None,
        "engagement": None,
        "source": "youtube_data_api",
        "discovery_links": links_from_public_text(ch.get("snippet", {}).get("description")),
    }
    if CHANNEL_ID.fullmatch(handle) and ch["id"] != handle:
        raise CollectionError("youtube_channel_id_mismatch")
    if not ANALYTICS_APPROVED:
        return result
    playlist = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    if not playlist:
        return result
    try:
        p = await api(client, "playlistItems", part="contentDetails", playlistId=playlist, maxResults=15)
        ids = [x.get("contentDetails", {}).get("videoId") for x in p.get("items", [])]
        if len(ids) != 15 or len(set(ids)) != 15 or not all(isinstance(x, str) for x in ids):
            return result
        videos = await api(client, "videos", part="statistics,snippet", id=",".join(ids))
        by_id = {x["id"]: x for x in videos.get("items", [])}
        if any(i not in by_id or by_id[i].get("snippet", {}).get("channelId") != ch["id"] for i in ids):
            return result
        stats = [by_id[i].get("statistics", {}) for i in ids]
        views = [integer(s.get("viewCount")) for s in stats]
        if any(x is None for x in views):
            return result
        result["median"] = statistics.median(views)
        likes = [integer(s.get("likeCount")) for s in stats]
        comments = [integer(s.get("commentCount")) for s in stats]
        if all(x is not None for x in likes + comments) and sum(views) > 0:
            from decimal import Decimal
            result["engagement"] = Decimal(sum(likes) + sum(comments)) / Decimal(sum(views))
        return result
    except (CollectionError, httpx.HTTPError, ValueError, KeyError) as exc:
        if is_key_failure(exc) or is_quota(exc):
            raise
        reason = str(exc) if isinstance(exc, CollectionError) else type(exc).__name__
        print(f"[INFLUM] official_video_metrics_unavailable reason={reason}", flush=True)
        return result

async def public_metadata(client, url, handle):
    verify_url(url, handle)
    response = await client.get(url, follow_redirects=False)
    if response.status_code != 200:
        raise CollectionError("youtube_public_http_" + str(response.status_code), response.status_code)
    match = re.search(r'(?:var\s+ytInitialData\s*=|window\["ytInitialData"\]\s*=)\s*', response.text)
    if not match:
        raise CollectionError("public_channel_metadata_missing", response.status_code)
    try:
        data, _ = json.JSONDecoder().raw_decode(response.text[match.end():])
    except ValueError:
        raise CollectionError("public_channel_metadata_invalid", response.status_code)
    records = list(walk(data.get("metadata", {}), "channelMetadataRenderer"))
    if len(records) != 1 or not isinstance(records[0], dict):
        raise CollectionError("public_channel_not_verified", response.status_code)
    m = records[0]
    cid = m.get("externalId", "")
    if not CHANNEL_ID.fullmatch(cid):
        raise CollectionError("public_channel_id_missing", response.status_code)
    urls = [m.get("vanityChannelUrl"), *(m.get("ownerUrls") or [])]
    if not any(isinstance(u, str) and urlsplit(u).hostname in YT_HOSTS and
               urlsplit(u).path.rstrip("/").lower() == "/" + handle.lower() for u in urls):
        raise CollectionError("public_handle_not_verified", response.status_code)
    # Public abbreviated counts are not exact observations. Keep them NULL.
    followers = None
    for text in walk(data.get("header", {}), "subscriberCountText"):
        if not isinstance(text, dict):
            continue
        label = text.get("simpleText", "")
        if not label:
            label = "".join(x.get("text", "") for x in text.get("runs", []))
        count = re.fullmatch(r"([0-9][0-9,]*) subscribers?", label)
        if count:
            followers = integer(count.group(1).replace(",", ""))
            break
    return {"id": cid, "name": m.get("title"), "followers": followers,
            "median": None, "engagement": None, "source": "public_channel_metadata"}

CLAIM = """
WITH due AS (
    SELECT id FROM influm_worker.collection_jobs
    WHERE platform = 'youtube' AND provider = 'direct'
      AND ((status IN ('pending','retry','completed') AND next_run_at <= now())
           OR ($3 AND status='retry' AND last_error='analytics_approval_pending')
           OR (status = 'running' AND lease_until < now()))
    ORDER BY (status='running' OR (status='retry' AND last_error='expired_lease')) DESC,
             (status='pending') DESC, next_run_at, priority DESC, id
    LIMIT $1 FOR UPDATE SKIP LOCKED
)
UPDATE influm_worker.collection_jobs j
SET status='running', attempts=attempts+1, lease_token=$2,
    lease_until=now()+interval '30 minutes', updated_at=now()
FROM due WHERE j.id=due.id
RETURNING j.*
"""

async def finish(conn, job, token, result=None, error=None, http_status=None):
    async with conn.transaction():
        owned = await conn.fetchval(
            "SELECT id FROM influm_worker.collection_jobs WHERE id=$1 AND lease_token=$2 AND status='running' FOR UPDATE",
            job["id"], token)
        if owned is None:
            raise RuntimeError("lost job lease")
        complete = result is not None and result['followers'] is not None and result['followers'] > 0
        if result is not None:
            cid = result["id"]
            await conn.execute("""
                INSERT INTO public.influm_youtube_subscriber_observations
                    (channel_id,display_name,subscriber_count,observed_at)
                VALUES ($1,$2,$3,now())
                ON CONFLICT(channel_id) DO UPDATE SET
                    display_name=EXCLUDED.display_name,
                    subscriber_count=EXCLUDED.subscriber_count,observed_at=EXCLUDED.observed_at
                """, cid, result["name"], result["followers"])
            canonical = "inf_" + hashlib.sha256(("youtube:" + cid).encode()).hexdigest()[:20]
            existing_username = await conn.fetchval(
                "SELECT username FROM influm_worker.profiles_v31 WHERE platform='youtube' AND platform_user_id=$1 ORDER BY collected_at DESC LIMIT 1", cid)
            username = existing_username or job["profile_key"].lower()
            if not ANALYTICS_APPROVED and existing_username:
                await conn.execute("UPDATE influm_worker.profiles_v31 SET followers_count=$3,collected_at=now() WHERE platform='youtube' AND username=$1 AND platform_user_id=$2",existing_username,cid,result["followers"])
            else:
                await conn.execute("""
                INSERT INTO influm_worker.profiles_v31
                    (canonical_id,platform,platform_user_id,username,display_name,profile_url,
                     followers_count,median_view_count,engagement_rate,fake_penalty,momentum_30d,collected_at)
                VALUES ($1,'youtube',$2,$3,$4,$5,$6,$7,$8,NULL,1.00,now())
                ON CONFLICT (platform,username) DO UPDATE SET
                    platform_user_id=EXCLUDED.platform_user_id,
                    display_name=EXCLUDED.display_name, profile_url=EXCLUDED.profile_url,
                    followers_count=EXCLUDED.followers_count, median_view_count=EXCLUDED.median_view_count,
                    engagement_rate=EXCLUDED.engagement_rate, collected_at=EXCLUDED.collected_at
                WHERE influm_worker.profiles_v31.platform_user_id IS NULL
                   OR influm_worker.profiles_v31.platform_user_id=EXCLUDED.platform_user_id
                """, canonical, cid, username, result["name"],
                "https://www.youtube.com/channel/" + cid,
                result["followers"], result["median"], result["engagement"])
            if not await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.profiles_v31 WHERE platform='youtube' AND username=$1 AND platform_user_id=$2)", username, cid):
                raise RuntimeError("profile identity conflict")
        raw_only = False
        await conn.execute("""
            UPDATE influm_worker.collection_jobs
            SET status=$3, lease_token=NULL, lease_until=NULL, last_http_status=$4,
                last_error=$5, updated_at=now(),
                next_run_at=now()+CASE WHEN $3='completed' OR $5='analytics_approval_pending' THEN interval '24 hours' ELSE interval '1 hour' END
            WHERE id=$1 AND lease_token=$2
            """, job["id"], token, "completed" if complete else "retry",
            http_status, None if complete else ("analytics_approval_pending" if raw_only else (error or "required_metrics_missing")))
        return complete

async def finish_many(conn, token, pairs):
    """Store a whole batch of verified channel results in a few set-based statements.
    pairs: list of (job, result). Returns number of jobs completed with a positive count."""
    if not pairs:
        return 0
    seen = {}
    for job, r in pairs:
        seen.setdefault(r["id"], (job, r))
    uniq = list(seen.values())
    cids = [r["id"] for _, r in uniq]
    names = [r["name"] for _, r in uniq]
    counts = [r["followers"] for _, r in uniq]
    usernames = [j["profile_key"].lower() for j, _ in uniq]
    canon = ["inf_" + hashlib.sha256(("youtube:" + c).encode()).hexdigest()[:20] for c in cids]
    async with conn.transaction():
        await conn.execute("""
            INSERT INTO public.influm_youtube_subscriber_observations
                (channel_id,display_name,subscriber_count,observed_at)
            SELECT c,n,f,now() FROM unnest($1::text[],$2::text[],$3::bigint[]) AS x(c,n,f)
            ON CONFLICT(channel_id) DO UPDATE SET
                display_name=EXCLUDED.display_name,
                subscriber_count=EXCLUDED.subscriber_count,observed_at=EXCLUDED.observed_at
            """, cids, names, counts)
        # Known channels: refresh the follower count only (same as the per-job path).
        updated = await conn.fetch("""
            UPDATE influm_worker.profiles_v31 p SET followers_count=x.f, collected_at=now()
            FROM unnest($1::text[],$2::bigint[]) AS x(c,f)
            WHERE p.platform='youtube' AND p.platform_user_id=x.c
            RETURNING x.c
            """, cids, counts)
        known = {r["c"] for r in updated}
        new = [i for i, c in enumerate(cids) if c not in known]
        if new:
            await conn.execute("""
                INSERT INTO influm_worker.profiles_v31
                    (canonical_id,platform,platform_user_id,username,display_name,profile_url,
                     followers_count,median_view_count,engagement_rate,fake_penalty,momentum_30d,collected_at)
                SELECT k,'youtube',c,u,n,'https://www.youtube.com/channel/'||c,f,NULL,NULL,NULL,1.00,now()
                FROM unnest($1::text[],$2::text[],$3::text[],$4::text[],$5::bigint[]) AS x(k,c,u,n,f)
                ON CONFLICT (platform,username) DO UPDATE SET
                    platform_user_id=EXCLUDED.platform_user_id, display_name=EXCLUDED.display_name,
                    profile_url=EXCLUDED.profile_url, followers_count=EXCLUDED.followers_count,
                    collected_at=EXCLUDED.collected_at
                WHERE influm_worker.profiles_v31.platform_user_id IS NULL
                   OR influm_worker.profiles_v31.platform_user_id=EXCLUDED.platform_user_id
                """, [canon[i] for i in new], [cids[i] for i in new], [usernames[i] for i in new],
                [names[i] for i in new], [counts[i] for i in new])
        stored = {r["platform_user_id"] for r in await conn.fetch(
            "SELECT platform_user_id FROM influm_worker.profiles_v31 WHERE platform='youtube' AND platform_user_id=ANY($1::text[])", cids)}
        ids=[]; states=[]; errors=[]
        positive = 0
        for job, r in pairs:
            if r["id"] not in stored:
                ok, err = False, "profile_identity_conflict"
            else:
                ok = r["followers"] is not None and r["followers"] > 0
                err = None if ok else "required_metrics_missing"
            positive += int(ok)
            ids.append(job["id"]); states.append("completed" if ok else "retry"); errors.append(err)
        await conn.execute("""
            UPDATE influm_worker.collection_jobs j
            SET status=CASE WHEN x.e='profile_identity_conflict' AND j.attempts>=3 THEN 'blocked' ELSE x.s END,
                lease_token=NULL, lease_until=NULL, last_http_status=200,
                last_error=x.e, updated_at=now(),
                -- Conflicts and hidden subscriber counts do not resolve within an hour:
                -- recheck daily, and stop identity conflicts after three attempts.
                next_run_at=now()+interval '24 hours'
            FROM unnest($1::bigint[],$2::text[],$3::text[]) AS x(i,s,e)
            WHERE j.id=x.i AND j.lease_token=$4 AND j.status='running'
            """, ids, states, errors, token)
    return positive

async def discover(conn, client, cid):
    source = "https://www.youtube.com/channel/" + cid
    depth = await conn.fetchval("""
        SELECT min(depth) FROM influm_worker.discovery_edges
        WHERE target_url=$1 AND relation_type='channel_reference'
        """, source)
    depth = depth if depth is not None else 0
    if depth >= 3:
        return 0
    data = await api(client, "channelSections", part="contentDetails", channelId=cid)
    targets = set()
    for item in data.get("items", []):
        for target in item.get("contentDetails", {}).get("channels", []):
            if isinstance(target, str) and CHANNEL_ID.fullmatch(target) and target != cid:
                targets.add(target)
    picked = sorted(targets)[:DISCOVERY_FANOUT]
    if not picked:
        return 0
    urls = ["https://www.youtube.com/channel/" + t for t in picked]
    # Set-based writes: two round trips instead of two per target.
    async with conn.transaction():
        await conn.execute("""
            INSERT INTO influm_worker.discovery_edges
                (source_url,target_url,source_platform,target_platform,relation_type,depth)
            SELECT $1,u,'youtube','youtube','channel_reference',$3 FROM unnest($2::text[]) AS u
            ON CONFLICT DO NOTHING
            """, source, urls, depth + 1)
        rows = await conn.fetch("""
            INSERT INTO influm_worker.collection_jobs (platform,profile_key,source_url,provider,priority)
            SELECT 'youtube',t,u,'direct',40 FROM unnest($1::text[],$2::text[]) AS x(t,u)
            WHERE NOT EXISTS (SELECT 1 FROM influm_worker.profiles_v31
                WHERE platform='youtube' AND platform_user_id=x.t)
            ON CONFLICT DO NOTHING RETURNING id
            """, picked, urls)
    added = len(rows)
    return added

async def enqueue_social_links(conn,result):
    # A URL in a description is a discovery lead, not proof of common ownership.
    links = result.get("discovery_links",[])[:20]
    if not links:
        return 0
    source = "https://www.youtube.com/channel/" + result["id"]
    added = 0
    async with conn.transaction():
        for platform,handle,url in links:
            await conn.execute("""
                INSERT INTO influm_worker.discovery_edges
                    (source_url,target_url,source_platform,target_platform,relation_type,depth)
                VALUES ($1,$2,'youtube',$3,'profile_link',1)
                ON CONFLICT DO NOTHING
                """,source,url,platform)
            row=await conn.fetchval("""
                INSERT INTO influm_worker.collection_jobs(platform,profile_key,source_url,provider,priority)
                VALUES ($1,$2,$3,'wikidata_public',60)
                ON CONFLICT DO NOTHING RETURNING id
                """,platform,handle,url)
            added+=int(row is not None)
    return added

RUN_SECONDS = int(os.environ.get("INFLUM_YT_RUN_SECONDS", "900"))   # 15-minute time budget per run
MAX_BATCHES = int(os.environ.get("INFLUM_YT_MAX_BATCHES", "120"))    # hard cap: 120 x 50 = 6,000 channels
MAX_DISCOVERY_CALLS = 40                                             # channelSections calls per run (1 unit each)

QUOTA_HIT=[False]

async def process_batch(conn, client, token, jobs, discovery_budget):
    """Process one claimed batch. Returns (stored, positive, added, discovered, auth_failed, discovery_calls)."""
    stored=positive=added=discovered=calls=0
    auth_failed=False
    ids=[]; handles=[]; invalid=[]
    for job in jobs:
        key=job["profile_key"]
        if CHANNEL_ID.fullmatch(key) and job["source_url"]=="https://www.youtube.com/channel/"+key:
            ids.append(job)
        elif HANDLE.fullmatch(key):
            try:
                verify_url(job["source_url"],key)
                handles.append(job)
            except CollectionError:
                invalid.append(job)
        else:
            invalid.append(job)
    for job in invalid:
        await finish(conn,job,token,error="invalid_channel_reference")
    groups=[(ids,{"id":",".join(j["profile_key"] for j in ids)})] if ids else []
    groups += [([j],{"forHandle":j["profile_key"]}) for j in handles]
    for group,selector in groups:
        try:
            data=await api(client,"channels",part="snippet,statistics",**selector)
            byid={ch.get("id"):ch for ch in data.get("items",[]) if CHANNEL_ID.fullmatch(ch.get("id",""))}
            pairs=[]
            for job in group:
                key=job["profile_key"]
                ch=byid.get(key) if CHANNEL_ID.fullmatch(key) else (next(iter(byid.values())) if len(byid)==1 else None)
                if not ch:
                    await finish(conn,job,token,error="youtube_channel_not_verified",http_status=200)
                    continue
                st=ch.get("statistics",{})
                pairs.append((job,{"id":ch["id"],"name":ch.get("snippet",{}).get("title"),
                    "followers":None if st.get("hiddenSubscriberCount") else integer(st.get("subscriberCount")),
                    "median":None,"engagement":None,"source":"youtube_data_api",
                    "discovery_links":links_from_public_text(ch.get("snippet",{}).get("description"))}))
            positive+=await finish_many(conn,token,pairs)
            stored+=len(pairs)
            for _,result in pairs:
                added+=await enqueue_social_links(conn,result)
        except CollectionError as exc:
            stop = is_key_failure(exc) or is_quota(exc)
            auth_failed |= stop
            for job in group:
                if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.collection_jobs WHERE id=$1 AND lease_token=$2)",job["id"],token):
                    await finish(conn,job,token,error=str(exc),http_status=exc.status)
            print(f"[YT] API error={exc}",flush=True)
            if stop:
                if is_quota(exc):
                    QUOTA_HIT[0]=True
                return stored,positive,added,discovered,auth_failed,calls
    # Bounded free discovery from related-channel sections; never collects video metrics.
    for j in ids[:DISCOVERY_LIMIT]:
        if calls>=discovery_budget:
            break
        calls+=1
        try:
            discovered+=await discover(conn,client,j["profile_key"])
        except (CollectionError,httpx.HTTPError) as exc:
            print(f"[YT] discovery_error={exc}",flush=True)
            if is_quota(exc):
                QUOTA_HIT[0]=True; auth_failed=True
                break
            if is_key_failure(exc):
                auth_failed=True
                break
    return stored,positive,added,discovered,auth_failed,calls

async def main():
    if not re.fullmatch(r"AIza[A-Za-z0-9_-]{35}",YOUTUBE_API_KEY or ""):
        raise RuntimeError("YOUTUBE_API_KEY format invalid")
    validate_target()
    loop=asyncio.get_running_loop()
    deadline=loop.time()+RUN_SECONDS
    conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
    totals={"batches":0,"claimed":0,"stored":0,"positive":0,"social":0,"discovered":0,"discovery_calls":0}
    auth_failed=False
    try:
        async with httpx.AsyncClient(timeout=25,follow_redirects=False) as client:
            # Repeat 50-channel batches until the time budget, the batch cap, or an empty queue.
            while totals["batches"]<MAX_BATCHES and loop.time()<deadline:
                token=uuid.uuid4()
                jobs=await conn.fetch(CLAIM,BATCH_SIZE,token,False)
                if not jobs:
                    break
                totals["batches"]+=1; totals["claimed"]+=len(jobs)
                s,p,a,d,auth,calls=await process_batch(conn,client,token,jobs,MAX_DISCOVERY_CALLS-totals["discovery_calls"])
                totals["stored"]+=s; totals["positive"]+=p; totals["social"]+=a
                totals["discovered"]+=d; totals["discovery_calls"]+=calls
                if auth:
                    auth_failed=True
                    break
                if totals["batches"]%10==0:
                    print(f"[YT] progress batches={totals['batches']} stored={totals['stored']}",flush=True)
        print("[YT] "+" ".join(f"{k}={v}" for k,v in totals.items()),flush=True)
        if totals["claimed"]==0:
            print("[YT] no due jobs",flush=True)
            return
        if QUOTA_HIT[0]:
            print("[YT] quota_or_rate_limit reached; resting until next run",flush=True)
            return
        if auth_failed:
            raise RuntimeError("YouTube API key rejected")
        if totals["stored"]==0:
            # Dead or closed channels in the queue are marked and skipped; this is not a failure.
            print("[YT] warning: no profiles stored this run (all claimed channels unavailable)",flush=True)
    finally:
        await conn.close()

if __name__=="__main__":
    asyncio.run(main())
