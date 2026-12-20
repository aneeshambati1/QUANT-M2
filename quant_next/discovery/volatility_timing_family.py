"""T4 Volatility Timing discovery family.

Hypothesis: Periods of compressed volatility precede expansion events.
Stocks exhibiting unusually low realized vol relative to their own history
and cross-sectional peers are candidates for breakout positioning.
Conversely, extreme high-vol names offer mean-reversion in vol itself.

Counterparty: Option market makers hedging gamma, vol-targeting funds
rebalancing mechanically, retail panic/euphoria cycles.

CANDIDATE baseline. Targets VOLATILITY REGIME transitions, not direction.
Direction must come from other families or explicit trend confirmation.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import List, Dict, Any, Tuple
from uuid import UUID, uuid4
import math
import logging

from quant_next.discovery.price_series import ordered_asof_prices
from quant_next.discovery.base import DiscoveryFamily, DiscoverySignal, SignalStrength, resolve_instrument_uuid, deterministic_signal_id
from quant_next.research.mechanism_spec import (
    MechanismSpec, MechanismHorizon, DataRequirement, FailureCondition,
)
from quant_next.research.causal_dedup import CausalSourceType

logger = logging.getLogger(__name__)


class VolatilityTimingFamily(DiscoveryFamily):
    SHORT_VOL_WINDOW = 20
    LONG_VOL_WINDOW = 120
    MIN_VALID_OBS = 80
    COMPRESSION_RATIO_THRESHOLD = 0.60
    EXPANSION_RATIO_THRESHOLD = 1.80
    STRONG_COMPRESSION = 0.40

    @property
    def family_name(self) -> str:
        return "volatility_timing"

    def get_required_data_types(self) -> List[str]:
        return ["daily_ohlcv_adjusted", "universe_pit"]

    def get_mechanism_spec(self) -> MechanismSpec:
        return MechanismSpec(
            name="Volatility Compression/Expansion Timing",
            family="volatility_timing",
            hypothesis=(
                "Compressed volatility regimes resolve via expansion; stocks "
                "with short-term vol well below long-term baseline are candidates "
                "for breakout. Extreme expansion offers vol mean-reversion."
            ),
            counterparty="Gamma-hedging MMs, vol-targeting funds, retail sentiment cycles",
            horizon=MechanismHorizon.SHORT_TERM,
            data_requirements=[
                DataRequirement("daily_ohlcv_adjusted", "daily", 150, True, "eod"),
            ],
            failure_conditions=[
                FailureCondition("fc_vol_001", "Compression persists without resolution",
                                 "Track time-in-compression; exit after 30 days", "degradation", True),
                FailureCondition("fc_vol_002", "Structural vol shift invalidates baseline",
                                 "Monitor long-window vol stability", "fatal", False),
            ],
            entry_logic_description="Enter on compression detection WITH trend confirmation from T2/T1",
            exit_logic_description="Exit on vol expansion completion or 20-day max hold",
            sizing_approach="Reduced size vs directional families; vol-of-vol uncertainty",
            execution_requirements="Limit orders essential; wide spreads during transition",
            validation_plan="Walk-forward vs ZCB; measure hit rate of compression→expansion",
            baseline_comparison=("Cash, unconditional volatility exposure, and "
                                 "simple rolling-volatility threshold baselines."),
        )

    def scan(self, market_data: Dict[str, Any],
             fundamental_data: Dict[str, Any],
             as_of: date) -> List[DiscoverySignal]:
        adj_prices = market_data.get("adjusted_prices", {})
        universe = market_data.get("universe", set())

        signals: List[DiscoverySignal] = []
        for sym in sorted(universe):
            series = adj_prices.get(sym, [])
            avail = ordered_asof_prices(series, as_of=as_of)
            if len(avail) < self.MIN_VALID_OBS:
                continue

            closes = [float(p) for _, p in avail]
            daily_rets = [(closes[i] - closes[i-1]) / closes[i-1]
                          for i in range(1, len(closes)) if closes[i-1] > 0]
            if len(daily_rets) < self.LONG_VOL_WINDOW:
                continue

            short_rets = daily_rets[-self.SHORT_VOL_WINDOW:]
            long_rets = daily_rets[-self.LONG_VOL_WINDOW:]

            short_vol = _annualized_vol(short_rets)
            long_vol = _annualized_vol(long_rets)

            if long_vol <= 0:
                continue

            ratio = short_vol / long_vol
            instrument_uuid = resolve_instrument_uuid(market_data, sym)
            if instrument_uuid is None:
                if ratio < self.COMPRESSION_RATIO_THRESHOLD or ratio > self.EXPANSION_RATIO_THRESHOLD:
                    logger.warning("Skipping %s volatility signal: no canonical PIT instrument ID", sym)
                continue

            if ratio < self.COMPRESSION_RATIO_THRESHOLD:
                strength = SignalStrength.STRONG if ratio < self.STRONG_COMPRESSION else SignalStrength.MODERATE
                signals.append(DiscoverySignal(
                    signal_id=deterministic_signal_id(self.family_name, instrument_uuid, as_of, "compression"),
                    security_id=instrument_uuid,
                    family_name=self.family_name,
                    signal_date=as_of,
                    signal_strength=strength,
                    thesis=f"Vol compression: short/long={ratio:.2f}",
                    supporting_evidence=[f"short_vol={short_vol:.4f}", f"long_vol={long_vol:.4f}"],
                    contradicting_evidence=["Compression may persist indefinitely"],
                    bear_case="No catalyst; compression continues without breakout",
                    estimated_edge=None,
                    confidence_score=None,
                    expected_horizon=MechanismHorizon.SHORT_TERM,
                    causal_source_type=CausalSourceType.PRICE_PATTERN,
                    causal_entity_id=sym,
                    raw_features={"vol_ratio": ratio, "short_vol": short_vol, "long_vol": long_vol,
                                  "signal_type": "compression"},
                ))
            elif ratio > self.EXPANSION_RATIO_THRESHOLD:
                signals.append(DiscoverySignal(
                    signal_id=deterministic_signal_id(self.family_name, instrument_uuid, as_of, "expansion"),
                    security_id=instrument_uuid,
                    family_name=self.family_name,
                    signal_date=as_of,
                    signal_strength=SignalStrength.MODERATE,
                    thesis=f"Vol expansion: short/long={ratio:.2f}; potential vol mean-reversion",
                    supporting_evidence=[f"short_vol={short_vol:.4f}", f"long_vol={long_vol:.4f}"],
                    contradicting_evidence=["Expansion may continue if structural"],
                    bear_case="Vol stays elevated; position suffers continued turbulence",
                    estimated_edge=None,
                    confidence_score=None,
                    expected_horizon=MechanismHorizon.SHORT_TERM,
                    causal_source_type=CausalSourceType.PRICE_PATTERN,
                    causal_entity_id=sym,
                    raw_features={"vol_ratio": ratio, "short_vol": short_vol, "long_vol": long_vol,
                                  "signal_type": "expansion"},
                ))

        return signals


def _annualized_vol(returns: List[float]) -> float:
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((r - mean)**2 for r in returns) / (len(returns) - 1)
    return math.sqrt(var * 252)
