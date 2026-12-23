"""Engine 2: OKX Spot 50d MA Trend + Idle Cash Veteran Carry (Aligned with V2 Phase 8 + Phase 10)."""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone
from typing import Any, Optional

from bot.market_data import DAY_MS, FOUR_H_MS, WEEK_MS, SymbolMarketBundle
from bot.sizing import calc_carry_matched_sizes, notional_to_spot_qty, round_size_to_lot

# Exact Phase 8 / Phase 10 parameters
SPOT_TOP_N = 10
SPOT_MA_DAYS = 50
SPOT_SINGLE_CAP = 0.20            # 20% max weight per coin
SPOT_VOL_TARGET_ANN = 0.20        # 20% annualized target vol (capped at 1.0x, zero leverage)
SPOT_MIN_DELTA_USDT = 15.0        # ignore tiny spot rebalancing churn < $15 unless full exit

BUFFER_PCT = 0.10                 # Mandatory 10% free cash liquidity buffer when carrying
CARRY_MAX_CAP = 0.80              # Max 80% of Engine 2 equity allocated to Carry
CARRY_MAX_SLOTS = 5               # Max 5 Carry slots => 16% max per slot
CARRY_BASE_SLOT_FRAC = CARRY_MAX_CAP / float(CARRY_MAX_SLOTS)  # 0.16
CARRY_MIN_LISTED_DAYS = 180.0     # 180-day veteran coin whitelist
CARRY_ENTRY_RATE_8H = 0.00015     # >= 0.015% per 8h (~16.4% APR)
CARRY_EXIT_RATE_8H = 0.00005      # < 0.005% per 8h
CARRY_DRIFT_THRESH = 0.20         # +-20% delta / slot drift rebalance trigger
CARRY_MIN_NOTIONAL_USDT = 100.0   # minimum Carry slot size
EXTREME_FUNDING_ABS = 0.005       # |rate| >= 0.5%

REF_SPOT_COST = 0.00100           # 5 bps fee + 5 bps slip for unscaled_spot_1x tracker


def waterfill_capped_weights(raw_map: dict[str, float], cap: float) -> dict[str, float]:
    """Exact Phase 8 / Phase 10 water-filling projection onto capped simplex."""
    n = len(raw_map)
    if n == 0:
        return {}
    eff_cap = min(1.0, max(1.0 / n, cap))
    fixed: dict[str, float] = {}
    free = set(raw_map.keys())
    rem_mass = 1.0
    while free:
        s_raw = sum(raw_map[s] for s in free)
        if s_raw <= 0:
            eq = rem_mass / len(free)
            for s in free:
                fixed[s] = eq
            break
        over = [s for s in free if (raw_map[s] / s_raw) * rem_mass > eff_cap + 1e-12]
        if not over:
            for s in free:
                fixed[s] = (raw_map[s] / s_raw) * rem_mass
            break
        for s in over:
            fixed[s] = eff_cap
            free.remove(s)
            rem_mass -= eff_cap
    tot = sum(fixed.values())
    if tot > 0:
        for s in fixed:
            fixed[s] /= tot
    return fixed


def calc_carry_cap(equity_usdt: float, spot_notional_usdt: float) -> float:
    """Exact Phase 10 rule: min(0.80 * e2_equity, max(0, e2_equity - spot_notional - 0.10 * e2_equity))."""
    if equity_usdt <= 0.0:
        return 0.0
    idle = max(0.0, equity_usdt - spot_notional_usdt)
    return min(CARRY_MAX_CAP * equity_usdt, max(0.0, idle - BUFFER_PCT * equity_usdt))


def compute_spot_vt_scale(
    unscaled_spot_1x_daily_returns: list[dict[str, Any]],
    before_date: str,
    vol_target_ann: float = SPOT_VOL_TARGET_ANN,
) -> tuple[float, Optional[float]]:
    """Zero-lookahead 20% annualized vol scaling capped at 1.0x (1.0x during <28d warmup)."""
    valid = [float(r["ret"]) for r in unscaled_spot_1x_daily_returns if str(r.get("date", "")) < before_date]
    if len(valid) < 28:
        return 1.0, None
    win = valid[-28:]
    std_d = statistics.stdev(win)
    if std_d < 1e-8:
        return 1.0, 0.0
    ann_v = std_d * math.sqrt(365.0)
    return min(1.0, max(0.0, vol_target_ann / ann_v)), ann_v


def should_run_daily_spot_check(
    state: dict[str, Any],
    now_utc: datetime,
    force_initial: bool = False,
) -> bool:
    """Daily at 04:00 UTC (Taipei 12:00), or on initial V2 launch."""
    dt = now_utc.astimezone(timezone.utc)
    today_str = dt.strftime("%Y-%m-%d")
    if state.get("last_spot_daily_date") is None:
        return bool(force_initial or dt.hour >= 4)
    return dt.hour >= 4 and state.get("last_spot_daily_date") != today_str


