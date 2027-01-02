"""交易所手動下單橋接（OKX / Binance）。

與既有 bot.okx_client（永久鎖模擬盤）分開，這裡支援 demo 與 live，
但 live 受 LIVE_TRADING_ENABLED 與單筆上限變數保護，且預設 dry_run。
"""

from bot.bridge.errors import BridgeError, GuardError, ValidationError  # noqa: F401
