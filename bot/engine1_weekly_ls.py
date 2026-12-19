"""Engine 1: OKX USDT-SWAP Weekly Long/Short Strength Pairs (Aligned with V2 Phase 4 + Phase 11 A_SL_S35)."""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone
from typing import Any, Optional

from bot.market_data import DAY_MS, FOUR_H_MS, WEEK_MS, SymbolMarketBundle
from bot.sizing import calc_short_stop_loss_price, notional_to_swap_contracts

# Exact Phase 4 / Phase 11 A_SL_S35 parameters
POOL_SIZE = 40
K_PER_LEG = 8
INV_VOL_CAP_GROSS = 0.15            # 15% of total gross => 30% of each leg
SHORT_STOP_LOSS_PCT = 0.35          # -35% hard stop-loss on SHORT positions only
VOL_TARGET_ANN = 0.20               # 20% annualized target volatility
LEV_MIN = 0.30
LEV_MAX = 1.50
EXTREME_FUNDING_ABS = 0.005         # |rate| >= 0.5%
SHORT_NEG_FUNDING_THRESH = -0.0003  # past 24h 8h-equiv < -0.03%
REF_FEE_RATE = 0.00045              # reference cost for unscaled_1x vol tracker
REF_SLIP_RATE = 0.00050
REF_STOP_EXTRA_SLIP = 0.00500


def iso_week_key(dt: datetime) -> str:
    iso = dt.astimezone(timezone.utc).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def calc_capped_inv_vol_weights(
    picks: list[dict[str, Any]],
    cap_gross_frac: float = INV_VOL_CAP_GROSS,
) -> dict[str, float]:
    """Exact Phase 4 inverse 28d realized volatility weights for one leg (summing to 1.0 of the leg).

    Single-coin cap = cap_gross_frac of 1.0x total gross => cap_leg = cap_gross_frac / 0.50 = 0.30.
    """
    n = len(picks)
    if n == 0:
        return {}
    cap_leg = min(1.0, max(1.0 / n, cap_gross_frac / 0.50))
    raw: dict[str, float] = {}
    for x in picks:
        v = x.get("vol_28d")
        raw[x["sym"]] = (1.0 / float(v)) if (v is not None and float(v) > 1e-8) else 1.0

    fixed: dict[str, float] = {}
    free = set(raw.keys())
    rem_mass = 1.0
    while free:
        s_raw = sum(raw[s] for s in free)
        if s_raw <= 0:
            eq = rem_mass / len(free)
            for s in free:
                fixed[s] = eq
            break
        over = [s for s in free if (raw[s] / s_raw) * rem_mass > cap_leg + 1e-12]
        if not over:
            for s in free:
                fixed[s] = (raw[s] / s_raw) * rem_mass
            break
        for s in over:
            fixed[s] = cap_leg
            free.remove(s)
            rem_mass -= cap_leg

    tot = sum(fixed.values())
    if tot > 0:
        for s in fixed:
            fixed[s] /= tot
    return fixed


def zscore_map(values_dict: dict[str, float]) -> dict[str, float]:
    """Cross-sectional Z-score (sample stdev ddof=1 if N>1 else 0)."""
    keys = list(values_dict.keys())
    vals = [float(values_dict[k]) for k in keys]
    if len(vals) <= 1:
        return {k: 0.0 for k in keys}
    mu = sum(vals) / float(len(vals))
    sd = statistics.stdev(vals)
    if sd < 1e-12:
        return {k: 0.0 for k in keys}
    return {k: (values_dict[k] - mu) / sd for k in keys}


