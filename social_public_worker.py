"""Public-source social collection: verified Wikidata claims, no login bypass."""
import asyncio
import hashlib
import os
import uuid
from datetime import datetime, timezone, timedelta
import asyncpg
import httpx
from influm_worker import validate_target, DATABASE_URL
from social_adapters import (ProviderError, public_profile_link, wikidata_lookup,
    parse_wikidata, wikidata_discover, binding)

from free_profile_sources import FreeSources

BATCH = 30
CHUNK = 15            # smaller VALUES lists keep WDQS well under its timeout
DISCOVERY_PAGE = 300  # faster queue fill; cursor still prevents rediscovery
FRESH_DAYS = 365      # follower observations up to one year old are used; observed date is stored
PLATFORMS = ("instagram", "tiktok")
WD_COOLDOWN_HOURS = 6  # rest after a Wikidata 429; recorded once in free_run_state, not per job
CLAIM = """
WITH due AS (
 SELECT id FROM influm_worker.collection_jobs
 WHERE platform=$1 AND provider='wikidata_public'
 AND ((status IN ('pending','retry','completed') AND next_run_at<=now())
 OR (status='running' AND lease_until<now()))
 AND NOT EXISTS (SELECT 1 FROM influm_worker.profiles_v31 p
      WHERE p.platform=collection_jobs.platform AND lower(p.username)=collection_jobs.profile_key
        AND p.followers_count>0 AND p.collected_at>now()-interval '24 hours')
 AND (status<>'completed' OR NOT EXISTS (SELECT 1 FROM influm_worker.collection_jobs other WHERE other.platform=collection_jobs.platform AND other.profile_key=collection_jobs.profile_key AND other.id<>collection_jobs.id AND other.status IN ('pending','retry','running','processing')))
 ORDER BY (status='pending') DESC,priority DESC,next_run_at,id
 LIMIT $2 FOR UPDATE SKIP LOCKED
)
UPDATE influm_worker.collection_jobs j
SET status='running', attempts=attempts+1, lease_token=$3,
lease_until=now()+interval '25 minutes',updated_at=now()
FROM due WHERE j.id=due.id RETURNING j.*
"""

def url_for(platform,handle):
    return "https://www.instagram.com/"+handle+"/" if platform=="instagram" else "https://www.tiktok.com/@"+handle

async def retry(conn,job,token,reason,status=None,days=1,missing=False):
    await conn.execute("""
       UPDATE influm_worker.collection_jobs
       SET status=CASE WHEN $6 AND attempts>=3 THEN 'blocked' ELSE 'retry' END,
       last_error=$3,last_http_status=$4,lease_token=NULL,lease_until=NULL,
       next_run_at=now()+$5*interval '1 day',updated_at=now()
       WHERE id=$1 AND lease_token=$2 AND status='running'
    """,job["id"],token,reason,status,days,missing)

async def save(conn,job,token,entry):
    platform=job["platform"]
    name=job["profile_key"].lower()
    url=url_for(platform,name)
    if public_profile_link(url)!=(platform,name,url):
        await retry(conn,job,token,"invalid_profile_reference",missing=True)
        return False,False
    # Multiple entity claims can refer to the same handle. Never merge the entities.
    all_metrics=set()
    async with conn.transaction():
        owned=await conn.fetchval("SELECT id FROM influm_worker.collection_jobs WHERE id=$1 AND lease_token=$2 AND status='running' FOR UPDATE",job["id"],token)
        if owned is None:
            raise RuntimeError("lease lost")
        for stmt,v in entry["statements"].items():
            pair=next(iter(v["metrics"])) if len(v["metrics"])==1 and len(entry["items"])==1 else (None,None)
            if pair[0] is not None:
                all_metrics.add(pair)
            await conn.execute("""
             INSERT INTO influm_worker.social_source_observations
             (platform,username,source_item,statement_id,followers_count,followers_observed_at,collected_at)
             VALUES ($1,$2,$3,$4,$5,$6,now())
             ON CONFLICT(platform,username,statement_id) DO UPDATE SET
                followers_count=EXCLUDED.followers_count,followers_observed_at=EXCLUDED.followers_observed_at,collected_at=now()
            """,platform,name,v["qid"],stmt,pair[0],pair[1])
        recent=[x for x in all_metrics if x[1]>=datetime.now(timezone.utc)-timedelta(days=FRESH_DAYS)]
        latest=max((x[1] for x in recent),default=None)
        latest_counts={x[0] for x in recent if x[1]==latest}
        count=next(iter(latest_counts)) if len(latest_counts)==1 else None
        canonical="inf_"+hashlib.sha256((platform+":"+name).encode()).hexdigest()[:20]
        existing=await conn.fetchrow("SELECT username,platform_user_id FROM influm_worker.profiles_v31 WHERE platform=$1 AND lower(username)=$2 ORDER BY collected_at DESC LIMIT 1",platform,name)
        if existing is None:
            await conn.execute("""
                INSERT INTO influm_worker.profiles_v31
                 (canonical_id,platform,platform_user_id,username,profile_url,followers_count,median_view_count,
                  engagement_rate,fake_penalty,momentum_30d,collected_at)
                VALUES ($1,$2,NULL,$3,$4,$5,NULL,NULL,NULL,NULL,now())
                ON CONFLICT(platform,username) DO NOTHING
            """,canonical,platform,name,url,count)
        elif existing["platform_user_id"] is None and existing["username"]==name:
            # Only refresh public-source-only identities; never erase official observations.
            await conn.execute("""
                UPDATE influm_worker.profiles_v31 SET followers_count=COALESCE($3,followers_count),collected_at=now()
                WHERE platform=$1 AND username=$2 AND platform_user_id IS NULL
                  AND median_view_count IS NULL AND engagement_rate IS NULL
            """,platform,name,count)
        await conn.execute("""
            UPDATE influm_worker.collection_jobs
            SET status=CASE WHEN $3::text IS NULL THEN 'completed' ELSE 'retry' END,last_error=$3,last_http_status=200,lease_token=NULL,lease_until=NULL,
            next_run_at=now()+interval '7 days',updated_at=now()
            WHERE id=$1 AND lease_token=$2
        """,job["id"],token,None if count is not None and count>0 else "public_identity_only_metrics_unavailable")
    return True,count is not None and count>0

