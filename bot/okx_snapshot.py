"""Read-only OKX Demo Trading snapshot fetcher and persistent archive merger.

Fetches raw exchange truth (balance, positions, pending orders/algos, positions history,
orders history, fills, bills including fees & funding fees, instruments metadata) strictly
via GET endpoints with `x-simulated-trading: 1`.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from bot.config import load_config
from bot.ledger import load_json, save_json
from bot.okx_client import OKXAPIError, OKXClient
from bot.safety import (
    SIMULATED_TRADING_HEADERS,
    configure_logging,
    enforce_demo_mode,
    mask_secrets,
)

logger = logging.getLogger(__name__)
TAIPEI_TZ = timezone(timedelta(hours=8))

SNAPSHOT_FILES: tuple[str, ...] = (
    "meta.json",
    "account_balance.json",
    "account_config.json",
    "positions.json",
    "pending_orders.json",
    "pending_algos.json",
    "positions_history.json",
    "orders_history.json",
    "algo_history.json",
    "fills.json",
    "bills.json",
    "instruments.json",
)

COMPACT_SNAPSHOT_STEMS: frozenset[str] = frozenset({
    "bills",
    "fills",
    "orders_history",
    "algo_history",
})


def _ts_int(val: Any) -> int:
    try:
        return int(float(val or 0))
    except (TypeError, ValueError):
        return 0


def _fmt_tpe(ts_ms: int) -> str:
    if not ts_ms:
        return ""
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=TAIPEI_TZ).strftime(
        "%Y-%m-%d %H:%M:%S (台北時間)"
    )


def _paginate_after(
    fetch_page: Callable[[Optional[str]], list[dict[str, Any]]],
    cursor_key: str,
    max_pages: int = 120,
    limit: int = 100,
    label: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """Paginate backward using OKX's `after` cursor until exhausted or cap reached."""
    rows: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    warnings: list[str] = []
    after: Optional[str] = None

    for page in range(max_pages):
        try:
            batch = fetch_page(after)
        except OKXAPIError as exc:
            warnings.append(f"{label} 第 {page + 1} 頁查詢失敗: {exc}")
            break
        if not batch:
            break
        rows.extend(batch)
        next_cursor = str(batch[-1].get(cursor_key) or "").strip()
        if not next_cursor or next_cursor == after or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        after = next_cursor
        if len(batch) < limit:
            break
    else:
        warnings.append(f"{label} 已達分頁上限 ({max_pages} 頁)，更早紀錄可能未完整抓完")

    return rows, warnings


