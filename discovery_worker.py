"""Free candidate discovery, using approved public sources; no paid provider."""
import asyncio,os,re,html
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import urlsplit,urljoin
from urllib.robotparser import RobotFileParser
import asyncpg,httpx
from influm_worker import DATABASE_URL,validate_target,api,CollectionError,CHANNEL_ID,HANDLE
from social_adapters import public_profile_link,is_blocked_host,WD_AGENT
REGIONS=("KR","US","JP","GB","DE","FR","BR","IN","ID","TH","VN","MX")
CATS=("10","17","20","24","22","28")
KEYWORDS=("creator","vlog","music","gaming","science","beauty","sports","food","여행","크리에이터","ユーチューバー","tecnología")
BIO={"linktr.ee","www.linktr.ee","litt.ly","www.litt.ly","link.inpock.co.kr","inpk.link","www.inpk.link"}
MCN={"www.collab.inc","mediakits.collab.inc","www.studio71.com"}
SEEDS=("https://mediakits.collab.inc/index.html","https://www.studio71.com/de/contact/creator/","https://www.collab.inc/creators")
URL=re.compile(r"https://[^\s<>\"']+")
class Links(HTMLParser):
    def __init__(self): super().__init__(convert_charrefs=True);self.links=[]
    def handle_starttag(self,tag,attrs):
        if tag=="a":
            u=dict(attrs).get("href")
            if u: self.links.append(u)
def safe_url(url,hosts):
    try:
        u=urlsplit(url)
        return u.scheme=="https" and u.hostname in hosts and not is_blocked_host(u.hostname) and not u.username and not u.password and u.port in (None,443)
    except (ValueError,TypeError): return False
def target(url):
    p=public_profile_link(url)
    if p:return p
    if not safe_url(url,{"youtube.com","www.youtube.com","m.youtube.com"}): return None
    path=urlsplit(url).path.strip("/")
    if path.startswith("channel/") and CHANNEL_ID.fullmatch(path[8:]):
        return "youtube",path[8:],"https://www.youtube.com/channel/"+path[8:]
    if HANDLE.fullmatch(path):
        return "youtube",path,"https://www.youtube.com/"+path
    return None
async def enqueue(conn,p,key,url,source,kind,counts):
    provider="direct" if p=="youtube" else "wikidata_public"
    if not target(url): return
    # the queue's row-level security only accepts UC… channel IDs for YouTube; @handle links are skipped, not fatal
    if p=="youtube" and not CHANNEL_ID.fullmatch(key): counts["skipped"]+=1; return
    async with conn.transaction():
        if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.collection_jobs WHERE platform=$1 AND profile_key=$2)",p,key): return
        if p=="youtube" and await conn.fetchval("SELECT EXISTS(SELECT 1 FROM influm_worker.profiles_v31 WHERE platform='youtube' AND (platform_user_id=$1 OR lower(username)=lower($1)))",key): return
        try:
            async with conn.transaction():
                row=await conn.fetchval("INSERT INTO influm_worker.collection_jobs(platform,profile_key,source_url,provider,priority) VALUES($1,$2,$3,$4,65) ON CONFLICT DO NOTHING RETURNING id",p,key,url,provider)
        except asyncpg.exceptions.InsufficientPrivilegeError:
            counts["skipped"]+=1; return
        if row:
            counts[p]+=1
            if source and kind:
                await conn.execute("INSERT INTO influm_worker.discovery_edges(source_url,target_url,source_platform,target_platform,relation_type,depth) VALUES($1,$2,$3,$4,$5,1) ON CONFLICT DO NOTHING",source,url,"youtube" if "youtube.com/channel/" in source else "linkbio",p,kind)
async def reserve(conn,key,seconds):
    return await conn.fetchval("""INSERT INTO influm_worker.free_run_state(key,last_run_at,cursor) VALUES($1,now(),1)
    ON CONFLICT(key) DO UPDATE SET last_run_at=now(),cursor=free_run_state.cursor+1
    WHERE free_run_state.last_run_at<=now()-$2*interval '1 second' RETURNING cursor""",key,seconds)
async def scan_text(conn,text,source,counts,bios):
    for url in URL.findall(html.unescape(text or "")):
        url=url.rstrip(").,;]")
        p=target(url)
        if p: await enqueue(conn,*p,source,None,counts)
        elif safe_url(url,BIO) and urlsplit(url).path.strip("/"): bios.add(url.split("#")[0].split("?")[0])