async def wd_cooldown_active(conn):
    return await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.free_run_state WHERE key='wikidata_cooldown' AND last_run_at>now()-make_interval(hours=>$1))",WD_COOLDOWN_HOURS)

async def start_wd_cooldown(conn):
    await conn.execute("INSERT INTO influm_worker.free_run_state(key,last_run_at) VALUES('wikidata_cooldown',now()) ON CONFLICT(key) DO UPDATE SET last_run_at=now()")

async def discover(conn,client,platform):
    offset=await conn.fetchval("SELECT next_offset FROM influm_worker.social_discovery_cursor WHERE platform=$1",platform) or 0
    rows=await wikidata_discover(client,platform,offset,DISCOVERY_PAGE)
    added=0
    async with conn.transaction():
        for row in rows:
            h=binding(row,"handle")
            if not isinstance(h,str):
                continue
            # Exact case is preserved for WDQS matching in the next verification.
            # Canonical queue keys are lowercase; skip case variants rather than guess.
            if h!=h.lower():
                if platform!="instagram":
                    continue
                h=h.lower()
            url=url_for(platform,h)
            if public_profile_link(url)!=(platform,h,url):
                continue
            item=await conn.fetchval("""
                INSERT INTO influm_worker.collection_jobs(platform,profile_key,source_url,provider,priority)
                VALUES ($1,$2,$3,'wikidata_public',30)
                ON CONFLICT DO NOTHING RETURNING id
            """,platform,h,url)
            added+=int(item is not None)
        await conn.execute("""
            INSERT INTO influm_worker.social_discovery_cursor(platform,next_offset,updated_at)
            VALUES ($1,$2,now()) ON CONFLICT(platform) DO UPDATE SET next_offset=EXCLUDED.next_offset,updated_at=now()
        """,platform,offset+len(rows) if len(rows)==DISCOVERY_PAGE else 0)
    print(f"[SOCIAL] platform={platform} discovery_rows={len(rows)} added={added}",flush=True)

async def save_free(conn,job,token,p):
    if p.followers_count is None or p.followers_count<=0:
        return False
    async with conn.transaction():
        owned=await conn.fetchval("SELECT id FROM influm_worker.collection_jobs WHERE id=$1 AND lease_token=$2 AND status='running' FOR UPDATE",job["id"],token)
        if not owned: raise RuntimeError("lease lost")
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))",p.platform+":"+p.username)
        existing=await conn.fetchrow("SELECT canonical_id,username,platform_user_id FROM influm_worker.profiles_v31 WHERE platform=$1 AND lower(username)=$2 LIMIT 1",p.platform,p.username)
        if p.platform_user_id:
            other=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.profiles_v31 WHERE platform=$1 AND platform_user_id=$2 AND lower(username)<>$3)",p.platform,p.platform_user_id,p.username)
            if other or (existing and existing["platform_user_id"] not in (None,p.platform_user_id)): return False
        if existing:
            await conn.execute("UPDATE influm_worker.profiles_v31 SET followers_count=$3,platform_user_id=COALESCE(platform_user_id,$4),collected_at=now() WHERE platform=$1 AND username=$2",p.platform,existing["username"],p.followers_count,p.platform_user_id)
        else:
            canonical="inf_"+hashlib.sha256((p.platform+":"+(p.platform_user_id or p.username)).encode()).hexdigest()[:20]
            await conn.execute("INSERT INTO influm_worker.profiles_v31(canonical_id,platform,platform_user_id,username,display_name,profile_url,followers_count,collected_at) VALUES($1,$2,$3,$4,$5,$6,$7,now()) ON CONFLICT(platform,username) DO NOTHING",canonical,p.platform,p.platform_user_id,p.username,p.display_name,p.profile_url,p.followers_count)
        await conn.execute("UPDATE influm_worker.collection_jobs SET status='completed',last_error=NULL,last_http_status=200,lease_token=NULL,lease_until=NULL,next_run_at=now()+interval '7 days',updated_at=now() WHERE id=$1 AND lease_token=$2",job["id"],token)
    return True

