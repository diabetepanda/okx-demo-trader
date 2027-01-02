"""引擎二套利與引擎一對帳：只記確認成交，不拿參考價當損益。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import bot.v2_executor as vx
from bot.okx_client import OKXAPIError

SWAP, SPOT = "BCH-USDT-SWAP", "BCH-USDT"
META_S = {SPOT: {"lotSz": 0.000001}}
META_P = {SWAP: {"lotSz": 0.01}}


def _ledger(spot=20.0, swap=600.0):
    return {
        "engine1": {"positions": {}, "realized_pnl_usdt": 0.0},
        "engine2": {
            "realized_pnl_usdt": 0.0,
            "carry_positions": {
                SWAP: {
                    "swap_symbol": SWAP, "spot_symbol": SPOT, "spot_qty": spot, "swap_sz": swap, "ct_val": 0.1,
                    "entry_spot_px": 180.0, "entry_perp_px": 181.0, "entry_ts": 1000, "entry_fee_usdt": 2.0,
                }
            },
        },
        "closed_trades": [],
    }


def _fill(sz, px, fee, ccy="USDT"):
    return {"filled_sz": sz, "net_base_qty": sz, "avg_px": px, "fee": fee, "fee_ccy": ccy, "fill_ts": 2000}


def _client(live_short):
    c = MagicMock()
    c.get_positions.return_value = (
        [{"instId": SWAP, "posSide": "short", "pos": str(live_short)}] if live_short else []
    )
    return c


def _patch(monkeypatch, swap, spot):
    def mk(res):
        def f(**_kw):
            if isinstance(res, Exception):
                raise res
            return res
        return f
    monkeypatch.setattr(vx, "_place_swap_market_order", mk(swap))
    monkeypatch.setattr(vx, "_place_spot_market_order", mk(spot))


def _close(client, ledger, avail=20.0):
    errors: list[str] = []
    item = {"swap_id": SWAP, "spot_id": SPOT, "reason": "T", "spot_px": 178.0, "perp_px": 246.0}
    res = vx._close_carry_on_okx(
        client, ledger, ledger["engine2"], item, {"BCH": {"avail": avail}}, META_S, 3000, False, errors, "1"
    )
    return res, errors


def _adjust(client, ledger, spot, swap):
    errors: list[str] = []
    item = {"swap_id": SWAP, "spot_id": SPOT, "reason": "T", "spot_px": 178.0, "perp_px": 246.0,
            "new_spot_qty": spot, "new_swap_sz": swap}
    vx._adjust_carry_on_okx(
        client, ledger, ledger["engine2"], item, {"BCH": {"avail": 1e9}}, META_S, META_P, False, errors, "1"
    )
    return errors


def test_close_rejected_perp_leg_books_no_perp_pnl(monkeypatch):
    _patch(monkeypatch, OKXAPIError("sCode=51169"), _fill(20.0, 178.0, 3.0))
    ledger = _ledger()
    _close(_client(0), ledger)
    rec = ledger["closed_trades"][0]
    assert rec["pnl_usdt"] == pytest.approx((178.0 - 180.0) * 20.0 - 3.0 - 2.0)
    assert rec["pnl_incomplete"] is True and "600" in rec["pnl_note"]
    assert rec["exit_perp_price"] is None
    assert ledger["engine2"]["realized_pnl_usdt"] == pytest.approx(rec["pnl_usdt"])


def test_close_normal_books_both_legs(monkeypatch):
    _patch(monkeypatch, _fill(200.0, 179.0, 1.5), _fill(20.0, 178.0, 3.0))
    ledger = _ledger(swap=200.0)
    _close(_client(0), ledger)
    assert len(ledger["closed_trades"]) == 2
    tot_pnl = sum(r["pnl_usdt"] for r in ledger["closed_trades"])
    assert tot_pnl == pytest.approx(-40.0 + 2.0 * 200.0 * 0.1 - 1.5 - 3.0 - 2.0)
    assert ledger["engine2"]["realized_pnl_usdt"] == pytest.approx(tot_pnl)
    assert all("pnl_incomplete" not in r for r in ledger["closed_trades"])


def test_close_keeps_position_when_perp_still_open_then_finishes(monkeypatch):
    ledger = _ledger(swap=200.0)
    _patch(monkeypatch, OKXAPIError("timeout"), _fill(20.0, 178.0, 3.0))
    _, errors = _close(_client(200), ledger)
    pos = ledger["engine2"]["carry_positions"][SWAP]
    assert pos["swap_sz"] == 200.0 and pos["spot_qty"] == 0.0
    # Partial close MUST immediately write the filled leg to closed_trades
    assert len(ledger["closed_trades"]) == 1 and any("未完全平倉" in e for e in errors)
    assert ledger["engine2"]["realized_pnl_usdt"] == pytest.approx(ledger["closed_trades"][0]["pnl_usdt"])
    _patch(monkeypatch, _fill(200.0, 179.0, 1.5), None)
    _close(_client(0), ledger, avail=0.0)
    assert len(ledger["closed_trades"]) == 2
    tot_pnl = sum(r["pnl_usdt"] for r in ledger["closed_trades"])
    assert tot_pnl == pytest.approx(-40.0 + 40.0 - 1.5 - 3.0 - 2.0)
    assert ledger["engine2"]["realized_pnl_usdt"] == pytest.approx(tot_pnl)


def test_adjust_rejected_resyncs_swap_size(monkeypatch):
    _patch(monkeypatch, OKXAPIError("sCode=51169"), _fill(5.0, 178.0, 1.0))
    ledger = _ledger()
    _adjust(_client(0), ledger, 15.0, 150.0)
    pos = ledger["engine2"]["carry_positions"][SWAP]
    assert pos["swap_sz"] == 0.0 and pos["unpriced_swap_sz"] == 600.0
    assert pos["spot_qty"] == pytest.approx(15.0)
    assert ledger["engine2"]["realized_pnl_usdt"] == pytest.approx(-2.0 * 5.0 - 1.0)


def test_adjust_failure_with_unverifiable_position_keeps_size(monkeypatch):
    _patch(monkeypatch, OKXAPIError("timeout"), None)
    client = MagicMock()
    client.get_positions.side_effect = OKXAPIError("down")
    ledger = _ledger()
    _adjust(client, ledger, 20.0, 200.0)
    assert ledger["engine2"]["carry_positions"][SWAP]["swap_sz"] == 600.0


def test_adjust_increase_updates_weighted_cost(monkeypatch):
    _patch(monkeypatch, _fill(200.0, 191.0, 1.0), _fill(20.0, 190.0, 0.02, "BCH"))
    ledger = _ledger(swap=200.0)
    _adjust(_client(400), ledger, 40.0, 400.0)
    pos = ledger["engine2"]["carry_positions"][SWAP]
    assert pos["entry_perp_px"] == pytest.approx(186.0) and pos["entry_spot_px"] == pytest.approx(185.0)
    assert pos["swap_sz"] == 400.0 and pos["spot_qty"] == pytest.approx(40.0)


def test_external_exit_uses_all_fills_not_last_piece():
    base = {"instId": "CHZ-USDT-SWAP", "side": "buy", "posSide": "short"}
    fills = [
        {**base, "ts": "3000", "fillPx": "0.01374", "fillSz": "47", "fee": "-0.003"},
        {**base, "ts": "2999", "fillPx": "0.009", "fillSz": "3917", "fee": "-0.17"},
        {**base, "ts": "2500", "fillPx": "0.001", "fillSz": "500", "fee": "-1", "clOrdId": "E1RCHZ1"},
    ]
    px, fee, ts, note = vx._resolve_external_exit(
        "CHZ-USDT-SWAP", "short", 3964.0, 1000, fills, [], {"E1RCHZ1"}, 0.00884, 9999
    )
    assert px == pytest.approx((47 * 0.01374 + 3917 * 0.009) / 3964)
    assert fee == pytest.approx(0.173) and ts == 3000 and note == ""


def test_external_exit_flags_partial_and_missing_fills():
    f = [{"instId": "X", "side": "buy", "posSide": "short", "ts": "3000", "fillPx": "2", "fillSz": "1"}]
    hist = [{"instId": "X", "posSide": "short", "uTime": "3000", "closeAvgPx": "1.5"}]
    assert vx._resolve_external_exit("X", "short", 10.0, 1, f, hist, set(), 9.0, 5)[0] == 1.5
    assert vx._resolve_external_exit("X", "short", 10.0, 1, f, [], set(), 9.0, 5)[3]
    px, _, _, note = vx._resolve_external_exit("X", "short", 10.0, 1, [], [], set(), 9.0, 5)
    assert px == 9.0 and "估計" in note


def test_carry_does_not_close_when_perp_price_is_dislocated():
    """永續價和現貨價差超過 10% 時，配對失敗不應把套利整筆平掉。"""
    from datetime import datetime, timezone

    from bot.engine2_spot_carry import build_engine2_action_plan, create_initial_engine2_state
    from bot.market_data import DAY_MS, FOUR_H_MS, SymbolMarketBundle
    from tests.test_v2_engines import _make_funding, _make_kline_series

    now = datetime(2026, 12, 22, 7, 33, tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    sig_ts = ((now_ms // FOUR_H_MS) - 1) * FOUR_H_MS
    e2 = create_initial_engine2_state(25000.0, "2026-12-19T04:10:00Z")
    e2["last_spot_daily_date"] = "2026-12-22"
    e2["carry_positions"][SWAP] = {
        "swap_symbol": SWAP,
        "spot_symbol": SPOT,
        "spot_qty": 24.08,
        "swap_sz": 240.8,
        "ct_val": 0.1,
        "entry_spot_px": 177.26,
        "entry_perp_px": 177.0,
        "last_spot_px": 176.6,
        "last_perp_px": 282.5,
        "entry_ts": now_ms - DAY_MS,
        "entry_avg_8h": 0.0002,
    }
    ks = _make_kline_series(SWAP, sig_ts, 50, 176.6, 0.0)
    bundle = SymbolMarketBundle(
        symbol=SWAP,
        base_ccy="BCH",
        quote_volume_24h=1e7,
        onboard_ts_ms=int(now_ms - 400 * DAY_MS),
        perp_klines=ks,
        perp_price=282.5,
        funding=_make_funding(now_ms - 1800 * 1000, rate=0.0002, interval_hours=8, n_points=25),
        swap_meta={"ctVal": 0.1, "lotSz": 0.01, "minSz": 0.01, "tickSz": 0.1, "lever": 3.0},
        spot_symbol=SPOT,
        spot_price=176.6,
        spot_onboard_ts_ms=int(now_ms - 400 * DAY_MS),
        spot_meta={"lotSz": 0.000001, "minSz": 0.000001, "tickSz": 0.1},
    )
    snap = {
        "now_ms": now_ms,
        "latest_closed_bar_ts": sig_ts,
        "pool_top40": [SWAP],
        "spot_top_candidates": [],
        "spot_prices": {SPOT: 176.6},
        "swap_prices": {SWAP: 282.5},
        "spot_meta": {SPOT: bundle.spot_meta},
        "swap_meta": {SWAP: bundle.swap_meta},
        "bundles": {SWAP: bundle},
    }
    plan = build_engine2_action_plan(e2, snap, now)
    closes = [x for x in plan["carry_scaledowns"] if x.get("reason") == "BELOW_MIN_SZ_CLOSE"]
    assert closes == []
    assert SWAP in e2["carry_positions"]
