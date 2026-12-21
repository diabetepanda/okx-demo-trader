"""Tests for V1 -> V2 smooth migration, continuous TWR preservation, and 4h SL reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bot.ledger import load_json
from bot.report import compute_twr_series
from bot.v2_executor import migrate_v1_to_v2, reconcile_v2_and_patrol_stops


def test_v1_to_v2_migration_closes_all_archives_and_preserves_continuous_twr(tmp_path: Path):
    """V1 -> V2 cutover must cancel old orders, close old positions, archive to archive/v1/,
    allocate 50%/50% of settled OKX equity, and NEVER reset or break the continuous TWR curve."""
    v1_ledger = {
        "version": 1,
        "initial_equity_usdt": 5000.0,
        "position_mode_set": True,
        "subaccounts": {"L1": {"allocation": 0.2, "initial_equity": 1000.0, "realized_pnl": -500.0}},
        "positions": [
            {"id": "L1_BTC_1", "strategy": "L1", "inst_id": "BTC-USDT-SWAP", "pos_side": "short", "sz": 2.0}
        ],
        "closed_trades": [
            {"strategy": "L1", "inst_id": "ETH-USDT-SWAP", "pos_side": "long", "pnl_usdt": -500.0}
        ],
        "cash_flows": [
            {"ts": 1500, "amount_usdt": 55000.0, "type": "deposit", "source": "okx_bills", "note": "deposit"}
        ],
        "equity_history": [
            {"ts": 1000, "equity": 5000.0},
            {"ts": 2000, "equity": 60000.0},  # 0% return after +55k deposit
            {"ts": 3000, "equity": 63000.0},  # +5.0% TWR
        ],
    }

    # Verify V1 TWR before migration
    _, v1_twr, _ = compute_twr_series(5000.0, v1_ledger["equity_history"], v1_ledger["cash_flows"])
    assert v1_twr == pytest.approx(5.0, abs=0.01)

    mock_client = MagicMock()
    mock_client.get_pending_orders.side_effect = lambda inst_type: (
        [{"instId": "BTC-USDT-SWAP", "ordId": "O1"}] if inst_type == "SWAP" else []
    )
    mock_client.get_pending_algos.side_effect = [
        [{"instId": "BTC-USDT-SWAP", "algoId": "A1"}],
        [], [], [],
    ]
    mock_client.get_positions.side_effect = [
        [{"instId": "BTC-USDT-SWAP", "posSide": "short", "mgnMode": "cross", "pos": "2", "avgPx": "50000", "upl": "100"}],
        [],  # flat on verification pass
    ]
    mock_client.get_balance.return_value = [
        {
            "details": [
                {"ccy": "USDT", "eq": "63000.0", "upl": "0.0"},
                {"ccy": "OKB", "eq": "10.0", "upl": "0.0"},  # pre-existing non-bot faucet coin
            ]
        }
    ]

    cutover_dt = datetime(2026, 12, 19, 8, 50, tzinfo=timezone.utc)
    report = migrate_v1_to_v2(
        client=mock_client,
        ledger=v1_ledger,
        archive_dir=tmp_path / "archive",
        now_utc=cutover_dt,
        dry_run=False,
    )

    # 1. Cancelled pending orders/algos and closed V1 position
    assert mock_client.cancel_order.call_count == 1
    assert mock_client.cancel_algo_orders.call_count == 1
    assert mock_client.close_position.call_count == 1
    assert report["settled_equity_usdt"] == pytest.approx(63000.0)
    assert report["v2_engine1_initial_usdt"] == pytest.approx(31500.0)
    assert report["v2_engine2_initial_usdt"] == pytest.approx(31500.0)

    # 2. V1 archive written cleanly
    arch_ledger = load_json(tmp_path / "archive" / "v1" / "v1_ledger_final.json")
    arch_snap = load_json(tmp_path / "archive" / "v1" / "v1_settlement_snapshot.json")
    assert arch_ledger["version"] == 1
    assert len(arch_ledger["equity_history"]) == 3
    assert arch_snap["settled_equity_usdt"] == pytest.approx(63000.0)

    # 3. Upgraded ledger has V2 flag, 50%/50% split, baseline non-USDT recorded, and unbroken TWR
    assert v1_ledger["strategy_version"] == "v2"
    assert v1_ledger["engine1"]["equity_usdt"] == pytest.approx(31500.0)
    assert v1_ledger["engine2"]["equity_usdt"] == pytest.approx(31500.0)
    assert v1_ledger["baseline_spot_balances"] == {"OKB": 10.0}
    assert v1_ledger["equity_history"][-1]["event"] == "v1_to_v2"

    # Simulate V2 making +10% after cutover (63,000 -> 69,300) => cumulative TWR = 1.05 * 1.10 - 1 = +15.5%
    v1_ledger["equity_history"].append(
        {"ts": int(cutover_dt.timestamp() * 1000) + 14400_000, "equity": 69300.0, "phase": "v2"}
    )
    series, twr_after, _ = compute_twr_series(
        v1_ledger["initial_equity_usdt"],
        v1_ledger["equity_history"],
        v1_ledger["cash_flows"],
    )
    assert twr_after == pytest.approx(15.5, abs=0.02)
    assert any(pt["event"] == "v1_to_v2" for pt in series)


def test_reconcile_detects_e1_short_stop_without_touching_e2_carry():
    """When E1 short triggers -35% SL while E2 Carry holds a short on the same symbol,
    reconciliation marks E1 short stopped (no mid-week re-entry) and leaves E2 Carry intact."""
    ledger = {
        "engine1": {
            "realized_pnl_usdt": 0.0,
            "positions": {
                "SOL-USDT-SWAP": {
                    "inst_id": "SOL-USDT-SWAP",
                    "pos_side": "short",
                    "sz": 10.0,
                    "ct_val": 1.0,
                    "entry_price": 100.0,
                    "entry_ts": 1000,
                    "stop_loss": 135.0,
                    "algo_id": "A_SL",
                    "fee": 0.5,
                }
            },
            "stop_events": [],
            "stopped_this_week": [],
        },
        "engine2": {
            "carry_positions": {
                "SOL-USDT-SWAP": {
                    "swap_symbol": "SOL-USDT-SWAP",
                    "spot_symbol": "SOL-USDT",
                    "spot_qty": 5.0,
                    "swap_sz": 5.0,
                    "ct_val": 1.0,
                }
            }
        },
        "closed_trades": [],
    }

    mock_client = MagicMock()
    # Only E2 Carry's 5 contracts remain open on OKX (E1's 10 contracts were stopped out!)
    mock_client.get_positions.return_value = [
        {"instId": "SOL-USDT-SWAP", "posSide": "short", "pos": "5"}
    ]
    mock_client.get_pending_algos.return_value = []
    mock_client.get_fills.return_value = [
        {"instId": "SOL-USDT-SWAP", "side": "buy", "ts": "2000", "fillPx": "135.5", "fee": "-0.6"}
    ]
    mock_client.get_positions_history.return_value = []

    snap = {"swap_meta": {"SOL-USDT-SWAP": {"tickSz": 0.01}}, "swap_prices": {"SOL-USDT-SWAP": 136.0}}
    errors: list[str] = []
    res = reconcile_v2_and_patrol_stops(
        client=mock_client,
        ledger=ledger,
        snapshot=snap,
        now_utc=datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc),
        dry_run=False,
        errors=errors,
    )
    assert res["reconciled_stopped"] == 1
    assert "SOL-USDT-SWAP" not in ledger["engine1"]["positions"]
    assert "SOL-USDT-SWAP" in ledger["engine1"]["stopped_today"]
    assert ledger["engine1"]["stopped_today_date"] == "2026-12-22"
    assert "SOL-USDT-SWAP" in ledger["engine1"]["stopped_this_week"]
    assert "SOL-USDT-SWAP" in ledger["engine2"]["carry_positions"]
    assert len(ledger["closed_trades"]) == 1
    assert ledger["closed_trades"][0]["pnl_usdt"] == pytest.approx(-356.1)


def test_external_cashflow_ignores_spot_trades_and_splits_transfer_50_50():
    from bot.ledger import init_v2_ledger
    from bot.main import _detect_external_cashflow

    ledger = init_v2_ledger(60000.0)
    ledger["last_equity_snapshot"] = {
        "ts": 1000,
        "equity": 60000.0,
        "realized_pnl": 0.0,
        "unrealized_pnl": 0.0,
    }
    mock_client = MagicMock()
    mock_client.api_key = "k"
    # Bill type "2" is a regular Spot trade (must NOT match okx_bills), type "1" is an actual transfer!
    mock_client.get_bills.return_value = [
        {"ts": "2000", "type": "2", "balChg": "-10000.0", "instId": "BTC-USDT"},
        {"ts": "3000", "type": "1", "balChg": "20000.0", "instId": ""},
    ]

    cf = _detect_external_cashflow(
        okx=mock_client,
        ledger=ledger,
        live_total_equity=80000.0,
        total_upl=0.0,
        dt_now=datetime(2026, 12, 20, 4, 10, tzinfo=timezone.utc),
        dry_run=False,
    )
    assert cf is not None
    assert cf["source"] == "okx_bills"
    assert cf["amount_usdt"] == pytest.approx(20000.0)
    # 50%/50% split: 30,000 + 10,000 = 40,000 each
    assert ledger["engine1"]["initial_equity_usdt"] == pytest.approx(40000.0)
    assert ledger["engine2"]["initial_equity_usdt"] == pytest.approx(40000.0)

