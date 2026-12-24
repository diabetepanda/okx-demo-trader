"""Display accounting must correct return, cash flows, starting capital, and drawdown."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from bot.ledger import init_v2_ledger
from bot.main import _detect_external_cashflow
from bot.report import (
    align_equity_curve_for_display,
    compute_engine_max_drawdown_from_run_log,
    compute_twr_series,
    display_cash_flows_for_twr,
    display_engine_initials,
    drop_measurement_spike_points,
)


def test_drop_measurement_spike_points_removes_round_trip_jump():
    history = [
        {"ts": 1, "equity": 62000.0},
        {"ts": 2, "equity": 140000.0},
        {"ts": 3, "equity": 139500.0},
        {"ts": 4, "equity": 61900.0},
        {"ts": 5, "equity": 61800.0},
    ]
    kept = drop_measurement_spike_points(history)
    assert [pt["ts"] for pt in kept] == [1, 4, 5]


def test_display_twr_ignores_inferred_flows_and_neutralizes_persistent_rebase():
    history = [
        {"ts": 1_795_594_933_872, "equity": 5000.0},
        {"ts": 1_795_631_820_000, "equity": 63733.4379},
        {"ts": 1_798_013_909_481, "equity": 55170.0936},
        {"ts": 1_798_014_805_739, "equity": 68493.4329},
        {"ts": 1_798_094_001_079, "equity": 68518.987},
    ]
    cash_flows = [
        {"ts": 1_795_604_181_991, "amount_usdt": 58745.36608, "source": "okx_bills"},
        {"ts": 1_798_014_805_739, "amount_usdt": -3879.200801, "source": "inferred"},
    ]
    display_cfs = display_cash_flows_for_twr(history, cash_flows)
    sources = {c.get("source") for c in display_cfs}
    assert "inferred" not in sources
    assert any(c.get("source") == "okx_bills" for c in display_cfs)
    rebase = [c for c in display_cfs if c.get("source") == "display_rebase"]
    assert len(rebase) == 1
    assert rebase[0]["amount_usdt"] == pytest.approx(68493.4329 - 55170.0936)

    _, twr_pct, _ = compute_twr_series(5000.0, history, display_cfs)
    _, polluted_twr, _ = compute_twr_series(5000.0, history, cash_flows)
    assert twr_pct < 0
    assert polluted_twr > 0


def test_align_equity_curve_removes_rebase_jump_but_keeps_deposit():
    history = [
        {"ts": 1_795_594_933_872, "equity": 5000.0},
        {"ts": 1_795_631_820_000, "equity": 63733.4379},
        {"ts": 1_798_013_909_481, "equity": 55170.0936},
        {"ts": 1_798_014_805_739, "equity": 68493.4329},
        {"ts": 1_798_094_001_079, "equity": 68518.987},
    ]
    confirmed = [{"ts": 1_795_604_181_991, "amount_usdt": 58745.36608, "source": "okx_bills"}]
    display_cfs = display_cash_flows_for_twr(history, confirmed)
    series, _, _ = compute_twr_series(5000.0, history, display_cfs)
    aligned = align_equity_curve_for_display(series, confirmed)

    deposit_step = aligned[1]["display_equity"] - aligned[0]["display_equity"]
    assert deposit_step == pytest.approx(58733.4379)
    assert aligned[3]["display_equity"] - aligned[2]["display_equity"] == pytest.approx(0.0, abs=0.01)
    assert aligned[-1]["display_equity"] == pytest.approx(68518.987)
    assert aligned[2]["display_equity"] == pytest.approx(55170.0936 + (68493.4329 - 55170.0936))


def test_display_engine_initials_restore_cutover_budget():
    cash_flows = [
        {"amount_usdt": 58745.36608, "source": "okx_bills"},
        {"amount_usdt": 78305.167167, "source": "inferred"},
        {"amount_usdt": -78230.430826, "source": "inferred"},
        {"amount_usdt": 2300.830689, "source": "inferred"},
        {"amount_usdt": 74781.386801, "source": "inferred"},
        {"amount_usdt": -74695.437412, "source": "inferred"},
        {"amount_usdt": 3972.434201, "source": "inferred"},
        {"amount_usdt": -3879.200801, "source": "inferred"},
    ]
    e1, e2 = display_engine_initials(32484.498191, 32484.498191, cash_flows)
    assert e1 == pytest.approx(31207.1232815)
    assert e2 == pytest.approx(31207.1232815)


def test_engine_drawdown_skips_account_value_spikes():
    rows = [
        {"equity_usdt": 31200.0, "engine1_equity_usdt": 31200.0},
        {"equity_usdt": 140000.0, "engine1_equity_usdt": 70300.0},
        {"equity_usdt": 31000.0, "engine1_equity_usdt": 30000.0},
        {"equity_usdt": 30900.0, "engine1_equity_usdt": 29177.6},
    ]
    dd = compute_engine_max_drawdown_from_run_log(rows, "engine1_equity_usdt")
    assert dd == pytest.approx(round((31200.0 - 29177.6) / 31200.0 * 100.0, 2))


def test_unconfirmed_equity_jump_does_not_change_execution_budget():
    ledger = init_v2_ledger(60000.0)
    ledger["last_equity_snapshot"] = {
        "ts": 1000,
        "equity": 60000.0,
        "realized_pnl": 0.0,
        "unrealized_pnl": 0.0,
    }
    mock_client = MagicMock()
    mock_client.api_key = "k"
    mock_client.get_bills.return_value = []

    cf = _detect_external_cashflow(
        okx=mock_client,
        ledger=ledger,
        live_total_equity=80000.0,
        total_upl=0.0,
        dt_now=datetime(2026, 12, 23, 8, 33, tzinfo=timezone.utc),
        dry_run=False,
    )
    assert cf is None
    assert ledger["cash_flows"] == []
    assert ledger["engine1"]["initial_equity_usdt"] == pytest.approx(30000.0)
    assert ledger["engine2"]["initial_equity_usdt"] == pytest.approx(30000.0)
