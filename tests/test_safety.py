"""Tests for OKX Demo Trading hard-lock security guardrails."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bot import safety
from bot.config import AppConfig, ControlState
from bot.main import run_cycle
from bot.okx_client import OKXClient, RateLimiter
from bot.safety import SafetyError, assert_demo_trading_mode, configure_logging, enforce_demo_mode


def test_enforce_demo_mode_rejects_non_demo():
    with pytest.raises(SystemExit) as exc:
        enforce_demo_mode({"TRADING_MODE": "live"})
    assert exc.value.code == 1

    with pytest.raises(SystemExit) as exc2:
        enforce_demo_mode({})
    assert exc2.value.code == 1

    enforce_demo_mode({"TRADING_MODE": "demo"})


def test_client_hard_locked_to_simulated_trading():
    with pytest.raises(SafetyError):
        OKXClient(simulated_trading=False)

    with pytest.raises(SafetyError):
        assert_demo_trading_mode(headers={"x-simulated-trading": "0"}, simulated_trading=True)

    with pytest.raises(SafetyError):
        assert_demo_trading_mode(headers={}, simulated_trading=True)

    with pytest.raises(SafetyError):
        assert_demo_trading_mode(trading_mode="live", simulated_trading=True)


def test_all_trade_methods_assert_simulated_header(monkeypatch):
    """Every order, amend, cancel, and close method must assert x-simulated-trading: 1 before sending."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"code": "0", "data": [{"ordId": "1", "algoId": "2"}]}
    mock_session = MagicMock()
    mock_session.request.return_value = mock_resp

    client = OKXClient(
        api_key="k",
        api_secret="s",
        api_passphrase="p",
        dry_run=False,
        simulated_trading=True,
        session=mock_session,
        rate_limiter=RateLimiter(max_per_sec=1000),
    )

    # Normal calls all include x-simulated-trading: 1
    client.place_order({"instId": "BTC-USDT-SWAP", "side": "buy", "sz": "1"})
    client.place_algo_order({"instId": "BTC-USDT-SWAP", "side": "buy", "sz": "1"})
    client.amend_algo_order({"instId": "BTC-USDT-SWAP", "algoId": "2"})
    client.cancel_order("BTC-USDT-SWAP", ord_id="1")
    client.cancel_orders([{"instId": "BTC-USDT-SWAP", "ordId": "1"}])
    client.cancel_algo_orders([{"instId": "BTC-USDT-SWAP", "algoId": "2"}])
    client.close_position("BTC-USDT-SWAP", pos_side="long")
    client.set_leverage("BTC-USDT-SWAP", 3)
    client.set_position_mode("long_short_mode")

    assert mock_session.request.call_count == 9
    for call in mock_session.request.call_args_list:
        assert call.kwargs["headers"].get("x-simulated-trading") == "1"

    # If client simulated_trading flag is tampered, EVERY trade method must refuse BEFORE sending HTTP
    client.simulated_trading = False
    before_count = mock_session.request.call_count
    for fn in (
        lambda: client.place_order({"instId": "BTC-USDT-SWAP"}),
        lambda: client.place_algo_order({"instId": "BTC-USDT-SWAP"}),
        lambda: client.amend_algo_order({"instId": "BTC-USDT-SWAP"}),
        lambda: client.cancel_order("BTC-USDT-SWAP", ord_id="1"),
        lambda: client.cancel_orders([{"instId": "BTC-USDT-SWAP", "ordId": "1"}]),
        lambda: client.cancel_algo_orders([{"instId": "BTC-USDT-SWAP", "algoId": "2"}]),
        lambda: client.close_position("BTC-USDT-SWAP"),
        lambda: client.set_leverage("BTC-USDT-SWAP", 3),
        lambda: client.set_position_mode("long_short_mode"),
    ):
        with pytest.raises(SafetyError):
            fn()
    assert mock_session.request.call_count == before_count

    # If global constant is tampered, assert_demo_trading_mode also fails immediately
    client.simulated_trading = True
    monkeypatch.setitem(safety.SIMULATED_TRADING_HEADERS, "x-simulated-trading", "0")
    with pytest.raises(SafetyError):
        client.place_order({"instId": "BTC-USDT-SWAP"})
    assert mock_session.request.call_count == before_count


