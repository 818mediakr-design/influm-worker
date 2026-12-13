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
EXPECTED_PROJECT = "aiseadvdcyzvbiqsfxzu"
BATCH_SIZE = 25
ANALYTICS_APPROVED = os.environ.get("YOUTUBE_ANALYTICS_APPROVED", "").lower() == "true"
DISCOVERY_LIMIT = 5
DISCOVERY_FANOUT = 25
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
HANDLE = re.compile(r"@[A-Za-z0-9._-]{1,100}")
YT_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com"}

class CollectionError(Exception):
    def __init__(self, code, status=None):
        super().__init__(code)
        self.status = status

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
        if isinstance(exc, CollectionError) and exc.status in (401,403):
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
    ORDER BY (status='pending') DESC, next_run_at, priority DESC, id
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
        complete = result is not None and all(result[k] is not None for k in ("followers", "median", "engagement"))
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
                # Do not overwrite earlier approved/test-derived metrics with a raw-only observation.
                pass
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
        raw_only = result is not None and not ANALYTICS_APPROVED
        await conn.execute("""
            UPDATE influm_worker.collection_jobs
            SET status=$3, lease_token=NULL, lease_until=NULL, last_http_status=$4,
                last_error=$5, updated_at=now(),
                next_run_at=now()+CASE WHEN $3='completed' OR $5='analytics_approval_pending' THEN interval '24 hours' ELSE interval '1 hour' END
            WHERE id=$1 AND lease_token=$2
            """, job["id"], token, "completed" if complete else "retry",
            http_status, None if complete else ("analytics_approval_pending" if raw_only else (error or "required_metrics_missing")))
        return complete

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
    added = 0
    async with conn.transaction():
        for target in sorted(targets)[:DISCOVERY_FANOUT]:
            url = "https://www.youtube.com/channel/" + target
            await conn.execute("""
                INSERT INTO influm_worker.discovery_edges
                    (source_url,target_url,source_platform,target_platform,relation_type,depth)
                VALUES ($1,$2,'youtube','youtube','channel_reference',$3)
                ON CONFLICT DO NOTHING
                """, source, url, depth + 1)
            row = await conn.fetchval("""
                INSERT INTO influm_worker.collection_jobs
                    (platform,profile_key,source_url,provider,priority)
                SELECT 'youtube',$1,$2,'direct',40
                WHERE NOT EXISTS (SELECT 1 FROM influm_worker.profiles_v31
                    WHERE platform='youtube' AND platform_user_id=$1)
                ON CONFLICT (platform,profile_key,provider) DO NOTHING RETURNING id
                """, target, url)
            added += int(row is not None)
    return added

async def enqueue_social_links(conn,result):
    # A URL in a description is a discovery lead, not proof of common ownership.
    source = "https://www.youtube.com/channel/" + result["id"]
    added = 0
    async with conn.transaction():
        for platform,handle,url in result.get("discovery_links",[])[:20]:
            await conn.execute("""
                INSERT INTO influm_worker.discovery_edges
                    (source_url,target_url,source_platform,target_platform,relation_type,depth)
                VALUES ($1,$2,'youtube',$3,'profile_link',1)
                ON CONFLICT DO NOTHING
                """,source,url,platform)
            row=await conn.fetchval("""
                INSERT INTO influm_worker.collection_jobs(platform,profile_key,source_url,provider,priority)
                VALUES ($1,$2,$3,'apify_metrics',60)
                ON CONFLICT DO NOTHING RETURNING id
                """,platform,handle,url)
            added+=int(row is not None)
    return added

