"""Multi-horizon capital buckets with cross-bucket risk budgeting.

Capital structure:
- MID  = anchor, the MOST money, steady compounding engine
- LONG = backstop/savior, reserved, low aggression
- SHORT = aggressive satellite, ALLOWED to lose — because mid recovers it

v3 change:
- Short bucket is quarantined to smaller weight/risk budget until
  out-of-sample validation proves the boom detector has real edge.
- Mid remains the dominant anchor.
- Long gets more stable allocation because v2 showed longer horizon helped.

The Risk Kernel still vetoes every order. This produces INTENTS, not fills.
"""

from datetime import date
from typing import Dict, List, Optional
from dataclasses import dataclass
import math
import logging

from quant_next.intelligence.opportunity_hunter import Opportunity
from quant_next.intelligence.adaptive_sizer import adaptive_cap

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BucketConfig:
    name: str
    weight: float            # fraction of NAV
    aggression: float        # sizing multiplier
    horizon_days: int
    risk_budget: float       # max worst-case loss this bucket may carry


@dataclass(frozen=True)
class PositionIntent:
    symbol: str
    bucket: str
    weight: float            # fraction of TOTAL NAV
    expected_return: float
    downside: float
    size_class: str
    reason: str


@dataclass(frozen=True)
class BucketAllocation:
    as_of: date
    intents: List[PositionIntent]
    bucket_weights: Dict[str, float]
    bucket_risk: Dict[str, float]
    total_weight: float
    short_risk_covered_by_mid: bool
    short_to_mid_risk_ratio: float
    disclaimer: str = "intents_only; risk kernel vetoes; no profit guarantee"


# v3: short bucket quarantined. Mid remains anchor. Long is stabilized.
DEFAULT_BUCKETS = {
    "mid": BucketConfig(
        name="mid",
        weight=0.55,
        aggression=1.0,
        horizon_days=60,
        risk_budget=0.22,
    ),
    "long": BucketConfig(
        name="long",
        weight=0.30,
        aggression=0.7,
        horizon_days=250,
        risk_budget=0.12,
    ),
    "short": BucketConfig(
        name="short",
        weight=0.15,
        aggression=1.2,
        horizon_days=10,
        risk_budget=0.05,
    ),
}


class CapitalBucketAllocator:
    def __init__(self, buckets: Optional[Dict[str, BucketConfig]] = None):
        self.buckets = buckets or DEFAULT_BUCKETS

    def allocate(self, opportunities: List[Opportunity], nav: float,
                 as_of: date, regime: str = "neutral") -> BucketAllocation:
        weights = self._adaptive_weights(regime)
        intents: List[PositionIntent] = []
        bucket_risk: Dict[str, float] = {}

        # Process MID first (anchor), then LONG (backstop), then SHORT.
        # Short's risk budget is capped at mid's expected gain.
        mid_gain = 0.0

        for name in ("mid", "long", "short"):
            cfg = self.buckets[name]
            opps = sorted(
                [o for o in opportunities if o.horizon_bucket == name],
                key=lambda o: o.expected_value,
                reverse=True,
            )

            used_weight = 0.0
            used_risk = 0.0
            risk_cap = cfg.risk_budget

            if name == "short":
                risk_cap = min(cfg.risk_budget, max(mid_gain, 0.0))

            for opp in opps:
                cap = adaptive_cap(opp, regime, cfg.aggression, dd_budget=risk_cap)
                w = min(cap, weights[name] - used_weight)

                risk_room = risk_cap - used_risk
                w = min(w, risk_room / max(opp.downside, 0.05))

                # Truncate to avoid floating-point budget overflow.
                w = math.floor(max(0.0, w) * 10000) / 10000.0

                if w <= 0.005:
                    continue

                intents.append(PositionIntent(
                    symbol=opp.symbol,
                    bucket=name,
                    weight=w,
                    expected_return=opp.expected_return,
                    downside=opp.downside,
                    size_class=opp.size_class,
                    reason=(
                        f"{name} bucket, quality setup, "
                        f"asym={opp.asymmetry:.1f}, boom={opp.boom_score:.2f}"
                    ),
                ))

                used_weight += w
                used_risk += w * opp.downside

                if name == "mid":
                    mid_gain += w * opp.expected_return

            bucket_risk[name] = round(used_risk, 6)

        total_weight = round(sum(i.weight for i in intents), 6)
        short_risk = bucket_risk.get("short", 0.0)
        ratio = short_risk / mid_gain if mid_gain > 1e-9 else (
            0.0 if short_risk == 0 else 99.0
        )

        return BucketAllocation(
            as_of=as_of,
            intents=intents,
            bucket_weights=weights,
            bucket_risk=bucket_risk,
            total_weight=total_weight,
            short_risk_covered_by_mid=(short_risk <= mid_gain + 1e-9),
            short_to_mid_risk_ratio=round(ratio, 4),
        )

    def _adaptive_weights(self, regime: str) -> Dict[str, float]:
        """Shift bucket weights by regime; MID always stays the largest."""
        w = {name: cfg.weight for name, cfg in self.buckets.items()}

        if regime == "bull":
            w["short"] += 0.03
            w["long"] -= 0.03
        elif regime == "bear":
            w["short"] -= 0.05
            w["long"] += 0.05
        elif regime == "volatile":
            w["short"] -= 0.03
            w["mid"] += 0.03

        # Normalize to sum 1.
        total = sum(w.values())
        return {k: round(v / total, 4) for k, v in w.items()}
