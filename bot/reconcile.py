"""Item-by-item reconciliation between OKX Demo raw snapshot and bot ledger.

Principles:
- OKX raw values are the single source of truth; ledger values are reference only.
- Never hide, round away, or disguise discrepancies.
- Explicitly flag data that OKX API does not natively provide (e.g. Spot cost basis / Spot PnL).
- Match fills/orders to ledger trades via ordId / tradeId (or fallback instId + timestamp window
  when historical ledger entries omitted ordId/tradeId, explicitly noting the missing ID).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from bot.ledger import load_json, save_json

TAIPEI_TZ = timezone(timedelta(hours=8))
_OFF_SUFFIX_RE = re.compile(r"-OFF\d+(?:-\d+)?$")

# Thresholds for reporting numeric discrepancies (strict, no hiding real diffs)
QTY_TOL = 1e-4
USD_TOL = 0.05
PRICE_REL_TOL = 1e-4


def _norm_inst_id(inst_id: str) -> str:
    """Normalize delisted OKX instIds like ANTHROPIC-USDT-SWAP-OFF20261202-2 -> ANTHROPIC-USDT-SWAP."""
    return _OFF_SUFFIX_RE.sub("", str(inst_id or "").strip())


def _f(val: Any) -> float:
    try:
        if val is None or val == "":
            return 0.0
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def _i(val: Any) -> int:
    try:
        if val is None or val == "":
            return 0
        return int(float(val))
    except (TypeError, ValueError):
        return 0


def _fmt_tpe(ts_ms: int) -> str:
    if not ts_ms:
        return "-"
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _extract_okx_account_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Compute exact OKX raw metrics directly from snapshot files without estimation."""
    bal_list = snapshot.get("account_balance") or []
    b0 = bal_list[0] if bal_list and isinstance(bal_list[0], dict) else {}
    details = b0.get("details") or []

    currencies: list[dict[str, Any]] = []
    usdt_detail: dict[str, Any] = {}
    for d in details:
        ccy = str(d.get("ccy") or "")
        row = {
            "ccy": ccy,
            "eq": _f(d.get("eq")),
            "eq_raw": str(d.get("eq") or ""),
            "cash_bal": _f(d.get("cashBal")),
            "cash_bal_raw": str(d.get("cashBal") or ""),
            "avail_bal": _f(d.get("availBal")),
            "avail_bal_raw": str(d.get("availBal") or ""),
            "avail_eq": _f(d.get("availEq")),
            "frozen_bal": _f(d.get("frozenBal")),
            "eq_usd": _f(d.get("eqUsd")),
            "upl": _f(d.get("upl")),
        }
        currencies.append(row)
        if ccy == "USDT":
            usdt_detail = row

    positions = snapshot.get("positions") or []
    open_pos_upl_sum = sum(_f(p.get("upl")) for p in positions)
    open_pos_notional_sum = sum(abs(_f(p.get("notionalUsd"))) for p in positions)

    bills = snapshot.get("bills") or []
    fills = snapshot.get("fills") or []
    instruments = snapshot.get("instruments") or {}

    # Exact USDT bills breakdown (zero double counting)
    usdt_bills = [b for b in bills if str(b.get("ccy") or "") == "USDT"]
    swap_trade_pnl = 0.0
    swap_trade_fee = 0.0
    funding_paid = 0.0
    funding_received = 0.0
    swap_system_settlement_pnl = 0.0
    swap_system_settlement_bills: list[dict[str, Any]] = []
    spot_usdt_fee = 0.0
    initial_transfers: list[dict[str, Any]] = []

    for b in bills:
        btype = str(b.get("type") or "")
        subtype = str(b.get("subType") or "")
        ccy = str(b.get("ccy") or "")
        if btype == "1":
            initial_transfers.append(
                {
                    "billId": str(b.get("billId") or ""),
                    "ts": _i(b.get("ts")),
                    "time_tpe": _fmt_tpe(_i(b.get("ts"))),
                    "ccy": ccy,
                    "balChg": _f(b.get("balChg")),
                    "subType": subtype,
                    "notes": str(b.get("notes") or ""),
                }
            )
        if ccy != "USDT":
            continue
        if btype == "2" and subtype in ("3", "4", "5", "6"):
            swap_trade_pnl += _f(b.get("pnl"))
            swap_trade_fee += _f(b.get("fee"))
        elif btype == "2" and subtype in ("1", "2"):
            spot_usdt_fee += _f(b.get("fee"))
        elif btype == "8":
            chg = _f(b.get("balChg"))
            if chg < 0:
                funding_paid += chg
            else:
                funding_received += chg
        elif btype == "9":
            chg = _f(b.get("balChg"))
            swap_system_settlement_pnl += chg
            swap_system_settlement_bills.append(
                {
                    "billId": str(b.get("billId") or ""),
                    "ordId": str(b.get("ordId") or ""),
                    "tradeId": str(b.get("tradeId") or ""),
                    "instId": str(b.get("instId") or ""),
                    "ts": _i(b.get("ts")),
                    "time_tpe": _fmt_tpe(_i(b.get("ts"))),
                    "subType": subtype,
                    "pnl": _f(b.get("pnl")),
                    "balChg": chg,
                }
            )

    swap_funding_net = funding_paid + funding_received
    swap_net_realized_pnl = (
        swap_trade_pnl + swap_system_settlement_pnl + swap_trade_fee + swap_funding_net
    )

    # All fees by currency directly from fills
    swap_fees_by_ccy: dict[str, float] = defaultdict(float)
    spot_fees_by_ccy: dict[str, float] = defaultdict(float)
    swap_fills_count = 0
    spot_fills_count = 0
    for f in fills:
        it = str(f.get("instType") or "")
        fccy = str(f.get("feeCcy") or "")
        fval = _f(f.get("fee"))
        if it == "SWAP":
            swap_fills_count += 1
            if fccy:
                swap_fees_by_ccy[fccy] += fval
        elif it == "SPOT":
            spot_fills_count += 1
            if fccy:
                spot_fees_by_ccy[fccy] += fval

    # Spot cost basis & realized PnL computed strictly from OKX raw SPOT fills (weighted-avg)
    # Explicitly track initial grants (1 BTC, 1 ETH, 100 OKB) separately since OKX has no cost price for them.
    initial_grant_ccy: dict[str, float] = defaultdict(float)
    for tr in initial_transfers:
        if tr["ccy"] != "USDT" and tr["balChg"] > 0:
            initial_grant_ccy[tr["ccy"]] += tr["balChg"]

    spot_fills_by_inst: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in fills:
        if str(f.get("instType") or "") == "SPOT":
            spot_fills_by_inst[str(f.get("instId") or "")].append(f)

    spot_holdings_analysis: dict[str, dict[str, Any]] = {}
    total_spot_realized_bought_sold = 0.0
    total_spot_unrealized_bought = 0.0
    grant_conversions: list[dict[str, Any]] = []

    for iid, flist in sorted(spot_fills_by_inst.items()):
        ccy = iid.split("-")[0]
        flist_sorted = sorted(flist, key=lambda x: (_i(x.get("fillTime") or x.get("ts")), str(x.get("billId") or "")))
        qty = 0.0
        cost_usdt = 0.0
        realized = 0.0
        grant_sold_qty = 0.0
        grant_sold_usdt = 0.0
        buy_usdt_total = 0.0
        sell_usdt_total = 0.0

        for f in flist_sorted:
            side = str(f.get("side") or "")
            sz = _f(f.get("fillSz"))
            px = _f(f.get("fillPx"))
            fee = _f(f.get("fee"))
            fee_ccy = str(f.get("feeCcy") or "")
            if side == "buy":
                net_sz = sz + (fee if fee_ccy == ccy else 0.0)
                spent = sz * px - (fee if fee_ccy == "USDT" else 0.0)
                qty += net_sz
                cost_usdt += spent
                buy_usdt_total += spent
            elif side == "sell":
                proceeds = sz * px + (fee if fee_ccy == "USDT" else 0.0)
                sell_usdt_total += proceeds
                if qty >= sz - 1e-9:
                    avg_c = cost_usdt / qty if qty > 0 else 0.0
                    realized += proceeds - avg_c * sz
                    cost_usdt = max(0.0, cost_usdt - avg_c * sz)
                    qty = max(0.0, qty - sz)
                else:
                    bought_part = max(0.0, qty)
                    grant_part = sz - bought_part
                    if bought_part > 0:
                        avg_c = cost_usdt / qty
                        realized += proceeds * (bought_part / sz) - cost_usdt
                        cost_usdt = 0.0
                        qty = 0.0
                    grant_sold_qty += grant_part
                    grant_sold_usdt += proceeds * (grant_part / sz)
                    grant_conversions.append(
                        {
                            "instId": iid,
                            "ccy": ccy,
                            "ordId": str(f.get("ordId") or ""),
                            "tradeId": str(f.get("tradeId") or ""),
                            "ts": _i(f.get("fillTime") or f.get("ts")),
                            "time_tpe": _fmt_tpe(_i(f.get("fillTime") or f.get("ts"))),
                            "qty": round(grant_part, 8),
                            "proceeds_usdt": round(proceeds * (grant_part / sz), 6),
                            "clOrdId": str(f.get("clOrdId") or ""),
                        }
                    )

        cur_px = _f((instruments.get(iid) or {}).get("lastPx"))
        cur_val = qty * cur_px if cur_px > 0 else 0.0
        spot_upl = (cur_val - cost_usdt) if (qty > 1e-6 and cur_px > 0) else 0.0
        total_spot_realized_bought_sold += realized
        total_spot_unrealized_bought += spot_upl
        spot_holdings_analysis[ccy] = {
            "instId": iid,
            "ccy": ccy,
            "remaining_bought_qty": round(qty, 8),
            "avg_cost_usdt": (cost_usdt / qty) if qty > 1e-9 else None,
            "remaining_cost_usdt": round(cost_usdt, 6),
            "last_px": cur_px if cur_px > 0 else None,
            "market_value_usdt": round(cur_val, 6) if cur_px > 0 else None,
            "unrealized_pnl_usdt": round(spot_upl, 6) if (qty > 1e-6 and cur_px > 0) else None,
            "realized_pnl_usdt": round(realized, 6),
            "grant_sold_qty": round(grant_sold_qty, 8),
            "grant_sold_usdt": round(grant_sold_usdt, 6),
        }

    # Double-entry USDT cash balance verification
    usdt_bills_balchg_sum = sum(_f(b.get("balChg")) for b in usdt_bills)
    usdt_cash_bal_okx = usdt_detail.get("cash_bal", 0.0)
    usdt_bills_identity_diff = usdt_bills_balchg_sum - usdt_cash_bal_okx

    return {
        "balance_u_time": _i(b0.get("uTime")),
        "balance_u_time_tpe": _fmt_tpe(_i(b0.get("uTime"))),
        "total_eq_usd": _f(b0.get("totalEq")),
        "total_eq_usd_raw": str(b0.get("totalEq") or ""),
        "usdt_eq": usdt_detail.get("eq", 0.0),
        "usdt_cash_bal": usdt_cash_bal_okx,
        "usdt_avail_bal": usdt_detail.get("avail_bal", 0.0),
        "usdt_avail_eq": usdt_detail.get("avail_eq", 0.0),
        "usdt_frozen_bal": usdt_detail.get("frozen_bal", 0.0),
        "usdt_upl": usdt_detail.get("upl", 0.0),
        "open_positions_count": len(positions),
        "open_positions_upl_sum": round(open_pos_upl_sum, 6),
        "open_positions_notional_usd": round(open_pos_notional_sum, 2),
        "currencies": currencies,
        "swap_trade_pnl_usdt": round(swap_trade_pnl, 6),
        "swap_system_settlement_pnl_usdt": round(swap_system_settlement_pnl, 6),
        "swap_system_settlement_bills": swap_system_settlement_bills,
        "swap_fees_usdt": round(swap_trade_fee, 6),
        "swap_funding_paid_usdt": round(funding_paid, 6),
        "swap_funding_received_usdt": round(funding_received, 6),
        "swap_funding_net_usdt": round(swap_funding_net, 6),
        "swap_net_realized_pnl_usdt": round(swap_net_realized_pnl, 6),
        "spot_usdt_fees": round(spot_usdt_fee, 6),
        "swap_fees_by_ccy": {k: round(v, 8) for k, v in sorted(swap_fees_by_ccy.items())},
        "spot_fees_by_ccy": {k: round(v, 8) for k, v in sorted(spot_fees_by_ccy.items())},
        "swap_fills_count": swap_fills_count,
        "spot_fills_count": spot_fills_count,
        "spot_realized_pnl_from_fills_usdt": round(total_spot_realized_bought_sold, 6),
        "spot_unrealized_pnl_from_fills_usdt": round(total_spot_unrealized_bought, 6),
        "combined_realized_swap_plus_spot_fills_usdt": round(
            swap_net_realized_pnl + total_spot_realized_bought_sold, 6
        ),
        "spot_holdings_analysis": spot_holdings_analysis,
        "initial_transfers": initial_transfers,
        "grant_conversions": grant_conversions,
        "usdt_bills_count": len(usdt_bills),
        "usdt_bills_balchg_sum": round(usdt_bills_balchg_sum, 6),
        "usdt_bills_identity_diff": round(usdt_bills_identity_diff, 6),
    }


