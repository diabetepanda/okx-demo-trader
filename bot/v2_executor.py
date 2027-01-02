"""OKX Demo Trading V2 Executor: V1->V2 migration, 4h SL patrol, Engine 1 & Engine 2 live execution."""

from __future__ import annotations

import copy
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional

from bot.engine1_weekly_ls import (
    SHORT_STOP_LOSS_PCT,
    create_initial_engine1_state,
    rebalance_unscaled_1x_reference,
)
from bot.engine2_spot_carry import (
    assert_engine2_margin_utilization,
    create_initial_engine2_state,
    update_unscaled_spot_1x_positions,
)
from bot.ledger import ensure_ledger_accounting_fields, record_cl_ord_id, save_json
from bot.okx_client import OKXAPIError, OKXClient
from bot.sizing import (
    calc_short_stop_loss_price,
    format_price_str,
    format_size_str,
    get_leverage_cap,
    round_size_to_lot,
)

logger = logging.getLogger(__name__)
TAIPEI_TZ = timezone(timedelta(hours=8))


def _decimal_adjust_sz(old_sz: float, delta_sz: float, lot_sz: float) -> float:
    """Exact Decimal size addition/subtraction snapped to lot_sz without IEEE-754 floor drift."""
    d_old = Decimal(f"{float(old_sz):.10f}")
    d_delta = Decimal(f"{float(delta_sz):.10f}")
    d_res = d_old + d_delta
    if d_res <= Decimal("0"):
        return 0.0
    if lot_sz and lot_sz > 0:
        d_lot = Decimal(f"{float(lot_sz):.10f}").normalize()
        if d_lot > 0:
            units = (d_res / d_lot).to_integral_value(rounding=ROUND_HALF_UP)
            return float(max(Decimal("0"), units * d_lot))
    return float(d_res)


def _record_swap_open_fee(ledger: dict[str, Any], ord_id: str, fee_abs: float) -> None:
    """Track SWAP opening order fee (USDT) once per ord_id in ledger['accounting']."""
    fee_val = abs(float(fee_abs or 0.0))
    if fee_val <= 0:
        return
    acc = ensure_ledger_accounting_fields(ledger)
    oid = str(ord_id or "").strip()
    if oid and oid != "DRY_RUN":
        seen: list[str] = ledger.setdefault("recorded_open_fee_ord_ids", [])
        if oid in seen:
            return
        seen.append(oid)
        if len(seen) > 5000:
            ledger["recorded_open_fee_ord_ids"] = seen[-5000:]
    acc["swap_open_fees_usdt"] = round(float(acc.get("swap_open_fees_usdt") or 0.0) - fee_val, 6)
    acc["swap_total_fees_usdt"] = round(
        float(acc.get("swap_open_fees_usdt") or 0.0) + float(acc.get("swap_close_fees_usdt") or 0.0),
        6,
    )


def _append_closed_trade_record(
    ledger: dict[str, Any],
    record: dict[str, Any],
    engine_state: Optional[dict[str, Any]] = None,
    update_engine_realized: bool = True,
) -> bool:
    """Append a closed/partial-close trade record (deduplicated by ord_id+inst_id+pos_side)."""
    oid = str(record.get("ord_id") or "").strip()
    inst_id = str(record.get("inst_id") or "")
    pos_side = str(record.get("pos_side") or "")
    closed_trades = ledger.setdefault("closed_trades", [])
    if oid and oid != "DRY_RUN":
        for existing in closed_trades:
            if (
                str(existing.get("ord_id") or "").strip() == oid
                and str(existing.get("inst_id") or "") == inst_id
                and str(existing.get("pos_side") or "") == pos_side
            ):
                return False
    closed_trades.append(record)
    if update_engine_realized and engine_state is not None:
        engine_state["realized_pnl_usdt"] = round(
            float(engine_state.get("realized_pnl_usdt") or 0.0) + float(record.get("pnl_usdt") or 0.0),
            6,
        )
    return True


def _make_cl_id(prefix: str, inst_id: str, tag: str) -> str:
    coin = inst_id.split("-")[0]
    raw = f"{prefix}{coin}{tag}"
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw)
    return cleaned[:32]


def _extract_all_balances(balance_data: list[dict[str, Any]]) -> tuple[float, float, dict[str, dict[str, float]]]:
    """Return (usdt_eq, usdt_upl, ccy_map) from OKX /account/balance."""
    usdt_eq = 0.0
    usdt_upl = 0.0
    ccy_map: dict[str, dict[str, float]] = {}
    if not balance_data:
        return usdt_eq, usdt_upl, ccy_map
    for d in balance_data[0].get("details", []):
        ccy = str(d.get("ccy") or "")
        if not ccy:
            continue
        eq = float(d.get("eq") or 0.0)
        upl = float(d.get("upl") or 0.0)
        avail = float(d.get("availBal") or d.get("availEq") or d.get("cashBal") or 0.0)
        cash = float(d.get("cashBal") or 0.0)
        frozen = float(d.get("frozenBal") or 0.0)
        eq_usd = float(d.get("eqUsd") or 0.0)
        ccy_map[ccy] = {
            "eq": eq,
            "upl": upl,
            "avail": avail,
            "cash": cash,
            "frozen": frozen,
            "eq_usd": eq_usd,
        }
        if ccy == "USDT":
            usdt_eq = eq
            usdt_upl = upl
    return usdt_eq, usdt_upl, ccy_map


def _fetch_order_trade_ids(
    client: OKXClient,
    inst_id: str,
    ord_id: str,
    inst_type: Optional[str] = None,
) -> list[str]:
    """Best-effort lookup of OKX tradeId(s) for a specific filled ordId."""
    if not ord_id or ord_id == "DRY_RUN":
        return []
    it = inst_type or ("SWAP" if inst_id.endswith("-SWAP") else "SPOT")
    try:
        rows = client.get_fills(inst_type=it, limit=50)
    except Exception:
        return []
    tids: list[str] = []
    for r in rows or []:
        if str(r.get("ordId") or "") == ord_id:
            tid = str(r.get("tradeId") or "").strip()
            if tid and tid not in tids:
                tids.append(tid)
    return tids


def _poll_order_fill(
    client: OKXClient,
    inst_id: str,
    ord_id: str,
    cl_ord_id: Optional[str],
    ref_price: float,
    max_attempts: int = 15,
    sleep_sec: float = 0.8,
) -> dict[str, Any]:
    """Query OKX order fill details with retries until terminal state (filled/canceled).

    OKX Demo market orders can remain partially_filled for several seconds; polling until
    terminal state avoids booking a partial accFillSz while the rest fills later.
    """
    avg_px = ref_price
    filled_sz = 0.0
    fee = 0.0
    fee_signed = 0.0
    fee_ccy = ""
    okx_pnl: Optional[float] = None
    trade_id = ""
    fill_ts = int(datetime.now(timezone.utc).timestamp() * 1000)
    state = ""

    for attempt in range(max_attempts):
        try:
            info = client.get_order(inst_id, ord_id=ord_id or None, cl_ord_id=cl_ord_id)
            if info:
                row = info[0]
                state = str(row.get("state") or "").lower()
                if row.get("ordId"):
                    ord_id = str(row.get("ordId"))
                acc_raw = row.get("accFillSz")
                acc_sz = float(acc_raw) if acc_raw not in (None, "") else 0.0
                if acc_sz > 0:
                    avg_px = float(row.get("avgPx") or ref_price)
                    filled_sz = acc_sz
                    fee_signed = float(row.get("fee") or 0.0)
                    fee = abs(fee_signed)
                    fee_ccy = str(row.get("feeCcy") or "")
                    if row.get("pnl") not in (None, ""):
                        okx_pnl = float(row.get("pnl"))
                    if row.get("tradeId"):
                        trade_id = str(row.get("tradeId"))
                    if row.get("fillTime"):
                        fill_ts = int(row["fillTime"])
                    if state in ("filled", "canceled"):
                        break
                if state == "canceled" and acc_sz <= 0:
                    break
        except OKXAPIError as exc:
            logger.warning("查詢訂單成交詳情失敗 %s %s：%s", inst_id, ord_id, exc)
        if attempt < max_attempts - 1:
            time.sleep(sleep_sec)

    trade_ids: list[str] = []
    if trade_id:
        trade_ids.append(trade_id)
    if filled_sz > 0 and ord_id and ord_id != "DRY_RUN":
        for tid in _fetch_order_trade_ids(client, inst_id, ord_id):
            if tid not in trade_ids:
                trade_ids.append(tid)
    if not trade_id and trade_ids:
        trade_id = trade_ids[0]

    return {
        "ord_id": ord_id,
        "trade_id": trade_id,
        "trade_ids": trade_ids,
        "state": state,
        "filled_sz": filled_sz,
        "avg_px": avg_px,
        "fee": fee,
        "fee_signed": fee_signed,
        "fee_ccy": fee_ccy,
        "okx_pnl": okx_pnl,
        "fill_ts": fill_ts,
    }


