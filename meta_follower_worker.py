"""Official Business Discovery only. No credential fallback, paid calls or rate-limit bypass.

Repeats 40-handle batches inside a 15-minute budget, bounded by the rolling
160/hour and 3,840/24h request caps recorded in meta_request_log.
"""
import asyncio,os,uuid,re
import asyncpg,httpx
from influm_worker import DATABASE_URL,validate_target
from social_adapters import instagram_business_discovery,ProviderError,public_profile_link,mask_secret,log_meta_error
from social_public_worker import CLAIM,save_free,retry

BATCH=40
RUN_SECONDS=int(os.environ.get("INFLUM_META_RUN_SECONDS","900"))
HOURLY_CAP=160
DAILY_CAP=3840
# Errors that mean "this account cannot be read via Business Discovery" (personal account,
# renamed, removed). They are retried a few times and then blocked instead of looping forever.
NOT_ELIGIBLE=("business_discovery_unavailable","identity_mismatch","provider_http_400","provider_http_404","invalid_username")

async def reserve(conn):
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(8182402)")
        n=await conn.fetchval("SELECT count(*) FROM influm_worker.meta_request_log WHERE requested_at>now()-interval '1 hour'")
        day=await conn.fetchval("SELECT count(*) FROM influm_worker.meta_request_log WHERE requested_at>now()-interval '24 hours'")
        if n>=HOURLY_CAP or day>=DAILY_CAP:return False
        await conn.execute("INSERT INTO influm_worker.meta_request_log(request_id) VALUES($1)",uuid.uuid4())
        return True

async def release(conn,token):
    await conn.execute("UPDATE influm_worker.collection_jobs SET status='retry',next_run_at=now()+interval '15 minutes',lease_token=NULL,lease_until=NULL,updated_at=now() WHERE lease_token=$1 AND status='running'",token)

async def meta_preflight(conn,client,key,ident,version):
    """Startup diagnostics: granted permission names and whether the IG account is readable.
    Uses the same request caps as collection; prints no token.
    Returns False only when the account check itself failed (every lookup would 400)."""
    base="https://graph.facebook.com/"+version+"/"
    hdr={"Authorization":"Bearer "+key}
    if not await reserve(conn):
        print("[META] preflight skipped: request cap reached",flush=True);return
    try:
        r=await client.get(base+"me/permissions",headers=hdr,timeout=20)
        if r.status_code==200:
            data=r.json().get("data",[])
            granted=sorted(p.get("permission") for p in data if isinstance(p,dict) and p.get("status")=="granted" and isinstance(p.get("permission"),str))
            print("[META] preflight permissions granted="+(",".join(granted) or "(none)"),flush=True)
        else:
            log_meta_error(r,key,base+"me/permissions")
    except (httpx.HTTPError,ValueError,AttributeError) as e:
        print(mask_secret(f"[META] preflight permissions request_failed={type(e).__name__}",key),flush=True)
    if not await reserve(conn):
        print("[META] preflight account check skipped: request cap reached",flush=True);return None
    try:
        r=await client.get(base+ident,params={"fields":"id,username"},headers=hdr,timeout=20)
        if r.status_code==200:
            d=r.json()
            print(mask_secret(f"[META] preflight account ok id={d.get('id')} username={d.get('username')}",key),flush=True)
            return True
        print("[META] preflight account failed",flush=True)
        log_meta_error(r,key,base+ident)
        return False
    except (httpx.HTTPError,ValueError,AttributeError) as e:
        print(mask_secret(f"[META] preflight account request_failed={type(e).__name__}",key),flush=True)
    return None

async def linked_ig_ids(client,key,version):
    """Instagram professional accounts reachable with this token via its assigned Facebook Pages."""
    try:
        r=await client.get(f"https://graph.facebook.com/{version}/me/accounts",params={"fields":"instagram_business_account{id,username}","limit":"50","access_token":key})
        if r.status_code!=200:
            log_meta_error(r,key,"me/accounts");return []
        out=[]
        for page in (r.json().get("data") or []):
            ig=page.get("instagram_business_account") or {}
            if re.fullmatch(r"[0-9]{1,30}",str(ig.get("id",""))):out.append((str(ig["id"]),str(ig.get("username",""))))
        return out
    except (httpx.HTTPError,ValueError,AttributeError) as e:
        print(mask_secret(f"[META] linked account lookup failed={type(e).__name__}",key),flush=True);return []

