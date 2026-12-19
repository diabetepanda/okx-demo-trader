"""Read-only local connection & safety verification script for OKX Demo Trader V2."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import load_config
from bot.market_data import OKXMarketDataFetcher
from bot.okx_client import OKXAPIError, OKXClient
from bot.safety import (
    SIMULATED_TRADING_HEADERS,
    configure_logging,
    enforce_demo_mode,
    mask_secrets,
)


def main() -> int:
    cfg = load_config()
    enforce_demo_mode({"TRADING_MODE": cfg.trading_mode})
    configure_logging(extra_secrets=[cfg.api_key, cfg.api_secret, cfg.api_passphrase])

    print(f"✅ 安全檢查：TRADING_MODE=demo，模擬盤標頭 {SIMULATED_TRADING_HEADERS} 已啟用")

    if not cfg.has_credentials():
        print("❌ 尚未設定 OKX_API_KEY / OKX_API_SECRET / OKX_API_PASSPHRASE")
        return 1

    client = OKXClient(
        api_key=cfg.api_key,
        api_secret=cfg.api_secret,
        api_passphrase=cfg.api_passphrase,
        base_url=cfg.base_url,
        dry_run=True,
        simulated_trading=True,
    )

    try:
        bal = client.get_balance("USDT")
        usdt_eq = 0.0
        if bal:
            for d in bal[0].get("details", []):
                if d.get("ccy") == "USDT":
                    usdt_eq = float(d.get("eq") or 0.0)
        print(f"✅ 模擬盤連線成功，USDT 權益：{usdt_eq:.2f} USDT")

        fetcher = OKXMarketDataFetcher(client, max_workers=4)
        snap = fetcher.build_market_snapshot(top_n=40, spot_top_n=10, kline_limit=10)
        print(
            f"✅ OKX V2 標的池就緒：Top 40 SWAP={len(snap['pool_top40'])} 檔，"
            f"Top Spot 候選={len(snap['spot_top_candidates'])} 檔"
        )
        return 0
    except OKXAPIError as exc:
        safe_err = mask_secrets(str(exc), [cfg.api_key, cfg.api_secret, cfg.api_passphrase])
        print(f"❌ 連線或查詢失敗：{safe_err}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
