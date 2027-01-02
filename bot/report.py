"""Generate public GitHub Pages JSON data for V2 Dual-Engine Dashboard (Taipei time, zero secrets)."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bot.config import AppConfig
from bot.ledger import save_json
from bot.reconcile import build_okx_positions_view
from bot.safety import mask_secrets

TAIPEI_TZ = timezone(timedelta(hours=8))


# 2026-12-23 查出的歷史記帳疑點。只加提示，不改帳本數字；拿到交易所成交後再更正。
# key = (inst_id, exit_ts)
UNVERIFIED_TRADE_NOTES: dict[tuple[str, int], str] = {}


def round_price_sig(px: float, sig: int = 6) -> float:
    """Round price keeping at least `sig` significant digits for tiny prices."""
    if px == 0 or math.isnan(px) or math.isinf(px):
        return 0.0
    abs_px = abs(px)
    if abs_px >= 1.0:
        return round(px, 6)
    exp = int(math.floor(math.log10(abs_px)))
    decimals = max(6, sig - 1 - exp)
    return round(px, min(12, decimals))


def format_taipei_ts(ts_ms: int) -> str:
    if not ts_ms:
        return "-"
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=TAIPEI_TZ)
    return dt.strftime("%Y-%m-%d %H:%M")


def format_taipei_short_ts(ts_ms: int) -> str:
    if not ts_ms:
        return "-"
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=TAIPEI_TZ)
    return dt.strftime("%m/%d %H:%M")


def format_taipei_iso(iso_str: str | None) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M (台北)")
    except Exception:
        return iso_str


def format_taipei_dt(dt: datetime) -> str:
    return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S (台北時間)")


def compute_max_drawdown_pct(equities: list[float]) -> float:
    if not equities:
        return 0.0
    peak = equities[0]
    max_dd = 0.0
    for eq in equities:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (peak - eq) / peak * 100.0
            if dd > max_dd:
                max_dd = dd
    return round(max_dd, 2)


def is_confirmed_cash_flow(cf: dict[str, Any]) -> bool:
    """Only exchange-confirmed cash flows are treated as real deposits or withdrawals."""
    return str(cf.get("source") or "") == "okx_bills"


def drop_measurement_spike_points(
    eq_history: list[dict[str, Any]],
    jump_ratio: float = 1.8,
    revert_ratio: float = 1.15,
    lookahead: int = 8,
) -> list[dict[str, Any]]:
    """Drop brief equity readings that jump far above the last accepted value and then revert.

    These spikes are measurement glitches in the original equity history, not trading results.
    """
    if not eq_history:
        return []

    kept: list[dict[str, Any]] = [eq_history[0]]
    last_good = float(eq_history[0].get("equity") or 0.0)
    i = 1
    n = len(eq_history)
    while i < n:
        curr = float(eq_history[i].get("equity") or 0.0)
        if last_good > 0 and curr > last_good * jump_ratio:
            reverted_at: int | None = None
            for j in range(i, min(n, i + lookahead)):
                if float(eq_history[j].get("equity") or 0.0) <= last_good * revert_ratio:
                    reverted_at = j
                    break
            if reverted_at is not None:
                i = reverted_at
                continue
        kept.append(eq_history[i])
        last_good = curr
        i += 1
    return kept


def display_cash_flows_for_twr(
    eq_history: list[dict[str, Any]],
    cash_flows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Cash flows used only for displayed TWR.

    Confirmed exchange bills stay in. Inferred jumps stay out. A persistent upward
    rebase that is not a confirmed deposit is neutralized so it is not counted as profit.
    """
    confirmed = [c for c in cash_flows if is_confirmed_cash_flow(c)]
    display_cfs = list(confirmed)
    if len(eq_history) < 2:
        return display_cfs

    for i in range(1, len(eq_history)):
        prev_eq = float(eq_history[i - 1].get("equity") or 0.0)
        curr_eq = float(eq_history[i].get("equity") or 0.0)
        if prev_eq <= 0 or curr_eq <= prev_eq * 1.15:
            continue
        later_idx = min(len(eq_history) - 1, i + 4)
        later_eq = float(eq_history[later_idx].get("equity") or 0.0)
        if later_eq <= prev_eq * 1.10:
            continue
        ts = int(eq_history[i].get("ts") or 0)
        covered_by_confirmed_deposit = False
        for cf in confirmed:
            cf_ts = int(cf.get("ts") or 0)
            cf_amt = float(cf.get("amount_usdt") or 0.0)
            if cf_amt > 0 and abs(cf_ts - ts) <= 12 * 3600 * 1000:
                covered_by_confirmed_deposit = True
                break
        if covered_by_confirmed_deposit:
            continue
        display_cfs.append(
            {
                "ts": ts,
                "amount_usdt": curr_eq - prev_eq,
                "type": "basis_rebase",
                "source": "display_rebase",
                "note": "帳戶總值口徑切換，不計入報酬",
            }
        )
    return display_cfs


