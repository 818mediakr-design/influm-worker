"""Fixed Monid REST profile endpoints. No discovery, retries, or response-body logging."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
import httpx
from social_adapters import Profile, ProviderError, count, stable_id, public_profile_link

BASE = "https://api.monid.ai/v1"
@dataclass(frozen=True)
class Endpoint:
    provider: str
    path: str
    platform: str
    micro_usd: int
    inputs: tuple

FREE_TIKTOK = Endpoint("sft", "/free/tiktok/profile", "tiktok", 0, ("handle", "username", "uniqueId"))
PAID_TIKTOK = Endpoint("litescrape", "/tiktok/profile", "tiktok", 150, ("handle",))
PAID_INSTAGRAM = Endpoint("tikhub", "/api/v1/instagram/v1/fetch_user_info_by_username", "instagram", 1000, ("username",))
ENDPOINTS = (FREE_TIKTOK, PAID_TIKTOK, PAID_INSTAGRAM)

class MonidError(ProviderError):
    def __init__(self, reason, status=None, quota=False):
        super().__init__(reason, status)
        self.quota = quota

def quota_exhausted(status, body):
    """Generic 429 / RATE_LIMITED is insufficient; require explicit free quota evidence."""
    if status != 429 or not isinstance(body, dict):
        return False
    error = body.get("error", body)
    if not isinstance(error, dict):
        return False
    code = str(error.get("code", "")).upper()
    if code in {"FREE_QUOTA_EXCEEDED", "FREE_QUOTA_EXHAUSTED", "FREE_LIMIT_EXCEEDED", "FREE_TIER_QUOTA_EXCEEDED"}:
        return True
    if code != "RATE_LIMITED":
        return False
    details = error.get("details", {})
    details = details if isinstance(details, dict) else {}
    msg = str(error.get("message", "")).lower()
    return (
        (details.get("remaining") == 0 and details.get("limit") in (50, 200)
         and details.get("scope") in ("free_social", "free_tier", "free"))
        or bool(re.search(r"\bfree\b.{0,40}\b(?:quota|hourly limit|daily limit|call limit)\b.{0,40}\b(?:exceeded|exhausted|reached|used up)\b", msg))
        or bool(re.search(r"\b(?:exceeded|exhausted|reached|used up)\b.{0,45}\bfree\b.{0,40}\b(?:quota|limit)\b", msg))
    )

def contract_input(endpoint, doc):
    """Read only the fixed contract; fail closed on pricing/schema drift."""
    if not isinstance(doc, dict) or doc.get("provider") != endpoint.provider or doc.get("endpoint") != endpoint.path:
        raise MonidError("contract_identity")
    p = doc.get("price") or {}
    try:
        amount = Decimal(str(p.get("amount"))) * 1_000_000
        flat = Decimal(str(p.get("flatFee") or 0))
    except (InvalidOperation, ValueError, AttributeError):
        raise MonidError("contract_price") from None
    if p.get("type") != "PER_CALL" or p.get("currency") != "USD" or amount != endpoint.micro_usd or flat != 0:
        raise MonidError("contract_price_changed")
    schema = doc.get("inputSchema") or {}
    props = schema.get("properties") or {}
    required = schema.get("required") or []
    for name in endpoint.inputs:
        if name in props and props[name].get("type") == "string" and set(required) <= {name}:
            return name
    raise MonidError("contract_input_changed")

def parse_profile(endpoint, handle, output):
    """Only known profile shapes; identity must match. Reject ambiguous or zero followers."""
    if not isinstance(output, dict):
        raise MonidError("parse_payload")
    if endpoint.platform == "instagram":
        data = output.get("data")
        user = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict):
            raise MonidError("parse_user")
        name, identity, display = user.get("username"), stable_id(user.get("id") or user.get("pk")), user.get("full_name")
        edge = user.get("edge_followed_by")
        followers = count(edge.get("count")) if isinstance(edge, dict) else count(user.get("follower_count"))
        if user.get("is_private") is True:
            raise MonidError("private_profile")
        url = "https://www.instagram.com/" + handle + "/"
    else:
        # Litescrape and SFT may wrap the documented user/stats object.
        data = output
        if isinstance(data.get("data"), dict):
            data = data["data"]
        if isinstance(data.get("userInfo"), dict):
            data = data["userInfo"]
        user, stats = data.get("user"), data.get("stats")
        if not isinstance(user, dict) or not isinstance(stats, dict):
            raise MonidError("parse_user_stats")
        name, identity, display = user.get("uniqueId"), stable_id(user.get("id")), user.get("nickname")
        followers = count(stats.get("followerCount"))
        if user.get("privateAccount") is True:
            raise MonidError("private_profile")
        url = "https://www.tiktok.com/@" + handle
    if not isinstance(name, str) or name.lower() != handle or public_profile_link(url) != (endpoint.platform, handle, url):
        raise MonidError("identity_mismatch")
    if followers is None or followers <= 0 or followers >= 2**63:
        raise MonidError("followers_unavailable")
    return Profile(endpoint.platform, identity, handle, display if isinstance(display,str) else None, url, followers)

class MonidClient:
    def __init__(self, client, key):
        self.client = client
        self.headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
        self.inputs = {}

    async def post(self, route, endpoint, extra=None):
        body = {"provider": endpoint.provider, "endpoint": endpoint.path}
        if extra is not None:
            body["input"] = extra
        try:
            r = await self.client.post(BASE + route, headers=self.headers, json=body,
                                       timeout=20, follow_redirects=False)
        except httpx.HTTPError as e:
            raise MonidError("transport_" + type(e).__name__) from None
        try:
            data = r.json()
        except ValueError:
            raise MonidError("invalid_json", r.status_code) from None
        if r.status_code != 200:
            raise MonidError("http_" + str(r.status_code), r.status_code,
                             route == "/run" and endpoint == FREE_TIKTOK and quota_exhausted(r.status_code, data))
        if not isinstance(data, dict):
            raise MonidError("invalid_payload", r.status_code)
        return data

    async def inspect(self, endpoint):
        if endpoint not in self.inputs:
            self.inputs[endpoint] = contract_input(endpoint, await self.post("/inspect", endpoint))
        return self.inputs[endpoint]

    async def profile(self, endpoint, handle):
        field = self.inputs[endpoint]
        data = await self.post("/run", endpoint, {field: handle})
        if data.get("provider") != endpoint.provider or data.get("endpoint") != endpoint.path:
            raise MonidError("response_identity", 200)
        meta = data.get("providerResponse") or {}
        status = meta.get("httpStatus")
        if type(status) is not int or status != 200:
            # An upstream 429 is not a Monid free-quota response.
            raise MonidError("provider_http_" + str(status), status if type(status) is int else None)
        if data.get("status") != "COMPLETED":
            raise MonidError("run_not_completed", 200)
        return parse_profile(endpoint, handle, data.get("output"))
