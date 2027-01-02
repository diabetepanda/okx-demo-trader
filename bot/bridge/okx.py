"""OKX v5 橋接（demo 以 x-simulated-trading: 1 標頭區分；live 不加此標頭）。"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import urlencode

from bot.okx_client import utc_iso_timestamp
from bot.bridge.errors import ExchangeError, GuardError
from bot.bridge.signing import okx_sign
from bot.bridge.transport import PreparedRequest, Transport

OKX_BASE = "https://www.okx.com"


class OKXBridge:
    name = "okx"

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        passphrase: str,
        account: str,
        transport: Transport,
        base_url: str = OKX_BASE,
    ) -> None:
        if account not in ("demo", "live"):
            raise GuardError(f"account 只能是 demo 或 live，收到 {account!r}")
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.account = account
        self.transport = transport
        self.base_url = base_url.rstrip("/")

    # ---------- 請求組裝 ----------
    def _call(
        self,
        method: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
        body: Optional[Any] = None,
        private: bool = False,
        write: bool = False,
        note: str = "",
    ) -> Any:
        method = method.upper()
        query = ""
        if params:
            filtered = {k: v for k, v in params.items() if v is not None}
            if filtered:
                query = "?" + urlencode(filtered)
        request_path = f"{path}{query}"
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.account == "demo":
            headers["x-simulated-trading"] = "1"
        if private:
            if not (self.api_key and self.api_secret and self.passphrase):
                raise GuardError("缺少 OKX API 金鑰，無法簽章")
            ts = utc_iso_timestamp()
            headers["OK-ACCESS-KEY"] = self.api_key
            headers["OK-ACCESS-SIGN"] = okx_sign(self.api_secret, ts, method, request_path, body_str)
            headers["OK-ACCESS-TIMESTAMP"] = ts
            headers["OK-ACCESS-PASSPHRASE"] = self.passphrase
        req = PreparedRequest(
            exchange="okx",
            method=method,
            base_url=self.base_url,
            path=request_path,
            body=body,
            headers=headers,
            private=private,
            write=write,
            note=note,
        )
        res = self.transport.execute(req)
        if write and self.transport.dry_run:
            return res
        return self._unwrap(res, method, path)

    @staticmethod
    def _unwrap(res: Any, method: str, path: str) -> Any:
        status = res.get("http_status", 0) if isinstance(res, dict) else 0
        data = res.get("data") if isinstance(res, dict) and "data" in res else res
        if not isinstance(data, dict):
            raise ExchangeError(f"OKX 回應格式異常：{method} {path}", http_status=status)
        code = str(data.get("code", ""))
        if status >= 400 or code not in ("0", ""):
            detail = data.get("msg", "")
            rows = data.get("data") or []
            if isinstance(rows, list) and rows and isinstance(rows[0], dict) and rows[0].get("sCode") not in (None, "", "0"):
                detail = f"{detail} sCode={rows[0].get('sCode')} sMsg={rows[0].get('sMsg')}"
            raise ExchangeError(f"OKX 錯誤 {method} {path}：code={code} {detail}".strip(), code=code, http_status=status)
        rows = data.get("data", [])
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and row.get("sCode") not in (None, "", "0"):
                    raise ExchangeError(
                        f"OKX 錯誤 {method} {path}：sCode={row.get('sCode')} sMsg={row.get('sMsg')}",
                        code=str(row.get("sCode")),
                        http_status=status,
                    )
        return rows

    # ---------- 公開資料 ----------
    def get_instrument(self, inst_type: str, inst_id: str) -> dict[str, Any]:
        rows = self._call("GET", "/api/v5/public/instruments", {"instType": inst_type, "instId": inst_id})
        for row in rows or []:
            if row.get("instId") == inst_id:
                return row
        raise ExchangeError(f"OKX 找不到商品 {inst_id}（instType={inst_type}）")

    def get_last_price(self, inst_id: str) -> Decimal:
        rows = self._call("GET", "/api/v5/market/ticker", {"instId": inst_id})
        if not rows:
            raise ExchangeError(f"OKX 無法取得 {inst_id} 最新價")
        return Decimal(str(rows[0]["last"]))

    # ---------- 帳戶 ----------
    def get_account_config(self) -> dict[str, Any]:
        rows = self._call("GET", "/api/v5/account/config", private=True)
        return rows[0] if rows else {}

    def get_balances(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/v5/account/balance", private=True)

    def get_positions(self, inst_id: Optional[str] = None) -> list[dict[str, Any]]:
        return self._call("GET", "/api/v5/account/positions", {"instId": inst_id}, private=True)

    def get_order(self, inst_id: str, cl_ord_id: str) -> Optional[dict[str, Any]]:
        try:
            rows = self._call(
                "GET", "/api/v5/trade/order", {"instId": inst_id, "clOrdId": cl_ord_id}, private=True
            )
        except ExchangeError as exc:
            if exc.code == "51603":  # Order does not exist
                return None
            raise
        return rows[0] if rows else None

    # ---------- 交易 ----------
    def place_order(self, body: dict[str, Any]) -> Any:
        return self._call("POST", "/api/v5/trade/order", body=body, private=True, write=True, note="下單")

    def place_algo_order(self, body: dict[str, Any]) -> Any:
        return self._call(
            "POST", "/api/v5/trade/order-algo", body=body, private=True, write=True, note="TP/SL 策略單"
        )

    def cancel_order(self, inst_id: str, ord_id: str = "", cl_ord_id: str = "") -> Any:
        body: dict[str, Any] = {"instId": inst_id}
        if ord_id:
            body["ordId"] = ord_id
        elif cl_ord_id:
            body["clOrdId"] = cl_ord_id
        return self._call("POST", "/api/v5/trade/cancel-order", body=body, private=True, write=True, note="撤單")

    def close_position(self, inst_id: str, mgn_mode: str, pos_side: Optional[str]) -> Any:
        body: dict[str, Any] = {"instId": inst_id, "mgnMode": mgn_mode, "autoCxl": True}
        if pos_side in ("long", "short"):
            body["posSide"] = pos_side
        return self._call(
            "POST", "/api/v5/trade/close-position", body=body, private=True, write=True, note="市價平倉"
        )
