"""Position sizing, OKX contract/spot precision conversion, and stop-loss rounding."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Any, Optional


@dataclass(frozen=True)
class ExistingPositionRisk:
    strategy: str
    inst_id: str
    pos_side: str  # "long" or "short"
    notional: float
    planned_risk: float


@dataclass(frozen=True)
class SizingResult:
    approved: bool
    sz: float = 0.0
    notional: float = 0.0
    planned_risk: float = 0.0
    leverage: int = 5
    reason: str = ""


def round_size_to_lot(raw_sz: float, lot_sz: float) -> float:
    """Floor contract or spot size to an exact multiple of lot_sz."""
    if raw_sz <= 0 or lot_sz <= 0 or math.isnan(raw_sz) or math.isinf(raw_sz):
        return 0.0
    d_raw = Decimal(f"{raw_sz:.12f}")
    d_lot = Decimal(f"{lot_sz:.12f}").normalize()
    if d_lot <= 0:
        return 0.0
    units = (d_raw / d_lot).to_integral_value(rounding=ROUND_DOWN)
    return float(units * d_lot)


def round_price_to_tick(price: float, tick_sz: float, direction: str) -> float:
    """Round stop-loss price to tickSz: long SL floors, short SL ceils."""
    if price <= 0 or tick_sz <= 0 or math.isnan(price) or math.isinf(price):
        return price
    d_px = Decimal(f"{price:.12f}")
    d_tick = Decimal(f"{tick_sz:.12f}").normalize()
    if d_tick <= 0:
        return price
    rounding = ROUND_DOWN if direction == "long" else ROUND_UP
    units = (d_px / d_tick).to_integral_value(rounding=rounding)
    return float(units * d_tick)


def format_price_str(price: float) -> str:
    """Format price as fixed-point decimal string (never scientific notation like 6.87e-07)."""
    d = Decimal(f"{price:.12f}").normalize()
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def format_size_str(sz: float) -> str:
    """Format OKX order size as clean fixed-point decimal string (no scientific notation)."""
    if sz <= 0 or math.isnan(sz) or math.isinf(sz):
        return "0"
    d = Decimal(f"{sz:.10f}").normalize()
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def notional_to_swap_contracts(
    notional_usdt: float,
    price: float,
    ct_val: float,
    lot_sz: float,
    min_sz: float,
    max_mkt_sz: Optional[float] = None,
) -> tuple[float, float]:
    """Convert target USDT notional into OKX linear SWAP contracts respecting ctVal/lotSz/minSz.

    Returns (contracts, actual_notional_usdt). Returns (0.0, 0.0) if below minSz.
    """
    if (
        notional_usdt <= 0
        or price <= 0
        or ct_val <= 0
        or lot_sz <= 0
        or math.isnan(notional_usdt)
        or math.isnan(price)
    ):
        return 0.0, 0.0

    raw_contracts = notional_usdt / (price * ct_val)
    if max_mkt_sz is not None and max_mkt_sz > 0:
        raw_contracts = min(raw_contracts, float(max_mkt_sz))

    contracts = round_size_to_lot(raw_contracts, lot_sz)
    if contracts < min_sz or contracts <= 0:
        return 0.0, 0.0
    actual_notional = contracts * price * ct_val
    return contracts, actual_notional


def notional_to_spot_qty(
    notional_usdt: float,
    price: float,
    lot_sz: float,
    min_sz: float,
    min_notional_usdt: float = 5.0,
) -> tuple[float, float]:
    """Convert target USDT notional into OKX SPOT base quantity respecting lotSz/minSz.

    Returns (base_qty, actual_notional_usdt). Returns (0.0, 0.0) if below minSz or min_notional.
    """
    if (
        notional_usdt <= 0
        or price <= 0
        or lot_sz <= 0
        or math.isnan(notional_usdt)
        or math.isnan(price)
    ):
        return 0.0, 0.0

    raw_qty = notional_usdt / price
    qty = round_size_to_lot(raw_qty, lot_sz)
    if qty < min_sz or qty <= 0:
        return 0.0, 0.0
    actual_notional = qty * price
    if actual_notional < min_notional_usdt:
        return 0.0, 0.0
    return qty, actual_notional


def calc_short_stop_loss_price(
    entry_price: float,
    tick_sz: float,
    stop_loss_pct: float = 0.35,
) -> float:
    """Calculate Engine 1 SHORT hard stop-loss trigger price: entry * (1 + 0.35), rounded UP to tickSz."""
    if entry_price <= 0:
        return 0.0
    raw_sl = entry_price * (1.0 + stop_loss_pct)
    return round_price_to_tick(raw_sl, tick_sz, "short")


def calc_carry_matched_sizes(
    notional_usdt: float,
    spot_px: float,
    perp_px: float,
    spot_meta: dict[str, Any],
    swap_meta: dict[str, Any],
    min_notional_usdt: float = 10.0,
) -> tuple[float, float, float]:
    """Compute matched (spot_qty, swap_contracts, matched_spot_notional) for a delta-neutral Carry leg.

    SWAP contracts are rounded first (usually coarser granularity via ctVal * lotSz),
    then Spot base qty is matched to `swap_contracts * ctVal` floored to Spot lotSz.
    """
    if notional_usdt < min_notional_usdt or spot_px <= 0 or perp_px <= 0:
        return 0.0, 0.0, 0.0

    ct_val = float(swap_meta.get("ctVal") or 1.0)
    swap_lot = float(swap_meta.get("lotSz") or 1.0)
    swap_min = float(swap_meta.get("minSz") or 1.0)
    swap_max_mkt = float(swap_meta.get("maxMktSz") or 0.0) or None

    spot_lot = float(spot_meta.get("lotSz") or 0.000001)
    spot_min = float(spot_meta.get("minSz") or 0.000001)

    # Size by the higher of spot_px / perp_px so neither leg exceeds target notional
    ref_px = max(spot_px, perp_px)
    swap_sz, _ = notional_to_swap_contracts(
        notional_usdt=notional_usdt,
        price=ref_px,
        ct_val=ct_val,
        lot_sz=swap_lot,
        min_sz=swap_min,
        max_mkt_sz=swap_max_mkt,
    )
    if swap_sz <= 0:
        return 0.0, 0.0, 0.0

    base_qty_from_swap = swap_sz * ct_val
    spot_qty = round_size_to_lot(base_qty_from_swap, spot_lot)
    if spot_qty < spot_min or spot_qty <= 0:
        return 0.0, 0.0, 0.0

    spot_notl = spot_qty * spot_px
    perp_notl = swap_sz * ct_val * perp_px
    if spot_notl < min_notional_usdt or perp_notl < min_notional_usdt:
        return 0.0, 0.0, 0.0

    # Ensure leg mismatch is well within delta tolerance (< 10%)
    if abs(perp_notl - spot_notl) / max(spot_notl, 1e-9) > 0.10:
        return 0.0, 0.0, 0.0

    return spot_qty, swap_sz, spot_notl


def get_leverage_cap(
    inst_id: str,
    btc_eth_lev: int = 5,
    default_lev: int = 3,
    inst_max_lever: Optional[float] = None,
) -> int:
    """Return safe cross leverage capped by exchange instrument max leverage."""
    target = btc_eth_lev if (inst_id.startswith("BTC-") or inst_id.startswith("ETH-")) else default_lev
    if inst_max_lever is not None and inst_max_lever >= 1.0:
        target = min(target, int(inst_max_lever))
    return max(1, target)
