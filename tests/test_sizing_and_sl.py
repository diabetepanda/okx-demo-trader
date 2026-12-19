"""Tests for OKX ctVal/lotSz/minSz sizing, Carry matched legs, and Engine 1 SHORT -35% SL logic."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bot.sizing import (
    calc_carry_matched_sizes,
    calc_short_stop_loss_price,
    format_price_str,
    format_size_str,
    notional_to_spot_qty,
    notional_to_swap_contracts,
)
from bot.v2_executor import place_or_verify_short_sl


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
