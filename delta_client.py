from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import requests


class DeltaClient:
    def __init__(self, api_key: str, api_secret: str, underlying: str = "ETH", base_url: str = "https://api.india.delta.exchange"):
        self.api_key = api_key
        self.api_secret = api_secret
        self.underlying = underlying
        self.base_url = base_url.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "eth-live", "Accept": "application/json"})

    def _headers(self, method: str, path: str, query: str, body_str: str) -> dict[str, str]:
        ts = str(int(time.time()))
        sig = hmac.new(self.api_secret.encode(), f"{method}{ts}{path}{query}{body_str}".encode(), hashlib.sha256).hexdigest()
        return {"api-key": self.api_key, "signature": sig, "timestamp": ts, "Content-Type": "application/json"}

    def _req(self, method: str, path: str, params: dict | None = None, body: dict | None = None, auth: bool = False):
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        query = f"?{urlencode(params)}" if params else ""
        headers = self._headers(method, path, query, body_str) if auth else {}
        r = self.s.request(method, f"{self.base_url}{path}", params=params, data=body_str if body is not None else None, headers=headers, timeout=20)
        try:
            j = r.json()
        except Exception:
            j = {"success": False, "error": {"code": f"http_{r.status_code}", "message": r.text[:300]}}
        if not j.get("success", False):
            print(f"[delta] {method} {path} -> {j.get('error')}")
        return j

    def candles(self, symbol: str, resolution: str, start_ts: int, end_ts: int):
        j = self._req("GET", "/v2/history/candles", params={"resolution": resolution, "symbol": symbol, "start": str(start_ts), "end": str(end_ts)})
        return (j.get("result") or []) if j.get("success") else []

    def ticker(self, symbol: str):
        j = self._req("GET", f"/v2/tickers/{symbol}")
        return j.get("result") if j.get("success") else None

    def option_chain(self, expiry_ddmmyyyy: str):
        j = self._req("GET", "/v2/tickers", params={"contract_types": "call_options,put_options", "underlying_asset_symbols": self.underlying, "expiry_date": expiry_ddmmyyyy})
        return (j.get("result") or []) if j.get("success") else []

    def positions(self):
        j = self._req("GET", "/v2/positions", params={"underlying_asset_symbol": self.underlying}, auth=True)
        res = j.get("result") if j.get("success") else None
        if isinstance(res, dict):
            return [res] if res.get("size") else []
        return res or []

    def place_order(self, product_id: int, size: int, side: str, order_type: str, limit_price: float | None, reduce_only: bool, client_order_id: str):
        body = {"product_id": product_id, "size": size, "side": side, "order_type": order_type, "time_in_force": "gtc", "reduce_only": reduce_only, "client_order_id": client_order_id, "mmp": "disabled", "post_only": False}
        if limit_price is not None:
            body["limit_price"] = str(round(float(limit_price), 2))
        j = self._req("POST", "/v2/orders", body=body, auth=True)
        return j.get("result") if j.get("success") else None

    def get_order(self, order_id: int, client_order_id: str | None = None):
        j = self._req("GET", f"/v2/orders/{order_id}", auth=True)
        if j.get("success") and isinstance(j.get("result"), dict):
            return j["result"]
        if client_order_id:
            j2 = self._req("GET", f"/v2/orders/client_order_id/{client_order_id}", auth=True)
            res = j2.get("result") if j2.get("success") else None
            if isinstance(res, list) and res:
                return res[0]
        return None

    def cancel_order(self, order_id: int, product_id: int) -> bool:
        j = self._req("DELETE", "/v2/orders", body={"id": order_id, "product_id": product_id}, auth=True)
        return bool(j.get("success"))