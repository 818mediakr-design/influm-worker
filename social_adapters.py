"""Official platform adapters. Disabled until authorized credentials and use-case approval are configured."""
from dataclasses import dataclass
from typing import Optional
import re
import httpx
from urllib.parse import urlsplit

IG_NAME = re.compile(r"[A-Za-z0-9._]{1,30}")
TT_NAME = re.compile(r"[A-Za-z0-9._]{1,24}")
GRAPH_VERSION = re.compile(r"v[0-9]{1,2}\.0")

class ProviderError(Exception):
    def __init__(self, reason: str, status: Optional[int] = None):
        super().__init__(reason)
        self.status = status

@dataclass(frozen=True)
class Profile:
    platform: str
    platform_user_id: str
    username: str
    display_name: Optional[str]
    profile_url: str
    followers_count: Optional[int]
    median_view_count: Optional[int] = None
    engagement_rate: Optional[float] = None
    fake_penalty: Optional[float] = None
    momentum_30d: Optional[float] = None

def count(value):
    # Never infer a count, and never treat missing or hidden data as zero.
    return value if type(value) is int and value >= 0 else None

def checked_name(value, pattern):
    if not isinstance(value, str):
        raise ProviderError("invalid_username")
    name = value.removeprefix("@")
    if not pattern.fullmatch(name) or name.startswith(".") or name.endswith("."):
        raise ProviderError("invalid_username")
    return name

# Long opaque strings that look like Meta/Instagram tokens (EAA..., IGAA..., IGQ...).
_TOKEN_LIKE = re.compile(r"\b(?:EAA|IGAA|IGQ)[A-Za-z0-9_\-]{10,}|\b[A-Za-z0-9_\-]{60,}\b")

def mask_secret(text, token=None):
    """Remove the access token and anything token-shaped before printing."""
    text = str(text)
    if isinstance(token, str) and token.strip():
        text = text.replace(token.strip(), "***")
    return _TOKEN_LIKE.sub("***", text)

def meta_error_fields(response):
    try:
        err = response.json().get("error", {})
    except (ValueError, AttributeError):
        return None, None, "non_json_error_body"
    if not isinstance(err, dict):
        return None, None, "unexpected_error_body"
    return err.get("code"), err.get("error_subcode"), err.get("message")

def log_meta_error(response, token, url=""):
    """Print code, error_subcode and the full message; never the token or query string."""
    code, sub, msg = meta_error_fields(response)
    path = urlsplit(url).path if url else ""
    print(mask_secret(f"[META] api_error http={response.status_code} path={path} "
                      f"code={code} error_subcode={sub} message={msg}", token), flush=True)

async def request_json(client, url, *, token, params):
    if not isinstance(token, str) or not token.strip():
        raise ProviderError("credentials_missing")
    try:
        r = await client.get(url, params=params, headers={"Authorization": "Bearer " + token},
                             follow_redirects=False, timeout=20)
    except httpx.HTTPError as exc:
        raise ProviderError(type(exc).__name__) from None
    if r.status_code != 200:
        if url.startswith("https://graph.facebook.com/"):
            log_meta_error(r, token, url)
            try:
                code=r.json().get("error",{}).get("code")
                if code in (4,17,32,613,80004,80005):
                    raise ProviderError("meta_rate_limit_"+str(code),429)
                if code in (10,102,190,200,294):
                    raise ProviderError("meta_auth_or_permission_"+str(code),403)
            except (ValueError,TypeError,AttributeError):
                pass
        raise ProviderError("provider_http_" + str(r.status_code), r.status_code)
    if url.startswith("https://graph.facebook.com/"):
        # Honor Meta's usage feedback in addition to the internal conservative cap.
        for header in ("X-App-Usage","X-Page-Usage","X-Business-Use-Case-Usage"):
            raw=r.headers.get(header)
            if not raw: continue
            try:
                import json
                def usage(obj):
                    if isinstance(obj,dict):
                        for k,v in obj.items():
                            if k in ("call_count","total_cputime","total_time") and type(v) in (int,float): yield v
                            else: yield from usage(v)
                    elif isinstance(obj,list):
                        for v in obj: yield from usage(v)
                if any(v>=85 for v in usage(json.loads(raw))):
                    raise ProviderError("meta_rate_limit_usage_85",429)
            except (ValueError,TypeError):
                pass
    try:
        data = r.json()
    except ValueError:
        raise ProviderError("invalid_json") from None
    if not isinstance(data, dict):
        raise ProviderError("invalid_payload")
    return data