def align_equity_curve_for_display(
    series: list[dict[str, Any]],
    confirmed_cash_flows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Lift pre-rebase equity onto the later account-value basis.

    A persistent jump that is not a confirmed deposit or withdrawal is a measurement
    basis change. Shifting earlier points up by that jump keeps the curve continuous
    and leaves real cash-flow steps visible.
    """
    if not series:
        return []

    confirmed_amounts = [float(c.get("amount_usdt") or 0.0) for c in confirmed_cash_flows]
    rebase_at: list[tuple[int, float]] = []
    for idx, point in enumerate(series):
        cash_flow = float(point.get("cash_flow") or 0.0)
        if cash_flow == 0.0:
            continue
        matched = any(abs(amount - cash_flow) < 0.05 for amount in confirmed_amounts)
        if not matched:
            rebase_at.append((idx, cash_flow))

    aligned: list[dict[str, Any]] = []
    for idx, point in enumerate(series):
        shift = sum(amount for rebase_idx, amount in rebase_at if idx < rebase_idx)
        row = dict(point)
        row["display_equity"] = round(float(point.get("equity") or 0.0) + shift, 4)
        aligned.append(row)
    return aligned


def display_engine_initials(
    engine1_initial: float,
    engine2_initial: float,
    cash_flows: list[dict[str, Any]],
) -> tuple[float, float]:
    """Undo inferred cash-flow budget changes so displayed starting capital matches the cutover record."""
    e1 = float(engine1_initial)
    e2 = float(engine2_initial)
    for cf in cash_flows:
        if is_confirmed_cash_flow(cf):
            continue
        amount = float(cf.get("amount_usdt") or 0.0)
        half = amount * 0.5
        e1 -= half
        e2 -= amount - half
    return e1, e2


def load_run_log_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def compute_engine_max_drawdown_from_run_log(
    run_log_rows: list[dict[str, Any]],
    engine_key: str,
) -> float | None:
    """Recompute engine max drawdown from run-log equity, skipping account-value spikes."""
    usable: list[float] = []
    last_good_total: float | None = None
    for row in run_log_rows:
        if engine_key not in row or "equity_usdt" not in row:
            continue
        total = float(row.get("equity_usdt") or 0.0)
        engine_eq = float(row.get(engine_key) or 0.0)
        if total <= 0 or engine_eq <= 0:
            continue
        if last_good_total is not None and total > last_good_total * 1.8:
            continue
        usable.append(engine_eq)
        last_good_total = total
    if len(usable) < 2:
        return None
    return compute_max_drawdown_pct(usable)


def compute_twr_series(
    initial_equity: float,
    eq_history: list[dict[str, Any]],
    cash_flows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], float, float]:
    """Compute continuous deposit/withdrawal-adjusted equity curve, TWR %, and max drawdown %.

    Preserves V1 -> V2 continuity across strategy generations and passes through `phase` / `event`.
    """
    if not eq_history:
        return [], 0.0, 0.0

    sorted_cfs = sorted(cash_flows, key=lambda c: int(c.get("ts") or 0))
    cf_idx = 0
    first_ts = int(eq_history[0]["ts"])
    while cf_idx < len(sorted_cfs) and int(sorted_cfs[cf_idx].get("ts") or 0) <= first_ts:
        cf_idx += 1

    base_eq = initial_equity if initial_equity > 0 else float(eq_history[0]["equity"])
    nav_index = 1.0
    prev_eq = float(eq_history[0]["equity"])

    series: list[dict[str, Any]] = [
        {
            "ts": first_ts,
            "time_tpe": format_taipei_ts(first_ts),
            "time_short_tpe": format_taipei_short_ts(first_ts),
            "equity": round(prev_eq, 4),
            "adjusted_equity": round(base_eq, 4),
            "twr_pct": 0.0,
            "cash_flow": 0.0,
            "cash_flow_time_tpe": "",
            "phase": str(eq_history[0].get("phase") or "v1"),
            "event": str(eq_history[0].get("event") or ""),
        }
    ]

    for pt in eq_history[1:]:
        ts = int(pt["ts"])
        curr_eq = float(pt["equity"])
        cf_sum = 0.0
        cf_time_str = ""
        while cf_idx < len(sorted_cfs) and int(sorted_cfs[cf_idx].get("ts") or 0) <= ts:
            cf_sum += float(sorted_cfs[cf_idx].get("amount_usdt") or 0.0)
            cf_time_str = format_taipei_ts(int(sorted_cfs[cf_idx].get("ts") or 0))
            cf_idx += 1

        if prev_eq > 0:
            period_ret = (curr_eq - cf_sum - prev_eq) / prev_eq
            nav_index = max(0.0, nav_index * (1.0 + period_ret))

        adj_eq = base_eq * nav_index
        twr_pct = (nav_index - 1.0) * 100.0
        series.append(
            {
                "ts": ts,
                "time_tpe": format_taipei_ts(ts),
                "time_short_tpe": format_taipei_short_ts(ts),
                "equity": round(curr_eq, 4),
                "adjusted_equity": round(adj_eq, 4),
                "twr_pct": round(twr_pct, 4),
                "cash_flow": round(cf_sum, 4),
                "cash_flow_time_tpe": cf_time_str,
                "phase": str(pt.get("phase") or "v1"),
                "event": str(pt.get("event") or ""),
            }
        )
        prev_eq = curr_eq

    total_return_pct = (nav_index - 1.0) * 100.0
    max_dd_pct = compute_max_drawdown_pct([pt["adjusted_equity"] for pt in series])
    return series, round(total_return_pct, 2), max_dd_pct


def generate_v2_site_data(
    data_dir: Path,
    ledger: dict[str, Any],
    current_equity: float,
    swap_prices: dict[str, float],
    spot_prices: dict[str, float],
    cfg: AppConfig,
    run_entry: dict[str, Any],
    now: datetime,
    run_log_rows: list[dict[str, Any]] | None = None,
    okx_snapshot: dict[str, Any] | None = None,
    reconciliation: dict[str, Any] | None = None,
) -> None:
    """Write all V2 JSON files consumed by the static GitHub Pages dashboard."""
    secrets = [cfg.api_key, cfg.api_secret, cfg.api_passphrase]

    initial_eq = float(ledger.get("initial_equity_usdt") or 0.0)
    raw_eq_history = ledger.get("equity_history", [])
    cash_flows = ledger.get("cash_flows", [])
    confirmed_cash_flows = [c for c in cash_flows if is_confirmed_cash_flow(c)]
    net_deposits = sum(float(c.get("amount_usdt") or 0.0) for c in confirmed_cash_flows)
    e1_initial_display, e2_initial_display = display_engine_initials(
        float((ledger.get("engine1") or {}).get("initial_equity_usdt") or 0.0),
        float((ledger.get("engine2") or {}).get("initial_equity_usdt") or 0.0),
        cash_flows,
    )

    display_eq_history = drop_measurement_spike_points(raw_eq_history)
    display_cfs = display_cash_flows_for_twr(display_eq_history, cash_flows)
    equity_out, total_return_pct, max_dd_pct = compute_twr_series(
        initial_eq, display_eq_history, display_cfs
    )
    equity_out = align_equity_curve_for_display(equity_out, confirmed_cash_flows)

    if run_log_rows is None:
        run_log_rows = load_run_log_rows(data_dir.parent / "state" / "run_log.jsonl")
    e1_dd_display = compute_engine_max_drawdown_from_run_log(run_log_rows, "engine1_equity_usdt")
    e2_dd_display = compute_engine_max_drawdown_from_run_log(run_log_rows, "engine2_equity_usdt")

    if cfg.control.close_all:
        mode_label = "緊急全部平倉"
    elif cfg.control.paused:
        mode_label = "已暫停新進場"
    elif cfg.dry_run:
        mode_label = "試跑模式"
    else:
        mode_label = "模擬盤實單"

    safe_errors = [mask_secrets(str(e), secrets) for e in run_entry.get("errors", [])]

    e1 = ledger.get("engine1", {})
    e2 = ledger.get("engine2", {})

    # Engine 1 positions
    e1_positions_out: list[dict[str, Any]] = []
    e1_long_notl = 0.0
    e1_short_notl = 0.0
    e1_unrealized = 0.0
    e1_long_cnt = 0
    e1_short_cnt = 0
    e1_sl_verified = 0

    for inst_id, pos in sorted(
        e1.get("positions", {}).items(),
        key=lambda kv: (0 if kv[1].get("pos_side") == "long" else 1, -float(kv[1].get("weight_gross") or 0.0), kv[0]),
    ):
        pos_side = str(pos.get("pos_side") or "long")
        entry_px = float(pos.get("entry_price") or 0.0)
        cur_px = float(swap_prices.get(inst_id) or entry_px)
        sz = float(pos.get("sz") or 0.0)
        ct_val = float(pos.get("ct_val") or 1.0)
        notional = sz * ct_val * cur_px
        upl = (cur_px - entry_px) * sz * ct_val if pos_side == "long" else (entry_px - cur_px) * sz * ct_val
        e1_unrealized += upl

        if pos_side == "long":
            e1_long_notl += notional
            e1_long_cnt += 1
            sl_val = None
            sl_status = "無硬停損（多單）"
            rule_desc = "每天中午依強弱榜調整七分之一部位；多單沒有硬停損，也沒有止盈"
        else:
            e1_short_notl += notional
            e1_short_cnt += 1
            sl_raw = pos.get("stop_loss")
            sl_val = round_price_sig(float(sl_raw)) if sl_raw else None
            if pos.get("sl_verified"):
                e1_sl_verified += 1
                sl_status = "已掛條件停損 (-35%)"
            else:
                sl_status = "待補掛 (-35%)"
            rule_desc = "空單 -35% 硬停損（均價×1.35，加減倉自動同步更新、觸發當日不補開）；無止盈"

        e1_positions_out.append(
            {
                "engine": "engine1",
                "inst_id": inst_id,
                "coin": inst_id.replace("-USDT-SWAP", ""),
                "pos_side": pos_side,
                "weight_pct": round(float(pos.get("weight_gross") or 0.0) * 100.0, 2),
                "weight_leg_pct": round(float(pos.get("weight_leg") or 0.0) * 100.0, 2),
                "sz": sz,
                "ct_val": ct_val,
                "notional_usdt": round(notional, 2),
                "entry_price": round_price_sig(entry_px),
                "current_price": round_price_sig(cur_px),
                "stop_loss": sl_val,
                "sl_verified": bool(pos.get("sl_verified")) if pos_side == "short" else None,
                "sl_status": sl_status,
                "unrealized_pnl": round(upl, 2),
                "entry_ts": int(pos.get("entry_ts") or 0),
                "entry_time_tpe": format_taipei_ts(int(pos.get("entry_ts") or 0)),
                "exit_rule_desc": rule_desc,
            }
        )

    # Engine 2 Spot MA50 positions
    e2_spot_out: list[dict[str, Any]] = []
    e2_spot_notl = 0.0
    e2_spot_upl = 0.0
    e2_eq = float(e2.get("equity_usdt") or 0.0)

    for spot_id, pos in sorted(e2.get("spot_positions", {}).items()):
        qty = float(pos.get("qty") or 0.0)
        entry_px = float(pos.get("entry_price") or 0.0)
        cur_px = float(spot_prices.get(spot_id) or pos.get("last_px") or entry_px)
        notional = qty * cur_px
        upl = (cur_px - entry_px) * qty
        e2_spot_notl += notional
        e2_spot_upl += upl
        e2_spot_out.append(
            {
                "engine": "engine2_spot",
                "inst_id": spot_id,
                "coin": spot_id.replace("-USDT", ""),
                "pos_side": "spot",
                "qty": round(qty, 8),
                "notional_usdt": round(notional, 2),
                "weight_pct": round((notional / e2_eq * 100.0) if e2_eq > 0 else 0.0, 2),
                "entry_price": round_price_sig(entry_px),
                "current_price": round_price_sig(cur_px),
                "unrealized_pnl": round(upl, 2),
                "entry_ts": int(pos.get("entry_ts") or 0),
                "entry_time_tpe": format_taipei_ts(int(pos.get("entry_ts") or 0)),
                "exit_rule_desc": "每日 12:00 檢查日線收盤 > 50 日均線才持有，跌破轉現金",
            }
        )

    # Engine 2 Idle Cash Carry positions
    e2_carry_out: list[dict[str, Any]] = []
    e2_carry_spot_notl = 0.0
    e2_carry_perp_notl = 0.0
    e2_carry_upl = 0.0

    for swap_id, pos in sorted(e2.get("carry_positions", {}).items()):
        spot_id = str(pos.get("spot_symbol") or f"{swap_id.split('-')[0]}-USDT")
        spot_qty = float(pos.get("spot_qty") or 0.0)
        swap_sz = float(pos.get("swap_sz") or 0.0)
        ct_val = float(pos.get("ct_val") or 1.0)
        entry_s = float(pos.get("entry_spot_px") or 0.0)
        entry_p = float(pos.get("entry_perp_px") or 0.0)
        cur_s = float(spot_prices.get(spot_id) or pos.get("last_spot_px") or entry_s)
        cur_p = float(swap_prices.get(swap_id) or pos.get("last_perp_px") or entry_p)

        s_notl = spot_qty * cur_s
        p_notl = swap_sz * ct_val * cur_p
        delta_drift_pct = ((p_notl - s_notl) / s_notl * 100.0) if s_notl > 0 else 0.0
        upl = (cur_s - entry_s) * spot_qty + (entry_p - cur_p) * swap_sz * ct_val
        e2_carry_spot_notl += s_notl
        e2_carry_perp_notl += p_notl
        e2_carry_upl += upl

        e2_carry_out.append(
            {
                "engine": "engine2_carry",
                "swap_id": swap_id,
                "spot_id": spot_id,
                "coin": spot_id.replace("-USDT", ""),
                "spot_qty": round(spot_qty, 8),
                "swap_sz": swap_sz,
                "spot_notional_usdt": round(s_notl, 2),
                "perp_notional_usdt": round(p_notl, 2),
                "weight_pct": round((s_notl / e2_eq * 100.0) if e2_eq > 0 else 0.0, 2),
                "delta_drift_pct": round(delta_drift_pct, 2),
                "entry_avg_8h_pct": round(float(pos.get("entry_avg_8h") or 0.0) * 100.0, 4),
                "entry_spot_px": round_price_sig(entry_s),
                "current_spot_px": round_price_sig(cur_s),
                "entry_perp_px": round_price_sig(entry_p),
                "current_perp_px": round_price_sig(cur_p),
                "unrealized_pnl": round(upl, 2),
                "entry_ts": int(pos.get("entry_ts") or 0),
                "entry_time_tpe": format_taipei_ts(int(pos.get("entry_ts") or 0)),
                "exit_rule_desc": "近 7 日平均資金費轉弱、出現負費率，或單小時費率異常時平倉；兩邊部位差距超過 20% 會再平衡",
            }
        )

    e1_eq = float(e1.get("equity_usdt") or 0.0)
    e1_gross = e1_long_notl + e1_short_notl
    e1_eff_lev = (e1_gross / e1_eq) if e1_eq > 0 else 0.0

    e2_free_cash = max(0.0, e2_eq - e2_spot_notl - e2_carry_spot_notl)
    e2_spot_pct = (e2_spot_notl / e2_eq * 100.0) if e2_eq > 0 else 0.0
    e2_carry_pct = (e2_carry_spot_notl / e2_eq * 100.0) if e2_eq > 0 else 0.0
    e2_cash_pct = max(0.0, 100.0 - e2_spot_pct - e2_carry_pct) if e2_eq > 0 else 100.0
    e2_util_pct = ((e2_spot_notl + e2_carry_spot_notl) / e2_eq * 100.0) if e2_eq > 0 else 0.0
    e2_unrealized = e2_spot_upl + e2_carry_upl

    v1_arch_realized = float(ledger.get("v1_archived_realized_pnl_usdt") or 0.0)
    v2_realized = float(e1.get("realized_pnl_usdt") or 0.0) + float(e2.get("realized_pnl_usdt") or 0.0)
    total_realized_pnl = v1_arch_realized + v2_realized
    total_unrealized_pnl = e1_unrealized + e2_unrealized
    total_pnl_usdt = total_realized_pnl + total_unrealized_pnl

    all_closed = ledger.get("closed_trades", [])
    v2_closed = [t for t in all_closed if t.get("phase") == "v2"]

    listed_closed = v2_closed[-100:]
    listed_pnl = sum(float(t.get("pnl_usdt") or 0.0) for t in listed_closed)

    cash_flows_out = [
        {
            "time_tpe": format_taipei_ts(int(c.get("ts") or 0)),
            "type": "入金" if float(c.get("amount_usdt") or 0.0) >= 0 else "出金",
            "amount_usdt": round(float(c.get("amount_usdt") or 0.0), 2),
            "source": "OKX 帳單",
            "note": str(c.get("note") or ""),
        }
        for c in reversed(confirmed_cash_flows)
    ]

    today_utc_str = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    e1_last_rebal_date = e1.get("last_rebal_date") or (str(e1.get("last_rebal_utc") or "")[:10] or "-")
    engine1_summary = {
        "name": "引擎一：每日 1/7 平滑強弱配對合約",
        "rebalance_mode": "每天調整七分之一",
        "allocation_pct": 50.0,
        "initial_equity_usdt": round(e1_initial_display, 2),
        "equity_usdt": round(e1_eq, 2),
        "week_leverage": round(float(e1.get("current_week_leverage") or 1.0), 2),
        "eff_leverage": round(e1_eff_lev, 2),
        "long_count": e1_long_cnt,
        "short_count": e1_short_cnt,
        "long_notional_usdt": round(e1_long_notl, 2),
        "short_notional_usdt": round(e1_short_notl, 2),
        "gross_notional_usdt": round(e1_gross, 2),
        "sl_verified_count": e1_sl_verified,
        "realized_pnl_usdt": round(float(e1.get("realized_pnl_usdt") or 0.0), 2),
        "unrealized_pnl_usdt": round(e1_unrealized, 2),
        "max_drawdown_pct": round(
            float(e1_dd_display if e1_dd_display is not None else e1.get("max_drawdown_pct") or 0.0),
            2,
        ),
        "last_rebal_date": e1_last_rebal_date,
        "last_rebal_week": e1.get("last_rebal_week") or "-",
        "last_rebal_tpe": format_taipei_iso(e1.get("last_rebal_utc")),
        "stopped_today": e1.get("stopped_today", []) if e1.get("stopped_today_date") == today_utc_str else [],
        "stopped_this_week": e1.get("stopped_this_week", []),
    }

    engine2_summary = {
        "name": "引擎二：現貨 50 日均線＋閒錢套利",
        "allocation_pct": 50.0,
        "initial_equity_usdt": round(e2_initial_display, 2),
        "equity_usdt": round(e2_eq, 2),
        "vt_scale": round(float(e2.get("current_vt_scale") or 1.0), 2),
        "spot_count": len(e2_spot_out),
        "carry_count": len(e2_carry_out),
        "spot_notional_usdt": round(e2_spot_notl, 2),
        "carry_notional_usdt": round(e2_carry_spot_notl, 2),
        "free_cash_usdt": round(e2_free_cash, 2),
        "spot_pct": round(e2_spot_pct, 1),
        "carry_pct": round(e2_carry_pct, 1),
        "cash_pct": round(e2_cash_pct, 1),
        "utilization_pct": round(e2_util_pct, 1),
        "realized_pnl_usdt": round(float(e2.get("realized_pnl_usdt") or 0.0), 2),
        "unrealized_pnl_usdt": round(e2_unrealized, 2),
        "max_drawdown_pct": round(
            float(e2_dd_display if e2_dd_display is not None else e2.get("max_drawdown_pct") or 0.0),
            2,
        ),
        "last_spot_rebal_tpe": format_taipei_iso(e2.get("last_spot_rebal_utc")),
    }

    okx_acc = (reconciliation or {}).get("okx_summary") if reconciliation else None
    has_okx = isinstance(okx_acc, dict) and bool(okx_acc)
    rec_led_ref = (reconciliation or {}).get("ledger_reference") or {}
    led_acc = ledger.get("accounting") or {}
    last_snap = ledger.get("last_equity_snapshot") or {}

    # Requirement F: SWAP-only UPL matches OKX; Spot UPL is listed separately
    led_swap_upl = (
        float(last_snap["unrealized_pnl"])
        if isinstance(last_snap, dict) and last_snap.get("unrealized_pnl") is not None
        else e1_unrealized
    )
    led_spot_upl = (
        float(last_snap["spot_unrealized_pnl"])
        if isinstance(last_snap, dict) and last_snap.get("spot_unrealized_pnl") is not None
        else e2_spot_upl
    )
    led_avail = (
        float(last_snap["avail_bal_usdt"])
        if isinstance(last_snap, dict) and last_snap.get("avail_bal_usdt") is not None
        else (float(led_acc["avail_bal_usdt"]) if led_acc.get("avail_bal_usdt") is not None else None)
    )

    # Primary displayed account figures MUST come directly from OKX raw values when available.
    # Ledger figures are strictly retained side-by-side in `ledger_reference` for reconciliation.
    display_total_equity = round(float(okx_acc["total_eq_usd"]), 2) if has_okx else round(current_equity, 2)
    display_avail_bal = round(float(okx_acc["usdt_avail_bal"]), 2) if has_okx else None
    display_cash_bal = round(float(okx_acc["usdt_cash_bal"]), 2) if has_okx else None
    display_frozen_bal = round(float(okx_acc["usdt_frozen_bal"]), 2) if has_okx else None
    display_realized_pnl = (
        round(float(okx_acc["swap_net_realized_pnl_usdt"]), 2) if has_okx else None
    )
    display_unrealized_pnl = round(float(okx_acc["usdt_upl"]), 2) if has_okx else None

    summary = {
        "strategy_version": "v2",
        "data_source": "okx_snapshot" if has_okx else "ledger_fallback_no_okx_snapshot",
        "okx_snapshot_available": has_okx,
        "total_equity_usdt": display_total_equity,
        "avail_bal_usdt": display_avail_bal,
        "cash_bal_usdt": display_cash_bal,
        "frozen_bal_usdt": display_frozen_bal,
        "initial_equity_usdt": round(initial_eq, 2),
        "net_deposits_usdt": round(net_deposits, 2),
        "realized_pnl_usdt": display_realized_pnl,
        "unrealized_pnl_usdt": display_unrealized_pnl,
        "total_pnl_usdt": (
            round(display_realized_pnl + display_unrealized_pnl, 2)
            if (display_realized_pnl is not None and display_unrealized_pnl is not None)
            else None
        ),
        "okx_account": okx_acc if has_okx else None,
        "ledger_reference": {
            "total_equity_usdt": round(current_equity, 2),
            "avail_bal_usdt": round(led_avail, 6) if led_avail is not None else None,
            "realized_pnl_usdt": round(total_realized_pnl, 2),
            "swap_net_realized_pnl_usdt": rec_led_ref.get("swap_net_realized_pnl_usdt"),
            "spot_realized_pnl_usdt": rec_led_ref.get("closed_trades_spot_pnl_sum_usdt"),
            "combined_net_realized_pnl_usdt": rec_led_ref.get("combined_net_realized_pnl_usdt"),
            "swap_open_fees_usdt": rec_led_ref.get("swap_open_fees_usdt"),
            "swap_funding_net_usdt": rec_led_ref.get("swap_funding_net_usdt"),
            "closed_trades_fee_sum_usdt": rec_led_ref.get("closed_trades_fee_sum_usdt"),
            "v2_realized_pnl_usdt": round(v2_realized, 2),
            "v1_archived_realized_pnl_usdt": round(v1_arch_realized, 2),
            "listed_trades_pnl_usdt": round(listed_pnl, 2),
            "unlisted_v2_realized_pnl_usdt": round(v2_realized - listed_pnl, 2),
            "closed_trades_all_sum_usdt": round(sum(float(t.get("pnl_usdt") or 0.0) for t in all_closed), 6),
            "closed_trades_all_count": len(all_closed),
            "unrealized_pnl_usdt": round(led_swap_upl, 6),
            "spot_unrealized_pnl_usdt": round(led_spot_upl, 6),
            "total_pnl_usdt": round(total_pnl_usdt, 2),
            "non_bot_operations": list(ledger.get("non_bot_operations") or []),
        },
        "reconciliation_status": (
            {
                "checked_at_ts": reconciliation.get("checked_at_ts"),
                "checked_at_tpe": reconciliation.get("checked_at_tpe"),
                "status": reconciliation.get("status"),
                "status_label": reconciliation.get("status_label"),
                "display_status_label": reconciliation.get("display_status_label"),
                "inconsistency_count": reconciliation.get("inconsistency_count"),
                "total_items_count": reconciliation.get("total_items_count"),
            }
            if reconciliation
            else None
        ),
        "v2_realized_pnl_usdt": round(v2_realized, 2),
        "v1_archived_realized_pnl_usdt": round(v1_arch_realized, 2),
        "listed_trades_pnl_usdt": round(listed_pnl, 2),
        "unlisted_v2_realized_pnl_usdt": round(v2_realized - listed_pnl, 2),
        "total_return_pct": total_return_pct,
        "max_drawdown_pct": max_dd_pct,
        "mode": mode_label,
        "dry_run": cfg.dry_run,
        "paused": cfg.control.paused,
        "close_all": cfg.control.close_all,
        "v2_cutover": ledger.get("v2_cutover"),
        "engine1": engine1_summary,
        "engine2": engine2_summary,
        "open_positions_count": (
            int(okx_acc["open_positions_count"])
            if has_okx
            else (len(e1_positions_out) + len(e2_spot_out) + len(e2_carry_out))
        ),
        "closed_trades_count": len(v2_closed),
        "last_updated_ts": int(now.timestamp() * 1000),
        "last_updated_tpe": format_taipei_dt(now),
        "cash_flows": cash_flows_out,
        "latest_run": {
            "time_tpe": format_taipei_dt(now),
            "v1_migrated": bool(run_entry.get("v1_migrated")),
            "engine1_rebalanced": bool(run_entry.get("engine1_rebalanced")),
            "engine2_spot_checked": bool(run_entry.get("engine2_spot_checked")),
            "sl_checked": int(run_entry.get("sl_checked") or 0),
            "sl_reattached": int(run_entry.get("sl_reattached") or 0),
            "reconciled_stopped": int(run_entry.get("reconciled_stopped") or 0),
            "errors": safe_errors,
        },
    }
    save_json(data_dir / "summary.json", summary)
    save_json(data_dir / "equity.json", equity_out)

    # Write OKX-primary snapshot views consumed directly by the website
    if okx_snapshot is not None:
        snap_out_dir = data_dir / "okx_snapshot"
        snap_out_dir.mkdir(parents=True, exist_ok=True)
        positions_view = build_okx_positions_view(okx_snapshot, ledger, okx_summary=okx_acc)
        save_json(snap_out_dir / "positions_view.json", positions_view)
        if reconciliation is not None:
            save_json(snap_out_dir / "reconciliation.json", reconciliation)

    positions_payload = {
        "strategy_version": "v2",
        "engine1": e1_positions_out,
        "engine2_spot": e2_spot_out,
        "engine2_carry": e2_carry_out,
    }
    save_json(data_dir / "positions.json", positions_payload)

    engines_out = [
        {
            "engine": "engine1",
            "name": "引擎一：每日 1/7 平滑強弱配對合約",
            "allocation_pct": 50.0,
            "equity": round(e1_eq, 2),
            "positions_desc": f"{e1_long_cnt} 多 / {e1_short_cnt} 空",
            "exposure_desc": f"目標 {engine1_summary['week_leverage']} 倍（實際 {engine1_summary['eff_leverage']} 倍）",
            "realized_pnl": engine1_summary["realized_pnl_usdt"],
            "unrealized_pnl": engine1_summary["unrealized_pnl_usdt"],
            "max_drawdown_pct": engine1_summary["max_drawdown_pct"],
            "last_action_tpe": engine1_summary["last_rebal_tpe"],
        },
        {
            "engine": "engine2",
            "name": "引擎二：現貨 50 日均線＋閒錢套利",
            "allocation_pct": 50.0,
            "equity": round(e2_eq, 2),
            "positions_desc": f"{len(e2_spot_out)} 現貨 / {len(e2_carry_out)} 套利",
            "exposure_desc": f"現貨 {engine2_summary['spot_pct']}% · 套利 {engine2_summary['carry_pct']}% · 現金 {engine2_summary['cash_pct']}%",
            "realized_pnl": engine2_summary["realized_pnl_usdt"],
            "unrealized_pnl": engine2_summary["unrealized_pnl_usdt"],
            "max_drawdown_pct": engine2_summary["max_drawdown_pct"],
            "last_action_tpe": engine2_summary["last_spot_rebal_tpe"],
        },
    ]
    save_json(data_dir / "engines.json", engines_out)
    # Overwrite strategies.json cleanly with V2 engines so no legacy V1 file remains
    save_json(data_dir / "strategies.json", engines_out)

    trades_out = []
    for t in reversed(listed_closed):
        note = t.get("pnl_note") or UNVERIFIED_TRADE_NOTES.get((str(t.get("inst_id")), int(t.get("exit_ts") or 0)), "")
        trades_out.append(
            {
                "engine": t.get("strategy") or t.get("engine") or "V2",
                "inst_id": t.get("inst_id", ""),
                "pos_side": t.get("pos_side", ""),
                "entry_time_tpe": format_taipei_ts(int(t.get("entry_ts") or 0)),
                "exit_time_tpe": format_taipei_ts(int(t.get("exit_ts") or 0)),
                "entry_price": round_price_sig(float(t.get("entry_price") or 0.0)),
                "exit_price": round_price_sig(float(t.get("exit_price") or 0.0)),
                "pnl_usdt": round(float(t.get("pnl_usdt") or 0.0), 2),
                "exit_reason": mask_secrets(str(t.get("exit_reason") or ""), secrets),
                "record_note": mask_secrets(str(t.get("record_note") or note), secrets),
                "perp_entry_price": t.get("perp_entry_price"),
                "perp_exit_price": t.get("perp_exit_price"),
            }
        )
    save_json(data_dir / "trades.json", trades_out)

    dry_orders = []
    for o in reversed(ledger.get("dry_run_orders", [])[-100:]):
        dry_orders.append(
            {
                "time_tpe": format_taipei_ts(int(o.get("ts") or 0)),
                "engine": o.get("engine", ""),
                "action": o.get("action", ""),
                "inst_id": o.get("inst_id", ""),
                "inst_type": o.get("inst_type", ""),
                "side": o.get("side", ""),
                "pos_side": o.get("pos_side", ""),
                "sz": o.get("sz", 0),
                "ref_price": o.get("ref_price", 0),
                "stop_loss": o.get("stop_loss"),
            }
        )
    save_json(data_dir / "dry_run_orders.json", dry_orders)