def _merge_records(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    key_fn: Callable[[dict[str, Any]], str],
    ts_keys: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Merge historical + newly fetched records, preferring newer payload for the same key."""
    merged: dict[str, dict[str, Any]] = {}
    for row in existing:
        if isinstance(row, dict):
            k = key_fn(row)
            if k:
                merged[k] = row
    for row in incoming:
        if isinstance(row, dict):
            k = key_fn(row)
            if k:
                merged[k] = row

    def _sort_key(item: dict[str, Any]) -> tuple[int, str]:
        ts_val = 0
        for tk in ts_keys:
            ts_val = _ts_int(item.get(tk))
            if ts_val:
                break
        return (ts_val, key_fn(item))

    return sorted(merged.values(), key=_sort_key)


def _fill_key(row: dict[str, Any]) -> str:
    bill_id = str(row.get("billId") or "").strip()
    trade_id = str(row.get("tradeId") or "").strip()
    ord_id = str(row.get("ordId") or "").strip()
    inst_id = str(row.get("instId") or "").strip()
    if bill_id:
        return f"bill:{bill_id}"
    return f"{inst_id}:{ord_id}:{trade_id}:{row.get('ts', '')}"


def _order_key(row: dict[str, Any]) -> str:
    ord_id = str(row.get("ordId") or "").strip()
    if ord_id:
        return ord_id
    return f"{row.get('instId', '')}:{row.get('clOrdId', '')}:{row.get('cTime', '')}"


def _algo_key(row: dict[str, Any]) -> str:
    algo_id = str(row.get("algoId") or "").strip()
    if algo_id:
        return algo_id
    return f"{row.get('instId', '')}:{row.get('cTime', '')}"


def _bill_key(row: dict[str, Any]) -> str:
    bill_id = str(row.get("billId") or "").strip()
    if bill_id:
        return bill_id
    return f"{row.get('ccy', '')}:{row.get('ts', '')}:{row.get('type', '')}:{row.get('balChg', '')}"


def _pos_hist_key(row: dict[str, Any]) -> str:
    return (
        f"{row.get('posId', '')}:{row.get('instId', '')}:"
        f"{row.get('direction', '')}:{row.get('cTime', '')}:{row.get('uTime', '')}"
    )


def _range_summary(rows: list[dict[str, Any]], ts_keys: tuple[str, ...]) -> dict[str, Any]:
    timestamps: list[int] = []
    for row in rows:
        for tk in ts_keys:
            ts_val = _ts_int(row.get(tk))
            if ts_val:
                timestamps.append(ts_val)
                break
    if not timestamps:
        return {"count": len(rows), "earliest_ts": None, "latest_ts": None, "earliest_tpe": "", "latest_tpe": ""}
    lo = min(timestamps)
    hi = max(timestamps)
    return {
        "count": len(rows),
        "earliest_ts": lo,
        "latest_ts": hi,
        "earliest_tpe": _fmt_tpe(lo),
        "latest_tpe": _fmt_tpe(hi),
    }


def load_okx_snapshot(snapshot_dir: Path) -> dict[str, Any]:
    """Load an existing OKX snapshot directory if present."""
    if not snapshot_dir.exists():
        return {}
    out: dict[str, Any] = {}
    for fname in SNAPSHOT_FILES:
        stem = fname[:-5]
        val = load_json(snapshot_dir / fname, default=None)
        if val is not None:
            out[stem] = val
    return out


def save_okx_snapshot(snapshot_dir: Path, snapshot: dict[str, Any]) -> None:
    """Persist all raw OKX snapshot files cleanly without secrets."""
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    for fname in SNAPSHOT_FILES:
        stem = fname[:-5]
        if stem in snapshot:
            out_path = snapshot_dir / fname
            if stem in COMPACT_SNAPSHOT_STEMS:
                out_path.write_text(
                    json.dumps(snapshot[stem], ensure_ascii=False, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                )
            else:
                save_json(out_path, snapshot[stem])


def fetch_okx_snapshot(
    client: OKXClient,
    existing_dir: Optional[Path] = None,
    now_utc: Optional[datetime] = None,
    max_pages: int = 120,
    incremental: bool = False,
) -> dict[str, Any]:
    """Fetch complete read-only OKX Demo snapshot and merge with any prior archive.

    When `incremental=True` and an existing archive is present, only queries fast recent
    windows (7d bills/orders, 3d fills, recent positions-history) and merges into the
    existing archive to avoid rate-limit overhead on 15-minute scheduled runs.
    """
    dt_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    existing = load_okx_snapshot(existing_dir) if existing_dir else {}
    use_incremental = bool(
        incremental
        and existing.get("bills")
        and existing.get("fills")
        and existing.get("orders_history")
    )
    warnings: list[str] = []
    endpoints_called: list[str] = []

    def _safe_call(label: str, fn: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        endpoints_called.append(label)
        try:
            res = fn()
            return res if isinstance(res, list) else []
        except OKXAPIError as exc:
            warnings.append(f"{label} 失敗: {exc}")
            return []

    # 1. Account balance (ALL currencies) & config
    account_balance = _safe_call("GET /api/v5/account/balance", lambda: client.get_balance(None))
    account_config = _safe_call("GET /api/v5/account/config", lambda: client.get_account_config())

    # 2. Current open positions (all instTypes)
    positions = _safe_call("GET /api/v5/account/positions", lambda: client.get_positions(None))

    # 3. Pending regular orders & algo orders (conditional/oco/trigger)
    pending_orders: list[dict[str, Any]] = []
    for inst_type in ("SWAP", "SPOT"):
        pending_orders.extend(
            _safe_call(
                f"GET /api/v5/trade/orders-pending?instType={inst_type}",
                lambda it=inst_type: client.get_pending_orders(it),
            )
        )

    pending_algos: list[dict[str, Any]] = []
    for inst_type in ("SWAP", "SPOT"):
        for ord_type in ("conditional", "oco", "trigger"):
            rows = _safe_call(
                f"GET /api/v5/trade/orders-algo-pending?instType={inst_type}&ordType={ord_type}",
                lambda it=inst_type, ot=ord_type: client.get_pending_algos(ord_type=ot, inst_type=it),
            )
            pending_algos.extend(rows)
    pending_algos = _merge_records([], pending_algos, _algo_key, ("uTime", "cTime"))

    # 4. Positions history (SWAP, paginated back to earliest or recent pages in incremental mode)
    endpoints_called.append("GET /api/v5/account/positions-history?instType=SWAP")
    pos_hist_raw, w = _paginate_after(
        lambda after: client.get_positions_history(inst_type="SWAP", limit=100, after=after),
        cursor_key="uTime",
        max_pages=(3 if use_incremental else max_pages),
        label="positions-history(SWAP)",
    )
    warnings.extend(w)
    positions_history = _merge_records(
        existing.get("positions_history") or [],
        pos_hist_raw,
        _pos_hist_key,
        ("uTime", "cTime"),
    )

    # 5. Orders history (7d + optional 3m archive, SWAP & SPOT)
    orders_raw: list[dict[str, Any]] = []
    for inst_type in ("SWAP", "SPOT"):
        endpoints_called.append(f"GET /api/v5/trade/orders-history?instType={inst_type}")
        r1, w1 = _paginate_after(
            lambda after, it=inst_type: client.get_orders_history(inst_type=it, limit=100, after=after),
            cursor_key="ordId",
            max_pages=(5 if use_incremental else max_pages),
            label=f"orders-history({inst_type})",
        )
        orders_raw.extend(r1)
        warnings.extend(w1)

        if not use_incremental:
            endpoints_called.append(f"GET /api/v5/trade/orders-history-archive?instType={inst_type}")
            r2, w2 = _paginate_after(
                lambda after, it=inst_type: client.get_orders_history_archive(inst_type=it, limit=100, after=after),
                cursor_key="ordId",
                max_pages=max_pages,
                label=f"orders-history-archive({inst_type})",
            )
            orders_raw.extend(r2)
            warnings.extend(w2)

    orders_history = _merge_records(
        existing.get("orders_history") or [],
        orders_raw,
        _order_key,
        ("fillTime", "uTime", "cTime"),
    )

    # 6. Algo history (effective & canceled, conditional/oco on SWAP)
    algo_raw: list[dict[str, Any]] = []
    for state in ("effective", "canceled"):
        for ord_type in ("conditional", "oco"):
            endpoints_called.append(
                f"GET /api/v5/trade/orders-algo-history?instType=SWAP&ordType={ord_type}&state={state}"
            )
            r, w = _paginate_after(
                lambda after, ot=ord_type, st=state: client.get_algo_history(
                    ord_type=ot, state=st, inst_type="SWAP", limit=100, after=after
                ),
                cursor_key="algoId",
                max_pages=(2 if use_incremental else max_pages),
                label=f"orders-algo-history({ord_type},{state})",
            )
            algo_raw.extend(r)
            warnings.extend(w)

    algo_history = _merge_records(
        existing.get("algo_history") or [],
        algo_raw,
        _algo_key,
        ("triggerTime", "uTime", "cTime"),
    )

    # 7. Fills (3d + optional 3m archive, SWAP & SPOT)
    fills_raw: list[dict[str, Any]] = []
    for inst_type in ("SWAP", "SPOT"):
        endpoints_called.append(f"GET /api/v5/trade/fills?instType={inst_type}")
        r1, w1 = _paginate_after(
            lambda after, it=inst_type: client.get_fills(inst_type=it, limit=100, after=after),
            cursor_key="billId",
            max_pages=(10 if use_incremental else max_pages),
            label=f"fills({inst_type})",
        )
        fills_raw.extend(r1)
        warnings.extend(w1)

        if not use_incremental:
            endpoints_called.append(f"GET /api/v5/trade/fills-history?instType={inst_type}")
            r2, w2 = _paginate_after(
                lambda after, it=inst_type: client.get_fills_history(inst_type=it, limit=100, after=after),
                cursor_key="billId",
                max_pages=max_pages,
                label=f"fills-history({inst_type})",
            )
            fills_raw.extend(r2)
            warnings.extend(w2)

    fills = _merge_records(
        existing.get("fills") or [],
        fills_raw,
        _fill_key,
        ("fillTime", "ts"),
    )

    # 8. Account bills (7d + optional 3m archive, ALL currencies & ALL types)
    bills_raw: list[dict[str, Any]] = []
    endpoints_called.append("GET /api/v5/account/bills")
    b1, bw1 = _paginate_after(
        lambda after: client.get_bills(ccy=None, limit=100, after=after),
        cursor_key="billId",
        max_pages=(15 if use_incremental else max_pages),
        label="bills(all)",
    )
    bills_raw.extend(b1)
    warnings.extend(bw1)

    if not use_incremental:
        endpoints_called.append("GET /api/v5/account/bills-archive")
        b2, bw2 = _paginate_after(
            lambda after: client.get_bills_archive(ccy=None, limit=100, after=after),
            cursor_key="billId",
            max_pages=max_pages,
            label="bills-archive(all)",
        )
        bills_raw.extend(b2)
        warnings.extend(bw2)

    bills = _merge_records(
        existing.get("bills") or [],
        bills_raw,
        _bill_key,
        ("ts",),
    )

    # 9. Instruments metadata (for all referenced SWAP & SPOT instruments) + mark/spot tickers
    referenced_insts: set[str] = set()
    for grp in (positions, positions_history, orders_history, fills, bills, pending_orders, pending_algos):
        for r in grp:
            iid = str(r.get("instId") or "").strip()
            if iid:
                referenced_insts.add(iid)
    if account_balance:
        for d in account_balance[0].get("details", []):
            ccy = str(d.get("ccy") or "").strip()
            if ccy and ccy != "USDT":
                referenced_insts.add(f"{ccy}-USDT")

    instruments_map: dict[str, dict[str, Any]] = {}
    existing_insts = existing.get("instruments")
    if isinstance(existing_insts, dict):
        instruments_map.update(existing_insts)

    for inst_type in ("SWAP", "SPOT"):
        rows = _safe_call(
            f"GET /api/v5/public/instruments?instType={inst_type}",
            lambda it=inst_type: client.get_instruments(it),
        )
        for row in rows:
            iid = str(row.get("instId") or "")
            if iid in referenced_insts:
                instruments_map[iid] = {
                    "instId": iid,
                    "instType": row.get("instType", inst_type),
                    "ctVal": row.get("ctVal", ""),
                    "ctValCcy": row.get("ctValCcy", ""),
                    "ctMult": row.get("ctMult", ""),
                    "lotSz": row.get("lotSz", ""),
                    "minSz": row.get("minSz", ""),
                    "tickSz": row.get("tickSz", ""),
                    "baseCcy": row.get("baseCcy", ""),
                    "quoteCcy": row.get("quoteCcy", ""),
                    "settleCcy": row.get("settleCcy", ""),
                }

    # Attach latest markPx / spot lastPx onto instruments_map for reference
    mark_rows = _safe_call("GET /api/v5/public/mark-price?instType=SWAP", lambda: client.get_mark_price("SWAP"))
    for mr in mark_rows:
        iid = str(mr.get("instId") or "")
        if iid in instruments_map:
            instruments_map[iid]["markPx"] = mr.get("markPx", "")
            instruments_map[iid]["markTs"] = mr.get("ts", "")

    spot_tickers = _safe_call("GET /api/v5/market/tickers?instType=SPOT", lambda: client.get_tickers("SPOT"))
    for tr in spot_tickers:
        iid = str(tr.get("instId") or "")
        if iid in instruments_map:
            instruments_map[iid]["lastPx"] = tr.get("last", "")
            instruments_map[iid]["tickerTs"] = tr.get("ts", "")

    secrets = client._secrets()
    safe_warnings = [mask_secrets(str(msg), secrets) for msg in warnings]

    meta = {
        "schema_version": 1,
        "simulated_trading": True,
        "simulated_header": dict(SIMULATED_TRADING_HEADERS),
        "fetched_at_ts": int(dt_now.timestamp() * 1000),
        "fetched_at_utc": dt_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fetched_at_tpe": dt_now.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S (台北時間)"),
        "endpoints_called": endpoints_called,
        "merged_with_existing": bool(existing),
        "counts": {
            "account_balance": len(account_balance),
            "balance_currencies": len(account_balance[0].get("details", [])) if account_balance else 0,
            "positions": len(positions),
            "pending_orders": len(pending_orders),
            "pending_algos": len(pending_algos),
            "positions_history": len(positions_history),
            "orders_history": len(orders_history),
            "algo_history": len(algo_history),
            "fills": len(fills),
            "bills": len(bills),
            "instruments": len(instruments_map),
        },
        "ranges": {
            "positions_history": _range_summary(positions_history, ("uTime", "cTime")),
            "orders_history": _range_summary(orders_history, ("fillTime", "uTime", "cTime")),
            "algo_history": _range_summary(algo_history, ("triggerTime", "uTime", "cTime")),
            "fills": _range_summary(fills, ("fillTime", "ts")),
            "bills": _range_summary(bills, ("ts",)),
        },
        "okx_retention_notes": [
            "OKX /api/v5/trade/fills-history、orders-history-archive、bills-archive、positions-history 最長可回溯 3 個月（90 天）",
            "每次抓取會與既有快照依 billId / tradeId / ordId / posId 合併保留，避免超過 90 天後歷史遺失",
        ],
        "warnings": safe_warnings,
    }

    return {
        "meta": meta,
        "account_balance": account_balance,
        "account_config": account_config,
        "positions": positions,
        "pending_orders": pending_orders,
        "pending_algos": pending_algos,
        "positions_history": positions_history,
        "orders_history": orders_history,
        "algo_history": algo_history,
        "fills": fills,
        "bills": bills,
        "instruments": instruments_map,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only OKX Demo Trading snapshot fetcher (x-simulated-trading: 1)"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data/okx_snapshot"),
        help="Output directory for raw OKX snapshot files (default: data/okx_snapshot)",
    )
    args = parser.parse_args()

    cfg = load_config(load_env_file=True, force_dry_run=True)
    enforce_demo_mode({"TRADING_MODE": cfg.trading_mode})
    configure_logging(extra_secrets=[cfg.api_key, cfg.api_secret, cfg.api_passphrase])

    if not cfg.has_credentials():
        raise SystemExit("缺少 OKX 模擬盤 API 金鑰環境變數")

    # Strictly read-only client (dry_run=True blocks ALL POST trade/account endpoints)
    client = OKXClient(
        api_key=cfg.api_key,
        api_secret=cfg.api_secret,
        api_passphrase=cfg.api_passphrase,
        base_url=cfg.base_url,
        dry_run=True,
        simulated_trading=True,
    )

    out_dir = args.out if args.out.is_absolute() else (cfg.base_dir / args.out)
    snap = fetch_okx_snapshot(client, existing_dir=out_dir)
    save_okx_snapshot(out_dir, snap)
    print(json.dumps(snap["meta"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
