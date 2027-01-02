"""交易所下單橋接測試：簽章、驗證、防護、dry_run 輸出。全部使用模擬 HTTP，不連網。"""

from __future__ import annotations

import json
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest

from bot.bridge import signing
from bot.bridge.cli import append_log
from bot.bridge.engine import BridgeRunner, OrderRequest, make_client_order_id
from bot.bridge.transport import Transport

OKX_SWAP = {
    "instId": "BTC-USDT-SWAP", "instType": "SWAP", "ctVal": "0.01", "ctValCcy": "BTC", "ctType": "linear",
    "lotSz": "0.01", "minSz": "0.01", "tickSz": "0.1", "state": "live",
}
OKX_SPOT = {
    "instId": "BTC-USDT", "instType": "SPOT", "baseCcy": "BTC", "quoteCcy": "USDT",
    "lotSz": "0.00000001", "minSz": "0.00001", "tickSz": "0.1", "state": "live",
}
BN_FUT = {
    "symbol": "BTCUSDT", "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT",
    "filters": [
        {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
        {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
        {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "120"},
        {"filterType": "MIN_NOTIONAL", "notional": "100"},
    ],
}
BN_SPOT = {
    "symbol": "BTCUSDT", "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT",
    "filters": [
        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
        {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001", "maxQty": "9000"},
        {"filterType": "NOTIONAL", "minNotional": "5"},
    ],
}

DEMO_ENV = {
    "OKX_API_KEY": "demo-key", "OKX_API_SECRET": "demo-secret", "OKX_API_PASSPHRASE": "demo-pass",
    "GITHUB_RUN_ID": "12345",
}


class FakeExchange:
    def __init__(self, overrides=None):
        self.overrides = overrides or {}
        self.calls = []

    def __call__(self, req):
        self.calls.append(req)
        path = urlparse(req.base_url + req.path).path
        q = {k: v[0] for k, v in parse_qs(urlparse(req.path).query).items()}
        key = (req.method, path)
        if key in self.overrides:
            return self.overrides[key]
        if path == "/api/v5/public/instruments":
            inst = OKX_SWAP if q.get("instType") == "SWAP" else OKX_SPOT
            return {"http_status": 200, "data": {"code": "0", "data": [inst]}}
        if path == "/api/v5/market/ticker":
            return {"http_status": 200, "data": {"code": "0", "data": [{"last": "100000"}]}}
        if path == "/api/v5/account/config":
            return {"http_status": 200, "data": {"code": "0", "data": [{"posMode": "long_short_mode"}]}}
        if path == "/api/v5/trade/order" and req.method == "GET":
            return {"http_status": 200, "data": {"code": "51603", "msg": "Order does not exist", "data": []}}
        if path == "/api/v5/trade/order" and req.method == "POST":
            return {"http_status": 200, "data": {"code": "0", "data": [{"ordId": "999", "sCode": "0"}]}}
        if path.endswith("/exchangeInfo"):
            sym = BN_FUT if path.startswith("/fapi") else BN_SPOT
            return {"http_status": 200, "data": {"symbols": [sym]}}
        if path.endswith("/ticker/price"):
            return {"http_status": 200, "data": {"symbol": "BTCUSDT", "price": "100000"}}
        if path == "/fapi/v1/positionSide/dual":
            return {"http_status": 200, "data": {"dualSidePosition": False}}
        if path.endswith("/order") and req.method == "GET":
            return {"http_status": 400, "data": {"code": -2013, "msg": "Order does not exist."}}
        if path.endswith("/order") and req.method == "POST":
            return {"http_status": 200, "data": {"orderId": 555}}
        return {"http_status": 200, "data": {}}


def run(req: OrderRequest, env=None, fake=None, dry=None):
    fake = fake or FakeExchange()
    t = Transport(dry_run=req.dry_run, sender=fake)
    out = BridgeRunner(env=DEMO_ENV if env is None else env, transport=t).run(req)
    return out, fake, t


class _W:
    def __init__(self, r):
        self.r = r
    def __getattr__(self, k):
        return self.r[k]


def writes(t):
    return [_W(r) for r in t.recorded if r.get("write")]


# ---------------- 簽章 ----------------
def test_okx_signature_matches_official_doc_example():
    # OKX 官方文件：timestamp 2020-12-08T09:08:57.715Z + GET + /api/v5/account/balance?ccy=BTC，SecretKey 22582BD0CFF14C41EDBF1AB98506286D
    import base64, hashlib, hmac
    secret = "22582BD0CFF14C41EDBF1AB98506286D"
    prehash = "2020-12-08T09:08:57.715Z" + "GET" + "/api/v5/account/balance?ccy=BTC"
    expected = base64.b64encode(hmac.new(secret.encode(), prehash.encode(), hashlib.sha256).digest()).decode()
    assert signing.okx_sign(secret, "2020-12-08T09:08:57.715Z", "GET", "/api/v5/account/balance?ccy=BTC", "") == expected
    assert expected == "HiZhvSfMtWJA3uUIVXV3a/bSXNPCWvYFXoGCVS8V4zY="


def test_okx_signature_includes_post_body():
    import base64, hashlib, hmac
    secret = "22582BD0CFF14C41EDBF1AB98506286D"
    body = '{"instId":"BTC-USDT","lever":"5","mgnMode":"isolated"}'
    prehash = "2020-12-08T09:08:57.715ZPOST/api/v5/account/set-leverage" + body
    expected = base64.b64encode(hmac.new(secret.encode(), prehash.encode(), hashlib.sha256).digest()).decode()
    assert signing.okx_sign(secret, "2020-12-08T09:08:57.715Z", "post", "/api/v5/account/set-leverage", body) == expected


def test_binance_signature_matches_official_doc_example():
    secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    payload = "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
    assert signing.binance_sign(secret, payload) == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"
    params = {"symbol": "LTCBTC", "side": "BUY", "type": "LIMIT", "timeInForce": "GTC", "quantity": 1, "price": 0.1, "recvWindow": 5000, "timestamp": 1499827319559}
    assert signing.binance_query(params) == payload


def test_binance_signature_non_ascii_example():
    secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    q = signing.binance_query({"symbol": "１２３４５６", "side": "BUY", "type": "LIMIT", "timeInForce": "GTC", "quantity": 1, "price": 0.1, "recvWindow": 5000, "timestamp": 1499827319559})
    assert signing.binance_sign(secret, q) == "e1353ec6b14d888f1164ae9af8228a3dbd508bc82eb867db8ab6046442f33ef3"


# ---------------- dry_run 與請求內容 ----------------
def test_okx_demo_dry_run_builds_request_without_sending():
    req = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100", size_unit="usdt", tp="110000", sl="95000")
    out, fake, t = run(req)
    assert out.status == "dry_run_ok", out.message
    assert t.sent_writes == 0
    w = writes(t)
    assert len(w) == 1
    body = w[0].body
    assert body["instId"] == "BTC-USDT-SWAP"
    assert body["tdMode"] == "cross"
    assert body["posSide"] == "long"
    assert body["sz"] == "0.1"  # 100 USDT / (0.01 BTC * 100000) = 0.1 張
    assert body["attachAlgoOrds"][0]["tpTriggerPx"] == "110000"
    assert body["attachAlgoOrds"][0]["slTriggerPx"] == "95000"
    assert w[0].headers["x-simulated-trading"] == "1"
    printed = json.dumps(out.requests)
    assert "demo-secret" not in printed and "demo-pass" not in printed and "demo-key" not in printed
    assert w[0].headers["OK-ACCESS-SIGN"]
    assert any(r["headers"].get("OK-ACCESS-SIGN") == "***" for r in out.requests if "OK-ACCESS-SIGN" in r["headers"])


def test_okx_live_has_no_simulated_header_and_needs_guards():
    env = dict(DEMO_ENV, OKX_LIVE_API_KEY="lk", OKX_LIVE_API_SECRET="ls", OKX_LIVE_API_PASSPHRASE="lp",
               LIVE_TRADING_ENABLED="true", LIVE_MAX_ORDER_NOTIONAL_USDT="5000")
    req = OrderRequest(exchange="okx", account="live", symbol="BTC-USDT-SWAP", side="sell", size="2", size_unit="contracts")
    out, fake, t = run(req, env=env)
    assert out.status == "dry_run_ok", out.message
    w = writes(t)[0]
    assert "x-simulated-trading" not in w.headers
    assert w.body["posSide"] == "short"
    assert w.body["sz"] == "2"


def test_binance_futures_dry_run_with_tp_sl():
    env = {"BINANCE_TESTNET_API_KEY": "bk", "BINANCE_TESTNET_API_SECRET": "bs", "GITHUB_RUN_ID": "1"}
    req = OrderRequest(exchange="binance", account="demo", market="usdm", symbol="BTCUSDT", side="buy", size="0.002", size_unit="base", tp="110000", sl="90000")
    out, fake, t = run(req, env=env)
    assert out.status == "dry_run_ok", out.message
    w = writes(t)
    assert len(w) == 3
    assert w[0].url.startswith("https://testnet.binancefuture.com/")
    assert w[0].params["quantity"] == "0.002"
    assert w[0].params["signature"]
    assert w[1].url.endswith("/fapi/v1/algoOrder") and w[1].params["type"] == "TAKE_PROFIT_MARKET"
    assert w[2].params["type"] == "STOP_MARKET"
    assert w[1].params["side"] == "SELL" and w[1].params["reduceOnly"] == "true"
    rec = [r for r in out.requests if r.get("write")]
    assert all(r["params"]["signature"] == "<signature omitted>" for r in rec)
    assert all(r["headers"]["X-MBX-APIKEY"] == "***" for r in rec)
    assert "bs" not in json.dumps([r["params"] for r in rec]).replace("signature", "")


def test_binance_spot_usdt_conversion():
    env = {"BINANCE_LIVE_API_KEY": "bk", "BINANCE_LIVE_API_SECRET": "bs", "LIVE_TRADING_ENABLED": "true", "LIVE_MAX_ORDER_NOTIONAL_USDT": "1000"}
    req = OrderRequest(exchange="binance", account="live", market="spot", symbol="BTCUSDT", side="buy", size="50", size_unit="usdt", order_type="limit", price="100000")
    out, fake, t = run(req, env=env)
    assert out.status == "dry_run_ok", out.message
    w = writes(t)[0]
    assert w.url.startswith("https://api.binance.com/")
    assert w.params["quantity"] == "0.0005"
    assert w.params["type"] == "LIMIT" and w.params["price"] == "100000"


def test_binance_requires_explicit_market():
    env = {"BINANCE_TESTNET_API_KEY": "bk", "BINANCE_TESTNET_API_SECRET": "bs"}
    req = OrderRequest(exchange="binance", account="demo", symbol="BTCUSDT", side="buy", size="200")
    out, fake, t = run(req, env=env)
    assert out.status == "refused"
    assert "market" in out.message
    assert writes(t) == []


# ---------------- 驗證 ----------------
@pytest.mark.parametrize(
    "size,unit,fragment",
    [
        ("0.015", "contracts", "lotSz"),
        ("1", "usdt", "數量為 0"),
        ("0.005", "contracts", "lotSz"),
        ("1", "base", "size_unit"),
    ],
)
def test_okx_swap_size_validation(size, unit, fragment):
    req = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size=size, size_unit=unit)
    out, fake, t = run(req)
    assert out.status == "refused", out.message
    assert fragment in out.message
    assert writes(t) == []


def test_binance_min_notional():
    env = {"BINANCE_TESTNET_API_KEY": "bk", "BINANCE_TESTNET_API_SECRET": "bs"}
    req = OrderRequest(exchange="binance", account="demo", market="usdm", symbol="BTCUSDT", side="buy", size="0.0005", size_unit="base")
    out, fake, t = run(req, env=env)
    assert out.status == "refused"
    assert "stepSize" in out.message or "minQty" in out.message


def test_binance_notional_below_minimum():
    env = {"BINANCE_TESTNET_API_KEY": "bk", "BINANCE_TESTNET_API_SECRET": "bs"}
    req = OrderRequest(exchange="binance", account="demo", market="usdm", symbol="BTCUSDT", side="buy", size="0.001", size_unit="base", order_type="limit", price="50000")
    out, fake, t = run(req, env=env)
    assert out.status == "refused"
    assert "最小名目價值" in out.message


def test_tp_direction_validation():
    req = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100", tp="90000")
    out, fake, t = run(req)
    assert out.status == "refused" and "tp" in out.message


def test_limit_requires_price():
    req = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100", order_type="limit")
    out, fake, t = run(req)
    assert out.status == "refused" and "price" in out.message


# ---------------- 防護 ----------------
def test_missing_secrets_refused():
    req = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100")
    out, fake, t = run(req, env={})
    assert out.status == "refused"
    assert "OKX_API_KEY" in out.message and "OKX_API_PASSPHRASE" in out.message
    assert fake.calls == []


def test_live_refused_when_flag_unset():
    env = dict(DEMO_ENV, OKX_LIVE_API_KEY="lk", OKX_LIVE_API_SECRET="ls", OKX_LIVE_API_PASSPHRASE="lp")
    req = OrderRequest(exchange="okx", account="live", symbol="BTC-USDT-SWAP", side="buy", size="100", dry_run=False)
    out, fake, t = run(req, env=env)
    assert out.status == "refused"
    assert "LIVE_TRADING_ENABLED" in out.message
    assert fake.calls == []


def test_live_refused_when_cap_unset():
    env = dict(DEMO_ENV, OKX_LIVE_API_KEY="lk", OKX_LIVE_API_SECRET="ls", OKX_LIVE_API_PASSPHRASE="lp", LIVE_TRADING_ENABLED="true")
    req = OrderRequest(exchange="okx", account="live", symbol="BTC-USDT-SWAP", side="buy", size="100", dry_run=False)
    out, fake, t = run(req, env=env)
    assert out.status == "refused"
    assert "LIVE_MAX_ORDER_NOTIONAL_USDT" in out.message
    assert writes(t) == []


def test_live_refused_when_over_cap():
    env = dict(DEMO_ENV, OKX_LIVE_API_KEY="lk", OKX_LIVE_API_SECRET="ls", OKX_LIVE_API_PASSPHRASE="lp", LIVE_TRADING_ENABLED="true", LIVE_MAX_ORDER_NOTIONAL_USDT="50")
    req = OrderRequest(exchange="okx", account="live", symbol="BTC-USDT-SWAP", side="buy", size="100", dry_run=False)
    out, fake, t = run(req, env=env)
    assert out.status == "refused"
    assert "超過" in out.message
    assert writes(t) == []


def test_dry_run_defaults_true():
    assert OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP").dry_run is True


# ---------------- 冪等與實際送單（模擬） ----------------
def test_client_order_id_deterministic():
    a = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100")
    b = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100")
    c = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="200")
    assert make_client_order_id(a, "1") == make_client_order_id(b, "1")
    assert make_client_order_id(a, "1") != make_client_order_id(c, "1")
    assert make_client_order_id(a, "1") != make_client_order_id(a, "2")
    cid = make_client_order_id(a, "1")
    assert cid.isalnum() and len(cid) <= 32


def test_duplicate_client_order_id_not_resent():
    fake = FakeExchange({("GET", "/api/v5/trade/order"): {"http_status": 200, "data": {"code": "0", "data": [{"ordId": "777", "state": "filled"}]}}})
    req = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100", dry_run=False)
    out, fake, t = run(req, fake=fake)
    assert out.status == "duplicate_skipped"
    assert out.exchange_order_id == "777"
    assert writes(t) == []


def test_real_demo_order_records_exchange_id():
    req = OrderRequest(exchange="okx", account="demo", symbol="BTC-USDT-SWAP", side="buy", size="100", dry_run=False)
    out, fake, t = run(req)
    assert out.status == "submitted", out.message
    assert out.exchange_order_id == "999"
    assert t.sent_writes == 1


def test_log_append_jsonl(tmp_path):
    p = tmp_path / "data" / "manual_orders.jsonl"
    append_log(str(p), {"a": 1, "ts": "台北"})
    append_log(str(p), {"a": 2})
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["ts"] == "台北"