async def directory_scan(conn,client,urls,counts):
    robots={}; seen=set(); queue=list(dict.fromkeys(urls))[:40]
    for url in queue:
        if len(seen)>=40:break
        if url in seen or not safe_url(url,BIO|MCN):continue
        seen.add(url);host=urlsplit(url).hostname
        try:
            if host not in robots:
                r=await client.get("https://"+host+"/robots.txt",headers={"User-Agent":WD_AGENT},follow_redirects=False,timeout=10)
                if r.status_code!=200:robots[host]=None
                else:
                    rp=RobotFileParser();rp.parse(r.text.splitlines());robots[host]=rp
            rp=robots[host]
            if rp is None or not rp.can_fetch("INFLUM-PublicCatalog",url):continue
            await asyncio.sleep(max(2,rp.crawl_delay("INFLUM-PublicCatalog") or 0))
            r=await client.get(url,headers={"User-Agent":WD_AGENT},follow_redirects=False,timeout=12)
            if r.status_code in (401,403,429):robots[host]=None;continue
            if r.status_code!=200 or len(r.content)>2_000_000:continue
            parser=Links();parser.feed(r.text)
            for href in parser.links:
                u=urljoin(url,href);p=target(u)
                if p:await enqueue(conn,*p,url,None,counts)
                elif safe_url(u,MCN) and ("/creators/" in urlsplit(u).path or "/creator/t/" in urlsplit(u).path) and u not in seen and len(queue)<60:queue.append(u)
        except (httpx.HTTPError,ValueError):continue
    print(f"[DISCOVERY] directory_urls_checked={len(seen)}",flush=True)
async def main():
    validate_target();conn=await asyncpg.connect(DATABASE_URL,statement_cache_size=0,timeout=20,command_timeout=30)
    counts=Counter();bios=set()
    try:
        async with httpx.AsyncClient(timeout=25,follow_redirects=False) as client:
            daily=await reserve(conn,"yt_cross_scan",86400)
            if daily:
                ids=await conn.fetch("SELECT DISTINCT platform_user_id FROM influm_worker.profiles_v31 WHERE platform='youtube' AND platform_user_id IS NOT NULL ORDER BY platform_user_id")
                valid=[r["platform_user_id"] for r in ids if CHANNEL_ID.fullmatch(r["platform_user_id"])]
                scanned=0
                for i in range(0,len(valid),50):
                    try: data=await api(client,"channels",part="snippet",id=",".join(valid[i:i+50]))
                    except (CollectionError,httpx.HTTPError) as e:print(f"[DISCOVERY] cross_scan_error={e}",flush=True);break
                    for ch in data.get("items",[]):
                        if ch.get("id") not in valid[i:i+50]:continue
                        scanned+=1
                        await scan_text(conn,ch.get("snippet",{}).get("description",""),"https://www.youtube.com/channel/"+ch["id"],counts,bios)
                print(f"[DISCOVERY] cross_scan_requested={len(valid)} scanned={scanned} calls={(len(valid)+49)//50} bios={len(bios)}",flush=True)
            slot=await reserve(conn,"yt_chart_hourly",3600)
            if slot:
                for region in REGIONS:
                    for category in (None,CATS[(slot-1)%len(CATS)]):
                        args={"part":"snippet","chart":"mostPopular","regionCode":region,"maxResults":50}
                        if category:args["videoCategoryId"]=category
                        try:
                            data=await api(client,"videos",**args)
                            for v in data.get("items",[]):
                                cid=v.get("snippet",{}).get("channelId","")
                                if CHANNEL_ID.fullmatch(cid):await enqueue(conn,"youtube",cid,"https://www.youtube.com/channel/"+cid,None,None,counts)
                        except (CollectionError,httpx.HTTPError) as e:
                            print(f"[DISCOVERY] chart region={region} error={e}",flush=True)
                            if isinstance(e,CollectionError) and e.status in (401,403):break
                # One search per hourly slot: at most 24/day, within even the older 100-unit model.
                try:
                    data=await api(client,"search",part="snippet",type="channel",q=KEYWORDS[(slot-1)%len(KEYWORDS)],regionCode=REGIONS[(slot-1)%len(REGIONS)],maxResults=50)
                    for item in data.get("items",[]):
                        cid=item.get("id",{}).get("channelId","")
                        if CHANNEL_ID.fullmatch(cid):await enqueue(conn,"youtube",cid,"https://www.youtube.com/channel/"+cid,None,None,counts)
                except (CollectionError,httpx.HTTPError) as e:print(f"[DISCOVERY] search_error={e}",flush=True)
            # Related channels are already collected by the ordinary YouTube worker.
            if await reserve(conn,"public_directory_daily",86400):
                await directory_scan(conn,client,list(SEEDS)+sorted(bios),counts)
            print(f"[DISCOVERY] new_youtube={counts['youtube']} new_instagram={counts['instagram']} new_tiktok={counts['tiktok']} skipped={counts['skipped']}",flush=True)
    finally:await conn.close()
if __name__=="__main__":asyncio.run(main())