async def main():
    raw_key = YOUTUBE_API_KEY or ""
    print(f"[INFLUM] youtube_key_starts_AIza={raw_key.startswith('AIza')} youtube_key_length={len(raw_key)}", flush=True)
    if not raw_key.startswith("AIza") or len(raw_key) != 39 or not re.fullmatch(r"AIza[A-Za-z0-9_-]{35}", raw_key):
        raise RuntimeError("YOUTUBE_API_KEY format invalid; check GitHub secret")
    validate_target()
    conn = await asyncpg.connect(DATABASE_URL, statement_cache_size=0, timeout=20, command_timeout=30)
    try:
        diagnostics = await conn.fetchrow("""
            SELECT current_user AS db_role, current_database() AS db_name,
                row_security_active('influm_worker.collection_jobs'::regclass) AS queue_rls_active,
                (SELECT count(*) FROM influm_worker.collection_jobs) AS visible_jobs,
                (SELECT count(*) FROM influm_worker.collection_jobs WHERE platform='youtube' AND provider='direct'
                    AND status IN ('pending','retry') AND next_run_at<=now()) AS due_jobs,
                has_table_privilege(current_user,'influm_worker.collection_jobs','UPDATE') AS can_update,
                has_table_privilege(current_user,'influm_worker.profiles_v31','INSERT') AS can_insert,
                has_table_privilege(current_user,'influm_worker.profiles_v31','UPDATE') AS can_upsert
            """)
        print("[INFLUM] target=" + EXPECTED_PROJECT + " " + json.dumps(dict(diagnostics)), flush=True)
        if not all(diagnostics[k] for k in ("can_update", "can_insert", "can_upsert")):
            raise RuntimeError("database worker write privileges missing")
        if diagnostics["queue_rls_active"] and diagnostics["visible_jobs"] == 0:
            raise RuntimeError("queue RLS active and no visible jobs; verify worker role policies")
        token = uuid.uuid4()
        jobs = await conn.fetch(CLAIM, BATCH_SIZE, token, ANALYTICS_APPROVED)
        print(f"[INFLUM] claimed={len(jobs)} batch_size={BATCH_SIZE}", flush=True)
        if not jobs:
            if diagnostics["visible_jobs"] == 0:
                raise RuntimeError("no visible jobs claimed; verify target and worker role")
            return
        stored = complete = failed = discovered = discovery_calls = 0
        auth_failed = False
        print(f"[INFLUM] analytics_approved={ANALYTICS_APPROVED}", flush=True)
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "INFLUM-Worker/3.1", "Accept-Language": "en-US,en;q=0.9"}) as client:
            for job in jobs:
                result = None
                status = None
                try:
                    handle = job["profile_key"]
                    if CHANNEL_ID.fullmatch(handle):
                        if job["source_url"] != "https://www.youtube.com/channel/" + handle:
                            raise CollectionError("invalid_channel_url")
                    elif HANDLE.fullmatch(handle):
                        verify_url(job["source_url"], handle)
                    else:
                        raise CollectionError("invalid_handle")
                    result = await official(client, handle)
                    status = 200
                    full = await finish(conn, job, token, result=result, http_status=status)
                    stored += 1
                    complete += int(full)
                    added_social = await enqueue_social_links(conn,result)
                    if added_social:
                        print(f"[INFLUM] job={job['id']} social_candidates_added={added_social}",flush=True)
                    if discovery_calls < DISCOVERY_LIMIT:
                        discovery_calls += 1
                        try:
                            discovered += await discover(conn, client, result["id"])
                        except (CollectionError, httpx.HTTPError, ValueError, KeyError) as exc:
                            if isinstance(exc, CollectionError) and exc.status in (401,403):
                                auth_failed = True
                            reason = str(exc) if isinstance(exc, CollectionError) else type(exc).__name__
                            print(f"[INFLUM] discovery_unavailable reason={reason}", flush=True)
                    print(f"[INFLUM] job={job['id']} source={result['source']} stored=true complete={full} followers={result['followers']} median={result['median']} engagement_present={result['engagement'] is not None}", flush=True)
                except (CollectionError, httpx.HTTPError, ValueError, KeyError) as exc:
                    code = str(exc) if isinstance(exc, CollectionError) else type(exc).__name__
                    await finish(conn, job, token, error=code, http_status=getattr(exc, "status", None))
                    failed += 1
                    if getattr(exc, "status", None) in (401,403):
                        auth_failed = True
                    print(f"[INFLUM] job={job['id']} retry={code}", flush=True)
        print(f"[INFLUM] claimed={len(jobs)} stored={stored} score_ready={complete} failed={failed} discovered={discovered}", flush=True)
        if auth_failed:
            raise RuntimeError("API authorization failure (401/403); inspect per-job results")
        if stored == 0:
            raise RuntimeError("collection batch stored zero profiles; inspect per-job results")
        print("[INFLUM] batch stored profiles; incomplete jobs remain retry; exit=0",flush=True)
    finally:
        await conn.close()

if __name__ == "__main__":
    asyncio.run(main())