def select_engine1_targets(
    sig_ts_ms: int,
    pool_top40: list[str],
    bundles: dict[str, SymbolMarketBundle],
    k_per_leg: int = K_PER_LEG,
) -> tuple[dict[str, float], dict[str, float], dict[str, Any]]:
    """Exact Phase 4 / Phase 11 multi-horizon (14d/28d/60d) vol-adjusted momentum selection:
      - Pool: OKX USDT-SWAP Top 40 by 24h volume
      - Exclude past 7d 1h settlement or |funding| >= 0.5%
      - Score: equal-weight cross-sectional Z-score of 14d/28d/60d vol-adj momentum
      - Long top 8; Short bottom 8 excluding past-24h 8h-equiv funding < -0.03%
      - Weights: capped inverse-28d-vol (15% gross / 30% leg cap)
    """
    candidates: list[dict[str, Any]] = []
    excluded_squeeze: list[dict[str, Any]] = []
    skipped_history: list[str] = []

    for sym in pool_top40[:POOL_SIZE]:
        b = bundles.get(sym)
        if b is None or b.perp_klines is None or len(b.perp_klines.ts) == 0:
            skipped_history.append(sym)
            continue

        eval_ts = sig_ts_ms if b.perp_klines.has_bar(sig_ts_ms) else b.perp_klines.last_ts
        if eval_ts <= 0 or abs(sig_ts_ms - eval_ts) > 2 * FOUR_H_MS:
            skipped_history.append(sym)
            continue

        is_sq, has_1h, has_ext = b.funding.is_1h_or_extreme_in_window(
            sig_ts_ms - WEEK_MS, sig_ts_ms, EXTREME_FUNDING_ABS
        )
        if is_sq:
            excluded_squeeze.append({"symbol": sym, "has_1h": has_1h, "has_extreme": has_ext})
            continue

        r14, v14 = b.perp_klines.ret_and_vol(eval_ts, 84)
        r28, v28 = b.perp_klines.ret_and_vol(eval_ts, 168)
        r60, v60 = b.perp_klines.ret_and_vol(eval_ts, 360)
        if (
            r14 is None or v14 is None or v14 < 1e-6
            or r28 is None or v28 is None or v28 < 1e-6
            or r60 is None or v60 is None or v60 < 1e-6
        ):
            skipped_history.append(sym)
            continue

        f24_sum, f24_cnt = b.funding.sum_and_count_in_window(sig_ts_ms - DAY_MS, sig_ts_ms)
        f24_8h = (f24_sum / 3.0) if f24_cnt > 0 else None

        candidates.append(
            {
                "sym": sym,
                "ret_14d": r14,
                "ret_28d": r28,
                "ret_60d": r60,
                "vol_28d": v28,
                "va_14d": r14 / v14,
                "va_28d": r28 / v28,
                "va_60d": r60 / v60,
                "f24_8h": f24_8h,
            }
        )

    n_cand = len(candidates)
    k = min(k_per_leg, n_cand // 2)
    if k == 0:
        return {}, {}, {
            "n_candidates": n_cand,
            "excluded_squeeze": excluded_squeeze,
            "excluded_neg_funding": [],
            "skipped_history": skipped_history,
        }

    z14 = zscore_map({x["sym"]: x["va_14d"] for x in candidates})
    z28 = zscore_map({x["sym"]: x["va_28d"] for x in candidates})
    z60 = zscore_map({x["sym"]: x["va_60d"] for x in candidates})
    for x in candidates:
        s = x["sym"]
        x["z_14d"] = z14[s]
        x["z_28d"] = z28[s]
        x["z_60d"] = z60[s]
        x["score"] = (z14[s] + z28[s] + z60[s]) / 3.0

    desc = sorted(candidates, key=lambda x: (-x["score"], x["sym"]))
    long_picks = desc[:k]
    long_set = {x["sym"] for x in long_picks}

    asc = sorted(candidates, key=lambda x: (x["score"], x["sym"]))
    short_picks: list[dict[str, Any]] = []
    excluded_neg_funding: list[dict[str, Any]] = []
    for x in asc:
        if x["sym"] in long_set:
            continue
        if x["f24_8h"] is None:
            continue
        if x["f24_8h"] < SHORT_NEG_FUNDING_THRESH:
            excluded_neg_funding.append(
                {"symbol": x["sym"], "f24_8h": round(x["f24_8h"], 6), "score": round(x["score"], 4)}
            )
            continue
        short_picks.append(x)
        if len(short_picks) >= k:
            break

    long_weights = calc_capped_inv_vol_weights(long_picks, cap_gross_frac=INV_VOL_CAP_GROSS)
    short_weights = calc_capped_inv_vol_weights(short_picks, cap_gross_frac=INV_VOL_CAP_GROSS)

    meta = {
        "n_candidates": n_cand,
        "k_selected_long": len(long_weights),
        "k_selected_short": len(short_weights),
        "long_info": [
            {
                "symbol": x["sym"],
                "score": round(x["score"], 4),
                "vol_28d": round(x["vol_28d"], 4),
                "weight_leg": round(long_weights.get(x["sym"], 0.0), 6),
                "weight_gross": round(long_weights.get(x["sym"], 0.0) * 0.5, 6),
                "f24_8h": round(x["f24_8h"], 6) if x["f24_8h"] is not None else None,
            }
            for x in long_picks
        ],
        "short_info": [
            {
                "symbol": x["sym"],
                "score": round(x["score"], 4),
                "vol_28d": round(x["vol_28d"], 4),
                "weight_leg": round(short_weights.get(x["sym"], 0.0), 6),
                "weight_gross": round(short_weights.get(x["sym"], 0.0) * 0.5, 6),
                "f24_8h": round(x["f24_8h"], 6) if x["f24_8h"] is not None else None,
            }
            for x in short_picks
        ],
        "excluded_squeeze": excluded_squeeze,
        "excluded_neg_funding": excluded_neg_funding,
        "skipped_history": skipped_history,
    }
    return long_weights, short_weights, meta


def compute_vol_target_leverage(
    unscaled_1x_daily_returns: list[dict[str, Any]],
    before_date: str,
    vol_target_ann: float = VOL_TARGET_ANN,
    lev_min: float = LEV_MIN,
    lev_max: float = LEV_MAX,
) -> tuple[float, Optional[float]]:
    """Zero-lookahead 20% annualized target vol scaling [0.3x, 1.5x] using past 28 daily returns.

    During < 28 days warmup, uses 1.0x matching Phase 4.
    """
    valid = [float(r["ret"]) for r in unscaled_1x_daily_returns if str(r.get("date", "")) < before_date]
    if len(valid) < 28:
        return 1.0, None
    win = valid[-28:]
    std_d = statistics.stdev(win)
    if std_d < 1e-8:
        return lev_max, 0.0
    ann_v = std_d * math.sqrt(365.0)
    clamped = min(lev_max, max(lev_min, vol_target_ann / ann_v))
    return clamped, ann_v


def should_rebalance_engine1(
    state: dict[str, Any],
    now_utc: datetime,
    force_initial: bool = False,
) -> bool:
    """True only when:
      1. First launch (`force_initial=True` and never rebalanced yet), OR
      2. Monday >= 04:00 UTC (Taipei 12:00) and not yet rebalanced in this ISO week.
    Never opens new positions mid-week.
    """
    if state.get("last_rebal_week") is None:
        return bool(force_initial)
    dt = now_utc.astimezone(timezone.utc)
    cur_week = iso_week_key(dt)
    if dt.weekday() == 0 and dt.hour >= 4 and state.get("last_rebal_week") != cur_week:
        return True
    return False


def create_initial_engine1_state(initial_equity_usdt: float, start_ts_utc: str) -> dict[str, Any]:
    """Initialize Engine 1 virtual sub-account state + parallel 1.0x unscaled reference book."""
    eq = float(initial_equity_usdt)
    return {
        "name_zh": "引擎一：每週強弱配對合約",
        "allocation_ratio": 0.50,
        "started_at_utc": start_ts_utc,
        "initial_equity_usdt": round(eq, 6),
        "equity_usdt": round(eq, 6),
        "peak_equity_usdt": round(eq, 6),
        "max_drawdown_pct": 0.0,
        "realized_pnl_usdt": 0.0,
        "current_week_leverage": 1.0,
        "current_ref_vol_28d": None,
        "positions": {},  # keyed by inst_id e.g. "BTC-USDT-SWAP"
        "stopped_this_week": [],  # symbols stopped out via -35% SL mid-week (never re-opened mid-week)
        "last_rebal_week": None,
        "last_rebal_utc": None,
        "last_daily_date": None,
        "last_step_utc": start_ts_utc,
        "last_selection_meta": {},
        "stop_events": [],
        "unscaled_1x": {
            "initial_equity_usd": eq,
            "equity_usd": eq,
            "prev_daily_equity_usd": eq,
            "positions": {},
            "daily_returns": [],
        },
    }


def step_unscaled_1x_reference(
    state: dict[str, Any],
    bundles: dict[str, SymbolMarketBundle],
    now_utc: datetime,
) -> None:
    """Advance the parallel 1.0x unscaled reference book (funding, -35% short SL, MTM, daily return)."""
    now = now_utc.astimezone(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    today_str = now.strftime("%Y-%m-%d")
    ref = state.setdefault(
        "unscaled_1x",
        {
            "initial_equity_usd": float(state.get("initial_equity_usdt") or 10000.0),
            "equity_usd": float(state.get("equity_usdt") or 10000.0),
            "prev_daily_equity_usd": float(state.get("equity_usdt") or 10000.0),
            "positions": {},
            "daily_returns": [],
        },
    )
    positions: dict[str, dict[str, Any]] = ref.setdefault("positions", {})

    for sym in sorted(list(positions.keys())):
        pos = positions[sym]
        b = bundles.get(sym)
        if b is None:
            continue
        last_f_ts = int(pos.get("last_funding_ts_ms") or pos.get("entry_ts_ms") or now_ms)
        for ft, rate, _dt_h in b.funding.events_in_window(last_f_ts, now_ms):
            mark_px = b.perp_klines.get_ohlc(ft)[0] or b.perp_price
            f_pnl = -(float(pos["qty"]) * mark_px) * rate
            ref["equity_usd"] = float(ref["equity_usd"]) + f_pnl
            pos["last_funding_ts_ms"] = ft

        if pos["qty"] < 0 and pos.get("stop_px") is not None:
            stop_px = float(pos["stop_px"])
            last_chk = int(pos.get("last_checked_bar_ts") or 0)
            new_bars = b.perp_klines.bars_after(last_chk)
            fill_px: Optional[float] = None
            for bar_ts, bar_o, bar_h, _bar_l, _bar_c in new_bars:
                if bar_ts + FOUR_H_MS <= int(pos.get("entry_ts_ms") or 0):
                    continue
                if bar_h >= stop_px:
                    fill_px = max(bar_o, stop_px)
                    break
            if new_bars:
                pos["last_checked_bar_ts"] = new_bars[-1][0]
            if fill_px is None and b.perp_price >= stop_px:
                fill_px = max(b.perp_price, stop_px)
            if fill_px is not None:
                qty = float(pos["qty"])
                dp = qty * (fill_px - float(pos["last_mark"]))
                turn = abs(qty) * fill_px
                ref["equity_usd"] = (
                    float(ref["equity_usd"]) + dp - turn * (REF_FEE_RATE + REF_SLIP_RATE + REF_STOP_EXTRA_SLIP)
                )
                del positions[sym]
                continue

        px_now = float(b.perp_price)
        dp = float(pos["qty"]) * (px_now - float(pos["last_mark"]))
        ref["equity_usd"] = float(ref["equity_usd"]) + dp
        pos["last_mark"] = px_now

    if state.get("last_daily_date") != today_str and (now.hour >= 4 or state.get("last_daily_date") is None):
        prev_eq = float(ref.get("prev_daily_equity_usd") or ref["initial_equity_usd"])
        cur_eq = float(ref["equity_usd"])
        if state.get("last_daily_date") is not None and prev_eq > 0:
            ref.setdefault("daily_returns", []).append({"date": today_str, "ret": (cur_eq / prev_eq) - 1.0})
            ref["daily_returns"] = ref["daily_returns"][-400:]
        ref["prev_daily_equity_usd"] = cur_eq
        state["last_daily_date"] = today_str


def rebalance_unscaled_1x_reference(
    state: dict[str, Any],
    long_weights: dict[str, float],
    short_weights: dict[str, float],
    bundles: dict[str, SymbolMarketBundle],
    now_ms: int,
    latest_closed_bar_ts: int,
) -> None:
    """Rebalance the parallel 1.0x reference book identically to Engine 1 weekly rebalance."""
    ref = state["unscaled_1x"]
    positions: dict[str, dict[str, Any]] = ref["positions"]
    eq_pre = float(ref["equity_usd"])
    target_qty: dict[str, float] = {}
    if eq_pre > 0 and long_weights and short_weights:
        leg_notl = 0.5 * eq_pre
        for s, w in long_weights.items():
            px = float(bundles[s].perp_price)
            if px > 0:
                target_qty[s] = leg_notl * w / px
        for s, w in short_weights.items():
            px = float(bundles[s].perp_price)
            if px > 0:
                target_qty[s] = -leg_notl * w / px

    new_positions: dict[str, dict[str, Any]] = {}
    for sym in sorted(set(positions.keys()) | set(target_qty.keys())):
        b = bundles.get(sym)
        px = float(b.perp_price) if b is not None else float(positions[sym]["last_mark"])
        old_q = float(positions[sym]["qty"]) if sym in positions else 0.0
        new_q = float(target_qty.get(sym, 0.0))
        turn = abs(new_q - old_q) * px
        ref["equity_usd"] = float(ref["equity_usd"]) - turn * (REF_FEE_RATE + REF_SLIP_RATE)
        if abs(new_q) > 1e-15:
            new_positions[sym] = {
                "qty": new_q,
                "entry_px": px,
                "last_mark": px,
                "stop_px": (px * (1.0 + SHORT_STOP_LOSS_PCT)) if new_q < 0 else None,
                "entry_ts_ms": now_ms,
                "last_funding_ts_ms": now_ms,
                "last_checked_bar_ts": latest_closed_bar_ts,
            }
    ref["positions"] = new_positions


def build_engine1_rebalance_plan(
    state: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
    force_initial: bool = False,
) -> dict[str, Any]:
    """Compute Engine 1 weekly target positions & OKX contract sizes (respecting ctVal/lotSz/minSz).

    Returns plan dict with:
      - should_rebalance: bool
      - week_leverage: float
      - ref_vol_28d: Optional[float]
      - long_weights, short_weights, selection_meta
      - targets: dict[inst_id, {pos_side, sz, target_notional_usdt, weight_leg, weight_gross, ref_price, stop_loss_px, swap_meta}]
      - skipped_small: list of symbols whose target notional rounded below minSz
    """
    now = now_utc.astimezone(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")
    bundles: dict[str, SymbolMarketBundle] = snapshot["bundles"]

    step_unscaled_1x_reference(state, bundles, now)

    if not should_rebalance_engine1(state, now, force_initial=force_initial):
        return {
            "should_rebalance": False,
            "week_leverage": float(state.get("current_week_leverage") or 1.0),
            "ref_vol_28d": state.get("current_ref_vol_28d"),
            "targets": {},
            "skipped_small": [],
            "selection_meta": state.get("last_selection_meta", {}),
        }

    latest_closed_bar_ts = int(snapshot["latest_closed_bar_ts"])
    long_w, short_w, sel_meta = select_engine1_targets(
        sig_ts_ms=latest_closed_bar_ts,
        pool_top40=snapshot["pool_top40"],
        bundles=bundles,
        k_per_leg=K_PER_LEG,
    )
    if not long_w or not short_w:
        return {
            "should_rebalance": False,
            "week_leverage": float(state.get("current_week_leverage") or 1.0),
            "ref_vol_28d": state.get("current_ref_vol_28d"),
            "targets": {},
            "skipped_small": [],
            "selection_meta": sel_meta,
            "warning": "候選標的不足，本次暫緩引擎一換倉",
        }

    week_lev, ref_vol = compute_vol_target_leverage(
        state["unscaled_1x"]["daily_returns"], before_date=today_str
    )
    e1_equity = float(state.get("equity_usdt") or 0.0)
    leg_notional = 0.5 * week_lev * max(0.0, e1_equity)

    targets: dict[str, dict[str, Any]] = {}
    skipped_small: list[dict[str, Any]] = []

    for side_label, weights in (("long", long_w), ("short", short_w)):
        for inst_id, w_leg in weights.items():
            b = bundles[inst_id]
            px = float(b.perp_price)
            meta = b.swap_meta
            ct_val = float(meta.get("ctVal") or 1.0)
            lot_sz = float(meta.get("lotSz") or 1.0)
            min_sz = float(meta.get("minSz") or 1.0)
            tick_sz = float(meta.get("tickSz") or 0.0001)
            max_mkt_sz = float(meta.get("maxMktSz") or 0.0) or None

            desired_notl = leg_notional * w_leg
            sz, actual_notl = notional_to_swap_contracts(
                notional_usdt=desired_notl,
                price=px,
                ct_val=ct_val,
                lot_sz=lot_sz,
                min_sz=min_sz,
                max_mkt_sz=max_mkt_sz,
            )
            if sz <= 0:
                skipped_small.append(
                    {
                        "inst_id": inst_id,
                        "pos_side": side_label,
                        "desired_notional_usdt": round(desired_notl, 2),
                        "min_notional_usdt": round(min_sz * ct_val * px, 2),
                    }
                )
                continue

            # ONLY SHORT gets -35% hard SL; LONG gets NO hard SL; NO TP for either
            sl_px = calc_short_stop_loss_price(px, tick_sz, SHORT_STOP_LOSS_PCT) if side_label == "short" else None

            targets[inst_id] = {
                "inst_id": inst_id,
                "pos_side": side_label,
                "sz": sz,
                "ct_val": ct_val,
                "lot_sz": lot_sz,
                "min_sz": min_sz,
                "tick_sz": tick_sz,
                "ref_price": px,
                "desired_notional_usdt": round(desired_notl, 4),
                "target_notional_usdt": round(actual_notl, 4),
                "weight_leg": round(w_leg, 6),
                "weight_gross": round(w_leg * 0.5, 6),
                "stop_loss": sl_px,
                "swap_meta": meta,
            }

    return {
        "should_rebalance": True,
        "week_leverage": week_lev,
        "ref_vol_28d": ref_vol,
        "long_weights": long_w,
        "short_weights": short_w,
        "selection_meta": sel_meta,
        "targets": targets,
        "skipped_small": skipped_small,
        "leg_notional_usdt": leg_notional,
        "week_key": iso_week_key(now),
    }