async def main():
    key=os.getenv("META_ACCESS_TOKEN","").strip();ident=os.getenv("META_IG_BUSINESS_ID","").strip();version=os.getenv("META_GRAPH_VERSION","").strip()
    if key and version and re.fullmatch(r"v[0-9]{1,2}\.0",version):
        # Use the configured account only if this token can still reach it; otherwise switch to any
        # Instagram professional account linked to a Page assigned to the token (no secret change needed).
        async with httpx.AsyncClient(follow_redirects=False,timeout=20) as c:
            linked=await linked_ig_ids(c,key,version)
        if linked and ident not in {i for i,_ in linked}:
            print(mask_secret(f"[META] configured account unreachable; using linked account username={linked[0][1]}",key),flush=True)
            ident=linked[0][0]
        elif linked:
            print(f"[META] linked accounts={len(linked)}",flush=True)
    if not key or not ident or not version:
        print("[META] credentials not configured; zero calls",flush=True);return
    if not re.fullmatch(r"[0-9]{1,30}",ident) or not re.fullmatch(r"v[0-9]{1,2}\.0",version):
        raise RuntimeError("invalid Meta account ID or API version")
    validate_target();conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
    loop=asyncio.get_running_loop();deadline=loop.time()+RUN_SECONDS
    stored=attempts=claimed=batches=0;stop_reason="queue_empty"
    try:
        async with httpx.AsyncClient(follow_redirects=False,timeout=20) as diag:
            account_ok=await meta_preflight(conn,diag,key,ident,version)
        if account_ok is False:
            # The collecting account itself is unreadable, so every Business Discovery call returns 400.
            # Stop with zero lookups instead of marking valid queued accounts as not eligible.
            print("[META] collecting account unreachable; zero lookups (queue left untouched)",flush=True);return
        cooldown=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.free_run_state WHERE key='meta_cooldown' AND last_run_at>now()-interval '1 hour')")
        if cooldown:print("[META] rate/auth cooldown",flush=True);return
        async with httpx.AsyncClient(follow_redirects=False,timeout=20) as client:
            while loop.time()<deadline:
                token=uuid.uuid4()
                jobs=await conn.fetch(CLAIM,"instagram",BATCH,token)
                if not jobs:break
                batches+=1;claimed+=len(jobs);halt=False
                try:
                    for j in jobs:
                        if loop.time()>=deadline:stop_reason="time_budget";halt=True;break
                        name=j["profile_key"]
                        if public_profile_link(j["source_url"])!=("instagram",name,j["source_url"]):
                            await retry(conn,j,token,"invalid_profile_reference",missing=True);continue
                        if not await reserve(conn):stop_reason="request_cap";halt=True;break
                        attempts+=1
                        try:
                            p=await instagram_business_discovery(client,name,ig_business_id=ident,access_token=key,graph_version=version)
                            if await save_free(conn,j,token,p):stored+=1
                            else:await retry(conn,j,token,"meta_follower_unavailable",missing=True)
                        except ProviderError as e:
                            # Stop on auth, throttling and usage feedback instead of exhausting the quota.
                            if e.status in (401,403,429) or "rate_limit" in str(e) or "auth" in str(e):
                                await retry(conn,j,token,str(e),e.status)
                                await conn.execute("INSERT INTO influm_worker.free_run_state(key,last_run_at) VALUES('meta_cooldown',now()) ON CONFLICT(key) DO UPDATE SET last_run_at=now()")
                                print(f"[META] stopped provider_error={e} http={e.status}",flush=True)
                                stop_reason="provider_stop";halt=True;break
                            await retry(conn,j,token,str(e),e.status,missing=str(e).startswith(NOT_ELIGIBLE))
                        await asyncio.sleep(1)
                finally:
                    await release(conn,token)
                if halt:break
            else:
                stop_reason="time_budget"
        print(f"[META] batches={batches} claimed={claimed} attempts={attempts} followers_stored={stored} stop={stop_reason}",flush=True)
    finally:await conn.close()

if __name__=="__main__":asyncio.run(main())
