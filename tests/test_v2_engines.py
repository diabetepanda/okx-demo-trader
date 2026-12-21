"""Tests for V2 Engine 1 (Weekly L/S) and Engine 2 (Spot MA50 + Idle Cash Carry)."""

from __future__ import annotations

import math
from datetime import datetime, timezone

import pytest

from bot.engine1_weekly_ls import (
    DUST_CLOSE_WEIGHT_FRAC,
    SHORT_STOP_LOSS_PCT,
    SMOOTH_STEP_ALPHA,
    build_engine1_rebalance_plan,
    calc_capped_inv_vol_weights,
    compute_vol_target_leverage,
    create_initial_engine1_state,
    select_engine1_targets,
    should_rebalance_engine1,
)
from bot.engine2_spot_carry import (
    assert_engine2_margin_utilization,
    build_engine2_action_plan,
    calc_carry_cap,
    create_initial_engine2_state,
    should_run_daily_spot_check,
)
from bot.market_data import DAY_MS, FOUR_H_MS, FundingSeries, KlineSeries4h, SymbolMarketBundle


def _make_kline_series(sym: str, end_ts_ms: int, n_bars: int, start_px: float, drift_per_bar: float, amp: float = 0.005) -> KlineSeries4h:
    ts = [end_ts_ms - (n_bars - 1 - i) * FOUR_H_MS for i in range(n_bars)]
    closes = []
    px = start_px
    for i in range(n_bars):
        # Deterministic slight oscillation so realized vol > 0
        osc = amp if (i % 2 == 0) else -amp * 0.7
        px = max(0.01, px * (1.0 + drift_per_bar + osc))
        closes.append(px)
    return KlineSeries4h(sym, ts, closes, [c * 1.01 for c in closes], [c * 0.99 for c in closes], closes)


def _make_funding(end_ts_ms: int, rate: float = 0.0001, interval_hours: int = 8, n_points: int = 30) -> FundingSeries:
    step = interval_hours * 3600 * 1000
    times = [end_ts_ms - (n_points - 1 - i) * step for i in range(n_points)]
    rates = [rate for _ in range(n_points)]
    return FundingSeries(times, rates)


