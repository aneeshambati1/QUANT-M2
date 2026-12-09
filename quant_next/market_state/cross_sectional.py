"""Cross-sectional opportunity state: concentration, rotation, dispersion."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Tuple, Optional
from dataclasses import dataclass
import math
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CrossSectionalState:
    as_of: date
    top_decile_return_share: float
    herfindahl_index: float
    return_dispersion_20d: float
    dispersion_percentile: float
    sector_relative_strength_shift: float
    n_securities: int
    data_quality_flag: str


def compute_cross_sectional_state(
    adjusted_prices: Dict[str, List[Tuple[date, Decimal]]],
    as_of: date,
    sector_map: Optional[Dict[str, str]] = None,
    min_securities: int = 20,
) -> CrossSectionalState:
    returns_20d: Dict[str, float] = {}
    for sym, series in adjusted_prices.items():
        avail = [(d, p) for d, p in series if d <= as_of]
        if len(avail) < 21:
            continue
        closes = [float(p) for _, p in avail]
        r = (closes[-1] - closes[-21]) / closes[-21] if closes[-21] > 0 else 0.0
        returns_20d[sym] = r

    n = len(returns_20d)
    quality = "ok" if n >= min_securities else ("sparse" if n >= 5 else "insufficient")
    vals = list(returns_20d.values())
    abs_vals = [abs(v) for v in vals]
    total_abs = sum(abs_vals) or 1.0

    sorted_abs = sorted(abs_vals, reverse=True)
    top_n = max(n // 10, 1)
    top_share = sum(sorted_abs[:top_n]) / total_abs
    hhi = sum((v / total_abs)**2 for v in abs_vals)

    mean_r = sum(vals) / max(n, 1)
    disp = math.sqrt(sum((v - mean_r)**2 for v in vals) / max(n - 1, 1)) if n > 1 else 0.0

    rot_shift = 0.0
    if sector_map and n >= 10:
        rot_shift = _compute_rotation_shift(adjusted_prices, as_of, sector_map)

    return CrossSectionalState(
        as_of=as_of,
        top_decile_return_share=round(top_share, 4),
        herfindahl_index=round(hhi, 4),
        return_dispersion_20d=round(disp, 4),
        dispersion_percentile=0.5,
        sector_relative_strength_shift=round(rot_shift, 4),
        n_securities=n, data_quality_flag=quality,
    )


def _compute_rotation_shift(prices, as_of, sector_map):
    def sector_returns(end_date):
        sec_rets: Dict[str, List[float]] = {}
        for sym, series in prices.items():
            sec = sector_map.get(sym)
            if not sec:
                continue
            avail = [(d, p) for d, p in series if d <= end_date]
            if len(avail) < 21:
                continue
            closes = [float(p) for _, p in avail]
            r = (closes[-1] - closes[-21]) / closes[-21] if closes[-21] > 0 else 0.0
            sec_rets.setdefault(sec, []).append(r)
        return {s: sum(rs)/len(rs) for s, rs in sec_rets.items() if rs}

    recent = sector_returns(as_of)
    prior = sector_returns(as_of - timedelta(days=20))
    if len(recent) < 3 or len(prior) < 3:
        return 0.0
    common = set(recent.keys()) & set(prior.keys())
    if len(common) < 3:
        return 0.0
    ranks_recent = {s: i for i, s in enumerate(sorted(common, key=lambda x: recent[x], reverse=True))}
    ranks_prior = {s: i for i, s in enumerate(sorted(common, key=lambda x: prior[x], reverse=True))}
    n = len(common)
    d_sq = sum((ranks_recent[s] - ranks_prior[s])**2 for s in common)
    spearman = 1 - 6 * d_sq / (n * (n**2 - 1)) if n > 1 else 1.0
    return round(1.0 - spearman, 4)
