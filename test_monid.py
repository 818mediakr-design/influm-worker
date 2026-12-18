import unittest
from datetime import datetime
from contextlib import asynccontextmanager
from monid_adapters import *
from monid_budget import *

class BudgetDB:
    def __init__(self):
        self.values={}
        self.now=datetime(2026,12,18,4)
    @asynccontextmanager
    async def transaction(self):
        yield
    async def fetchval(self, query):return self.now
    async def fetch(self,query,keys):
        return [{"key":k,"cursor":self.values[k]} for k in keys if k in self.values]
    async def execute(self,query,*args):
        if "INSERT" in query:
            k=args[0]
            self.values[k]=self.values.get(k,0)+args[1] if len(args)==2 else 1

class BudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_combined_calls_failures_and_rerun(self):
        db=BudgetDB()
        a=MonidBudget(db,"100")
        for i in range(25):
            self.assertIsNotNone(await a.reserve(PAID_INSTAGRAM))
            self.assertIsNotNone(await a.reserve(PAID_TIKTOK))
        # No success callback: all attempts count, including failures.
        self.assertIsNone(await MonidBudget(db,"100").reserve(PAID_TIKTOK))
        self.assertEqual(db.values["monid:paid:run:100"],50)
        self.assertEqual(db.values["monid:usd:day:20261218"],28750)
    async def test_day_month(self):
        db=BudgetDB();a=MonidBudget(db,"100")
        db.values["monid:usd:day:20261218"]=99900
        self.assertIsNone(await a.reserve(PAID_TIKTOK))
        db.values["monid:usd:day:20261218"]=0
        db.values["monid:usd:month:202612"]=2999850
        self.assertIsNotNone(await a.reserve(PAID_TIKTOK))
        self.assertIsNone(await a.reserve(PAID_INSTAGRAM))
        db.now=datetime(2027,1,1,0)
        self.assertIsNotNone(await MonidBudget(db,"101").reserve(PAID_INSTAGRAM))
    async def test_free_caps(self):
        db=BudgetDB()
        for n,h in enumerate((0,6,12,18)):
            db.now=datetime(2026,12,18,h)
            a=MonidBudget(db,str(n))
            for _ in range(50):
                self.assertIsNotNone(await a.reserve(FREE_TIKTOK))
            self.assertIsNone(await a.reserve(FREE_TIKTOK))
            self.assertIsNone(await MonidBudget(db,str(n+10)).reserve(FREE_TIKTOK))
        db.now=datetime(2026,12,18,23)
        self.assertIsNone(await MonidBudget(db,"99").reserve(FREE_TIKTOK))
    async def test_persisted_stop(self):
        db=BudgetDB();a=MonidBudget(db,"1")
        await a.stop(True)
        self.assertIsNone(await MonidBudget(db,"1").reserve(PAID_INSTAGRAM))
        self.assertIsNotNone(await a.reserve(FREE_TIKTOK))

class AdapterTests(unittest.TestCase):
    def test_contract_pricing_fail_closed(self):
        d={"provider":"tikhub","endpoint":PAID_INSTAGRAM.path,"price":{"type":"PER_CALL","amount":0.001,"currency":"USD"},"inputSchema":{"properties":{"username":{"type":"string"}},"required":["username"]}}
        self.assertEqual(contract_input(PAID_INSTAGRAM,d),"username")
        d["price"]["amount"]=0.0011
        with self.assertRaises(MonidError):contract_input(PAID_INSTAGRAM,d)
    def test_quota(self):
        self.assertFalse(quota_exhausted(429,{"error":{"code":"RATE_LIMITED","message":"Please retry"}}))
        self.assertFalse(quota_exhausted(500,{"error":{"code":"FREE_QUOTA_EXCEEDED"}}))
        self.assertTrue(quota_exhausted(429,{"error":{"code":"RATE_LIMITED","message":"Free daily limit exceeded"}}))
        self.assertTrue(quota_exhausted(429,{"error":{"code":"FREE_QUOTA_EXCEEDED"}}))
    def test_profiles_and_missing(self):
        tt={"user":{"uniqueId":"example","id":"123","nickname":"Example"},"stats":{"followerCount":42,"heartCount":200}}
        for endpoint in (FREE_TIKTOK,PAID_TIKTOK):
            self.assertEqual(parse_profile(endpoint,"example",tt).followers_count,42)
        ig={"data":{"user":{"username":"example","edge_followed_by":{"count":100},"id":"456"}}}
        self.assertEqual(parse_profile(PAID_INSTAGRAM,"example",ig).followers_count,100)
        for missing in (None,0,"123",False):
            tt["stats"]["followerCount"]=missing
            with self.assertRaises(MonidError):parse_profile(FREE_TIKTOK,"example",tt)
        with self.assertRaises(MonidError):parse_profile(PAID_INSTAGRAM,"wrong",ig)
    def test_naver_rejected(self):
        self.assertIsNone(public_profile_link("https://naver.com/example"))
        self.assertIsNone(public_profile_link("https://blog.naver.com/example"))


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_does_not_write(self):
        from unittest.mock import AsyncMock
        from social_public_worker import save_free
        from social_adapters import Profile
        conn=AsyncMock()
        for n in (None,0):
            p=Profile("tiktok","123","example",None,"https://www.tiktok.com/@example",n)
            self.assertFalse(await save_free(conn,{"id":1},None,p))
        conn.execute.assert_not_awaited()

    async def test_recent_row_skips_all_api_calls(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from monid_social_worker import Collector
        conn=AsyncMock()
        conn.fetch.return_value=[{"id":1,"profile_key":"example","source_url":"https://www.tiktok.com/@example"}]
        conn.fetchval.return_value=True
        c=Collector(conn,AsyncMock(),"fake","1")
        c.call=AsyncMock()
        with patch("monid_social_worker.retry",new_callable=AsyncMock),patch("monid_social_worker.meta.release",new_callable=AsyncMock):
            await c.batch("tiktok",1,asyncio.get_running_loop().time()+5)
        c.call.assert_not_awaited()
        self.assertEqual(c.attempted["recent_skip"],1)

    async def test_meta_failure_and_free_quota_route_once(self):
        import asyncio
        from unittest.mock import AsyncMock,patch
        from monid_social_worker import Collector
        conn=AsyncMock()
        conn.fetch.return_value=[{"id":1,"profile_key":"example","source_url":"https://www.tiktok.com/@example"}]
        conn.fetchval.return_value=False
        c=Collector(conn,AsyncMock(),"fake","1")
        calls=[]
        async def call(ep,n):
            calls.append(ep)
            if ep==FREE_TIKTOK:c.free_quota=c.free_halted=True
            return None
        c.call=call
        with patch("monid_social_worker.retry",new_callable=AsyncMock),patch("monid_social_worker.meta.release",new_callable=AsyncMock):
            await c.batch("tiktok",1,asyncio.get_running_loop().time()+5)
        self.assertEqual(calls,[FREE_TIKTOK,PAID_TIKTOK])
        calls.clear()
        with patch("monid_social_worker.meta.reserve",new_callable=AsyncMock,return_value=True),patch("monid_social_worker.instagram_business_discovery",new_callable=AsyncMock,side_effect=ProviderError("provider_http_400",400)):
            await c.instagram("example",("fake","123","v25.0"))
        self.assertEqual(calls,[PAID_INSTAGRAM])

if __name__=="__main__":
    unittest.main()