def test_engine1_selection_filters_weights_and_schedule():
    now = datetime(2026, 12, 21, 4, 10, tzinfo=timezone.utc)  # Monday 04:10 UTC
    now_ms = int(now.timestamp() * 1000)
    sig_ts = ((now_ms // FOUR_H_MS) - 1) * FOUR_H_MS

    bundles: dict[str, SymbolMarketBundle] = {}
    pool: list[str] = []

    # Create 22 coins: 0..19 normal (varying drifts), 20 has 1h funding (excluded), 21 has neg funding (excluded from short)
    for i in range(22):
        sym = f"C{i:02d}-USDT-SWAP"
        pool.append(sym)
        if i == 20:
            # 1h extreme squeeze coin -> excluded completely
            ks = _make_kline_series(sym, sig_ts, 380, 100.0, 0.005)
            fund = _make_funding(sig_ts, rate=0.001, interval_hours=1, n_points=50)
        elif i == 21:
            # Strong downtrend but past 24h 8h-equiv funding = -0.05% < -0.03% -> excluded from SHORT
            ks = _make_kline_series(sym, sig_ts, 380, 100.0, -0.004)
            fund = _make_funding(sig_ts, rate=-0.0005, interval_hours=8, n_points=30)
        else:
            drift = -0.0020 + i * 0.00022
            ks = _make_kline_series(sym, sig_ts, 380, 100.0, drift)
            fund = _make_funding(sig_ts, rate=0.0001, interval_hours=8, n_points=30)

        bundles[sym] = SymbolMarketBundle(
            symbol=sym,
            base_ccy=f"C{i:02d}",
            quote_volume_24h=1_000_000.0 * (25 - i),
            onboard_ts_ms=now_ms - 365 * DAY_MS,
            perp_klines=ks,
            perp_price=ks.c[-1],
            funding=fund,
            swap_meta={"ctVal": 1.0, "lotSz": 0.1, "minSz": 0.1, "tickSz": 0.01, "lever": 5.0},
        )

    long_w, short_w, meta = select_engine1_targets(sig_ts, pool, bundles, k_per_leg=8)
    assert len(long_w) == 8
    assert len(short_w) == 8
    assert "C20-USDT-SWAP" not in long_w and "C20-USDT-SWAP" not in short_w
    assert "C21-USDT-SWAP" not in short_w  # blocked by negative funding filter
    assert set(long_w.keys()).isdisjoint(set(short_w.keys()))
    assert sum(long_w.values()) == pytest.approx(1.0)
    assert sum(short_w.values()) == pytest.approx(1.0)
    # 15% gross cap = 30% leg cap
    assert all(w <= 0.300001 for w in long_w.values())
    assert all(w <= 0.300001 for w in short_w.values())

    # Plan checks: ONLY shorts get -35% SL; longs have stop_loss=None
    e1 = create_initial_engine1_state(30000.0, "2026-12-21T04:10:00Z")
    snap = {
        "now_ms": now_ms,
        "latest_closed_bar_ts": sig_ts,
        "pool_top40": pool,
        "bundles": bundles,
        "swap_prices": {s: b.perp_price for s, b in bundles.items()},
        "swap_meta": {s: b.swap_meta for s, b in bundles.items()},
    }
    plan = build_engine1_rebalance_plan(e1, snap, now, force_initial=True)
    assert plan["should_rebalance"] is True
    assert plan["rebalance_mode"] == "daily_smooth_1_7"
    assert plan["week_leverage"] == pytest.approx(1.0)  # < 28d warmup uses 1.0x
    # Fresh day-1 smooth entry builds ~1/7 of full target gross exposure (~30000 / 7 ≈ 4285.7)
    total_target_notl = sum(t["target_notional_usdt"] for t in plan["targets"].values())
    assert total_target_notl == pytest.approx(30000.0 * SMOOTH_STEP_ALPHA, rel=0.05)
    for tgt in plan["targets"].values():
        if tgt["pos_side"] == "long":
            assert tgt["stop_loss"] is None
        else:
            assert tgt["stop_loss"] == pytest.approx(
                math.ceil(tgt["ref_price"] * (1.0 + SHORT_STOP_LOSS_PCT) * 100) / 100,
                abs=0.02,
            )

    # Same UTC day after rebalance must NOT re-trigger
    e1["last_rebal_date"] = plan["rebal_date"]
    e1["last_rebal_week"] = plan["week_key"]
    later_mon = datetime(2026, 12, 21, 8, 10, tzinfo=timezone.utc)
    assert should_rebalance_engine1(e1, later_mon, force_initial=False) is False
    # Next day before 04:00 UTC must NOT trigger
    tue_early = datetime(2026, 12, 22, 3, 55, tzinfo=timezone.utc)
    assert should_rebalance_engine1(e1, tue_early, force_initial=False) is False
    # Next day (Tuesday!) >= 04:00 UTC MUST trigger daily_smooth_1_7 rebalance
    tue_noon_tpe = datetime(2026, 12, 22, 4, 10, tzinfo=timezone.utc)
    assert should_rebalance_engine1(e1, tue_noon_tpe, force_initial=False) is True

    # Backward compatibility with legacy V2 state having only last_rebal_utc (no last_rebal_date)
    legacy_e1 = {"last_rebal_utc": "2026-12-21T04:10:00Z"}
    assert should_rebalance_engine1(legacy_e1, later_mon, force_initial=False) is False
    assert should_rebalance_engine1(legacy_e1, tue_noon_tpe, force_initial=False) is True


def test_engine1_daily_smooth_1_7_gradual_dust_close_micro_skip_and_same_day_stop_block():
    """Verify daily_smooth_1_7:
      1. Gradual 1/7 move for new, continuing, and dropped-out positions
      2. Dropped-out residual < 0.5% of subaccount equity or < minSz closes completely
      3. Continuing symbol with |delta| < 1 lotSz skips micro-adjustment
      4. Short stopped out earlier today is NOT re-opened on the same UTC day
    """
    now = datetime(2026, 12, 22, 4, 10, tzinfo=timezone.utc)  # Tuesday 04:10 UTC
    now_ms = int(now.timestamp() * 1000)
    sig_ts = ((now_ms // FOUR_H_MS) - 1) * FOUR_H_MS

    bundles: dict[str, SymbolMarketBundle] = {}
    pool: list[str] = []
    # 16 clean coins: C08..C15 strongest (LONG top 8), C00..C07 weakest (SHORT bottom 8)
    for i in range(16):
        sym = f"C{i:02d}-USDT-SWAP"
        pool.append(sym)
        drift = -0.0020 + i * 0.00028
        ks = _make_kline_series(sym, sig_ts, 380, 100.0, drift)
        px = 100.0  # pin perp_price=100 for exact arithmetic checks
        meta = {"ctVal": 1.0, "lotSz": 0.1, "minSz": 0.1, "tickSz": 0.01, "lever": 5.0}
        if sym == "C15-USDT-SWAP":
            # Coarse lotSz=10 ($1,000/lot) to test skipping micro-adjustment < 1 lotSz
            meta = {"ctVal": 1.0, "lotSz": 10.0, "minSz": 10.0, "tickSz": 0.01, "lever": 5.0}
        bundles[sym] = SymbolMarketBundle(
            symbol=sym,
            base_ccy=f"C{i:02d}",
            quote_volume_24h=1_000_000.0 * (20 - i),
            onboard_ts_ms=now_ms - 365 * DAY_MS,
            perp_klines=ks,
            perp_price=px,
            funding=_make_funding(sig_ts, rate=0.0001, interval_hours=8, n_points=30),
            swap_meta=meta,
        )

    # Extra dropped-out symbols (not in pool -> ideal target = 0)
    for extra_sym, extra_meta in (
        ("DROP-MID-USDT-SWAP", {"ctVal": 1.0, "lotSz": 0.1, "minSz": 0.1, "tickSz": 0.01, "lever": 5.0}),
        ("DROP-DUST-USDT-SWAP", {"ctVal": 1.0, "lotSz": 0.1, "minSz": 0.1, "tickSz": 0.01, "lever": 5.0}),
        ("DROP-MINSZ-USDT-SWAP", {"ctVal": 1.0, "lotSz": 5.0, "minSz": 5.0, "tickSz": 0.01, "lever": 5.0}),
    ):
        ks = _make_kline_series(extra_sym, sig_ts, 380, 100.0, 0.0)
        bundles[extra_sym] = SymbolMarketBundle(
            symbol=extra_sym,
            base_ccy=extra_sym.split("-")[0],
            quote_volume_24h=100_000.0,
            onboard_ts_ms=now_ms - 365 * DAY_MS,
            perp_klines=ks,
            perp_price=100.0,
            funding=_make_funding(sig_ts, rate=0.0001, interval_hours=8, n_points=30),
            swap_meta=extra_meta,
        )

    e1 = create_initial_engine1_state(30000.0, "2026-12-21T04:10:00Z")
    e1["last_rebal_date"] = "2026-12-21"
    e1["stopped_today_date"] = "2026-12-22"
    e1["stopped_today"] = ["C00-USDT-SWAP"]  # Stopped out earlier today -> must NOT re-open short today!

    # Compute ideal weights to know exact ideal notional of C15 and C14
    long_w, short_w, _ = select_engine1_targets(sig_ts, pool, bundles, k_per_leg=8)
    assert "C15-USDT-SWAP" in long_w
    assert "C14-USDT-SWAP" in long_w
    assert "C00-USDT-SWAP" in short_w

    # Pre-populate positions:
    # - C15: already very close to ideal target (within < 1 lotSz = 10 contracts) -> MUST skip micro-adjust!
    c15_ideal_sz = (0.5 * long_w["C15-USDT-SWAP"] * 30000.0) / 100.0
    c15_cur_sz = round(c15_ideal_sz / 10.0) * 10.0  # nearest 10-lot multiple (delta/7 << 10)
    # - C14: holding half of ideal target -> MUST gradually ADD 1/7 of the gap
    c14_ideal_sz = (0.5 * long_w["C14-USDT-SWAP"] * 30000.0) / 100.0
    c14_cur_sz = round(c14_ideal_sz * 0.5, 1)

    e1["positions"] = {
        "C15-USDT-SWAP": {
            "inst_id": "C15-USDT-SWAP", "pos_side": "long", "sz": c15_cur_sz,
            "ct_val": 1.0, "lot_sz": 10.0, "tick_sz": 0.01, "entry_price": 95.0,
        },
        "C14-USDT-SWAP": {
            "inst_id": "C14-USDT-SWAP", "pos_side": "long", "sz": c14_cur_sz,
            "ct_val": 1.0, "lot_sz": 0.1, "tick_sz": 0.01, "entry_price": 95.0,
        },
        # Dropped out with 4% weight ($1,200 = 12 contracts) -> trims 1/7 -> ~10.2 contracts (NOT full close)
        "DROP-MID-USDT-SWAP": {
            "inst_id": "DROP-MID-USDT-SWAP", "pos_side": "long", "sz": 12.0,
            "ct_val": 1.0, "lot_sz": 0.1, "tick_sz": 0.01, "entry_price": 100.0,
        },
        # Dropped out with 0.52% weight ($156 = 1.56 contracts) -> 6/7 * 0.52% = 0.445% < 0.5% -> FULL CLOSE!
        "DROP-DUST-USDT-SWAP": {
            "inst_id": "DROP-DUST-USDT-SWAP", "pos_side": "short", "sz": 1.5,
            "ct_val": 1.0, "lot_sz": 0.1, "tick_sz": 0.01, "entry_price": 100.0,
        },
        # Dropped out with 5 contracts (minSz=5, $500 = 1.67% > 0.5%) -> 6/7 * 5 = 4.28 < minSz -> FULL CLOSE!
        "DROP-MINSZ-USDT-SWAP": {
            "inst_id": "DROP-MINSZ-USDT-SWAP", "pos_side": "long", "sz": 5.0,
            "ct_val": 1.0, "lot_sz": 5.0, "tick_sz": 0.01, "entry_price": 100.0,
        },
    }

    snap = {
        "now_ms": now_ms,
        "latest_closed_bar_ts": sig_ts,
        "pool_top40": pool,
        "bundles": bundles,
        "swap_prices": {s: b.perp_price for s, b in bundles.items()},
        "swap_meta": {s: b.swap_meta for s, b in bundles.items()},
    }

    plan = build_engine1_rebalance_plan(e1, snap, now, force_initial=False)
    assert plan["should_rebalance"] is True
    targets = plan["targets"]

    # 1. C15 delta < 1 lotSz (10) -> skipped micro-adjustment, keeps exact old_sz
    assert targets["C15-USDT-SWAP"]["planned_action"] == "HOLD_MICRO_SKIP"
    assert targets["C15-USDT-SWAP"]["sz"] == pytest.approx(c15_cur_sz)
    assert any(x["inst_id"] == "C15-USDT-SWAP" for x in plan["skipped_micro"])

    # 2. C14 moves gradually by 1/7 from c14_cur_sz toward c14_ideal_sz
    expected_c14 = c14_cur_sz + (c14_ideal_sz - c14_cur_sz) * SMOOTH_STEP_ALPHA
    assert targets["C14-USDT-SWAP"]["planned_action"] == "ADD"
    assert targets["C14-USDT-SWAP"]["sz"] == pytest.approx(expected_c14, abs=0.2)

    # 3. Newly entering symbol (e.g. C13) opens 1/7 of ideal target
    c13_ideal_sz = (0.5 * long_w["C13-USDT-SWAP"] * 30000.0) / 100.0
    assert targets["C13-USDT-SWAP"]["planned_action"] == "OPEN"
    assert targets["C13-USDT-SWAP"]["sz"] == pytest.approx(c13_ideal_sz * SMOOTH_STEP_ALPHA, abs=0.2)

    # 4. DROP-MID trims by 1/7 (12 -> ~10.2)
    assert "DROP-MID-USDT-SWAP" in targets
    assert targets["DROP-MID-USDT-SWAP"]["planned_action"] == "REDUCE"
    assert targets["DROP-MID-USDT-SWAP"]["sz"] == pytest.approx(12.0 * (6.0 / 7.0), abs=0.2)

    # 5. DROP-DUST (< 0.5% residual) and DROP-MINSZ (< minSz residual) omitted from targets -> FULL CLOSE!
    assert "DROP-DUST-USDT-SWAP" not in targets
    assert "DROP-MINSZ-USDT-SWAP" not in targets
    dust_ids = {d["inst_id"]: d["reason"] for d in plan["dust_closed"]}
    assert dust_ids["DROP-DUST-USDT-SWAP"] == "dust_below_0_5pct"
    assert dust_ids["DROP-MINSZ-USDT-SWAP"] == "residual_below_min_sz"

    # 6. C00 was stopped out earlier today -> MUST NOT be re-opened today!
    assert "C00-USDT-SWAP" not in targets
    assert "C00-USDT-SWAP" in plan["skipped_stopped_today"]


def test_engine1_vol_targeting_clamps_to_03_15():
    # Warmup (<28d) -> 1.0x
    lev_w, _ = compute_vol_target_leverage([{"date": f"2026-11-{d:02d}", "ret": 0.01} for d in range(1, 20)], "2026-12-01")
    assert lev_w == 1.0

    # High vol (4% daily -> ~76% ann) -> 0.20 / 0.76 -> clamped to 0.30x
    hi = [{"date": f"2026-11-{d:02d}", "ret": 0.04 if d % 2 else -0.04} for d in range(1, 31)]
    lev_hi, _ = compute_vol_target_leverage(hi, "2026-12-01")
    assert lev_hi == pytest.approx(0.30)

    # Low vol (0.2% daily -> ~3.8% ann) -> clamped to 1.50x
    lo = [{"date": f"2026-11-{d:02d}", "ret": 0.002 if d % 2 else -0.002} for d in range(1, 31)]
    lev_lo, _ = compute_vol_target_leverage(lo, "2026-12-01")
    assert lev_lo == pytest.approx(1.50)

    # Waterfill inv-vol cap check
    w = calc_capped_inv_vol_weights([{"sym": "A", "vol_28d": 0.01}, {"sym": "B", "vol_28d": 0.5}, {"sym": "C", "vol_28d": 0.5}, {"sym": "D", "vol_28d": 0.5}], cap_gross_frac=0.15)
    assert w["A"] == pytest.approx(0.30)
    assert sum(w.values()) == pytest.approx(1.0)


def test_engine2_spot_priority_carry_scaledown_and_margin_under_100():
    """When Spot MA50 needs cash, Engine 2 MUST scale down Carry FIRST and keep total utilization <= 100%."""
    now = datetime(2026, 12, 20, 4, 10, tzinfo=timezone.utc)  # 04:10 UTC (12:10 Taipei)
    now_ms = int(now.timestamp() * 1000)
    sig_ts = ((now_ms // FOUR_H_MS) - 1) * FOUR_H_MS

    # Formula sanity check
    assert calc_carry_cap(10000.0, 0.0) == pytest.approx(8000.0)
    assert calc_carry_cap(10000.0, 5000.0) == pytest.approx(4000.0)
    assert calc_carry_cap(10000.0, 9500.0) == pytest.approx(0.0)

    # Hard assertion rejects > 100% margin utilization
    with pytest.raises(AssertionError):
        assert_engine2_margin_utilization(10000.0, 6000.0, 4500.0)
    assert assert_engine2_margin_utilization(10000.0, 6000.0, 3000.0) == pytest.approx(0.90)

    # Setup Engine 2 with $10,000 equity, currently holding $7,500 in Carry (BTC) and $0 in Spot
    e2 = create_initial_engine2_state(10000.0, "2026-12-19T04:10:00Z")
    e2["carry_positions"]["BTC-USDT-SWAP"] = {
        "swap_symbol": "BTC-USDT-SWAP",
        "spot_symbol": "BTC-USDT",
        "spot_qty": 0.15,
        "swap_sz": 15.0,
        "ct_val": 0.01,
        "entry_spot_px": 50000.0,
        "entry_perp_px": 50000.0,
        "last_spot_px": 50000.0,
        "last_perp_px": 50000.0,
        "entry_ts": now_ms - DAY_MS,
        "entry_avg_8h": 0.0002,
    }

    # Build 5 strong uptrend coins (all above 50d MA -> desire ~100% Spot exposure = $10,000!)
    bundles = {}
    spot_cands = []
    spot_prices = {}
    swap_prices = {}
    spot_meta = {}
    swap_meta = {}

    for coin in ("BTC", "ETH", "SOL", "XRP", "DOGE"):
        swap_id = f"{coin}-USDT-SWAP"
        spot_id = f"{coin}-USDT"
        spot_cands.append(swap_id)
        ks_spot = _make_kline_series(spot_id, sig_ts, 360, 100.0 if coin != "BTC" else 40000.0, 0.001)
        ks_perp = _make_kline_series(swap_id, sig_ts, 360, 100.0 if coin != "BTC" else 40000.0, 0.001)
        px = 50000.0 if coin == "BTC" else ks_spot.c[-1]
        spot_prices[spot_id] = px
        swap_prices[swap_id] = px
        sm = {"lotSz": 0.00001, "minSz": 0.00001, "tickSz": 0.01, "listTime": now_ms - 400 * DAY_MS}
        pm = {"ctVal": 0.01 if coin == "BTC" else 1.0, "lotSz": 0.01 if coin == "BTC" else 1.0, "minSz": 0.01 if coin == "BTC" else 1.0, "tickSz": 0.01, "listTime": now_ms - 400 * DAY_MS, "lever": 5.0}
        spot_meta[spot_id] = sm
        swap_meta[swap_id] = pm
        bundles[swap_id] = SymbolMarketBundle(
            symbol=swap_id,
            base_ccy=coin,
            quote_volume_24h=1e8,
            onboard_ts_ms=now_ms - 400 * DAY_MS,
            perp_klines=ks_perp,
            perp_price=px,
            funding=_make_funding(sig_ts, rate=0.0002, interval_hours=8, n_points=30),
            swap_meta=pm,
            spot_symbol=spot_id,
            spot_klines=ks_spot,
            spot_price=px,
            spot_onboard_ts_ms=now_ms - 400 * DAY_MS,
            spot_meta=sm,
        )

    snap = {
        "now_ms": now_ms,
        "latest_closed_bar_ts": sig_ts,
        "pool_top40": spot_cands,
        "spot_top_candidates": spot_cands,
        "spot_prices": spot_prices,
        "swap_prices": swap_prices,
        "spot_meta": spot_meta,
        "swap_meta": swap_meta,
        "bundles": bundles,
    }

    assert should_run_daily_spot_check(e2, now) is True
    plan = build_engine2_action_plan(e2, snap, now)
    assert plan["did_spot_check"] is True
    # Carry MUST be scaled down / closed to free cash for Spot MA50!
    assert len(plan["carry_scaledowns"]) == 1
    assert len(plan["spot_buys"]) == 5
    # Margin utilization MUST be strictly <= 100%
    assert plan["planned_utilization_pct"] <= 100.0
    # No new carry entries when Spot uses full budget
    assert len(plan["carry_entries"]) == 0


def test_engine2_carry_entry_veteran_filter_and_cb_exit():
    """Carry enters ONLY >=180d coins with 7d avg 8h >= 0.015%, and triggers CB on negative/1h/extreme funding."""
    now = datetime(2026, 12, 20, 8, 10, tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    sig_ts = ((now_ms // FOUR_H_MS) - 1) * FOUR_H_MS

    e2 = create_initial_engine2_state(20000.0, "2026-12-19T04:10:00Z")
    e2["last_spot_daily_date"] = "2026-12-20"  # already ran daily spot check -> $0 spot, $20,000 idle cash
    # Existing carry position whose funding just turned negative -> must trigger CB_NEG_FUND exit
    e2["carry_positions"]["BAD-USDT-SWAP"] = {
        "swap_symbol": "BAD-USDT-SWAP",
        "spot_symbol": "BAD-USDT",
        "spot_qty": 10.0,
        "swap_sz": 10.0,
        "ct_val": 1.0,
        "entry_spot_px": 100.0,
        "entry_perp_px": 100.0,
        "last_spot_px": 100.0,
        "last_perp_px": 100.0,
        "entry_ts": now_ms - DAY_MS,
        "entry_avg_8h": 0.0002,
    }

    def _bundle(coin: str, listed_days: float, rate: float) -> SymbolMarketBundle:
        ks = _make_kline_series(f"{coin}-USDT-SWAP", sig_ts, 50, 100.0, 0.0)
        return SymbolMarketBundle(
            symbol=f"{coin}-USDT-SWAP",
            base_ccy=coin,
            quote_volume_24h=1e7,
            onboard_ts_ms=int(now_ms - listed_days * DAY_MS),
            perp_klines=ks,
            perp_price=100.0,
            funding=_make_funding(now_ms - 1800 * 1000, rate=rate, interval_hours=8, n_points=25),
            swap_meta={"ctVal": 1.0, "lotSz": 1.0, "minSz": 1.0, "tickSz": 0.01, "lever": 5.0},
            spot_symbol=f"{coin}-USDT",
            spot_price=100.0,
            spot_onboard_ts_ms=int(now_ms - listed_days * DAY_MS),
            spot_meta={"lotSz": 0.01, "minSz": 0.01, "tickSz": 0.01},
        )

    b_bad = _bundle("BAD", 300, -0.0002)      # negative funding in past 4h -> CB exit
    b_vet = _bundle("VET", 300, 0.00020)      # >=180d & 0.020% >= 0.015% -> ENTRY!
    b_new = _bundle("NEW", 60, 0.00030)       # <180d -> REJECTED!
    b_low = _bundle("LOW", 300, 0.00010)      # 0.010% < 0.015% -> REJECTED!

    bundles = {b.symbol: b for b in (b_bad, b_vet, b_new, b_low)}
    snap = {
        "now_ms": now_ms,
        "latest_closed_bar_ts": sig_ts,
        "pool_top40": list(bundles.keys()),
        "spot_top_candidates": [],
        "spot_prices": {b.spot_symbol: 100.0 for b in bundles.values()},
        "swap_prices": {b.symbol: 100.0 for b in bundles.values()},
        "spot_meta": {b.spot_symbol: b.spot_meta for b in bundles.values()},
        "swap_meta": {b.symbol: b.swap_meta for b in bundles.values()},
        "bundles": bundles,
    }

    plan = build_engine2_action_plan(e2, snap, now)
    assert len(plan["carry_exits"]) == 1
    assert plan["carry_exits"][0]["swap_id"] == "BAD-USDT-SWAP"
    assert plan["carry_exits"][0]["is_cb"] is True
    assert plan["carry_exits"][0]["reason"] == "CB_NEG_FUND"

    assert len(plan["carry_entries"]) == 1
    assert plan["carry_entries"][0]["swap_id"] == "VET-USDT-SWAP"
    # Base slot cap = 16% of $20,000 = $3,200
    assert plan["carry_entries"][0]["notional_usdt"] == pytest.approx(3200.0)
    assert plan["planned_utilization_pct"] <= 100.0


def test_engine2_carry_delta_drift_trims_larger_leg_down():
    """When Spot partially filled ($436) vs Perp ($4,993), delta rebalance trims Perp DOWN to match Spot."""
    now = datetime(2026, 12, 20, 8, 10, tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    sig_ts = ((now_ms // FOUR_H_MS) - 1) * FOUR_H_MS

    e2 = create_initial_engine2_state(30000.0, "2026-12-19T04:10:00Z")
    e2["last_spot_daily_date"] = "2026-12-20"
    e2["carry_positions"]["ACT-USDT-SWAP"] = {
        "swap_symbol": "ACT-USDT-SWAP",
        "spot_symbol": "ACT-USDT",
        "spot_qty": 54800.0,   # ~$438
        "swap_sz": 62732.0,    # 627,320 ACT ~$5,018
        "ct_val": 10.0,
        "entry_spot_px": 0.008,
        "entry_perp_px": 0.008,
        "last_spot_px": 0.008,
        "last_perp_px": 0.008,
        "entry_ts": now_ms - 3600 * 1000,
        "entry_avg_8h": 0.003,
    }
    ks = _make_kline_series("ACT-USDT-SWAP", sig_ts, 50, 0.008, 0.0)
    b = SymbolMarketBundle(
        symbol="ACT-USDT-SWAP",
        base_ccy="ACT",
        quote_volume_24h=1e7,
        onboard_ts_ms=now_ms - 300 * DAY_MS,
        perp_klines=ks,
        perp_price=0.008,
        funding=_make_funding(now_ms - 1800 * 1000, rate=0.002, interval_hours=8, n_points=25),
        swap_meta={"ctVal": 10.0, "lotSz": 1.0, "minSz": 1.0, "tickSz": 0.00001, "lever": 5.0},
        spot_symbol="ACT-USDT",
        spot_price=0.008,
        spot_onboard_ts_ms=now_ms - 300 * DAY_MS,
        spot_meta={"lotSz": 0.001, "minSz": 500.0, "tickSz": 0.00001},
    )
    snap = {
        "now_ms": now_ms,
        "latest_closed_bar_ts": sig_ts,
        "pool_top40": ["ACT-USDT-SWAP"],
        "spot_top_candidates": [],
        "spot_prices": {"ACT-USDT": 0.008},
        "swap_prices": {"ACT-USDT-SWAP": 0.008},
        "spot_meta": {"ACT-USDT": b.spot_meta},
        "swap_meta": {"ACT-USDT-SWAP": b.swap_meta},
        "bundles": {"ACT-USDT-SWAP": b},
    }
    plan = build_engine2_action_plan(e2, snap, now)
    adj_all = plan["carry_scaledowns"] + plan["carry_rebalances"]
    assert len(adj_all) == 1
    assert adj_all[0]["reason"] == "REBAL_DELTA"
    assert adj_all[0]["new_swap_sz"] == pytest.approx(5480.0)

