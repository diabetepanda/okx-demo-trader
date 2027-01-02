"""Binance 橋接：現貨（/api/v3）與 USDT-M 合約（/fapi），支援 testnet 與 live。"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, Optional

from bot.bridge.errors import ExchangeError, GuardError, ValidationError
from bot.bridge.signing import binance_query, binance_sign
from bot.bridge.transport import PreparedRequest, Transport

BASES = {
    ("spot", "live"): "https://api.binance.com",
    ("spot", "demo"): "https://testnet.binance.vision",
    ("usdm", "live"): "https://fapi.binance.com",
    ("usdm", "demo"): "https://testnet.binancefuture.com",
}


class BinanceBridge:
    name = "binance"

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        account: str,
        market: str,
        transport: Transport,
        base_url: Optional[str] = None,
        recv_window: int = 5000,
    ) -> None:
        if account not in ("demo", "live"):
            raise GuardError(f"account 只能是 demo 或 live，收到 {account!r}")
        if market not in ("spot", "usdm"):
            raise ValidationError(f"Binance market 只能是 spot 或 usdm，收到 {market!r}")
        self.api_key = api_key
        self.api_secret = api_secret
        self.account = account
        self.market = market
        self.transport = transport
        self.base_url = (base_url or BASES[(market, account)]).rstrip("/")
        self.recv_window = recv_window

    @property
    def prefix(self) -> str:
        return "/api/v3" if self.market == "spot" else "/fapi/v1"

    def _call(
        self,
        method: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
        private: bool = False,
        write: bool = False,
        note: str = "",
    ) -> Any:
        method = method.upper()
        p: dict[str, Any] = dict(params or {})
        headers: dict[str, str] = {}
        if private:
            if not (self.api_key and self.api_secret):
                raise GuardError("缺少 Binance API 金鑰，無法簽章")
            p["recvWindow"] = self.recv_window
            p["timestamp"] = int(time.time() * 1000)
            p["signature"] = binance_sign(self.api_secret, binance_query(p))
            headers["X-MBX-APIKEY"] = self.api_key
        req = PreparedRequest(
            exchange="binance",
            method=method,
            base_url=self.base_url,
            path=path,
            params=p,
            headers=headers,
            private=private,
            write=write,
            note=note,
        )
        res = self.transport.execute(req)
        if write and self.transport.dry_run:
            return res
        status = res.get("http_status", 0)
        data = res.get("data")
        if status >= 400 or (isinstance(data, dict) and isinstance(data.get("code"), int) and data.get("code") < 0):
            code = data.get("code", "") if isinstance(data, dict) else ""
            msg = data.get("msg", "") if isinstance(data, dict) else ""
            raise ExchangeError(f"Binance 錯誤 {method} {path}：code={code} {msg}".strip(), code=str(code), http_status=status)
        return data

    # ---------- 公開資料 ----------
    def get_instrument(self, symbol: str) -> dict[str, Any]:
        data = self._call("GET", f"{self.prefix}/exchangeInfo", {"symbol": symbol})
        for row in (data or {}).get("symbols", []):
            if row.get("symbol") == symbol:
                return row
        raise ExchangeError(f"Binance 找不到商品 {symbol}（{self.market}）")

    def get_last_price(self, symbol: str) -> Decimal:
        data = self._call("GET", f"{self.prefix}/ticker/price", {"symbol": symbol})
        return Decimal(str(data["price"]))

    # ---------- 帳戶 ----------
    def get_balances(self) -> Any:
        if self.market == "spot":
            return self._call("GET", "/api/v3/account", {"omitZeroBalances": "true"}, private=True)
        return self._call("GET", "/fapi/v3/balance", private=True)

    def get_positions(self, symbol: Optional[str] = None) -> Any:
        if self.market == "spot":
            acct = self.get_balances()
            return (acct or {}).get("balances", [])
        return self._call("GET", "/fapi/v3/positionRisk", {"symbol": symbol}, private=True)

    def hedge_mode(self) -> bool:
        if self.market == "spot":
            return False
        data = self._call("GET", "/fapi/v1/positionSide/dual", private=True)
        return bool((data or {}).get("dualSidePosition"))

    def get_order(self, symbol: str, client_order_id: str) -> Optional[dict[str, Any]]:
        try:
            return self._call(
                "GET", f"{self.prefix}/order", {"symbol": symbol, "origClientOrderId": client_order_id}, private=True
            )
        except ExchangeError as exc:
            if exc.code in ("-2013",):  # Order does not exist
                return None
            raise

    # ---------- 交易 ----------
    def place_order(self, params: dict[str, Any]) -> Any:
        return self._call("POST", f"{self.prefix}/order", params, private=True, write=True, note="下單")

    def place_tp_sl(self, params: dict[str, Any]) -> Any:
        if self.market == "spot":
            # 現貨：單一 TP 或 SL 用 STOP_LOSS / TAKE_PROFIT（限價版本另需 price），這裡用市價觸發單
            return self._call("POST", "/api/v3/order", params, private=True, write=True, note="TP/SL 條件單")
        return self._call("POST", "/fapi/v1/algoOrder", params, private=True, write=True, note="TP/SL 條件單")

    def place_oco(self, params: dict[str, Any]) -> Any:
        return self._call("POST", "/api/v3/orderList/oco", params, private=True, write=True, note="TP/SL OCO")

    def cancel_order(self, symbol: str, order_id: str = "", client_order_id: str = "") -> Any:
        params: dict[str, Any] = {"symbol": symbol}
        if order_id:
            params["orderId"] = order_id
        elif client_order_id:
            params["origClientOrderId"] = client_order_id
        return self._call("DELETE", f"{self.prefix}/order", params, private=True, write=True, note="撤單")
