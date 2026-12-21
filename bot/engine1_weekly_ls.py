"""Engine 1: OKX USDT-SWAP Daily 1/7 Smooth Long/Short Strength Pairs (Phase 4 + Phase 11 A_SL_S35 + Phase 12 Daily_A_Smooth)."""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone
from typing import Any, Optional

from bot.market_data import DAY_MS, FOUR_H_MS, WEEK_MS, SymbolMarketBundle
from bot.sizing import calc_short_stop_loss_price, notional_to_swap_contracts, round_size_to_lot

# Exact Phase 4 / Phase 11 A_SL_S35 / Phase 12 Daily_A_Smooth parameters
POOL_SIZE = 40
K_PER_LEG = 8
SMOOTH_STEP_ALPHA = 1.0 / 7.0       # Daily 1/7 smooth move toward target weights (Phase 12 winner)
DUST_CLOSE_WEIGHT_FRAC = 0.005      # Close residual position (< 0.5% of subaccount equity) once out of target list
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
    """Phase 12 Daily_A_Smooth trigger (daily_smooth_1_7):
      1. First launch (`force_initial=True` or >= 04:00 UTC when never rebalanced yet), OR
      2. Daily >= 04:00 UTC (Taipei 12:00) and we have not yet executed today's 1/7 smooth rebalance.
    Uses daily UTC date key (`last_rebal_date`) for idempotency.
    """
    dt = now_utc.astimezone(timezone.utc)
    today_str = dt.strftime("%Y-%m-%d")
    last_rebal_date = state.get("last_rebal_date")
    if last_rebal_date is None and state.get("last_rebal_utc"):
        last_rebal_date = str(state["last_rebal_utc"])[:10]
    if last_rebal_date is None:
        return bool(force_initial or dt.hour >= 4)
    return dt.hour >= 4 and last_rebal_date != today_str


