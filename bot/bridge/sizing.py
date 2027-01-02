"""依交易所商品規格換算與驗證下單數量（Decimal，不四捨五入放大）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN
from typing import Any, Optional

from bot.bridge.errors import ValidationError


def D(x: Any) -> Decimal:
    return Decimal(str(x))


def fmt(x: Decimal) -> str:
    s = format(x.normalize(), "f")
    return "0" if s in ("-0", "") else s


def floor_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


@dataclass
class SizedOrder:
    quantity: Decimal  # 交易所原生數量：OKX 合約為張數，其餘為基礎幣數量
    unit: str  # contracts | base
    price_ref: Decimal  # 用來估算名目價值的價格（限價單用委託價，市價單用最新價）
    notional_usdt: Decimal
    checks: list[str] = field(default_factory=list)


def _positive(name: str, value: str) -> Decimal:
    try:
        v = D(value)
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"{name} 不是有效數字：{value!r}") from exc
    if v <= 0:
        raise ValidationError(f"{name} 必須大於 0，收到 {value!r}")
    return v


def size_okx(
    inst: dict[str, Any],
    inst_type: str,
    size: str,
    size_unit: str,
    price_ref: Decimal,
    side: str,
    order_type: str,
) -> SizedOrder:
    if inst.get("state") not in (None, "live"):
        raise ValidationError(f"OKX 商品 {inst.get('instId')} 狀態為 {inst.get('state')}，不可交易")
    lot = D(inst.get("lotSz") or "0")
    min_sz = D(inst.get("minSz") or "0")
    checks: list[str] = []
    raw = _positive("size", size)
    if inst_type == "SWAP":
        ct_val = D(inst.get("ctVal") or "0")
        if ct_val <= 0:
            raise ValidationError("OKX 合約規格缺少 ctVal")
        if inst.get("ctType") not in (None, "", "linear"):
            raise ValidationError("目前只支援 USDT 本位（linear）永續合約")
        per_contract = ct_val * price_ref  # 每張名目價值（USDT）
        if size_unit == "contracts":
            qty = raw
        elif size_unit == "usdt":
            qty = floor_step(raw / per_contract, lot)
            checks.append(f"以 {fmt(raw)} USDT 名目價值換算：每張 {fmt(ct_val)} {inst.get('ctValCcy')}，參考價 {fmt(price_ref)}，向下取整到 lotSz={fmt(lot)} 張")
        else:
            raise ValidationError("OKX 合約 size_unit 只能是 usdt 或 contracts")
        if lot > 0 and (qty / lot) != (qty / lot).to_integral_value():
            raise ValidationError(f"張數 {fmt(qty)} 不是 lotSz={fmt(lot)} 的整數倍")
        notional = qty * per_contract
        unit = "contracts"
    else:  # SPOT
        base_ccy = inst.get("baseCcy", "")
        quote_ccy = inst.get("quoteCcy", "")
        if quote_ccy != "USDT":
            raise ValidationError(f"目前只支援 USDT 計價現貨，{inst.get('instId')} 的計價幣是 {quote_ccy}")
        if size_unit == "base":
            qty = raw
        elif size_unit == "usdt":
            qty = floor_step(raw / price_ref, lot)
            checks.append(f"以 {fmt(raw)} USDT 換算成 {base_ccy} 數量，向下取整到 lotSz={fmt(lot)}")
        else:
            raise ValidationError("OKX 現貨 size_unit 只能是 usdt 或 base")
        if lot > 0 and (qty / lot) != (qty / lot).to_integral_value():
            raise ValidationError(f"數量 {fmt(qty)} 不是 lotSz={fmt(lot)} 的整數倍")
        notional = qty * price_ref
        unit = "base"
    if qty <= 0:
        raise ValidationError("換算後數量為 0，請提高 size")
    if min_sz > 0 and qty < min_sz:
        raise ValidationError(f"數量 {fmt(qty)} 小於最小下單量 minSz={fmt(min_sz)}")
    checks.append(f"數量 {fmt(qty)} {unit} ≥ minSz={fmt(min_sz)}；估算名目價值 {fmt(notional)} USDT")
    return SizedOrder(qty, unit, price_ref, notional, checks)


def _filters(inst: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f.get("filterType", ""): f for f in inst.get("filters", [])}


def size_binance(
    inst: dict[str, Any],
    market: str,
    size: str,
    size_unit: str,
    price_ref: Decimal,
    order_type: str,
) -> SizedOrder:
    if inst.get("status") not in (None, "TRADING"):
        raise ValidationError(f"Binance 商品 {inst.get('symbol')} 狀態為 {inst.get('status')}，不可交易")
    if inst.get("quoteAsset") not in (None, "USDT"):
        raise ValidationError(f"目前只支援 USDT 計價商品，{inst.get('symbol')} 的計價幣是 {inst.get('quoteAsset')}")
    f = _filters(inst)
    lot_key = "MARKET_LOT_SIZE" if order_type == "market" and "MARKET_LOT_SIZE" in f else "LOT_SIZE"
    lot = f.get(lot_key) or f.get("LOT_SIZE") or {}
    step = D(lot.get("stepSize") or "0")
    min_qty = D(lot.get("minQty") or "0")
    raw = _positive("size", size)
    checks: list[str] = []
    if size_unit in ("base", "contracts"):
        qty = raw
        if size_unit == "contracts":
            checks.append("Binance 數量單位為基礎幣數量（contracts 視同 base）")
    elif size_unit == "usdt":
        qty = floor_step(raw / price_ref, step)
        checks.append(f"以 {fmt(raw)} USDT 換算成基礎幣數量，向下取整到 stepSize={fmt(step)}")
    else:
        raise ValidationError("size_unit 只能是 usdt、base 或 contracts")
    if step > 0 and (qty / step) != (qty / step).to_integral_value():
        raise ValidationError(f"數量 {fmt(qty)} 不是 stepSize={fmt(step)} 的整數倍")
    if qty <= 0:
        raise ValidationError("換算後數量為 0，請提高 size")
    if min_qty > 0 and qty < min_qty:
        raise ValidationError(f"數量 {fmt(qty)} 小於最小下單量 minQty={fmt(min_qty)}")
    notional = qty * price_ref
    mn = f.get("NOTIONAL") or f.get("MIN_NOTIONAL")
    if mn:
        min_notional = D(mn.get("minNotional") or mn.get("notional") or "0")
        if min_notional > 0 and notional < min_notional:
            raise ValidationError(f"名目價值 {fmt(notional)} USDT 小於最小名目價值 {fmt(min_notional)} USDT")
        checks.append(f"名目價值 {fmt(notional)} USDT ≥ 最小名目價值 {fmt(min_notional)} USDT")
    checks.append(f"數量 {fmt(qty)} ≥ minQty={fmt(min_qty)}")
    return SizedOrder(qty, "base", price_ref, notional, checks)


def check_tick(price: Decimal, tick: Optional[str], label: str) -> None:
    if not tick:
        return
    t = D(tick)
    if t > 0 and (price / t) != (price / t).to_integral_value():
        raise ValidationError(f"{label} {fmt(price)} 不是價格最小單位 {fmt(t)} 的整數倍")
