"""Monid REST: only the fixed zero-price TikTok profile endpoint."""
from decimal import Decimal, InvalidOperation
import httpx
from social_adapters import Profile, ProviderError, count, stable_id, public_profile_link

BASE = "https://api.monid.ai/v1"
PROVIDER = "sft"
ENDPOINT = "/free/tiktok/profile"
INPUTS = ("handle",)

class MonidError(ProviderError):
    pass

def contract_input(doc):
    """Fail closed if the fixed endpoint's exact USD per-call price is not zero."""
    if not isinstance(doc, dict) or doc.get("provider") != PROVIDER or doc.get("endpoint") != ENDPOINT:
        raise MonidError("contract_identity")
    p = doc.get("price") or {}
    if not isinstance(p,dict):
        raise MonidError("contract_price")
    # The live REST response uses a nested USD amount; older docs show a scalar.
    def usd_zero(value,currency):
        if isinstance(value,dict):
            if set(value)-{"value","currency"} or value.get("currency")!="USD":
                return False
            if currency not in (None,"USD"):return False
            currency=value["currency"]
            value=value.get("value")
        if currency!="USD" or isinstance(value,bool):return False
        try:
            amount=Decimal(str(value))
            return amount.is_finite() and amount==0
        except (InvalidOperation,ValueError):
            return False
    amount=p.get("amount")
    currency=p.get("currency")
    effective_currency=amount.get("currency") if isinstance(amount,dict) else currency
    if p.get("type")!="PER_CALL" or not usd_zero(amount,currency):
        raise MonidError("contract_not_free")
    if p.get("flatFee") is not None and not usd_zero(p["flatFee"],effective_currency):
        raise MonidError("contract_not_free")
    print("[MONID] inspect_price_usd=0",flush=True)
    # Actual v1 inspect exposes the JSON request schema under input.body.
    # The documented legacy inputSchema representation is also understood.
    live_input=doc.get("input")
    for schema in (live_input.get("body") if isinstance(live_input,dict) else None,doc.get("inputSchema")):
        if not isinstance(schema,dict):continue
        props=schema.get("properties") or {}
        required=schema.get("required") or []
        prop=props.get("handle")
        if isinstance(prop,dict) and prop.get("type")=="string" and set(required)<={"handle"}:
            print("[MONID] inspect_input_field=handle",flush=True)
            return "handle"
    raise MonidError("contract_input_changed")

def parse_profile(handle, output):
    """Exact identity and positive count only. Missing/zero data never replaces a profile."""
    if not isinstance(output, dict):
        raise MonidError("parse_payload")
    data = output
    if isinstance(data.get("data"), dict):
        data = data["data"]
    if isinstance(data.get("userInfo"), dict):
        data = data["userInfo"]
    # Current Monid free endpoint returns a flat profile: handle/followers/private/...
    if "handle" in data and "followers" in data and "user" not in data:
        h = data.get("handle")
        data = {"user": {"uniqueId": h.removeprefix("@") if isinstance(h, str) else h,
                         "id": data.get("id"), "nickname": data.get("displayName"),
                         "privateAccount": data.get("private")},
                "stats": {"followerCount": data.get("followers")}}
    user, stats = data.get("user"), data.get("stats")
    if not isinstance(user, dict) or not isinstance(stats, dict):
        raise MonidError("parse_user_stats")
    name, identity, display = user.get("uniqueId"), stable_id(user.get("id")), user.get("nickname")
    followers = count(stats.get("followerCount"))
    if user.get("privateAccount") is True:
        raise MonidError("private_profile")
    url = "https://www.tiktok.com/@" + handle
    if not isinstance(name, str) or name.lower() != handle or public_profile_link(url) != ("tiktok", handle, url):
        raise MonidError("identity_mismatch")
    if followers is None or followers <= 0 or followers >= 2**63:
        raise MonidError("followers_unavailable")
    return Profile("tiktok", identity, handle, display if isinstance(display,str) else None, url, followers)

class MonidClient:
    def __init__(self, client, key):
        self.client = client
        self.headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}

    @staticmethod
    def _json(response):
        if response.status_code != 200:
            raise MonidError("http_" + str(response.status_code), response.status_code)
        try:
            data = response.json()
        except ValueError:
            raise MonidError("invalid_json", response.status_code) from None
        if not isinstance(data, dict):
            raise MonidError("invalid_payload", response.status_code)
        return data

    async def balance(self):
        """Read-only wallet check; no top-up/payment method exists in this adapter."""
        try:
            r = await self.client.get(BASE + "/wallet/balance",headers=self.headers,timeout=20,follow_redirects=False)
        except httpx.HTTPError as e:
            raise MonidError("wallet_transport_" + type(e).__name__) from None
        data = self._json(r).get("balance")
        if not isinstance(data,dict) or data.get("currency") != "USD":
            raise MonidError("wallet_contract")
        try:
            value = Decimal(str(data.get("value")))
        except (InvalidOperation, ValueError):
            raise MonidError("wallet_value") from None
        if not value.is_finite() or value < 0:
            raise MonidError("wallet_value")
        return value

    async def _fixed_post(self, route, extra=None):
        if route not in ("/inspect", "/run"):
            raise MonidError("forbidden_route")
        body = {"provider": PROVIDER, "endpoint": ENDPOINT}
        if route == "/run":
            if not isinstance(extra,dict) or len(extra)!=1 or next(iter(extra)) not in INPUTS:
                raise MonidError("forbidden_input")
            body["input"] = extra
        try:
            r = await self.client.post(BASE+route,headers=self.headers,json=body,timeout=20,follow_redirects=False)
        except httpx.HTTPError as e:
            raise MonidError("transport_" + type(e).__name__) from None
        return self._json(r)

    async def profile(self, handle):
        # Revalidate price before EVERY profile request, not simply at worker startup.
        field = contract_input(await self._fixed_post("/inspect"))
        data = await self._fixed_post("/run",{field:handle})
        if data.get("provider") != PROVIDER or data.get("endpoint") != ENDPOINT:
            raise MonidError("response_identity",200)
        meta = data.get("providerResponse") or {}
        status = meta.get("httpStatus")
        if type(status) is not int or status != 200:
            raise MonidError("provider_http_"+str(status),status if type(status) is int else None)
        if data.get("status") != "COMPLETED":
            raise MonidError("run_not_completed",200)
        try:
            return parse_profile(handle,data.get("output"))
        except MonidError:
            def keys_only(value,depth=0):
                if depth>3:return type(value).__name__
                if isinstance(value,dict):return {k:keys_only(v,depth+1) for k,v in value.items()}
                if isinstance(value,list):return [keys_only(v,depth+1) for v in value[:1]]
                return type(value).__name__
            print(f"[MONID] profile_shape={keys_only(data.get('output'))}",flush=True)
            raise