def create_initial_engine1_state(initial_equity_usdt: float, start_ts_utc: str) -> dict[str, Any]:
    """Initialize Engine 1 virtual sub-account state + parallel 1.0x unscaled reference book."""
    eq = float(initial_equity_usdt)
    return {
        "name_zh": "引擎一：每日 1/7 平滑強弱配對合約",
        "rebalance_mode": "daily_smooth_1_7",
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
        "stopped_today_date": None,
        "stopped_today": [],      # symbols stopped out via -35% SL today (never re-opened same day)
        "stopped_this_week": [],  # backward-compatible alias
        "last_rebal_date": None,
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
    smooth_alpha: float = SMOOTH_STEP_ALPHA,
) -> None:
    """Rebalance the parallel 1.0x reference book identically to Engine 1 daily_smooth_1_7 rebalance."""
    ref = state["unscaled_1x"]
    positions: dict[str, dict[str, Any]] = ref["positions"]
    eq_pre = float(ref["equity_usd"])
    target_qty: dict[str, float] = {}

    if eq_pre > 0 and long_weights and short_weights:
        w_tgt: dict[str, float] = {}
        for s, w in long_weights.items():
            w_tgt[s] = w_tgt.get(s, 0.0) + 0.5 * float(w)
        for s, w in short_weights.items():
            w_tgt[s] = w_tgt.get(s, 0.0) - 0.5 * float(w)

        cap_w = INV_VOL_CAP_GROSS
        dust_w = DUST_CLOSE_WEIGHT_FRAC
        w_new: dict[str, float] = {}
        px_map: dict[str, float] = {}

        for s in sorted(set(positions.keys()) | set(w_tgt.keys())):
            b = bundles.get(s)
            px = float(b.perp_price) if b is not None else float(positions[s]["last_mark"])
            if px <= 0:
                continue
            px_map[s] = px
            cur_notl = (float(positions[s]["qty"]) * px) if s in positions else 0.0
            w_c = cur_notl / eq_pre
            w_t = w_tgt.get(s, 0.0)
            wn = w_c + smooth_alpha * (w_t - w_c)
            if abs(w_t) < 1e-12 and abs(wn) < dust_w:
                wn = 0.0
            if wn > cap_w:
                wn = cap_w
            elif wn < -cap_w:
                wn = -cap_w
            if abs(wn) > 1e-12:
                w_new[s] = wn

        long_sum = sum(v for v in w_new.values() if v > 0)
        short_sum = sum(-v for v in w_new.values() if v < 0)
        if long_sum > 0.5 and long_sum > 1e-12:
            scale = 0.5 / long_sum
            for s in list(w_new.keys()):
                if w_new[s] > 0:
                    w_new[s] *= scale
        if short_sum > 0.5 and short_sum > 1e-12:
            scale = 0.5 / short_sum
            for s in list(w_new.keys()):
                if w_new[s] < 0:
                    w_new[s] *= scale

        for s, wn in w_new.items():
            px = px_map.get(s, 0.0)
            if px > 0:
                target_qty[s] = (wn * eq_pre) / px

    new_positions: dict[str, dict[str, Any]] = {}
    for sym in sorted(set(positions.keys()) | set(target_qty.keys())):
        b = bundles.get(sym)
        px = float(b.perp_price) if b is not None else float(positions[sym]["last_mark"])
        old_pos = positions.get(sym)
        old_q = float(old_pos["qty"]) if old_pos is not None else 0.0
        new_q = float(target_qty.get(sym, 0.0))
        turn = abs(new_q - old_q) * px
        ref["equity_usd"] = float(ref["equity_usd"]) - turn * (REF_FEE_RATE + REF_SLIP_RATE)
        if abs(new_q) > 1e-15:
            is_side_flip = (old_pos is not None) and (old_q * new_q < 0)
            if old_pos is None or is_side_flip or abs(old_q) <= 1e-15:
                entry_px = px
                entry_ts_ms = now_ms
                last_f_ts = now_ms
                last_chk = latest_closed_bar_ts
            elif abs(new_q) > abs(old_q) + 1e-15:
                add_q = abs(new_q) - abs(old_q)
                entry_px = (abs(old_q) * float(old_pos["entry_px"]) + add_q * px) / abs(new_q)
                entry_ts_ms = int(old_pos.get("entry_ts_ms") or now_ms)
                last_f_ts = int(old_pos.get("last_funding_ts_ms") or now_ms)
                last_chk = int(old_pos.get("last_checked_bar_ts") or latest_closed_bar_ts)
            else:
                entry_px = float(old_pos["entry_px"])
                entry_ts_ms = int(old_pos.get("entry_ts_ms") or now_ms)
                last_f_ts = int(old_pos.get("last_funding_ts_ms") or now_ms)
                last_chk = int(old_pos.get("last_checked_bar_ts") or latest_closed_bar_ts)

            new_positions[sym] = {
                "qty": new_q,
                "entry_px": entry_px,
                "last_mark": px,
                "stop_px": (entry_px * (1.0 + SHORT_STOP_LOSS_PCT)) if new_q < 0 else None,
                "entry_ts_ms": entry_ts_ms,
                "last_funding_ts_ms": last_f_ts,
                "last_checked_bar_ts": last_chk,
            }
    ref["positions"] = new_positions


