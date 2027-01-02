"""手動下單入口：python -m bot.bridge.cli

所有輸入從環境變數讀取（workflow 以 env 傳入，避免 shell 注入）：
BRIDGE_EXCHANGE, BRIDGE_ACCOUNT, BRIDGE_SYMBOL, BRIDGE_SIDE, BRIDGE_ORDER_TYPE,
BRIDGE_SIZE, BRIDGE_SIZE_UNIT, BRIDGE_PRICE, BRIDGE_TP, BRIDGE_SL, BRIDGE_REDUCE_ONLY,
BRIDGE_DRY_RUN, BRIDGE_REASON, BRIDGE_ACTION, BRIDGE_MARKET, BRIDGE_ORDER_ID,
BRIDGE_CLIENT_ORDER_ID, BRIDGE_POS_SIDE, BRIDGE_LOG_PATH
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from bot.bridge.engine import BridgeRunner, OrderRequest, Outcome, now_taipei, parse_bool
from bot.bridge.errors import ValidationError


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def build_request() -> OrderRequest:
    return OrderRequest(
        exchange=_env("BRIDGE_EXCHANGE", "okx"),
        account=_env("BRIDGE_ACCOUNT", "demo"),
        symbol=_env("BRIDGE_SYMBOL"),
        side=_env("BRIDGE_SIDE"),
        order_type=_env("BRIDGE_ORDER_TYPE", "market"),
        size=_env("BRIDGE_SIZE"),
        size_unit=_env("BRIDGE_SIZE_UNIT", "usdt"),
        price=_env("BRIDGE_PRICE"),
        tp=_env("BRIDGE_TP"),
        sl=_env("BRIDGE_SL"),
        reduce_only=parse_bool(_env("BRIDGE_REDUCE_ONLY"), False),
        dry_run=parse_bool(_env("BRIDGE_DRY_RUN"), True),
        reason=_env("BRIDGE_REASON"),
        action=_env("BRIDGE_ACTION", "place"),
        market=_env("BRIDGE_MARKET", "auto"),
        order_id=_env("BRIDGE_ORDER_ID"),
        client_order_id=_env("BRIDGE_CLIENT_ORDER_ID"),
        pos_side=_env("BRIDGE_POS_SIDE").lower(),
    )


def append_log(path: str, record: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def main() -> int:
    ts = now_taipei()
    log_path = _env("BRIDGE_LOG_PATH", "manual_orders_log/manual_orders.jsonl")
    try:
        req = build_request()
    except ValidationError as exc:
        req = OrderRequest(exchange=_env("BRIDGE_EXCHANGE"), account=_env("BRIDGE_ACCOUNT"), symbol=_env("BRIDGE_SYMBOL"))
        out = Outcome(status="refused", message=f"驗證失敗：{exc}")
    else:
        try:
            out = BridgeRunner().run(req)
        except Exception as exc:  # noqa: BLE001  未預期錯誤也要留下紀錄，且不印出可能含簽章的網址
            out = Outcome(status="error", message=f"未預期錯誤：{type(exc).__name__}")

    mode = "DRY RUN（不會送出任何下單請求）" if req.dry_run else "REAL（dry_run=false，會送出請求）"
    print("=" * 72)
    print(f"手動下單橋接 | {ts}（台北時間） | {mode}")
    print(f"exchange={req.exchange} account={req.account} action={req.action} symbol={req.symbol} market={req.market}")
    print("-" * 72)
    print("輸入：")
    print(json.dumps(req.public_dict(), ensure_ascii=False, indent=2))
    print("-" * 72)
    print("驗證結果：")
    for line in out.validation:
        print(f"  - {line}")
    if not out.validation:
        print("  - （無）")
    print("-" * 72)
    print("請求內容（已移除簽章與 API key）：")
    if not out.requests:
        print("  （沒有組出任何請求）")
    for i, r in enumerate(out.requests, 1):
        sent = "已送出" if r.get("sent") else "未送出（dry_run）"
        print(f"  [{i}] {sent}")
        print("  " + json.dumps(r, ensure_ascii=False, indent=2).replace("\n", "\n  "))
    print("-" * 72)
    print(f"結果：{out.status} — {out.message}")
    print(f"clientOrderId：{out.client_order_id or '-'}")
    print(f"交易所訂單編號：{out.exchange_order_id or '-'}")
    if out.response is not None and out.status in ("read_ok", "submitted", "duplicate_skipped"):
        print("交易所回應：")
        print(json.dumps(out.response, ensure_ascii=False, indent=2, default=str))
    print("=" * 72)

    record = {
        "ts_taipei": ts,
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", ""),
        "actor": os.environ.get("GITHUB_ACTOR", ""),
        "inputs": req.public_dict(),
        "status": out.status,
        "message": out.message,
        "validation": out.validation,
        "requests": out.requests,
        "client_order_id": out.client_order_id,
        "exchange_order_id": out.exchange_order_id,
        "extra": out.extra,
    }
    if out.response is not None:
        record["response"] = out.response
    append_log(log_path, record)
    print(f"已寫入紀錄：{log_path}")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### 手動下單橋接：{out.status}\n\n")
            fh.write(f"- 時間：{ts}（台北）\n- 模式：{mode}\n- 說明：{out.message}\n")
            fh.write(f"- clientOrderId：{out.client_order_id or '-'}\n- 交易所訂單編號：{out.exchange_order_id or '-'}\n")

    return 0 if out.status in ("dry_run_ok", "submitted", "duplicate_skipped", "read_ok") else 1


if __name__ == "__main__":
    sys.exit(main())
