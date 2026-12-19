"""Native OKX V2 market data fetcher (SWAP Top 40, SPOT Top 10, 4H klines, and Funding History)."""

from __future__ import annotations

import bisect
import logging
import math
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from bot.okx_client import OKXAPIError, OKXClient

logger = logging.getLogger(__name__)

FOUR_H_MS = 4 * 3600 * 1000
DAY_MS = 86400 * 1000
WEEK_MS = 7 * DAY_MS

STABLECOIN_BASES = frozenset(
    {
        "USDT",
        "USDC",
        "BUSD",
        "FDUSD",
        "TUSD",
        "USDP",
        "DAI",
        "USDE",
        "USD1",
        "USDD",
        "PYUSD",
        "RLUSD",
        "USDG",
        "EUR",
        "AEUR",
        "EURI",
        "EURT",
        "USTC",
        "UST",
        "BFUSD",
        "XUSD",
        "PAXG",
        "XAUT",
    }
)


class FundingSeries:
    """Exact funding rate history matching V2 Phase 4 / Phase 8 / Phase 10 semantics."""

    __slots__ = ("times", "rates", "dt_hours", "prefix_sum")

    def __init__(self, times_arr: list[int], rates_arr: list[float]) -> None:
        pairs = sorted(
            zip((int(t) for t in times_arr), (float(r) for r in rates_arr)),
            key=lambda x: x[0],
        )
        dedup_t: list[int] = []
        dedup_r: list[float] = []
        for t, r in pairs:
            if dedup_t and dedup_t[-1] == t:
                dedup_r[-1] = r
            else:
                dedup_t.append(t)
                dedup_r.append(r)

        self.times = dedup_t
        self.rates = dedup_r
        dt_h: list[float] = []
        ps = [0.0]
        acc = 0.0
        for i, (t, r) in enumerate(zip(self.times, self.rates)):
            acc += r
            ps.append(acc)
            if i == 0:
                dt_h.append(8.0)
            else:
                raw_h = (t - self.times[i - 1]) / 3600000.0
                if raw_h <= 1.5:
                    dt_h.append(1.0)
                elif raw_h <= 2.5:
                    dt_h.append(2.0)
                elif raw_h <= 5.0:
                    dt_h.append(4.0)
                else:
                    dt_h.append(8.0)
        self.dt_hours = dt_h
        self.prefix_sum = ps

    def events_in_window(self, start_excl_ms: int, end_incl_ms: int) -> list[tuple[int, float, float]]:
        lo = bisect.bisect_right(self.times, start_excl_ms)
        hi = bisect.bisect_right(self.times, end_incl_ms)
        return [(self.times[k], self.rates[k], self.dt_hours[k]) for k in range(lo, hi)]

    def sum_and_count_in_window(self, start_excl_ms: int, end_incl_ms: int) -> tuple[float, int]:
        lo = bisect.bisect_right(self.times, start_excl_ms)
        hi = bisect.bisect_right(self.times, end_incl_ms)
        if hi <= lo:
            return 0.0, 0
        return self.prefix_sum[hi] - self.prefix_sum[lo], hi - lo

    def latest_rate_at_or_before(
        self, ts_ms: int, max_age_ms: int = DAY_MS
    ) -> tuple[Optional[int], Optional[float]]:
        hi = bisect.bisect_right(self.times, ts_ms)
        if hi == 0:
            return None, None
        t_last = self.times[hi - 1]
        if ts_ms - t_last > max_age_ms:
            return None, None
        return t_last, self.rates[hi - 1]

    def is_1h_or_extreme_in_window(
        self,
        start_excl_ms: int,
        end_incl_ms: int,
        abs_rate_thresh: float = 0.005,
    ) -> tuple[bool, bool, bool]:
        """True if within (start_excl_ms, end_incl_ms]:
        - Any consecutive settlement interval <= 1.5h (1h funding), OR
        - Any single funding rate |rate| >= abs_rate_thresh (0.5%).
        """
        lo = bisect.bisect_right(self.times, start_excl_ms)
        hi = bisect.bisect_right(self.times, end_incl_ms)
        if hi <= lo:
            return False, False, False
        has_1h = False
        has_extreme = False
        for k in range(lo, hi):
            if abs(self.rates[k]) >= abs_rate_thresh:
                has_extreme = True
            if k > lo and (self.times[k] - self.times[k - 1]) <= 5400 * 1000:
                has_1h = True
        return (has_1h or has_extreme), has_1h, has_extreme


