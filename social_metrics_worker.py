"""Scheduled public metrics collection via Apify; no key means no paid calls."""
import asyncio
import hashlib
import os
import uuid
import httpx
import asyncpg
from influm_worker import DATABASE_URL, validate_target
from social_adapters import apify_instagram, apify_tiktok, public_profile_link, ProviderError

BATCH=10
CLAIM="""
WITH due AS (
 SELECT id FROM influm_worker.collection_jobs
 WHERE platform=$1 AND provider='apify_metrics'
 AND ((status IN ('pending','retry','completed') AND next_run_at<=now())
 OR (status='running' AND lease_until<now()))
 AND (status<>'completed' OR NOT EXISTS (SELECT 1 FROM influm_worker.collection_jobs other
    WHERE other.platform=collection_jobs.platform AND other.profile_key=collection_jobs.profile_key
      AND other.id<>collection_jobs.id AND other.status IN ('pending','retry','running','processing')))
 ORDER BY (last_error='partial_metrics') DESC NULLS LAST,(status='pending') DESC,priority DESC,next_run_at,id
 LIMIT $2 FOR UPDATE SKIP LOCKED
)
UPDATE influm_worker.collection_jobs j SET status='running',attempts=attempts+1,
 lease_token=$3,lease_until=now()+interval '30 minutes',updated_at=now()
FROM due WHERE j.id=due.id RETURNING j.*
"""

async def settle(conn,job,token,profile=None,error=None,status=None):
    async with conn.transaction():
        owned=await conn.fetchval("SELECT id FROM influm_worker.collection_jobs WHERE id=$1 AND lease_token=$2 AND status='running' FOR UPDATE",job["id"],token)
        if not owned:
            raise RuntimeError("lease_lost")
        if profile is not None:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))",profile.platform+":"+profile.platform_user_id)
            other=await conn.fetchrow("SELECT username FROM influm_worker.profiles_v31 WHERE platform=$1 AND platform_user_id=$2 AND lower(username)<>$3 LIMIT 1",profile.platform,profile.platform_user_id,profile.username)
            current=await conn.fetchrow("SELECT canonical_id,platform_user_id,username FROM influm_worker.profiles_v31 WHERE platform=$1 AND lower(username)=$2 LIMIT 1",profile.platform,profile.username)
            if other or (current and current["platform_user_id"] not in (None,profile.platform_user_id)):
                profile=None
                error="identity_conflict_review"
            else:
                canonical=current["canonical_id"] if current else "inf_"+hashlib.sha256((profile.platform+":"+profile.platform_user_id).encode()).hexdigest()[:20]
                username=current["username"] if current else profile.username
                await conn.execute("""
                  INSERT INTO influm_worker.profiles_v31
                   (canonical_id,platform,platform_user_id,username,display_name,profile_url,followers_count,median_view_count,engagement_rate,fake_penalty,momentum_30d,collected_at)
                  VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,NULL,NULL,now())
                  ON CONFLICT(platform,username) DO UPDATE SET
                    platform_user_id=EXCLUDED.platform_user_id,display_name=EXCLUDED.display_name,
                    profile_url=EXCLUDED.profile_url,followers_count=EXCLUDED.followers_count,
                    median_view_count=EXCLUDED.median_view_count,engagement_rate=EXCLUDED.engagement_rate,collected_at=now()
                """,canonical,profile.platform,profile.platform_user_id,username,profile.display_name,profile.profile_url,profile.followers_count,profile.median_view_count,profile.engagement_rate)
                await conn.execute("""
                  INSERT INTO influm_worker.social_metric_observations
                   (platform,platform_user_id,username,followers_count,median_view_count,engagement_rate,provider)
                  VALUES ($1,$2,$3,$4,$5,$6,'apify_metrics')
                """,profile.platform,profile.platform_user_id,profile.username,profile.followers_count,profile.median_view_count,profile.engagement_rate)
        full=profile is not None and profile.median_view_count is not None and profile.engagement_rate is not None
        state="completed" if full else "retry"
        if profile:
            error=None if full else "partial_metrics"
            status=200
        await conn.execute("""
         UPDATE influm_worker.collection_jobs SET status=$3,last_error=$4,last_http_status=$5,
          lease_token=NULL,lease_until=NULL,updated_at=now(),
          next_run_at=now()+CASE WHEN $3='completed' THEN interval '7 days' ELSE interval '1 day' END
         WHERE id=$1 AND lease_token=$2
        """,job["id"],token,state,error,status)
        return profile is not None, full