async def collect_platform(conn,client,platform,sources,wd_allowed=True):
    token=uuid.uuid4()
    jobs=await conn.fetch(CLAIM,platform,BATCH,token)
    print(f"[SOCIAL] platform={platform} claimed={len(jobs)}",flush=True)
    verified=metrics=missing=0
    for i in range(0,len(jobs),CHUNK):
        chunk=jobs[i:i+CHUNK]
        handles=[j["profile_key"] for j in chunk]
        observations={}; wd_error=None
        if wd_allowed:
            try:
                rows=await wikidata_lookup(client,platform,handles)
                observations=parse_wikidata(platform,rows)
            except ProviderError as exc:
                wd_error=exc
                if exc.status==429:
                    wd_allowed=False
                    await start_wd_cooldown(conn)
                print(f"[SOCIAL] platform={platform} source_error={exc}",flush=True)
        for j in chunk:
            name=j["profile_key"].lower(); entry=observations.get(name)
            # Prefer fresh verified Wikidata count; otherwise try the free profile source.
            recent=bool(entry and any(stamp>=datetime.now(timezone.utc)-timedelta(days=FRESH_DAYS) and n>0 for v in entry["statements"].values() for n,stamp in v["metrics"]))
            # TikTok: Wikidata-confirmed listing only (public profile pages are robots-blocked).
            if not recent and platform!="tiktok":
                profile=await sources.profile(client,platform,name,j["source_url"])
                if profile and await save_free(conn,j,token,profile):
                    verified+=1;metrics+=1;continue
            if entry:
                ok,has_count=await save(conn,j,token,entry)
                verified+=int(ok);metrics+=int(has_count)
            else:
                missing+=1
                if not wd_allowed:
                    # Rate limited: put the job back after the rest period; not this account's fault.
                    await retry(conn,j,token,"wikidata_http_429",429,days=WD_COOLDOWN_HOURS/24)
                else:
                    await retry(conn,j,token,str(wd_error) if wd_error else "free_follower_count_unavailable",wd_error.status if wd_error else None,days=1)
        if not wd_allowed and platform=="tiktok":
            # TikTok has no other free source; return the rest of the claim untouched and stop.
            for j in jobs[i+CHUNK:]:
                await retry(conn,j,token,"wikidata_http_429",429,days=WD_COOLDOWN_HOURS/24)
            break
        await asyncio.sleep(5)
    print(f"[SOCIAL] platform={platform} verified={verified} fresh_follower_counts={metrics} unresolved={missing}",flush=True)
    total=await conn.fetchval("SELECT count(DISTINCT username) FROM influm_worker.social_source_observations WHERE platform=$1",platform)
    # Once 100 verified identities are present, replenish the queue from Wikidata.
    pending=await conn.fetchval("SELECT count(*) FROM influm_worker.collection_jobs WHERE platform=$1 AND provider='wikidata_public' AND status='pending'",platform)
    if wd_allowed and pending<10000:
        try:
            await discover(conn,client,platform)
        except ProviderError as exc:
            print(f"[SOCIAL] platform={platform} discovery_error={exc}",flush=True)
            if exc.status==429: await start_wd_cooldown(conn)
    return True

async def main():
    validate_target()
    conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
    try:
        if await wd_cooldown_active(conn):
            print(f"[SOCIAL] wikidata_cooldown active ({WD_COOLDOWN_HOURS}h after last 429)",flush=True)
        async with httpx.AsyncClient(timeout=50,follow_redirects=False) as client:
            sources=FreeSources()
            for platform in PLATFORMS:
                if os.getenv("MONID_API_KEY","").strip() or (platform=="instagram" and all(os.getenv(k) for k in ("META_ACCESS_TOKEN","META_IG_BUSINESS_ID","META_GRAPH_VERSION"))):
                    print(f"[SOCIAL] {platform} assigned to profile worker; replenishing candidates only",flush=True)
                    blocked=await wd_cooldown_active(conn)
                    pending=await conn.fetchval("SELECT count(*) FROM influm_worker.collection_jobs WHERE platform=$1 AND provider='wikidata_public' AND status='pending'",platform)
                    if not blocked and pending<5000:
                        try: await discover(conn,client,platform)
                        except ProviderError as exc:
                            print(f"[SOCIAL] platform={platform} discovery_error={exc}",flush=True)
                            if exc.status==429: await start_wd_cooldown(conn)
                    continue
                # Recheck shared cooldown after each platform; free official/profile paths still run.
                blocked=await wd_cooldown_active(conn)
                if blocked and platform=="tiktok":
                    # Claiming while resting only pushed every job (and the old cooldown) one more day.
                    print("[SOCIAL] platform=tiktok skipped: wikidata cooldown",flush=True)
                    continue
                await collect_platform(conn,client,platform,sources,wd_allowed=not blocked)
    finally:
        await conn.close()

if __name__=="__main__":
    asyncio.run(main())