def select_spot_ma50_targets(
    sig_ts_ms: int,
    spot_candidates_swap_ids: list[str],
    bundles: dict[str, SymbolMarketBundle],
    vt_scale: float,
) -> tuple[dict[str, float], dict[str, float], dict[str, Any]]:
    """Exact Phase 8 P8_2 Spot Trend MA50 Top 10 VT20 selection:
      - Pick Top 10 OKX coins with active Spot (BTC/ETH first, skip-and-backfill).
      - Exclude coins with past-7d 1h settlement or |funding| >= 0.5%.
      - Compute 28d inv-vol weights (water-filled, capped at 20%).
      - Hold ONLY coins where latest closed spot close > 50-day MA.
      - Scale by vt_scale (<= 1.0x); never leverage.
    Returns (vt_target_weights_by_spot_id, base_1x_weights_by_spot_id, diagnostics).
    """
    raw_pool: list[str] = []
    for swap_id in spot_candidates_swap_ids:
        b = bundles.get(swap_id)
        if (
            b is None
            or b.spot_symbol is None
            or b.spot_klines is None
            or b.spot_price is None
            or b.spot_price <= 0
            or len(b.spot_klines.ts) == 0
        ):
            continue
        raw_pool.append(swap_id)
        if len(raw_pool) >= SPOT_TOP_N:
            break

    inv_vol_pool: dict[str, float] = {}
    above_ma: set[str] = set()
    coin_checks: list[dict[str, Any]] = []

    for swap_id in raw_pool:
        b = bundles[swap_id]
        assert b.spot_klines is not None and b.spot_symbol is not None
        spot_id = b.spot_symbol
        eval_ts = sig_ts_ms if b.spot_klines.has_bar(sig_ts_ms) else b.spot_klines.last_ts
        is_sq, has_1h, has_ext = b.funding.is_1h_or_extreme_in_window(
            sig_ts_ms - WEEK_MS, sig_ts_ms, EXTREME_FUNDING_ABS
        )
        if is_sq:
            coin_checks.append(
                {
                    "swap_symbol": swap_id,
                    "spot_symbol": spot_id,
                    "status": "excluded_extreme_funding",
                    "has_1h": has_1h,
                    "has_extreme": has_ext,
                }
            )
            continue
        c_now, ma50, v28 = b.spot_klines.ma_daily_and_vol28(eval_ts, ma_days=SPOT_MA_DAYS)
        if c_now is None or ma50 is None or v28 is None:
            coin_checks.append(
                {
                    "swap_symbol": swap_id,
                    "spot_symbol": spot_id,
                    "status": "insufficient_history",
                }
            )
            continue
        inv_vol_pool[spot_id] = 1.0 / v28
        is_above = c_now > ma50
        if is_above:
            above_ma.add(spot_id)
        coin_checks.append(
            {
                "swap_symbol": swap_id,
                "spot_symbol": spot_id,
                "close": round(c_now, 8),
                "ma50": round(ma50, 8),
                "vol_28d": round(v28, 4),
                "above_ma50": is_above,
                "status": "hold" if is_above else "cash",
            }
        )

    base_budget = waterfill_capped_weights(inv_vol_pool, SPOT_SINGLE_CAP) if inv_vol_pool else {}
    base_1x_w = {s: min(SPOT_SINGLE_CAP, base_budget[s]) for s in sorted(above_ma) if s in base_budget}
    tot_b = sum(base_1x_w.values())
    if tot_b > 1.0:
        sc = 1.0 / tot_b
        base_1x_w = {s: w * sc for s, w in base_1x_w.items()}

    clamped_vt = min(1.0, max(0.0, vt_scale))
    target_w = {s: w * clamped_vt for s, w in base_1x_w.items()}
    meta = {
        "pool_top10": [bundles[s].spot_symbol for s in raw_pool if bundles[s].spot_symbol],
        "vt_scale": round(clamped_vt, 6),
        "n_above_ma50": len(above_ma),
        "target_spot_exposure_pct": round(sum(target_w.values()) * 100.0, 2),
        "coin_checks": coin_checks,
    }
    return target_w, base_1x_w, meta


