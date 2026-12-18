"""T3 Cross-Sectional Reversal discovery family.

Hypothesis: Stocks with extreme short-term underperformance relative to
peers exhibit mean-reversion over 5-20 days due to liquidity provision,
overreaction correction, and forced-selling exhaustion.

Counterparty: Panic sellers, stop-loss cascades, index rebalancing flows.

This is a CANDIDATE baseline. Signal strength is a rank bucket, NOT
an estimated probability of profit. Complements T2 Momentum by targeting
the opposite end of the return distribution at shorter horizons.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import List, Dict, Optional, Any, Tuple
from uuid import UUID, uuid4
import logging

from quant_next.discovery.price_series import ordered_asof_prices
from quant_next.discovery.base import (
    DiscoveryFamily, DiscoverySignal, SignalStrength, resolve_instrument_uuid,
    deterministic_signal_id,
)
from quant_next.research.mechanism_spec import (
    MechanismSpec, MechanismStatus, MechanismHorizon,
    DataRequirement, FailureCondition,
)
from quant_next.research.causal_dedup import CausalSourceType

logger = logging.getLogger(__name__)


class ReversalFamily(DiscoveryFamily):
    """T3: Short-term cross-sectional reversal."""

    LOOKBACK_SESSIONS = 21
    MIN_VALID_OBS = LOOKBACK_SESSIONS + 1
    LIQUIDITY_FLOOR = Decimal("5000000")
    IPO_SEASONING_DAYS = 60
    REVERSAL_THRESHOLD_PCTILE = 0.20
    STRONG_THRESHOLD_PCTILE = 0.10

    @property
    def family_name(self) -> str:
        return "reversal_cross_sectional"

    def get_required_data_types(self) -> List[str]:
        return ["daily_ohlcv_adjusted", "security_master", "universe_pit"]

    def get_mechanism_spec(self) -> MechanismSpec:
        return MechanismSpec(
            name="Cross-Sectional Short-Term Reversal (20d)",
            family="reversal",
            hypothesis=(
                "Stocks with extreme 20-day underperformance revert toward "
                "cross-sectional mean as panic selling exhausts and liquidity "
                "providers step in."
            ),
            counterparty="Panic sellers, stop-loss cascades, forced liquidations",
            horizon=MechanismHorizon.SHORT_TERM,
            data_requirements=[
                DataRequirement("daily_ohlcv_adjusted", "daily", 60, True, "eod"),
                DataRequirement("universe_pit", "daily", 60, True, "eod"),
            ],
            failure_conditions=[
                FailureCondition("fc_rev_001", "Structural decline mistaken for overreaction",
                                 "Monitor fundamental deterioration flags", "fatal", False),
                FailureCondition("fc_rev_002", "Liquidity crisis prevents reversion",
                                 "Track bid-ask spreads and volume dry-up", "degradation", True),
            ],
            entry_logic_description="Buy bottom-ranked reversal candidates at next-day open",
            exit_logic_description="Fixed 5-10 day holding or rank normalization",
            sizing_approach="Equal-weight within signal-strength tier; tighter than momentum",
            execution_requirements="Next-day open; limit orders essential due to illiquidity",
            validation_plan="Walk-forward vs ZCB; compare against T2 momentum complementarity",
            baseline_comparison=("Cash, broad/sector beta-matched exposure, and "
                                 "simple 20-session reversal baselines."),
        )

    def scan(self, market_data: Dict[str, Any],
             fundamental_data: Dict[str, Any],
             as_of: date) -> List[DiscoverySignal]:
        adj_prices: Dict[str, List[Tuple[date, Decimal]]] = market_data.get("adjusted_prices", {})
        universe: set = market_data.get("universe", set())
        turnover_by_symbol = market_data.get("average_daily_turnover_20")
        if turnover_by_symbol is not None and not isinstance(turnover_by_symbol, dict):
            raise ValueError("average_daily_turnover_20 must be a symbol-to-Decimal mapping")

        scores: Dict[str, float] = {}
        for sym in sorted(universe):
            if turnover_by_symbol is not None:
                average_turnover = turnover_by_symbol.get(sym)
                if (
                    not isinstance(average_turnover, Decimal)
                    or not average_turnover.is_finite()
                    or average_turnover < self.LIQUIDITY_FLOOR
                ):
                    continue
            series = adj_prices.get(sym, [])
            window = ordered_asof_prices(series, as_of=as_of)
            if len(window) < self.MIN_VALID_OBS:
                continue
            ret = float((window[-1][1] - window[-self.LOOKBACK_SESSIONS - 1][1]) / window[-self.LOOKBACK_SESSIONS - 1][1])
            # A loser-only reversal sleeve must not buy positive performers.
            if ret < 0:
                scores[sym] = ret

        if not scores:
            return []

        ranked = sorted(scores.items(), key=lambda x: (x[1], x[0]))
        n = len(ranked)
        signals: List[DiscoverySignal] = []

        for rank_idx, (sym, score) in enumerate(ranked):
            pctile = rank_idx / max(n, 1)
            if pctile >= self.REVERSAL_THRESHOLD_PCTILE:
                continue

            if pctile < self.STRONG_THRESHOLD_PCTILE:
                strength = SignalStrength.STRONG
            else:
                strength = SignalStrength.MODERATE

            instrument_uuid = resolve_instrument_uuid(market_data, sym)
            if instrument_uuid is None:
                logger.warning("Skipping %s reversal signal: no canonical PIT instrument ID", sym)
                continue
            signals.append(DiscoverySignal(
                signal_id=deterministic_signal_id(self.family_name, instrument_uuid, as_of, "reversal_20d"),
                security_id=instrument_uuid,
                family_name=self.family_name,
                signal_date=as_of,
                signal_strength=strength,
                thesis=f"20d reversal rank {pctile:.0%} (return={score:.4f})",
                supporting_evidence=[f"20d_return={score:.4f}", f"rank_pctile={pctile:.2f}"],
                contradicting_evidence=[],
                bear_case="Structural decline may continue; not all drops are overreactions",
                estimated_edge=None,
                confidence_score=None,
                expected_horizon=MechanismHorizon.SHORT_TERM,
                causal_source_type=CausalSourceType.PRICE_PATTERN,
                causal_entity_id=sym,
                raw_features={"reversal_score": score, "percentile": pctile},
            ))

        return signals
