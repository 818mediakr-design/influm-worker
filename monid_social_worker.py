"""Free-only TikTok REST collector; Instagram stays in the existing Meta worker."""
import asyncio
import os
import uuid
import asyncpg
import httpx
from influm_worker import DATABASE_URL, validate_target
from social_adapters import public_profile_link
from social_public_worker import CLAIM, save_free, retry
import meta_follower_worker as meta
from monid_adapters import MonidClient, MonidError, PROVIDER, ENDPOINT
from monid_budget import MonidBudget, RUN_FREE_CAP

RECENT = """SELECT EXISTS(SELECT 1 FROM influm_worker.profiles_v31
 WHERE platform=$1 AND lower(username)=$2 AND followers_count>0
 AND collected_at>now()-interval '24 hours')"""

def log(name,status,reason):
    print(f"[MONID] platform=tiktok account={name} endpoint={PROVIDER}:{ENDPOINT} http={status} result={reason}",flush=True)

def retry_days(attempts):
    """Back off missing metrics from 6 hours up to 2 days."""
    return min(2, 0.25 * 2 ** min(3, max(0, attempts - 1)))

class Collector:
    def __init__(self,conn,client,key,run_id):
        self.conn=conn
        self.api=MonidClient(client,key)
        self.budget=MonidBudget(conn,run_id)
        self.halted=False
        self.initial_balance=None
        self.last_balance=None
        self.attempted={"free":0,"saved":0,"recent_skip":0}

    async def check_balance(self):
        try:
            value=await self.api.balance()
        except MonidError as e:
            print(f"[MONID] wallet_check_failed http={e.status} result={e}",flush=True)
            self.halted=True
            await self.budget.stop()
            return False
        self.last_balance=value
        if self.initial_balance is None:
            self.initial_balance=value
            print(f"[MONID] wallet_before_usd={value}",flush=True)
        elif value!=self.initial_balance:
            print(f"[MONID] wallet_changed before_usd={self.initial_balance} after_usd={value}; stop",flush=True)
            self.halted=True
            await self.budget.stop()
            return False
        return True

    async def call(self,name):
        if self.halted or not await self.check_balance():
            return None
        reservation=await self.budget.reserve()
        if reservation is None:
            log(name,None,"free_attempt_cap")
            self.halted=True
            return None
        self.attempted["free"]+=1
        print(f"[MONID] reserved {reservation}",flush=True)
        self.failure=("social_metrics_unavailable",None)
        profile=None
        try:
            profile=await self.api.profile(name)
            log(name,200,f"followers={profile.followers_count}")
        except MonidError as e:
            self.failure=(str(e)[:80],e.status)
            log(name,e.status,str(e))
            if e.status in (401,402,403,429) or str(e).startswith("contract_"):
                self.halted=True
                await self.budget.stop()
        # Every attempt checks the wallet again, even if a provider error occurred.
        if not await self.check_balance():
            return None
        return profile

    async def batch(self,limit,deadline):
        if not await self.check_balance():
            return
        token=uuid.uuid4()
        jobs=await self.conn.fetch(CLAIM,"tiktok",limit,token)
        failures=0
        try:
            for j in jobs:
                if self.halted or asyncio.get_running_loop().time()>=deadline:break
                name=j["profile_key"].lower()
                if public_profile_link(j["source_url"])!=("tiktok",name,j["source_url"]):
                    await retry(self.conn,j,token,"invalid_profile_reference",missing=True);continue
                if await self.conn.fetchval(RECENT,"tiktok",name):
                    self.attempted["recent_skip"]+=1
                    await retry(self.conn,j,token,"recent_success_24h",days=1/4)
                    continue
                p=await self.call(name)
                if self.halted:break
                if p and await save_free(self.conn,j,token,p):
                    failures=0
                    self.attempted["saved"]+=1
                    print(f"[MONID] db_saved platform=tiktok account={name} followers={p.followers_count}",flush=True)
                else:
                    reason,status=self.failure
                    await retry(self.conn,j,token,reason,status,days=retry_days(j["attempts"]))
                    failures=failures+1 if (status in (500,502,503,504) or reason.startswith(("transport_", "parse_", "invalid_payload"))) else 0
                    if failures>=3:
                        print("[MONID] repeated provider or schema failure; end this batch",flush=True)
                        break
        finally:
            await meta.release(self.conn,token)
        if self.initial_balance is not None and self.last_balance is not None:
            print(f"[MONID] wallet_before_usd={self.initial_balance} wallet_after_usd={self.last_balance} wallet_delta_usd={self.last_balance-self.initial_balance}",flush=True)

async def main():
    validation=os.getenv("MONID_VALIDATION")=="true" and os.getenv("GITHUB_EVENT_NAME") in ("workflow_dispatch","push")
    key=os.getenv("MONID_API_KEY","").strip()
    print("[MONID] MONID_API_KEY="+str(bool(key)).lower(),flush=True)
    if key:
        validate_target()
        conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
        try:
            async with httpx.AsyncClient(timeout=20,follow_redirects=False) as client:
                c=Collector(conn,client,key,os.getenv("GITHUB_RUN_ID",""))
                # Wallet/inspect checks are read-only; only two profiles in validation.
                deadline=asyncio.get_running_loop().time()+600
                await c.batch(2 if validation else RUN_FREE_CAP,deadline)
                print("[MONID] summary "+str(c.attempted),flush=True)
        finally:
            await conn.close()
    else:
        print("[MONID] disabled: missing key",flush=True)
    if not validation:
        await meta.main()

if __name__=="__main__":
    asyncio.run(main())
