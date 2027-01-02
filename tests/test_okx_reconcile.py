"""Tests for read-only OKX snapshot fetching, item-by-item reconciliation, and OKX-primary reporting."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bot.config import AppConfig, ControlState
from bot.ledger import init_v2_ledger
from bot.okx_client import OKXClient
from bot.okx_snapshot import fetch_okx_snapshot, load_okx_snapshot, save_okx_snapshot
from bot.reconcile import (
    build_okx_fills_view,
    build_okx_positions_view,
    run_reconciliation,
)
from bot.report import generate_v2_site_data


def _sample_okx_snapshot() -> dict:
    return {
        "meta": {
            "fetched_at_ts": 1798863270000,
            "fetched_at_tpe": "2027-01-02 12:14:30 (台北時間)",
        },
        "account_balance": [
            {
                "totalEq": "68207.62",
                "uTime": "1798863270000",
                "details": [
                    {
                        "ccy": "USDT",
                        "eq": "36634.74",
                        "cashBal": "35156.20",
                        "availBal": "20354.83",
                        "availEq": "20354.83",
                        "frozenBal": "16279.91",
                        "eqUsd": "36588.95",
                        "upl": "1478.54",
                    },
                    {
                        "ccy": "OKB",
                        "eq": "100",
                        "cashBal": "100",
                        "availBal": "100",
                        "availEq": "100",
                        "frozenBal": "0",
                        "eqUsd": "8742.40",
                        "upl": "0",
                    },
                    {
                        "ccy": "ACT",
                        "eq": "1000",
                        "cashBal": "1000",
                        "availBal": "1000",
                        "availEq": "1000",
                        "frozenBal": "0",
                        "eqUsd": "7.00",
                        "upl": "0",
                    },
                ],
            }
        ],
        "positions": [
            {
                "instId": "BTC-USDT-SWAP",
                "posSide": "short",
                "posId": "p1",
                "pos": "2.0",
                "avgPx": "50000",
                "markPx": "49000",
                "last": "49000",
                "upl": "20.0",
                "uplRatio": "0.02",
                "notionalUsd": "980",
                "lever": "3",
                "mgnMode": "cross",
                "realizedPnl": "-1.5",
                "fee": "-0.5",
                "fundingFee": "-1.0",
                "cTime": "1798000000000",
                "uTime": "1798860000000",
            },
            {
                "instId": "QTUM-USDT-SWAP",
                "posSide": "long",
                "posId": "p2",
                "pos": "522",
                "avgPx": "0.58",
                "markPx": "0.527",
                "last": "0.529",
                "upl": "-27.67",
                "uplRatio": "-0.27",
                "notionalUsd": "274.75",
                "lever": "3",
                "mgnMode": "cross",
                "realizedPnl": "-4.0",
                "fee": "-0.2",
                "fundingFee": "-1.4",
                "cTime": "1797998639654",
                "uTime": "1798862400367",
            },
        ],
        "pending_orders": [],
        "pending_algos": [
            {
                "algoId": "a1",
                "instId": "BTC-USDT-SWAP",
                "posSide": "short",
                "slTriggerPx": "67500",
                "tpTriggerPx": "",
            }
        ],
        "positions_history": [],
        "orders_history": [
            {
                "ordId": "ord-close-1",
                "instId": "ANTHROPIC-USDT-SWAP-OFF20261202-2",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "accFillSz": "2.74",
                "avgPx": "96.76",
                "pnl": "4.3018",
                "fee": "-0.1325612",
                "feeCcy": "USDT",
                "fillTime": "1796038337548",
                "state": "filled",
            }
        ],
        "algo_history": [],
        "fills": [
            {
                "billId": "f1",
                "ordId": "ord-close-1",
                "tradeId": "tr-1",
                "clOrdId": "E1RBTC123",
                "instId": "ANTHROPIC-USDT-SWAP",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "fillPx": "96.76",
                "fillSz": "2.74",
                "fee": "-0.1325612",
                "feeCcy": "USDT",
                "fillPnl": "4.3018",
                "fillTime": "1796038337548",
            },
            {
                "billId": "f2",
                "ordId": "ord-spot-1",
                "tradeId": "tr-2",
                "clOrdId": "E2NSACT123",
                "instId": "ACT-USDT",
                "instType": "SPOT",
                "side": "buy",
                "posSide": "",
                "fillPx": "0.008",
                "fillSz": "1001",
                "fee": "-1",
                "feeCcy": "ACT",
                "fillPnl": "0",
                "fillTime": "1798000000000",
            },
        ],
        "bills": [
            {
                "billId": "b1",
                "ccy": "USDT",
                "type": "1",
                "subType": "11",
                "balChg": "35000.0",
                "bal": "35000.0",
                "pnl": "0",
                "fee": "0",
                "ts": "1795588818258",
            },
            {
                "billId": "b2",
                "ccy": "OKB",
                "type": "1",
                "subType": "11",
                "balChg": "100",
                "bal": "100",
                "pnl": "0",
                "fee": "0",
                "ts": "1795588818258",
            },
            {
                "billId": "b3",
                "ccy": "USDT",
                "type": "2",
                "subType": "5",
                "instId": "ANTHROPIC-USDT-SWAP",
                "balChg": "100.0",
                "bal": "35100.0",
                "pnl": "110.0",
                "fee": "-10.0",
                "ts": "1796038337548",
            },
            {
                "billId": "b4",
                "ccy": "USDT",
                "type": "8",
                "subType": "174",
                "instId": "BTC-USDT-SWAP",
                "balChg": "40.0",
                "bal": "35140.0",
                "pnl": "40.0",
                "fee": "0",
                "ts": "1796100000000",
            },
            {
                "billId": "b5",
                "ccy": "USDT",
                "type": "8",
                "subType": "173",
                "instId": "BTC-USDT-SWAP",
                "balChg": "-10.0",
                "bal": "35130.0",
                "pnl": "-10.0",
                "fee": "0",
                "ts": "1796200000000",
            },
            {
                "billId": "b6",
                "ccy": "USDT",
                "type": "9",
                "subType": "126",
                "instId": "BTC-USDT-SWAP",
                "ordId": "ord-t9-1",
                "tradeId": "tr-t9-1",
                "sz": "0.4",
                "px": "42000",
                "balChg": "26.20",
                "bal": "35156.20",
                "pnl": "26.20",
                "fee": "0",
                "ts": "1796475150517",
            },
        ],
        "instruments": {
            "BTC-USDT-SWAP": {"instId": "BTC-USDT-SWAP", "ctVal": "0.01", "markPx": "49000"},
            "QTUM-USDT-SWAP": {"instId": "QTUM-USDT-SWAP", "ctVal": "1", "markPx": "0.527"},
            "ACT-USDT": {"instId": "ACT-USDT", "lastPx": "0.007"},
            "OKB-USDT": {"instId": "OKB-USDT", "lastPx": "87.424"},
        },
    }


def test_reconcile_detects_orphan_position_untracked_spot_and_pnl_gaps():
    snap = _sample_okx_snapshot()
    ledger = init_v2_ledger(35000.0)
    ledger["baseline_spot_balances"] = {"OKB": 100.0, "ETH": 1.0}
    ledger["last_equity_snapshot"] = {"ts": 1798863200000, "equity": 68190.0, "unrealized_pnl": -89.2}
    ledger["engine1"]["positions"]["BTC-USDT-SWAP"] = {
        "pos_side": "short",
        "sz": 2.0,
        "entry_price": 50000.0,
        "ct_val": 0.01,
        "weight_gross": 0.05,
    }
    # ACT spot only tracks 500 while OKX holds 1000
    ledger["engine2"]["carry_positions"]["ACT-USDT-SWAP"] = {
        "spot_symbol": "ACT-USDT",
        "spot_qty": 500.0,
        "swap_sz": 0.0,
        "entry_perp_px": 0.008,
        "entry_avg_8h": 0.001,
    }
    # Ledger closed trades include delisted ANTHROPIC and type=9 BTC settlement
    ledger["closed_trades"] = [
        {
            "phase": "v1",
            "strategy": "S2",
            "inst_id": "ANTHROPIC-USDT-SWAP",
            "pos_side": "long",
            "sz": 2.74,
            "entry_price": 95.19,
            "exit_price": 96.76,
            "exit_ts": 1796038337548,
            "pnl_usdt": 4.0388,
            "fee": 0.26,
        },
        {
            "phase": "v1",
            "strategy": "L2",
            "inst_id": "BTC-USDT-SWAP",
            "pos_side": "short",
            "sz": 0.4,
            "entry_price": 42100.0,
            "exit_price": 42000.0,
            "exit_ts": 1796475150517,
            "pnl_usdt": 6.42,
            "fee": 0.0,
        },
    ]
    ledger["v1_archived_realized_pnl_usdt"] = 50.0

    rec = run_reconciliation(snap, ledger, now_utc=datetime(2027, 1, 2, 4, 15, tzinfo=timezone.utc))

    # OKX double-entry USDT bills identity must be exact 0.0
    okx = rec["okx_summary"]
    assert okx["usdt_bills_identity_diff"] == pytest.approx(0.0, abs=1e-6)
    # 110 (trade pnl) + 26.20 (type=9) - 10 (fee) + 30 (funding 40 - 10) = 156.20
    assert okx["swap_net_realized_pnl_usdt"] == pytest.approx(156.20)
    assert okx["swap_funding_net_usdt"] == pytest.approx(30.0)

    # Both ANTHROPIC (-OFF suffix) and BTC (type=9 bill) must pair!
    assert rec["trade_pairings_summary"]["matched_count"] == 2
    assert rec["trade_pairings_summary"]["unmatched_count"] == 0

    # Must detect QTUM orphan position, ACT untracked spot, UPL mismatch, funding missing, internal ledger mismatch
    items_text = " | ".join(f"{d['category']}:{d['item']}" for d in rec["discrepancies"])
    assert "QTUM-USDT-SWAP" in items_text
    assert "ACT 現貨餘額" in items_text
    assert "未實現損益" in items_text
    assert "累計資金費淨額" in items_text
    assert "帳本內部口徑矛盾" in items_text
    assert rec["status"] == "discrepancies_found"
    assert rec["inconsistency_count"] > 0


def test_positions_and_fills_views_never_fake_okx_missing_fields():
    snap = _sample_okx_snapshot()
    ledger = init_v2_ledger(35000.0)
    ledger["baseline_spot_balances"] = {"OKB": 100.0}
    ledger["engine1"]["positions"]["BTC-USDT-SWAP"] = {
        "pos_side": "short",
        "sz": 2.0,
        "entry_price": 50000.0,
        "ct_val": 0.01,
        "weight_gross": 0.05,
    }

    pv = build_okx_positions_view(snap, ledger)
    swaps = {p["inst_id"]: p for p in pv["swap_positions"]}
    assert swaps["BTC-USDT-SWAP"]["okx_sl_px"] == pytest.approx(67500.0)
    assert swaps["BTC-USDT-SWAP"]["has_discrepancy"] is False
    assert swaps["QTUM-USDT-SWAP"]["strategy"] == "帳本未追蹤（孤兒持倉）"
    assert swaps["QTUM-USDT-SWAP"]["has_discrepancy"] is True

    spots = {s["ccy"]: s for s in pv["spot_holdings"]}
    # Initial 100 OKB grant must have None cost/UPL (never fabricated!)
    assert spots["OKB"]["avg_cost_usdt"] is None
    assert spots["OKB"]["ref_unrealized_pnl_usdt"] is None
    # ACT bought at 0.008 -> 1000 net coins cost 8.008 USDT -> avg_cost ~ 0.008008
    assert spots["ACT"]["avg_cost_usdt"] == pytest.approx(8.008 / 1000.0, rel=1e-4)

    fills_view = build_okx_fills_view(snap)
    by_id = {f["tradeId"]: f for f in fills_view}
    assert by_id["tr-1"]["action"] == "平多"
    assert by_id["tr-1"]["fillPnl"] == pytest.approx(4.3018)
    # OKX SPOT fillPnl is not native -> must be None, not 0!
    assert by_id["tr-2"]["action"] == "現貨買進"
    assert by_id["tr-2"]["fillPnl"] is None


def test_fetch_okx_snapshot_merges_existing_archive_and_respects_incremental(tmp_path: Path):
    existing_dir = tmp_path / "snap"
    initial_snap = _sample_okx_snapshot()
    save_okx_snapshot(existing_dir, initial_snap)

    client = MagicMock(spec=OKXClient)
    client._secrets.return_value = ["SUPER_SECRET_KEY"]
    client.get_balance.return_value = initial_snap["account_balance"]
    client.get_account_config.return_value = [{"posMode": "long_short_mode"}]
    client.get_positions.return_value = initial_snap["positions"]
    client.get_pending_orders.return_value = []
    client.get_pending_algos.return_value = initial_snap["pending_algos"]
    client.get_positions_history.return_value = []
    client.get_orders_history.return_value = []
    client.get_algo_history.return_value = []
    client.get_fills.return_value = [
        {
            "billId": "f-new",
            "ordId": "ord-new",
            "tradeId": "tr-new",
            "instId": "BTC-USDT-SWAP",
            "instType": "SWAP",
            "side": "buy",
            "posSide": "long",
            "fillPx": "49500",
            "fillSz": "1",
            "fee": "-0.2",
            "feeCcy": "USDT",
            "fillPnl": "0",
            "fillTime": "1798863300000",
        }
    ]
    client.get_bills.return_value = []
    client.get_instruments.return_value = []
    client.get_mark_price.return_value = []
    client.get_tickers.return_value = []

    merged = fetch_okx_snapshot(client, existing_dir=existing_dir, incremental=True)
    # Must preserve existing fills AND include new fill
    bill_ids = {f["billId"] for f in merged["fills"]}
    assert {"f1", "f2", "f-new"}.issubset(bill_ids)
    # Must NOT have called archive endpoints in incremental mode
    client.get_bills_archive.assert_not_called()
    client.get_fills_history.assert_not_called()
    client.get_orders_history_archive.assert_not_called()
    # Must NEVER call any write/order endpoint
    client.place_order.assert_not_called()
    client.cancel_order.assert_not_called()
    client.close_position.assert_not_called()

    # Roundtrip save & load
    save_okx_snapshot(existing_dir, merged)
    reloaded = load_okx_snapshot(existing_dir)
    assert len(reloaded["fills"]) == 3


def test_generate_v2_site_data_uses_okx_primary_and_side_by_side_ledger_ref(tmp_path: Path):
    snap = _sample_okx_snapshot()
    ledger = init_v2_ledger(35000.0)
    ledger["v1_archived_realized_pnl_usdt"] = -1331.12
    ledger["engine1"]["realized_pnl_usdt"] = -500.0
    ledger["last_equity_snapshot"] = {"ts": 1798863200000, "equity": 68190.0, "unrealized_pnl": -89.2}

    now = datetime(2027, 1, 2, 4, 15, tzinfo=timezone.utc)
    rec = run_reconciliation(snap, ledger, now_utc=now)
    cfg = AppConfig(
        base_dir=tmp_path,
        trading_mode="demo",
        dry_run=True,
        api_key="SECRET_API_KEY_123",
        api_secret="SECRET_VAL_456",
        api_passphrase="SECRET_PASS_789",
        base_url="https://www.okx.com",
        settings={},
        control=ControlState(paused=False, close_all=False),
    )

    data_dir = tmp_path / "data"
    generate_v2_site_data(
        data_dir=data_dir,
        ledger=ledger,
        current_equity=68190.0,
        swap_prices={},
        spot_prices={},
        cfg=cfg,
        run_entry={"errors": ["err with SECRET_API_KEY_123"]},
        now=now,
        run_log_rows=[],
        okx_snapshot=snap,
        reconciliation=rec,
    )

    summary_text = (data_dir / "summary.json").read_text(encoding="utf-8")
    assert "SECRET_API_KEY_123" not in summary_text
    assert "SECRET_VAL_456" not in summary_text
    assert "SECRET_PASS_789" not in summary_text

    summary = json.loads(summary_text)
    assert summary["data_source"] == "okx_snapshot"
    # Primary account numbers MUST match OKX raw values, NOT ledger values!
    assert summary["total_equity_usdt"] == pytest.approx(68207.62)
    assert summary["avail_bal_usdt"] == pytest.approx(20354.83)
    assert summary["realized_pnl_usdt"] == pytest.approx(156.20)
    assert summary["unrealized_pnl_usdt"] == pytest.approx(1478.54)
    # Ledger values must remain side-by-side in ledger_reference
    assert summary["ledger_reference"]["realized_pnl_usdt"] == pytest.approx(-1831.12)
    assert summary["ledger_reference"]["total_equity_usdt"] == pytest.approx(68190.0)
    assert (data_dir / "okx_snapshot" / "positions_view.json").exists()
    assert (data_dir / "okx_snapshot" / "reconciliation.json").exists()


def test_reconcile_reports_consistent_when_all_fields_match():
    snap = {
        "meta": {"fetched_at_tpe": "2027-01-02 12:14:30 (台北時間)"},
        "account_balance": [
            {
                "totalEq": "10100.0",
                "uTime": "1798863270000",
                "details": [
                    {
                        "ccy": "USDT",
                        "eq": "10100.0",
                        "cashBal": "10090.0",
                        "availBal": "8000.0",
                        "availEq": "8000.0",
                        "frozenBal": "2090.0",
                        "eqUsd": "10100.0",
                        "upl": "10.0",
                    }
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
                "upl": "10.0",
                "uplRatio": "0.02",
                "notionalUsd": "510.0",
                "lever": "3",
                "mgnMode": "cross",
                "cTime": "1798800000000",
                "uTime": "1798860000000",
            }
        ],
        "pending_algos": [],
        "orders_history": [
            {
                "ordId": "ord-1",
                "instId": "ETH-USDT-SWAP",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "accFillSz": "1.0",
                "avgPx": "2100.0",
                "pnl": "95.0",
                "fee": "-5.0",
                "feeCcy": "USDT",
                "fillTime": "1798810000000",
                "state": "filled",
            }
        ],
        "fills": [
            {
                "billId": "f1",
                "ordId": "ord-1",
                "tradeId": "t1",
                "instId": "ETH-USDT-SWAP",
                "instType": "SWAP",
                "side": "sell",
                "posSide": "long",
                "fillPx": "2100.0",
                "fillSz": "1.0",
                "fee": "-5.0",
                "feeCcy": "USDT",
                "fillPnl": "95.0",
                "fillTime": "1798810000000",
            }
        ],
        "bills": [
            {
                "billId": "b1",
                "ccy": "USDT",
                "type": "1",
                "subType": "11",
                "balChg": "10000.0",
                "bal": "10000.0",
                "pnl": "0",
                "fee": "0",
                "ts": "1798800000000",
            },
            {
                "billId": "b2",
                "ccy": "USDT",
                "type": "2",
                "subType": "5",
                "instId": "ETH-USDT-SWAP",
                "balChg": "90.0",
                "bal": "10090.0",
                "pnl": "95.0",
                "fee": "-5.0",
                "ts": "1798810000000",
            },
        ],
        "instruments": {"BTC-USDT-SWAP": {"ctVal": "0.01"}},
    }
    ledger = init_v2_ledger(10000.0)
    ledger["last_equity_snapshot"] = {"ts": 1798863270000, "equity": 10100.0, "unrealized_pnl": 10.0}
    ledger["engine1"]["realized_pnl_usdt"] = 90.0
    ledger["engine1"]["positions"]["BTC-USDT-SWAP"] = {
        "pos_side": "long",
        "sz": 1.0,
        "entry_price": 50000.0,
        "ct_val": 0.01,
    }
    ledger["closed_trades"] = [
        {
            "phase": "v2",
            "engine": "engine1",
            "inst_id": "ETH-USDT-SWAP",
            "pos_side": "long",
            "sz": 1.0,
            "entry_price": 2005.0,
            "exit_price": 2100.0,
            "exit_ts": 1798810000000,
            "pnl_usdt": 90.0,
            "fee": 5.0,
            "ord_id": "ord-1",
        }
    ]

    rec = run_reconciliation(snap, ledger)
    assert rec["status"] == "consistent"
    assert rec["inconsistency_count"] == 0
    assert rec["status_label"] == "一致"
    assert rec["trade_pairings_summary"]["had_ord_id_in_ledger"] == 1

