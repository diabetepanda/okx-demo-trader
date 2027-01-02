"""Main entrypoint for OKX Demo Trader V2 Dual-Engine cycle."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from bot.config import AppConfig, load_config
from bot.engine1_weekly_ls import build_engine1_rebalance_plan
from bot.engine2_spot_carry import build_engine2_action_plan
from bot.ledger import append_run_log, init_v2_ledger, load_json, save_json
from bot.market_data import OKXMarketDataFetcher
from bot.okx_client import OKXAPIError, OKXClient
from bot.okx_snapshot import fetch_okx_snapshot, load_okx_snapshot, save_okx_snapshot
from bot.reconcile import run_reconciliation, sync_ledger_accounting_from_snapshot
from bot.report import generate_v2_site_data
from bot.safety import configure_logging, enforce_demo_mode, mask_secrets
from bot.v2_executor import (
    _cancel_all_open_orders_and_algos,
    _extract_all_balances,
    execute_engine1_rebalance,
    execute_engine2_plan,
    migrate_v1_to_v2,
    reconcile_v2_and_patrol_stops,
    sync_ledger_with_okx,
)

logger = logging.getLogger(__name__)

# OKX bill types that represent real external cashflows (Transfer, Convert, Deposit, Withdrawal)
EXTERNAL_CASHFLOW_BILL_TYPES = frozenset({"1", "130", "131", "132"})


def _compute_managed_spot_value(
    ledger: dict[str, Any],
    spot_prices: dict[str, float],
) -> tuple[float, float, float, float]:
    """Return (spot_trend_val, spot_trend_upl, carry_spot_val, carry_upl)."""
    e2 = ledger.get("engine2", {})
    spot_val = 0.0
    spot_upl = 0.0
    for spot_id, pos in e2.get("spot_positions", {}).items():
        qty = float(pos.get("qty") or 0.0)
        entry_px = float(pos.get("entry_price") or 0.0)
        px = float(spot_prices.get(spot_id) or pos.get("last_px") or entry_px)
        spot_val += qty * px
        spot_upl += (px - entry_px) * qty
        pos["last_px"] = px

    carry_spot_val = 0.0
    carry_upl = 0.0
    for swap_id, pos in e2.get("carry_positions", {}).items():
        spot_id = str(pos.get("spot_symbol") or f"{swap_id.split('-')[0]}-USDT")
        qty = float(pos.get("spot_qty") or 0.0)
        sz = float(pos.get("swap_sz") or 0.0)
        ct_val = float(pos.get("ct_val") or 1.0)
        s_px = float(spot_prices.get(spot_id) or pos.get("last_spot_px") or 0.0)
        carry_spot_val += qty * s_px
        pos["last_spot_px"] = s_px
        carry_upl += (s_px - float(pos.get("entry_spot_px") or s_px)) * qty
        # perp leg UPL updated separately when swap_prices are available
        p_px = float(pos.get("last_perp_px") or pos.get("entry_perp_px") or 0.0)
        carry_upl += (float(pos.get("entry_perp_px") or p_px) - p_px) * sz * ct_val

    return spot_val, spot_upl, carry_spot_val, carry_upl


def _mark_and_sync_engine_equities(
    ledger: dict[str, Any],
    live_total_equity: float,
    swap_prices: dict[str, float],
    spot_prices: dict[str, float],
) -> tuple[float, float]:
    """Mark Engine 1 & Engine 2 positions to latest OKX prices and reconcile virtual budgets to live total equity."""
    e1 = ledger["engine1"]
    e2 = ledger["engine2"]

    e1_upl = 0.0
    for inst_id, pos in e1.get("positions", {}).items():
        entry_px = float(pos.get("entry_price") or 0.0)
        cur_px = float(swap_prices.get(inst_id) or entry_px)
        sz = float(pos.get("sz") or 0.0)
        ct_val = float(pos.get("ct_val") or 1.0)
        if pos.get("pos_side") == "long":
            e1_upl += (cur_px - entry_px) * sz * ct_val
        else:
            e1_upl += (entry_px - cur_px) * sz * ct_val

    for swap_id, pos in e2.get("carry_positions", {}).items():
        if swap_id in swap_prices:
            pos["last_perp_px"] = float(swap_prices[swap_id])

    _spot_val, spot_upl, _carry_val, carry_upl = _compute_managed_spot_value(ledger, spot_prices)
    e2_upl = spot_upl + carry_upl

    if live_total_equity > 0:
        e1_est = max(0.0, float(e1.get("initial_equity_usdt") or 0.0) + float(e1.get("realized_pnl_usdt") or 0.0) + e1_upl)
        e2_est = max(0.0, float(e2.get("initial_equity_usdt") or 0.0) + float(e2.get("realized_pnl_usdt") or 0.0) + e2_upl)
        est_sum = e1_est + e2_est
        if est_sum > 0:
            diff = live_total_equity - est_sum
            # Attribute funding/fee residual proportionally
            w1 = e1_est / est_sum
            e1["equity_usdt"] = round(max(0.0, e1_est + diff * w1), 6)
            e2["equity_usdt"] = round(max(0.0, live_total_equity - e1["equity_usdt"]), 6)
        else:
            e1["equity_usdt"] = round(live_total_equity * 0.5, 6)
            e2["equity_usdt"] = round(live_total_equity - e1["equity_usdt"], 6)

    for eng in (e1, e2):
        eq = float(eng.get("equity_usdt") or 0.0)
        peak = max(float(eng.get("peak_equity_usdt") or eq), eq)
        eng["peak_equity_usdt"] = round(peak, 6)
        dd = ((peak - eq) / peak * 100.0) if peak > 0 else 0.0
        if dd > float(eng.get("max_drawdown_pct") or 0.0):
            eng["max_drawdown_pct"] = round(dd, 4)

    return e1_upl, e2_upl



def _account_total_eq(balance_data: list) -> float:
    """OKX account total equity in USD, including every coin."""
    if not balance_data:
        return 0.0
    try:
        return float(balance_data[0].get("totalEq") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _detect_external_cashflow(
    okx: OKXClient,
    ledger: dict[str, Any],
    live_total_equity: float,
    total_upl: float,
    dt_now: datetime,
    dry_run: bool,
) -> Optional[dict[str, Any]]:
    """Detect unexplained equity jumps (>1%) as external deposits/withdrawals without misclassifying Spot trades."""
    snap = ledger.get("last_equity_snapshot")
    if not snap or live_total_equity <= 0:
        return None

    e1 = ledger.get("engine1", {})
    e2 = ledger.get("engine2", {})
    total_realized_now = (
        float(ledger.get("v1_archived_realized_pnl_usdt") or 0.0)
        + float(e1.get("realized_pnl_usdt") or 0.0)
        + float(e2.get("realized_pnl_usdt") or 0.0)
    )
    prev_eq = float(snap.get("equity") or 0.0)
    prev_realized = float(snap.get("realized_pnl") or 0.0)
    prev_upl = float(snap.get("unrealized_pnl") or 0.0)
    prev_ts = int(snap.get("ts") or 0)

    expected_eq = prev_eq + (total_realized_now - prev_realized) + (total_upl - prev_upl)
    unexplained = live_total_equity - expected_eq

    if prev_eq <= 0 or abs(unexplained) / prev_eq <= 0.01:
        return None

    cf_ts = int(dt_now.timestamp() * 1000)
    cf_amount = round(unexplained, 6)
    cf_source = "inferred"
    cf_note = "系統推算資金異動（無法由交易盈虧解釋）"
    confirmed_bill = False

    if not dry_run and okx.api_key:
        try:
            bills = okx.get_bills("USDT", limit=50)
            for b in bills:
                b_ts = int(b.get("ts") or 0)
                b_type = str(b.get("type") or "")
                b_chg = float(b.get("balChg") or 0.0)
                b_inst = str(b.get("instId") or "")
                if (
                    b_ts > prev_ts
                    and b_type in EXTERNAL_CASHFLOW_BILL_TYPES
                    and abs(b_chg) > max(1.0, prev_eq * 0.01)
                ):
                    cf_ts = b_ts
                    cf_amount = round(b_chg, 6)
                    cf_source = "okx_bills"
                    cf_note = f"OKX 帳單紀錄 ({b_inst or '資金劃轉'})"
                    confirmed_bill = True
                    break
        except Exception:
            pass

    # 沒有交易所帳單佐證的跳動不當成出入金，也不改引擎執行預算，避免下一輪誤調倉。
    if not confirmed_bill:
        return None

    existing_ts = {int(c.get("ts") or 0) for c in ledger.get("cash_flows", [])}
    if cf_ts in existing_ts:
        return None

    cf = {
        "ts": cf_ts,
        "amount_usdt": cf_amount,
        "type": "deposit" if cf_amount > 0 else "withdrawal",
        "source": cf_source,
        "note": cf_note,
    }
    ledger.setdefault("cash_flows", []).append(cf)
    # Split external cashflow 50% / 50% into Engine 1 & Engine 2 initial budgets
    half = cf_amount * 0.5
    e1["initial_equity_usdt"] = round(float(e1.get("initial_equity_usdt") or 0.0) + half, 6)
    e2["initial_equity_usdt"] = round(float(e2.get("initial_equity_usdt") or 0.0) + (cf_amount - half), 6)
    logger.info("偵測到外部資金異動：%.2f USDT (%s)，已依 50%%/50%% 更新雙引擎基準預算", cf_amount, cf_source)
    return cf


def run_cycle(
    cfg: AppConfig,
    client: Optional[OKXClient] = None,
    local_mode: bool = False,
    now: Optional[datetime] = None,
    force_initial: bool = False,
    public_only: bool = False,
    virtual_equity_override: Optional[float] = None,
    snapshot_override: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Execute one complete V2 Dual-Engine cycle on OKX Demo Trading."""
    enforce_demo_mode({"TRADING_MODE": cfg.trading_mode})
    configure_logging(extra_secrets=[cfg.api_key, cfg.api_secret, cfg.api_passphrase])

    dt_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if local_mode:
        state_dir = cfg.base_dir / "local_output" / "state"
        data_dir = cfg.base_dir / "local_output" / "data"
        archive_dir = cfg.base_dir / "local_output" / "archive"
    else:
        state_dir = cfg.base_dir / "state"
        data_dir = cfg.base_dir / "data"
        archive_dir = cfg.base_dir / "archive"

    ledger_path = state_dir / "ledger.json"
    run_log_path = state_dir / "run_log.jsonl"

    okx = client or OKXClient(
        api_key=cfg.api_key,
        api_secret=cfg.api_secret,
        api_passphrase=cfg.api_passphrase,
        base_url=cfg.base_url,
        dry_run=cfg.dry_run,
        simulated_trading=True,
    )

    errors: list[str] = []
    secrets = [cfg.api_key, cfg.api_secret, cfg.api_passphrase]

    # 1. Load ledger (or initialize fresh V2 ledger if brand new)
    ledger = load_json(ledger_path)
    is_public_dry = bool(public_only or (cfg.dry_run and not cfg.has_credentials() and client is None))

    usdt_eq = 0.0
    usdt_upl = 0.0
    usdt_avail_bal: Optional[float] = None
    account_total_eq = 0.0
    if not is_public_dry:
        bal_data = okx.get_balance("")
        usdt_eq, usdt_upl, ccy_map_init = _extract_all_balances(bal_data)
        if "USDT" in ccy_map_init:
            usdt_avail_bal = float(ccy_map_init["USDT"].get("avail") or 0.0)
        account_total_eq = _account_total_eq(bal_data)
    else:
        if virtual_equity_override is not None and virtual_equity_override > 0:
            usdt_eq = float(virtual_equity_override)
        elif ledger and ledger.get("equity_history"):
            usdt_eq = float(ledger["equity_history"][-1].get("equity") or 62419.16)
        elif ledger and ledger.get("initial_equity_usdt"):
            usdt_eq = float(ledger["initial_equity_usdt"])
        else:
            usdt_eq = 62419.16

    v1_migrated = False
    migration_report: Optional[dict[str, Any]] = None
    is_bootstrap = False

    if ledger is None:
        init_eq = usdt_eq if usdt_eq > 0 else 10000.0
        ledger = init_v2_ledger(init_eq, now_utc=dt_now)
        is_bootstrap = True
        logger.info("首次執行 V2：初始化雙引擎帳本，起始權益=%.2f USDT (50%%/50%%)", init_eq)
    elif ledger.get("strategy_version") != "v2":
        # One-time V1 -> V2 smooth cutover (cancel V1 orders, close V1 positions, archive to archive/v1/, preserve TWR)
        migration_report = migrate_v1_to_v2(
            client=okx,
            ledger=ledger,
            archive_dir=archive_dir,
            now_utc=dt_now,
            dry_run=cfg.dry_run,
            fallback_equity=usdt_eq,
        )
        usdt_eq = float(migration_report["settled_equity_usdt"])
        v1_migrated = True
        is_bootstrap = True
        logger.info(
            "完成 V1 → V2 切換：平清 %d 筆 V1 部位，結算權益=%.2f USDT（引擎一=%.2f / 引擎二=%.2f）",
            migration_report["closed_v1_positions_count"],
            usdt_eq,
            migration_report["v2_engine1_initial_usdt"],
            migration_report["v2_engine2_initial_usdt"],
        )

    # 2. Fetch native OKX market snapshot (Top 40 SWAP + Top 10 Spot + 4H klines + Funding History)
    e1_held_swaps = set(ledger["engine1"].get("positions", {}).keys())
    e2_held_swaps = set(ledger["engine2"].get("carry_positions", {}).keys())
    e2_held_spots = set(ledger["engine2"].get("spot_positions", {}).keys()) | {
        str(p.get("spot_symbol") or "")
        for p in ledger["engine2"].get("carry_positions", {}).values()
        if p.get("spot_symbol")
    }

    if snapshot_override is not None:
        snapshot = snapshot_override
    else:
        fetcher = OKXMarketDataFetcher(okx, max_workers=4)
        snapshot = fetcher.build_market_snapshot(
            top_n=int(cfg.settings.get("engine1", {}).get("pool_top_n", 40)),
            spot_top_n=int(cfg.settings.get("engine2", {}).get("spot_top_n", 10)),
            extra_swap_symbols=e1_held_swaps | e2_held_swaps,
            extra_spot_symbols=e2_held_spots,
            kline_limit=380,
            funding_lookback_days=10,
            now_utc=dt_now,
            public_only=is_public_dry,
        )

    swap_prices: dict[str, float] = snapshot.get("swap_prices", {})
    spot_prices: dict[str, float] = snapshot.get("spot_prices", {})

    # 3. Reconcile positions & patrol Engine 1 SHORT -35% hard stop-losses every 4h
    recon = reconcile_v2_and_patrol_stops(
        client=okx,
        ledger=ledger,
        snapshot=snapshot,
        now_utc=dt_now,
        dry_run=cfg.dry_run,
        errors=errors,
    )

    # 4. Compute live V2 total equity (USDT + managed Spot market value) & detect external cash flows
    spot_val, _, carry_spot_val, _ = _compute_managed_spot_value(ledger, spot_prices)
    # 帳戶總值以 OKX totalEq 為準，包含基準幣 OKB、ETH，以及帳本沒跟上的現貨。
    if account_total_eq > 0:
        live_total_equity = account_total_eq
    else:
        live_total_equity = usdt_eq + spot_val + carry_spot_val
    e1_upl, e2_upl = _mark_and_sync_engine_equities(ledger, live_total_equity, swap_prices, spot_prices)

    if (
        not v1_migrated
        and account_total_eq > 0
        and ledger.get("equity_basis") != "okx_total_eq"
    ):
        # 改用交易所帳戶總值時，舊快照少算了基準幣與未入帳現貨。這不是出入金。
        snap = ledger.get("last_equity_snapshot")
        if isinstance(snap, dict):
            snap["equity"] = round(live_total_equity, 6)
        ledger["equity_basis"] = "okx_total_eq"

    if not v1_migrated:
        _detect_external_cashflow(
            okx=okx,
            ledger=ledger,
            live_total_equity=live_total_equity,
            total_upl=e1_upl + e2_upl,
            dt_now=dt_now,
            dry_run=cfg.dry_run,
        )
        # Re-sync after any external cashflow adjustment
        _mark_and_sync_engine_equities(ledger, live_total_equity, swap_prices, spot_prices)

    # 5. Respect control.json kill switches
    acc_cfg = cfg.settings.get("account", {})
    btc_eth_lev = int(acc_cfg.get("btc_eth_leverage", 5))
    default_lev = int(acc_cfg.get("default_leverage", 3))

    e1_plan: dict[str, Any] = {"should_rebalance": False, "targets": {}}
    e1_exec: dict[str, Any] = {"did_rebalance": False, "orders_executed": [], "sl_orders": []}
    e2_plan: dict[str, Any] = {"did_spot_check": False}
    e2_exec: dict[str, Any] = {"did_spot_check": False, "orders_executed": []}

    if cfg.control.close_all:
        logger.warning("control.json close_all=true：暫停新開倉並平清所有 V2 部位")
        if not cfg.dry_run:
            _cancel_all_open_orders_and_algos(okx)
            for p in okx.get_positions("SWAP"):
                if abs(float(p.get("pos") or 0.0)) > 0:
                    try:
                        okx.close_position(
                            inst_id=str(p["instId"]),
                            mgn_mode=str(p.get("mgnMode") or "cross"),
                            pos_side=str(p.get("posSide") or "") or None,
                            auto_cxl=True,
                        )
                    except OKXAPIError as exc:
                        errors.append(f"close_all 平倉失敗 {p.get('instId')}: {exc}")
            ledger["engine1"]["positions"] = {}
            ledger["engine2"]["carry_positions"] = {}
    elif not cfg.control.paused:
        # 6. Build & execute Engine 1 daily 1/7 smooth rebalance (daily 04:00 UTC or bootstrap)
        e1_plan = build_engine1_rebalance_plan(
            state=ledger["engine1"],
            snapshot=snapshot,
            now_utc=dt_now,
            force_initial=(force_initial or is_bootstrap),
        )
        e1_exec = execute_engine1_rebalance(
            client=okx,
            ledger=ledger,
            plan=e1_plan,
            snapshot=snapshot,
            now_utc=dt_now,
            dry_run=cfg.dry_run,
            errors=errors,
            btc_eth_lev=btc_eth_lev,
            default_lev=default_lev,
        )

        # 7. Build & execute Engine 2 (4h Carry CB/rebal/entry + daily 04:00 UTC Spot MA50 with priority release)
        e2_plan = build_engine2_action_plan(
            state=ledger["engine2"],
            snapshot=snapshot,
            now_utc=dt_now,
            force_initial=(force_initial or is_bootstrap),
        )
        e2_exec = execute_engine2_plan(
            client=okx,
            ledger=ledger,
            plan=e2_plan,
            snapshot=snapshot,
            now_utc=dt_now,
            dry_run=cfg.dry_run,
            errors=errors,
            btc_eth_lev=btc_eth_lev,
            default_lev=default_lev,
        )

    # 8. Refresh final post-trade OKX balance & sync post-trade positions/balances with OKX
    if not is_public_dry and not cfg.dry_run and (e1_exec["orders_executed"] or e2_exec["orders_executed"]):
        try:
            bal_after = okx.get_balance("")
            usdt_eq_after, usdt_upl_after, ccy_map_after = _extract_all_balances(bal_after)
            usdt_upl = usdt_upl_after
            if "USDT" in ccy_map_after:
                usdt_avail_bal = float(ccy_map_after["USDT"].get("avail") or 0.0)
            account_total_eq_after = _account_total_eq(bal_after)
            sync_ledger_with_okx(
                client=okx,
                ledger=ledger,
                snapshot=snapshot,
                now_utc=dt_now,
                dry_run=False,
                errors=errors,
                balance_data=bal_after,
                sync_spot=True,
            )
            spot_val_after, _, carry_val_after, _ = _compute_managed_spot_value(ledger, spot_prices)
            if account_total_eq_after > 0:
                live_total_equity = account_total_eq_after
            else:
                live_total_equity = usdt_eq_after + spot_val_after + carry_val_after
            e1_upl, e2_upl = _mark_and_sync_engine_equities(ledger, live_total_equity, swap_prices, spot_prices)
        except OKXAPIError as exc:
            logger.warning("交易後重讀餘額或持倉同步失敗：%s", exc)

    # 9. Append continuous equity history point (NEVER reset V1 history!)
    if live_total_equity > 0 and not cfg.dry_run:
        now_ms = int(dt_now.timestamp() * 1000)
        eq_hist = ledger.setdefault("equity_history", [])
        if eq_hist and eq_hist[-1].get("ts") == now_ms:
            eq_hist[-1]["equity"] = round(live_total_equity, 4)
        else:
            eq_hist.append(
                {
                    "ts": now_ms,
                    "equity": round(live_total_equity, 4),
                    "phase": "v2",
                }
            )
        ledger["equity_history"] = eq_hist[-5000:]
        final_realized = (
            float(ledger.get("v1_archived_realized_pnl_usdt") or 0.0)
            + float(ledger["engine1"].get("realized_pnl_usdt") or 0.0)
            + float(ledger["engine2"].get("realized_pnl_usdt") or 0.0)
        )
        # Requirement F: SWAP UPL uses OKX usdt_upl algorithm; Spot UPL is stored separately!
        _sv, spot_trend_upl, _cv, _carry_comb_upl = _compute_managed_spot_value(ledger, spot_prices)
        carry_spot_only_upl = sum(
            (float(spot_prices.get(str(p.get("spot_symbol") or f"{sid.split('-')[0]}-USDT")) or p.get("last_spot_px") or 0.0) - float(p.get("entry_spot_px") or 0.0))
            * float(p.get("spot_qty") or 0.0)
            for sid, p in ledger["engine2"].get("carry_positions", {}).items()
        )
        spot_only_upl = spot_trend_upl + carry_spot_only_upl
        swap_only_upl = usdt_upl if not is_public_dry else e1_upl
        snap_payload: dict[str, Any] = {
            "ts": now_ms,
            "equity": round(live_total_equity, 6),
            "realized_pnl": round(final_realized, 6),
            "unrealized_pnl": round(swap_only_upl, 6),
            "spot_unrealized_pnl": round(spot_only_upl, 6),
        }
        if usdt_avail_bal is not None:
            snap_payload["avail_bal_usdt"] = round(usdt_avail_bal, 6)
        ledger["last_equity_snapshot"] = snap_payload

    # 10. Save state & run log (never overwrite real state/ledger.json on non-local dry_run)
    if not cfg.dry_run or local_mode:
        save_json(ledger_path, ledger)

    safe_errors = [mask_secrets(str(e), secrets) for e in errors]
    run_entry: dict[str, Any] = {
        "ts": dt_now.isoformat(),
        "strategy_version": "v2",
        "dry_run": cfg.dry_run,
        "paused": cfg.control.paused,
        "close_all": cfg.control.close_all,
        "equity_usdt": round(live_total_equity, 2),
        "engine1_equity_usdt": round(float(ledger["engine1"].get("equity_usdt") or 0.0), 2),
        "engine2_equity_usdt": round(float(ledger["engine2"].get("equity_usdt") or 0.0), 2),
        "v1_migrated": v1_migrated,
        "migration_report": migration_report,
        "reconciled_stopped": recon.get("reconciled_stopped", 0),
        "sl_checked": recon.get("sl_checked", 0),
        "sl_reattached": recon.get("sl_reattached", 0),
        "engine1_rebalanced": e1_exec.get("did_rebalance", False),
        "engine1_orders_count": len(e1_exec.get("orders_executed", [])),
        "engine1_orders": e1_exec.get("orders_executed", []),
        "engine1_sl_orders": e1_exec.get("sl_orders", []),
        "engine2_spot_checked": e2_exec.get("did_spot_check", False),
        "engine2_orders_count": len(e2_exec.get("orders_executed", [])),
        "engine2_orders": e2_exec.get("orders_executed", []),
        "engine2_planned_util_pct": e2_plan.get("planned_utilization_pct", 0.0),
        "errors": safe_errors,
    }
    # 11. Fetch read-only OKX raw snapshot & run automatic post-cycle reconciliation
    okx_snap: Optional[dict[str, Any]] = None
    reconciliation: Optional[dict[str, Any]] = None
    okx_snap_dir = data_dir / "okx_snapshot"
    if not is_public_dry and okx.api_key:
        try:
            # Prefer existing snapshot in data_dir, else fallback to repo data/okx_snapshot
            seed_dir = okx_snap_dir if okx_snap_dir.exists() else (cfg.base_dir / "data" / "okx_snapshot")
            okx_snap = fetch_okx_snapshot(
                client=okx,
                existing_dir=seed_dir if seed_dir.exists() else None,
                now_utc=dt_now,
                incremental=True,
            )
            save_okx_snapshot(okx_snap_dir, okx_snap)
            if not cfg.dry_run:
                sync_ledger_accounting_from_snapshot(okx_snap, ledger)
                save_json(ledger_path, ledger)
            reconciliation = run_reconciliation(okx_snap, ledger, now_utc=dt_now)
            save_json(okx_snap_dir / "reconciliation.json", reconciliation)
            run_entry["reconciliation_status"] = reconciliation.get("status_label")
            run_entry["reconciliation_inconsistencies"] = reconciliation.get("inconsistency_count")
        except Exception as exc:
            safe_exc = mask_secrets(str(exc), secrets)
            logger.warning("OKX 快照抓取或自動對帳失敗：%s", safe_exc)
            safe_errors.append(f"OKX 自動對帳失敗: {safe_exc}")
            # Fallback to existing snapshot on disk if available so site does not break
            if okx_snap_dir.exists():
                okx_snap = load_okx_snapshot(okx_snap_dir)
                if okx_snap:
                    reconciliation = run_reconciliation(okx_snap, ledger, now_utc=dt_now)

    append_run_log(run_log_path, run_entry, max_lines=500)
    run_log_rows: list[dict[str, Any]] = []
    if run_log_path.exists():
        for line in run_log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                run_log_rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    generate_v2_site_data(
        data_dir=data_dir,
        ledger=ledger,
        current_equity=live_total_equity,
        swap_prices=swap_prices,
        spot_prices=spot_prices,
        cfg=cfg,
        run_entry=run_entry,
        now=dt_now,
        run_log_rows=run_log_rows,
        okx_snapshot=okx_snap,
        reconciliation=reconciliation,
    )

    return run_entry


