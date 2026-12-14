import unittest
from datetime import datetime,timezone
from social_adapters import public_profile_link,links_from_public_text,parse_wikidata,wd_query

def bind(**values):
    return {k:{"value":v} for k,v in values.items()}

class PublicSourceTests(unittest.TestCase):
    def test_allowlist(self):
        self.assertEqual(public_profile_link("https://www.instagram.com/Creator/?utm_source=x"),
                         ("instagram","creator","https://www.instagram.com/creator/"))
        self.assertEqual(public_profile_link("https://www.tiktok.com/@Creator"),
                         ("tiktok","creator","https://www.tiktok.com/@creator"))
        for url in ("https://naver.me/example","https://foo.naver.com/example",
                    "https://www.navercorp.com/creator","https://pstatic.net/a",
                    "https://www.instagram.com.evil.example/creator",
                    "https://www.instagram.com/reel/123","https://www.tiktok.com/@creator/video/123",
                    "https://www.instagram.com@naver.com/creator"):
            self.assertIsNone(public_profile_link(url))
    def test_explicit_links_only(self):
        result=links_from_public_text("IG https://instagram.com/Example/ ; https://www.tiktok.com/@Example https://naver.me/a")
        self.assertEqual(len(result),2)
    def test_missing_count(self):
        rows=[bind(handle="example",item="http://www.wikidata.org/entity/Q123",
                   statement="http://www.wikidata.org/entity/statement/Q123-example")]
        entry=parse_wikidata("instagram",rows)["example"]
        self.assertEqual(len(entry["items"]),1)
        self.assertEqual(next(iter(entry["statements"].values()))["metrics"],set())
    def test_zero_and_naver_reference(self):
        base=dict(handle="example",item="http://www.wikidata.org/entity/Q123",
                  statement="http://www.wikidata.org/entity/statement/Q123-example",
                  followers="0",date="2024-01-01T00:00:00Z",precision="11")
        allowed=parse_wikidata("instagram",[bind(**base,refurl="https://www.instagram.com/example/")])
        self.assertEqual(next(iter(allowed["example"]["statements"].values()))["metrics"],
                         {(0,datetime(2024,1,1,tzinfo=timezone.utc))})
        denied=parse_wikidata("instagram",[bind(**base,refurl="https://www.naver.com/")])
        self.assertEqual(next(iter(denied["example"]["statements"].values()))["metrics"],set())
    def test_qualified_source_statement(self):
        base=dict(handle="example",item="http://www.wikidata.org/entity/Q123",
                  statement="http://www.wikidata.org/entity/statement/Q123-a",
                  metricstatement="http://www.wikidata.org/entity/statement/Q123-b",
                  followers="10",date="2024-01-01T00:00:00Z",precision="11",
                  refurl="https://www.tiktok.com/@example")
        entry=parse_wikidata("tiktok",[bind(**base)])["example"]
        self.assertEqual(len(entry["statements"]),2)
        self.assertIn((10,datetime(2024,1,1,tzinfo=timezone.utc)),entry["statements"][base["metricstatement"]]["metrics"])
        self.assertIn("pq:P7085 ?handle",wd_query("tiktok",["example"]))



class ApifyAdapterTests(unittest.TestCase):
    def test_latest_15_missing_and_zero(self):
        from social_adapters import latest_video_metrics
        from datetime import timedelta
        rows=[{"id":str(i),"date":(datetime(2024,1,1,tzinfo=timezone.utc)+timedelta(days=i)).isoformat(),"views":100+i,"likes":0,"comments":0} for i in range(15)]
        args=dict(id_key="id",date_key="date",view_key="views",like_key="likes",comment_key="comments")
        self.assertEqual(latest_video_metrics(rows,**args),(107,0))
        self.assertEqual(latest_video_metrics(rows[:14],**args),(None,None))
        rows[0]["likes"]=-1
        self.assertEqual(latest_video_metrics(rows,**args),(107,None))
        rows[0]["views"]=None
        self.assertEqual(latest_video_metrics(rows,**args),(None,None))
    def test_paid_disabled(self):
        import asyncio
        import httpx
        from social_adapters import apify_rows,ProviderError
        async def run():
            def handler(req):
                self.fail("paid call must not happen")
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaisesRegex(ProviderError,"paid_apify_disabled_by_policy"):
                    await apify_rows(client,"test","instagram_profile",{},1)
        asyncio.run(run())
    def test_tiktok_public_exact_identity(self):
        import json
        from free_profile_sources import parse_public_html
        d={"__DEFAULT_SCOPE__":{"webapp.user-detail":{"userInfo":{"user":{"uniqueId":"example","id":"123"},"stats":{"followerCount":1234}}}}}
        html='<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'+json.dumps(d)+'</script>'
        self.assertEqual(parse_public_html("tiktok","example","https://www.tiktok.com/@example",html).followers_count,1234)
        self.assertIsNone(parse_public_html("tiktok","different","https://www.tiktok.com/@different",html))


