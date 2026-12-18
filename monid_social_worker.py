"""One sequential Instagram/TikTok worker; Meta remains the Instagram primary."""
import asyncio
import os
import re
import uuid
import asyncpg
import httpx
from influm_worker import DATABASE_URL, validate_target
from social_adapters import ProviderError, public_profile_link, instagram_business_discovery
from social_public_worker import CLAIM, save_free, retry
import meta_follower_worker as meta
from monid_adapters import (MonidClient, MonidError, FREE_TIKTOK, PAID_TIKTOK, PAID_INSTAGRAM)
from monid_budget import MonidBudget

# Only the established queue and Canonical ID upsert are used; no new tables/providers in DB.
RECENT = """SELECT EXISTS(SELECT 1 FROM influm_worker.profiles_v31
 WHERE platform=$1 AND lower(username)=$2 AND followers_count>0
 AND collected_at>now()-interval '24 hours')"""

def log(endpoint, name, status, reason):
    print(f"[MONID] platform={endpoint.platform} account={name} endpoint={endpoint.provider}:{endpoint.path} http={status} result={reason}", flush=True)

class Collector:
    def __init__(self, conn, client, key, run_id):
        self.conn, self.client = conn, client
        self.api = MonidClient(client, key)
        self.budget = MonidBudget(conn, run_id)
        self.unavailable = set()
        self.paid_halted = self.free_halted = self.free_quota = False
        self.attempted = {"free":0,"paid":0,"meta":0,"saved":0,"recent_skip":0}

    async def call(self, endpoint, name):
        paid = endpoint.micro_usd > 0
        if endpoint in self.unavailable or (self.paid_halted if paid else self.free_halted):
            return None
        try:
            await self.api.inspect(endpoint)
        except MonidError as e:
            self.unavailable.add(endpoint)
            log(endpoint,name,e.status,str(e))
            return None
        reservation = await self.budget.reserve(endpoint)
        if reservation is None:
            log(endpoint,name,None,"budget_or_attempt_cap")
            if paid: self.paid_halted = True
            else: self.free_halted = True
            # Stop paid calls cleanly when any shared budget cannot reserve this request.
            return None
        self.attempted["paid" if paid else "free"] += 1
        print(f"[MONID] reserved {reservation}",flush=True)
        try:
            p = await self.api.profile(endpoint,name)
            log(endpoint,name,200,f"followers={p.followers_count}")
            return p
        except MonidError as e:
            log(endpoint,name,e.status,str(e))
            if endpoint == FREE_TIKTOK and e.quota:
                self.free_quota = True
                self.free_halted = True
            elif e.status == 429:
                # Never switch paid on an upstream or ambiguous rate limit.
                if paid: self.paid_halted = True
                else: self.free_halted = True
                await self.budget.stop(paid)
            elif e.status in (401,403,402):
                self.paid_halted = True
                await self.budget.stop(True)
                if not paid: self.free_halted = True
            return None

    async def meta_config(self):
        key=os.getenv("META_ACCESS_TOKEN","").strip()
        ident=os.getenv("META_IG_BUSINESS_ID","").strip()
        version=os.getenv("META_GRAPH_VERSION","").strip()
        if not key or not re.fullmatch(r"v[0-9]{1,2}\.0",version):
            print("[META] credentials unavailable; fixed backup eligible",flush=True)
            return None
        linked=await meta.linked_ig_ids(self.client,key,version)
        if linked and ident not in {i for i,_ in linked}:
            ident=linked[0][0]
        if not re.fullmatch(r"[0-9]{1,30}",ident):
            print("[META] account unavailable; fixed backup eligible",flush=True)
            return None
        cooldown=await self.conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.free_run_state WHERE key='meta_cooldown' AND last_run_at>now()-interval '1 hour')")
        if cooldown:
            print("[META] cooldown; no Meta requests",flush=True)
            return None
        ok=await meta.meta_preflight(self.conn,self.client,key,ident,version)
        if ok is not True:
            print("[META] preflight unavailable; fixed backup eligible",flush=True)
            return None
        return key,ident,version

    async def instagram(self, name, config):
        if config:
            if not await meta.reserve(self.conn):
                # Official request limit is not a reason to try further Meta calls.
                config=None
            else:
                key,ident,version=config
                self.attempted["meta"]+=1
                try:
                    p=await instagram_business_discovery(self.client,name,ig_business_id=ident,access_token=key,graph_version=version)
                    if p.followers_count is not None and p.followers_count>0:
                        print(f"[META] account={name} followers={p.followers_count}",flush=True)
                        return p,config
                except ProviderError as e:
                    print(f"[META] account={name} http={e.status} result={e}",flush=True)
                    if e.status in (401,403,429) or "rate_limit" in str(e) or "auth" in str(e):
                        config=None
                        await self.conn.execute("INSERT INTO influm_worker.free_run_state(key,last_run_at) VALUES('meta_cooldown',now()) ON CONFLICT(key) DO UPDATE SET last_run_at=now()")
        return await self.call(PAID_INSTAGRAM,name),config

    async def batch(self, platform, limit, deadline, validation_paid=False, validation_free=False):
        token=uuid.uuid4()
        jobs=await self.conn.fetch(CLAIM,platform,limit,token)
        cfg=None
        try:
            if platform=="instagram" and jobs:
                cfg=await self.meta_config()
            for j in jobs:
                if asyncio.get_running_loop().time()>=deadline: break
                name=j["profile_key"].lower()
                if public_profile_link(j["source_url"])!=(platform,name,j["source_url"]):
                    await retry(self.conn,j,token,"invalid_profile_reference",missing=True);continue
                if await self.conn.fetchval(RECENT,platform,name):
                    self.attempted["recent_skip"]+=1
                    await retry(self.conn,j,token,"recent_success_24h",days=1/4)
                    continue
                if platform=="instagram":
                    p,cfg=await self.instagram(name,cfg)
                else:
                    # Only explicit operational free-quota errors enable the paid fallback.
                    # Exception: user-authorized, manually selected ONE-account paid validation.
                    endpoint=PAID_TIKTOK if (validation_paid or (self.free_quota and not validation_free)) else FREE_TIKTOK
                    p=await self.call(endpoint,name)
                    if p is None and endpoint==FREE_TIKTOK and self.free_quota and not validation_free:
                        p=await self.call(PAID_TIKTOK,name)
                    if self.free_halted and not self.free_quota and not validation_paid and p is None:
                        break
                if p and await save_free(self.conn,j,token,p):
                    self.attempted["saved"]+=1
                    print(f"[MONID] db_saved platform={platform} account={name} followers={p.followers_count}",flush=True)
                else:
                    await retry(self.conn,j,token,"social_metrics_unavailable",days=1/4)
                if platform=="instagram" and not cfg and (self.paid_halted or PAID_INSTAGRAM in self.unavailable):
                    break
                # Stop remaining targets cleanly when common paid run count reached.
                if self.attempted["paid"]>=50:
                    self.paid_halted=True
                    if (platform=="instagram" and not cfg) or (platform=="tiktok" and self.free_quota):break
        finally:
            await meta.release(self.conn,token)

async def main():
    key=os.getenv("MONID_API_KEY","").strip()
    print("[MONID] MONID_API_KEY="+str(bool(key)).lower(),flush=True)
    if not key:
        print("[MONID] disabled: missing key",flush=True)
        if os.getenv("MONID_VALIDATION")!="true":
            await meta.main()
        return
    validate_target()
    conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
    try:
        async with httpx.AsyncClient(timeout=20,follow_redirects=False) as client:
            c=Collector(conn,client,key,os.getenv("GITHUB_RUN_ID",""))
            deadline=asyncio.get_running_loop().time()+900
            validation=os.getenv("MONID_VALIDATION")=="true" and os.getenv("GITHUB_EVENT_NAME")=="workflow_dispatch"
            if validation:
                await c.batch("tiktok",2,deadline,validation_free=True)
                await c.batch("tiktok",1,deadline,validation_paid=True)
                await c.batch("instagram",2,deadline)
            else:
                await c.batch("tiktok",50,deadline)
                await c.batch("instagram",50,deadline)
            print("[MONID] summary "+str(c.attempted),flush=True)
    finally:
        await conn.close()

if __name__=="__main__":
    asyncio.run(main())
