import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch
import asyncio
import httpx
from monid_adapters import *
from monid_budget import *

class BudgetDB:
    def __init__(self):
        self.values={}
        self.now=datetime(2026,12,18,4)
    @asynccontextmanager
    async def transaction(self):yield
    async def fetchval(self,query):return self.now
    async def fetch(self,query,keys):
        return [{"key":k,"cursor":self.values[k]} for k in keys if k in self.values]
    async def execute(self,query,*args):
        if "INSERT" in query:
            k=args[0]
            self.values[k]=self.values.get(k,0)+args[1] if len(args)==2 else 1

class BudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_free_caps_and_rerun(self):
        db=BudgetDB()
        for n,h in enumerate((0,6,12,18)):
            db.now=datetime(2026,12,18,h)
            a=MonidBudget(db,str(n))
            for _ in range(45):
                self.assertIsNotNone(await a.reserve())
            self.assertIsNone(await MonidBudget(db,str(n)).reserve())
            for _ in range(5):self.assertIsNotNone(await MonidBudget(db,str(n+10)).reserve())
            self.assertIsNone(await MonidBudget(db,str(n+10)).reserve())
        db.now=datetime(2026,12,18,23)
        self.assertEqual(db.values["monid:free:day:20261218"],200)
        self.assertIsNone(await MonidBudget(db,"99").reserve())
    async def test_persisted_stop(self):
        db=BudgetDB();a=MonidBudget(db,"1")
        await a.stop()
        self.assertIsNone(await MonidBudget(db,"1").reserve())

def contract(amount=0):
    return {"provider":PROVIDER,"endpoint":ENDPOINT,"price":{"type":"PER_CALL","amount":amount,"currency":"USD"},"inputSchema":{"properties":{"handle":{"type":"string"}},"required":["handle"]}}

class AdapterTests(unittest.TestCase):
    def test_only_zero_contract(self):
        self.assertEqual(contract_input(contract()),"handle")
        d=contract();d["price"]={"type":"PER_CALL","amount":{"value":0,"currency":"USD"}}
        self.assertEqual(contract_input(d),"handle")
        d["input"]={"body":d.pop("inputSchema")}
        self.assertEqual(contract_input(d),"handle")
        d["price"]["amount"]["value"]=0.01
        with self.assertRaises(MonidError):contract_input(d)
        for amount in (0.000001,None,0.01):
            with self.assertRaises(MonidError):contract_input(contract(amount))
        d=contract();d["price"]["flatFee"]=0.0001
        with self.assertRaises(MonidError):contract_input(d)
        d=contract();d["endpoint"]="/unapproved"
        with self.assertRaises(MonidError):contract_input(d)
    def test_profile_and_missing(self):
        data={"user":{"uniqueId":"example","id":"123","nickname":"Example"},"stats":{"followerCount":42}}
        self.assertEqual(parse_profile("example",data).followers_count,42)
        with self.assertRaises(MonidError):parse_profile("wrong",data)
        for missing in (None,0,"123",False):
            data["stats"]["followerCount"]=missing
            with self.assertRaises(MonidError):parse_profile("example",data)
    def test_flat_profile_shape(self):
        flat={"handle":"Example","displayName":"Ex","bio":"","followers":77,"following":1,"posts":2,"verified":False,"private":False,"avatarUrl":"","url":"","likes":3}
        p=parse_profile("example",flat)
        self.assertEqual((p.followers_count,p.username,p.platform_user_id),(77,"example",None))
        with self.assertRaises(MonidError):parse_profile("wrong",flat)
        with self.assertRaises(MonidError):parse_profile("example",{**flat,"private":True})
        for missing in (None,0,"77",False):
            with self.assertRaises(MonidError):parse_profile("example",{**flat,"followers":missing})
    def test_naver_rejected(self):
        self.assertIsNone(public_profile_link("https://naver.com/example"))
        self.assertIsNone(public_profile_link("https://blog.naver.com/example"))

class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_nonzero_price_never_runs(self):
        paths=[]
        def handler(req):
            paths.append(req.url.path)
            return httpx.Response(200,json=contract(0.01))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(MonidError):await MonidClient(client,"fake").profile("example")
        self.assertEqual(paths,["/v1/inspect"])
    async def test_fixed_route_only(self):
        import json
        bodies=[]
        def handler(req):
            body=json.loads(req.content);bodies.append(body)
            if req.url.path.endswith("inspect"):return httpx.Response(200,json=contract())
            return httpx.Response(200,json={"provider":PROVIDER,"endpoint":ENDPOINT,"status":"COMPLETED","providerResponse":{"httpStatus":200},"output":{"user":{"uniqueId":"example","id":"1"},"stats":{"followerCount":100}}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            self.assertEqual((await MonidClient(client,"fake").profile("example")).followers_count,100)
            with self.assertRaises(MonidError):await MonidClient(client,"fake")._fixed_post("/discover")
        self.assertEqual(len(bodies),2)
        self.assertTrue(all(b["provider"]==PROVIDER and b["endpoint"]==ENDPOINT for b in bodies))

class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_does_not_write(self):
        from social_public_worker import save_free
        from social_adapters import Profile
        conn=AsyncMock()
        for n in (None,0):
            p=Profile("tiktok","123","example",None,"https://www.tiktok.com/@example",n)
            self.assertFalse(await save_free(conn,{"id":1},None,p))
        conn.execute.assert_not_awaited()
    async def test_recent_skips_profile_calls(self):
        from monid_social_worker import Collector
        conn=AsyncMock()
        conn.fetch.return_value=[{"id":1,"profile_key":"example","source_url":"https://www.tiktok.com/@example"}]
        conn.fetchval.return_value=True
        c=Collector(conn,AsyncMock(),"fake","1")
        c.check_balance=AsyncMock(return_value=True)
        c.call=AsyncMock()
        with patch("monid_social_worker.retry",new_callable=AsyncMock),patch("monid_social_worker.meta.release",new_callable=AsyncMock):
            await c.batch(1,asyncio.get_running_loop().time()+5)
        c.call.assert_not_awaited()
        self.assertEqual(c.attempted["recent_skip"],1)
    async def test_402_429_stop_even_if_not_json(self):
        from monid_social_worker import Collector
        for code in (402,429):
            c=Collector(AsyncMock(),AsyncMock(),"fake","1")
            c.api.balance=AsyncMock(return_value=Decimal("1"))
            c.api.profile=AsyncMock(side_effect=MonidError("http_"+str(code),code))
            c.budget.reserve=AsyncMock(return_value={"free":1})
            c.budget.stop=AsyncMock()
            self.assertIsNone(await c.call("example"))
            self.assertTrue(c.halted)
            self.assertIsNone(await c.call("another"))
            c.api.profile.assert_awaited_once()
    async def test_wallet_change_stops(self):
        from monid_social_worker import Collector
        c=Collector(AsyncMock(),AsyncMock(),"fake","1")
        c.api.balance=AsyncMock(side_effect=[Decimal("1"),Decimal("0.99")])
        c.api.profile=AsyncMock(return_value=AsyncMock(followers_count=30))
        c.budget.reserve=AsyncMock(return_value={"free":1})
        c.budget.stop=AsyncMock()
        self.assertIsNone(await c.call("example"))
        self.assertTrue(c.halted)
        self.assertIsNone(await c.call("another"))
        c.api.profile.assert_awaited_once()

if __name__=="__main__": unittest.main()