def _place_swap_market_order(
    client: OKXClient,
    ledger: dict[str, Any],
    inst_id: str,
    side: str,
    pos_side: str,
    sz: float,
    ref_price: float,
    reduce_only: bool,
    cl_ord_id: str,
    dry_run: bool,
    tag_info: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Send one OKX USDT-SWAP market order (or record DRY_RUN)."""
    sz_str = format_size_str(sz)
    if float(sz_str) <= 0:
        return None

    if dry_run:
        rec = {
            "ts": int(datetime.now(timezone.utc).timestamp() * 1000),
            "inst_id": inst_id,
            "inst_type": "SWAP",
            "side": side,
            "pos_side": pos_side,
            "sz": float(sz_str),
            "ref_price": ref_price,
            "reduce_only": reduce_only,
            "cl_ord_id": cl_ord_id,
            **tag_info,
        }
        ledger.setdefault("dry_run_orders", []).append(rec)
        ledger["dry_run_orders"] = ledger["dry_run_orders"][-300:]
        return {
            "ord_id": "DRY_RUN",
            "trade_id": "",
            "trade_ids": [],
            "state": "filled",
            "filled_sz": float(sz_str),
            "avg_px": ref_price,
            "fee": 0.0,
            "fee_signed": 0.0,
            "fee_ccy": "USDT",
            "okx_pnl": None,
            "fill_ts": rec["ts"],
        }

    body: dict[str, Any] = {
        "instId": inst_id,
        "tdMode": "cross",
        "side": side,
        "posSide": pos_side,
        "ordType": "market",
        "sz": sz_str,
        "clOrdId": cl_ord_id,
    }
    if reduce_only:
        body["reduceOnly"] = True

    res = client.place_order(body)
    ord_id = str(res[0].get("ordId") or "") if res else ""
    record_cl_ord_id(ledger, cl_ord_id)
    return _poll_order_fill(client, inst_id, ord_id, cl_ord_id, ref_price)


def _place_spot_market_order(
    client: OKXClient,
    ledger: dict[str, Any],
    spot_id: str,
    side: str,
    qty: float,
    ref_price: float,
    cl_ord_id: str,
    dry_run: bool,
    tag_info: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Send one OKX SPOT cash market order with tgtCcy='base_ccy' (or record DRY_RUN)."""
    qty_str = format_size_str(qty)
    if float(qty_str) <= 0:
        return None

    if dry_run:
        rec = {
            "ts": int(datetime.now(timezone.utc).timestamp() * 1000),
            "inst_id": spot_id,
            "inst_type": "SPOT",
            "side": side,
            "pos_side": "spot",
            "sz": float(qty_str),
            "ref_price": ref_price,
            "cl_ord_id": cl_ord_id,
            **tag_info,
        }
        ledger.setdefault("dry_run_orders", []).append(rec)
        ledger["dry_run_orders"] = ledger["dry_run_orders"][-300:]
        return {
            "ord_id": "DRY_RUN",
            "trade_id": "",
            "trade_ids": [],
            "state": "filled",
            "filled_sz": float(qty_str),
            "net_base_qty": float(qty_str),
            "avg_px": ref_price,
            "fee": 0.0,
            "fee_signed": 0.0,
            "fee_ccy": "USDT",
            "okx_pnl": None,
            "fill_ts": rec["ts"],
        }

    body: dict[str, Any] = {
        "instId": spot_id,
        "tdMode": "cash",
        "side": side,
        "ordType": "market",
        "tgtCcy": "base_ccy",
        "sz": qty_str,
        "clOrdId": cl_ord_id,
    }
    try:
        res = client.place_order(body)
    except OKXAPIError as exc:
        # Fallback to quote_ccy on SPOT BUY if OKX rejects large base qty (e.g., meme coins)
        if side == "buy" and ref_price > 0 and any(c in str(exc) for c in ("51006", "51121", "51020")):
            quote_amt = round(float(qty_str) * ref_price, 2)
            fallback_cl_id = _make_cl_id("Q", spot_id, cl_ord_id[-12:])
            body_quote = {
                "instId": spot_id,
                "tdMode": "cash",
                "side": "buy",
                "ordType": "market",
                "tgtCcy": "quote_ccy",
                "sz": format_price_str(quote_amt),
                "clOrdId": fallback_cl_id,
            }
            logger.warning("現貨買單 %s 改以 quote_ccy (%.2f USDT) 重送：%s", spot_id, quote_amt, exc)
            res = client.place_order(body_quote)
            cl_ord_id = fallback_cl_id
        else:
            raise
    ord_id = str(res[0].get("ordId") or "") if res else ""
    record_cl_ord_id(ledger, cl_ord_id)
    fill = _poll_order_fill(client, spot_id, ord_id, cl_ord_id, ref_price)
    base_ccy = spot_id.split("-")[0]
    net_qty = float(fill["filled_sz"])
    # On OKX Spot BUY, fees are deducted in base currency
    if side == "buy" and fill.get("fee_ccy") == base_ccy and fill.get("fee", 0.0) > 0:
        net_qty = max(0.0, net_qty - float(fill["fee"]))
    fill["net_base_qty"] = net_qty
    return fill


def _place_spot_sell_with_retry(
    client: OKXClient,
    ledger: dict[str, Any],
    spot_id: str,
    qty: float,
    ref_price: float,
    lot_sz: float,
    cl_prefix: str,
    tag_base: str,
    dry_run: bool,
    tag_info: dict[str, Any],
    max_retries: int = 5,
    sleep_sec: float = 1.0,
) -> list[dict[str, Any]]:
    """Sell Spot quantity at market, retrying if OKX Demo shallow book partially fills & cancels.

    Returns list of individual OKX fills (each with its own ord_id / trade_ids) so every
    order can be booked 1:1 into ledger['closed_trades'].
    """
    fills: list[dict[str, Any]] = []
    remaining = round_size_to_lot(qty, lot_sz) if lot_sz > 0 else float(qty)
    for attempt in range(max_retries):
        if remaining <= 0 or (ref_price > 0 and remaining * ref_price < 5.0 and attempt > 0):
            break
        cl_id = _make_cl_id(cl_prefix, spot_id, f"{tag_base}{attempt}" if attempt > 0 else tag_base)
        fill = _place_spot_market_order(
            client=client,
            ledger=ledger,
            spot_id=spot_id,
            side="sell",
            qty=remaining,
            ref_price=ref_price,
            cl_ord_id=cl_id,
            dry_run=dry_run,
            tag_info=tag_info,
        )
        if not fill or float(fill.get("filled_sz") or 0.0) <= 0:
            break
        fills.append(fill)
        sold_now = float(fill["filled_sz"])
        remaining = _decimal_adjust_sz(remaining, -sold_now, lot_sz)
        if dry_run or remaining <= 0 or (ref_price > 0 and remaining * ref_price < 5.0):
            break
        if str(fill.get("state") or "").lower() == "filled":
            break
        if attempt < max_retries - 1:
            time.sleep(sleep_sec)
    return fills


def ensure_position_mode(client: OKXClient, ledger: dict[str, Any], dry_run: bool) -> bool:
    """Ensure OKX account uses long_short_mode (Hedge Mode)."""
    if ledger.get("position_mode_set"):
        return True
    if dry_run:
        return True
    try:
        client.set_position_mode("long_short_mode")
        ledger["position_mode_set"] = True
        logger.info("已確認 OKX 雙向持倉模式 (long_short_mode)")
        return True
    except OKXAPIError as exc:
        logger.warning("設定 long_short_mode 回傳訊息（若已在該模式可忽略）：%s", exc)
        # OKX returns 59000 if already in mode with open positions; keep proceeding if mode already active
        if "59000" in str(exc):
            return False
        ledger["position_mode_set"] = True
        return True


def _cancel_all_open_orders_and_algos(client: OKXClient) -> dict[str, int]:
    """Cancel ALL pending regular orders and algo orders on SWAP and SPOT."""
    cancelled_orders = 0
    cancelled_algos = 0

    for inst_type in ("SWAP", "SPOT"):
        try:
            pending = client.get_pending_orders(inst_type)
        except OKXAPIError as exc:
            logger.warning("查詢 %s 掛單失敗：%s", inst_type, exc)
            pending = []
        for o in pending:
            inst_id = str(o.get("instId") or "")
            ord_id = str(o.get("ordId") or "")
            if inst_id and ord_id:
                try:
                    client.cancel_order(inst_id, ord_id=ord_id)
                    cancelled_orders += 1
                except OKXAPIError as exc:
                    logger.warning("撤銷掛單失敗 %s %s：%s", inst_id, ord_id, exc)

    for ord_type in ("conditional", "trigger", "oco", "move_order_stop"):
        try:
            algos = client.get_pending_algos(ord_type=ord_type, inst_type="SWAP")
        except OKXAPIError:
            algos = []
        batch: list[dict[str, str]] = []
        for a in algos:
            aid = str(a.get("algoId") or "")
            iid = str(a.get("instId") or "")
            if aid and iid:
                batch.append({"algoId": aid, "instId": iid})
        for i in range(0, len(batch), 10):
            chunk = batch[i : i + 10]
            try:
                client.cancel_algo_orders(chunk)
                cancelled_algos += len(chunk)
            except OKXAPIError as exc:
                logger.warning("批次撤銷條件單失敗 (%s)：%s", ord_type, exc)

    return {"cancelled_orders": cancelled_orders, "cancelled_algos": cancelled_algos}


def migrate_v1_to_v2(
    client: OKXClient,
    ledger: dict[str, Any],
    archive_dir: Path,
    now_utc: datetime,
    dry_run: bool,
    fallback_equity: float = 0.0,
) -> dict[str, Any]:
    """One-time smooth V1 -> V2 cutover:
      1. Cancel ALL pending V1 orders & algo stop-losses on OKX Demo.
      2. Market-close ALL open V1 SWAP positions on OKX Demo.
      3. Read actual settled OKX USDT equity + baseline non-USDT spot balances.
      4. Save V1 ledger & settlement snapshot to `archive/v1/`.
      5. Upgrade ledger in-place to `strategy_version = 'v2'`, preserving full continuous
         `equity_history` and `cash_flows` (NEVER resets TWR), allocating 50% / 50% to Engine 1 & Engine 2.
    """
    now = now_utc.astimezone(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    now_tpe = now.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S (台北時間)")

    v1_snapshot_copy = copy.deepcopy(ledger)
    cancel_stats = {"cancelled_orders": 0, "cancelled_algos": 0}
    closed_v1_positions: list[dict[str, Any]] = []
    baseline_spot: dict[str, float] = {}

    if not dry_run:
        logger.info("開始執行一次性 V1 → V2 平滑切換：撤銷所有舊掛單並平清所有 V1 部位...")
        cancel_stats = _cancel_all_open_orders_and_algos(client)

        # Close all live SWAP positions (up to 2 passes to ensure completely flat)
        for attempt in range(2):
            live_pos = client.get_positions("SWAP")
            open_live = [p for p in live_pos if abs(float(p.get("pos") or 0.0)) > 0]
            if not open_live:
                break
            for p in open_live:
                inst_id = str(p.get("instId") or "")
                raw_pos = float(p.get("pos") or 0.0)
                abs_sz = abs(raw_pos)
                pos_side = str(p.get("posSide") or "")
                mgn_mode = str(p.get("mgnMode") or "cross")
                avg_px = float(p.get("avgPx") or 0.0)
                upl = float(p.get("upl") or 0.0)
                closed_ok = False
                try:
                    client.close_position(
                        inst_id=inst_id,
                        mgn_mode=mgn_mode,
                        pos_side=pos_side if pos_side in ("long", "short") else None,
                        auto_cxl=True,
                    )
                    closed_ok = True
                except OKXAPIError as exc:
                    logger.warning("close_position 失敗 %s %s，改用 reduceOnly 市價平倉：%s", inst_id, pos_side, exc)
                    close_side = "sell" if (pos_side == "long" or (pos_side == "net" and raw_pos > 0)) else "buy"
                    try:
                        body: dict[str, Any] = {
                            "instId": inst_id,
                            "tdMode": mgn_mode,
                            "side": close_side,
                            "ordType": "market",
                            "sz": format_size_str(abs_sz),
                            "reduceOnly": True,
                        }
                        if pos_side in ("long", "short"):
                            body["posSide"] = pos_side
                        client.place_order(body)
                        closed_ok = True
                    except OKXAPIError as exc2:
                        logger.error("V1 部位市價平倉失敗 %s %s：%s", inst_id, pos_side, exc2)

                closed_v1_positions.append(
                    {
                        "inst_id": inst_id,
                        "pos_side": pos_side,
                        "sz": abs_sz,
                        "avg_px": avg_px,
                        "upl_at_close": round(upl, 4),
                        "closed_ok": closed_ok,
                        "pass": attempt + 1,
                    }
                )
            time.sleep(2.0)

        # Read actual settled OKX balance after closing all V1 positions
        bal_data = client.get_balance("")
        settled_usdt_eq, _, ccy_map = _extract_all_balances(bal_data)
        for ccy, info in ccy_map.items():
            if ccy != "USDT" and info["eq"] > 0:
                baseline_spot[ccy] = info["eq"]
    else:
        settled_usdt_eq = fallback_equity
        if settled_usdt_eq <= 0:
            eq_hist = ledger.get("equity_history", [])
            settled_usdt_eq = float(eq_hist[-1]["equity"]) if eq_hist else float(ledger.get("initial_equity_usdt") or 10000.0)
        for p in ledger.get("positions", []):
            closed_v1_positions.append(
                {
                    "inst_id": p.get("inst_id"),
                    "pos_side": p.get("pos_side"),
                    "sz": p.get("sz"),
                    "dry_run_simulated_close": True,
                }
            )

    e1_init = round(settled_usdt_eq * 0.5, 6)
    e2_init = round(settled_usdt_eq - e1_init, 6)

    v1_initial_eq = float(ledger.get("initial_equity_usdt") or settled_usdt_eq)
    net_deposits = sum(float(c.get("amount_usdt") or 0.0) for c in ledger.get("cash_flows", []))
    v1_final_realized = round(settled_usdt_eq - v1_initial_eq - net_deposits, 6)

    settlement_snapshot = {
        "cutover_ts_ms": now_ms,
        "cutover_utc": now_iso,
        "cutover_tpe": now_tpe,
        "dry_run": dry_run,
        "cancelled_orders_count": cancel_stats["cancelled_orders"],
        "cancelled_algos_count": cancel_stats["cancelled_algos"],
        "closed_v1_positions_count": len(closed_v1_positions),
        "closed_v1_positions": closed_v1_positions,
        "v1_initial_equity_usdt": round(v1_initial_eq, 6),
        "v1_net_deposits_usdt": round(net_deposits, 6),
        "settled_equity_usdt": round(settled_usdt_eq, 6),
        "v1_final_realized_pnl_usdt": v1_final_realized,
        "v2_engine1_initial_usdt": e1_init,
        "v2_engine2_initial_usdt": e2_init,
        "baseline_non_usdt_balances": baseline_spot,
    }

    if not dry_run:
        v1_arch_dir = archive_dir / "v1"
        save_json(v1_arch_dir / "v1_ledger_final.json", v1_snapshot_copy)
        save_json(v1_arch_dir / "v1_settlement_snapshot.json", settlement_snapshot)
        logger.info("已封存 V1 結算快照至 %s (結算權益=%.2f USDT)", v1_arch_dir, settled_usdt_eq)

    # Tag existing V1 equity points as phase="v1" without deleting or modifying any history
    eq_hist = ledger.setdefault("equity_history", [])
    for pt in eq_hist:
        pt.setdefault("phase", "v1")
    eq_hist.append(
        {
            "ts": now_ms,
            "equity": round(settled_usdt_eq, 4),
            "phase": "v2",
            "event": "v1_to_v2",
        }
    )

    # Tag old V1 closed trades so V2 history stays clean while preserving archive
    old_trades = ledger.get("closed_trades", [])
    for t in old_trades:
        t.setdefault("phase", "v1")

    ledger["version"] = 2
    ledger["strategy_version"] = "v2"
    ledger["baseline_spot_balances"] = baseline_spot
    ledger["v2_cutover"] = {
        "ts": now_ms,
        "utc": now_iso,
        "time_tpe": now_tpe,
        "settled_equity_usdt": round(settled_usdt_eq, 4),
        "engine1_initial_usdt": round(e1_init, 4),
        "engine2_initial_usdt": round(e2_init, 4),
        "closed_v1_positions_count": len(closed_v1_positions),
    }
    ledger["v1_archived_realized_pnl_usdt"] = v1_final_realized
    ledger["engine1"] = create_initial_engine1_state(e1_init, now_iso)
    ledger["engine2"] = create_initial_engine2_state(e2_init, now_iso)
    # Remove legacy V1 active structures from top level (full copy already archived in archive/v1/)
    ledger["positions"] = []
    ledger.pop("subaccounts", None)
    ledger.pop("last_processed_bar", None)
    ledger["last_equity_snapshot"] = {
        "ts": now_ms,
        "equity": round(settled_usdt_eq, 6),
        "realized_pnl": round(v1_final_realized, 6),
        "unrealized_pnl": 0.0,
    }

    return settlement_snapshot


def place_or_verify_short_sl(
    client: OKXClient,
    pos: dict[str, Any],
    tick_sz: float,
    pending_algos: list[dict[str, Any]],
    dry_run: bool,
    tag_suffix: str,
) -> dict[str, Any]:
    """Ensure Engine 1 SHORT position has an active -35% conditional SL on OKX Demo."""
    inst_id = pos["inst_id"]
    sz = float(pos["sz"])
    entry_px = float(pos["entry_price"])
    sl_px = calc_short_stop_loss_price(entry_px, tick_sz, SHORT_STOP_LOSS_PCT)
    sl_px_str = format_price_str(sl_px)
    pos["stop_loss"] = sl_px

    if dry_run:
        pos["algo_id"] = "DRY_RUN_SL"
        pos["sl_verified"] = True
        return {"status": "dry_run", "inst_id": inst_id, "stop_loss": sl_px, "sz": sz}

    # Check if a matching conditional SL algo order already exists on OKX (exact sz & tight trigger px)
    existing_algo_id = str(pos.get("algo_id") or "")
    px_tol = max(tick_sz * 1.5, sl_px * 0.002)
    stale_algo_ids: list[str] = []
    matched_algo: Optional[dict[str, Any]] = None
    for a in pending_algos:
        if a.get("instId") != inst_id:
            continue
        if str(a.get("posSide") or "") != "short":
            continue
        aid = str(a.get("algoId") or "")
        a_sz = float(a.get("sz") or 0.0)
        a_sl = float(a.get("slTriggerPx") or 0.0)
        if matched_algo is None and abs(a_sz - sz) <= 1e-6 and a_sl > 0 and abs(a_sl - sl_px) <= px_tol:
            matched_algo = a
            continue
        # Track stale Engine 1 conditional SL algos on the same symbol so we never leave duplicates
        a_cl_id = str(a.get("algoClOrdId") or "")
        if aid and (aid == existing_algo_id or a_cl_id.startswith("V2SL")):
            stale_algo_ids.append(aid)

    if matched_algo is not None:
        if stale_algo_ids:
            try:
                client.cancel_algo_orders([{"algoId": aid, "instId": inst_id} for aid in stale_algo_ids])
            except OKXAPIError:
                pass
        pos["algo_id"] = str(matched_algo.get("algoId") or existing_algo_id)
        pos["sl_verified"] = True
        return {
            "status": "verified",
            "inst_id": inst_id,
            "algo_id": pos["algo_id"],
            "stop_loss": float(matched_algo.get("slTriggerPx") or sl_px),
            "sz": float(matched_algo.get("sz") or sz),
        }

    # Cancel stale algo order(s) before placing the updated SL order
    to_cancel_ids = list(dict.fromkeys(([existing_algo_id] if existing_algo_id and existing_algo_id != "DRY_RUN_SL" else []) + stale_algo_ids))
    if to_cancel_ids:
        try:
            client.cancel_algo_orders([{"algoId": aid, "instId": inst_id} for aid in to_cancel_ids])
        except OKXAPIError:
            pass

    algo_cl_id = _make_cl_id("V2SL", inst_id, tag_suffix)
    body = {
        "instId": inst_id,
        "tdMode": "cross",
        "side": "buy",
        "posSide": "short",
        "ordType": "conditional",
        "sz": format_size_str(sz),
        "reduceOnly": True,
        "slTriggerPx": sl_px_str,
        "slOrdPx": "-1",
        "slTriggerPxType": "last",
        "algoClOrdId": algo_cl_id,
    }
    res = client.place_algo_order(body)
    algo_id = str(res[0].get("algoId") or "") if res else ""
    pos["algo_id"] = algo_id
    pos["algo_cl_ord_id"] = algo_cl_id
    pos["sl_verified"] = bool(algo_id)
    logger.info("已掛載引擎一空單 -35%% 硬停損：%s sz=%s 觸發價=%s algoId=%s", inst_id, format_size_str(sz), sl_px_str, algo_id)
    return {"status": "placed", "inst_id": inst_id, "algo_id": algo_id, "stop_loss": sl_px, "sz": sz}


def _resolve_external_exit_detailed(
    inst_id: str,
    pos_side: str,
    pos_sz: float,
    entry_ts: int,
    fills: list[dict[str, Any]],
    pos_history: list[dict[str, Any]],
    own_cl_ids: set[str],
    est_px: float,
    now_ms: int,
) -> dict[str, Any]:
    """Resolve full exit details (px, fee, ts, note, ord_id, trade_ids, okx_pnl) from exchange fills."""
    close_side = "sell" if pos_side == "long" else "buy"
    matched = 0.0
    notional = 0.0
    fee_sum = 0.0
    pnl_sum = 0.0
    has_fill_pnl = False
    last_ts = 0
    ord_ids: list[str] = []
    trade_ids: list[str] = []

    for f in sorted(fills, key=lambda x: int(x.get("fillTime") or x.get("ts") or 0), reverse=True):
        f_ts = int(f.get("fillTime") or f.get("ts") or 0)
        if f.get("instId") != inst_id or f.get("side") != close_side or f_ts < entry_ts:
            continue
        if str(f.get("posSide") or pos_side) not in (pos_side, "net"):
            continue
        if f.get("clOrdId") and str(f["clOrdId"]) in own_cl_ids:
            continue
        px = float(f.get("fillPx") or 0.0)
        need = pos_sz - matched
        if px <= 0 or need <= 1e-9:
            continue
        raw_sz = f.get("fillSz")
        f_sz = float(raw_sz) if raw_sz not in (None, "") else need
        if f_sz <= 0:
            continue
        use = min(f_sz, need)
        ratio = use / f_sz
        matched += use
        notional += use * px
        fee_sum += abs(float(f.get("fee") or 0.0)) * ratio
        if f.get("fillPnl") not in (None, ""):
            pnl_sum += float(f.get("fillPnl") or 0.0) * ratio
            has_fill_pnl = True
        oid = str(f.get("ordId") or "").strip()
        if oid and oid not in ord_ids:
            ord_ids.append(oid)
        tid = str(f.get("tradeId") or "").strip()
        if tid and tid not in trade_ids:
            trade_ids.append(tid)
        last_ts = max(last_ts, f_ts)

    if matched >= pos_sz - 1e-9 and matched > 0:
        return {
            "exit_px": notional / matched,
            "exit_fee": fee_sum,
            "exit_ts": last_ts or now_ms,
            "note": "",
            "ord_id": ord_ids[0] if ord_ids else "",
            "ord_ids": ord_ids,
            "trade_id": trade_ids[0] if trade_ids else "",
            "trade_ids": trade_ids,
            "okx_pnl": pnl_sum if has_fill_pnl else None,
        }

    for h in pos_history:
        if h.get("instId") == inst_id and h.get("posSide") == pos_side and int(h.get("uTime") or 0) >= entry_ts:
            close_px = float(h.get("closeAvgPx") or 0.0)
            if close_px > 0:
                return {
                    "exit_px": close_px,
                    "exit_fee": fee_sum,
                    "exit_ts": int(h.get("uTime") or now_ms),
                    "note": "出場價取自交易所倉位紀錄的平倉均價，出場手續費未完整取得",
                    "ord_id": ord_ids[0] if ord_ids else "",
                    "ord_ids": ord_ids,
                    "trade_id": trade_ids[0] if trade_ids else "",
                    "trade_ids": trade_ids,
                    "okx_pnl": pnl_sum if has_fill_pnl else None,
                }

    if matched > 0:
        return {
            "exit_px": notional / matched,
            "exit_fee": fee_sum,
            "exit_ts": last_ts or now_ms,
            "note": f"只找到 {matched:g} / {pos_sz:g} 張的成交，出場價為這部分的均價",
            "ord_id": ord_ids[0] if ord_ids else "",
            "ord_ids": ord_ids,
            "trade_id": trade_ids[0] if trade_ids else "",
            "trade_ids": trade_ids,
            "okx_pnl": pnl_sum if has_fill_pnl else None,
        }
    return {
        "exit_px": est_px,
        "exit_fee": 0.0,
        "exit_ts": now_ms,
        "note": "找不到交易所成交，出場價為估計值",
        "ord_id": "",
        "ord_ids": [],
        "trade_id": "",
        "trade_ids": [],
        "okx_pnl": None,
    }


def _resolve_external_exit(
    inst_id: str,
    pos_side: str,
    pos_sz: float,
    entry_ts: int,
    fills: list[dict[str, Any]],
    pos_history: list[dict[str, Any]],
    own_cl_ids: set[str],
    est_px: float,
    now_ms: int,
) -> tuple[float, float, int, str]:
    """Resolve (exit_px, exit_fee, exit_ts, note) of a position closed on the exchange side."""
    det = _resolve_external_exit_detailed(
        inst_id, pos_side, pos_sz, entry_ts, fills, pos_history, own_cl_ids, est_px, now_ms
    )
    return det["exit_px"], det["exit_fee"], det["exit_ts"], det["note"]


def sync_ledger_with_okx(
    client: OKXClient,
    ledger: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
    dry_run: bool,
    errors: list[str],
    okx_positions: Optional[list[dict[str, Any]]] = None,
    balance_data: Optional[list[dict[str, Any]]] = None,
    fills_swap: Optional[list[dict[str, Any]]] = None,
    pos_history: Optional[list[dict[str, Any]]] = None,
    sync_spot: bool = True,
) -> dict[str, Any]:
    """Synchronize ledger SWAP positions, Spot balances, and account UPL/availBal against live OKX.

    Rules:
    - Size and average entry price of open SWAP positions ALWAYS follow live OKX truth.
    - Ledger position missing on OKX -> mark closed and backfill from OKX fills/orders (ordId/tradeId).
    - OKX position missing in ledger -> record in ledger['orphan_positions'].
    - Baseline spot coin manually sold (clOrdId empty) -> remove from baseline_spot_balances and
      record in ledger['non_bot_operations'].
    - Excess unmanaged spot balance -> record in ledger['untracked_spot_balances'].
    """
    ensure_ledger_accounting_fields(ledger)
    e1 = ledger["engine1"]
    e2 = ledger["engine2"]
    now_ms = int(now_utc.timestamp() * 1000)
    today_str = now_utc.astimezone(timezone.utc).strftime("%Y-%m-%d")
    if e1.get("stopped_today_date") != today_str:
        e1["stopped_today_date"] = today_str
        e1["stopped_today"] = []

    if dry_run:
        return {
            "synced_swap_count": 0,
            "closed_missing_count": 0,
            "orphan_positions": [],
            "untracked_spot": [],
            "non_bot_detected": 0,
            "okx_positions": [],
        }

    swap_prices: dict[str, float] = snapshot.get("swap_prices", {})
    spot_prices: dict[str, float] = snapshot.get("spot_prices", {})
    swap_meta_map: dict[str, dict[str, Any]] = snapshot.get("swap_meta", {})

    if okx_positions is None:
        okx_positions = client.get_positions("SWAP")
    if fills_swap is None:
        try:
            fills_swap = client.get_fills("SWAP", limit=100)
        except OKXAPIError:
            fills_swap = []
    if pos_history is None:
        try:
            pos_history = client.get_positions_history("SWAP", limit=100)
        except OKXAPIError:
            pos_history = []

    # Build live OKX SWAP position map: (instId, posSide) -> aggregated truth
    okx_pos_map: dict[tuple[str, str], dict[str, Any]] = {}
    for p in okx_positions or []:
        iid = str(p.get("instId") or "")
        pside = str(p.get("posSide") or "")
        sz = abs(float(p.get("pos") or 0.0))
        if not iid or sz <= 0:
            continue
        okx_pos_map[(iid, pside)] = {
            "inst_id": iid,
            "pos_side": pside,
            "sz": sz,
            "avg_px": float(p.get("avgPx") or 0.0),
            "mark_px": float(p.get("markPx") or 0.0),
            "upl": float(p.get("upl") or 0.0),
            "c_time": int(p.get("cTime") or 0),
            "pos_id": str(p.get("posId") or ""),
        }

    synced_swap_count = 0
    closed_missing_count = 0
    tracked_keys: set[tuple[str, str]] = set()
    own_cl_ids = set(ledger.get("processed_cl_ord_ids", []))

    # 1. Reconcile Engine 1 SWAP positions against OKX (closed -> backfill; open -> sync sz & avgPx)
    for inst_id in sorted(list(e1.get("positions", {}).keys())):
        pos = e1["positions"][inst_id]
        pos_side = str(pos.get("pos_side") or "long")
        pos_sz = float(pos.get("sz") or 0.0)
        carry_pos = e2.get("carry_positions", {}).get(inst_id) if pos_side == "short" else None
        carry_short_sz = float(carry_pos.get("swap_sz") or 0.0) if carry_pos else 0.0

        op = okx_pos_map.get((inst_id, pos_side))
        okx_tot_sz = op["sz"] if op else 0.0
        live_e1_sz = max(0.0, _decimal_adjust_sz(okx_tot_sz, -carry_short_sz, 0.0))

        if live_e1_sz < max(1e-9, pos_sz * 0.5):
            entry_ts = int(pos.get("entry_ts") or 0)
            est_px = float(pos.get("stop_loss") or swap_prices.get(inst_id) or pos.get("entry_price") or 0.0)
            det = _resolve_external_exit_detailed(
                inst_id=inst_id,
                pos_side=pos_side,
                pos_sz=pos_sz,
                entry_ts=entry_ts,
                fills=fills_swap or [],
                pos_history=pos_history or [],
                own_cl_ids=own_cl_ids,
                est_px=est_px,
                now_ms=now_ms,
            )
            exit_px = det["exit_px"]
            exit_fee = det["exit_fee"]
            exit_ts = det["exit_ts"]
            pnl_note = det["note"]
            ct_val = float(pos.get("ct_val") or 1.0)
            entry_px = float(pos["entry_price"])
            if det["okx_pnl"] is not None:
                net_pnl = float(det["okx_pnl"]) - exit_fee
                rec_fee = exit_fee
            else:
                gross = (exit_px - entry_px) * pos_sz * ct_val if pos_side == "long" else (entry_px - exit_px) * pos_sz * ct_val
                net_pnl = gross - abs(float(pos.get("fee") or 0.0)) - exit_fee
                rec_fee = abs(float(pos.get("fee") or 0.0)) + exit_fee

            reason = "空單 -35% 硬停損觸發（當日不補開）" if pos_side == "short" else "交易所對帳平倉"
            trade_rec: dict[str, Any] = {
                "phase": "v2",
                "engine": "engine1",
                "strategy": "引擎一：每日 1/7 平滑強弱配對",
                "inst_id": inst_id,
                "inst_type": "SWAP",
                "pos_side": pos_side,
                "sz": pos_sz,
                "entry_price": entry_px,
                "exit_price": exit_px,
                "entry_ts": entry_ts,
                "exit_ts": exit_ts,
                "pnl_usdt": round(net_pnl, 6),
                "fee": round(rec_fee, 6),
                "exit_reason": reason,
                "ord_id": det["ord_id"],
                "trade_id": det["trade_id"],
                "trade_ids": det["trade_ids"],
                "is_partial": False,
            }
            if pnl_note:
                trade_rec["pnl_incomplete"] = True
                trade_rec["pnl_note"] = pnl_note
            _append_closed_trade_record(ledger, trade_rec, engine_state=e1, update_engine_realized=True)
            if pos_side == "short":
                e1.setdefault("stop_events", []).append(trade_rec)
                e1["stop_events"] = e1["stop_events"][-200:]
                if inst_id not in e1.setdefault("stopped_today", []):
                    e1["stopped_today"].append(inst_id)
                e1["stopped_today_date"] = today_str
                if inst_id not in e1.setdefault("stopped_this_week", []):
                    e1["stopped_this_week"].append(inst_id)
            del e1["positions"][inst_id]
            closed_missing_count += 1
            logger.info("引擎一對帳平倉：%s %s 出場價=%.6g 損益=%.2f USDT (%s)", inst_id, pos_side, exit_px, net_pnl, reason)
            continue

        tracked_keys.add((inst_id, pos_side))
        # Sync exact sz and avgPx from OKX truth
        if op is not None:
            lot_sz = float(swap_meta_map.get(inst_id, {}).get("lotSz") or pos.get("lot_sz") or 0.0)
            synced_sz = _decimal_adjust_sz(okx_tot_sz, -carry_short_sz, lot_sz) if carry_short_sz > 0 else op["sz"]
            changed = False
            if abs(synced_sz - pos_sz) > 1e-9:
                logger.info(
                    "同步引擎一持倉張數至 OKX 原值：%s %s 帳本 %g -> OKX %g",
                    inst_id, pos_side, pos_sz, synced_sz,
                )
                pos["sz"] = synced_sz
                changed = True
            if op["avg_px"] > 0 and abs(op["avg_px"] - float(pos.get("entry_price") or 0.0)) / op["avg_px"] > 1e-6:
                pos["entry_price"] = op["avg_px"]
                if pos_side == "short":
                    tick_sz = float(swap_meta_map.get(inst_id, {}).get("tickSz") or pos.get("tick_sz") or 0.0001)
                    pos["stop_loss"] = calc_short_stop_loss_price(op["avg_px"], tick_sz, SHORT_STOP_LOSS_PCT)
                changed = True
            if changed:
                synced_swap_count += 1

    # 2. Reconcile Engine 2 Carry SWAP legs against OKX
    for swap_id in sorted(list(e2.get("carry_positions", {}).keys())):
        cpos = e2["carry_positions"][swap_id]
        op = okx_pos_map.get((swap_id, "short"))
        e1_pos = e1.get("positions", {}).get(swap_id)
        e1_short_sz = float(e1_pos.get("sz") or 0.0) if (e1_pos and e1_pos.get("pos_side") == "short") else 0.0
        old_swap_sz = float(cpos.get("swap_sz") or 0.0)

        if op is None:
            if old_swap_sz > 0:
                det = _resolve_external_exit_detailed(
                    inst_id=swap_id,
                    pos_side="short",
                    pos_sz=old_swap_sz,
                    entry_ts=int(cpos.get("entry_ts") or 0),
                    fills=fills_swap or [],
                    pos_history=pos_history or [],
                    own_cl_ids=own_cl_ids,
                    est_px=float(swap_prices.get(swap_id) or cpos.get("entry_perp_px") or 0.0),
                    now_ms=now_ms,
                )
                ct_val = float(cpos.get("ct_val") or 1.0)
                entry_p = float(cpos.get("entry_perp_px") or det["exit_px"])
                net_pnl = (
                    (float(det["okx_pnl"]) - det["exit_fee"])
                    if det["okx_pnl"] is not None
                    else ((entry_p - det["exit_px"]) * old_swap_sz * ct_val - det["exit_fee"])
                )
                _append_closed_trade_record(
                    ledger,
                    {
                        "phase": "v2",
                        "engine": "engine2_carry",
                        "strategy": "引擎二：閒錢老幣套利",
                        "inst_id": swap_id,
                        "inst_type": "SWAP",
                        "pos_side": "short",
                        "sz": old_swap_sz,
                        "entry_price": entry_p,
                        "exit_price": det["exit_px"],
                        "entry_ts": int(cpos.get("entry_ts") or now_ms),
                        "exit_ts": det["exit_ts"],
                        "pnl_usdt": round(net_pnl, 6),
                        "fee": round(det["exit_fee"], 6),
                        "exit_reason": "套利合約腿交易所對帳平倉",
                        "ord_id": det["ord_id"],
                        "trade_id": det["trade_id"],
                        "trade_ids": det["trade_ids"],
                        "is_partial": float(cpos.get("spot_qty") or 0.0) > 0,
                    },
                    engine_state=e2,
                    update_engine_realized=True,
                )
                cpos["swap_sz"] = 0.0
                closed_missing_count += 1
        else:
            tracked_keys.add((swap_id, "short"))
            live_carry_sz = max(0.0, _decimal_adjust_sz(op["sz"], -e1_short_sz, 0.0))
            if abs(live_carry_sz - old_swap_sz) > 1e-9:
                logger.info(
                    "同步引擎二套利合約張數至 OKX 原值：%s 帳本 %g -> OKX %g",
                    swap_id, old_swap_sz, live_carry_sz,
                )
                cpos["swap_sz"] = live_carry_sz
                synced_swap_count += 1
            if op["avg_px"] > 0 and abs(op["avg_px"] - float(cpos.get("entry_perp_px") or 0.0)) / op["avg_px"] > 1e-6:
                cpos["entry_perp_px"] = op["avg_px"]
                synced_swap_count += 1

    # 3. Record OKX orphan SWAP positions (exist on OKX, absent in ledger)
    orphans: list[dict[str, Any]] = []
    for key, op in sorted(okx_pos_map.items()):
        if key not in tracked_keys:
            orphans.append(
                {
                    "inst_id": op["inst_id"],
                    "pos_side": op["pos_side"],
                    "sz": op["sz"],
                    "avg_px": op["avg_px"],
                    "mark_px": op["mark_px"],
                    "upl": op["upl"],
                    "c_time": op["c_time"],
                    "pos_id": op["pos_id"],
                }
            )
    ledger["orphan_positions"] = orphans

    # 4. Sync Spot balances, baseline_spot_balances (non-bot sells), and OKX account availBal/UPL
    untracked_spot: list[dict[str, Any]] = []
    non_bot_detected = 0
    if sync_spot:
        if balance_data is None:
            try:
                balance_data = client.get_balance("")
            except OKXAPIError:
                balance_data = None

        if isinstance(balance_data, list) and balance_data and isinstance(balance_data[0], dict):
            usdt_eq, usdt_upl, ccy_map = _extract_all_balances(balance_data)
            usdt_info = ccy_map.get("USDT") or {}
            acc = ensure_ledger_accounting_fields(ledger)
            acc["avail_bal_usdt"] = round(float(usdt_info.get("avail") or 0.0), 6)
            acc["cash_bal_usdt"] = round(float(usdt_info.get("cash") or 0.0), 6)
            acc["frozen_bal_usdt"] = round(float(usdt_info.get("frozen") or 0.0), 6)
            acc["swap_unrealized_pnl_usdt"] = round(float(usdt_upl), 6)

            baseline: dict[str, float] = ledger.setdefault("baseline_spot_balances", {})
            spot_fills_cache: Optional[list[dict[str, Any]]] = None

            def _get_spot_fills() -> list[dict[str, Any]]:
                nonlocal spot_fills_cache
                if spot_fills_cache is None:
                    try:
                        raw = client.get_fills("SPOT", limit=100)
                        spot_fills_cache = raw if isinstance(raw, list) else []
                    except Exception:
                        spot_fills_cache = []
                return spot_fills_cache

            # 4a. Check baseline_spot_balances for manual/non-bot sales
            for ccy in sorted(list(baseline.keys())):
                base_qty = float(baseline.get(ccy) or 0.0)
                if base_qty <= 0:
                    del baseline[ccy]
                    continue
                okx_eq = float((ccy_map.get(ccy) or {}).get("eq") or 0.0)
                if okx_eq < max(1e-4, base_qty * 0.05):
                    # Baseline coin is gone on OKX -> inspect SPOT fills for manual (empty clOrdId) sell
                    iid = f"{ccy}-USDT"
                    manual_fills = [
                        f for f in _get_spot_fills()
                        if str(f.get("instId") or "") == iid
                        and str(f.get("side") or "") == "sell"
                        and not str(f.get("clOrdId") or "").strip()
                    ]
                    ord_ids = list(dict.fromkeys(str(f.get("ordId") or "") for f in manual_fills if f.get("ordId")))
                    trade_ids = list(dict.fromkeys(str(f.get("tradeId") or "") for f in manual_fills if f.get("tradeId")))
                    sold_qty = sum(float(f.get("fillSz") or 0.0) for f in manual_fills) or base_qty
                    fee_sum = sum(float(f.get("fee") or 0.0) for f in manual_fills if str(f.get("feeCcy") or "") == "USDT")
                    proceeds = sum(float(f.get("fillSz") or 0.0) * float(f.get("fillPx") or 0.0) for f in manual_fills) + fee_sum
                    ts_op = max((int(f.get("fillTime") or f.get("ts") or 0) for f in manual_fills), default=now_ms)
                    existing_non_bot = ledger.setdefault("non_bot_operations", [])
                    already_logged = any(
                        op_rec.get("ccy") == ccy and (not ord_ids or op_rec.get("ord_id") in ord_ids)
                        for op_rec in existing_non_bot
                    )
                    if not already_logged:
                        existing_non_bot.append(
                            {
                                "type": "non_bot_manual_sell",
                                "label": "非機器人操作",
                                "ccy": ccy,
                                "inst_id": iid,
                                "qty": round(sold_qty, 8),
                                "proceeds_usdt": round(proceeds, 6) if proceeds > 0 else None,
                                "fee_usdt": round(fee_sum, 6) if fee_sum != 0 else 0.0,
                                "ord_id": ord_ids[0] if ord_ids else "",
                                "trade_ids": trade_ids,
                                "cl_ord_id": "",
                                "ts": ts_op,
                                "time_tpe": datetime.fromtimestamp(ts_op / 1000.0, tz=TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S"),
                                "note": f"初始基準資產 {base_qty:g} {ccy} 已於交易所手動賣出（clOrdId 為空，非機器人操作），已自 baseline_spot_balances 移除",
                            }
                        )
                        non_bot_detected += 1
                    del baseline[ccy]
                    logger.info("偵測到非機器人操作：基準資產 %s 餘額歸零，已移出 baseline_spot_balances", ccy)

            # 4b. Sync Engine 2 spot_positions & carry_positions spot legs against OKX eq
            carry_by_ccy: dict[str, str] = {}
            for swap_id, cpos in e2.get("carry_positions", {}).items():
                ccy = str(cpos.get("spot_symbol") or f"{swap_id.split('-')[0]}-USDT").split("-")[0]
                carry_by_ccy[ccy] = swap_id

            for spot_id in sorted(list(e2.get("spot_positions", {}).keys())):
                ccy = spot_id.split("-")[0]
                spos = e2["spot_positions"][spot_id]
                okx_eq = float((ccy_map.get(ccy) or {}).get("eq") or 0.0)
                base_q = float(baseline.get(ccy) or 0.0)
                carry_q = float(e2["carry_positions"][carry_by_ccy[ccy]].get("spot_qty") or 0.0) if ccy in carry_by_ccy else 0.0
                avail_for_spot = max(0.0, okx_eq - base_q - carry_q)
                px = float(spot_prices.get(spot_id) or spos.get("last_px") or spos.get("entry_price") or 0.0)
                if avail_for_spot * px < 1.0 and float(spos.get("qty") or 0.0) * px >= 1.0:
                    del e2["spot_positions"][spot_id]
                    closed_missing_count += 1
                elif abs(avail_for_spot - float(spos.get("qty") or 0.0)) > 1e-4 and ccy not in carry_by_ccy and base_q == 0:
                    spos["qty"] = avail_for_spot

            # Flag any unmanaged excess spot balances (> $1)
            for ccy, info in sorted(ccy_map.items()):
                if ccy == "USDT":
                    continue
                okx_eq = float(info.get("eq") or 0.0)
                if okx_eq <= 0:
                    continue
                base_q = float(baseline.get(ccy) or 0.0)
                spot_q = float((e2.get("spot_positions", {}).get(f"{ccy}-USDT") or {}).get("qty") or 0.0)
                carry_q = float(e2["carry_positions"][carry_by_ccy[ccy]].get("spot_qty") or 0.0) if ccy in carry_by_ccy else 0.0
                tracked_q = base_q + spot_q + carry_q
                excess_q = okx_eq - tracked_q
                px = float(spot_prices.get(f"{ccy}-USDT") or (info["eq_usd"] / okx_eq if okx_eq > 0 else 0.0))
                if excess_q > 1e-4 and excess_q * px > 1.0:
                    untracked_spot.append(
                        {
                            "ccy": ccy,
                            "inst_id": f"{ccy}-USDT",
                            "okx_qty": round(okx_eq, 8),
                            "tracked_qty": round(tracked_q, 8),
                            "excess_qty": round(excess_q, 8),
                            "excess_usd": round(excess_q * px, 2),
                        }
                    )
            ledger["untracked_spot_balances"] = untracked_spot

    return {
        "synced_swap_count": synced_swap_count,
        "closed_missing_count": closed_missing_count,
        "orphan_positions": orphans,
        "untracked_spot": untracked_spot,
        "non_bot_detected": non_bot_detected,
        "okx_positions": okx_positions or [],
    }


def reconcile_v2_and_patrol_stops(
    client: OKXClient,
    ledger: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
    dry_run: bool,
    errors: list[str],
) -> dict[str, Any]:
    """Every cycle pre-trade sync & 4h SL patrol:
      - Sync Engine 1 & Engine 2 SWAP sizes/avgPx and Spot balances from live OKX FIRST.
      - Detect closed positions & SHORT -35% SL triggers (record exit with ordId/tradeId, do NOT re-open same day).
      - Record orphan positions & untracked spot balances cleanly.
      - Verify & re-attach missing SHORT -35% conditional stop-loss orders.
    """
    e1 = ledger["engine1"]
    now_ms = int(now_utc.timestamp() * 1000)
    swap_meta_map: dict[str, dict[str, Any]] = snapshot.get("swap_meta", {})

    if dry_run:
        return {"reconciled_stopped": 0, "sl_checked": 0, "sl_reattached": 0}

    okx_positions = client.get_positions("SWAP")
    pending_algos = client.get_pending_algos("conditional", "SWAP")
    fills = client.get_fills("SWAP", limit=100)
    pos_history = client.get_positions_history("SWAP", limit=100)

    sync_res = sync_ledger_with_okx(
        client=client,
        ledger=ledger,
        snapshot=snapshot,
        now_utc=now_utc,
        dry_run=False,
        errors=errors,
        okx_positions=okx_positions,
        fills_swap=fills,
        pos_history=pos_history,
        sync_spot=True,
    )

    reconciled_stopped = int(sync_res["closed_missing_count"])
    sl_checked = 0
    sl_reattached = 0

    for inst_id in sorted(list(e1.get("positions", {}).keys())):
        pos = e1["positions"][inst_id]
        pos_side = str(pos.get("pos_side") or "long")
        if pos_side == "short":
            sl_checked += 1
            tick_sz = float(swap_meta_map.get(inst_id, {}).get("tickSz") or pos.get("tick_sz") or 0.0001)
            try:
                sl_res = place_or_verify_short_sl(
                    client=client,
                    pos=pos,
                    tick_sz=tick_sz,
                    pending_algos=pending_algos,
                    dry_run=False,
                    tag_suffix=str(now_ms)[-10:],
                )
                if sl_res["status"] == "placed":
                    sl_reattached += 1
            except OKXAPIError as exc:
                msg = f"引擎一空單補掛 -35% 停損單失敗 {inst_id}: {exc}"
                logger.error(msg)
                errors.append(msg)

    return {
        "reconciled_stopped": reconciled_stopped,
        "synced_swap_count": sync_res["synced_swap_count"],
        "orphan_positions": sync_res["orphan_positions"],
        "untracked_spot": sync_res["untracked_spot"],
        "sl_checked": sl_checked,
        "sl_reattached": sl_reattached,
        "okx_positions": okx_positions,
        "pending_algos": pending_algos,
    }


def liquidate_unmanaged_positions(
    client: OKXClient,
    ledger: dict[str, Any],
    orphan_swaps: list[dict[str, Any]],
    excess_spots: list[dict[str, Any]],
    now_utc: datetime,
    dry_run: bool,
    errors: list[str],
    max_attempts: int = 8,
) -> dict[str, Any]:
    """One-time market liquidation of unmanaged orphan SWAP positions and excess Spot balances.

    Books every resulting OKX order 1:1 into ledger['closed_trades'] with ord_id and trade_id.
    """
    ensure_ledger_accounting_fields(ledger)
    now_ms = int(now_utc.timestamp() * 1000)
    tag_base = str(now_ms)[-8:]
    swap_results: list[dict[str, Any]] = []
    spot_results: list[dict[str, Any]] = []

    # 1. Close orphan SWAP positions with retry until OKX live pos == 0
    for item in orphan_swaps:
        inst_id = str(item["inst_id"])
        pos_side = str(item["pos_side"])
        target_sz = float(item["sz"])
        ref_px = float(item.get("ref_px") or item.get("mark_px") or item.get("avg_px") or 0.0)
        entry_px = float(item.get("avg_px") or ref_px)
        ct_val = float(item.get("ct_val") or 1.0)
        close_side = "sell" if pos_side == "long" else "buy"
        engine_key = str(item.get("engine") or "engine1")
        engine_state = ledger.get(engine_key) if engine_key in ("engine1", "engine2") else ledger.get("engine1")

        remaining = target_sz
        orders_detail: list[dict[str, Any]] = []
        for attempt in range(max_attempts):
            if remaining <= 1e-9:
                break
            cl_id = _make_cl_id("ORPH", inst_id, f"{tag_base}{attempt}")
            try:
                fill = _place_swap_market_order(
                    client=client,
                    ledger=ledger,
                    inst_id=inst_id,
                    side=close_side,
                    pos_side=pos_side,
                    sz=remaining,
                    ref_price=ref_px,
                    reduce_only=True,
                    cl_ord_id=cl_id,
                    dry_run=dry_run,
                    tag_info={"engine": "orphan_cleanup", "action": "ORPHAN_SWAP_CLOSE"},
                )
            except OKXAPIError as exc:
                errors.append(f"孤兒合約平倉失敗 {inst_id} {pos_side} (attempt {attempt + 1}): {exc}")
                break

            if not fill or float(fill.get("filled_sz") or 0.0) <= 0:
                break
            filled = float(fill["filled_sz"])
            avg_px = float(fill["avg_px"])
            fee_abs = abs(float(fill["fee"]))
            okx_pnl = fill.get("okx_pnl")
            if okx_pnl is not None:
                net_pnl = float(okx_pnl) - fee_abs
            else:
                gross = (avg_px - entry_px) * filled * ct_val if pos_side == "long" else (entry_px - avg_px) * filled * ct_val
                net_pnl = gross - fee_abs

            if not dry_run:
                _append_closed_trade_record(
                    ledger,
                    {
                        "phase": "v2",
                        "engine": engine_key,
                        "strategy": "孤兒倉位清理（市價平倉）",
                        "inst_id": inst_id,
                        "inst_type": "SWAP",
                        "pos_side": pos_side,
                        "sz": filled,
                        "entry_price": entry_px,
                        "exit_price": avg_px,
                        "entry_ts": int(item.get("c_time") or now_ms),
                        "exit_ts": int(fill["fill_ts"]),
                        "pnl_usdt": round(net_pnl, 6),
                        "fee": round(fee_abs, 6),
                        "exit_reason": str(item.get("reason") or "孤兒倉位清理平倉"),
                        "ord_id": str(fill.get("ord_id") or ""),
                        "trade_id": str(fill.get("trade_id") or ""),
                        "trade_ids": list(fill.get("trade_ids") or []),
                        "is_partial": False,
                    },
                    engine_state=engine_state,
                    update_engine_realized=True,
                )

            orders_detail.append(
                {
                    "ord_id": str(fill.get("ord_id") or ""),
                    "trade_id": str(fill.get("trade_id") or ""),
                    "trade_ids": list(fill.get("trade_ids") or []),
                    "filled_sz": filled,
                    "avg_px": avg_px,
                    "fee": round(-fee_abs, 6),
                    "pnl_usdt": round(net_pnl, 6),
                    "state": str(fill.get("state") or ""),
                }
            )
            remaining = _decimal_adjust_sz(remaining, -filled, 0.0)
            if dry_run or remaining <= 1e-9:
                break
            # Verify live remaining on OKX
            try:
                live_rows = client.get_positions("SWAP")
                live_rem = sum(
                    abs(float(p.get("pos") or 0.0))
                    for p in live_rows
                    if p.get("instId") == inst_id and str(p.get("posSide") or "") == pos_side
                )
                remaining = live_rem
            except OKXAPIError:
                pass
            if remaining > 1e-9 and attempt < max_attempts - 1:
                time.sleep(1.0)

        tot_filled = sum(o["filled_sz"] for o in orders_detail)
        w_px = (sum(o["filled_sz"] * o["avg_px"] for o in orders_detail) / tot_filled) if tot_filled > 0 else 0.0
        swap_results.append(
            {
                "inst_id": inst_id,
                "inst_type": "SWAP",
                "pos_side": pos_side,
                "side": close_side,
                "requested_sz": target_sz,
                "filled_sz": round(tot_filled, 8),
                "remaining_sz": round(max(0.0, remaining), 8),
                "avg_px": round(w_px, 8),
                "ord_ids": [o["ord_id"] for o in orders_detail if o["ord_id"]],
                "trade_ids": [tid for o in orders_detail for tid in o["trade_ids"]],
                "orders": orders_detail,
            }
        )

    # 2. Sell unmanaged excess SPOT balances with retry for shallow demo book
    for item in excess_spots:
        spot_id = str(item["inst_id"])
        ccy = spot_id.split("-")[0]
        target_qty = float(item["qty"])
        keep_qty = float(item.get("keep_qty") or 0.0)
        ref_px = float(item.get("ref_px") or 0.0)
        avg_cost = float(item.get("avg_cost") or ref_px)
        lot_sz = float(item.get("lot_sz") or 0.000001)
        engine_state = ledger.get("engine2")

        fills = _place_spot_sell_with_retry(
            client=client,
            ledger=ledger,
            spot_id=spot_id,
            qty=target_qty,
            ref_price=ref_px,
            lot_sz=lot_sz,
            cl_prefix="ORPS",
            tag_base=tag_base,
            dry_run=dry_run,
            tag_info={"engine": "orphan_cleanup", "action": "EXCESS_SPOT_SELL"},
            max_retries=max_attempts,
            sleep_sec=1.5,
        )
        orders_detail = []
        for f in fills:
            sold = float(f["filled_sz"])
            px = float(f["avg_px"])
            fee_usdt = abs(float(f["fee"])) if str(f.get("fee_ccy") or "") == "USDT" else 0.0
            net_pnl = (px - avg_cost) * sold - fee_usdt
            if not dry_run:
                _append_closed_trade_record(
                    ledger,
                    {
                        "phase": "v2",
                        "engine": "engine2_carry",
                        "strategy": "超出對沖需求現貨清理（市價賣出）",
                        "inst_id": spot_id,
                        "inst_type": "SPOT",
                        "pos_side": "spot",
                        "sz": sold,
                        "entry_price": avg_cost,
                        "exit_price": px,
                        "entry_ts": int(item.get("entry_ts") or now_ms),
                        "exit_ts": int(f["fill_ts"]),
                        "pnl_usdt": round(net_pnl, 6),
                        "fee": round(fee_usdt, 6),
                        "exit_reason": str(item.get("reason") or "超出對沖需求現貨餘量清理"),
                        "ord_id": str(f.get("ord_id") or ""),
                        "trade_id": str(f.get("trade_id") or ""),
                        "trade_ids": list(f.get("trade_ids") or []),
                        "is_partial": len(fills) > 1,
                    },
                    engine_state=engine_state,
                    update_engine_realized=True,
                )
            orders_detail.append(
                {
                    "ord_id": str(f.get("ord_id") or ""),
                    "trade_id": str(f.get("trade_id") or ""),
                    "trade_ids": list(f.get("trade_ids") or []),
                    "filled_sz": sold,
                    "avg_px": px,
                    "fee": round(-fee_usdt, 6),
                    "pnl_usdt": round(net_pnl, 6),
                    "state": str(f.get("state") or ""),
                }
            )

        tot_sold = sum(o["filled_sz"] for o in orders_detail)
        w_px = (sum(o["filled_sz"] * o["avg_px"] for o in orders_detail) / tot_sold) if tot_sold > 0 else 0.0
        spot_results.append(
            {
                "inst_id": spot_id,
                "ccy": ccy,
                "inst_type": "SPOT",
                "side": "sell",
                "requested_qty": round(target_qty, 8),
                "keep_qty": round(keep_qty, 8),
                "filled_qty": round(tot_sold, 8),
                "remaining_excess_qty": round(max(0.0, target_qty - tot_sold), 8),
                "avg_px": round(w_px, 8),
                "ord_ids": [o["ord_id"] for o in orders_detail if o["ord_id"]],
                "trade_ids": [tid for o in orders_detail for tid in o["trade_ids"]],
                "orders": orders_detail,
            }
        )

    return {"swap_liquidations": swap_results, "spot_liquidations": spot_results}


def execute_engine1_rebalance(
    client: OKXClient,
    ledger: dict[str, Any],
    plan: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
    dry_run: bool,
    errors: list[str],
    btc_eth_lev: int = 5,
    default_lev: int = 3,
) -> dict[str, Any]:
    """Execute Engine 1 daily 1/7 smooth rebalance (delta-only, close/reduce first, weighted-avg SL sync on SHORTs)."""
    if not plan.get("should_rebalance"):
        return {"did_rebalance": False, "orders_executed": [], "sl_orders": []}

    e1 = ledger["engine1"]
    now_ms = int(now_utc.timestamp() * 1000)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    today_str = str(plan.get("rebal_date") or now_utc.astimezone(timezone.utc).strftime("%Y-%m-%d"))
    targets: dict[str, dict[str, Any]] = plan["targets"]
    old_positions: dict[str, dict[str, Any]] = {k: dict(v) for k, v in e1.get("positions", {}).items()}
    swap_prices: dict[str, float] = snapshot.get("swap_prices", {})
    swap_meta_map: dict[str, dict[str, Any]] = snapshot.get("swap_meta", {})

    if not ensure_position_mode(client, ledger, dry_run):
        errors.append("無法確認 OKX 雙向持倉模式，略過本次引擎一平滑調倉")
        return {"did_rebalance": False, "orders_executed": [], "sl_orders": []}

    orders_executed: list[dict[str, Any]] = []
    sl_orders: list[dict[str, Any]] = []
    tag_base = str(now_ms)[-9:]

    # Step 1: Cancel existing Engine 1 short SL algos for any position closing, flipping, or changing sz
    if not dry_run:
        algos_to_cancel: list[dict[str, str]] = []
        for inst_id, pos in old_positions.items():
            if pos.get("pos_side") != "short":
                continue
            tgt = targets.get(inst_id)
            if tgt is None or tgt["pos_side"] != "short" or abs(float(tgt["sz"]) - float(pos["sz"])) > 1e-9:
                aid = str(pos.get("algo_id") or "")
                if aid and aid != "DRY_RUN_SL":
                    algos_to_cancel.append({"algoId": aid, "instId": inst_id})
                pos["algo_id"] = ""
                pos["sl_verified"] = False
        for i in range(0, len(algos_to_cancel), 10):
            try:
                client.cancel_algo_orders(algos_to_cancel[i : i + 10])
            except OKXAPIError as exc:
                logger.warning("調倉前撤銷舊空單停損失敗：%s", exc)

    # Step 2: Close removed (dust / <minSz) or flipped positions FIRST (frees margin)
    new_positions: dict[str, dict[str, Any]] = {}
    for inst_id, pos in sorted(old_positions.items()):
        tgt = targets.get(inst_id)
        if tgt is not None and tgt["pos_side"] == pos["pos_side"]:
            continue  # handled in Step 3 (delta adjust)

        is_flip = tgt is not None and tgt["pos_side"] != pos["pos_side"]
        pos_side = str(pos["pos_side"])
        sz = float(pos["sz"])
        close_side = "sell" if pos_side == "long" else "buy"
        px = float(swap_prices.get(inst_id) or pos.get("entry_price") or 0.0)
        cl_id = _make_cl_id("E1C", inst_id, tag_base)
        try:
            fill = _place_swap_market_order(
                client=client,
                ledger=ledger,
                inst_id=inst_id,
                side=close_side,
                pos_side=pos_side,
                sz=sz,
                ref_price=px,
                reduce_only=True,
                cl_ord_id=cl_id,
                dry_run=dry_run,
                tag_info={"engine": "engine1", "action": "E1_SMOOTH_FLIP_CLOSE" if is_flip else "E1_SMOOTH_CLOSE"},
            )
            if fill and fill["filled_sz"] > 0 and not dry_run:
                filled_close = float(fill["filled_sz"])
                ct_val = float(pos.get("ct_val") or 1.0)
                entry_px = float(pos["entry_price"])
                exit_px = float(fill["avg_px"])
                close_fee = abs(float(fill["fee"]))
                if fill.get("okx_pnl") is not None:
                    net_pnl = float(fill["okx_pnl"]) - close_fee
                    rec_fee = close_fee
                else:
                    gross = (
                        (exit_px - entry_px) * filled_close * ct_val
                        if pos_side == "long"
                        else (entry_px - exit_px) * filled_close * ct_val
                    )
                    net_pnl = gross - abs(float(pos.get("fee") or 0.0)) - close_fee
                    rec_fee = abs(float(pos.get("fee") or 0.0)) + close_fee
                _append_closed_trade_record(
                    ledger,
                    {
                        "phase": "v2",
                        "engine": "engine1",
                        "strategy": "引擎一：每日 1/7 平滑強弱配對",
                        "inst_id": inst_id,
                        "inst_type": "SWAP",
                        "pos_side": pos_side,
                        "sz": filled_close,
                        "entry_price": entry_px,
                        "exit_price": exit_px,
                        "entry_ts": int(pos.get("entry_ts") or now_ms),
                        "exit_ts": int(fill["fill_ts"]),
                        "pnl_usdt": round(net_pnl, 6),
                        "fee": round(rec_fee, 6),
                        "exit_reason": "每日 1/7 調倉多空反手平倉" if is_flip else "跌出榜平滑清倉",
                        "ord_id": str(fill.get("ord_id") or ""),
                        "trade_id": str(fill.get("trade_id") or ""),
                        "trade_ids": list(fill.get("trade_ids") or []),
                        "is_partial": False,
                    },
                    engine_state=e1,
                    update_engine_realized=True,
                )
                rem_sz = _decimal_adjust_sz(sz, -filled_close, float(pos.get("lot_sz") or 0.0))
                if rem_sz > 1e-9:
                    leftover = dict(pos)
                    leftover["sz"] = rem_sz
                    new_positions[inst_id] = leftover
            orders_executed.append(
                {
                    "engine": "engine1",
                    "action": "CLOSE",
                    "inst_id": inst_id,
                    "pos_side": pos_side,
                    "sz": float(fill["filled_sz"]) if fill else sz,
                    "avg_px": fill["avg_px"] if fill else px,
                    "ord_id": str(fill.get("ord_id") or "") if fill else "",
                }
            )
        except OKXAPIError as exc:
            msg = f"引擎一平滑調倉平倉失敗 {inst_id} {pos_side}: {exc}"
            logger.error(msg)
            errors.append(msg)
            new_positions[inst_id] = pos  # retain unclosed position in ledger

    # Step 3: Adjust existing same-side positions (delta-only) or open new 1/7 target positions
    for inst_id, tgt in sorted(targets.items()):
        pos_side = tgt["pos_side"]
        target_sz = float(tgt["sz"])
        ct_val = float(tgt["ct_val"])
        lot_sz = float(tgt["lot_sz"])
        min_sz = float(tgt["min_sz"])
        tick_sz = float(tgt["tick_sz"])
        px = float(tgt["ref_price"])
        meta = tgt.get("swap_meta") or swap_meta_map.get(inst_id, {})

        existing = old_positions.get(inst_id)
        is_same_side = bool(existing and existing.get("pos_side") == pos_side)
        old_sz = float(existing["sz"]) if is_same_side else 0.0
        delta_sz = target_sz - old_sz
        abs_delta = round_size_to_lot(abs(delta_sz), lot_sz)

        # If unchanged or delta below lotSz / minSz, skip micro-adjustment and keep existing position intact
        if abs_delta < lot_sz or abs_delta < min_sz or abs_delta <= 0:
            if is_same_side and existing and old_sz > 0:
                kept = dict(existing)
                kept["weight_leg"] = tgt["weight_leg"]
                kept["weight_gross"] = tgt["weight_gross"]
                kept["tick_sz"] = tick_sz
                kept["notional_usdt"] = round(old_sz * ct_val * px, 4)
                new_positions[inst_id] = kept
            continue

        # Set leverage before opening/increasing
        if delta_sz > 0 and not dry_run:
            lev = get_leverage_cap(
                inst_id,
                btc_eth_lev=btc_eth_lev,
                default_lev=default_lev,
                inst_max_lever=float(meta.get("lever") or 5.0),
            )
            try:
                client.set_leverage(inst_id, lev, mgn_mode="cross", pos_side=pos_side)
            except OKXAPIError as exc:
                logger.warning("設定槓桿 %s %s %dx 失敗：%s", inst_id, pos_side, lev, exc)

        if delta_sz > 0:
            order_side = "buy" if pos_side == "long" else "sell"
            reduce_only = False
            action_lbl = "OPEN" if old_sz <= 0 else "ADD"
        else:
            order_side = "sell" if pos_side == "long" else "buy"
            reduce_only = True
            action_lbl = "REDUCE"

        cl_id = _make_cl_id("E1R", inst_id, tag_base)
        try:
            fill = _place_swap_market_order(
                client=client,
                ledger=ledger,
                inst_id=inst_id,
                side=order_side,
                pos_side=pos_side,
                sz=abs_delta,
                ref_price=px,
                reduce_only=reduce_only,
                cl_ord_id=cl_id,
                dry_run=dry_run,
                tag_info={
                    "engine": "engine1",
                    "action": f"E1_{action_lbl}",
                    "weight_gross": tgt["weight_gross"],
                    "stop_loss": tgt["stop_loss"],
                },
            )
        except OKXAPIError as exc:
            msg = f"引擎一下單失敗 {inst_id} {pos_side} {action_lbl} sz={abs_delta}: {exc}"
            logger.error(msg)
            errors.append(msg)
            if is_same_side and existing and old_sz > 0:
                new_positions[inst_id] = existing
            continue

        filled = float(fill["filled_sz"]) if fill else 0.0
        fill_px = float(fill["avg_px"]) if fill else px
        fill_fee = abs(float(fill["fee"])) if fill else 0.0
        fill_ts = int(fill["fill_ts"]) if fill else now_ms
        if filled <= 0:
            msg = f"引擎一 {inst_id} {pos_side} 市價單未成交（模擬盤流動性不足）"
            logger.warning(msg)
            errors.append(msg)
            if is_same_side and existing and old_sz > 0:
                new_positions[inst_id] = existing
            continue

        final_sz = _decimal_adjust_sz(old_sz, filled if delta_sz > 0 else -filled, lot_sz)

        # True weighted-average entry_px on additions; preserved entry_px on trims (prevents SL drift!)
        if not is_same_side or old_sz <= 0:
            new_entry_px = fill_px
            new_entry_ts = fill_ts
            new_fee = fill_fee
            if not dry_run and fill:
                _record_swap_open_fee(ledger, str(fill.get("ord_id") or ""), fill_fee)
        elif delta_sz > 0:
            old_entry_px = float(existing["entry_price"])
            new_entry_px = (old_sz * old_entry_px + filled * fill_px) / max(final_sz, 1e-12)
            new_entry_ts = int(existing.get("entry_ts") or fill_ts)
            new_fee = abs(float(existing.get("fee") or 0.0)) + fill_fee
            if not dry_run and fill:
                _record_swap_open_fee(ledger, str(fill.get("ord_id") or ""), fill_fee)
        else:
            old_entry_px = float(existing["entry_price"])
            old_fee = abs(float(existing.get("fee") or 0.0))
            trim_ratio = min(1.0, filled / max(old_sz, 1e-12))
            keep_ratio = max(0.0, 1.0 - trim_ratio)
            new_entry_px = old_entry_px
            new_entry_ts = int(existing.get("entry_ts") or fill_ts)
            new_fee = old_fee * keep_ratio
            if not dry_run:
                if fill and fill.get("okx_pnl") is not None:
                    net_pnl = float(fill["okx_pnl"]) - fill_fee
                    rec_fee = fill_fee
                else:
                    gross = (
                        (fill_px - old_entry_px) * filled * ct_val
                        if pos_side == "long"
                        else (old_entry_px - fill_px) * filled * ct_val
                    )
                    net_pnl = gross - (old_fee * trim_ratio) - fill_fee
                    rec_fee = (old_fee * trim_ratio) + fill_fee
                _append_closed_trade_record(
                    ledger,
                    {
                        "phase": "v2",
                        "engine": "engine1",
                        "strategy": "引擎一：每日 1/7 平滑強弱配對",
                        "inst_id": inst_id,
                        "inst_type": "SWAP",
                        "pos_side": pos_side,
                        "sz": filled,
                        "entry_price": old_entry_px,
                        "exit_price": fill_px,
                        "entry_ts": new_entry_ts,
                        "exit_ts": fill_ts,
                        "pnl_usdt": round(net_pnl, 6),
                        "fee": round(rec_fee, 6),
                        "exit_reason": "跌出榜平滑清倉" if final_sz <= 0 else "每日 1/7 調倉減倉",
                        "ord_id": str(fill.get("ord_id") or "") if fill else "",
                        "trade_id": str(fill.get("trade_id") or "") if fill else "",
                        "trade_ids": list(fill.get("trade_ids") or []) if fill else [],
                        "is_partial": final_sz > 0,
                    },
                    engine_state=e1,
                    update_engine_realized=True,
                )

        if final_sz <= 0:
            orders_executed.append(
                {
                    "engine": "engine1",
                    "action": "CLOSE",
                    "inst_id": inst_id,
                    "pos_side": pos_side,
                    "sz": filled,
                    "final_sz": 0.0,
                    "avg_px": fill_px,
                    "notional_usdt": round(filled * ct_val * fill_px, 2),
                    "stop_loss": None,
                }
            )
            continue

        new_positions[inst_id] = {
            "inst_id": inst_id,
            "pos_side": pos_side,
            "sz": final_sz,
            "ct_val": ct_val,
            "lot_sz": lot_sz,
            "tick_sz": tick_sz,
            "entry_price": new_entry_px,
            "entry_ts": new_entry_ts,
            "weight_leg": tgt["weight_leg"],
            "weight_gross": tgt["weight_gross"],
            "notional_usdt": round(final_sz * ct_val * fill_px, 4),
            "stop_loss": calc_short_stop_loss_price(new_entry_px, tick_sz, SHORT_STOP_LOSS_PCT) if pos_side == "short" else None,
            "algo_id": "",
            "sl_verified": False,
            "fee": new_fee,
        }
        orders_executed.append(
            {
                "engine": "engine1",
                "action": action_lbl,
                "inst_id": inst_id,
                "pos_side": pos_side,
                "sz": filled,
                "final_sz": final_sz,
                "avg_px": fill_px,
                "entry_price": round(new_entry_px, 8),
                "notional_usdt": round(filled * ct_val * fill_px, 2),
                "stop_loss": new_positions[inst_id]["stop_loss"],
            }
        )

    # Step 4: Attach & verify -35% hard stop-loss ONLY on SHORT positions (NEVER on LONGs!)
    pending_algos: list[dict[str, Any]] = []
    if not dry_run:
        try:
            pending_algos = client.get_pending_algos("conditional", "SWAP")
        except OKXAPIError:
            pending_algos = []

    for inst_id, pos in sorted(new_positions.items()):
        if pos["pos_side"] == "short":
            try:
                sl_res = place_or_verify_short_sl(
                    client=client,
                    pos=pos,
                    tick_sz=float(pos.get("tick_sz") or 0.0001),
                    pending_algos=pending_algos,
                    dry_run=dry_run,
                    tag_suffix=tag_base,
                )
                sl_orders.append(sl_res)
            except OKXAPIError as exc:
                msg = f"引擎一空單掛載 -35% 停損單失敗 {inst_id}: {exc}"
                logger.error(msg)
                errors.append(msg)
        else:
            pos["stop_loss"] = None
            pos["algo_id"] = ""
            pos["sl_verified"] = False

    if not dry_run:
        e1["positions"] = new_positions
        e1["rebalance_mode"] = "daily_smooth_1_7"
        e1["name_zh"] = "引擎一：每日 1/7 平滑強弱配對合約"
        e1["current_week_leverage"] = float(plan["week_leverage"])
        e1["current_ref_vol_28d"] = plan["ref_vol_28d"]
        e1["last_rebal_date"] = today_str
        e1["last_rebal_week"] = plan["week_key"]
        e1["last_rebal_utc"] = now_iso
        e1["last_selection_meta"] = plan["selection_meta"]
        if e1.get("stopped_today_date") != today_str:
            e1["stopped_today_date"] = today_str
            e1["stopped_today"] = []
        rebalance_unscaled_1x_reference(
            state=e1,
            long_weights=plan["long_weights"],
            short_weights=plan["short_weights"],
            bundles=snapshot["bundles"],
            now_ms=now_ms,
            latest_closed_bar_ts=int(snapshot["latest_closed_bar_ts"]),
        )

    return {
        "did_rebalance": True,
        "rebalance_mode": "daily_smooth_1_7",
        "rebal_date": today_str,
        "week_leverage": plan["week_leverage"],
        "orders_executed": orders_executed,
        "sl_orders": sl_orders,
        "targets_count": len(targets),
        "skipped_small": plan.get("skipped_small", []),
        "skipped_micro": plan.get("skipped_micro", []),
        "dust_closed": plan.get("dust_closed", []),
        "skipped_stopped_today": plan.get("skipped_stopped_today", []),
    }


def _live_carry_short_sz(client: OKXClient, ledger: dict[str, Any], swap_id: str) -> Optional[float]:
    """Actual carry short size on OKX (minus Engine 1's own short). None = could not be verified."""
    try:
        rows = client.get_positions("SWAP")
    except OKXAPIError as exc:
        logger.warning("查詢套利永續實際倉位失敗 %s：%s", swap_id, exc)
        return None
    live = sum(
        abs(float(p.get("pos") or 0.0))
        for p in rows
        if p.get("instId") == swap_id and str(p.get("posSide") or "") == "short"
    )
    e1_pos = ledger.get("engine1", {}).get("positions", {}).get(swap_id) or {}
    if e1_pos.get("pos_side") == "short":
        live -= float(e1_pos.get("sz") or 0.0)
    return max(0.0, live)


def _settle_carry_short_reduction(
    client: OKXClient,
    ledger: dict[str, Any],
    swap_id: str,
    pos: dict[str, Any],
    want_sz: float,
    fill: Optional[dict[str, Any]],
) -> tuple[float, float, float]:
    """Book ONLY the confirmed filled part of a buy-to-close; returns (net_pnl, fee, filled_sz).

    If the order was rejected / not fully confirmed, swap_sz is re-synced to the live OKX size.
    Contracts that disappeared without a known fill price go to unpriced_swap_sz, never into PnL.
    """
    old_sz = float(pos.get("swap_sz") or 0.0)
    filled = min(old_sz, float(fill["filled_sz"])) if fill else 0.0
    pnl = 0.0
    fee = 0.0
    if filled > 0 and fill:
        fee = abs(float(fill["fee"]))
        if fill.get("okx_pnl") is not None:
            pnl = float(fill["okx_pnl"]) - fee
        else:
            pnl = (float(pos["entry_perp_px"]) - float(fill["avg_px"])) * filled * float(pos.get("ct_val") or 1.0) - fee
    left = _decimal_adjust_sz(old_sz, -filled, 0.0)
    if filled < want_sz - 1e-9:
        live = _live_carry_short_sz(client, ledger, swap_id)
        if live is not None and live < left - 1e-9:
            pos["unpriced_swap_sz"] = float(pos.get("unpriced_swap_sz") or 0.0) + (left - live)
            left = live
    pos["swap_sz"] = left
    return pnl, fee, filled


def _book_carry_pnl(e2: dict[str, Any], pos: dict[str, Any], pnl: float, fee: float) -> None:
    """Add realized carry PnL once to the engine total and remember it for audit."""
    e2["realized_pnl_usdt"] = round(float(e2.get("realized_pnl_usdt") or 0.0) + pnl, 6)
    pos["booked_pnl_usdt"] = round(float(pos.get("booked_pnl_usdt") or 0.0) + pnl, 6)
    pos["booked_fee_usdt"] = round(float(pos.get("booked_fee_usdt") or 0.0) + fee, 6)


def _close_carry_on_okx(
    client: OKXClient,
    ledger: dict[str, Any],
    e2: dict[str, Any],
    item: dict[str, Any],
    avail_ccy_map: dict[str, dict[str, float]],
    spot_meta_map: dict[str, dict[str, Any]],
    now_ms: int,
    dry_run: bool,
    errors: list[str],
    tag_base: str,
) -> Optional[dict[str, Any]]:
    """Close both legs of a Carry position: market buy-to-close Short SWAP + market sell Spot (with retry).

    Writes EVERY filled SWAP or SPOT closing order immediately into ledger['closed_trades'] with
    OKX ord_id and trade_id so partial closes are never omitted.
    """
    swap_id = item["swap_id"]
    spot_id = item["spot_id"]
    pos = e2.get("carry_positions", {}).get(swap_id)
    if not pos:
        return None

    swap_sz = float(pos.get("swap_sz") or 0.0)
    spot_qty = float(pos.get("spot_qty") or 0.0)
    base_ccy = spot_id.split("-")[0]
    lot_sz = float(spot_meta_map.get(spot_id, {}).get("lotSz") or 0.000001)
    if not dry_run and avail_ccy_map:
        avail = max(0.0, float(avail_ccy_map.get(base_ccy, {}).get("avail") or 0.0))
        spot_qty = round_size_to_lot(min(spot_qty, avail), lot_sz)

    swap_fill = None
    spot_fills: list[dict[str, Any]] = []
    if swap_sz > 0:
        try:
            swap_fill = _place_swap_market_order(
                client=client,
                ledger=ledger,
                inst_id=swap_id,
                side="buy",
                pos_side="short",
                sz=swap_sz,
                ref_price=float(item["perp_px"]),
                reduce_only=True,
                cl_ord_id=_make_cl_id("E2CP", swap_id, tag_base),
                dry_run=dry_run,
                tag_info={"engine": "engine2_carry", "action": f"CARRY_CLOSE_{item['reason']}"},
            )
        except OKXAPIError as exc:
            errors.append(f"引擎二套利平空單失敗 {swap_id}: {exc}")

    if spot_qty > 0:
        try:
            spot_fills = _place_spot_sell_with_retry(
                client=client,
                ledger=ledger,
                spot_id=spot_id,
                qty=spot_qty,
                ref_price=float(item["spot_px"]),
                lot_sz=lot_sz,
                cl_prefix="E2CS",
                tag_base=tag_base,
                dry_run=dry_run,
                tag_info={"engine": "engine2_carry", "action": f"CARRY_CLOSE_{item['reason']}"},
                max_retries=5,
                sleep_sec=1.0,
            )
        except OKXAPIError as exc:
            errors.append(f"引擎二套利賣現貨失敗 {spot_id}: {exc}")

    if not dry_run:
        created_recs: list[dict[str, Any]] = []
        used_okx_native_pnl = bool(swap_fill and swap_fill.get("okx_pnl") is not None)

        # Perp leg: a rejected or unfilled order must never book PnL from a reference price
        if swap_sz > 0:
            perp_pnl, perp_fee, perp_filled = _settle_carry_short_reduction(client, ledger, swap_id, pos, swap_sz, swap_fill)
            if perp_filled > 0 and swap_fill:
                _book_carry_pnl(e2, pos, perp_pnl, perp_fee)
                swap_rec = {
                    "phase": "v2",
                    "engine": "engine2_carry",
                    "strategy": "引擎二：閒錢老幣套利",
                    "inst_id": swap_id,
                    "inst_type": "SWAP",
                    "pos_side": "short",
                    "sz": perp_filled,
                    "entry_price": float(pos["entry_perp_px"]),
                    "exit_price": float(swap_fill["avg_px"]),
                    "entry_ts": int(pos.get("entry_ts") or now_ms),
                    "exit_ts": int(swap_fill.get("fill_ts") or now_ms),
                    "pnl_usdt": round(perp_pnl, 6),
                    "fee": round(perp_fee, 6),
                    "exit_reason": f"套利平倉合約腿 ({item['reason']})",
                    "ord_id": str(swap_fill.get("ord_id") or ""),
                    "trade_id": str(swap_fill.get("trade_id") or ""),
                    "trade_ids": list(swap_fill.get("trade_ids") or []),
                    "is_partial": float(pos["swap_sz"]) > 0,
                }
                _append_closed_trade_record(ledger, swap_rec, engine_state=None, update_engine_realized=False)
                created_recs.append(swap_rec)

        # Spot leg: book each filled sell order 1:1 into closed_trades
        sold_total = 0.0
        s_exit_px = float(item["spot_px"])
        for sf in spot_fills:
            sold_part = float(sf.get("filled_sz") or 0.0)
            if sold_part <= 0:
                continue
            s_px = float(sf.get("avg_px") or item["spot_px"])
            s_exit_px = s_px
            sold_total += sold_part
            spot_fee = abs(float(sf["fee"])) if sf.get("fee_ccy") == "USDT" else 0.0
            spot_pnl = (s_px - float(pos["entry_spot_px"])) * sold_part - spot_fee
            _book_carry_pnl(e2, pos, spot_pnl, spot_fee)
            spot_rec = {
                "phase": "v2",
                "engine": "engine2_carry",
                "strategy": "引擎二：閒錢老幣套利",
                "inst_id": spot_id,
                "inst_type": "SPOT",
                "pos_side": "spot",
                "sz": sold_part,
                "entry_price": float(pos["entry_spot_px"]),
                "exit_price": s_px,
                "entry_ts": int(pos.get("entry_ts") or now_ms),
                "exit_ts": int(sf.get("fill_ts") or now_ms),
                "pnl_usdt": round(spot_pnl, 6),
                "fee": round(spot_fee, 6),
                "exit_reason": f"套利平倉現貨腿 ({item['reason']})",
                "ord_id": str(sf.get("ord_id") or ""),
                "trade_id": str(sf.get("trade_id") or ""),
                "trade_ids": list(sf.get("trade_ids") or []),
                "is_partial": len(spot_fills) > 1 or float(pos["swap_sz"]) > 0,
            }
            _append_closed_trade_record(ledger, spot_rec, engine_state=None, update_engine_realized=False)
            created_recs.append(spot_rec)

        missing_spot = max(0.0, float(pos["spot_qty"]) - spot_qty)
        if missing_spot * s_exit_px >= 5.0:
            pos["unpriced_spot_qty"] = float(pos.get("unpriced_spot_qty") or 0.0) + missing_spot
        pos["spot_qty"] = max(0.0, spot_qty - sold_total)

        if float(pos["swap_sz"]) > 0 or float(pos["spot_qty"]) * s_exit_px >= 5.0:
            errors.append(
                f"引擎二套利未完全平倉 {swap_id}：剩永續 {float(pos['swap_sz']):g} 張、現貨 {float(pos['spot_qty']):g}，保留在帳本"
            )
            return {
                "engine": "engine2_carry",
                "action": f"CLOSE_PARTIAL_{item['reason']}",
                "swap_id": swap_id,
                "spot_id": spot_id,
                "spot_qty": sold_total,
                "swap_sz": float(swap_fill["filled_sz"]) if swap_fill else 0.0,
            }

        # Deduct entry_fee_usdt only in legacy/fallback mode (when OKX native pnl/open_fee wasn't used)
        entry_fee = float(pos.get("entry_fee_usdt") or 0.0)
        if entry_fee > 0 and not used_okx_native_pnl and not pos.get("open_fee_recorded_separately"):
            _book_carry_pnl(e2, pos, -entry_fee, entry_fee)
            if created_recs:
                created_recs[-1]["pnl_usdt"] = round(float(created_recs[-1]["pnl_usdt"]) - entry_fee, 6)
                created_recs[-1]["fee"] = round(float(created_recs[-1]["fee"]) + entry_fee, 6)

        unpriced = []
        if float(pos.get("unpriced_swap_sz") or 0.0) > 0:
            unpriced.append(f"永續 {float(pos['unpriced_swap_sz']):g} 張")
        if float(pos.get("unpriced_spot_qty") or 0.0) > 0:
            unpriced.append(f"現貨 {float(pos['unpriced_spot_qty']):g}")
        if unpriced and created_recs:
            created_recs[-1]["pnl_incomplete"] = True
            created_recs[-1]["pnl_note"] = "、".join(unpriced) + " 找不到成交價，未計入損益"
            if not (swap_fill and float(swap_fill.get("filled_sz") or 0.0) > 0):
                created_recs[-1]["exit_perp_price"] = None

        if item.get("is_cb") and created_recs:
            e2.setdefault("cb_events", []).append({**created_recs[-1], "cb_meta": item.get("cb_meta", {})})
            e2["cb_events"] = e2["cb_events"][-200:]
        del e2["carry_positions"][swap_id]

    return {
        "engine": "engine2_carry",
        "action": f"CLOSE_{item['reason']}",
        "swap_id": swap_id,
        "spot_id": spot_id,
        "spot_qty": spot_qty,
        "swap_sz": swap_sz,
    }


def _adjust_carry_on_okx(
    client: OKXClient,
    ledger: dict[str, Any],
    e2: dict[str, Any],
    item: dict[str, Any],
    avail_ccy_map: dict[str, dict[str, float]],
    spot_meta_map: dict[str, dict[str, Any]],
    swap_meta_map: dict[str, dict[str, Any]],
    dry_run: bool,
    errors: list[str],
    tag_base: str,
) -> Optional[dict[str, Any]]:
    """Proportionally scale down or drift-rebalance both legs of an open Carry position.

    Every partial reduce/sell is immediately written to ledger['closed_trades'] with ord_id & trade_id.
    """
    swap_id = item["swap_id"]
    spot_id = item["spot_id"]
    pos = e2.get("carry_positions", {}).get(swap_id)
    if not pos:
        return None

    old_spot = float(pos.get("spot_qty") or 0.0)
    old_swap = float(pos.get("swap_sz") or 0.0)
    new_spot = float(item["new_spot_qty"])
    new_swap = float(item["new_swap_sz"])

    d_spot = new_spot - old_spot
    d_swap = new_swap - old_swap
    spot_lot = float(spot_meta_map.get(spot_id, {}).get("lotSz") or 0.000001)
    swap_lot = float(swap_meta_map.get(swap_id, {}).get("lotSz") or 1.0)

    spot_ord_qty = round_size_to_lot(abs(d_spot), spot_lot)
    swap_ord_sz = round_size_to_lot(abs(d_swap), swap_lot)

    base_ccy = spot_id.split("-")[0]
    if d_spot < 0 and not dry_run and base_ccy in avail_ccy_map:
        avail = max(0.0, float(avail_ccy_map[base_ccy].get("avail") or 0.0))
        spot_ord_qty = round_size_to_lot(min(spot_ord_qty, avail), spot_lot)

    swap_fill = None
    if swap_ord_sz > 0:
        try:
            swap_fill = _place_swap_market_order(
                client=client,
                ledger=ledger,
                inst_id=swap_id,
                side="buy" if d_swap < 0 else "sell",
                pos_side="short",
                sz=swap_ord_sz,
                ref_price=float(item["perp_px"]),
                reduce_only=(d_swap < 0),
                cl_ord_id=_make_cl_id("E2AP", swap_id, tag_base),
                dry_run=dry_run,
                tag_info={"engine": "engine2_carry", "action": f"CARRY_{item['reason']}"},
            )
        except OKXAPIError as exc:
            errors.append(f"引擎二套利調整永續腿失敗 {swap_id}: {exc}")

        if not dry_run and d_swap < 0:
            perp_pnl, perp_fee, perp_filled = _settle_carry_short_reduction(
                client, ledger, swap_id, pos, swap_ord_sz, swap_fill
            )
            if perp_filled > 0 and swap_fill:
                _book_carry_pnl(e2, pos, perp_pnl, perp_fee)
                _append_closed_trade_record(
                    ledger,
                    {
                        "phase": "v2",
                        "engine": "engine2_carry",
                        "strategy": "引擎二：閒錢老幣套利",
                        "inst_id": swap_id,
                        "inst_type": "SWAP",
                        "pos_side": "short",
                        "sz": perp_filled,
                        "entry_price": float(pos["entry_perp_px"]),
                        "exit_price": float(swap_fill["avg_px"]),
                        "entry_ts": int(pos.get("entry_ts") or int(datetime.now(timezone.utc).timestamp() * 1000)),
                        "exit_ts": int(swap_fill.get("fill_ts") or int(datetime.now(timezone.utc).timestamp() * 1000)),
                        "pnl_usdt": round(perp_pnl, 6),
                        "fee": round(perp_fee, 6),
                        "exit_reason": f"套利再平衡減倉 ({item['reason']})",
                        "ord_id": str(swap_fill.get("ord_id") or ""),
                        "trade_id": str(swap_fill.get("trade_id") or ""),
                        "trade_ids": list(swap_fill.get("trade_ids") or []),
                        "is_partial": float(pos["swap_sz"]) > 0,
                    },
                    engine_state=None,
                    update_engine_realized=False,
                )
        elif not dry_run and swap_fill and float(swap_fill["filled_sz"]) > 0:
            added = float(swap_fill["filled_sz"])
            new_tot_swap = _decimal_adjust_sz(old_swap, added, swap_lot)
            pos["entry_perp_px"] = (
                old_swap * float(pos["entry_perp_px"]) + added * float(swap_fill["avg_px"])
            ) / max(new_tot_swap, 1e-12)
            pos["swap_sz"] = new_tot_swap
            pos["entry_fee_usdt"] = float(pos.get("entry_fee_usdt") or 0.0) + abs(float(swap_fill["fee"]))
            _record_swap_open_fee(ledger, str(swap_fill.get("ord_id") or ""), abs(float(swap_fill["fee"])))

    if spot_ord_qty > 0 and spot_ord_qty * float(item["spot_px"]) >= 5.0:
        try:
            if d_spot < 0:
                s_fills = _place_spot_sell_with_retry(
                    client=client,
                    ledger=ledger,
                    spot_id=spot_id,
                    qty=spot_ord_qty,
                    ref_price=float(item["spot_px"]),
                    lot_sz=spot_lot,
                    cl_prefix="E2AS",
                    tag_base=tag_base,
                    dry_run=dry_run,
                    tag_info={"engine": "engine2_carry", "action": f"CARRY_{item['reason']}"},
                    max_retries=5,
                    sleep_sec=1.0,
                )
                if not dry_run:
                    rem_spot = old_spot
                    for fill in s_fills:
                        sold = min(rem_spot, float(fill["filled_sz"]))
                        if sold <= 0:
                            continue
                        spot_avg = float(fill["avg_px"])
                        spot_fee = abs(float(fill["fee"])) if fill.get("fee_ccy") == "USDT" else 0.0
                        spot_pnl = (spot_avg - float(pos["entry_spot_px"])) * sold - spot_fee
                        _book_carry_pnl(e2, pos, spot_pnl, spot_fee)
                        rem_spot = max(0.0, rem_spot - sold)
                        _append_closed_trade_record(
                            ledger,
                            {
                                "phase": "v2",
                                "engine": "engine2_carry",
                                "strategy": "引擎二：閒錢老幣套利",
                                "inst_id": spot_id,
                                "inst_type": "SPOT",
                                "pos_side": "spot",
                                "sz": sold,
                                "entry_price": float(pos["entry_spot_px"]),
                                "exit_price": spot_avg,
                                "entry_ts": int(pos.get("entry_ts") or int(datetime.now(timezone.utc).timestamp() * 1000)),
                                "exit_ts": int(fill.get("fill_ts") or int(datetime.now(timezone.utc).timestamp() * 1000)),
                                "pnl_usdt": round(spot_pnl, 6),
                                "fee": round(spot_fee, 6),
                                "exit_reason": f"套利再平衡現貨減倉 ({item['reason']})",
                                "ord_id": str(fill.get("ord_id") or ""),
                                "trade_id": str(fill.get("trade_id") or ""),
                                "trade_ids": list(fill.get("trade_ids") or []),
                                "is_partial": rem_spot > 1e-6,
                            },
                            engine_state=None,
                            update_engine_realized=False,
                        )
                    pos["spot_qty"] = rem_spot
            else:
                fill = _place_spot_market_order(
                    client=client,
                    ledger=ledger,
                    spot_id=spot_id,
                    side="buy",
                    qty=spot_ord_qty,
                    ref_price=float(item["spot_px"]),
                    cl_ord_id=_make_cl_id("E2AS", spot_id, tag_base),
                    dry_run=dry_run,
                    tag_info={"engine": "engine2_carry", "action": f"CARRY_{item['reason']}"},
                )
                if not dry_run and fill:
                    spot_avg = float(fill["avg_px"])
                    spot_fee = abs(float(fill["fee"])) if fill.get("fee_ccy") == "USDT" else 0.0
                    bought = float(fill["net_base_qty"])
                    if bought > 0:
                        pos["entry_spot_px"] = (
                            old_spot * float(pos["entry_spot_px"]) + bought * spot_avg
                        ) / (old_spot + bought)
                        pos["entry_fee_usdt"] = float(pos.get("entry_fee_usdt") or 0.0) + spot_fee
                    pos["spot_qty"] = old_spot + bought
        except OKXAPIError as exc:
            errors.append(f"引擎二套利調整現貨腿失敗 {spot_id}: {exc}")

    if not dry_run:
        pos["last_spot_px"] = float(item["spot_px"])
        pos["last_perp_px"] = float(item["perp_px"])

    return {
        "engine": "engine2_carry",
        "action": f"ADJUST_{item['reason']}",
        "swap_id": swap_id,
        "spot_id": spot_id,
        "new_spot_qty": new_spot,
        "new_swap_sz": new_swap,
    }


def execute_engine2_plan(
    client: OKXClient,
    ledger: dict[str, Any],
    plan: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
    dry_run: bool,
    errors: list[str],
    btc_eth_lev: int = 5,
    default_lev: int = 3,
) -> dict[str, Any]:
    """Execute Engine 2 action queues in strict priority order:
      1. carry_exits
      2. carry_scaledowns  (releases cash BEFORE Spot buys!)
      3. spot_sells
      4. spot_buys
      5. carry_rebalances
      6. carry_entries
    """
    e2 = ledger["engine2"]
    now_ms = int(now_utc.timestamp() * 1000)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    tag_base = str(now_ms)[-9:]
    spot_meta_map: dict[str, dict[str, Any]] = snapshot.get("spot_meta", {})
    swap_meta_map: dict[str, dict[str, Any]] = snapshot.get("swap_meta", {})
    spot_prices: dict[str, float] = snapshot.get("spot_prices", {})
    swap_prices: dict[str, float] = snapshot.get("swap_prices", {})

    avail_ccy_map: dict[str, dict[str, float]] = {}
    if not dry_run:
        try:
            _, _, avail_ccy_map = _extract_all_balances(client.get_balance(""))
        except OKXAPIError as exc:
            logger.warning("引擎二執行前查詢餘額失敗：%s", exc)

    orders_executed: list[dict[str, Any]] = []

    # 1. Carry Circuit Breakers & Weak-Funding Exits
    for item in plan["carry_exits"]:
        res = _close_carry_on_okx(
            client, ledger, e2, item, avail_ccy_map, spot_meta_map, now_ms, dry_run, errors, tag_base
        )
        if res:
            orders_executed.append(res)

    # 2. Priority Carry Scale-Downs (MUST run BEFORE Spot Buys!)
    for item in plan["carry_scaledowns"]:
        if item["action"] == "CARRY_CLOSE":
            res = _close_carry_on_okx(
                client, ledger, e2, item, avail_ccy_map, spot_meta_map, now_ms, dry_run, errors, tag_base
            )
        else:
            res = _adjust_carry_on_okx(
                client, ledger, e2, item, avail_ccy_map, spot_meta_map, swap_meta_map, dry_run, errors, tag_base
            )
        if res:
            orders_executed.append(res)

    # 3. Spot MA50 Sells FIRST (releases cash for Spot Buys)
    for item in plan["spot_sells"]:
        spot_id = item["spot_id"]
        qty = float(item["order_qty"])
        base_ccy = spot_id.split("-")[0]
        lot_sz = float(spot_meta_map.get(spot_id, {}).get("lotSz") or 0.000001)
        if not dry_run and base_ccy in avail_ccy_map:
            avail = max(0.0, float(avail_ccy_map[base_ccy].get("avail") or 0.0))
            qty = round_size_to_lot(min(qty, avail), lot_sz)
        if qty <= 0:
            continue
        try:
            s_fills = _place_spot_sell_with_retry(
                client=client,
                ledger=ledger,
                spot_id=spot_id,
                qty=qty,
                ref_price=float(item["ref_price"]),
                lot_sz=lot_sz,
                cl_prefix="E2SS",
                tag_base=tag_base,
                dry_run=dry_run,
                tag_info={"engine": "engine2_spot", "action": item["action"]},
                max_retries=5,
                sleep_sec=1.0,
            )
            sold_total = 0.0
            last_px = float(item["ref_price"])
            if s_fills and not dry_run:
                pos = e2["spot_positions"].get(spot_id)
                for fill in s_fills:
                    sold = float(fill.get("filled_sz") or 0.0)
                    if sold <= 0 or not pos:
                        continue
                    exit_px = float(fill["avg_px"])
                    last_px = exit_px
                    sold_total += sold
                    spot_fee = abs(float(fill["fee"])) if fill.get("fee_ccy") == "USDT" else 0.0
                    pnl = (exit_px - float(pos["entry_price"])) * sold - spot_fee
                    rem = max(0.0, float(pos["qty"]) - sold)
                    is_full_close = item["action"] == "SPOT_MA50_EXIT" or rem * exit_px < 5.0
                    _append_closed_trade_record(
                        ledger,
                        {
                            "phase": "v2",
                            "engine": "engine2_spot",
                            "strategy": "引擎二：現貨 50 日均線",
                            "inst_id": spot_id,
                            "inst_type": "SPOT",
                            "pos_side": "spot",
                            "sz": sold,
                            "entry_price": float(pos["entry_price"]),
                            "exit_price": exit_px,
                            "entry_ts": int(pos.get("entry_ts") or now_ms),
                            "exit_ts": int(fill["fill_ts"]),
                            "pnl_usdt": round(pnl, 6),
                            "fee": round(spot_fee, 6),
                            "exit_reason": "跌破 50 日均線轉回現金" if is_full_close else "現貨權重調降減倉",
                            "ord_id": str(fill.get("ord_id") or ""),
                            "trade_id": str(fill.get("trade_id") or ""),
                            "trade_ids": list(fill.get("trade_ids") or []),
                            "is_partial": not is_full_close,
                        },
                        engine_state=e2,
                        update_engine_realized=True,
                    )
                    pos["qty"] = rem
                    pos["last_px"] = exit_px
                if pos and (item["action"] == "SPOT_MA50_EXIT" and float(pos["qty"]) * last_px < 5.0 or float(pos["qty"]) * last_px < 5.0):
                    del e2["spot_positions"][spot_id]
            orders_executed.append(
                {
                    "engine": "engine2_spot",
                    "action": item["action"],
                    "inst_id": spot_id,
                    "side": "sell",
                    "qty": sold_total if (not dry_run and sold_total > 0) else qty,
                    "avg_px": last_px,
                    "notional_usdt": round((sold_total if (not dry_run and sold_total > 0) else qty) * last_px, 2),
                }
            )
        except OKXAPIError as exc:
            errors.append(f"引擎二現貨賣出失敗 {spot_id}: {exc}")

    # 4. Spot MA50 Buys
    for item in plan["spot_buys"]:
        spot_id = item["spot_id"]
        qty = float(item["order_qty"])
        if qty <= 0:
            continue
        try:
            fill = _place_spot_market_order(
                client=client,
                ledger=ledger,
                spot_id=spot_id,
                side="buy",
                qty=qty,
                ref_price=float(item["ref_price"]),
                cl_ord_id=_make_cl_id("E2SB", spot_id, tag_base),
                dry_run=dry_run,
                tag_info={"engine": "engine2_spot", "action": item["action"], "weight_pct": item["weight_pct"]},
            )
            if fill and fill["net_base_qty"] > 0 and not dry_run:
                bought_net = float(fill["net_base_qty"])
                avg_px = float(fill["avg_px"])
                pos = e2["spot_positions"].get(spot_id)
                if pos:
                    old_q = float(pos["qty"])
                    tot_q = old_q + bought_net
                    pos["entry_price"] = (old_q * float(pos["entry_price"]) + bought_net * avg_px) / max(tot_q, 1e-12)
                    pos["qty"] = tot_q
                    pos["last_px"] = avg_px
                    pos["weight_pct"] = item["weight_pct"]
                else:
                    e2["spot_positions"][spot_id] = {
                        "inst_id": spot_id,
                        "qty": bought_net,
                        "entry_price": avg_px,
                        "last_px": avg_px,
                        "entry_ts": int(fill["fill_ts"]),
                        "weight_pct": item["weight_pct"],
                    }
            orders_executed.append(
                {
                    "engine": "engine2_spot",
                    "action": item["action"],
                    "inst_id": spot_id,
                    "side": "buy",
                    "qty": fill["net_base_qty"] if fill else qty,
                    "avg_px": fill["avg_px"] if fill else item["ref_price"],
                    "notional_usdt": round(
                        (fill["net_base_qty"] if fill else qty) * (fill["avg_px"] if fill else item["ref_price"]), 2
                    ),
                }
            )
        except OKXAPIError as exc:
            errors.append(f"引擎二現貨買進失敗 {spot_id}: {exc}")

    # 5. Carry Upward Drift Rebalances
    for item in plan["carry_rebalances"]:
        res = _adjust_carry_on_okx(
            client, ledger, e2, item, avail_ccy_map, spot_meta_map, swap_meta_map, dry_run, errors, tag_base
        )
        if res:
            orders_executed.append(res)

    # 6. New Veteran Carry Entries (Buy Spot + Short Equal SWAP; atomic rollback if 2nd leg fails!)
    for item in plan["carry_entries"]:
        swap_id = item["swap_id"]
        spot_id = item["spot_id"]
        spot_qty = float(item["spot_qty"])
        swap_sz = float(item["swap_sz"])
        ct_val = float(item["ct_val"])

        if not ensure_position_mode(client, ledger, dry_run):
            errors.append("無法確認雙向持倉模式，略過本次套利開倉")
            break

        if not dry_run:
            lev = get_leverage_cap(
                swap_id,
                btc_eth_lev=btc_eth_lev,
                default_lev=default_lev,
                inst_max_lever=float(swap_meta_map.get(swap_id, {}).get("lever") or 5.0),
            )
            try:
                client.set_leverage(swap_id, lev, mgn_mode="cross", pos_side="short")
            except OKXAPIError as exc:
                logger.warning("套利設定永續空單槓桿失敗 %s：%s", swap_id, exc)

        # Leg 1: Short SWAP
        try:
            swap_fill = _place_swap_market_order(
                client=client,
                ledger=ledger,
                inst_id=swap_id,
                side="sell",
                pos_side="short",
                sz=swap_sz,
                ref_price=float(item["perp_px"]),
                reduce_only=False,
                cl_ord_id=_make_cl_id("E2NP", swap_id, tag_base),
                dry_run=dry_run,
                tag_info={"engine": "engine2_carry", "action": "CARRY_ENTRY_PERP", "entry_avg_8h": item["entry_avg_8h"]},
            )
        except OKXAPIError as exc:
            errors.append(f"引擎二套利開空永續失敗 {swap_id}: {exc}")
            continue

        if not swap_fill or swap_fill["filled_sz"] <= 0:
            errors.append(f"引擎二套利永續空單未成交 {swap_id}")
            continue
        if not dry_run:
            _record_swap_open_fee(ledger, str(swap_fill.get("ord_id") or ""), abs(float(swap_fill["fee"])))

        def _book_carry_swap_trim(trim_fill: Optional[dict[str, Any]], reason_zh: str, is_part: bool) -> None:
            if dry_run or not trim_fill or float(trim_fill.get("filled_sz") or 0.0) <= 0:
                return
            t_sz = float(trim_fill["filled_sz"])
            t_px = float(trim_fill["avg_px"])
            t_fee = abs(float(trim_fill["fee"]))
            t_pnl = (
                (float(trim_fill["okx_pnl"]) - t_fee)
                if trim_fill.get("okx_pnl") is not None
                else ((float(swap_fill["avg_px"]) - t_px) * t_sz * ct_val - t_fee)
            )
            _append_closed_trade_record(
                ledger,
                {
                    "phase": "v2",
                    "engine": "engine2_carry",
                    "strategy": "引擎二：閒錢老幣套利",
                    "inst_id": swap_id,
                    "inst_type": "SWAP",
                    "pos_side": "short",
                    "sz": t_sz,
                    "entry_price": float(swap_fill["avg_px"]),
                    "exit_price": t_px,
                    "entry_ts": int(swap_fill.get("fill_ts") or now_ms),
                    "exit_ts": int(trim_fill.get("fill_ts") or now_ms),
                    "pnl_usdt": round(t_pnl, 6),
                    "fee": round(t_fee, 6),
                    "exit_reason": reason_zh,
                    "ord_id": str(trim_fill.get("ord_id") or ""),
                    "trade_id": str(trim_fill.get("trade_id") or ""),
                    "trade_ids": list(trim_fill.get("trade_ids") or []),
                    "is_partial": is_part,
                },
                engine_state=e2,
                update_engine_realized=True,
            )

        # Leg 2: Buy Spot matched to filled SWAP base qty
        actual_swap_sz = float(swap_fill["filled_sz"])
        spot_lot = float(spot_meta_map.get(spot_id, {}).get("lotSz") or 0.000001)
        matched_spot_qty = round_size_to_lot(actual_swap_sz * ct_val, spot_lot)
        try:
            spot_fill = _place_spot_market_order(
                client=client,
                ledger=ledger,
                spot_id=spot_id,
                side="buy",
                qty=matched_spot_qty,
                ref_price=float(item["spot_px"]),
                cl_ord_id=_make_cl_id("E2NS", spot_id, tag_base),
                dry_run=dry_run,
                tag_info={"engine": "engine2_carry", "action": "CARRY_ENTRY_SPOT", "entry_avg_8h": item["entry_avg_8h"]},
            )
        except OKXAPIError as exc:
            errors.append(f"引擎二套利買現貨失敗 {spot_id}，立即回補平掉永續空單避免單腿曝險：{exc}")
            if not dry_run:
                try:
                    rb_fill = _place_swap_market_order(
                        client=client,
                        ledger=ledger,
                        inst_id=swap_id,
                        side="buy",
                        pos_side="short",
                        sz=actual_swap_sz,
                        ref_price=float(item["perp_px"]),
                        reduce_only=True,
                        cl_ord_id=_make_cl_id("E2RB", swap_id, tag_base),
                        dry_run=False,
                        tag_info={"engine": "engine2_carry", "action": "CARRY_ROLLBACK"},
                    )
                    _book_carry_swap_trim(rb_fill, "套利現貨買進失敗回補平空", False)
                except OKXAPIError as rb_exc:
                    errors.append(f"引擎二套利回補平空失敗 {swap_id}: {rb_exc}")
            continue

        if not spot_fill or spot_fill["net_base_qty"] <= 0:
            errors.append(f"引擎二套利現貨未成交 {spot_id}，回補平掉永續空單")
            if not dry_run:
                try:
                    rb_fill = _place_swap_market_order(
                        client=client,
                        ledger=ledger,
                        inst_id=swap_id,
                        side="buy",
                        pos_side="short",
                        sz=actual_swap_sz,
                        ref_price=float(item["perp_px"]),
                        reduce_only=True,
                        cl_ord_id=_make_cl_id("E2RB", swap_id, tag_base),
                        dry_run=False,
                        tag_info={"engine": "engine2_carry", "action": "CARRY_ROLLBACK"},
                    )
                    _book_carry_swap_trim(rb_fill, "套利現貨未成交回補平空", False)
                except OKXAPIError:
                    pass
            continue

        # Immediately trim excess Short SWAP if Spot only partially filled (prevents unhedged short!)
        filled_spot_net = float(spot_fill["net_base_qty"])
        swap_lot = float(swap_meta_map.get(swap_id, {}).get("lotSz") or 1.0)
        matched_swap_sz = round_size_to_lot(filled_spot_net / ct_val, swap_lot)
        excess_swap_sz = round_size_to_lot(actual_swap_sz - matched_swap_sz, swap_lot)
        if not dry_run and excess_swap_sz >= swap_lot and excess_swap_sz > 0:
            logger.warning(
                "引擎二套利現貨部分成交 (%s 實得 %.6g vs 目標 %.6g)，立即減倉多餘永續空單 %g 張保持 delta 中性",
                spot_id, filled_spot_net, matched_spot_qty, excess_swap_sz,
            )
            try:
                tr_fill = _place_swap_market_order(
                    client=client,
                    ledger=ledger,
                    inst_id=swap_id,
                    side="buy",
                    pos_side="short",
                    sz=excess_swap_sz,
                    ref_price=float(item["perp_px"]),
                    reduce_only=True,
                    cl_ord_id=_make_cl_id("E2TR", swap_id, tag_base),
                    dry_run=False,
                    tag_info={"engine": "engine2_carry", "action": "CARRY_PARTIAL_TRIM"},
                )
                _book_carry_swap_trim(tr_fill, "套利開倉現貨部分成交回補減空", True)
                actual_swap_sz = _decimal_adjust_sz(
                    actual_swap_sz,
                    -(float(tr_fill["filled_sz"]) if tr_fill and float(tr_fill.get("filled_sz") or 0.0) > 0 else excess_swap_sz),
                    swap_lot,
                )
            except OKXAPIError as trim_exc:
                errors.append(f"引擎二套利部分成交回補永續空單失敗 {swap_id}: {trim_exc}")

        if not dry_run:
            e2["carry_positions"][swap_id] = {
                "swap_symbol": swap_id,
                "spot_symbol": spot_id,
                "spot_qty": filled_spot_net,
                "swap_sz": actual_swap_sz,
                "ct_val": ct_val,
                "entry_spot_px": float(spot_fill["avg_px"]),
                "entry_perp_px": float(swap_fill["avg_px"]),
                "last_spot_px": float(spot_fill["avg_px"]),
                "last_perp_px": float(swap_fill["avg_px"]),
                "entry_ts": int(spot_fill["fill_ts"]),
                "entry_avg_8h": float(item["entry_avg_8h"]),
                "entry_fee_usdt": abs(float(swap_fill["fee"])),
                "open_fee_recorded_separately": True,
            }

        orders_executed.append(
            {
                "engine": "engine2_carry",
                "action": "CARRY_ENTRY",
                "swap_id": swap_id,
                "spot_id": spot_id,
                "spot_qty": spot_fill["net_base_qty"],
                "swap_sz": actual_swap_sz,
                "spot_px": spot_fill["avg_px"],
                "perp_px": swap_fill["avg_px"],
                "notional_usdt": round(spot_fill["net_base_qty"] * spot_fill["avg_px"], 2),
                "entry_avg_8h": item["entry_avg_8h"],
            }
        )

    if not dry_run:
        if plan["did_spot_check"]:
            e2["last_spot_daily_date"] = plan["today_str"]
            e2["last_spot_rebal_utc"] = now_iso
            e2["current_vt_scale"] = float(plan["vt_scale"])
            e2["current_ref_vol_28d"] = plan["ref_vol_28d"]
            e2["last_spot_meta"] = plan["spot_meta"]
            if plan.get("base_1x_spot_w") is not None:
                update_unscaled_spot_1x_positions(e2, plan["base_1x_spot_w"], spot_prices)

        spot_notl = sum(
            float(p["qty"]) * float(spot_prices.get(sid) or p.get("last_px") or 0.0)
            for sid, p in e2.get("spot_positions", {}).items()
        )
        carry_spot_notl = sum(
            float(p["spot_qty"]) * float(spot_prices.get(p["spot_symbol"]) or p.get("last_spot_px") or 0.0)
            for p in e2.get("carry_positions", {}).values()
        )
        e2_eq = float(e2.get("equity_usdt") or 0.0)
        if e2_eq > 0:
            # Verify utilization invariant post-execution (tiny market move tolerance 1%)
            assert_engine2_margin_utilization(e2_eq, spot_notl, carry_spot_notl, tol=0.01)

        free_cash = max(0.0, e2_eq - spot_notl - carry_spot_notl)
        e2["last_carry_meta"] = {
            "allowed_carry_cap_usdt": plan["allowed_carry_cap_usdt"],
            "spot_notional_usdt": round(spot_notl, 2),
            "carry_notional_usdt": round(carry_spot_notl, 2),
            "free_cash_usdt": round(free_cash, 2),
            "free_cash_pct": round((free_cash / e2_eq * 100.0) if e2_eq > 0 else 100.0, 2),
            "total_utilization_pct": round(((spot_notl + carry_spot_notl) / e2_eq * 100.0) if e2_eq > 0 else 0.0, 2),
            "candidates_top": plan["carry_candidates_diag"][:15],
        }
        e2["last_step_utc"] = now_iso

    return {
        "did_spot_check": plan["did_spot_check"],
        "vt_scale": plan["vt_scale"],
        "planned_utilization_pct": plan["planned_utilization_pct"],
        "orders_executed": orders_executed,
    }