async def instagram_business_discovery(client, username, *, ig_business_id, access_token, graph_version):
    """Requires the authorized professional IG account / Meta app Business Discovery permissions."""
    name = checked_name(username, IG_NAME)
    if not isinstance(ig_business_id, str) or not re.fullmatch(r"[0-9]{1,30}", ig_business_id):
        raise ProviderError("invalid_business_id")
    if not isinstance(graph_version, str) or not GRAPH_VERSION.fullmatch(graph_version):
        raise ProviderError("invalid_graph_version")
    data = await request_json(
        client, f"https://graph.facebook.com/{graph_version}/{ig_business_id}",
        token=access_token,
        params={"fields": f"business_discovery.username({name}){{id,username,name,followers_count}}"},
    )
    result = data.get("business_discovery")
    if not isinstance(result, dict):
        raise ProviderError("business_discovery_unavailable")
    verified = checked_name(result.get("username"), IG_NAME)
    identity = result.get("id")
    if verified.lower() != name.lower() or not isinstance(identity, str) or not identity.isdigit():
        raise ProviderError("identity_mismatch")
    return Profile("instagram", identity, verified.lower(), result.get("name"),
                   "https://www.instagram.com/" + verified + "/", count(result.get("followers_count")))

async def tiktok_authorized_user(client, username, *, access_token):
    """Display API only for the user who authorized this token; not a public arbitrary-user lookup."""
    name = checked_name(username, TT_NAME)
    data = await request_json(
        client, "https://open.tiktokapis.com/v2/user/info/",
        token=access_token,
        params={"fields": "open_id,username,display_name,follower_count"},
    )
    error = data.get("error")
    if not isinstance(error, dict) or error.get("code") != "ok":
        raise ProviderError("tiktok_provider_error")
    user = (data.get("data") or {}).get("user")
    if not isinstance(user, dict):
        raise ProviderError("user_unavailable")
    verified = checked_name(user.get("username"), TT_NAME)
    identity = user.get("open_id")
    if verified.lower() != name.lower() or not isinstance(identity, str) or not identity:
        raise ProviderError("identity_mismatch")
    return Profile("tiktok", identity, verified.lower(), user.get("display_name"),
                   "https://www.tiktok.com/@" + verified, count(user.get("follower_count")))


# Unauthenticated, licensed public-source discovery. No direct Instagram/TikTok scraping.
import json
from urllib.parse import urlsplit, unquote
from datetime import datetime, timezone, timedelta

WD_PROPERTIES = {"instagram": "P2003", "tiktok": "P7085"}
WD_ENDPOINT = "https://query.wikidata.org/sparql"
WD_AGENT = "INFLUM-PublicCatalog/1.0 (https://influm.app/; https://github.com/818mediakr-design/influm-worker)"
BLOCKED = ("naver.com", "naver.me", "navercorp.com", "pstatic.net", "naver.net")
IG_RESERVED = {"p","reel","reels","stories","explore","accounts","direct","about","developer","legal"}
TT_RESERVED = {"discover","explore","login","tag","music","video","share","search","about"}

def is_blocked_host(host):
    host = (host or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in BLOCKED) or any(label in {"naver","navercorp","pstatic"} for label in host.split("."))

def public_profile_link(url):
    """Parse only explicit public profile URLs; never request or resolve them."""
    try:
        u = urlsplit(url)
        host = (u.hostname or "").lower()
        if u.scheme != "https" or u.username or u.password or u.port not in (None,443) or is_blocked_host(host):
            return None
        path = unquote(u.path).strip("/")
        if host in ("instagram.com","www.instagram.com") and IG_NAME.fullmatch(path) and path.lower() not in IG_RESERVED:
            return "instagram", path.lower(), "https://www.instagram.com/" + path.lower() + "/"
        if host in ("tiktok.com","www.tiktok.com") and path.startswith("@") and TT_NAME.fullmatch(path[1:]) and path[1:].lower() not in TT_RESERVED:
            return "tiktok", path[1:].lower(), "https://www.tiktok.com/@" + path[1:].lower()
    except (ValueError, TypeError):
        pass
    return None