async def process(conn,client,key,platform):
    token=uuid.uuid4()
    jobs=await conn.fetch(CLAIM,platform,1 if platform=="instagram" else BATCH,token)
    if not jobs:
        return True
    valid=[]
    for job in jobs:
        if public_profile_link(job["source_url"])!=(platform,job["profile_key"],job["source_url"]):
            await settle(conn,job,token,error="invalid_profile_reference")
        else:
            valid.append(job)
    if not valid:
        return True
    names=[j["profile_key"] for j in valid]
    try:
        profiles=await (apify_instagram if platform=="instagram" else apify_tiktok)(client,key,names)
    except ProviderError as exc:
        for job in valid:
            await settle(conn,job,token,error=str(exc),status=exc.status)
        print(f"[METRICS] platform={platform} provider_error={exc}",flush=True)
        if exc.status in (401,403):
            raise
        return False
    stored=full=0
    for job in valid:
        profile=profiles.get(job["profile_key"])
        ok,complete=await settle(conn,job,token,profile=profile,error=None if profile else "provider_no_verified_follower_count")
        stored+=int(ok);full+=int(complete)
    print(f"[METRICS] platform={platform} claimed={len(jobs)} stored={stored} full_metrics={full}",flush=True)
    return stored>0

async def main():
    key=os.environ.get("APIFY_API_TOKEN","").strip()
    if not key:
        print("[METRICS] APIFY_API_TOKEN missing; no requests and no rows written",flush=True)
        return
    # Read-only auth preflight; never print credentials or response bodies.
    import re
    print(f"[METRICS] token_prefix_valid={key.startswith('apify_api_')} token_length={len(key)}",flush=True)
    async with httpx.AsyncClient(follow_redirects=False,timeout=20) as auth_client:
        try:
            response=await auth_client.get("https://api.apify.com/v2/users/me",headers={"Authorization":"Bearer "+key})
        except httpx.HTTPError as exc:
            raise RuntimeError("apify_auth_"+type(exc).__name__) from None
        reason="unknown"
        if response.status_code!=200:
            try:
                value=response.json().get("error",{}).get("type")
                if isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}",value):
                    reason=value
            except (ValueError,TypeError,AttributeError):
                pass
        print(f"[METRICS] auth_http={response.status_code} auth_reason={reason if response.status_code!=200 else 'ok'}",flush=True)
        if response.status_code in (401,403):
            raise RuntimeError("Apify token rejected; no paid calls")
        if response.status_code != 200:
            raise RuntimeError("Apify auth preflight unavailable; no paid calls")
    validate_target()
    conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
    try:
        # Small paid-pilot budget: at most four batches/day, three actor calls per batch.
        # Each actor is requested with a USD 0.25 charge cap.
        budget=await conn.fetchval("""
          INSERT INTO influm_worker.social_metric_budget(day,batches)
           VALUES ((now() AT TIME ZONE 'UTC')::date,1)
          ON CONFLICT(day) DO UPDATE SET batches=influm_worker.social_metric_budget.batches+1
           WHERE influm_worker.social_metric_budget.batches<4 RETURNING batches
        """)
        if not budget:
            print("[METRICS] daily pilot batch limit reached",flush=True)
            return
        async with httpx.AsyncClient(follow_redirects=False) as client:
            outcomes=[]
            for platform in ("instagram","tiktok"):
                outcomes.append(await process(conn,client,key,platform))
            if not all(outcomes):
                raise RuntimeError("provider collection incomplete; see safe logs")
    finally:
        await conn.close()

if __name__=="__main__":
    asyncio.run(main())