class KlineSeries4h:
    """Closed 4H OHLC series matching V2 Phase 4 / Phase 8 / Phase 10 math (pure Python)."""

    __slots__ = ("sym", "ts", "o", "h", "l", "c", "ts_to_idx", "first_ts", "last_ts")

    def __init__(
        self,
        sym: str,
        ts: list[int],
        o: list[float],
        h: list[float],
        l: list[float],
        c: list[float],
    ) -> None:
        self.sym = sym
        self.ts = [int(x) for x in ts]
        self.o = [float(x) for x in o]
        self.h = [float(x) for x in h]
        self.l = [float(x) for x in l]
        self.c = [float(x) for x in c]
        self.first_ts = self.ts[0] if self.ts else 0
        self.last_ts = self.ts[-1] if self.ts else 0
        self.ts_to_idx = {t: i for i, t in enumerate(self.ts)}

    def has_bar(self, ts_ms: int) -> bool:
        return int(ts_ms) in self.ts_to_idx

    def latest_close(self) -> Optional[float]:
        if not self.c:
            return None
        return float(self.c[-1])

    def get_ohlc(self, ts_ms: int) -> tuple[float, float, float, float, bool]:
        idx = self.ts_to_idx.get(int(ts_ms))
        if idx is not None:
            return self.o[idx], self.h[idx], self.l[idx], self.c[idx], True
        if not self.ts:
            return 0.0, 0.0, 0.0, 0.0, False
        pos = bisect.bisect_right(self.ts, int(ts_ms)) - 1
        px = self.c[max(0, pos)]
        return px, px, px, px, False

    def bars_after(self, after_excl_ms: int) -> list[tuple[int, float, float, float, float]]:
        if not self.ts:
            return []
        idx = bisect.bisect_right(self.ts, int(after_excl_ms))
        return [
            (self.ts[i], self.o[i], self.h[i], self.l[i], self.c[i])
            for i in range(idx, len(self.ts))
        ]

    def ret_and_vol(self, sig_ts_ms: int, n_bars: int) -> tuple[Optional[float], Optional[float]]:
        """Exact Phase 4 n_bars (4h) total return and realized vol using bars <= sig_ts_ms."""
        idx = self.ts_to_idx.get(int(sig_ts_ms))
        if idx is None or idx < n_bars:
            return None, None
        prev_ts = int(sig_ts_ms) - n_bars * FOUR_H_MS
        prev_idx = self.ts_to_idx.get(prev_ts)
        if prev_idx is None:
            return None, None
        c_now = self.c[idx]
        c_prev = self.c[prev_idx]
        if c_prev <= 0 or c_now <= 0:
            return None, None
        ret = c_now / c_prev - 1.0
        closes = self.c[prev_idx : idx + 1]
        if len(closes) >= 10:
            lrets = [
                math.log(closes[i] / closes[i - 1])
                for i in range(1, len(closes))
                if closes[i] > 0 and closes[i - 1] > 0
            ]
            if len(lrets) < 2:
                return ret, None
            vol = statistics.stdev(lrets) * math.sqrt(float(n_bars))
        else:
            vol = None
        return ret, vol

    def ma_daily_and_vol28(
        self, sig_ts_ms: int, ma_days: int = 50
    ) -> tuple[Optional[float], Optional[float], Optional[float]]:
        """Exact Phase 8 / Phase 10 50-day daily-sampled MA and 28-day realized vol."""
        idx = self.ts_to_idx.get(int(sig_ts_ms))
        need_bars = (ma_days - 1) * 6
        if idx is None or idx < max(need_bars, 168):
            return None, None, None
        if int(sig_ts_ms) - self.ts[idx - need_bars] > (need_bars + 3) * FOUR_H_MS:
            return None, None, None
        c_now = self.c[idx]
        if c_now <= 0:
            return None, None, None
        sample_closes = [self.c[idx - k * 6] for k in range(ma_days)]
        ma_val = sum(sample_closes) / float(ma_days)
        _, v28 = self.ret_and_vol(sig_ts_ms, 168)
        if v28 is None or v28 < 1e-6:
            return None, None, None
        return c_now, ma_val, v28