def links_from_public_text(text):
    """Extract explicit links from authorized YouTube descriptions or supplied bio HTML.
    Linktree pages themselves are not fetched without source permission.
    """
    if not isinstance(text,str):
        return []
    found = set()
    for url in re.findall(r'https://[^\s<>"\x27]+',text):
        value = public_profile_link(url.rstrip(").,;]"))
        if value:
            found.add(value)
    return sorted(found)

async def wikidata_query(client, query):
    import asyncio
    try:
        response = await client.get(WD_ENDPOINT, params={"query":query,"format":"json"},
            headers={"User-Agent":WD_AGENT,"Accept":"application/sparql-results+json"},
            timeout=50,follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ProviderError(type(exc).__name__) from None
    if response.status_code == 429:
        # Respect Retry-After; long cooldown is persisted by the caller. Never rotate identities.
        raw=response.headers.get("Retry-After","30")
        delay=int(raw) if raw.isdigit() else 60
        if delay<=60:
            await asyncio.sleep(max(30,delay))
            try:
                response=await client.get(WD_ENDPOINT,params={"query":query,"format":"json"},headers={"User-Agent":WD_AGENT,"Accept":"application/sparql-results+json"},timeout=50,follow_redirects=False)
            except httpx.HTTPError as exc:
                raise ProviderError(type(exc).__name__) from None
    if response.status_code != 200:
        raise ProviderError("wikidata_http_"+str(response.status_code),response.status_code)
    try:
        rows = response.json()["results"]["bindings"]
        if not isinstance(rows,list):
            raise ValueError()
        return rows
    except (ValueError, KeyError, TypeError):
        raise ProviderError("wikidata_invalid_response") from None

WD_PREFIXES = """
PREFIX p: <http://www.wikidata.org/prop/>
PREFIX ps: <http://www.wikidata.org/prop/statement/>
PREFIX pq: <http://www.wikidata.org/prop/qualifier/>
PREFIX pqv: <http://www.wikidata.org/prop/qualifier/value/>
PREFIX pr: <http://www.wikidata.org/prop/reference/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX prov: <http://www.w3.org/ns/prov#>"""
WD_ITEM = re.compile(r"http://www\.wikidata\.org/entity/Q[0-9]+")
WD_STATEMENT = re.compile(r"http://www\.wikidata\.org/entity/statement/[Qq][0-9]+-[0-9A-Fa-f-]{1,64}")

def wd_identity_query(platform, handles):
    """Step 1 (light): which handles have a live, non-deprecated account statement."""
    prop = WD_PROPERTIES[platform]
    values = " ".join(json.dumps(h,ensure_ascii=True) for h in handles)
    return f"""{WD_PREFIXES}
SELECT ?item ?handle ?statement WHERE {{
 VALUES ?handle {{ {values} }}
 ?statement ps:{prop} ?handle .
 ?item p:{prop} ?statement .
 ?statement wikibase:rank ?rank .
 FILTER(?rank != wikibase:DeprecatedRank)
 FILTER NOT EXISTS {{ ?statement pq:P582 ?end }}
}}"""

def wd_metric_query(platform, triples):
    """Step 2: follower observations only for statements confirmed in step 1."""
    prop = WD_PROPERTIES[platform]
    rows = []
    for item, handle, stmt in triples:
        if not (isinstance(item,str) and WD_ITEM.fullmatch(item) and isinstance(stmt,str) and WD_STATEMENT.fullmatch(stmt)):
            continue
        rows.append(f"(<{item}> {json.dumps(handle,ensure_ascii=True)} <{stmt}>)")
    if not rows:
        return None
    return f"""{WD_PREFIXES}
SELECT ?item ?handle ?statement ?metricstatement ?followers ?date ?precision ?refurl WHERE {{
 VALUES (?item ?handle ?statement) {{ {" ".join(rows)} }}
 {{
   ?statement pq:P3744 ?followers ; pq:P585 ?date ; pqv:P585 ?dv ; prov:wasDerivedFrom ?ref .
   ?dv wikibase:timePrecision ?precision .
   ?ref pr:P854 ?refurl .
   BIND(?statement AS ?metricstatement)
 }} UNION {{
   ?item p:P8687 ?metricstatement .
   ?metricstatement ps:P8687 ?followers ; pq:{prop} ?handle ; pq:P585 ?date ;
     pqv:P585 ?dv ; prov:wasDerivedFrom ?ref ; wikibase:rank ?metricrank .
   FILTER(?metricrank != wikibase:DeprecatedRank)
   ?dv wikibase:timePrecision ?precision .
   ?ref pr:P854 ?refurl .
 }}
}}"""

async def wikidata_lookup(client, platform, handles):
    """Two light queries instead of one heavy OPTIONAL query; returns rows for parse_wikidata."""
    identity = await wikidata_query(client, wd_identity_query(platform, handles))
    triples = {(binding(r,"item"),binding(r,"handle"),binding(r,"statement")) for r in identity}
    query = wd_metric_query(platform, sorted(t for t in triples if all(isinstance(x,str) for x in t)))
    metrics = await wikidata_query(client, query) if query else []
    return identity + metrics

def wd_query(platform, handles):
    """Legacy single-query form (kept for tests/reference); the worker uses wikidata_lookup."""
    prop = WD_PROPERTIES[platform]
    values = " ".join(json.dumps(h,ensure_ascii=True) for h in handles)
    return f"""{WD_PREFIXES}
SELECT ?item ?handle ?statement ?metricstatement ?followers ?date ?precision ?refurl WHERE {{
 VALUES ?handle {{ {values} }}
 ?item p:{prop} ?statement .
 ?statement ps:{prop} ?handle ; wikibase:rank ?rank .
 FILTER(?rank != wikibase:DeprecatedRank)
 FILTER NOT EXISTS {{ ?statement pq:P582 ?end }}
 OPTIONAL {{
  {{
    ?statement pq:P3744 ?followers ; pq:P585 ?date ; pqv:P585 ?dv ; prov:wasDerivedFrom ?ref .
    BIND(?statement AS ?metricstatement)
  }} UNION {{
    ?item p:P8687 ?metricstatement .
    ?metricstatement ps:P8687 ?followers ; pq:{prop} ?handle ; pq:P585 ?date ;
      pqv:P585 ?dv ; prov:wasDerivedFrom ?ref ; wikibase:rank ?metricrank .
    FILTER(?metricrank != wikibase:DeprecatedRank)
  }}
  ?dv wikibase:timePrecision ?precision .
  ?ref pr:P854 ?refurl .
 }}
}}"""

def binding(row,key):
    return row.get(key,{}).get("value")

def parse_wikidata(platform, rows):
    by_handle = {}
    for row in rows:
        raw = binding(row,"handle")
        if not isinstance(raw,str):
            continue
        handle = raw.lower()
        url = "https://www.instagram.com/"+handle+"/" if platform=="instagram" else "https://www.tiktok.com/@"+handle
        if public_profile_link(url) != (platform,handle,url):
            continue
        item = binding(row,"item") or ""
        stmt = binding(row,"statement") or ""
        qid = item.rsplit("/",1)[-1]
        if not re.fullmatch(r"Q[0-9]+",qid) or not stmt.startswith("http://www.wikidata.org/entity/statement/"):
            continue
        entry = by_handle.setdefault(handle,{"items":set(),"statements":{}})
        entry["items"].add(qid)
        v = entry["statements"].setdefault(stmt,{"qid":qid,"metrics":set()})
        f, d, precision, ref = (binding(row,k) for k in ("followers","date","precision","refurl"))
        try:
            u = urlsplit(ref or "")
            if u.scheme!="https" or not u.hostname or is_blocked_host(u.hostname) or u.username or u.password:
                continue
            if not isinstance(f,str) or not re.fullmatch(r"[0-9]{1,18}",f) or int(precision or 0)<11:
                continue
            stamp = datetime.fromisoformat(d.replace("Z","+00:00"))
            if stamp.tzinfo is None or stamp>datetime.now(timezone.utc):
                continue
            metric_stmt = binding(row,"metricstatement") or stmt
            if not metric_stmt.startswith("http://www.wikidata.org/entity/statement/"):
                continue
            metric_entry = entry["statements"].setdefault(metric_stmt,{"qid":qid,"metrics":set()})
            metric_entry["metrics"].add((int(f),stamp))
        except (ValueError,TypeError,AttributeError):
            continue
    return by_handle

async def wikidata_discover(client,platform,offset,limit):
    prop = WD_PROPERTIES[platform]
    query=f"SELECT DISTINCT ?item ?handle WHERE {{ ?item <http://www.wikidata.org/prop/direct/{prop}> ?handle . }} ORDER BY ?item ?handle LIMIT {int(limit)} OFFSET {int(offset)}"
    return await wikidata_query(client,query)


def parse_authorized_profile_metadata(platform, username, document):
    """Read an explicitly authorized JSON-LD ProfilePage payload; never fetch a profile.
    Identity must match its declared canonical URL. Only an unambiguous FollowAction
    interactionStatistic may populate followers; missing/abbreviated counts stay NULL.
    The caller must retain the authorized source and actual observation timestamp.
    """
    if platform not in WD_PROPERTIES or not isinstance(document,dict):
        raise ProviderError("invalid_profile_metadata")
    url = document.get("url")
    parsed = public_profile_link(url)
    if not parsed or parsed[:2] != (platform,username.lower()):
        raise ProviderError("identity_mismatch")
    if document.get("@type") != "ProfilePage":
        raise ProviderError("invalid_profile_metadata_type")
    entity = document.get("mainEntity")
    if not isinstance(entity,dict):
        raise ProviderError("missing_profile_entity")
    entity_url = entity.get("url")
    if entity_url and public_profile_link(entity_url) != parsed:
        raise ProviderError("identity_mismatch")
    stats = entity.get("interactionStatistic",[])
    if isinstance(stats,dict):
        stats=[stats]
    if not isinstance(stats,list):
        stats=[]
    observed=set()
    for item in stats:
        if not isinstance(item,dict):
            continue
        kind=item.get("interactionType")
        if isinstance(kind,dict):
            kind=kind.get("@type")
        if kind not in ("FollowAction","https://schema.org/FollowAction","http://schema.org/FollowAction"):
            continue
        n=count(item.get("userInteractionCount"))
        if n is not None:
            observed.add(n)
    return {"platform":platform,"username":parsed[1],"profile_url":parsed[2],
            "followers_count":next(iter(observed)) if len(observed)==1 else None,
            "median_view_count":None,"engagement_rate":None,"platform_user_id":None}


# Paid third-party public metrics provider. No credential or response bodies in logs.
import statistics
from decimal import Decimal
APIFY_ACTORS = {"instagram_profile":"apify~instagram-profile-scraper",
                "instagram_reels":"apify~instagram-reel-scraper",
                "tiktok":"clockworks~tiktok-profile-scraper"}

async def apify_rows(client, token, actor, payload, max_items):
    raise ProviderError("paid_apify_disabled_by_policy")
    if not token or actor not in APIFY_ACTORS:
        raise ProviderError("apify_credentials_or_actor_missing")
    try:
        r=await client.post("https://api.apify.com/v2/actors/"+APIFY_ACTORS[actor]+"/run-sync-get-dataset-items",
            headers={"Authorization":"Bearer "+token},json=payload,
            params={"timeout":180,"maxItems":max_items,"maxTotalChargeUsd":0.25},
            timeout=210,follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ProviderError("apify_"+type(exc).__name__) from None
    if r.status_code != 200 and r.status_code != 201:
        raise ProviderError("apify_http_"+str(r.status_code),r.status_code)
    try:
        data=r.json()
    except ValueError:
        raise ProviderError("apify_invalid_json") from None
    if not isinstance(data,list):
        raise ProviderError("apify_invalid_response")
    return [x for x in data if isinstance(x,dict)]

def stable_id(value):
    if isinstance(value,str) and re.fullmatch(r"[0-9]{1,30}",value):
        return value
    if type(value) is int and value>0:
        return str(value)
    return None

def latest_video_metrics(rows, *, id_key, date_key, view_key, like_key, comment_key):
    # Need 15 distinct dated records and all necessary values; do not fill missing values.
    dedup={}
    for row in rows:
        key=row.get(id_key)
        stamp=row.get(date_key)
        if not key or not isinstance(stamp,str):
            continue
        try:
            ts=datetime.fromisoformat(stamp.replace("Z","+00:00"))
            if ts.tzinfo is None or ts>datetime.now(timezone.utc):
                continue
        except ValueError:
            continue
        dedup[str(key)]=(ts,row)
    selected=[r for _,r in sorted(dedup.values(),key=lambda x:x[0],reverse=True)[:15]]
    if len(selected)!=15:
        return None,None
    views=[count(r.get(view_key)) for r in selected]
    likes=[count(r.get(like_key)) for r in selected]
    comments=[count(r.get(comment_key)) for r in selected]
    if any(x is None for x in views):
        return None,None
    median=statistics.median(views)
    rate=None if any(x is None for x in likes+comments) or sum(views)==0 else Decimal(sum(likes)+sum(comments))/Decimal(sum(views))
    return median,rate

async def apify_instagram(client,token,names):
    profiles=await apify_rows(client,token,"instagram_profile",{"usernames":names,"includeAboutSection":False},len(names))
    valid={}
    for p in profiles:
        name=p.get("username")
        if not isinstance(name,str) or name.lower() not in names or p.get("private") is True:
            continue
        identity=stable_id(p.get("id"))
        followers=count(p.get("followersCount"))
        if not identity or followers is None:
            continue
        valid[name.lower()]=(identity,p,followers)
    if not valid:
        return {}
    try:
        reels=await apify_rows(client,token,"instagram_reels",
            {"username":list(valid),"resultsLimit":15,"skipPinnedPosts":True,"skipTrialReels":True,
             "includeSharesCount":False,"includeTranscript":False,"includeDownloadedVideo":False},15*len(valid))
    except ProviderError as exc:
        print(f"[IG] reels_provider_error={exc} http={exc.status}",flush=True)
        if exc.status in (401,403):
            raise
        reels=[]
    print(f"[IG] verified_profiles={len(valid)} reel_rows={len(reels)}",flush=True)
    out={}
    for name,(identity,p,followers) in valid.items():
        own=[r for r in reels if str(r.get("ownerId"))==identity and str(r.get("ownerUsername","")).lower()==name]
        # Views and plays are distinct in the provider schema. Do not substitute one for the other.
        # Keep only the verified account's dated reels; report actual missing fields without logging payloads.
        median,rate=latest_video_metrics(own,id_key="id",date_key="timestamp",view_key="videoViewCount",like_key="likesCount",comment_key="commentsCount")
        print(f"[IG] matched_reels={len(own)} distinct_ids={len({r.get('id') for r in own if isinstance(r.get('id'),(str,int))})} view_present={sum(count(r.get('videoViewCount')) is not None for r in own)} play_present={sum(count(r.get('videoPlayCount')) is not None for r in own)} likes_present={sum(count(r.get('likesCount')) is not None for r in own)} comments_present={sum(count(r.get('commentsCount')) is not None for r in own)} dated={sum(isinstance(r.get('timestamp'),str) for r in own)} complete={median is not None and rate is not None}",flush=True)
        out[name]=Profile("instagram",identity,name,p.get("fullName"),"https://www.instagram.com/"+name+"/",followers,median,rate)
    return out

async def apify_tiktok(client,token,names):
    rows=await apify_rows(client,token,"tiktok",
       {"profiles":names,"resultsPerPage":15,"profileScrapeSections":["videos"],"profileSorting":"latest",
        "excludePinnedPosts":True,"shouldDownloadVideos":False,"shouldDownloadCovers":False,
        "shouldDownloadAvatars":False,"maxFollowersPerProfile":0,"maxFollowingPerProfile":0,"commentsPerPost":0},
        15*len(names))
    grouped={}
    for r in rows:
        a=r.get("authorMeta")
        if not isinstance(a,dict) or a.get("privateAccount") is True:
            continue
        name=a.get("name")
        identity=stable_id(a.get("id"))
        followers=count(a.get("fans"))
        if not isinstance(name,str) or name.lower() not in names or not identity or followers is None:
            continue
        grouped.setdefault(name.lower(),[]).append((identity,followers,a,r))
    out={}
    for name,records in grouped.items():
        if len({x[0] for x in records})!=1 or len({x[1] for x in records})!=1:
            continue
        identity,followers,a,_=records[0]
        median,rate=latest_video_metrics([x[3] for x in records],id_key="id",date_key="createTimeISO",view_key="playCount",like_key="diggCount",comment_key="commentCount")
        out[name]=Profile("tiktok",identity,name,a.get("nickName"),"https://www.tiktok.com/@"+name,followers,median,rate)
    return out
