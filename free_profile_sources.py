"""Free public follower sources. No login, bypass, paid API, or abbreviated counts."""
import asyncio
import json
import os
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
import httpx
from social_adapters import (Profile,ProviderError,count,stable_id,public_profile_link,
    parse_authorized_profile_metadata,instagram_business_discovery,WD_AGENT)

AGENT="INFLUM-PublicCatalog"
class Scripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.kind=None;self.buf=[];self.docs=[]
    def handle_starttag(self,tag,attrs):
        if tag!="script": return
        a=dict(attrs)
        if a.get("type")=="application/ld+json" or a.get("id")=="__UNIVERSAL_DATA_FOR_REHYDRATION__":
            self.kind="hydration" if a.get("id")=="__UNIVERSAL_DATA_FOR_REHYDRATION__" else "jsonld"
            self.buf=[]
    def handle_data(self,data):
        if self.kind: self.buf.append(data)
    def handle_endtag(self,tag):
        if tag=="script" and self.kind:
            try: self.docs.append((self.kind,json.loads("".join(self.buf))))
            except (ValueError,TypeError): pass
            self.kind=None;self.buf=[]

def parse_public_html(platform,name,url,html):
    parser=Scripts();parser.feed(html)
    out=[]
    for kind,doc in parser.docs:
        if kind=="hydration" and platform=="tiktok" and isinstance(doc,dict):
            scope=doc.get("__DEFAULT_SCOPE__",{})
            detail=scope.get("webapp.user-detail",{}) if isinstance(scope,dict) else {}
            info=detail.get("userInfo",{}) if isinstance(detail,dict) else {}
            user=info.get("user",{}) if isinstance(info,dict) else {}
            stats=info.get("stats",{}) if isinstance(info,dict) else {}
            if not isinstance(user,dict) or not isinstance(stats,dict): continue
            if str(user.get("uniqueId","")).lower()!=name or user.get("privateAccount") is True: continue
            identity=stable_id(user.get("id"));followers=count(stats.get("followerCount"))
            if identity and followers is not None:
                out.append(Profile(platform,identity,name,user.get("nickname"),url,followers))
        elif kind=="jsonld":
            for item in doc if isinstance(doc,list) else [doc]:
                if not isinstance(item,dict): continue
                entries=item.get("@graph",[]) if isinstance(item.get("@graph"),list) else [item]
                for entry in entries:
                    try:
                        v=parse_authorized_profile_metadata(platform,name,entry)
                    except ProviderError:
                        continue
                    if v["followers_count"] is not None:
                        out.append(Profile(platform,None,name,None,url,v["followers_count"]))
    if not out or len({p.followers_count for p in out})!=1: return None
    ids={p.platform_user_id for p in out if p.platform_user_id}
    if len(ids)>1: return None
    return next((p for p in out if p.platform_user_id),out[0])

class FreeSources:
    def __init__(self):
        self.robots={};self.stopped=set()
    async def profile(self,client,platform,name,url):
        if public_profile_link(url)!=(platform,name,url): return None
        if platform=="instagram":
            token=os.getenv("META_ACCESS_TOKEN","");ident=os.getenv("META_IG_BUSINESS_ID","");version=os.getenv("META_GRAPH_VERSION","")
            if token and ident and version and "meta" not in self.stopped:
                try:
                    p=await instagram_business_discovery(client,name,ig_business_id=ident,access_token=token,graph_version=version)
                    if p.followers_count is not None: return p
                except ProviderError as e:
                    print(f"[FREE] meta_error={e} http={e.status}",flush=True)
                    if e.status in (401,403,429): self.stopped.add("meta")
        # Only access profile pages if the public robots policy expressly permits this user agent.
        host=urlsplit(url).hostname
        if host in self.stopped: return None
        if host not in self.robots:
            try:
                r=await client.get("https://"+host+"/robots.txt",headers={"User-Agent":WD_AGENT},timeout=15,follow_redirects=False)
                if r.status_code!=200: self.robots[host]=None
                else:
                    rp=RobotFileParser();rp.parse(r.text.splitlines());self.robots[host]=rp
            except httpx.HTTPError: self.robots[host]=None
        rp=self.robots[host]
        if rp is None or not rp.can_fetch(AGENT,url):
            if host not in self.stopped: print(f"[FREE] {platform} public access not allowed by robots/availability",flush=True)
            self.stopped.add(host);return None
        await asyncio.sleep(max(2,rp.crawl_delay(AGENT) or 0))
        try:
            r=await client.get(url,headers={"User-Agent":WD_AGENT},timeout=20,follow_redirects=False)
            if r.status_code in (401,403,429) or 300<=r.status_code<400:
                self.stopped.add(host);print(f"[FREE] {platform} http={r.status_code}; stop source",flush=True);return None
            if r.status_code!=200 or len(r.content)>4_000_000: return None
            return parse_public_html(platform,name,url,r.text)
        except (httpx.HTTPError,ValueError): return None