def test_secret_masking_in_logs(caplog, monkeypatch):
    fake_key = "FAKE_KEY_998877"
    fake_sec = "FAKE_SECRET_112233"
    fake_pass = "FAKE_PASS_445566"

    monkeypatch.setenv("OKX_API_KEY", fake_key)
    monkeypatch.setenv("OKX_API_SECRET", fake_sec)
    monkeypatch.setenv("OKX_API_PASSPHRASE", fake_pass)

    configure_logging(level=logging.INFO)
    test_logger = logging.getLogger("test_secret_mask_v2")

    with caplog.at_level(logging.INFO):
        test_logger.info("Connecting with key=%s secret=%s pass=%s", fake_key, fake_sec, fake_pass)
        test_logger.error(f"Error header {fake_key} / {fake_sec} / {fake_pass}")

    combined = "\n".join(r.getMessage() for r in caplog.records)
    assert fake_key not in combined
    assert fake_sec not in combined
    assert fake_pass not in combined
    assert "***" in combined


def test_blacklisted_asset_path_and_non_whitelisted_url():
    mock_session = MagicMock()
    client = OKXClient(
        api_key="k",
        api_secret="s",
        api_passphrase="p",
        dry_run=False,
        session=mock_session,
        rate_limiter=RateLimiter(max_per_sec=1000),
    )
    with pytest.raises(SafetyError):
        client._request("POST", "/api/v5/asset/withdrawal", body={"ccy": "USDT"}, private=True)
    with pytest.raises(SafetyError):
        client._request("GET", "/api/v5/finance/savings/balance", private=True)
    assert mock_session.request.call_count == 0

    evil = OKXClient(
        base_url="https://evil.example.com",
        session=mock_session,
        rate_limiter=RateLimiter(max_per_sec=1000),
    )
    with pytest.raises(SafetyError):
        evil.get_tickers("SWAP")
    assert mock_session.request.call_count == 0


def test_dry_run_sends_zero_post_orders(tmp_path: Path):
    mock_session = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"code": "0", "data": []}
    mock_session.request.return_value = mock_resp

    client = OKXClient(
        dry_run=True,
        session=mock_session,
        rate_limiter=RateLimiter(max_per_sec=1000),
    )
    cfg = AppConfig(
        base_dir=tmp_path,
        api_key="",
        api_secret="",
        api_passphrase="",
        trading_mode="demo",
        dry_run=True,
        settings={},
        control=ControlState(paused=False, close_all=False),
    )
    empty_snap = {
        "now_utc": "2026-12-19T04:00:00Z",
        "now_ms": int(datetime(2026, 12, 19, 4, 0, tzinfo=timezone.utc).timestamp() * 1000),
        "latest_closed_bar_ts": int(datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc).timestamp() * 1000),
        "ranked_swap_symbols": [],
        "pool_top40": [],
        "spot_top_candidates": [],
        "swap_prices": {},
        "spot_prices": {},
        "swap_meta": {},
        "spot_meta": {},
        "bundles": {},
    }
    run_cycle(
        cfg,
        client=client,
        local_mode=True,
        now=datetime(2026, 12, 19, 4, 0, tzinfo=timezone.utc),
        public_only=True,
        virtual_equity_override=50000.0,
        snapshot_override=empty_snap,
    )
    post_calls = [
        c for c in mock_session.request.call_args_list
        if (c.kwargs.get("method") or (c.args[0] if c.args else "")) == "POST"
    ]
    assert len(post_calls) == 0