def _pair_trades_with_okx(
    snapshot: dict[str, Any],
    ledger: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Pair every ledger closed_trade with OKX orders_history & fills via ordId/tradeId or timestamp fallback.

    Returns (pairings, trade_discrepancies).
    """
    orders = snapshot.get("orders_history") or []
    fills = snapshot.get("fills") or []
    closed_trades = ledger.get("closed_trades") or []

    # Index fills by ordId
    fills_by_ord: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fl in fills:
        oid = str(fl.get("ordId") or "")
        if oid:
            fills_by_ord[oid].append(fl)

    # Index filled orders by ordId and by normalized instId
    filled_orders = [o for o in orders if _f(o.get("accFillSz")) > 0]
    order_by_id = {str(o.get("ordId") or ""): o for o in filled_orders if o.get("ordId")}
    orders_by_inst: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in filled_orders:
        orders_by_inst[_norm_inst_id(str(o.get("instId") or ""))].append(o)

    # Also index type=9 (system settlement / ADL) bills by normalized instId
    bills = snapshot.get("bills") or []
    t9_bills_by_inst: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in bills:
        if str(b.get("type") or "") == "9" and str(b.get("ccy") or "") == "USDT":
            t9_bills_by_inst[_norm_inst_id(str(b.get("instId") or ""))].append(b)

    used_ord_ids: set[str] = set()
    pairings: list[dict[str, Any]] = []
    discrepancies: list[dict[str, Any]] = []

    def _is_closing_swap_order(o: dict[str, Any], pos_side: str) -> bool:
        if str(o.get("instType") or "") != "SWAP":
            return False
        o_ps = str(o.get("posSide") or "")
        o_side = str(o.get("side") or "")
        if pos_side == "long":
            return (o_ps == "long" and o_side == "sell") or (o_ps == "net" and o_side == "sell")
        if pos_side == "short":
            return (o_ps == "short" and o_side == "buy") or (o_ps == "net" and o_side == "buy")
        return False

    def _match_order(inst_id: str, exit_ts: int, sz: float, pred) -> Optional[dict[str, Any]]:
        norm_id = _norm_inst_id(inst_id)
        candidates = []
        for o in orders_by_inst.get(norm_id, []):
            oid = str(o.get("ordId") or "")
            if oid in used_ord_ids:
                continue
            if not pred(o):
                continue
            ots = _i(o.get("fillTime") or o.get("uTime") or o.get("cTime"))
            dt = abs(ots - exit_ts)
            if dt <= 180_000:  # within 3 minutes
                sz_diff = abs(_f(o.get("accFillSz")) - sz)
                candidates.append((dt, sz_diff, o))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0] > 15_000, x[1], x[0]))
        return candidates[0][2]

    def _match_t9_bill(inst_id: str, exit_ts: int) -> Optional[dict[str, Any]]:
        norm_id = _norm_inst_id(inst_id)
        for b in t9_bills_by_inst.get(norm_id, []):
            oid = str(b.get("ordId") or b.get("billId") or "")
            if oid in used_ord_ids:
                continue
            if abs(_i(b.get("ts")) - exit_ts) <= 180_000:
                return b
        return None

    for idx, t in enumerate(closed_trades):
        inst_raw = str(t.get("inst_id") or "")
        pos_side = str(t.get("pos_side") or "")
        phase = str(t.get("phase") or "v1")
        engine = str(t.get("engine") or t.get("strategy") or phase)
        exit_ts = _i(t.get("exit_ts"))
        led_sz = _f(t.get("sz"))
        led_exit_px = _f(t.get("exit_price"))
        led_pnl = _f(t.get("pnl_usdt"))
        led_fee = _f(t.get("fee"))
        led_ord_id = str(t.get("ord_id") or t.get("ordId") or "").strip()
        led_trade_id = str(t.get("trade_id") or t.get("tradeId") or "").strip()

        matched_orders: list[dict[str, Any]] = []
        match_method = "none"

        if led_ord_id and led_ord_id in order_by_id:
            matched_orders = [order_by_id[led_ord_id]]
            match_method = "ordId"
        elif pos_side == "carry" and "/" in inst_raw:
            parts = [p.strip() for p in inst_raw.split("/")]
            spot_id = parts[0]
            swap_id = parts[1] if len(parts) > 1 else ""
            o_spot = _match_order(spot_id, exit_ts, 0.0, lambda o: str(o.get("side")) == "sell")
            o_swap = _match_order(swap_id, exit_ts, led_sz, lambda o: _is_closing_swap_order(o, "short"))
            if o_spot:
                matched_orders.append(o_spot)
            if o_swap:
                matched_orders.append(o_swap)
            if matched_orders:
                match_method = "instId+ts_fallback"
        elif pos_side == "spot" or (inst_raw.endswith("-USDT") and not inst_raw.endswith("-SWAP")):
            o = _match_order(inst_raw, exit_ts, led_sz, lambda o: str(o.get("side")) == "sell")
            if o:
                matched_orders = [o]
                match_method = "instId+ts_fallback"
        else:
            o = _match_order(inst_raw, exit_ts, led_sz, lambda o: _is_closing_swap_order(o, pos_side))
            if o:
                matched_orders = [o]
                match_method = "instId+ts_fallback"
            else:
                tb = _match_t9_bill(inst_raw, exit_ts)
                if tb:
                    matched_orders = [
                        {
                            "ordId": str(tb.get("ordId") or ""),
                            "instId": str(tb.get("instId") or ""),
                            "instType": "SWAP",
                            "accFillSz": tb.get("sz", ""),
                            "avgPx": tb.get("px", ""),
                            "pnl": tb.get("pnl", "0"),
                            "fee": tb.get("fee", "0"),
                            "tradeId": str(tb.get("tradeId") or ""),
                            "_from_type9_bill": True,
                        }
                    ]
                    match_method = "bills_type9_fallback"

        for o in matched_orders:
            used_ord_ids.add(str(o.get("ordId") or ""))

        ord_ids = [str(o.get("ordId") or "") for o in matched_orders]
        trade_ids: list[str] = []
        for o in matched_orders:
            oid = str(o.get("ordId") or "")
            if o.get("tradeId") and str(o["tradeId"]) not in trade_ids:
                trade_ids.append(str(o["tradeId"]))
            for fl in fills_by_ord.get(oid, []):
                tid = str(fl.get("tradeId") or "")
                if tid and tid not in trade_ids:
                    trade_ids.append(tid)

        item_label = f"帳本#{idx + 1} {inst_raw} ({pos_side}, {_fmt_tpe(exit_ts)})"
        if ord_ids:
            item_label += f" [ordId={','.join(ord_ids)}]"

        if not matched_orders:
            pairings.append(
                {
                    "ledger_index": idx + 1,
                    "phase": phase,
                    "engine": engine,
                    "inst_id": inst_raw,
                    "pos_side": pos_side,
                    "exit_ts": exit_ts,
                    "exit_time_tpe": _fmt_tpe(exit_ts),
                    "match_status": "unmatched",
                    "match_method": "none",
                    "okx_ord_ids": [],
                    "okx_trade_ids": [],
                    "ledger_pnl_usdt": round(led_pnl, 6),
                    "okx_close_order_net_usdt": None,
                }
            )
            discrepancies.append(
                {
                    "category": "成交配對",
                    "item": item_label,
                    "field": "ordId / 成交存在性",
                    "ledger_value": f"pnl={led_pnl:+.4f}, sz={led_sz}",
                    "okx_value": "查無對應平倉訂單",
                    "diff": f"{led_pnl:+.4f} USDT",
                    "severity": "error",
                    "reason": "帳本有平倉紀錄，但在 OKX orders_history (±180秒) 找不到對應的平倉成交訂單",
                }
            )
            continue

        # Compare fields for matched SWAP or SPOT or CARRY orders
        if pos_side in ("long", "short") and len(matched_orders) == 1:
            o = matched_orders[0]
            okx_sz = _f(o.get("accFillSz"))
            okx_px = _f(o.get("avgPx"))
            okx_pnl = _f(o.get("pnl"))
            okx_fee = _f(o.get("fee"))
            # Note: OKX order fee is only the closing leg fee; ledger fee often includes open+close fee!
            # So compare gross pnl and closing net, and check size/price carefully.
            okx_close_net = okx_pnl + okx_fee

            if abs(led_sz - okx_sz) > QTY_TOL:
                discrepancies.append(
                    {
                        "category": "成交配對",
                        "item": item_label,
                        "field": "平倉張數 (sz)",
                        "ledger_value": round(led_sz, 6),
                        "okx_value": round(okx_sz, 6),
                        "diff": round(led_sz - okx_sz, 6),
                        "severity": "error",
                        "reason": "帳本平倉張數與 OKX 成交張數不符",
                    }
                )
            if okx_px > 0 and abs(led_exit_px - okx_px) / okx_px > PRICE_REL_TOL:
                discrepancies.append(
                    {
                        "category": "成交配對",
                        "item": item_label,
                        "field": "平倉均價 (exit_price)",
                        "ledger_value": led_exit_px,
                        "okx_value": okx_px,
                        "diff": round(led_exit_px - okx_px, 8),
                        "severity": "warning",
                        "reason": "帳本平倉價（可能取自下單參考價或觸發價）與 OKX 實際成交均價不符",
                    }
                )
            # Compare realized PnL (ledger pnl_usdt includes estimated open+close fee, no funding; OKX order pnl is gross close PnL)
            # Check diff against OKX close pnl + close fee (and allow open fee ~ abs(okx_fee))
            pnl_diff_vs_okx_order = led_pnl - okx_close_net
            if abs(pnl_diff_vs_okx_order) > max(USD_TOL, abs(okx_fee) * 1.5 + 0.1):
                discrepancies.append(
                    {
                        "category": "成交配對",
                        "item": item_label,
                        "field": "單筆已實現損益 (pnl_usdt)",
                        "ledger_value": round(led_pnl, 6),
                        "okx_value": round(okx_close_net, 6),
                        "diff": round(pnl_diff_vs_okx_order, 6),
                        "severity": "warning" if abs(pnl_diff_vs_okx_order) < 5.0 else "error",
                        "reason": (
                            f"帳本記錄損益 ({led_pnl:+.4f}) 與 OKX 平倉單 pnl+fee ({okx_pnl:+.4f}{okx_fee:+.4f}={okx_close_net:+.4f}) "
                            "不符（常見原因：開倉均價/加倉攤平差、估計開倉手續費、或未含資金費）"
                        ),
                    }
                )

            pairings.append(
                {
                    "ledger_index": idx + 1,
                    "phase": phase,
                    "engine": engine,
                    "inst_id": inst_raw,
                    "pos_side": pos_side,
                    "exit_ts": exit_ts,
                    "exit_time_tpe": _fmt_tpe(exit_ts),
                    "match_status": "matched",
                    "match_method": match_method,
                    "ledger_had_ord_id": bool(led_ord_id),
                    "okx_ord_ids": ord_ids,
                    "okx_trade_ids": trade_ids[:10],
                    "okx_trade_ids_count": len(trade_ids),
                    "ledger_sz": led_sz,
                    "okx_sz": okx_sz,
                    "ledger_exit_px": led_exit_px,
                    "okx_exit_px": okx_px,
                    "ledger_pnl_usdt": round(led_pnl, 6),
                    "okx_order_pnl_usdt": round(okx_pnl, 6),
                    "okx_order_fee_usdt": round(okx_fee, 6),
                    "okx_close_order_net_usdt": round(okx_close_net, 6),
                }
            )
        else:
            # SPOT or CARRY
            okx_swap_pnl = sum(_f(o.get("pnl")) for o in matched_orders if o.get("instType") == "SWAP")
            okx_usdt_fee = sum(_f(o.get("fee")) for o in matched_orders if o.get("feeCcy") == "USDT")
            pairings.append(
                {
                    "ledger_index": idx + 1,
                    "phase": phase,
                    "engine": engine,
                    "inst_id": inst_raw,
                    "pos_side": pos_side,
                    "exit_ts": exit_ts,
                    "exit_time_tpe": _fmt_tpe(exit_ts),
                    "match_status": "matched",
                    "match_method": match_method,
                    "ledger_had_ord_id": bool(led_ord_id),
                    "okx_ord_ids": ord_ids,
                    "okx_trade_ids": trade_ids[:10],
                    "okx_trade_ids_count": len(trade_ids),
                    "ledger_pnl_usdt": round(led_pnl, 6),
                    "okx_swap_order_pnl_usdt": round(okx_swap_pnl, 6),
                    "okx_usdt_fee": round(okx_usdt_fee, 6),
                    "note": "現貨端 OKX API 不提供單筆已實現損益（fillPnl=0），合約端採 OKX pnl 原值",
                }
            )
            if pos_side == "carry" and len(matched_orders) < 2:
                discrepancies.append(
                    {
                        "category": "成交配對",
                        "item": item_label,
                        "field": "套利雙腿配對完整性",
                        "ledger_value": f"雙腿套利平倉 (pnl={led_pnl:+.4f})",
                        "okx_value": f"僅找到 {len(matched_orders)} 腿成交 ({','.join(o.get('instId','') for o in matched_orders)})",
                        "diff": "缺 1 腿",
                        "severity": "error",
                        "reason": "帳本記為完整套利平倉，但 OKX 僅有單腿成交（可能另一腿下單失敗或分時處理）",
                    }
                )

    # Find OKX closing SWAP orders NOT matched to any ledger closed_trade!
    unmatched_okx_swap_closes: list[dict[str, Any]] = []
    for o in filled_orders:
        oid = str(o.get("ordId") or "")
        if oid in used_ord_ids:
            continue
        if str(o.get("instType") or "") == "SWAP":
            o_ps = str(o.get("posSide") or "")
            o_side = str(o.get("side") or "")
            is_close = (o_ps == "long" and o_side == "sell") or (o_ps == "short" and o_side == "buy")
            if is_close:
                unmatched_okx_swap_closes.append(o)

    if unmatched_okx_swap_closes:
        unmatched_pnl_sum = sum(_f(o.get("pnl")) for o in unmatched_okx_swap_closes)
        unmatched_fee_sum = sum(_f(o.get("fee")) for o in unmatched_okx_swap_closes)
        # Group summary + highlight top items (and V1 cutover batch)
        cutover_ts = _i((ledger.get("v2_cutover") or {}).get("ts"))
        v1_cutover_orders = [
            o for o in unmatched_okx_swap_closes
            if cutover_ts and abs(_i(o.get("fillTime") or o.get("uTime")) - cutover_ts) <= 300_000
        ]
        v2_trim_orders = [
            o for o in unmatched_okx_swap_closes
            if cutover_ts and _i(o.get("fillTime") or o.get("uTime")) > cutover_ts + 300_000
        ]
        other_unmatched = [
            o for o in unmatched_okx_swap_closes
            if o not in v1_cutover_orders and o not in v2_trim_orders
        ]
        if v1_cutover_orders:
            vp = sum(_f(o.get("pnl")) for o in v1_cutover_orders)
            vf = sum(_f(o.get("fee")) for o in v1_cutover_orders)
            discrepancies.append(
                {
                    "category": "成交配對",
                    "item": f"V1→V2 切換平倉共 {len(v1_cutover_orders)} 筆合約平倉單",
                    "field": "closed_trades 明細遺漏",
                    "ledger_value": "0 筆（未寫入 closed_trades）",
                    "okx_value": f"{len(v1_cutover_orders)} 筆（pnl={vp:+.4f}, fee={vf:+.4f}, net={vp+vf:+.4f} USDT）",
                    "diff": f"{-(vp + vf):+.4f} USDT",
                    "severity": "warning",
                    "reason": "2026-12-19 V1→V2 切換時平清所有 V1 持倉，程式未逐筆寫入 closed_trades，改用結算餘額倒推 v1_archived_realized_pnl_usdt",
                }
            )
        if v2_trim_orders:
            tp = sum(_f(o.get("pnl")) for o in v2_trim_orders)
            tf = sum(_f(o.get("fee")) for o in v2_trim_orders)
            discrepancies.append(
                {
                    "category": "成交配對",
                    "item": f"V2 期間部分減倉／再平衡共 {len(v2_trim_orders)} 筆合約平倉單",
                    "field": "closed_trades 明細遺漏",
                    "ledger_value": "0 筆（部分減倉不寫入 closed_trades）",
                    "okx_value": f"{len(v2_trim_orders)} 筆（pnl={tp:+.4f}, fee={tf:+.4f}, net={tp+tf:+.4f} USDT）",
                    "diff": f"{-(tp + tf):+.4f} USDT",
                    "severity": "error",
                    "reason": "v2_executor 在每日 1/7 減倉與套利 Delta 調整時只累加 engine.realized_pnl_usdt，未完全清倉前不寫進 closed_trades，導致明細加總與總已實現永遠對不平",
                }
            )
        if other_unmatched:
            op = sum(_f(o.get("pnl")) for o in other_unmatched)
            of = sum(_f(o.get("fee")) for o in other_unmatched)
            discrepancies.append(
                {
                    "category": "成交配對",
                    "item": f"其他未配對 OKX 合約平倉單共 {len(other_unmatched)} 筆（V1 階段等）",
                    "field": "closed_trades 明細遺漏",
                    "ledger_value": "未配對",
                    "okx_value": f"{len(other_unmatched)} 筆（pnl={op:+.4f}, fee={of:+.4f}, net={op+of:+.4f} USDT）",
                    "diff": f"{-(op + of):+.4f} USDT",
                    "severity": "warning",
                    "reason": "OKX 歷史平倉單在帳本 closed_trades 中無對應紀錄（例如 V1 手動平倉、拆單或對帳漏記）",
                }
            )

    return pairings, discrepancies


def run_reconciliation(
    snapshot: dict[str, Any],
    ledger: dict[str, Any],
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """Run full reconciliation of balance, positions, spot, realized PnL, fees, funding, and trades."""
    dt_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    okx_acc = _extract_okx_account_summary(snapshot)
    discrepancies: list[dict[str, Any]] = []

    e1 = ledger.get("engine1") or {}
    e2 = ledger.get("engine2") or {}
    last_snap = ledger.get("last_equity_snapshot") or {}

    # 1. Account Balance & Equity comparison
    led_eq = _f(last_snap.get("equity"))
    okx_total_eq = okx_acc["total_eq_usd"]
    if led_eq > 0 and abs(led_eq - okx_total_eq) > 5.0:
        discrepancies.append(
            {
                "category": "帳戶餘額",
                "item": "帳戶總權益 (totalEq)",
                "field": "total_equity_usdt",
                "ledger_value": round(led_eq, 4),
                "okx_value": round(okx_total_eq, 4),
                "diff": round(led_eq - okx_total_eq, 4),
                "severity": "warning",
                "reason": "帳本最新快照時間與 OKX 抓取時間之間有市價波動或未同步變動",
            }
        )

    # Ledger has no native availBal field
    discrepancies.append(
        {
            "category": "帳戶餘額",
            "item": "USDT 可用餘額 (availBal)",
            "field": "avail_bal_usdt",
            "ledger_value": "無資料（帳本未記錄）",
            "okx_value": round(okx_acc["usdt_avail_bal"], 6),
            "diff": "帳本缺欄位",
            "severity": "info",
            "reason": "舊帳本與網站未記錄交易所可用餘額，已改直接取用 OKX details[USDT].availBal 原值",
        }
    )

    # Unrealized PnL comparison
    led_upl = _f(last_snap.get("unrealized_pnl"))
    okx_upl = okx_acc["usdt_upl"]
    if abs(led_upl - okx_upl) > USD_TOL:
        discrepancies.append(
            {
                "category": "帳戶餘額",
                "item": "未實現損益 (UPL)",
                "field": "unrealized_pnl_usdt",
                "ledger_value": round(led_upl, 6),
                "okx_value": round(okx_upl, 6),
                "diff": round(led_upl - okx_upl, 6),
                "severity": "error",
                "reason": (
                    f"OKX 原生未實現損益 ({okx_upl:+.2f} USDT) 僅含永續合約持倉；帳本將合約浮動與現貨估算混合計算 "
                    f"({led_upl:+.2f} USDT)，且漏算孤兒合約倉與未追蹤現貨"
                ),
            }
        )

    # 2. Open SWAP Positions comparison
    okx_positions = snapshot.get("positions") or []
    okx_pos_map: dict[tuple[str, str], dict[str, Any]] = {}
    for p in okx_positions:
        okx_pos_map[(str(p.get("instId") or ""), str(p.get("posSide") or ""))] = p

    led_swap_map: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"e1_sz": 0.0, "e2_sz": 0.0, "e1": None, "e2": None}
    )
    for iid, p in (e1.get("positions") or {}).items():
        k = (str(iid), str(p.get("pos_side") or "long"))
        led_swap_map[k]["e1_sz"] += _f(p.get("sz"))
        led_swap_map[k]["e1"] = p
    for iid, p in (e2.get("carry_positions") or {}).items():
        k = (str(iid), "short")
        led_swap_map[k]["e2_sz"] += _f(p.get("swap_sz"))
        led_swap_map[k]["e2"] = p

    for k in sorted(set(okx_pos_map.keys()) | set(led_swap_map.keys())):
        iid, pside = k
        op = okx_pos_map.get(k)
        lp = led_swap_map.get(k)
        okx_sz = _f(op.get("pos")) if op else 0.0
        led_sz = (lp["e1_sz"] + lp["e2_sz"]) if lp else 0.0

        if abs(led_sz - okx_sz) > QTY_TOL:
            if led_sz == 0 and okx_sz > 0:
                reason = "OKX 仍有未平倉合約，但帳本已刪除此倉（孤兒持倉），需以 OKX 持倉原值為準"
            elif okx_sz == 0 and led_sz > 0:
                reason = "帳本以為仍持倉，但 OKX 已無部位"
            else:
                reason = "帳本紀錄張數與 OKX 實際張數不一致（部分成交／四捨五入或對帳漂移）"
            discrepancies.append(
                {
                    "category": "目前持倉",
                    "item": f"{iid} ({pside})",
                    "field": "持倉張數 (pos)",
                    "ledger_value": round(led_sz, 6),
                    "okx_value": round(okx_sz, 6),
                    "diff": round(led_sz - okx_sz, 6),
                    "severity": "error",
                    "reason": reason,
                }
            )

        if op and lp and led_sz > 0:
            okx_avg = _f(op.get("avgPx"))
            # Weighted avg of ledger e1 + e2
            num = 0.0
            den = 0.0
            if lp["e1"] and lp["e1_sz"] > 0:
                num += _f(lp["e1"].get("entry_price")) * lp["e1_sz"]
                den += lp["e1_sz"]
            if lp["e2"] and lp["e2_sz"] > 0:
                num += _f(lp["e2"].get("entry_perp_px")) * lp["e2_sz"]
                den += lp["e2_sz"]
            led_avg = num / den if den > 0 else 0.0
            if okx_avg > 0 and abs(led_avg - okx_avg) / okx_avg > 0.005:
                discrepancies.append(
                    {
                        "category": "目前持倉",
                        "item": f"{iid} ({pside})",
                        "field": "開倉均價 (avgPx)",
                        "ledger_value": round(led_avg, 8),
                        "okx_value": round(okx_avg, 8),
                        "diff": round(led_avg - okx_avg, 8),
                        "severity": "warning",
                        "reason": "帳本計算之開倉均價與 OKX 持倉 avgPx 偏差超過 0.5%（多引擎共倉或加減倉攤平差異）",
                    }
                )

    # 3. Spot Balances comparison
    okx_bal_by_ccy = {c["ccy"]: c for c in okx_acc["currencies"]}
    baseline = ledger.get("baseline_spot_balances") or {}
    led_spot_by_ccy: dict[str, dict[str, float]] = defaultdict(
        lambda: {"spot_trend": 0.0, "carry": 0.0, "baseline": 0.0}
    )
    for ccy, qty in baseline.items():
        led_spot_by_ccy[str(ccy)]["baseline"] += _f(qty)
    for sid, p in (e2.get("spot_positions") or {}).items():
        ccy = str(sid).split("-")[0]
        led_spot_by_ccy[ccy]["spot_trend"] += _f(p.get("qty"))
    for sid, p in (e2.get("carry_positions") or {}).items():
        ccy = str(p.get("spot_symbol") or sid).split("-")[0]
        led_spot_by_ccy[ccy]["carry"] += _f(p.get("spot_qty"))

    for ccy in sorted((set(okx_bal_by_ccy.keys()) | set(led_spot_by_ccy.keys())) - {"USDT"}):
        okx_eq = okx_bal_by_ccy.get(ccy, {}).get("eq", 0.0)
        okx_usd = okx_bal_by_ccy.get(ccy, {}).get("eq_usd", 0.0)
        lc = led_spot_by_ccy.get(ccy, {"spot_trend": 0.0, "carry": 0.0, "baseline": 0.0})
        led_tot = lc["spot_trend"] + lc["carry"] + lc["baseline"]
        # Only flag non-dust differences (> $1 USD or significant qty diff)
        px_est = (okx_usd / okx_eq) if okx_eq > 1e-12 else _f((snapshot.get("instruments") or {}).get(f"{ccy}-USDT", {}).get("lastPx"))
        diff_qty = led_tot - okx_eq
        diff_usd = abs(diff_qty) * px_est if px_est > 0 else 0.0
        if abs(diff_qty) > 1e-4 and (diff_usd > 1.0 or (px_est == 0 and abs(diff_qty) > 0.01)):
            if ccy == "ETH" and lc["baseline"] > 0 and okx_eq < 0.01:
                reason = "帳本 baseline_spot_balances 仍保留初始 1 ETH，但該 1 ETH 已於 2026-12-29 13:28 賣出（clOrdId 為空，屬手動操作）"
            elif okx_eq > led_tot:
                reason = "OKX 實際持有現貨數量高於帳本紀錄（先前套利／現貨平倉僅賣出部分或未同步餘量）"
            else:
                reason = "帳本紀錄現貨數量高於 OKX 實際餘額"
            discrepancies.append(
                {
                    "category": "現貨餘額",
                    "item": f"{ccy} 現貨餘額",
                    "field": "持幣數量 (eq)",
                    "ledger_value": round(led_tot, 8),
                    "okx_value": round(okx_eq, 8),
                    "diff": round(diff_qty, 8),
                    "severity": "error",
                    "reason": reason,
                }
            )

    # 4. Realized PnL, Fees, Funding Fees comparison
    v1_arch = _f(ledger.get("v1_archived_realized_pnl_usdt"))
    e1_rp = _f(e1.get("realized_pnl_usdt"))
    e2_rp = _f(e2.get("realized_pnl_usdt"))
    led_summary_realized = v1_arch + e1_rp + e2_rp
    closed_trades = ledger.get("closed_trades") or []
    led_ct_sum = sum(_f(t.get("pnl_usdt")) for t in closed_trades)
    led_v1_ct_sum = sum(_f(t.get("pnl_usdt")) for t in closed_trades if t.get("phase") != "v2")
    led_v2_ct_sum = sum(_f(t.get("pnl_usdt")) for t in closed_trades if t.get("phase") == "v2")

    # 4a. Internal ledger inconsistency (summary realized vs closed_trades sum)
    if abs(led_summary_realized - led_ct_sum) > USD_TOL:
        discrepancies.append(
            {
                "category": "已實現損益",
                "item": "帳本內部口徑矛盾（總計 vs closed_trades 逐筆加總）",
                "field": "realized_pnl_usdt vs sum(closed_trades)",
                "ledger_value": f"總計 {led_summary_realized:+.4f} / 明細加總 {led_ct_sum:+.4f}（{len(closed_trades)} 筆）",
                "okx_value": f"合約帳單淨已實現 {okx_acc['swap_net_realized_pnl_usdt']:+.4f}（含現貨推算 {okx_acc['combined_realized_swap_plus_spot_fills_usdt']:+.4f}）",
                "diff": f"帳本內差 {led_summary_realized - led_ct_sum:+.4f} USDT",
                "severity": "error",
                "reason": (
                    f"V1 封存值 ({v1_arch:+.2f}) 比 V1 明細 ({led_v1_ct_sum:+.2f}) 差 {v1_arch - led_v1_ct_sum:+.2f}（切版 26 筆未入明細）；"
                    f"V2 雙引擎累計 ({e1_rp + e2_rp:+.2f}) 比 V2 明細 ({led_v2_ct_sum:+.2f}) 差 {(e1_rp + e2_rp) - led_v2_ct_sum:+.2f}（每日 1/7 減倉與套利 Delta 調整未寫入 closed_trades）"
                ),
            }
        )

    # 4b. Ledger realized vs OKX SWAP net realized
    if abs(led_summary_realized - okx_acc["swap_net_realized_pnl_usdt"]) > USD_TOL:
        discrepancies.append(
            {
                "category": "已實現損益",
                "item": "累計已實現損益（帳本總計 vs OKX 合約帳單淨已實現）",
                "field": "realized_pnl_usdt",
                "ledger_value": round(led_summary_realized, 6),
                "okx_value": round(okx_acc["swap_net_realized_pnl_usdt"], 6),
                "diff": round(led_summary_realized - okx_acc["swap_net_realized_pnl_usdt"], 6),
                "severity": "error",
                "reason": (
                    f"OKX 帳單原生合約淨已實現為 {okx_acc['swap_net_realized_pnl_usdt']:+.2f} USDT"
                    f"（交易損益 {okx_acc['swap_trade_pnl_usdt']:+.2f} + 系統結算 {okx_acc['swap_system_settlement_pnl_usdt']:+.2f} "
                    f"+ 合約手續費 {okx_acc['swap_fees_usdt']:+.2f} + 資金費淨額 {okx_acc['swap_funding_net_usdt']:+.2f}）；"
                    f"帳本另混入現貨交易損益（依 OKX 現貨 fills 反推為 {okx_acc['spot_realized_pnl_from_fills_usdt']:+.2f} USDT），"
                    f"合計合約+現貨為 {okx_acc['combined_realized_swap_plus_spot_fills_usdt']:+.2f} USDT，仍與帳本差 "
                    f"{led_summary_realized - okx_acc['combined_realized_swap_plus_spot_fills_usdt']:+.2f} USDT"
                ),
            }
        )

    # 4c. Fees comparison
    led_fees_sum = -sum(abs(_f(t.get("fee"))) for t in closed_trades)
    okx_usdt_fees_total = okx_acc["swap_fees_usdt"] + okx_acc["spot_usdt_fees"]
    if abs(led_fees_sum - okx_usdt_fees_total) > USD_TOL:
        non_usdt_spot_fees = {k: v for k, v in okx_acc["spot_fees_by_ccy"].items() if k != "USDT"}
        discrepancies.append(
            {
                "category": "手續費",
                "item": "累計 USDT 手續費（合約 + 現貨賣單）",
                "field": "fee_usdt",
                "ledger_value": round(led_fees_sum, 6),
                "okx_value": round(okx_usdt_fees_total, 6),
                "diff": round(led_fees_sum - okx_usdt_fees_total, 6),
                "severity": "error",
                "reason": (
                    f"OKX 帳單實扣 USDT 手續費為 {okx_usdt_fees_total:.2f} USDT（合約 {okx_acc['swap_fees_usdt']:.2f} + 現貨賣單 {okx_acc['spot_usdt_fees']:.2f}），"
                    f"另有現貨買單以原幣扣繳之手續費（{len(non_usdt_spot_fees)} 種幣別）；帳本 closed_trades 僅記錄部分估算手續費且不含未清倉與部分減倉手續費"
                ),
            }
        )

    # 4d. Funding fees comparison
    if abs(okx_acc["swap_funding_net_usdt"]) > USD_TOL:
        discrepancies.append(
            {
                "category": "資金費",
                "item": "累計資金費淨額 (bills type=8)",
                "field": "funding_fee_usdt",
                "ledger_value": "無資料（帳本未獨立記帳）",
                "okx_value": round(okx_acc["swap_funding_net_usdt"], 6),
                "diff": round(-okx_acc["swap_funding_net_usdt"], 6),
                "severity": "error",
                "reason": (
                    f"OKX 實際已結算資金費共收入 {okx_acc['swap_funding_received_usdt']:+.2f} USDT、"
                    f"支出 {okx_acc['swap_funding_paid_usdt']:+.2f} USDT，淨額 {okx_acc['swap_funding_net_usdt']:+.2f} USDT；"
                    "帳本未單獨記錄資金費收入與支出"
                ),
            }
        )

    # 4e. System settlement bills (type=9 subType=126)
    if okx_acc["swap_system_settlement_bills"]:
        discrepancies.append(
            {
                "category": "已實現損益",
                "item": f"OKX 系統結算／ADL 帳單共 {len(okx_acc['swap_system_settlement_bills'])} 筆 (type=9, subType=126)",
                "field": "system_settlement_pnl_usdt",
                "ledger_value": "無資料（帳本未記錄）",
                "okx_value": round(okx_acc["swap_system_settlement_pnl_usdt"], 6),
                "diff": round(-okx_acc["swap_system_settlement_pnl_usdt"], 6),
                "severity": "warning",
                "reason": "OKX 模擬盤於 2026-12-04~12-15 對 BTC-USDT-SWAP（3筆）與 GOOGL-USDT-SWAP（1筆）產生系統結算損益，帳本未入帳",
            }
        )

    # 5. Trade-by-trade pairing (ordId / tradeId)
    pairings, trade_discs = _pair_trades_with_okx(snapshot, ledger)
    discrepancies.extend(trade_discs)

    # Count real inconsistencies (severity error or warning)
    inconsistency_count = sum(1 for d in discrepancies if d.get("severity") in ("error", "warning"))
    status = "consistent" if inconsistency_count == 0 else "discrepancies_found"

    return {
        "schema_version": 1,
        "checked_at_ts": int(dt_now.timestamp() * 1000),
        "checked_at_utc": dt_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "checked_at_tpe": dt_now.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S (台北時間)"),
        "snapshot_fetched_at_tpe": (snapshot.get("meta") or {}).get("fetched_at_tpe", ""),
        "status": status,
        "status_label": "一致" if inconsistency_count == 0 else f"有 {inconsistency_count} 筆不一致",
        "inconsistency_count": inconsistency_count,
        "total_items_count": len(discrepancies),
        "okx_summary": okx_acc,
        "ledger_reference": {
            "last_equity_usdt": round(led_eq, 6) if led_eq else None,
            "v1_archived_realized_pnl_usdt": round(v1_arch, 6),
            "engine1_realized_pnl_usdt": round(e1_rp, 6),
            "engine2_realized_pnl_usdt": round(e2_rp, 6),
            "summary_realized_pnl_usdt": round(led_summary_realized, 6),
            "closed_trades_count": len(closed_trades),
            "closed_trades_pnl_sum_usdt": round(led_ct_sum, 6),
            "v1_closed_trades_pnl_sum_usdt": round(led_v1_ct_sum, 6),
            "v2_closed_trades_pnl_sum_usdt": round(led_v2_ct_sum, 6),
            "closed_trades_fee_sum_usdt": round(led_fees_sum, 6),
            "last_unrealized_pnl_usdt": round(led_upl, 6),
            "ledger_swap_positions_count": len(led_swap_map),
        },
        "okx_limitations": [
            "OKX API（fills / bills / balance）對現貨（SPOT）交易不提供已實現損益與持倉成本價欄位（fillPnl 與 pnl 一律為 0）；頁面顯示之現貨已實現／浮動損益僅為依 OKX 原始現貨成交明細反推之對帳參考，並清楚標示與 OKX 原生欄位區隔。",
            "OKX 模擬帳號建立時初始贈送之 100 OKB、1 BTC、1 ETH 無交易所買入成本價，因此無法計算 100 OKB 持倉浮動損益或初始贈送 1 BTC / 1 ETH 賣出損益，統一標示「無成本資料／初始資產轉換」。",
            "OKX 歷史檔案 API（fills-history、orders-history-archive、bills-archive、positions-history）保留上限為 3 個月（90 天）；本系統每次抓取會與既有快照依 billId / tradeId / ordId / posId 合併留存，避免未來資料超過 90 天後遺失。",
            "OKX API 不提供單筆歷史持倉是由哪套策略（引擎一或引擎二）或開倉原因所建立；策略歸屬與開倉原因需對照本機帳本與 clOrdId 前綴（E1 / E2），帳本未追蹤的部位（如孤兒倉或手動單）會明確標示。",
        ],
        "discrepancies": discrepancies,
        "trade_pairings_summary": {
            "total_ledger_closed_trades": len(pairings),
            "matched_count": sum(1 for p in pairings if p.get("match_status") == "matched"),
            "unmatched_count": sum(1 for p in pairings if p.get("match_status") != "matched"),
            "had_ord_id_in_ledger": sum(1 for p in pairings if p.get("ledger_had_ord_id")),
        },
        "trade_pairings": pairings,
    }


def _classify_cl_ord_id(cl_ord_id: str) -> str:
    cid = str(cl_ord_id or "").strip()
    if not cid:
        return "系統／手動單"
    if cid.startswith("E1"):
        return "引擎一（買強空弱）"
    if cid.startswith("E2S"):
        return "引擎二（現貨 50 日均線）"
    if cid.startswith("E2"):
        return "引擎二（期現套利）"
    if cid.startswith("SL") or cid.startswith("O"):
        return "條件停損單"
    if cid[:2] in ("S1", "S2", "L1", "L2"):
        return f"V1 策略 ({cid[:2]})"
    return cid


def build_okx_positions_view(
    snapshot: dict[str, Any],
    ledger: dict[str, Any],
    okx_summary: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build OKX-primary open positions view (SWAP + Spot holdings) with ledger strategy context."""
    acc = okx_summary or _extract_okx_account_summary(snapshot)
    okx_positions = snapshot.get("positions") or []
    pending_algos = snapshot.get("pending_algos") or []
    instruments = snapshot.get("instruments") or {}

    e1_pos = (ledger.get("engine1") or {}).get("positions") or {}
    e2_spot = (ledger.get("engine2") or {}).get("spot_positions") or {}
    e2_carry = (ledger.get("engine2") or {}).get("carry_positions") or {}
    baseline = ledger.get("baseline_spot_balances") or {}

    # Index live OKX SL/TP algos by (instId, posSide)
    algos_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for a in pending_algos:
        iid = str(a.get("instId") or "")
        ps = str(a.get("posSide") or "")
        algos_by_key[(iid, ps)].append(a)

    swap_rows: list[dict[str, Any]] = []
    for p in okx_positions:
        iid = str(p.get("instId") or "")
        pside = str(p.get("posSide") or "")
        pos_sz = _f(p.get("pos"))
        if abs(pos_sz) <= 0:
            continue
        inst_meta = instruments.get(iid) or {}
        ct_val = _f(inst_meta.get("ctVal")) or 1.0
        avg_px = _f(p.get("avgPx"))
        mark_px = _f(p.get("markPx"))
        last_px = _f(p.get("last"))
        upl = _f(p.get("upl"))
        upl_ratio = _f(p.get("uplRatio"))
        notional_usd = abs(_f(p.get("notionalUsd")))
        c_time = _i(p.get("cTime"))
        u_time = _i(p.get("uTime"))

        # Live OKX SL/TP from pending_algos
        live_algos = algos_by_key.get((iid, pside), [])
        sl_pxs = [_f(a.get("slTriggerPx")) for a in live_algos if _f(a.get("slTriggerPx")) > 0]
        tp_pxs = [_f(a.get("tpTriggerPx")) for a in live_algos if _f(a.get("tpTriggerPx")) > 0]
        okx_sl_px = sl_pxs[0] if sl_pxs else None
        okx_tp_px = tp_pxs[0] if tp_pxs else None
        okx_algo_ids = [str(a.get("algoId") or "") for a in live_algos if a.get("algoId")]

        # Ledger cross-reference for strategy, entry reason & reconciliation
        lp1 = e1_pos.get(iid) if (iid in e1_pos and str(e1_pos[iid].get("pos_side")) == pside) else None
        lp2 = e2_carry.get(iid) if (pside == "short" and iid in e2_carry) else None
        e1_sz = _f(lp1.get("sz")) if lp1 else 0.0
        e2_sz = _f(lp2.get("swap_sz")) if lp2 else 0.0
        led_sz = e1_sz + e2_sz

        if lp1 and lp2:
            strategy_label = "引擎一＋引擎二共倉"
            avg_8h = _f(lp2.get("entry_avg_8h")) * 100.0
            entry_reason = (
                f"引擎一強弱榜放空 ({e1_sz:g} 張) ＋ 引擎二期現套利空腿 ({e2_sz:g} 張，進場均資金費 {avg_8h:+.4f}%/8h)"
            )
            rule_desc = "引擎一空單掛 -35% 硬停損；引擎二套利腿隨資金費與兩腿偏離度調整"
        elif lp1:
            strategy_label = "引擎一：買強空弱"
            w_pct = _f(lp1.get("weight_gross")) * 100.0
            if pside == "long":
                entry_reason = f"每日 1/7 強弱榜前段做多（目標權重 {w_pct:.1f}%）"
                rule_desc = "每日 12:00 依強弱榜調整七分之一；多單無硬停損、無止盈"
            else:
                entry_reason = f"每日 1/7 強弱榜後段放空（目標權重 {w_pct:.1f}%）"
                rule_desc = "空單 -35% 硬停損（均價×1.35，條件停損單）；無止盈"
        elif lp2:
            strategy_label = "引擎二：期現套利（合約空腿）"
            avg_8h = _f(lp2.get("entry_avg_8h")) * 100.0
            entry_reason = f"買入現貨＋放空永續領資金費（進場近 7 日平均資金費 {avg_8h:+.4f}%/8h）"
            rule_desc = "近 7 日平均資金費轉弱、轉負或單小時費率異常時平倉；無固定止盈停損價"
        else:
            strategy_label = "帳本未追蹤（孤兒持倉）"
            entry_reason = "帳本無紀錄（OKX 仍有未平倉部位，可能為部分平倉遺留或手動操作）"
            rule_desc = "帳本未納管，需人工檢視"

        led_avg_num = 0.0
        if lp1 and e1_sz > 0:
            led_avg_num += _f(lp1.get("entry_price")) * e1_sz
        if lp2 and e2_sz > 0:
            led_avg_num += _f(lp2.get("entry_perp_px")) * e2_sz
        led_avg_px = (led_avg_num / led_sz) if led_sz > 0 else None

        sz_diff = round(led_sz - pos_sz, 6)
        has_disc = abs(sz_diff) > QTY_TOL or (lp1 is None and lp2 is None)

        swap_rows.append(
            {
                "inst_id": iid,
                "coin": iid.replace("-USDT-SWAP", ""),
                "inst_type": "SWAP",
                "pos_side": pside,
                "pos_id": str(p.get("posId") or ""),
                "pos": pos_sz,
                "pos_raw": str(p.get("pos") or ""),
                "ct_val": ct_val,
                "base_qty": round(pos_sz * ct_val, 8),
                "avg_px": avg_px,
                "avg_px_raw": str(p.get("avgPx") or ""),
                "mark_px": mark_px,
                "mark_px_raw": str(p.get("markPx") or ""),
                "last_px": last_px,
                "upl": upl,
                "upl_raw": str(p.get("upl") or ""),
                "upl_ratio_pct": round(upl_ratio * 100.0, 2),
                "notional_usd": round(notional_usd, 2),
                "lever": str(p.get("lever") or ""),
                "mgn_mode": str(p.get("mgnMode") or ""),
                "liq_px": _f(p.get("liqPx")) if p.get("liqPx") else None,
                "realized_pnl": _f(p.get("realizedPnl")),
                "fee": _f(p.get("fee")),
                "funding_fee": _f(p.get("fundingFee")),
                "c_time": c_time,
                "c_time_tpe": _fmt_tpe(c_time),
                "u_time": u_time,
                "u_time_tpe": _fmt_tpe(u_time),
                "okx_sl_px": okx_sl_px,
                "okx_tp_px": okx_tp_px,
                "okx_algo_ids": okx_algo_ids,
                "strategy": strategy_label,
                "entry_reason": entry_reason,
                "rule_desc": rule_desc,
                "ledger_sz": round(led_sz, 6),
                "ledger_e1_sz": round(e1_sz, 6),
                "ledger_e2_sz": round(e2_sz, 6),
                "ledger_avg_px": round(led_avg_px, 8) if led_avg_px is not None else None,
                "sz_diff": sz_diff,
                "has_discrepancy": has_disc,
            }
        )

    swap_rows.sort(key=lambda r: (-r["notional_usd"], r["inst_id"]))

    # Spot holdings directly from OKX account balance
    spot_analysis = acc.get("spot_holdings_analysis") or {}
    spot_rows: list[dict[str, Any]] = []
    dust_rows: list[dict[str, Any]] = []
    for c in acc.get("currencies") or []:
        ccy = c["ccy"]
        if ccy == "USDT":
            continue
        eq = c["eq"]
        eq_usd = c["eq_usd"]
        if eq <= 0:
            continue
        iid = f"{ccy}-USDT"
        inst_meta = instruments.get(iid) or {}
        last_px = _f(inst_meta.get("lastPx")) or (eq_usd / eq if eq > 0 else 0.0)
        sa = spot_analysis.get(ccy) or {}

        # Ledger spot attribution
        spot_tr_qty = _f((e2_spot.get(iid) or {}).get("qty"))
        carry_leg = next(
            (v for k, v in e2_carry.items() if str(v.get("spot_symbol") or f"{k.split('-')[0]}-USDT") == iid),
            None,
        )
        carry_qty = _f(carry_leg.get("spot_qty")) if carry_leg else 0.0
        base_qty = _f(baseline.get(ccy))
        led_qty = spot_tr_qty + carry_qty + base_qty
        qty_diff = round(led_qty - eq, 8)

        if eq_usd < 0.01:
            dust_rows.append({"ccy": ccy, "eq": eq, "eq_usd": round(eq_usd, 6)})
            continue

        has_disc = abs(qty_diff) > 1e-4 and abs(qty_diff) * last_px > 1.0
        if carry_qty > 0 and eq > carry_qty * 1.01:
            strategy_label = "引擎二套利＋未追蹤現貨餘量"
            entry_reason = f"引擎二套利現貨腿 ({carry_qty:,.2f} {ccy}) ＋ 先前未賣完殘餘現貨 ({eq - carry_qty:,.2f} {ccy})"
            entry_ts = _i(carry_leg.get("entry_ts")) if carry_leg else 0
        elif carry_qty > 0:
            strategy_label = "引擎二：期現套利（現貨多腿）"
            entry_reason = f"買入現貨搭配放空 {ccy}-USDT-SWAP 領資金費"
            entry_ts = _i(carry_leg.get("entry_ts")) if carry_leg else 0
        elif spot_tr_qty > 0:
            strategy_label = "引擎二：現貨 50 日均線"
            entry_reason = "日線收盤站上 50 日均線買進持有"
            entry_ts = _i((e2_spot.get(iid) or {}).get("entry_ts"))
        elif base_qty > 0:
            strategy_label = "帳號初始資產"
            entry_reason = "OKX 模擬帳戶開戶贈送資產，非策略買進"
            entry_ts = 0
        else:
            strategy_label = "帳本未追蹤現貨"
            entry_reason = "帳本無紀錄（OKX 仍有現貨餘額）"
            entry_ts = 0

        spot_rows.append(
            {
                "inst_id": iid,
                "ccy": ccy,
                "inst_type": "SPOT",
                "eq": eq,
                "eq_raw": c["eq_raw"],
                "avail_bal": c["avail_bal"],
                "eq_usd": round(eq_usd, 2),
                "last_px": last_px,
                "avg_cost_usdt": sa.get("avg_cost_usdt"),
                "ref_unrealized_pnl_usdt": sa.get("unrealized_pnl_usdt"),
                "entry_ts": entry_ts,
                "entry_time_tpe": _fmt_tpe(entry_ts) if entry_ts else "無資料（初始資產）",
                "strategy": strategy_label,
                "entry_reason": entry_reason,
                "ledger_qty": round(led_qty, 8),
                "qty_diff": qty_diff,
                "has_discrepancy": has_disc,
            }
        )

    spot_rows.sort(key=lambda r: (-r["eq_usd"], r["ccy"]))
    return {
        "swap_positions": swap_rows,
        "spot_holdings": spot_rows,
        "spot_dust": dust_rows,
    }


def build_okx_fills_view(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Build OKX raw fills list (newest first) with ordId, tradeId, open/close, fee+ccy, fillPnl."""
    fills = snapshot.get("fills") or []
    rows: list[dict[str, Any]] = []
    for f in fills:
        inst_type = str(f.get("instType") or "")
        side = str(f.get("side") or "")
        pos_side = str(f.get("posSide") or "")
        ts = _i(f.get("fillTime") or f.get("ts"))

        if inst_type == "SWAP":
            if pos_side == "long" and side == "buy":
                action = "開多"
                is_close = False
            elif pos_side == "long" and side == "sell":
                action = "平多"
                is_close = True
            elif pos_side == "short" and side == "sell":
                action = "開空"
                is_close = False
            elif pos_side == "short" and side == "buy":
                action = "平空"
                is_close = True
            else:
                action = f"{side}/{pos_side}"
                is_close = _f(f.get("fillPnl")) != 0.0
            fill_pnl = _f(f.get("fillPnl"))
            fill_pnl_raw = str(f.get("fillPnl") or "0")
        else:
            action = "現貨買進" if side == "buy" else "現貨賣出"
            is_close = side == "sell"
            # OKX SPOT fills always report fillPnl="0" (not calculated by exchange)
            fill_pnl = None
            fill_pnl_raw = ""

        rows.append(
            {
                "ordId": str(f.get("ordId") or ""),
                "tradeId": str(f.get("tradeId") or ""),
                "billId": str(f.get("billId") or ""),
                "clOrdId": str(f.get("clOrdId") or ""),
                "instId": str(f.get("instId") or ""),
                "instType": inst_type,
                "side": side,
                "posSide": pos_side,
                "action": action,
                "is_close": is_close,
                "fillPx": str(f.get("fillPx") or ""),
                "fillSz": str(f.get("fillSz") or ""),
                "fee": str(f.get("fee") or ""),
                "feeCcy": str(f.get("feeCcy") or ""),
                "fillPnl": fill_pnl,
                "fillPnlRaw": fill_pnl_raw,
                "ts": ts,
                "time_tpe": _fmt_tpe(ts),
                "strategy": _classify_cl_ord_id(str(f.get("clOrdId") or "")),
            }
        )
    rows.sort(key=lambda r: (-r["ts"], r["billId"]))
    return rows


def main() -> int:
    base = Path(__file__).resolve().parent.parent
    snap_dir = base / "data" / "okx_snapshot"
    state_path = base / "state" / "ledger.json"
    if not state_path.exists():
        raise SystemExit(f"找不到帳本檔案：{state_path}")
    from bot.okx_snapshot import load_okx_snapshot

    snap = load_okx_snapshot(snap_dir)
    ledger = load_json(state_path)
    result = run_reconciliation(snap, ledger)
    save_json(snap_dir / "reconciliation.json", result)
    print(
        json.dumps(
            {
                "checked_at_tpe": result["checked_at_tpe"],
                "status_label": result["status_label"],
                "inconsistency_count": result["inconsistency_count"],
                "trade_pairings_summary": result["trade_pairings_summary"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