def create_initial_engine2_state(initial_equity_usdt: float, start_ts_utc: str) -> dict[str, Any]:
    """Initialize Engine 2 virtual sub-account state (Spot MA50 + Idle Cash Veteran Carry)."""
    eq = float(initial_equity_usdt)
    return {
        "name_zh": "引擎二：現貨 50 日均線＋閒錢套利",
        "allocation_ratio": 0.50,
        "started_at_utc": start_ts_utc,
        "initial_equity_usdt": round(eq, 6),
        "equity_usdt": round(eq, 6),
        "peak_equity_usdt": round(eq, 6),
        "max_drawdown_pct": 0.0,
        "realized_pnl_usdt": 0.0,
        "current_vt_scale": 1.0,
        "current_ref_vol_28d": None,
        "spot_positions": {},   # keyed by spot_id e.g. "BTC-USDT"
        "carry_positions": {},  # keyed by swap_id e.g. "ETH-USDT-SWAP"
        "last_spot_daily_date": None,
        "last_spot_rebal_utc": None,
        "last_daily_date": None,
        "last_step_utc": start_ts_utc,
        "last_spot_meta": {},
        "last_carry_meta": {},
        "cb_events": [],
        "unscaled_spot_1x": {
            "initial_equity_usd": eq,
            "equity_usd": eq,
            "prev_daily_equity_usd": eq,
            "positions": {},
            "daily_returns": [],
        },
    }


