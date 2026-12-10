"""Adaptive position sizing: the cap is a FUNCTION, not a fixed number.

Replaces fixed 15%/35%/70% tiers with a continuous cap driven by:
- conviction quality (probability, edge, asymmetry, boom potential)
- market regime (bull/neutral/volatile/bear)
- bucket aggression (short more aggressive than mid/long)
- size class (penny stocks sized DOWN for circuit/manipulation risk)
- survival floor (worst-case loss must fit the drawdown budget)

This is the answer to "15% should not be fixed — make it whatever is
max-profitable for the situation, with safety."
"""

from typing import Optional
import math
import logging

from quant_next.intelligence.opportunity_hunter import Opportunity

logger = logging.getLogger(__name__)

REGIME_MULT = {"bull": 1.20, "neutral": 1.00, "volatile": 0.75, "bear": 0.60}
SIZE_MULT = {"penny": 0.35, "small": 0.60, "mid": 0.90, "large": 1.00}
HARD_MAX = 0.70


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def conviction_quality(opp: Opportunity) -> float:
    """0..1 blend of probability, edge, asymmetry, boom potential."""
    p_comp = _clamp((opp.prob_up - 0.5) / 0.30, 0.0, 1.0)
    edge_comp = _clamp(opp.expected_return / 0.10, 0.0, 1.0)
    asym_comp = _clamp((opp.asymmetry - 1.0) / 4.0, 0.0, 1.0)
    boom_comp = opp.boom_score
    return (0.35 * p_comp + 0.25 * edge_comp
            + 0.20 * asym_comp + 0.20 * boom_comp)


def adaptive_cap(opp: Opportunity, regime: str = "neutral",
                 bucket_aggression: float = 1.0,
                 dd_budget: float = 0.10) -> float:
    """Continuous position cap as fraction of NAV. Never a fixed tier."""
    quality = conviction_quality(opp)
    base = 0.02 + quality * 0.50                      # 2% .. 52%
    cap = (base * REGIME_MULT.get(regime, 1.0)
           * bucket_aggression * SIZE_MULT.get(opp.size_class, 0.8))

    # Survival floor: worst-case stop-out must fit the drawdown budget
    survival_cap = dd_budget / max(opp.downside, 0.05)
    cap = min(cap, survival_cap, HARD_MAX)
    return max(0.0, cap)
