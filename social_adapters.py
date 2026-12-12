"""Official platform adapters. Disabled until authorized credentials and use-case approval are configured."""
from dataclasses import dataclass
from typing import Optional
import re
import httpx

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

async def request_json(client, url, *, token, params):
    if not isinstance(token, str) or not token.strip():
        raise ProviderError("credentials_missing")
    try:
        r = await client.get(url, params=params, headers={"Authorization": "Bearer " + token},
                             follow_redirects=False, timeout=20)
    except httpx.HTTPError as exc:
        raise ProviderError(type(exc).__name__) from None
    if r.status_code != 200:
        raise ProviderError("provider_http_" + str(r.status_code), r.status_code)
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