def build_engine1_rebalance_plan(
    state: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
    force_initial: bool = False,
    smooth_alpha: float = SMOOTH_STEP_ALPHA,
) -> dict[str, Any]:
    """Compute Engine 1 daily 1/7 smooth target positions & OKX contract sizes (respecting ctVal/lotSz/minSz).

    Phase 12 Daily_A_Smooth (`daily_smooth_1_7`):
      - Runs daily >= 04:00 UTC (Taipei 12:00), guarded by `last_rebal_date`
      - Moves current positions 1/7 of the way toward today's ideal Top-8 Long / Bottom-8 Short targets
      - New entries open 1/7 on day 1; continuing positions trade only the delta (skipping deltas < lotSz/minSz)
      - Dropped-out symbols trim 1/7 per day; closed completely once residual < 0.5% of subaccount equity or < minSz
      - Enforces 15% single-coin gross cap and 50% per-leg gross cap (scaled by 20% target-vol leverage [0.3x, 1.5x])
      - Never re-opens a SHORT that was stopped out via -35% SL earlier on the same day
    """
    now = now_utc.astimezone(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")
    bundles: dict[str, SymbolMarketBundle] = snapshot["bundles"]

    state["rebalance_mode"] = "daily_smooth_1_7"
    state["name_zh"] = "引擎一：每日 1/7 平滑強弱配對合約"

    step_unscaled_1x_reference(state, bundles, now)

    if not should_rebalance_engine1(state, now, force_initial=force_initial):
        return {
            "should_rebalance": False,
            "rebalance_mode": "daily_smooth_1_7",
            "rebal_date": today_str,
            "week_leverage": float(state.get("current_week_leverage") or 1.0),
            "ref_vol_28d": state.get("current_ref_vol_28d"),
            "targets": {},
            "skipped_small": [],
            "skipped_micro": [],
            "dust_closed": [],
            "skipped_stopped_today": [],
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
            "rebalance_mode": "daily_smooth_1_7",
            "rebal_date": today_str,
            "week_leverage": float(state.get("current_week_leverage") or 1.0),
            "ref_vol_28d": state.get("current_ref_vol_28d"),
            "targets": {},
            "skipped_small": [],
            "skipped_micro": [],
            "dust_closed": [],
            "skipped_stopped_today": [],
            "selection_meta": sel_meta,
            "warning": "候選標的不足，本次暫緩引擎一平滑調倉",
        }

    day_lev, ref_vol = compute_vol_target_leverage(
        state["unscaled_1x"]["daily_returns"], before_date=today_str
    )
    e1_equity = max(0.0, float(state.get("equity_usdt") or 0.0))
    leg_notional = 0.5 * day_lev * e1_equity

    cur_positions: dict[str, dict[str, Any]] = state.get("positions", {})
    swap_prices: dict[str, float] = snapshot.get("swap_prices", {})
    swap_meta_map: dict[str, dict[str, Any]] = snapshot.get("swap_meta", {})

    # Same-day -35% short stop-out block: never re-open a stopped short on the same UTC day
    stopped_today_set = (
        set(state.get("stopped_today", []))
        if state.get("stopped_today_date") == today_str
        else set()
    )

    w_tgt: dict[str, float] = {}
    skipped_stopped_today: list[str] = []
    for s, w in long_w.items():
        w_tgt[s] = w_tgt.get(s, 0.0) + 0.5 * day_lev * float(w)
    for s, w in short_w.items():
        if s in stopped_today_set:
            skipped_stopped_today.append(s)
            continue
        w_tgt[s] = w_tgt.get(s, 0.0) - 0.5 * day_lev * float(w)

    cap_w = INV_VOL_CAP_GROSS * day_lev
    w_new: dict[str, float] = {}
    px_map: dict[str, float] = {}
    meta_map: dict[str, dict[str, Any]] = {}
    dust_closed: list[dict[str, Any]] = []

    for s in sorted(set(cur_positions.keys()) | set(w_tgt.keys())):
        b = bundles.get(s)
        pos = cur_positions.get(s)
        px = (
            float(b.perp_price)
            if (b is not None and float(b.perp_price) > 0)
            else float(swap_prices.get(s) or (pos.get("entry_price") if pos else 0.0) or 0.0)
        )
        if px <= 0:
            continue
        meta = (
            b.swap_meta
            if (b is not None and b.swap_meta)
            else swap_meta_map.get(s, {})
        )
        ct_val = float(meta.get("ctVal") or (pos.get("ct_val") if pos else 1.0) or 1.0)
        px_map[s] = px
        meta_map[s] = meta

        if pos is not None:
            cur_signed_sz = float(pos["sz"]) if pos.get("pos_side") == "long" else -float(pos["sz"])
            cur_notl = cur_signed_sz * ct_val * px
            w_c = (cur_notl / e1_equity) if e1_equity > 0 else 0.0
        else:
            w_c = 0.0

        w_t = w_tgt.get(s, 0.0)
        wn = w_c + smooth_alpha * (w_t - w_c)

        # Dust cleanup: once dropped out of target list, close completely if residual < 0.5% of subaccount equity
        if abs(w_t) < 1e-12 and abs(wn) < DUST_CLOSE_WEIGHT_FRAC:
            if pos is not None:
                dust_closed.append(
                    {
                        "inst_id": s,
                        "reason": "dust_below_0_5pct",
                        "residual_weight_pct": round(abs(wn) * 100.0, 4),
                    }
                )
            wn = 0.0

        if wn > cap_w:
            wn = cap_w
        elif wn < -cap_w:
            wn = -cap_w

        if abs(wn) > 1e-12:
            w_new[s] = wn

    # Enforce strict per-leg gross exposure cap
    long_sum = sum(v for v in w_new.values() if v > 0)
    short_sum = sum(-v for v in w_new.values() if v < 0)
    if long_sum > 0.5 * day_lev and long_sum > 1e-12:
        scale = (0.5 * day_lev) / long_sum
        for s in list(w_new.keys()):
            if w_new[s] > 0:
                w_new[s] *= scale
    if short_sum > 0.5 * day_lev and short_sum > 1e-12:
        scale = (0.5 * day_lev) / short_sum
        for s in list(w_new.keys()):
            if w_new[s] < 0:
                w_new[s] *= scale

    targets: dict[str, dict[str, Any]] = {}
    skipped_small: list[dict[str, Any]] = []
    skipped_micro: list[dict[str, Any]] = []

    for inst_id, wn in sorted(w_new.items()):
        px = px_map[inst_id]
        meta = meta_map.get(inst_id, {})
        pos = cur_positions.get(inst_id)
        ct_val = float(meta.get("ctVal") or (pos.get("ct_val") if pos else 1.0) or 1.0)
        lot_sz = float(meta.get("lotSz") or (pos.get("lot_sz") if pos else 1.0) or 1.0)
        min_sz = float(meta.get("minSz") or 1.0)
        tick_sz = float(meta.get("tickSz") or (pos.get("tick_sz") if pos else 0.0001) or 0.0001)
        max_mkt_sz = float(meta.get("maxMktSz") or 0.0) or None

        side_label = "long" if wn > 0 else "short"
        desired_notl = abs(wn) * e1_equity
        raw_target_sz = desired_notl / (px * ct_val) if (px > 0 and ct_val > 0) else 0.0
        if max_mkt_sz is not None and max_mkt_sz > 0:
            raw_target_sz = min(raw_target_sz, max_mkt_sz)

        is_same_side = (pos is not None) and (str(pos.get("pos_side")) == side_label)
        old_sz = float(pos["sz"]) if is_same_side else 0.0
        is_dropped_out = abs(w_tgt.get(inst_id, 0.0)) < 1e-12

        floored_target_sz, actual_notl = notional_to_swap_contracts(
            notional_usdt=desired_notl,
            price=px,
            ct_val=ct_val,
            lot_sz=lot_sz,
            min_sz=min_sz,
            max_mkt_sz=max_mkt_sz,
        )

        if not is_same_side:
            # Fresh 1/7 entry or side flip
            if floored_target_sz <= 0:
                skipped_small.append(
                    {
                        "inst_id": inst_id,
                        "pos_side": side_label,
                        "desired_notional_usdt": round(desired_notl, 2),
                        "min_notional_usdt": round(min_sz * ct_val * px, 2),
                    }
                )
                continue
            final_target_sz = floored_target_sz
            planned_action = "OPEN"
        elif is_dropped_out:
            # Dropped out of target list: trim 1/7 per day, or close completely once residual < minSz
            if floored_target_sz < min_sz or floored_target_sz <= 0:
                dust_closed.append(
                    {
                        "inst_id": inst_id,
                        "reason": "residual_below_min_sz",
                        "residual_weight_pct": round(abs(wn) * 100.0, 4),
                    }
                )
                continue
            reduce_sz = round_size_to_lot(max(0.0, old_sz - floored_target_sz), lot_sz)
            if reduce_sz < min_sz:
                if old_sz - min_sz < min_sz:
                    dust_closed.append(
                        {
                            "inst_id": inst_id,
                            "reason": "residual_below_min_sz_after_step",
                            "residual_weight_pct": round(abs(wn) * 100.0, 4),
                        }
                    )
                    continue
                reduce_sz = min_sz
                final_target_sz = round_size_to_lot(old_sz - reduce_sz, lot_sz)
            else:
                final_target_sz = floored_target_sz
            if final_target_sz < min_sz or final_target_sz <= 0:
                dust_closed.append(
                    {
                        "inst_id": inst_id,
                        "reason": "residual_below_min_sz",
                        "residual_weight_pct": round(abs(wn) * 100.0, 4),
                    }
                )
                continue
            actual_notl = final_target_sz * px * ct_val
            planned_action = "REDUCE"
        else:
            # Continuing same-side position in target list: trade delta only if >= lotSz (and >= minSz)
            raw_delta = raw_target_sz - old_sz
            step_sz = round_size_to_lot(abs(raw_delta), lot_sz)
            if step_sz < lot_sz or step_sz < min_sz or step_sz <= 0:
                final_target_sz = old_sz
                actual_notl = old_sz * px * ct_val
                planned_action = "HOLD_MICRO_SKIP"
                skipped_micro.append(
                    {
                        "inst_id": inst_id,
                        "pos_side": side_label,
                        "old_sz": old_sz,
                        "raw_target_sz": round(raw_target_sz, 6),
                        "raw_delta_sz": round(raw_delta, 6),
                        "lot_sz": lot_sz,
                        "min_sz": min_sz,
                    }
                )
            elif raw_delta > 0:
                final_target_sz = round_size_to_lot(old_sz + step_sz, lot_sz)
                actual_notl = final_target_sz * px * ct_val
                planned_action = "ADD"
            else:
                rem_sz = round_size_to_lot(max(0.0, old_sz - step_sz), lot_sz)
                if rem_sz < min_sz:
                    if old_sz > min_sz and round_size_to_lot(old_sz - min_sz, lot_sz) >= min_sz:
                        final_target_sz = min_sz
                        planned_action = "REDUCE"
                    else:
                        final_target_sz = old_sz
                        planned_action = "HOLD_MICRO_SKIP"
                else:
                    final_target_sz = rem_sz
                    planned_action = "REDUCE"
                actual_notl = final_target_sz * px * ct_val

        # ONLY SHORT gets -35% hard SL (weighted-avg entry on ADD, preserved entry on REDUCE/HOLD); LONG has NO hard SL
        if side_label == "short":
            if is_same_side and pos is not None:
                old_entry_px = float(pos.get("entry_price") or px)
                if final_target_sz > old_sz + 1e-12:
                    add_q = final_target_sz - old_sz
                    est_entry_px = (old_sz * old_entry_px + add_q * px) / final_target_sz
                else:
                    est_entry_px = old_entry_px
            else:
                est_entry_px = px
            sl_px = calc_short_stop_loss_price(est_entry_px, tick_sz, SHORT_STOP_LOSS_PCT)
        else:
            sl_px = None

        w_leg_display = float(long_w.get(inst_id, short_w.get(inst_id, 0.0)))
        w_gross_actual = (actual_notl / e1_equity) if e1_equity > 0 else abs(wn)

        targets[inst_id] = {
            "inst_id": inst_id,
            "pos_side": side_label,
            "sz": final_target_sz,
            "old_sz": old_sz,
            "delta_sz": round(final_target_sz - old_sz, 10),
            "planned_action": planned_action,
            "is_dropped_out": is_dropped_out,
            "ct_val": ct_val,
            "lot_sz": lot_sz,
            "min_sz": min_sz,
            "tick_sz": tick_sz,
            "ref_price": px,
            "desired_notional_usdt": round(desired_notl, 4),
            "target_notional_usdt": round(actual_notl, 4),
            "weight_leg": round(w_leg_display, 6),
            "weight_gross": round(w_gross_actual, 6),
            "ideal_weight_gross": round(abs(w_tgt.get(inst_id, 0.0)), 6),
            "stop_loss": sl_px,
            "swap_meta": meta,
        }

    return {
        "should_rebalance": True,
        "rebalance_mode": "daily_smooth_1_7",
        "smooth_alpha": smooth_alpha,
        "rebal_date": today_str,
        "week_leverage": day_lev,
        "day_leverage": day_lev,
        "ref_vol_28d": ref_vol,
        "long_weights": long_w,
        "short_weights": short_w,
        "selection_meta": sel_meta,
        "targets": targets,
        "skipped_small": skipped_small,
        "skipped_micro": skipped_micro,
        "dust_closed": dust_closed,
        "skipped_stopped_today": skipped_stopped_today,
        "leg_notional_usdt": leg_notional,
        "week_key": iso_week_key(now),
    }
