"""Tests for post-order OKX ledger sync, exact decimal sizing, partial-close recording, and full backfill."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

import bot.v2_executor as vx
from bot.ledger import init_v2_ledger
from bot.reconcile import backfill_ledger_from_okx_snapshot, run_reconciliation


def test_decimal_adjust_sz_prevents_float_floor_drift():
    """12559.4 - 1794.1 in float64 is 10765.299999999999; must stay 10765.3, never floor to 10765.2."""
    assert vx._decimal_adjust_sz(12559.4, -1794.1, 0.1) == pytest.approx(10765.3)
    assert vx._decimal_adjust_sz(109923.0, 8128.1, 0.1) == pytest.approx(118051.1)
    assert vx._decimal_adjust_sz(100.3, -0.1, 0.1) == pytest.approx(100.2)
    assert vx._decimal_adjust_sz(10.0, -10.0, 0.1) == 0.0


def test_post_order_ledger_sync_with_okx_fixes_drift_orphans_and_non_bot_eth():
    """下單後帳本和 OKX 同步：
    1. 1INCH 張數與均價以 OKX 為準自動校準；
    2. QTUM 多單出現在 OKX 但不在帳本 -> 標記為 orphan_positions；
    3. 帳本內已平倉於 OKX 的部位（SOL）-> 標記已平倉並以 OKX 成交補記 ordId/tradeId；
    4. baseline 1 ETH 被手動賣出（clOrdId 為空）-> 自 baseline 移除並標記「非機器人操作」；
    5. availBal 與合約 UPL 直接對齊 OKX。
    """
    now = datetime(2027, 1, 2, 5, 0, tzinfo=timezone.utc)
    ledger = init_v2_ledger(50000.0, now_utc=now)
    ledger["baseline_spot_balances"] = {"OKB": 100.0, "ETH": 1.0}
    ledger["engine1"]["positions"] = {
        "1INCH-USDT-SWAP": {
            "inst_id": "1INCH-USDT-SWAP",
            "pos_side": "long",
            "sz": 10765.2,  # drifted -0.1 vs OKX
            "ct_val": 1.0,
            "lot_sz": 0.1,
            "tick_sz": 0.0001,
            "entry_price": 0.0500,  # stale avgPx vs OKX
            "entry_ts": 1000,
        },
        "SOL-USDT-SWAP": {
            "inst_id": "SOL-USDT-SWAP",
            "pos_side": "short",
            "sz": 10.0,
            "ct_val": 1.0,
            "lot_sz": 0.1,
            "tick_sz": 0.01,
            "entry_price": 100.0,
            "entry_ts": 1000,
            "stop_loss": 135.0,
            "fee": 0.5,
        },
    }

    client = MagicMock()
    client.get_positions.return_value = [
        {
            "instId": "1INCH-USDT-SWAP",
            "posSide": "long",
            "pos": "10765.3",
            "avgPx": "0.05161055",
            "markPx": "0.048",
            "upl": "-38.87",
            "cTime": "1000",
            "posId": "pos-1inch",
        },
        {
            "instId": "QTUM-USDT-SWAP",
            "posSide": "long",
            "pos": "522",
            "avgPx": "0.58",
            "markPx": "0.527",
            "upl": "-27.67",
            "cTime": "2000",
            "posId": "pos-qtum",
        },
    ]
    client.get_balance.return_value = [
        {
            "totalEq": "68000.0",
            "details": [
                {
                    "ccy": "USDT",
                    "eq": "40000.0",
                    "cashBal": "39000.0",
                    "availBal": "20315.85",
                    "frozenBal": "18684.15",
                    "eqUsd": "40000.0",
                    "upl": "1000.0",
                },
                {"ccy": "OKB", "eq": "100", "cashBal": "100", "availBal": "100", "eqUsd": "8700.0", "upl": "0"},
                {"ccy": "ETH", "eq": "0.0000006", "cashBal": "0.0000006", "availBal": "0.0000006", "eqUsd": "0.001", "upl": "0"},
            ],
        }
    ]

    def _mock_fills(inst_type="SWAP", limit=100):
        if inst_type == "SWAP":
            return [
                {
                    "instId": "SOL-USDT-SWAP",
                    "side": "buy",
                    "posSide": "short",
                    "ordId": "ord-sol-sl",
                    "tradeId": "tr-sol-sl",
                    "fillPx": "135.0",
                    "fillSz": "10",
                    "fillPnl": "-350.0",
                    "fee": "-0.6",
                    "ts": "5000",
                }
            ]
        return [
            {
                "instId": "ETH-USDT",
                "side": "sell",
                "ordId": "4228518266240823297",
                "tradeId": "846790826",
                "clOrdId": "",
                "fillPx": "1582.47",
                "fillSz": "1",
                "fee": "-1.265976",
                "feeCcy": "USDT",
                "fillTime": "1798522105642",
            }
        ]

    client.get_fills.side_effect = _mock_fills
    client.get_positions_history.return_value = []

    snap = {
        "swap_prices": {"1INCH-USDT-SWAP": 0.048, "SOL-USDT-SWAP": 135.0},
        "spot_prices": {},
        "swap_meta": {"1INCH-USDT-SWAP": {"lotSz": 0.1, "tickSz": 0.0001}},
    }
    errors: list[str] = []
    res = vx.sync_ledger_with_okx(
        client=client,
        ledger=ledger,
        snapshot=snap,
        now_utc=now,
        dry_run=False,
        errors=errors,
    )

    # 1. 1INCH synced to OKX truth
    p_1inch = ledger["engine1"]["positions"]["1INCH-USDT-SWAP"]
    assert p_1inch["sz"] == pytest.approx(10765.3)
    assert p_1inch["entry_price"] == pytest.approx(0.05161055)

    # 2. SOL closed and backfilled with OKX ord_id, trade_id, and exact okx_pnl + fee
    assert "SOL-USDT-SWAP" not in ledger["engine1"]["positions"]
    assert len(ledger["closed_trades"]) == 1
    tr = ledger["closed_trades"][0]
    assert tr["ord_id"] == "ord-sol-sl"
    assert tr["trade_id"] == "tr-sol-sl"
    assert tr["pnl_usdt"] == pytest.approx(-350.6)
    assert ledger["engine1"]["realized_pnl_usdt"] == pytest.approx(-350.6)

    # 3. QTUM detected as orphan
    assert len(ledger["orphan_positions"]) == 1
    assert ledger["orphan_positions"][0]["inst_id"] == "QTUM-USDT-SWAP"
    assert ledger["orphan_positions"][0]["sz"] == pytest.approx(522.0)

    # 4. ETH removed from baseline and recorded as non-bot operation
    assert "ETH" not in ledger["baseline_spot_balances"]
    assert ledger["baseline_spot_balances"] == {"OKB": 100.0}
    assert len(ledger["non_bot_operations"]) == 1
    assert ledger["non_bot_operations"][0]["label"] == "非機器人操作"
    assert ledger["non_bot_operations"][0]["ord_id"] == "4228518266240823297"

    # 5. availBal & SWAP UPL synced
    assert ledger["accounting"]["avail_bal_usdt"] == pytest.approx(20315.85)
    assert ledger["accounting"]["swap_unrealized_pnl_usdt"] == pytest.approx(1000.0)
    assert res["synced_swap_count"] >= 1
    assert res["closed_missing_count"] == 1
    assert res["non_bot_detected"] == 1


def test_engine1_partial_reduce_writes_closed_trade_with_ord_and_trade_ids(monkeypatch):
    """Engine 1 daily 1/7 partial reduce MUST write to closed_trades with ord_id/trade_id and match realized_pnl."""
    now = datetime(2027, 1, 2, 4, 5, tzinfo=timezone.utc)
    ledger = init_v2_ledger(30000.0, now_utc=now)
    ledger["position_mode_set"] = True
    ledger["engine1"]["positions"]["1INCH-USDT-SWAP"] = {
        "inst_id": "1INCH-USDT-SWAP",
        "pos_side": "long",
        "sz": 12559.4,
        "ct_val": 1.0,
        "lot_sz": 0.1,
        "tick_sz": 0.0001,
        "entry_price": 0.05161055,
        "entry_ts": 1000,
        "weight_leg": 0.1,
        "weight_gross": 0.05,
        "fee": 0.3,
    }

    monkeypatch.setattr(
        vx,
        "_place_swap_market_order",
        lambda **_kw: {
            "ord_id": "ord-trim-1inch",
            "trade_id": "tr-trim-1inch",
            "trade_ids": ["tr-trim-1inch"],
            "state": "filled",
            "filled_sz": 1794.1,
            "avg_px": 0.0477,
            "fee": 0.042789,
            "fee_signed": -0.042789,
            "fee_ccy": "USDT",
            "okx_pnl": -7.0158,
            "fill_ts": 2000,
        },
    )
    monkeypatch.setattr(vx, "rebalance_unscaled_1x_reference", lambda **_kw: None)

    plan = {
        "should_rebalance": True,
        "rebal_date": "2027-01-02",
        "week_key": "2027-W01",
        "week_leverage": 1.0,
        "ref_vol_28d": None,
        "selection_meta": {},
        "long_weights": {"1INCH-USDT-SWAP": 1.0},
        "short_weights": {},
        "targets": {
            "1INCH-USDT-SWAP": {
                "pos_side": "long",
                "sz": 10765.3,
                "ct_val": 1.0,
                "lot_sz": 0.1,
                "min_sz": 0.1,
                "tick_sz": 0.0001,
                "ref_price": 0.0477,
                "weight_leg": 0.1,
                "weight_gross": 0.05,
                "stop_loss": None,
            }
        },
    }
    snap = {
        "swap_prices": {"1INCH-USDT-SWAP": 0.0477},
        "swap_meta": {"1INCH-USDT-SWAP": {"lotSz": 0.1, "tickSz": 0.0001}},
        "bundles": {},
        "latest_closed_bar_ts": 1000,
    }
    client = MagicMock()
    client.get_pending_algos.return_value = []
    errors: list[str] = []

    vx.execute_engine1_rebalance(client, ledger, plan, snap, now, dry_run=False, errors=errors)

    # Position remains open at EXACT 10765.3 (no 0.1 floor drift!)
    assert ledger["engine1"]["positions"]["1INCH-USDT-SWAP"]["sz"] == pytest.approx(10765.3)
    # Partial reduce was recorded in closed_trades with ord_id & trade_id!
    assert len(ledger["closed_trades"]) == 1
    ct = ledger["closed_trades"][0]
    assert ct["ord_id"] == "ord-trim-1inch"
    assert ct["trade_id"] == "tr-trim-1inch"
    assert ct["is_partial"] is True
    assert ct["pnl_usdt"] == pytest.approx(-7.0158 - 0.042789)
    assert ledger["engine1"]["realized_pnl_usdt"] == pytest.approx(ct["pnl_usdt"])


def test_spot_sell_retry_and_liquidate_unmanaged_positions(monkeypatch):
    """Shallow-book partial canceled spot sells retry until done, and orphan liquidation books ordId/tradeId."""
    now = datetime(2027, 1, 2, 5, 0, tzinfo=timezone.utc)
    ledger = init_v2_ledger(50000.0, now_utc=now)
    calls = {"spot": 0}

    def _mock_swap(**_kw):
        return {
            "ord_id": "ord-qtum-close",
            "trade_id": "tr-qtum-1",
            "trade_ids": ["tr-qtum-1"],
            "state": "filled",
            "filled_sz": 522.0,
            "avg_px": 0.53,
            "fee": 0.13833,
            "fee_signed": -0.13833,
            "fee_ccy": "USDT",
            "okx_pnl": -26.10,
            "fill_ts": 5000,
        }

    def _mock_spot(**kw):
        calls["spot"] += 1
        if calls["spot"] == 1:
            return {
                "ord_id": "ord-act-1",
                "trade_id": "tr-act-1",
                "trade_ids": ["tr-act-1"],
                "state": "canceled",  # partial IOC fill on demo book!
                "filled_sz": 150000.0,
                "net_base_qty": 150000.0,
                "avg_px": 0.0068,
                "fee": 1.02,
                "fee_signed": -1.02,
                "fee_ccy": "USDT",
                "okx_pnl": None,
                "fill_ts": 5100,
            }
        return {
            "ord_id": "ord-act-2",
            "trade_id": "tr-act-2",
            "trade_ids": ["tr-act-2"],
            "state": "filled",
            "filled_sz": float(kw["qty"]),
            "net_base_qty": float(kw["qty"]),
            "avg_px": 0.0067,
            "fee": 1.91,
            "fee_signed": -1.91,
            "fee_ccy": "USDT",
            "okx_pnl": None,
            "fill_ts": 5200,
        }

    monkeypatch.setattr(vx, "_place_swap_market_order", _mock_swap)
    monkeypatch.setattr(vx, "_place_spot_market_order", _mock_spot)
    monkeypatch.setattr(vx.time, "sleep", lambda _s: None)

    client = MagicMock()
    client.get_positions.return_value = []
    errors: list[str] = []

    report = vx.liquidate_unmanaged_positions(
        client=client,
        ledger=ledger,
        orphan_swaps=[
            {"inst_id": "QTUM-USDT-SWAP", "pos_side": "long", "sz": 522.0, "avg_px": 0.58, "mark_px": 0.53, "ct_val": 1.0}
        ],
        excess_spots=[
            {"inst_id": "ACT-USDT", "qty": 435777.0, "keep_qty": 729820.0, "ref_px": 0.0068, "avg_cost": 0.0075, "lot_sz": 0.001}
        ],
        now_utc=now,
        dry_run=False,
        errors=errors,
    )

    assert report["swap_liquidations"][0]["filled_sz"] == pytest.approx(522.0)
    assert report["swap_liquidations"][0]["ord_ids"] == ["ord-qtum-close"]
    assert report["spot_liquidations"][0]["filled_qty"] == pytest.approx(435777.0)
    assert report["spot_liquidations"][0]["ord_ids"] == ["ord-act-1", "ord-act-2"]
    assert len(ledger["closed_trades"]) == 3
    assert sum(t["pnl_usdt"] for t in ledger["closed_trades"]) == pytest.approx(
        ledger["engine1"]["realized_pnl_usdt"] + ledger["engine2"]["realized_pnl_usdt"]
    )


def test_backfill_ledger_from_okx_snapshot_reaches_zero_discrepancies():
    """Backfill reconciles open/close fees, funding, type=9 settlements, spot fills, ETH non-bot, and SWAP-only UPL to 0 discrepancies."""
    snap = {
        "meta": {"fetched_at_tpe": "2027-01-02 13:30:00 (台北時間)"},
        "account_balance": [
            {
                "totalEq": "68000.0",
                "uTime": "1798863270000",
                "details": [
                    {
                        "ccy": "USDT",
                        "eq": "40000.0",
                        "cashBal": "39000.0",
                        "availBal": "20000.0",
                        "availEq": "20000.0",
                        "frozenBal": "19000.0",
                        "eqUsd": "40000.0",
                        "upl": "1000.0",
                    },
                    {"ccy": "OKB", "eq": "100", "cashBal": "100", "availBal": "100", "eqUsd": "8700.0", "upl": "0"},
                    {"ccy": "ETH", "eq": "0.0000006", "cashBal": "0.0000006", "availBal": "0.0000006", "eqUsd": "0.001", "upl": "0"},
                ],
            }
        ],
        "positions": [
            {
                "instId": "BTC-USDT-SWAP",
                "posSide": "long",
                "pos": "1.0",
                "avgPx": "50000.0",
                "markPx": "51000.0",
                "last": "51000.0",
                "upl": "1000.0",
                "uplRatio": "0.05",
                "notionalUsd": "510.0",
                "lever": "3",
                "mgnMode": "cross",
                "cTime": "1798800000000",
                "uTime": "1798860000000",
            }
        ],
        "pending_algos": [],
        "orders_history": [
            # Opening SWAP order (fee -2.0)
            {
                "ordId": "ord-open-1",
                "clOrdId": "E1RETH1",
                "instId": "ETH-USDT-SWAP",
                "instType": "SWAP",
                "side": "buy",
                "posSide": "long",
                "accFillSz": "2.0",
                "avgPx": "2000.0",
                "pnl": "0",
                "fee": "-2.0",
                "feeCcy": "USDT",
                "fillTime": "1798801000000",
                "state": "filled",
            },
            # Partial reduce SWAP order
            {
                "ordId": "ord-trim-1",
                "clOrdId": "E1RETH2",
                "instId": "ETH-USDT-SWAP",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "accFillSz": "1.0",
                "avgPx": "2100.0",
                "pnl": "100.0",
                "fee": "-1.0",
                "feeCcy": "USDT",
                "fillTime": "1798805000000",
                "state": "filled",
            },
            # System settlement type=9 order
            {
                "ordId": "ord-t9-1",
                "clOrdId": "",
                "instId": "ETH-USDT-SWAP",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "accFillSz": "1.0",
                "avgPx": "2050.0",
                "pnl": "50.0",
                "fee": "0",
                "feeCcy": "USDT",
                "fillTime": "1798806000000",
                "state": "filled",
            },
            # Manual non-bot ETH grant sell
            {
                "ordId": "ord-eth-manual",
                "clOrdId": "",
                "instId": "ETH-USDT",
                "instType": "SPOT",
                "side": "sell",
                "posSide": "",
                "accFillSz": "1.0",
                "avgPx": "1582.47",
                "pnl": "0",
                "fee": "-1.265976",
                "feeCcy": "USDT",
                "fillTime": "1798522105642",
                "state": "filled",
            },
        ],
        "fills": [
            {
                "billId": "fl-1",
                "ordId": "ord-trim-1",
                "tradeId": "tr-trim-1",
                "clOrdId": "E1RETH2",
                "instId": "ETH-USDT-SWAP",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "fillPx": "2100.0",
                "fillSz": "1.0",
                "fee": "-1.0",
                "feeCcy": "USDT",
                "fillPnl": "100.0",
                "fillTime": "1798805000000",
            },
            {
                "billId": "fl-2",
                "ordId": "ord-t9-1",
                "tradeId": "tr-t9-1",
                "clOrdId": "",
                "instId": "ETH-USDT-SWAP",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "fillPx": "2050.0",
                "fillSz": "1.0",
                "fee": "0",
                "feeCcy": "USDT",
                "fillPnl": "50.0",
                "fillTime": "1798806000000",
            },
            {
                "billId": "fl-3",
                "ordId": "ord-eth-manual",
                "tradeId": "tr-eth-1",
                "clOrdId": "",
                "instId": "ETH-USDT",
                "instType": "SPOT",
                "side": "sell",
                "posSide": "",
                "fillPx": "1582.47",
                "fillSz": "1.0",
                "fee": "-1.265976",
                "feeCcy": "USDT",
                "fillPnl": "0",
                "fillTime": "1798522105642",
            },
        ],
        "bills": [
            {"billId": "b1", "ccy": "USDT", "type": "1", "subType": "11", "balChg": "37253.0", "pnl": "0", "fee": "0", "ts": "1798000000000"},
            {"billId": "b2", "ccy": "OKB", "type": "1", "subType": "11", "balChg": "100", "pnl": "0", "fee": "0", "ts": "1798000000000"},
            {"billId": "b3", "ccy": "ETH", "type": "1", "subType": "11", "balChg": "1", "pnl": "0", "fee": "0", "ts": "1798000000000"},
            {"billId": "b4", "ccy": "USDT", "type": "2", "subType": "3", "balChg": "-2.0", "pnl": "0", "fee": "-2.0", "ts": "1798801000000"},
            {"billId": "b5", "ccy": "USDT", "type": "2", "subType": "5", "balChg": "99.0", "pnl": "100.0", "fee": "-1.0", "ts": "1798805000000"},
            {"billId": "b6", "ccy": "USDT", "type": "9", "subType": "126", "ordId": "ord-t9-1", "tradeId": "tr-t9-1", "balChg": "50.0", "pnl": "50.0", "fee": "0", "ts": "1798806000000"},
            {"billId": "b7", "ccy": "USDT", "type": "8", "subType": "174", "balChg": "18.795976", "pnl": "18.795976", "fee": "0", "ts": "1798807000000"},
            {"billId": "b8", "ccy": "USDT", "type": "2", "subType": "2", "balChg": "1581.204024", "pnl": "0", "fee": "-1.265976", "ts": "1798522105642"},
        ],
        "instruments": {"BTC-USDT-SWAP": {"ctVal": "0.01"}, "OKB-USDT": {"lastPx": "87.0"}},
    }

    ledger = init_v2_ledger(37253.0)
    ledger["baseline_spot_balances"] = {"OKB": 100.0, "ETH": 1.0}
    ledger["engine1"]["positions"]["BTC-USDT-SWAP"] = {
        "inst_id": "BTC-USDT-SWAP",
        "pos_side": "long",
        "sz": 0.9,  # drifted before backfill
        "entry_price": 49000.0,
        "ct_val": 0.01,
    }

    backfill_ledger_from_okx_snapshot(snap, ledger, sync_open_positions=True)
    rec = run_reconciliation(snap, ledger)

    assert rec["inconsistency_count"] == 0, rec["discrepancies"]
    assert rec["status"] == "consistent"
    assert rec["display_status_label"] == "已與 OKX 對帳一致"
    assert "ETH" not in ledger["baseline_spot_balances"]
    assert any(op["ccy"] == "ETH" and op["label"] == "非機器人操作" for op in rec["non_bot_operations"])
    assert any("OKB" in u["item"] and u["status"] == "無法對帳" for u in rec["unreconcilable_items"])
    # Internal identity: sum(closed_trades) == v1 + e1 + e2
    assert rec["ledger_reference"]["summary_realized_pnl_usdt"] == pytest.approx(
        rec["ledger_reference"]["closed_trades_pnl_sum_usdt"]
    )
    # Exact match with OKX swap net realized PnL
    assert rec["ledger_reference"]["swap_net_realized_pnl_usdt"] == pytest.approx(
        rec["okx_summary"]["swap_net_realized_pnl_usdt"]
    )