class WikidataSplitTests(unittest.TestCase):
    def test_identity_query_is_light(self):
        from social_adapters import wd_identity_query
        q=wd_identity_query("tiktok",["example"])
        self.assertIn('"example"',q); self.assertNotIn("OPTIONAL",q); self.assertNotIn("P8687",q)
    def test_metric_query_only_valid_triples(self):
        from social_adapters import wd_metric_query
        ok=("http://www.wikidata.org/entity/Q123","example","http://www.wikidata.org/entity/statement/Q123-0A1B-2C3D")
        bad=("http://www.wikidata.org/entity/Q1> . ?x ?y ?z . <x","x","http://www.wikidata.org/entity/statement/Q1-a")
        q=wd_metric_query("instagram",[ok,bad])
        self.assertIn("<http://www.wikidata.org/entity/Q123>",q); self.assertNotIn("?x ?y ?z",q)
        self.assertIsNone(wd_metric_query("instagram",[bad]))
    def test_lookup_merges_rows(self):
        import asyncio,httpx,json
        from social_adapters import wikidata_lookup
        calls=[]
        def handler(req):
            q=req.url.params["query"]; calls.append(q)
            if "P8687" not in q:
                rows=[bind(item="http://www.wikidata.org/entity/Q123",handle="example",
                           statement="http://www.wikidata.org/entity/statement/Q123-ab")]
            else:
                rows=[bind(item="http://www.wikidata.org/entity/Q123",handle="example",
                           statement="http://www.wikidata.org/entity/statement/Q123-ab",
                           followers="500",date="2026-06-01T00:00:00Z",precision="11",
                           refurl="https://www.instagram.com/example/")]
            return httpx.Response(200,json={"results":{"bindings":rows}})
        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                return await wikidata_lookup(c,"instagram",["example"])
        rows=asyncio.run(run())
        self.assertEqual(len(calls),2)
        entry=parse_wikidata("instagram",rows)["example"]
        self.assertIn((500,datetime(2026,6,1,tzinfo=timezone.utc)),
                      next(iter(entry["statements"].values()))["metrics"])
    def test_freshness_window_is_one_year(self):
        import social_public_worker
        self.assertEqual(social_public_worker.FRESH_DAYS,365)


class MetaDiagnosticsTests(unittest.TestCase):
    TOKEN="EAAB"+"x"*120
    def run_meta(self,handler):
        import asyncio,httpx,io,contextlib
        from social_adapters import instagram_business_discovery,ProviderError
        out=io.StringIO()
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                try: await instagram_business_discovery(c,"example",ig_business_id="17841470812035461",access_token=self.TOKEN,graph_version="v27.0")
                except ProviderError as e: return e
        with contextlib.redirect_stdout(out): err=asyncio.run(go())
        return err,out.getvalue()
    def test_error_fields_printed_and_token_masked(self):
        import httpx
        def handler(req):
            self.assertNotIn(self.TOKEN,str(req.url))
            return httpx.Response(403,json={"error":{"code":10,"error_subcode":2207050,
                "message":"(#10) Application does not have permission for this action token="+self.TOKEN}})
        err,log=self.run_meta(handler)
        self.assertEqual(str(err),"meta_auth_or_permission_10")
        self.assertIn("code=10",log); self.assertIn("error_subcode=2207050",log)
        self.assertIn("(#10) Application does not have permission for this action",log)
        self.assertNotIn(self.TOKEN,log); self.assertNotIn("EAAB",log)
    def test_preflight_lists_only_granted(self):
        import asyncio,httpx,io,contextlib,meta_follower_worker as m
        def handler(req):
            if req.url.path.endswith("/me/permissions"):
                return httpx.Response(200,json={"data":[{"permission":"instagram_basic","status":"granted"},
                    {"permission":"pages_read_engagement","status":"declined"}]})
            return httpx.Response(400,json={"error":{"code":100,"error_subcode":33,"message":"Unsupported get request."}})
        async def allow(conn): return True
        m.reserve=allow
        out=io.StringIO()
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                await m.meta_preflight(None,c,self.TOKEN,"17841470812035461","v27.0")
        with contextlib.redirect_stdout(out): asyncio.run(go())
        log=out.getvalue()
        self.assertIn("granted=instagram_basic\n",log); self.assertNotIn("pages_read_engagement",log)
        self.assertIn("preflight account failed",log); self.assertIn("error_subcode=33",log)
        self.assertIn("Unsupported get request.",log); self.assertNotIn(self.TOKEN,log)

if __name__=="__main__":
    unittest.main()
