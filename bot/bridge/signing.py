"""官方文件定義的 HMAC 簽章。

OKX v5：OK-ACCESS-SIGN = Base64(HMAC_SHA256(secret, timestamp + METHOD + requestPath + body))
Binance：signature = hex(HMAC_SHA256(secret, totalParams))，totalParams 為 query string（加 body）。
"""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import urlencode

from bot.okx_client import sign_request as okx_sign_request  # 重用既有 OKX 簽章實作


def okx_sign(secret: str, timestamp: str, method: str, request_path: str, body: str = "") -> str:
    return okx_sign_request(secret, timestamp, method, request_path, body)


def binance_query(params: dict) -> str:
    """依 Binance 規則組成 query string（保留參數順序，非 ASCII 以百分比編碼）。"""
    clean = {k: v for k, v in params.items() if v is not None}
    return urlencode(clean)


def binance_sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
