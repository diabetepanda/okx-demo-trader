"""State persistence for V2 ledger.json, universe/snapshot metadata, and run_log.jsonl."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bot.engine1_weekly_ls import create_initial_engine1_state
from bot.engine2_spot_carry import create_initial_engine2_state

ENGINES: tuple[str, ...] = ("engine1", "engine2")


def default_accounting() -> dict[str, Any]:
    """Return default OKX-aligned accounting breakdown fields."""
    return {
        "swap_open_fees_usdt": 0.0,
        "swap_close_fees_usdt": 0.0,
        "swap_total_fees_usdt": 0.0,
        "spot_bot_usdt_fees": 0.0,
        "spot_non_bot_usdt_fees": 0.0,
        "total_usdt_fees": 0.0,
        "swap_funding_received_usdt": 0.0,
        "swap_funding_paid_usdt": 0.0,
        "swap_funding_net_usdt": 0.0,
        "swap_system_settlement_pnl_usdt": 0.0,
        "swap_closed_trades_pnl_usdt": 0.0,
        "swap_net_realized_pnl_usdt": 0.0,
        "spot_realized_pnl_usdt": 0.0,
        "combined_net_realized_pnl_usdt": 0.0,
        "avail_bal_usdt": None,
        "cash_bal_usdt": None,
        "frozen_bal_usdt": None,
        "swap_unrealized_pnl_usdt": 0.0,
        "spot_unrealized_pnl_usdt": 0.0,
    }


def ensure_ledger_accounting_fields(ledger: dict[str, Any]) -> dict[str, Any]:
    """Ensure modern accounting & audit keys exist on an existing ledger dict."""
    acc = ledger.setdefault("accounting", {})
    for k, v in default_accounting().items():
        acc.setdefault(k, v)
    ledger.setdefault("non_bot_operations", [])
    ledger.setdefault("orphan_positions", [])
    ledger.setdefault("untracked_spot_balances", [])
    ledger.setdefault("recorded_open_fee_ord_ids", [])
    return acc


def init_v2_ledger(
    initial_equity_usdt: float,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create a fresh V2 dual-engine ledger (50% Engine 1 / 50% Engine 2)."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    eq = float(initial_equity_usdt)
    e1_init = round(eq * 0.5, 6)
    e2_init = round(eq - e1_init, 6)
    return {
        "version": 2,
        "strategy_version": "v2",
        "initial_equity_usdt": eq,
        "position_mode_set": False,
        "baseline_spot_balances": {},
        "non_bot_operations": [],
        "orphan_positions": [],
        "untracked_spot_balances": [],
        "recorded_open_fee_ord_ids": [],
        "accounting": default_accounting(),
        "v2_cutover": None,
        "v1_archived_realized_pnl_usdt": 0.0,
        "engine1": create_initial_engine1_state(e1_init, now_iso),
        "engine2": create_initial_engine2_state(e2_init, now_iso),
        "closed_trades": [],
        "processed_cl_ord_ids": [],
        "dry_run_cl_ord_ids": [],
        "cash_flows": [],
        "last_equity_snapshot": None,
        "equity_history": [],
        "dry_run_orders": [],
        "rejected_signals": [],
    }


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def append_run_log(path: Path, entry: dict[str, Any], max_lines: int = 500) -> None:
    """Append one JSONL record and keep only the latest `max_lines` entries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if path.exists():
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    lines.append(json.dumps(entry, ensure_ascii=False))
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_cl_ord_id(ledger: dict[str, Any], cl_ord_id: str, max_keep: int = 2000) -> None:
    ids: list[str] = ledger.setdefault("processed_cl_ord_ids", [])
    if cl_ord_id not in ids:
        ids.append(cl_ord_id)
    if len(ids) > max_keep:
        ledger["processed_cl_ord_ids"] = ids[-max_keep:]