def step_unscaled_spot_1x_reference(
    state: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
) -> None:
    """Mark unscaled_spot_1x reference portfolio & record daily return once per UTC day."""
    now = now_utc.astimezone(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")
    spot_prices: dict[str, float] = snapshot.get("spot_prices", {})
    ref = state.setdefault(
        "unscaled_spot_1x",
        {
            "initial_equity_usd": float(state.get("initial_equity_usdt") or 10000.0),
            "equity_usd": float(state.get("equity_usdt") or 10000.0),
            "prev_daily_equity_usd": float(state.get("equity_usdt") or 10000.0),
            "positions": {},
            "daily_returns": [],
        },
    )
    for spot_id, pos in ref.setdefault("positions", {}).items():
        px = float(spot_prices.get(spot_id) or pos.get("last_px") or 0.0)
        if px > 0:
            dp = float(pos["qty"]) * (px - float(pos["last_px"]))
            ref["equity_usd"] = float(ref["equity_usd"]) + dp
            pos["last_px"] = px

    if state.get("last_daily_date") != today_str and (now.hour >= 4 or state.get("last_daily_date") is None):
        prev_eq = float(ref.get("prev_daily_equity_usd") or ref["initial_equity_usd"])
        cur_eq = float(ref["equity_usd"])
        if state.get("last_daily_date") is not None and prev_eq > 0:
            ref.setdefault("daily_returns", []).append({"date": today_str, "ret": (cur_eq / prev_eq) - 1.0})
            ref["daily_returns"] = ref["daily_returns"][-400:]
        ref["prev_daily_equity_usd"] = cur_eq
        state["last_daily_date"] = today_str


def update_unscaled_spot_1x_positions(
    state: dict[str, Any],
    base_1x_weights: dict[str, float],
    spot_prices: dict[str, float],
) -> None:
    """Mirror base 1.0x unscaled Spot portfolio into unscaled_spot_1x."""
    ref = state["unscaled_spot_1x"]
    s_eq = float(ref["equity_usd"])
    new_pos: dict[str, dict[str, Any]] = {}
    for spot_id in sorted(set(ref["positions"].keys()) | set(base_1x_weights.keys())):
        old_q = float(ref["positions"][spot_id]["qty"]) if spot_id in ref["positions"] else 0.0
        px = float(spot_prices.get(spot_id) or (ref["positions"][spot_id]["last_px"] if spot_id in ref["positions"] else 0.0))
        w = float(base_1x_weights.get(spot_id, 0.0))
        new_q = (w * s_eq / px) if (px > 0 and s_eq > 0 and w > 1e-12) else 0.0
        turn = abs(new_q - old_q) * px
        ref["equity_usd"] = float(ref["equity_usd"]) - turn * REF_SPOT_COST
        if new_q > 1e-15:
            new_pos[spot_id] = {"qty": new_q, "last_px": px}
    ref["positions"] = new_pos


def assert_engine2_margin_utilization(
    e2_equity_usdt: float,
    spot_notional_usdt: float,
    carry_spot_notional_usdt: float,
    tol: float = 1e-4,
) -> float:
    """Hard invariant: Engine 2 total capital utilization (Spot + Carry Spot) <= 100%."""
    if e2_equity_usdt <= 0:
        return 0.0
    util = (spot_notional_usdt + carry_spot_notional_usdt) / e2_equity_usdt
    if util > 1.0 + tol:
        raise AssertionError(
            f"引擎二保證金動用率超限：{util * 100:.2f}% > 100% "
            f"(spot={spot_notional_usdt:.2f}, carry={carry_spot_notional_usdt:.2f}, eq={e2_equity_usdt:.2f})"
        )
    return util


def build_engine2_action_plan(
    state: dict[str, Any],
    snapshot: dict[str, Any],
    now_utc: datetime,
    force_initial: bool = False,
) -> dict[str, Any]:
    """Compute ordered Engine 2 action plan enforcing:
      1. 4h Carry Circuit Breakers & Weak-Funding Exits FIRST.
      2. Daily 04:00 UTC (Taipei 12:00) Spot MA50 evaluation (100% cash priority).
      3. Carry proportional scale-down BEFORE Spot buys if Spot needs cash.
      4. Spot MA50 sells before Spot MA50 buys (utilization strictly <= 100%).
      5. +-20% Carry delta/slot drift rebalance on remaining Carry positions.
      6. New veteran (>=180d) Carry entries into free slots (<=5) using strictly post-Spot idle cash.
    """
    now = now_utc.astimezone(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    today_str = now.strftime("%Y-%m-%d")
    bundles: dict[str, SymbolMarketBundle] = snapshot["bundles"]
    spot_prices: dict[str, float] = snapshot.get("spot_prices", {})
    swap_prices: dict[str, float] = snapshot.get("swap_prices", {})
    spot_meta_map: dict[str, dict[str, Any]] = snapshot.get("spot_meta", {})
    swap_meta_map: dict[str, dict[str, Any]] = snapshot.get("swap_meta", {})
    latest_closed_bar_ts = int(snapshot["latest_closed_bar_ts"])

    step_unscaled_spot_1x_reference(state, snapshot, now)

    e2_eq = max(0.0, float(state.get("equity_usdt") or 0.0))

    carry_exits: list[dict[str, Any]] = []
    carry_scaledowns: list[dict[str, Any]] = []
    spot_sells: list[dict[str, Any]] = []
    spot_buys: list[dict[str, Any]] = []
    carry_rebalances: list[dict[str, Any]] = []
    carry_entries: list[dict[str, Any]] = []

    # Track projected open carry positions after exits
    surviving_carry: dict[str, dict[str, Any]] = {}

    # 1. 4h Carry Circuit Breakers & Weak-Funding Exits
    for swap_id in sorted(state.get("carry_positions", {}).keys()):
        pos = state["carry_positions"][swap_id]
        b = bundles.get(swap_id)
        spot_id = str(pos.get("spot_symbol") or f"{swap_id.split('-')[0]}-USDT")
        s_px = float(spot_prices.get(spot_id) or pos.get("last_spot_px") or 0.0)
        p_px = float(swap_prices.get(swap_id) or pos.get("last_perp_px") or 0.0)

        exit_reason: Optional[str] = None
        is_cb = False
        cb_meta: dict[str, Any] = {}

        if b is not None:
            recent_ev = b.funding.events_in_window(now_ms - FOUR_H_MS, now_ms)
            for ft, rate, dt_h in recent_ev:
                if dt_h <= 1.5:
                    exit_reason = "CB_1H_SETTLE"
                    is_cb = True
                    cb_meta = {"event_ts_ms": ft, "rate": rate, "dt_h": dt_h}
                    break
                if abs(rate) >= EXTREME_FUNDING_ABS:
                    exit_reason = "CB_EXTREME_RATE"
                    is_cb = True
                    cb_meta = {"event_ts_ms": ft, "rate": rate, "dt_h": dt_h}
                    break
                if rate < 0.0:
                    exit_reason = "CB_NEG_FUND"
                    is_cb = True
                    cb_meta = {"event_ts_ms": ft, "rate": rate, "dt_h": dt_h}
                    break

            if exit_reason is None:
                is_sq, _, _ = b.funding.is_1h_or_extreme_in_window(
                    now_ms - WEEK_MS, now_ms, EXTREME_FUNDING_ABS
                )
                if is_sq:
                    exit_reason = "DEMON_EXIT"
                else:
                    _, rate_last = b.funding.latest_rate_at_or_before(now_ms, max_age_ms=DAY_MS)
                    if rate_last is None or rate_last < 0.0:
                        exit_reason = "NEG_FUNDING"
                    else:
                        fsum, fcnt = b.funding.sum_and_count_in_window(now_ms - WEEK_MS, now_ms)
                        avg8h = fsum / 21.0
                        if fcnt < 15 or avg8h < CARRY_EXIT_RATE_8H:
                            exit_reason = "LOW_AVG_FUNDING"

        if exit_reason is not None:
            carry_exits.append(
                {
                    "action": "CARRY_CLOSE",
                    "swap_id": swap_id,
                    "spot_id": spot_id,
                    "reason": exit_reason,
                    "is_cb": is_cb,
                    "cb_meta": cb_meta,
                    "spot_px": s_px,
                    "perp_px": p_px,
                    "spot_qty": float(pos.get("spot_qty") or 0.0),
                    "swap_sz": float(pos.get("swap_sz") or 0.0),
                }
            )
        else:
            surviving_carry[swap_id] = pos

    # 2. Daily 04:00 UTC (Taipei 12:00) Spot MA50 Evaluation
    did_spot_check = should_run_daily_spot_check(state, now, force_initial=force_initial)
    target_spot_w: Optional[dict[str, float]] = None
    base_1x_spot_w: Optional[dict[str, float]] = None
    spot_meta: dict[str, Any] = state.get("last_spot_meta", {})
    vt_scale = float(state.get("current_vt_scale") or 1.0)
    ref_vol = state.get("current_ref_vol_28d")

    if did_spot_check:
        vt_scale, ref_vol = compute_spot_vt_scale(
            state["unscaled_spot_1x"]["daily_returns"], before_date=today_str
        )
        target_spot_w, base_1x_spot_w, spot_meta = select_spot_ma50_targets(
            sig_ts_ms=latest_closed_bar_ts,
            spot_candidates_swap_ids=snapshot.get("spot_top_candidates", snapshot["pool_top40"]),
            bundles=bundles,
            vt_scale=vt_scale,
        )

    # Compute desired Spot notional
    if target_spot_w is not None:
        # Never exceed 100% of Engine 2 equity (reserve 0.2% fee/slip headroom)
        raw_spot_notl = sum(w * e2_eq for w in target_spot_w.values())
        max_spot_cap = e2_eq * 0.995
        spot_cap_scale = min(1.0, max_spot_cap / raw_spot_notl) if raw_spot_notl > max_spot_cap and raw_spot_notl > 0 else 1.0
        scaled_spot_w = {s: w * spot_cap_scale for s, w in target_spot_w.items()}
        desired_spot_notl = sum(w * e2_eq for w in scaled_spot_w.values())
    else:
        scaled_spot_w = None
        desired_spot_notl = sum(
            float(pos.get("qty") or 0.0) * float(spot_prices.get(sp_id) or pos.get("last_px") or 0.0)
            for sp_id, pos in state.get("spot_positions", {}).items()
        )

    allowed_carry_cap = calc_carry_cap(e2_eq, desired_spot_notl)

    # 3. Priority Carry Scale-Down & +-20% Drift Rebalance (strictly BEFORE Spot Buys!)
    projected_carry_notl: dict[str, float] = {}
    if surviving_carry and e2_eq > 0:
        n_open = len(surviving_carry)
        slot_target = (
            min(CARRY_BASE_SLOT_FRAC * e2_eq, allowed_carry_cap / float(n_open))
            if allowed_carry_cap > 0
            else 0.0
        )

        cur_spot_notls: dict[str, float] = {}
        cur_perp_notls: dict[str, float] = {}
        basis_drift_flags: dict[str, bool] = {}
        drift_flags: dict[str, bool] = {}
        for swap_id, pos in surviving_carry.items():
            spot_id = str(pos.get("spot_symbol") or f"{swap_id.split('-')[0]}-USDT")
            s_px = float(spot_prices.get(spot_id) or pos.get("last_spot_px") or 0.0)
            p_px = float(swap_prices.get(swap_id) or pos.get("last_perp_px") or 0.0)
            ct_val = float(pos.get("ct_val") or swap_meta_map.get(swap_id, {}).get("ctVal") or 1.0)
            s_notl = float(pos.get("spot_qty") or 0.0) * s_px
            p_notl = float(pos.get("swap_sz") or 0.0) * ct_val * p_px
            cur_spot_notls[swap_id] = s_notl
            cur_perp_notls[swap_id] = p_notl
            b_drift = abs(p_notl - s_notl) / s_notl if s_notl > 0 else 1.0
            a_drift = (
                max(abs(s_notl - slot_target) / slot_target, abs(p_notl - slot_target) / slot_target)
                if slot_target >= CARRY_MIN_NOTIONAL_USDT
                else 0.0
            )
            basis_drift_flags[swap_id] = b_drift > CARRY_DRIFT_THRESH
            drift_flags[swap_id] = basis_drift_flags[swap_id] or (a_drift > CARRY_DRIFT_THRESH)

        cur_carry_tot = sum(cur_spot_notls.values())
        need_scaledown = cur_carry_tot > allowed_carry_cap + 1.0

        desired_notl: dict[str, float] = {}
        reasons: dict[str, Optional[str]] = {}
        for swap_id in sorted(surviving_carry.keys()):
            if basis_drift_flags[swap_id]:
                # Trim larger leg DOWN to smaller leg (capped at slot_target) to guarantee delta neutrality
                desired_notl[swap_id] = min(slot_target, min(cur_spot_notls[swap_id], cur_perp_notls[swap_id]))
                reasons[swap_id] = "REBAL_DELTA"
            elif drift_flags[swap_id]:
                desired_notl[swap_id] = slot_target
                reasons[swap_id] = "REBAL_DRIFT"
            else:
                desired_notl[swap_id] = cur_spot_notls[swap_id]
                reasons[swap_id] = None

        des_tot = sum(desired_notl.values())
        if des_tot > allowed_carry_cap + 1.0:
            scale_ratio = (allowed_carry_cap / des_tot) if (allowed_carry_cap >= 1.0 and des_tot > 0) else 0.0
            for swap_id in sorted(surviving_carry.keys()):
                desired_notl[swap_id] *= scale_ratio
                if reasons[swap_id] is None:
                    reasons[swap_id] = "IDLE_SCALE_DOWN"
                elif scale_ratio < 0.999999:
                    reasons[swap_id] = f"{reasons[swap_id]}+SCALE_DOWN"

        for swap_id in sorted(surviving_carry.keys()):
            r_lbl = reasons[swap_id]
            pos = surviving_carry[swap_id]
            spot_id = str(pos.get("spot_symbol") or f"{swap_id.split('-')[0]}-USDT")
            s_px = float(spot_prices.get(spot_id) or pos.get("last_spot_px") or 0.0)
            p_px = float(swap_prices.get(swap_id) or pos.get("last_perp_px") or 0.0)
            if r_lbl is None:
                projected_carry_notl[swap_id] = cur_spot_notls[swap_id]
                continue

            target_n = desired_notl[swap_id]
            if target_n < CARRY_MIN_NOTIONAL_USDT:
                carry_scaledowns.append(
                    {
                        "action": "CARRY_CLOSE",
                        "swap_id": swap_id,
                        "spot_id": spot_id,
                        "reason": "IDLE_CASH_CLOSE" if need_scaledown else r_lbl,
                        "is_cb": False,
                        "cb_meta": {},
                        "spot_px": s_px,
                        "perp_px": p_px,
                        "spot_qty": float(pos.get("spot_qty") or 0.0),
                        "swap_sz": float(pos.get("swap_sz") or 0.0),
                    }
                )
                continue

            new_spot_qty, new_swap_sz, matched_notl = calc_carry_matched_sizes(
                notional_usdt=target_n,
                spot_px=s_px,
                perp_px=p_px,
                spot_meta=spot_meta_map.get(spot_id, {}),
                swap_meta=swap_meta_map.get(swap_id, {}),
                min_notional_usdt=10.0,
            )
            px_gap = abs(p_px - s_px) / s_px if s_px > 0 else 1.0
            if (new_spot_qty <= 0 or new_swap_sz <= 0) and (s_px <= 0 or p_px <= 0 or px_gap > 0.10):
                # 模擬盤永續價若暫時脫離現貨，張數配對會失敗。這不是倉位真的小於最小張數，不能因此整筆平倉。
                projected_carry_notl[swap_id] = cur_spot_notls[swap_id]
                continue
            if new_spot_qty <= 0 or new_swap_sz <= 0:
                carry_scaledowns.append(
                    {
                        "action": "CARRY_CLOSE",
                        "swap_id": swap_id,
                        "spot_id": spot_id,
                        "reason": "BELOW_MIN_SZ_CLOSE",
                        "is_cb": False,
                        "cb_meta": {},
                        "spot_px": s_px,
                        "perp_px": p_px,
                        "spot_qty": float(pos.get("spot_qty") or 0.0),
                        "swap_sz": float(pos.get("swap_sz") or 0.0),
                    }
                )
                continue

            old_spot_qty = float(pos.get("spot_qty") or 0.0)
            old_swap_sz = float(pos.get("swap_sz") or 0.0)
            delta_spot = new_spot_qty - old_spot_qty
            delta_swap = new_swap_sz - old_swap_sz
            if abs(delta_spot) * s_px < SPOT_MIN_DELTA_USDT and abs(delta_swap) <= 0:
                projected_carry_notl[swap_id] = cur_spot_notls[swap_id]
                continue

            item = {
                "action": "CARRY_ADJUST",
                "swap_id": swap_id,
                "spot_id": spot_id,
                "reason": r_lbl,
                "spot_px": s_px,
                "perp_px": p_px,
                "old_spot_qty": old_spot_qty,
                "new_spot_qty": new_spot_qty,
                "old_swap_sz": old_swap_sz,
                "new_swap_sz": new_swap_sz,
                "target_notional_usdt": round(matched_notl, 4),
            }
            if matched_notl < cur_spot_notls[swap_id]:
                # Scale-downs execute BEFORE Spot buys to free USDT
                carry_scaledowns.append(item)
            else:
                carry_rebalances.append(item)
            projected_carry_notl[swap_id] = matched_notl

    # 4. Daily Spot MA50 Sells & Buys (sells first, then buys capped strictly by remaining budget)
    projected_spot_notl = desired_spot_notl
    if scaled_spot_w is not None:
        carry_spot_reserved = sum(projected_carry_notl.values())
        max_spot_budget = max(0.0, (e2_eq - carry_spot_reserved) * 0.998)
        raw_sum = sum(w * e2_eq for w in scaled_spot_w.values())
        final_scale = min(1.0, max_spot_budget / raw_sum) if raw_sum > max_spot_budget and raw_sum > 0 else 1.0

        target_spot_qtys: dict[str, float] = {}
        for spot_id, w in scaled_spot_w.items():
            px = float(spot_prices.get(spot_id) or 0.0)
            s_meta = spot_meta_map.get(spot_id, {})
            if px <= 0 or w <= 1e-12:
                continue
            qty, _notl = notional_to_spot_qty(
                notional_usdt=w * final_scale * e2_eq,
                price=px,
                lot_sz=float(s_meta.get("lotSz") or 0.000001),
                min_sz=float(s_meta.get("minSz") or 0.000001),
                min_notional_usdt=5.0,
            )
            if qty > 0:
                target_spot_qtys[spot_id] = qty

        projected_spot_notl = 0.0
        all_spot_ids = sorted(set(state.get("spot_positions", {}).keys()) | set(target_spot_qtys.keys()))
        for spot_id in all_spot_ids:
            old_q = float(state.get("spot_positions", {}).get(spot_id, {}).get("qty") or 0.0)
            new_q = float(target_spot_qtys.get(spot_id, 0.0))
            px = float(spot_prices.get(spot_id) or state.get("spot_positions", {}).get(spot_id, {}).get("last_px") or 0.0)
            if px <= 0:
                continue
            s_meta = spot_meta_map.get(spot_id, {})
            lot_sz = float(s_meta.get("lotSz") or 0.000001)
            min_sz = float(s_meta.get("minSz") or 0.000001)

            delta_q = new_q - old_q
            turn_usd = abs(delta_q) * px
            is_full_exit = new_q <= 1e-15 and old_q > 0
            if not is_full_exit and turn_usd < SPOT_MIN_DELTA_USDT:
                projected_spot_notl += old_q * px
                continue

            order_qty = round_size_to_lot(abs(delta_q), lot_sz)
            if order_qty < min_sz or order_qty <= 0:
                projected_spot_notl += old_q * px
                continue

            if delta_q < 0:
                spot_sells.append(
                    {
                        "action": "SPOT_MA50_EXIT" if is_full_exit else "SPOT_WEIGHT_REDUCE",
                        "spot_id": spot_id,
                        "side": "sell",
                        "order_qty": order_qty,
                        "old_qty": old_q,
                        "target_qty": 0.0 if is_full_exit else max(0.0, old_q - order_qty),
                        "ref_price": px,
                        "notional_usdt": round(order_qty * px, 4),
                        "weight_pct": round(scaled_spot_w.get(spot_id, 0.0) * final_scale * 100.0, 2),
                    }
                )
                projected_spot_notl += (0.0 if is_full_exit else max(0.0, old_q - order_qty)) * px
            else:
                spot_buys.append(
                    {
                        "action": "SPOT_MA50_ENTRY" if old_q <= 1e-15 else "SPOT_WEIGHT_ADD",
                        "spot_id": spot_id,
                        "side": "buy",
                        "order_qty": order_qty,
                        "old_qty": old_q,
                        "target_qty": old_q + order_qty,
                        "ref_price": px,
                        "notional_usdt": round(order_qty * px, 4),
                        "weight_pct": round(scaled_spot_w.get(spot_id, 0.0) * final_scale * 100.0, 2),
                    }
                )
                projected_spot_notl += (old_q + order_qty) * px

    # 5. Evaluate & Open New Veteran (>=180d) Carry Entries using strictly post-Spot available idle cash
    post_carry_cap = calc_carry_cap(e2_eq, projected_spot_notl)
    cur_carry_notl = sum(projected_carry_notl.values())
    active_carry_keys = set(projected_carry_notl.keys())
    slots_left = max(0, CARRY_MAX_SLOTS - len(active_carry_keys))

    carry_candidates_diag: list[dict[str, Any]] = []
    qualified_entries: list[tuple[str, float]] = []

    # Scan OKX Top 40 coins with live Spot + SWAP listed >= 180 days
    for swap_id in snapshot.get("pool_top40", []):
        b = bundles.get(swap_id)
        if b is None:
            continue
        listed_days = b.days_listed(now_ms)
        has_both = (
            b.spot_symbol is not None
            and b.spot_price is not None
            and b.spot_price > 0
            and b.perp_price > 0
            and bool(b.spot_meta)
            and bool(b.swap_meta)
        )
        is_sq, _, _ = b.funding.is_1h_or_extreme_in_window(
            now_ms - WEEK_MS, now_ms, EXTREME_FUNDING_ABS
        )
        _, rate_last = b.funding.latest_rate_at_or_before(now_ms, max_age_ms=DAY_MS)
        fsum, fcnt = b.funding.sum_and_count_in_window(now_ms - WEEK_MS, now_ms)
        avg8h = fsum / 21.0

        eligible = (
            swap_id not in active_carry_keys
            and has_both
            and listed_days >= CARRY_MIN_LISTED_DAYS
            and not is_sq
            and rate_last is not None
            and rate_last >= 0.0
            and fcnt >= 15
            and avg8h >= CARRY_ENTRY_RATE_8H
        )
        carry_candidates_diag.append(
            {
                "swap_symbol": swap_id,
                "spot_symbol": b.spot_symbol,
                "listed_days": round(listed_days, 1),
                "latest_rate_8h": round(rate_last, 6) if rate_last is not None else None,
                "avg_7d_rate_8h": round(avg8h, 6),
                "funding_count_7d": fcnt,
                "is_extreme_7d": is_sq,
                "eligible": eligible,
                "held": swap_id in active_carry_keys,
            }
        )
        if eligible:
            qualified_entries.append((swap_id, avg8h))

    qualified_entries.sort(key=lambda x: (-x[1], x[0]))

    if slots_left > 0 and e2_eq > 0 and qualified_entries:
        slot_notl_cap = CARRY_BASE_SLOT_FRAC * e2_eq
        for swap_id, avg_r8 in qualified_entries:
            if slots_left <= 0:
                break
            avail = max(0.0, post_carry_cap - cur_carry_notl)
            notl = min(slot_notl_cap, avail)
            if notl < CARRY_MIN_NOTIONAL_USDT:
                break
            b = bundles[swap_id]
            assert b.spot_symbol is not None and b.spot_price is not None
            spot_qty, swap_sz, matched_notl = calc_carry_matched_sizes(
                notional_usdt=notl,
                spot_px=float(b.spot_price),
                perp_px=float(b.perp_price),
                spot_meta=b.spot_meta,
                swap_meta=b.swap_meta,
                min_notional_usdt=CARRY_MIN_NOTIONAL_USDT,
            )
            if spot_qty <= 0 or swap_sz <= 0:
                continue
            # Hard check: adding this carry slot must keep total util <= 100%
            if e2_eq > 0 and (projected_spot_notl + cur_carry_notl + matched_notl) / e2_eq > 1.0:
                continue

            carry_entries.append(
                {
                    "action": "CARRY_ENTRY",
                    "swap_id": swap_id,
                    "spot_id": b.spot_symbol,
                    "spot_qty": spot_qty,
                    "swap_sz": swap_sz,
                    "ct_val": float(b.swap_meta.get("ctVal") or 1.0),
                    "spot_px": float(b.spot_price),
                    "perp_px": float(b.perp_price),
                    "notional_usdt": round(matched_notl, 4),
                    "entry_avg_8h": round(avg_r8, 6),
                }
            )
            cur_carry_notl += matched_notl
            slots_left -= 1

    # Hard verify Engine 2 planned margin utilization <= 100%
    planned_util = assert_engine2_margin_utilization(e2_eq, projected_spot_notl, cur_carry_notl)

    return {
        "did_spot_check": did_spot_check,
        "today_str": today_str,
        "vt_scale": vt_scale,
        "ref_vol_28d": ref_vol,
        "base_1x_spot_w": base_1x_spot_w,
        "spot_meta": spot_meta,
        "allowed_carry_cap_usdt": round(post_carry_cap, 4),
        "projected_spot_notional_usdt": round(projected_spot_notl, 4),
        "projected_carry_notional_usdt": round(cur_carry_notl, 4),
        "planned_utilization_pct": round(planned_util * 100.0, 2),
        "carry_candidates_diag": carry_candidates_diag,
        # Strictly ordered execution queues:
        "carry_exits": carry_exits,
        "carry_scaledowns": carry_scaledowns,
        "spot_sells": spot_sells,
        "spot_buys": spot_buys,
        "carry_rebalances": carry_rebalances,
        "carry_entries": carry_entries,
    }