@dataclass
class SymbolMarketBundle:
    """Bundled OKX market data for a single crypto base coin (SWAP + optional SPOT + Funding)."""

    symbol: str  # OKX SWAP instId e.g. "BTC-USDT-SWAP"
    base_ccy: str  # e.g. "BTC"
    quote_volume_24h: float
    onboard_ts_ms: int  # SWAP listTime
    perp_klines: KlineSeries4h
    perp_price: float
    funding: FundingSeries
    swap_meta: dict[str, Any] = field(default_factory=dict)
    spot_symbol: Optional[str] = None  # e.g. "BTC-USDT"
    spot_klines: Optional[KlineSeries4h] = None
    spot_price: Optional[float] = None
    spot_volume_24h: float = 0.0
    spot_onboard_ts_ms: int = 0
    spot_meta: dict[str, Any] = field(default_factory=dict)

    def days_listed(self, now_ms: int) -> float:
        """Veteran age in days. If both SWAP and SPOT exist, require both listed for min days."""
        ts_list = [t for t in (self.onboard_ts_ms, self.spot_onboard_ts_ms) if t > 0]
        if ts_list:
            newest_list = max(ts_list)
            return max(0.0, (now_ms - newest_list) / float(DAY_MS))
        if self.perp_klines.first_ts > 0:
            return max(0.0, (now_ms - self.perp_klines.first_ts) / float(DAY_MS))
        return 0.0


def _extract_swap_meta(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "instId": str(item.get("instId") or ""),
        "ctVal": float(item.get("ctVal") or 1.0),
        "lotSz": float(item.get("lotSz") or 1.0),
        "minSz": float(item.get("minSz") or 1.0),
        "tickSz": float(item.get("tickSz") or 0.0001),
        "listTime": int(item.get("listTime") or 0),
        "lever": float(item.get("lever") or 5.0),
        "maxMktSz": float(item.get("maxMktSz") or 0.0),
        "instCategory": str(item.get("instCategory") or "1"),
    }


def _extract_spot_meta(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "instId": str(item.get("instId") or ""),
        "baseCcy": str(item.get("baseCcy") or ""),
        "quoteCcy": str(item.get("quoteCcy") or ""),
        "lotSz": float(item.get("lotSz") or 0.000001),
        "minSz": float(item.get("minSz") or 0.000001),
        "tickSz": float(item.get("tickSz") or 0.0001),
        "listTime": int(item.get("listTime") or 0),
        "maxMktSz": float(item.get("maxMktSz") or 0.0),
    }


def _is_crypto_usdt_swap(item: dict[str, Any]) -> bool:
    inst_id = str(item.get("instId") or "")
    if not (
        item.get("settleCcy") == "USDT"
        and item.get("ctType") == "linear"
        and item.get("state") == "live"
        and inst_id.endswith("-USDT-SWAP")
    ):
        return False
    # OKX instCategory: "1" = Crypto, "3" = Stocks, "4" = Commodities/Metals
    cat = str(item.get("instCategory") or "1").strip()
    if cat != "1":
        return False
    base = inst_id.split("-")[0].upper()
    if base in STABLECOIN_BASES:
        return False
    return True


def _is_crypto_usdt_spot(item: dict[str, Any]) -> bool:
    inst_id = str(item.get("instId") or "")
    if not (
        item.get("quoteCcy") == "USDT"
        and item.get("state") == "live"
        and inst_id.endswith("-USDT")
    ):
        return False
    base = str(item.get("baseCcy") or inst_id.split("-")[0]).upper()
    if base in STABLECOIN_BASES:
        return False
    return True


