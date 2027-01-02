"""橋接層例外。訊息一律不含金鑰。"""

from __future__ import annotations


class BridgeError(RuntimeError):
    """橋接層一般錯誤。"""


class GuardError(BridgeError):
    """安全防護拒絕（缺金鑰、live 未開啟、超過上限等）。"""


class ValidationError(BridgeError):
    """商品、數量、價格等輸入驗證失敗。"""


class ExchangeError(BridgeError):
    """交易所回傳錯誤。"""

    def __init__(self, message: str, code: str = "", http_status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
