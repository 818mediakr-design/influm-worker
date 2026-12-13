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
    def test_instagram_verified_views_and_missing(self):
        import asyncio
        import httpx
        from datetime import timedelta
        from social_adapters import apify_instagram
        async def run(missing):
            def handler(req):
                if "instagram-profile-scraper" in str(req.url):
                    return httpx.Response(200,json=[{"username":"example","id":"1234","followersCount":100}])
                rows=[{"id":str(i),"ownerId":"1234","ownerUsername":"example","timestamp":(datetime(2024,1,1,tzinfo=timezone.utc)+timedelta(days=i)).isoformat(),"videoViewCount":100+i,"videoPlayCount":500+i,"likesCount":5,"commentsCount":1} for i in range(15)]
                if missing: rows[0]["videoViewCount"]=None
                return httpx.Response(200,json=rows)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                p=(await apify_instagram(client,"test-placeholder",["example"]))["example"]
            self.assertEqual(p.median_view_count,None if missing else 107)
            self.assertEqual(p.engagement_rate is None,missing)
        asyncio.run(run(False))
        asyncio.run(run(True))

    def test_tiktok_provider_identity(self):
        import asyncio
        import httpx
        from social_adapters import apify_tiktok
        async def run():
            def handler(req):
                self.assertEqual(req.url.host,"api.apify.com")
                return httpx.Response(200,json=[
                    {"id":"1","authorMeta":{"id":"1234","name":"example","fans":0},"playCount":0},
                    {"id":"2","authorMeta":{"id":"4567","name":"unrequested","fans":10}}
                ])
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                data=await apify_tiktok(client,"test-placeholder",["example"])
            self.assertEqual(list(data),["example"])
            self.assertEqual(data["example"].followers_count,0)
            self.assertIsNone(data["example"].median_view_count)
        asyncio.run(run())

if __name__=="__main__":
    unittest.main()
