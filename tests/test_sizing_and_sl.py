"""Tests for OKX ctVal/lotSz/minSz sizing, Carry matched legs, and Engine 1 SHORT -35% SL logic."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from bot.engine1_weekly_ls import create_initial_engine1_state
from bot.sizing import (
    calc_carry_matched_sizes,
    calc_short_stop_loss_price,
    format_price_str,
    format_size_str,
    notional_to_spot_qty,
    notional_to_swap_contracts,
)
from bot.v2_executor import execute_engine1_rebalance, place_or_verify_short_sl


def test_swap_contract_conversion_btc_and_pepe():
    # BTC-USDT-SWAP: ctVal=0.01 BTC, lotSz=0.01, minSz=0.01, price=50000 -> 1 contract = $500
    sz, notl = notional_to_swap_contracts(
        notional_usdt=2345.0,
        price=50000.0,
        ct_val=0.01,
        lot_sz=0.01,
        min_sz=0.01,
    )
    assert sz == pytest.approx(4.69)
    assert notl == pytest.approx(2345.0)

    # PEPE-USDT-SWAP: ctVal=10,000,000 PEPE, lotSz=0.1, minSz=0.1, price=0.00001 -> 1 contract = $100
    sz_p, notl_p = notional_to_swap_contracts(
        notional_usdt=155.0,
        price=0.00001,
        ct_val=10_000_000.0,
        lot_sz=0.1,
        min_sz=0.1,
    )
    assert sz_p == pytest.approx(1.5)
    assert notl_p == pytest.approx(150.0)

    # Below minSz must return (0.0, 0.0)
    sz_small, notl_small = notional_to_swap_contracts(
        notional_usdt=5.0,
        price=0.00001,
        ct_val=10_000_000.0,
        lot_sz=0.1,
        min_sz=0.1,
    )
    assert sz_small == 0.0
    assert notl_small == 0.0

    # Respects maxMktSz cap
    sz_cap, _ = notional_to_swap_contracts(
        notional_usdt=1_000_000.0,
        price=10.0,
        ct_val=1.0,
        lot_sz=1.0,
        min_sz=1.0,
        max_mkt_sz=250.0,
    )
    assert sz_cap == 250.0


def test_spot_qty_and_carry_matched_sizes():
    qty, notl = notional_to_spot_qty(
        notional_usdt=1000.0,
        price=50000.0,
        lot_sz=0.000001,
        min_sz=0.00002,
    )
    assert qty == pytest.approx(0.02)
    assert notl == pytest.approx(1000.0)

    spot_qty, swap_sz, matched_notl = calc_carry_matched_sizes(
        notional_usdt=5000.0,
        spot_px=50000.0,
        perp_px=50050.0,
        spot_meta={"lotSz": 0.000001, "minSz": 0.00002},
        swap_meta={"ctVal": 0.01, "lotSz": 0.01, "minSz": 0.01},
    )
    assert swap_sz == pytest.approx(9.99)
    assert spot_qty == pytest.approx(0.0999)
    assert abs(spot_qty - swap_sz * 0.01) < 1e-9
    assert matched_notl == pytest.approx(4995.0)


def test_short_stop_loss_35pct_trigger_and_formatting():
    # Entry 100.0 -> 135.0
    assert calc_short_stop_loss_price(100.0, tick_sz=0.01, stop_loss_pct=0.35) == pytest.approx(135.0)

    # Entry 1.2345 -> raw 1.666575 -> ceils to tick 0.001 => 1.667
    sl = calc_short_stop_loss_price(1.2345, tick_sz=0.001, stop_loss_pct=0.35)
    assert sl == pytest.approx(1.667)

    # Tiny coin (PEPE): never scientific notation
    tiny_sl = calc_short_stop_loss_price(0.00000812, tick_sz=0.00000001, stop_loss_pct=0.35)
    assert tiny_sl == pytest.approx(0.00001097)
    s = format_price_str(tiny_sl)
    assert "e" not in s.lower()
    assert s == "0.00001097"
    assert format_size_str(0.00002) == "0.00002"


def test_place_or_verify_short_sl_places_and_reuses_algo():
    mock_client = MagicMock()
    mock_client.place_algo_order.return_value = [{"algoId": "ALGO_999"}]

    pos = {
        "inst_id": "SOL-USDT-SWAP",
        "pos_side": "short",
        "sz": 10.0,
        "entry_price": 200.0,
        "algo_id": "",
    }

    # 1. No existing algo -> places conditional -35% SL at 270.0
    res = place_or_verify_short_sl(
        client=mock_client,
        pos=pos,
        tick_sz=0.01,
        pending_algos=[],
        dry_run=False,
        tag_suffix="123456",
    )
    assert res["status"] == "placed"
    assert pos["stop_loss"] == pytest.approx(270.0)
    assert pos["algo_id"] == "ALGO_999"
    assert pos["sl_verified"] is True

    body = mock_client.place_algo_order.call_args[0][0]
    assert body["instId"] == "SOL-USDT-SWAP"
    assert body["side"] == "buy"
    assert body["posSide"] == "short"
    assert body["ordType"] == "conditional"
    assert body["reduceOnly"] is True
    assert body["slTriggerPx"] == "270"
    assert body["slOrdPx"] == "-1"
    assert body["sz"] == "10"

    # 2. Next 4h patrol with matching pending algo -> verifies without placing duplicate
    mock_client.place_algo_order.reset_mock()
    res2 = place_or_verify_short_sl(
        client=mock_client,
        pos=pos,
        tick_sz=0.01,
        pending_algos=[
            {
                "instId": "SOL-USDT-SWAP",
                "posSide": "short",
                "sz": "10",
                "slTriggerPx": "270",
                "algoId": "ALGO_999",
            }
        ],
        dry_run=False,
        tag_suffix="222222",
    )
    assert res2["status"] == "verified"
    assert mock_client.place_algo_order.call_count == 0


def test_engine1_short_add_and_reduce_updates_weighted_avg_and_reattaches_35pct_sl():
    """After Engine 1 SHORT add or reduce:
      - ADD updates weighted-average entry_price, cancels stale SL algo, and re-places -35% SL with new sz & triggerPx
      - REDUCE preserves entry_price (no SL drift), realizes partial PnL, cancels stale SL algo, and re-places -35% SL with reduced sz
      - Micro-skip (delta < lotSz) sends zero orders and preserves existing SL algo
      - LONG positions never get a hard SL algo
    """
    now = datetime(2026, 12, 22, 4, 10, tzinfo=timezone.utc)
    ledger = {
        "position_mode_set": True,
        "processed_cl_ord_ids": [],
        "closed_trades": [],
        "engine1": create_initial_engine1_state(30000.0, "2026-12-21T04:10:00Z"),
    }
    ledger["engine1"]["positions"] = {
        "SOL-USDT-SWAP": {
            "inst_id": "SOL-USDT-SWAP",
            "pos_side": "short",
            "sz": 10.0,
            "ct_val": 1.0,
            "lot_sz": 1.0,
            "tick_sz": 0.01,
            "entry_price": 100.0,
            "entry_ts": 1000,
            "weight_leg": 0.125,
            "weight_gross": 0.0625,
            "stop_loss": 135.0,
            "algo_id": "OLD_ALGO_1",
            "sl_verified": True,
            "fee": 1.0,
        },
        "ETH-USDT-SWAP": {
            "inst_id": "ETH-USDT-SWAP",
            "pos_side": "short",
            "sz": 20.0,
            "ct_val": 1.0,
            "lot_sz": 1.0,
            "tick_sz": 0.01,
            "entry_price": 200.0,
            "entry_ts": 1000,
            "weight_leg": 0.125,
            "weight_gross": 0.0625,
            "stop_loss": 270.0,
            "algo_id": "KEEP_ALGO_ETH",
            "sl_verified": True,
            "fee": 2.0,
        },
        "BTC-USDT-SWAP": {
            "inst_id": "BTC-USDT-SWAP",
            "pos_side": "long",
            "sz": 10.0,
            "ct_val": 1.0,
            "lot_sz": 1.0,
            "tick_sz": 0.01,
            "entry_price": 500.0,
            "entry_ts": 1000,
            "weight_leg": 0.125,
            "weight_gross": 0.0625,
            "stop_loss": None,
            "algo_id": "",
            "sl_verified": False,
            "fee": 1.0,
        },
    }

    # --- Day 1: ADD 5 contracts to SOL short at 130.0 (weighted avg -> 110.0, SL -> 148.5),
    #            HOLD ETH short (delta=0), ADD 2 to BTC long at 520.0 (no SL!) ---
    mock_client = MagicMock()
    mock_client.place_order.side_effect = [
        [{"ordId": "ORD_BTC_ADD"}],
        [{"ordId": "ORD_SOL_ADD"}],
    ]
    mock_client.get_order.side_effect = [
        [{"state": "filled", "accFillSz": "2", "avgPx": "520.0", "fee": "-0.5", "fillTime": "2000"}],
        [{"state": "filled", "accFillSz": "5", "avgPx": "130.0", "fee": "-0.6", "fillTime": "2001"}],
    ]
    mock_client.get_pending_algos.return_value = [
        {"instId": "ETH-USDT-SWAP", "posSide": "short", "sz": "20", "slTriggerPx": "270", "algoId": "KEEP_ALGO_ETH"}
    ]
    mock_client.place_algo_order.return_value = [{"algoId": "NEW_ALGO_SOL_15"}]

    plan_add = {
        "should_rebalance": True,
        "rebalance_mode": "daily_smooth_1_7",
        "rebal_date": "2026-12-22",
        "week_key": "2026-W52",
        "week_leverage": 1.0,
        "ref_vol_28d": None,
        "long_weights": {},
        "short_weights": {},
        "selection_meta": {},
        "targets": {
            "BTC-USDT-SWAP": {
                "inst_id": "BTC-USDT-SWAP", "pos_side": "long", "sz": 12.0,
                "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "tick_sz": 0.01,
                "ref_price": 520.0, "weight_leg": 0.15, "weight_gross": 0.075, "stop_loss": None, "swap_meta": {},
            },
            "ETH-USDT-SWAP": {
                "inst_id": "ETH-USDT-SWAP", "pos_side": "short", "sz": 20.0,
                "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "tick_sz": 0.01,
                "ref_price": 200.0, "weight_leg": 0.125, "weight_gross": 0.0625, "stop_loss": 270.0, "swap_meta": {},
            },
            "SOL-USDT-SWAP": {
                "inst_id": "SOL-USDT-SWAP", "pos_side": "short", "sz": 15.0,
                "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "tick_sz": 0.01,
                "ref_price": 130.0, "weight_leg": 0.15, "weight_gross": 0.075, "stop_loss": 148.5, "swap_meta": {},
            },
        },
    }
    snap = {
        "latest_closed_bar_ts": 1000,
        "bundles": {},
        "swap_prices": {"BTC-USDT-SWAP": 520.0, "ETH-USDT-SWAP": 200.0, "SOL-USDT-SWAP": 130.0},
        "swap_meta": {},
    }
    errors: list[str] = []
    res_add = execute_engine1_rebalance(mock_client, ledger, plan_add, snap, now, dry_run=False, errors=errors)
    assert errors == []
    assert res_add["did_rebalance"] is True
    assert ledger["engine1"]["last_rebal_date"] == "2026-12-22"

    # Old SOL SL algo was cancelled; ETH SL algo was NOT cancelled and was verified cleanly
    cancel_calls = [c[0][0] for c in mock_client.cancel_algo_orders.call_args_list]
    assert any(any(x["algoId"] == "OLD_ALGO_1" for x in batch) for batch in cancel_calls)
    assert not any(any(x["algoId"] == "KEEP_ALGO_ETH" for x in batch) for batch in cancel_calls)

    # SOL short weighted average entry_price = (10*100 + 5*130)/15 = 110.0, SL = 110*1.35 = 148.5, sz = 15
    sol_pos = ledger["engine1"]["positions"]["SOL-USDT-SWAP"]
    assert sol_pos["sz"] == pytest.approx(15.0)
    assert sol_pos["entry_price"] == pytest.approx(110.0)
    assert sol_pos["stop_loss"] == pytest.approx(148.5)
    assert sol_pos["algo_id"] == "NEW_ALGO_SOL_15"
    assert sol_pos["sl_verified"] is True

    assert mock_client.place_algo_order.call_count == 1
    sl_body = mock_client.place_algo_order.call_args[0][0]
    assert sl_body["instId"] == "SOL-USDT-SWAP"
    assert sl_body["sz"] == "15"
    assert sl_body["slTriggerPx"] == "148.5"

    # BTC long has NO SL
    btc_pos = ledger["engine1"]["positions"]["BTC-USDT-SWAP"]
    assert btc_pos["stop_loss"] is None
    assert btc_pos["algo_id"] == ""

    # --- Day 2: REDUCE SOL short by 3 contracts (15 -> 12) at 90.0 ---
    mock_client.reset_mock()
    mock_client.place_order.side_effect = [[{"ordId": "ORD_SOL_REDUCE"}]]
    mock_client.get_order.side_effect = [
        [{"state": "filled", "accFillSz": "3", "avgPx": "90.0", "fee": "-0.3", "fillTime": "3000"}]
    ]
    mock_client.get_pending_algos.return_value = [
        {"instId": "ETH-USDT-SWAP", "posSide": "short", "sz": "20", "slTriggerPx": "270", "algoId": "KEEP_ALGO_ETH"}
    ]
    mock_client.place_algo_order.return_value = [{"algoId": "NEW_ALGO_SOL_12"}]

    plan_red = dict(plan_add)
    plan_red["rebal_date"] = "2026-12-23"
    plan_red["targets"] = {
        **plan_add["targets"],
        "SOL-USDT-SWAP": {
            "inst_id": "SOL-USDT-SWAP", "pos_side": "short", "sz": 12.0,
            "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "tick_sz": 0.01,
            "ref_price": 90.0, "weight_leg": 0.12, "weight_gross": 0.06, "stop_loss": 148.5, "swap_meta": {},
        },
    }
    now2 = datetime(2026, 12, 23, 4, 10, tzinfo=timezone.utc)
    execute_engine1_rebalance(mock_client, ledger, plan_red, snap, now2, dry_run=False, errors=errors)
    assert errors == []

    # Old 15-contract SL cancelled; new 12-contract SL placed at SAME entry_price 110.0 * 1.35 = 148.5 (no SL drift!)
    sol_pos2 = ledger["engine1"]["positions"]["SOL-USDT-SWAP"]
    assert sol_pos2["sz"] == pytest.approx(12.0)
    assert sol_pos2["entry_price"] == pytest.approx(110.0)
    assert sol_pos2["stop_loss"] == pytest.approx(148.5)
    assert sol_pos2["algo_id"] == "NEW_ALGO_SOL_12"
    sl_body2 = mock_client.place_algo_order.call_args[0][0]
    assert sl_body2["sz"] == "12"
    assert sl_body2["slTriggerPx"] == "148.5"
    # Partial realized PnL recorded: (110 - 90)*3 - pro-rata entry fee (1.6 * 3/15 = 0.32) - exit fee 0.3 = 59.38
    assert ledger["engine1"]["realized_pnl_usdt"] == pytest.approx(59.38, abs=0.01)
