"""Cross-sectional opportunity state: concentration, rotation, dispersion."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Tuple, Optional, Mapping
from dataclasses import dataclass
import math
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CrossSectionalState:
    as_of: date
    top_decile_return_share: Optional[float]
    herfindahl_index: Optional[float]
    return_dispersion_20d: Optional[float]
    dispersion_percentile: Optional[float]
    sector_relative_strength_shift: Optional[float]
    n_securities: int
    data_quality_flag: str

    def __post_init__(self) -> None:
        if type(self.as_of) is not date:
            raise TypeError("as_of must be a datetime.date")
        if isinstance(self.n_securities, bool) or not isinstance(self.n_securities, int) or self.n_securities < 0:
            raise ValueError("n_securities must be a non-negative integer")
        if not isinstance(self.data_quality_flag, str) or not self.data_quality_flag.strip():
            raise ValueError("data_quality_flag must be non-empty")
        for name, value in (
            ("top_decile_return_share", self.top_decile_return_share),
            ("herfindahl_index", self.herfindahl_index),
            ("dispersion_percentile", self.dispersion_percentile),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or not 0 <= value <= 1
            ):
                raise ValueError(f"{name} must be finite and in [0, 1], or None")
        if self.return_dispersion_20d is not None and (
            isinstance(self.return_dispersion_20d, bool)
            or not isinstance(self.return_dispersion_20d, (int, float))
            or not math.isfinite(float(self.return_dispersion_20d))
            or self.return_dispersion_20d < 0
        ):
            raise ValueError("return_dispersion_20d must be finite and non-negative, or None")
        if self.sector_relative_strength_shift is not None and (
            isinstance(self.sector_relative_strength_shift, bool)
            or not isinstance(self.sector_relative_strength_shift, (int, float))
            or not math.isfinite(float(self.sector_relative_strength_shift))
            or not 0 <= self.sector_relative_strength_shift <= 2
        ):
            raise ValueError("sector_relative_strength_shift must be finite and in [0, 2], or None")


def compute_cross_sectional_state(
    adjusted_prices: Mapping[str, List[Tuple[date, Decimal]]],
    as_of: date,
    sector_map: Optional[Mapping[str, str]] = None,
    min_securities: int = 20,
) -> CrossSectionalState:
    if type(as_of) is not date:
        raise TypeError("as_of must be a datetime.date")
    if isinstance(min_securities, bool) or not isinstance(min_securities, int) or min_securities < 2:
        raise ValueError("min_securities must be an integer of at least 2")
    if not isinstance(adjusted_prices, Mapping):
        raise TypeError("adjusted_prices must be a mapping")
    if sector_map is not None:
        if not isinstance(sector_map, Mapping):
            raise TypeError("sector_map must be a mapping or None")
        if set(sector_map) != set(adjusted_prices):
            raise ValueError("sector_map must classify every supplied instrument exactly")
        if any(
            not isinstance(symbol, str) or not symbol.strip()
            or not isinstance(sector, str) or not sector.strip()
            for symbol, sector in sector_map.items()
        ):
            raise ValueError("sector_map must map non-empty symbols to non-empty sector labels")

    returns_20d: Dict[str, float] = {}
    for sym, series in adjusted_prices.items():
        if not isinstance(sym, str) or not sym.strip():
            raise ValueError("adjusted price history symbols must be non-empty strings")
        if not isinstance(series, (tuple, list)):
            raise TypeError(f"price history for {sym} must be a tuple or list")
        avail = []
        previous_date = None
        for observation in series:
            if not isinstance(observation, (tuple, list)) or len(observation) != 2:
                raise ValueError(f"price history for {sym} must contain (date, Decimal) pairs")
            session_date, price = observation
            if type(session_date) is not date:
                raise TypeError(f"price history dates for {sym} must be datetime.date values")
            if previous_date is not None and session_date <= previous_date:
                raise ValueError(
                    f"price history for {sym} must be strictly increasing and unique"
                )
            previous_date = session_date
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError(f"adjusted prices for {sym} must be positive finite Decimals")
            if session_date <= as_of:
                avail.append((session_date, price))
        if len(avail) < 21:
            continue
        closes = [float(price) for _, price in avail]
        if any(not math.isfinite(value) or value <= 0 for value in closes):
            raise ValueError(f"adjusted price history for {sym} is outside finite numeric range")
        r = (closes[-1] - closes[-21]) / closes[-21]
        if not math.isfinite(r):
            raise ValueError(f"20-session return for {sym} is not finite")
        returns_20d[sym] = r

    n = len(returns_20d)
    quality = "ok" if n >= min_securities else ("sparse" if n >= 5 else "insufficient")
    vals = list(returns_20d.values())
    if n:
        abs_vals = [abs(value) for value in vals]
        total_abs = sum(abs_vals)
        sorted_abs = sorted(abs_vals, reverse=True)
        top_n = max(n // 10, 1)
        top_share = sum(sorted_abs[:top_n]) / total_abs if total_abs > 0 else None
        hhi = sum((value / total_abs) ** 2 for value in abs_vals) if total_abs > 0 else None
    else:
        top_share = None
        hhi = None

    if n >= 2:
        mean_r = sum(vals) / n
        disp = math.sqrt(sum((value - mean_r) ** 2 for value in vals) / (n - 1))
    else:
        disp = None

    rot_shift = (
        _compute_rotation_shift(adjusted_prices, as_of, sector_map)
        if sector_map is not None and n >= 10
        else None
    )

    return CrossSectionalState(
        as_of=as_of,
        top_decile_return_share=round(top_share, 4) if top_share is not None else None,
        herfindahl_index=round(hhi, 4) if hhi is not None else None,
        return_dispersion_20d=round(disp, 4) if disp is not None else None,
        # No neutral percentile is fabricated without a causal reference
        # distribution of earlier dispersion observations.
        dispersion_percentile=None,
        sector_relative_strength_shift=round(rot_shift, 4) if rot_shift is not None else None,
        n_securities=n, data_quality_flag=quality,
    )


def _compute_rotation_shift(prices, as_of, sector_map):
    if not isinstance(sector_map, Mapping):
        raise TypeError("sector_map must be a mapping")

    def sector_returns(end_date):
        sec_rets: Dict[str, List[float]] = {}
        for sym, series in prices.items():
            sec = sector_map.get(sym)
            if not sec:
                continue
            avail = [(d, p) for d, p in series if d <= end_date]
            if len(avail) < 21:
                continue
            closes = [float(price) for _, price in avail]
            if any(not math.isfinite(value) or value <= 0 for value in closes):
                raise ValueError(f"sector price history for {sym} is not finite and positive")
            r = (closes[-1] - closes[-21]) / closes[-21]
            if not math.isfinite(r):
                raise ValueError(f"sector return for {sym} is not finite")
            sec_rets.setdefault(sec, []).append(r)
        return {s: sum(rs)/len(rs) for s, rs in sec_rets.items() if rs}

    recent = sector_returns(as_of)
    prior = sector_returns(as_of - timedelta(days=20))
    if len(recent) < 3 or len(prior) < 3:
        return None
    common = set(recent.keys()) & set(prior.keys())
    if len(common) < 3:
        return None
    ranks_recent = {s: i for i, s in enumerate(sorted(common, key=lambda x: recent[x], reverse=True))}
    ranks_prior = {s: i for i, s in enumerate(sorted(common, key=lambda x: prior[x], reverse=True))}
    n = len(common)
    d_sq = sum((ranks_recent[s] - ranks_prior[s])**2 for s in common)
    spearman = 1 - 6 * d_sq / (n * (n**2 - 1)) if n > 1 else 1.0
    return round(1.0 - spearman, 4)
