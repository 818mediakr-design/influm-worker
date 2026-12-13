"""Official Business Discovery only. No credential fallback, paid calls or rate-limit bypass."""
import asyncio,os,uuid,re
import asyncpg,httpx
from influm_worker import DATABASE_URL,validate_target
from social_adapters import instagram_business_discovery,ProviderError,public_profile_link
from social_public_worker import CLAIM,save_free,retry
async def reserve(conn):
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(8182402)")
        n=await conn.fetchval("SELECT count(*) FROM influm_worker.meta_request_log WHERE requested_at>now()-interval '1 hour'")
        day=await conn.fetchval("SELECT count(*) FROM influm_worker.meta_request_log WHERE requested_at>now()-interval '24 hours'")
        if n>=160 or day>=3840:return False
        await conn.execute("INSERT INTO influm_worker.meta_request_log(request_id) VALUES($1)",uuid.uuid4())
        return True
async def main():
    key=os.getenv("META_ACCESS_TOKEN","").strip();ident=os.getenv("META_IG_BUSINESS_ID","").strip();version=os.getenv("META_GRAPH_VERSION","").strip()
    if not key or not ident or not version:
        print("[META] credentials not configured; zero calls",flush=True);return
    if not re.fullmatch(r"[0-9]{1,30}",ident) or not re.fullmatch(r"v[0-9]{1,2}\.0",version):
        raise RuntimeError("invalid Meta account ID or API version")
    validate_target();conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
    token=uuid.uuid4();stored=attempts=0
    try:
        cooldown=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.free_run_state WHERE key='meta_cooldown' AND last_run_at>now()-interval '1 hour')")
        if cooldown:print("[META] rate/auth cooldown",flush=True);return
        jobs=await conn.fetch(CLAIM,"instagram",40,token)
        async with httpx.AsyncClient(follow_redirects=False,timeout=20) as client:
            for j in jobs:
                name=j["profile_key"]
                if public_profile_link(j["source_url"])!=("instagram",name,j["source_url"]):
                    await retry(conn,j,token,"invalid_profile_reference");continue
                if not await reserve(conn):break
                attempts+=1
                try:
                    p=await instagram_business_discovery(client,name,ig_business_id=ident,access_token=key,graph_version=version)
                    if await save_free(conn,j,token,p):stored+=1
                    else:await retry(conn,j,token,"meta_follower_unavailable")
                except ProviderError as e:
                    await retry(conn,j,token,str(e),e.status)
                    # Stop on auth, throttling and ambiguous provider errors instead of exhausting the quota.
                    if e.status in (401,403,429) or "rate_limit" in str(e) or "auth" in str(e):
                        await conn.execute("INSERT INTO influm_worker.free_run_state(key,last_run_at) VALUES('meta_cooldown',now()) ON CONFLICT(key) DO UPDATE SET last_run_at=now()")
                        print(f"[META] stopped provider_error={e} http={e.status}",flush=True);break
                await asyncio.sleep(1)
        await conn.execute("UPDATE influm_worker.collection_jobs SET status='retry',next_run_at=now()+interval '15 minutes',lease_token=NULL,lease_until=NULL,updated_at=now() WHERE lease_token=$1 AND status='running'",token)
        print(f"[META] claimed={len(jobs)} attempts={attempts} followers_stored={stored}",flush=True)
    finally:await conn.close()
if __name__=="__main__":asyncio.run(main())
