"""手動下單流程：防護檢查 → 商品驗證 → 組單 → dry_run 只列印 / 實際送單。"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from bot.bridge import binance as bn
from bot.bridge import okx as okxmod
from bot.bridge.binance import BinanceBridge
from bot.bridge.errors import BridgeError, ExchangeError, GuardError, ValidationError
from bot.bridge.okx import OKXBridge
from bot.bridge.sizing import D, check_tick, fmt, size_binance, size_okx
from bot.bridge.transport import Transport

TPE = timezone(timedelta(hours=8))

ACTIONS = ("place", "cancel", "close", "set_tpsl", "balances", "positions")

SECRET_NAMES = {
    ("okx", "demo"): ["OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE"],
    ("okx", "live"): ["OKX_LIVE_API_KEY", "OKX_LIVE_API_SECRET", "OKX_LIVE_API_PASSPHRASE"],
    ("binance", "demo"): ["BINANCE_TESTNET_API_KEY", "BINANCE_TESTNET_API_SECRET"],
    ("binance", "live"): ["BINANCE_LIVE_API_KEY", "BINANCE_LIVE_API_SECRET"],
}


def now_taipei() -> str:
    return datetime.now(TPE).isoformat(timespec="seconds")


def parse_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    s = str(value).strip().lower()
    if s == "":
        return default
    if s in ("true", "1", "yes", "y"):
        return True
    if s in ("false", "0", "no", "n"):
        return False
    raise ValidationError(f"布林值只能是 true 或 false，收到 {value!r}")


@dataclass
class OrderRequest:
    exchange: str
    account: str
    symbol: str
    side: str = ""
    order_type: str = "market"
    size: str = ""
    size_unit: str = "usdt"
    price: str = ""
    tp: str = ""
    sl: str = ""
    reduce_only: bool = False
    dry_run: bool = True
    reason: str = ""
    action: str = "place"
    market: str = "auto"
    order_id: str = ""
    client_order_id: str = ""
    pos_side: str = ""

    def public_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Outcome:
    status: str  # dry_run_ok | submitted | duplicate_skipped | refused | error | read_ok
    message: str = ""
    validation: list[str] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    exchange_order_id: str = ""
    client_order_id: str = ""
    response: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


def resolve_market(exchange: str, symbol: str, market: str) -> str:
    m = (market or "auto").strip().lower()
    if exchange == "okx":
        if m in ("auto", ""):
            return "swap" if symbol.upper().endswith("-SWAP") else "spot"
        if m in ("swap", "futures", "usdm"):
            return "swap"
        if m == "spot":
            return "spot"
        raise ValidationError(f"OKX market 只能是 auto、spot 或 swap，收到 {market!r}")
    if m in ("auto", ""):
        raise ValidationError("Binance 現貨與 USDT-M 合約代號相同（例如 BTCUSDT），market 必須明確填 spot 或 usdm")
    if m in ("usdm", "futures", "swap"):
        return "usdm"
    if m == "spot":
        return "spot"
    raise ValidationError(f"Binance market 只能是 spot 或 usdm，收到 {market!r}")


def make_client_order_id(req: OrderRequest, run_id: str, suffix: str = "") -> str:
    if req.client_order_id:
        base = req.client_order_id
    else:
        key = "|".join(
            [
                run_id,
                req.exchange,
                req.account,
                req.action,
                req.symbol.upper(),
                req.market,
                req.side,
                req.order_type,
                req.size,
                req.size_unit,
                req.price,
                req.tp,
                req.sl,
                str(req.reduce_only),
            ]
        )
        base = "br" + hashlib.sha256(key.encode()).hexdigest()[:28]
    cid = (base + suffix)[:36]
    return cid


def check_secrets(exchange: str, account: str, env: dict[str, str]) -> dict[str, str]:
    names = SECRET_NAMES.get((exchange, account))
    if not names:
        raise ValidationError(f"不支援的 exchange/account 組合：{exchange}/{account}")
    missing = [n for n in names if not (env.get(n) or "").strip()]
    if missing:
        raise GuardError(
            "缺少 GitHub Secrets：" + "、".join(missing) + f"（{exchange} {account} 需要這些 secrets）"
        )
    return {n: env[n].strip() for n in names}


def check_live_guards(req: OrderRequest, env: dict[str, str], notional: Optional[Decimal]) -> list[str]:
    notes: list[str] = []
    if req.account != "live":
        return notes
    flag = (env.get("LIVE_TRADING_ENABLED") or "").strip()
    if flag != "true":
        raise GuardError(
            "account=live 需要 repo 變數 LIVE_TRADING_ENABLED 等於 true，目前"
            + ("未設定" if not flag else f"為 {flag!r}")
            + "，拒絕執行"
        )
    notes.append("LIVE_TRADING_ENABLED=true")
    if req.action in ("place",):
        cap_raw = (env.get("LIVE_MAX_ORDER_NOTIONAL_USDT") or "").strip()
        if not cap_raw:
            raise GuardError("account=live 需要 repo 變數 LIVE_MAX_ORDER_NOTIONAL_USDT（單筆最大名目價值，USDT），未設定，拒絕執行")
        try:
            cap = D(cap_raw)
        except Exception as exc:  # noqa: BLE001
            raise GuardError(f"LIVE_MAX_ORDER_NOTIONAL_USDT 不是有效數字：{cap_raw!r}") from exc
        if cap <= 0:
            raise GuardError("LIVE_MAX_ORDER_NOTIONAL_USDT 必須大於 0")
        if notional is not None and notional > cap:
            raise GuardError(f"本單名目價值 {fmt(notional)} USDT 超過 live 單筆上限 {fmt(cap)} USDT，拒絕執行")
        if notional is not None:
            notes.append(f"名目價值 {fmt(notional)} USDT ≤ live 單筆上限 {fmt(cap)} USDT")
    return notes


def _okx_inst_type(market: str) -> str:
    return "SWAP" if market == "swap" else "SPOT"


class BridgeRunner:
    def __init__(self, env: Optional[dict[str, str]] = None, transport: Optional[Transport] = None) -> None:
        self.env = dict(os.environ if env is None else env)
        self._transport = transport

    def run(self, req: OrderRequest) -> Outcome:
        out = Outcome(status="error")
        transport = self._transport or Transport(dry_run=req.dry_run)
        transport.dry_run = req.dry_run
        try:
            self._validate_basic(req)
            creds = check_secrets(req.exchange, req.account, self.env)
            # live 開關先檢查（數量上限在算出名目價值後再檢查）
            if req.account == "live" and (self.env.get("LIVE_TRADING_ENABLED") or "").strip() != "true":
                check_live_guards(req, self.env, None)
            market = resolve_market(req.exchange, req.symbol, req.market)
            out.extra["market"] = market
            if req.exchange == "okx":
                client: Any = OKXBridge(
                    creds["OKX_API_KEY" if req.account == "demo" else "OKX_LIVE_API_KEY"],
                    creds["OKX_API_SECRET" if req.account == "demo" else "OKX_LIVE_API_SECRET"],
                    creds["OKX_API_PASSPHRASE" if req.account == "demo" else "OKX_LIVE_API_PASSPHRASE"],
                    req.account,
                    transport,
                )
            else:
                suffix = "TESTNET" if req.account == "demo" else "LIVE"
                client = BinanceBridge(
                    creds[f"BINANCE_{suffix}_API_KEY"],
                    creds[f"BINANCE_{suffix}_API_SECRET"],
                    req.account,
                    market,
                    transport,
                )
            handler = getattr(self, f"_{req.action}")
            handler(req, client, market, out)
        except GuardError as exc:
            out.status = "refused"
            out.message = str(exc)
        except ValidationError as exc:
            out.status = "refused"
            out.message = f"驗證失敗：{exc}"
        except ExchangeError as exc:
            out.status = "error"
            out.message = str(exc)
        except BridgeError as exc:
            out.status = "error"
            out.message = str(exc)
        out.requests = list(transport.recorded)
        if not req.dry_run and transport.sent_writes == 0 and out.status == "submitted":
            out.status = "error"
        return out

    # ---------- 基本檢查 ----------
    def _validate_basic(self, req: OrderRequest) -> None:
        req.exchange = req.exchange.strip().lower()
        req.account = req.account.strip().lower()
        req.symbol = req.symbol.strip().upper()
        req.side = req.side.strip().lower()
        req.order_type = (req.order_type or "market").strip().lower()
        req.action = (req.action or "place").strip().lower()
        req.size_unit = (req.size_unit or "usdt").strip().lower()
        if req.exchange not in ("okx", "binance"):
            raise ValidationError(f"exchange 只能是 okx 或 binance，收到 {req.exchange!r}")
        if req.account not in ("demo", "live"):
            raise ValidationError(f"account 只能是 demo 或 live，收到 {req.account!r}")
        if req.action not in ACTIONS:
            raise ValidationError(f"action 只能是 {', '.join(ACTIONS)}，收到 {req.action!r}")
        if not req.symbol and req.action not in ("balances",):
            raise ValidationError("缺少 symbol")
        if req.action in ("place",) and req.side not in ("buy", "sell"):
            raise ValidationError(f"side 只能是 buy 或 sell，收到 {req.side!r}")
        if req.order_type not in ("market", "limit"):
            raise ValidationError(f"order_type 只能是 market 或 limit，收到 {req.order_type!r}")
        if req.action == "place" and req.order_type == "limit" and not req.price:
            raise ValidationError("限價單必須填 price")
        if req.action == "place" and not req.size:
            raise ValidationError("缺少 size")

    # ---------- 讀取 ----------
    def _balances(self, req: OrderRequest, client: Any, market: str, out: Outcome) -> None:
        out.response = client.get_balances()
        out.status = "read_ok"
        out.message = "已讀取餘額"

    def _positions(self, req: OrderRequest, client: Any, market: str, out: Outcome) -> None:
        out.response = client.get_positions(req.symbol or None)
        out.status = "read_ok"
        out.message = "已讀取持倉"

    # ---------- 下單 ----------
    def _price_ref(self, req: OrderRequest, client: Any) -> Decimal:
        if req.order_type == "limit" and req.price:
            return D(req.price)
        if req.price and req.action != "place":
            return D(req.price)
        return client.get_last_price(req.symbol)

    def _place(self, req: OrderRequest, client: Any, market: str, out: Outcome) -> None:
        run_id = self.env.get("GITHUB_RUN_ID", "local")
        cid = make_client_order_id(req, run_id)
        out.client_order_id = cid
        price_ref = self._price_ref(req, client)
        if req.exchange == "okx":
            inst = client.get_instrument(_okx_inst_type(market), req.symbol)
            sized = size_okx(inst, _okx_inst_type(market), req.size, req.size_unit, price_ref, req.side, req.order_type)
            if req.price:
                check_tick(D(req.price), inst.get("tickSz"), "price")
        else:
            inst = client.get_instrument(req.symbol)
            sized = size_binance(inst, market, req.size, req.size_unit, price_ref, req.order_type)
            tick = next((f.get("tickSize") for f in inst.get("filters", []) if f.get("filterType") == "PRICE_FILTER"), None)
            if req.price:
                check_tick(D(req.price), tick, "price")
        for label, val in (("tp", req.tp), ("sl", req.sl)):
            if val:
                v = D(val)
                if v <= 0:
                    raise ValidationError(f"{label} 必須大於 0")
                if req.side == "buy" and not req.reduce_only:
                    if label == "tp" and v <= price_ref:
                        raise ValidationError(f"做多的 tp {val} 必須高於參考價 {fmt(price_ref)}")
                    if label == "sl" and v >= price_ref:
                        raise ValidationError(f"做多的 sl {val} 必須低於參考價 {fmt(price_ref)}")
                if req.side == "sell" and not req.reduce_only and market != "spot":
                    if label == "tp" and v >= price_ref:
                        raise ValidationError(f"做空的 tp {val} 必須低於參考價 {fmt(price_ref)}")
                    if label == "sl" and v <= price_ref:
                        raise ValidationError(f"做空的 sl {val} 必須高於參考價 {fmt(price_ref)}")
        if market == "spot" and req.side == "sell" and (req.tp or req.sl):
            raise ValidationError("現貨賣單不支援附加 TP/SL")
        out.validation.extend(sized.checks)
        out.validation.append(f"參考價 {fmt(price_ref)}；換算數量 {fmt(sized.quantity)} {sized.unit}；估算名目價值 {fmt(sized.notional_usdt)} USDT")
        out.extra["quantity"] = fmt(sized.quantity)
        out.extra["quantity_unit"] = sized.unit
        out.extra["notional_usdt"] = fmt(sized.notional_usdt)
        out.validation.extend(check_live_guards(req, self.env, sized.notional_usdt))

        # 冪等：同一個 clientOrderId 已存在就不重送
        existing = client.get_order(req.symbol, cid)
        if existing:
            out.status = "duplicate_skipped"
            out.exchange_order_id = str(existing.get("ordId") or existing.get("orderId") or "")
            out.message = f"clientOrderId={cid} 已存在，未重複下單"
            out.response = existing
            return

        if req.exchange == "okx":
            self._place_okx(req, client, market, sized, cid, out)
        else:
            self._place_binance(req, client, market, sized, cid, out)

    def _place_okx(self, req, client: OKXBridge, market, sized, cid, out: Outcome) -> None:
        body: dict[str, Any] = {"instId": req.symbol, "side": req.side, "ordType": req.order_type, "sz": fmt(sized.quantity), "clOrdId": cid}
        if market == "swap":
            body["tdMode"] = "cross"
            cfg = client.get_account_config()
            pos_mode = cfg.get("posMode", "")
            out.validation.append(f"OKX 持倉模式 posMode={pos_mode}")
            if pos_mode == "long_short_mode":
                if req.pos_side in ("long", "short"):
                    body["posSide"] = req.pos_side
                elif req.reduce_only:
                    body["posSide"] = "short" if req.side == "buy" else "long"
                else:
                    body["posSide"] = "long" if req.side == "buy" else "short"
            if req.reduce_only:
                body["reduceOnly"] = True
        else:
            body["tdMode"] = "cash"
            if req.order_type == "market":
                body["tgtCcy"] = "base_ccy"
            if req.reduce_only:
                out.validation.append("OKX 現貨沒有 reduceOnly，已忽略")
        if req.order_type == "limit":
            body["px"] = req.price
        if req.tp or req.sl:
            algo: dict[str, Any] = {}
            if req.tp:
                algo["tpTriggerPx"] = req.tp
                algo["tpOrdPx"] = "-1"
            if req.sl:
                algo["slTriggerPx"] = req.sl
                algo["slOrdPx"] = "-1"
            body["attachAlgoOrds"] = [algo]
        res = client.place_order(body)
        self._finish_write(req, res, out, id_keys=("ordId",))

    def _place_binance(self, req, client: BinanceBridge, market, sized, cid, out: Outcome) -> None:
        p: dict[str, Any] = {"symbol": req.symbol, "side": req.side.upper(), "quantity": fmt(sized.quantity), "newClientOrderId": cid}
        if req.order_type == "limit":
            p["type"] = "LIMIT"
            p["timeInForce"] = "GTC"
            p["price"] = req.price
        else:
            p["type"] = "MARKET"
        hedge = False
        if market == "usdm":
            hedge = client.hedge_mode()
            out.validation.append(f"Binance 合約持倉模式：{'雙向（hedge）' if hedge else '單向（one-way）'}")
            if hedge:
                if req.pos_side in ("long", "short"):
                    p["positionSide"] = req.pos_side.upper()
                elif req.reduce_only:
                    p["positionSide"] = "SHORT" if req.side == "buy" else "LONG"
                else:
                    p["positionSide"] = "LONG" if req.side == "buy" else "SHORT"
            elif req.reduce_only:
                p["reduceOnly"] = "true"
        res = client.place_order(p)
        self._finish_write(req, res, out, id_keys=("orderId",))
        if not (req.tp or req.sl):
            return
        # TP/SL 另外送條件單（方向與進場相反）
        exit_side = "SELL" if req.side == "buy" else "BUY"
        qty = fmt(sized.quantity)
        if market == "spot":
            if req.tp and req.sl:
                oco = {
                    "symbol": req.symbol,
                    "side": "SELL",
                    "quantity": qty,
                    "aboveType": "LIMIT_MAKER",
                    "abovePrice": req.tp,
                    "belowType": "STOP_LOSS",
                    "belowStopPrice": req.sl,
                    "listClientOrderId": (cid[:33] + "oco"),
                }
                client.place_oco(oco)
            else:
                p2: dict[str, Any] = {"symbol": req.symbol, "side": "SELL", "quantity": qty, "newClientOrderId": cid[:33] + ("tp" if req.tp else "sl")}
                if req.tp:
                    p2["type"] = "TAKE_PROFIT"
                    p2["stopPrice"] = req.tp
                else:
                    p2["type"] = "STOP_LOSS"
                    p2["stopPrice"] = req.sl
                client.place_tp_sl(p2)
            out.validation.append("現貨 TP/SL 於主單成交後才會掛上；dry_run 只列出預計送出的條件單")
            return
        for label, trig, typ in (("tp", req.tp, "TAKE_PROFIT_MARKET"), ("sl", req.sl, "STOP_MARKET")):
            if not trig:
                continue
            a: dict[str, Any] = {
                "algoType": "CONDITIONAL",
                "symbol": req.symbol,
                "side": exit_side,
                "type": typ,
                "triggerPrice": trig,
                "quantity": qty,
                "clientAlgoId": cid[:33] + label,
            }
            if hedge:
                a["positionSide"] = p.get("positionSide")
            else:
                a["reduceOnly"] = "true"
            client.place_tp_sl(a)

    def _finish_write(self, req: OrderRequest, res: Any, out: Outcome, id_keys: tuple[str, ...]) -> None:
        if req.dry_run:
            out.status = "dry_run_ok"
            out.message = "dry_run=true：未送出任何下單／撤單／平倉請求"
            return
        row = res[0] if isinstance(res, list) and res else res
        if isinstance(row, dict):
            for k in id_keys:
                if row.get(k):
                    out.exchange_order_id = str(row[k])
        out.response = res
        out.status = "submitted"
        out.message = "已送出"

    # ---------- 撤單 ----------
    def _cancel(self, req: OrderRequest, client: Any, market: str, out: Outcome) -> None:
        if not (req.order_id or req.client_order_id):
            raise ValidationError("撤單需要 order_id 或 client_order_id")
        out.validation.extend(check_live_guards(req, self.env, None))
        if req.account == "live":
            cap = (self.env.get("LIVE_MAX_ORDER_NOTIONAL_USDT") or "").strip()
            if not cap:
                raise GuardError("account=live 需要 repo 變數 LIVE_MAX_ORDER_NOTIONAL_USDT，未設定，拒絕執行")
        res = client.cancel_order(req.symbol, req.order_id, req.client_order_id)
        out.client_order_id = req.client_order_id
        self._finish_write(req, res, out, id_keys=("ordId", "orderId"))
        if not req.dry_run and isinstance(res, (list, dict)):
            row = res[0] if isinstance(res, list) and res else res
            if isinstance(row, dict):
                out.exchange_order_id = str(row.get("ordId") or row.get("orderId") or "")

    # ---------- 平倉 ----------
    def _close(self, req: OrderRequest, client: Any, market: str, out: Outcome) -> None:
        if req.account == "live":
            if not (self.env.get("LIVE_MAX_ORDER_NOTIONAL_USDT") or "").strip():
                raise GuardError("account=live 需要 repo 變數 LIVE_MAX_ORDER_NOTIONAL_USDT，未設定，拒絕執行")
        run_id = self.env.get("GITHUB_RUN_ID", "local")
        cid = make_client_order_id(req, run_id)
        out.client_order_id = cid
        if req.exchange == "okx":
            if market == "swap":
                cfg = client.get_account_config()
                pos_side = None
                if cfg.get("posMode") == "long_short_mode":
                    if req.pos_side not in ("long", "short"):
                        raise ValidationError("OKX 雙向持倉模式平倉必須填 pos_side=long 或 short")
                    pos_side = req.pos_side
                res = client.close_position(req.symbol, "cross", pos_side)
            else:
                res = self._close_okx_spot(req, client, cid, out)
        else:
            if market == "spot":
                res = self._close_binance_spot(req, client, cid, out)
            else:
                res = self._close_binance_futures(req, client, cid, out)
        self._finish_write(req, res, out, id_keys=("ordId", "orderId"))

    def _close_okx_spot(self, req, client, cid, out):
        base = req.symbol.split("-")[0]
        bals = client.get_balances()
        avail = Decimal(0)
        for acct in bals or []:
            for d in acct.get("details", []):
                if d.get("ccy") == base:
                    avail = D(d.get("availBal") or "0")
        inst = client.get_instrument("SPOT", req.symbol)
        qty = sized_floor(avail, D(inst.get("lotSz") or "0"))
        if qty <= 0 or qty < D(inst.get("minSz") or "0"):
            raise ValidationError(f"{base} 可用餘額 {fmt(avail)} 不足最小下單量，無法平倉")
        out.validation.append(f"現貨平倉：賣出可用 {base} {fmt(qty)}")
        return client.place_order({"instId": req.symbol, "tdMode": "cash", "side": "sell", "ordType": "market", "tgtCcy": "base_ccy", "sz": fmt(qty), "clOrdId": cid})

    def _close_binance_spot(self, req, client, cid, out):
        base = None
        inst = client.get_instrument(req.symbol)
        base = inst.get("baseAsset")
        acct = client.get_balances()
        avail = Decimal(0)
        for b in (acct or {}).get("balances", []):
            if b.get("asset") == base:
                avail = D(b.get("free") or "0")
        step = D(next((f.get("stepSize") for f in inst.get("filters", []) if f.get("filterType") == "LOT_SIZE"), "0"))
        qty = sized_floor(avail, step)
        if qty <= 0:
            raise ValidationError(f"{base} 可用餘額 {fmt(avail)} 為 0，無法平倉")
        out.validation.append(f"現貨平倉：賣出可用 {base} {fmt(qty)}")
        return client.place_order({"symbol": req.symbol, "side": "SELL", "type": "MARKET", "quantity": fmt(qty), "newClientOrderId": cid})

    def _close_binance_futures(self, req, client, cid, out):
        rows = client.get_positions(req.symbol) or []
        sent = []
        hedge = client.hedge_mode()
        for r in rows:
            if r.get("symbol") != req.symbol:
                continue
            amt = D(r.get("positionAmt") or "0")
            if amt == 0:
                continue
            ps = r.get("positionSide", "BOTH")
            if req.pos_side and hedge and ps.lower() != req.pos_side:
                continue
            p = {"symbol": req.symbol, "side": "SELL" if amt > 0 else "BUY", "type": "MARKET", "quantity": fmt(abs(amt)), "newClientOrderId": cid[:34] + str(len(sent))}
            if hedge:
                p["positionSide"] = ps
            else:
                p["reduceOnly"] = "true"
            sent.append(client.place_order(p))
        if not sent:
            raise ValidationError(f"{req.symbol} 目前沒有持倉可平")
        return sent

    # ---------- 對既有持倉掛 TP/SL ----------
    def _set_tpsl(self, req: OrderRequest, client: Any, market: str, out: Outcome) -> None:
        if not (req.tp or req.sl):
            raise ValidationError("set_tpsl 需要 tp 或 sl")
        if req.account == "live" and not (self.env.get("LIVE_MAX_ORDER_NOTIONAL_USDT") or "").strip():
            raise GuardError("account=live 需要 repo 變數 LIVE_MAX_ORDER_NOTIONAL_USDT，未設定，拒絕執行")
        run_id = self.env.get("GITHUB_RUN_ID", "local")
        cid = make_client_order_id(req, run_id)
        out.client_order_id = cid
        if req.exchange == "okx" and market == "swap":
            positions = [p for p in client.get_positions(req.symbol) or [] if D(p.get("pos") or "0") != 0]
            if req.pos_side:
                positions = [p for p in positions if p.get("posSide") == req.pos_side or (p.get("posSide") == "net" and ((D(p["pos"]) > 0) == (req.pos_side == "long")))]
            if not positions:
                raise ValidationError(f"{req.symbol} 沒有持倉，無法掛 TP/SL")
            p = positions[0]
            pos = D(p["pos"])
            is_long = p.get("posSide") == "long" or (p.get("posSide") == "net" and pos > 0)
            body: dict[str, Any] = {
                "instId": req.symbol,
                "tdMode": p.get("mgnMode") or "cross",
                "side": "sell" if is_long else "buy",
                "ordType": "oco" if (req.tp and req.sl) else "conditional",
                "sz": fmt(abs(pos)),
                "reduceOnly": True,
                "algoClOrdId": cid,
            }
            if p.get("posSide") in ("long", "short"):
                body["posSide"] = p["posSide"]
            if req.tp:
                body["tpTriggerPx"] = req.tp
                body["tpOrdPx"] = "-1"
            if req.sl:
                body["slTriggerPx"] = req.sl
                body["slOrdPx"] = "-1"
            res = client.place_algo_order(body)
        else:
            raise ValidationError("set_tpsl 目前支援 OKX 合約；其他市場請在下單時一起填 tp/sl")
        self._finish_write(req, res, out, id_keys=("algoId",))


def sized_floor(value: Decimal, step: Decimal) -> Decimal:
    from bot.bridge.sizing import floor_step

    return floor_step(value, step)