class OKXMarketDataFetcher:
    """Fetches native OKX SWAP/SPOT instruments, tickers, 4H candles, and funding history."""

    def __init__(self, client: OKXClient, max_workers: int = 4) -> None:
        self.client = client
        self.max_workers = max_workers

    def fetch_klines_4h(self, inst_id: str, limit: int = 380) -> KlineSeries4h:
        """Fetch closed 4H candles from OKX (using /market/candles + /history-candles fallback)."""
        by_ts: dict[int, tuple[float, float, float, float]] = {}
        after: Optional[str] = None
        use_history = False

        for _ in range(4):
            batch_lim = min(300, max(100, limit - len(by_ts) + 20))
            try:
                if not use_history:
                    rows = self.client.get_candles(inst_id, "4H", limit=batch_lim, after=after)
                else:
                    rows = self.client.get_history_candles(inst_id, "4H", limit=batch_lim, after=after)
            except OKXAPIError:
                if not use_history:
                    use_history = True
                    continue
                break

            if not rows:
                if not use_history and after is not None:
                    use_history = True
                    continue
                break

            oldest_ts_str: Optional[str] = None
            for row in rows:
                if len(row) < 9:
                    continue
                oldest_ts_str = str(row[0])
                # Only keep confirmed (closed) 4H bars
                if str(row[8]) != "1":
                    continue
                ts = int(row[0])
                by_ts[ts] = (float(row[1]), float(row[2]), float(row[3]), float(row[4]))

            if len(by_ts) >= limit:
                break
            if oldest_ts_str is None or oldest_ts_str == after:
                if not use_history:
                    use_history = True
                    continue
                break
            after = oldest_ts_str
            if len(rows) < batch_lim and not use_history:
                use_history = True

        ordered_ts = sorted(by_ts.keys())[-limit:]
        return KlineSeries4h(
            sym=inst_id,
            ts=ordered_ts,
            o=[by_ts[t][0] for t in ordered_ts],
            h=[by_ts[t][1] for t in ordered_ts],
            l=[by_ts[t][2] for t in ordered_ts],
            c=[by_ts[t][3] for t in ordered_ts],
        )

    def fetch_funding_history(
        self,
        inst_id: str,
        start_ms: int,
        end_ms: int,
    ) -> FundingSeries:
        """Fetch OKX SWAP funding rate history covering [start_ms, end_ms]."""
        times: list[int] = []
        rates: list[float] = []
        after: Optional[str] = None

        for _ in range(3):
            try:
                rows = self.client.get_funding_rate_history(inst_id, limit=100, after=after)
            except OKXAPIError:
                break
            if not rows:
                break

            oldest_ft: Optional[int] = None
            for r in rows:
                ft = int(r.get("fundingTime") or 0)
                if ft <= 0:
                    continue
                if oldest_ft is None or ft < oldest_ft:
                    oldest_ft = ft
                if ft > end_ms:
                    continue
                raw_rate = r.get("realizedRate")
                if raw_rate in (None, ""):
                    raw_rate = r.get("fundingRate")
                if raw_rate in (None, ""):
                    continue
                # Normalize tiny ms jitter to nearest second
                ft_norm = int(round(ft / 1000.0) * 1000)
                times.append(ft_norm)
                rates.append(float(raw_rate))

            if oldest_ft is None or oldest_ft <= start_ms or len(rows) < 100:
                break
            after = str(oldest_ft)

        return FundingSeries(times, rates)

    def build_market_snapshot(
        self,
        top_n: int = 40,
        spot_top_n: int = 10,
        extra_swap_symbols: Optional[set[str]] = None,
        extra_spot_symbols: Optional[set[str]] = None,
        kline_limit: int = 380,
        funding_lookback_days: int = 10,
        now_utc: Optional[datetime] = None,
        public_only: bool = False,
    ) -> dict[str, Any]:
        """Build complete OKX native snapshot for Engine 1 (Top 40 SWAP) and Engine 2 (Top 10 Spot + Veteran Carry)."""
        now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        latest_closed_bar_ts = ((now_ms // FOUR_H_MS) - 1) * FOUR_H_MS

        pub_swaps = self.client.get_instruments("SWAP")
        pub_spots = self.client.get_instruments("SPOT")
        swap_tickers = self.client.get_tickers("SWAP")
        spot_tickers = self.client.get_tickers("SPOT")

        # Intersect with Demo account tradable instruments when private credentials are available
        demo_swap_ids: Optional[set[str]] = None
        demo_spot_ids: Optional[set[str]] = None
        if not public_only and self.client.api_key and self.client.api_secret and self.client.api_passphrase:
            try:
                acc_swaps = self.client.get_account_instruments("SWAP")
                demo_swap_ids = {
                    str(x.get("instId") or "")
                    for x in acc_swaps
                    if _is_crypto_usdt_swap(x)
                }
            except OKXAPIError as exc:
                logger.warning("讀取模擬盤可交易 SWAP 清單失敗，改用公開清單：%s", exc)
            try:
                acc_spots = self.client.get_account_instruments("SPOT")
                demo_spot_ids = {
                    str(x.get("instId") or "")
                    for x in acc_spots
                    if _is_crypto_usdt_spot(x)
                }
            except OKXAPIError as exc:
                logger.warning("讀取模擬盤可交易 SPOT 清單失敗，改用公開清單：%s", exc)

        swap_meta_map: dict[str, dict[str, Any]] = {}
        for item in pub_swaps:
            if not _is_crypto_usdt_swap(item):
                continue
            inst_id = str(item["instId"])
            if demo_swap_ids is not None and inst_id not in demo_swap_ids:
                continue
            swap_meta_map[inst_id] = _extract_swap_meta(item)

        spot_meta_map: dict[str, dict[str, Any]] = {}
        for item in pub_spots:
            if not _is_crypto_usdt_spot(item):
                continue
            inst_id = str(item["instId"])
            if demo_spot_ids is not None and inst_id not in demo_spot_ids:
                continue
            spot_meta_map[inst_id] = _extract_spot_meta(item)

        # SWAP tickers: volCcy24h is base coin, so USDT quote volume = volCcy24h * last
        swap_px_map: dict[str, float] = {}
        swap_vol_usdt: dict[str, float] = {}
        for t in swap_tickers:
            inst_id = str(t.get("instId") or "")
            try:
                px = float(t.get("last") or 0.0)
                v_ccy = float(t.get("volCcy24h") or 0.0)
            except (TypeError, ValueError):
                continue
            if inst_id and px > 0:
                swap_px_map[inst_id] = px
                swap_vol_usdt[inst_id] = v_ccy * px

        # SPOT tickers: volCcy24h is quote currency (USDT)
        spot_px_map: dict[str, float] = {}
        spot_vol_usdt: dict[str, float] = {}
        for t in spot_tickers:
            inst_id = str(t.get("instId") or "")
            try:
                px = float(t.get("last") or 0.0)
                v_quote = float(t.get("volCcy24h") or 0.0)
            except (TypeError, ValueError):
                continue
            if inst_id and px > 0:
                spot_px_map[inst_id] = px
                spot_vol_usdt[inst_id] = v_quote

        # Rank SWAPs by 24h USDT volume (keeping BTC-USDT-SWAP, ETH-USDT-SWAP at top matching Phase 4/8)
        pinned_swaps = [
            s for s in ("BTC-USDT-SWAP", "ETH-USDT-SWAP")
            if s in swap_meta_map and s in swap_px_map
        ]
        other_swaps = sorted(
            [
                (s, swap_vol_usdt.get(s, 0.0))
                for s in swap_meta_map
                if s in swap_px_map and s not in ("BTC-USDT-SWAP", "ETH-USDT-SWAP")
            ],
            key=lambda x: (-x[1], x[0]),
        )
        ranked_swaps = pinned_swaps + [s for s, _ in other_swaps]
        pool_top40 = ranked_swaps[:top_n]

        # Spot Top candidates: ranked by SWAP/Spot liquidity with active live OKX Spot (BTC/ETH first)
        spot_candidates_swap_ids: list[str] = []
        for swap_id in ranked_swaps:
            base = swap_id.split("-")[0]
            spot_id = f"{base}-USDT"
            if spot_id in spot_meta_map and spot_id in spot_px_map:
                spot_candidates_swap_ids.append(swap_id)
                if len(spot_candidates_swap_ids) >= max(spot_top_n + 5, 15):
                    break

        # Also map any extra held spot symbols (e.g. "BTC-USDT") back to swap_id ("BTC-USDT-SWAP")
        extra_swaps: set[str] = set(extra_swap_symbols or ())
        for sp in (extra_spot_symbols or ()):
            if sp.endswith("-USDT"):
                extra_swaps.add(f"{sp}-SWAP")

        fetch_swap_ids = sorted(
            (set(pool_top40) | set(spot_candidates_swap_ids) | extra_swaps)
            & set(swap_meta_map.keys())
            & set(swap_px_map.keys())
        )
        spot_kline_targets = set(spot_candidates_swap_ids) | {
            f"{sp}-SWAP" for sp in (extra_spot_symbols or ()) if sp.endswith("-USDT")
        }

        funding_start_ms = now_ms - funding_lookback_days * DAY_MS

        def _load_one(swap_id: str) -> Optional[SymbolMarketBundle]:
            try:
                base = swap_id.split("-")[0]
                spot_id = f"{base}-USDT"
                has_spot = spot_id in spot_meta_map and spot_id in spot_px_map

                perp_ks = self.fetch_klines_4h(swap_id, limit=kline_limit)
                fund = self.fetch_funding_history(swap_id, funding_start_ms, now_ms)

                spot_ks: Optional[KlineSeries4h] = None
                if has_spot and swap_id in spot_kline_targets:
                    spot_ks = self.fetch_klines_4h(spot_id, limit=kline_limit)

                return SymbolMarketBundle(
                    symbol=swap_id,
                    base_ccy=base,
                    quote_volume_24h=float(swap_vol_usdt.get(swap_id, 0.0)),
                    onboard_ts_ms=int(swap_meta_map[swap_id]["listTime"]),
                    perp_klines=perp_ks,
                    perp_price=float(swap_px_map[swap_id]),
                    funding=fund,
                    swap_meta=swap_meta_map[swap_id],
                    spot_symbol=spot_id if has_spot else None,
                    spot_klines=spot_ks,
                    spot_price=float(spot_px_map[spot_id]) if has_spot else None,
                    spot_volume_24h=float(spot_vol_usdt.get(spot_id, 0.0)) if has_spot else 0.0,
                    spot_onboard_ts_ms=int(spot_meta_map[spot_id]["listTime"]) if has_spot else 0,
                    spot_meta=spot_meta_map[spot_id] if has_spot else {},
                )
            except Exception as exc:
                logger.warning("抓取 %s 市場資料失敗：%s", swap_id, exc)
                return None

        bundles: dict[str, SymbolMarketBundle] = {}
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futs = {ex.submit(_load_one, s): s for s in fetch_swap_ids}
            for fut in as_completed(futs):
                b = fut.result()
                if b is not None:
                    bundles[b.symbol] = b

        return {
            "now_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "now_ms": now_ms,
            "latest_closed_bar_ts": latest_closed_bar_ts,
            "ranked_swap_symbols": ranked_swaps,
            "pool_top40": [s for s in pool_top40 if s in bundles],
            "spot_top_candidates": [s for s in spot_candidates_swap_ids if s in bundles],
            "swap_prices": swap_px_map,
            "spot_prices": spot_px_map,
            "swap_meta": swap_meta_map,
            "spot_meta": spot_meta_map,
            "bundles": bundles,
        }