def main() -> int:
    parser = argparse.ArgumentParser(description="OKX Demo Trader V2 (Dual Crypto Engines)")
    parser.add_argument(
        "--local",
        action="store_true",
        help="Local mode: write outputs to local_output/ without touching state/ or data/",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read-only public market dry-run (never reads .env or sends any POST orders)",
    )
    parser.add_argument(
        "--force-initial",
        action="store_true",
        help="Force initial V2 Engine 1 & Engine 2 build if not yet initialized",
    )
    parser.add_argument(
        "--equity",
        type=float,
        default=None,
        help="Optional virtual equity in USDT for public-only --dry-run testing",
    )
    args = parser.parse_args()

    cfg = load_config(
        load_env_file=(not args.dry_run),
        force_dry_run=(True if args.dry_run else None),
    )
    enforce_demo_mode({"TRADING_MODE": cfg.trading_mode})

    result = run_cycle(
        cfg=cfg,
        local_mode=(args.local or args.dry_run),
        force_initial=(args.force_initial or args.dry_run),
        public_only=args.dry_run,
        virtual_equity_override=args.equity,
    )
    print(
        json.dumps(
            {
                "ts": result["ts"],
                "strategy_version": result["strategy_version"],
                "dry_run": result["dry_run"],
                "equity_usdt": result["equity_usdt"],
                "engine1_equity_usdt": result["engine1_equity_usdt"],
                "engine2_equity_usdt": result["engine2_equity_usdt"],
                "v1_migrated": result["v1_migrated"],
                "engine1_rebalanced": result["engine1_rebalanced"],
                "engine1_orders_count": result["engine1_orders_count"],
                "engine1_sl_orders_count": len(result["engine1_sl_orders"]),
                "engine2_spot_checked": result["engine2_spot_checked"],
                "engine2_orders_count": result["engine2_orders_count"],
                "engine2_planned_util_pct": result["engine2_planned_util_pct"],
                "errors": result["errors"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
