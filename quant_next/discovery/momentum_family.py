"""T2 Cross-Sectional Momentum discovery family.

Hypothesis: Stocks with strong 12-1 month relative performance persist
due to slow information diffusion and institutional rebalancing frictions.

Counterparty: Retail anchoring + constrained institutional mandates.

This is a CANDIDATE baseline, not a proven strategy. Signal strength
is a rank bucket, NOT an estimated probability of profit.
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
from quant_next.truth.providers.base import RawObservation, ExchangeCode
from quant_next.truth.providers.universe_builder import UniverseBuilder
from quant_next.truth.providers.price_adjuster import PriceAdjuster

logger = logging.getLogger(__name__)


class MomentumFamily(DiscoveryFamily):
    LOOKBACK_SESSIONS = 252
    SKIP_SESSIONS = 21
    MIN_VALID_OBS = LOOKBACK_SESSIONS + 1
    LIQUIDITY_FLOOR = Decimal("5000000")
    IPO_SEASONING_DAYS = 120
    CONSISTENCY_THRESHOLD = 0.5

    @property
    def family_name(self) -> str:
        return "momentum_cross_sectional"

    def get_required_data_types(self) -> List[str]:
        return ["daily_ohlcv_adjusted", "security_master", "universe_pit"]

    def get_mechanism_spec(self) -> MechanismSpec:
        return MechanismSpec(
            name="Cross-Sectional Momentum (12-1)",
            family="momentum",
            hypothesis=(
                "Stocks with strong 12-1 month relative performance persist "
                "due to slow information diffusion and institutional rebalancing."
            ),
            counterparty="Retail anchoring + constrained institutional mandates",
            horizon=MechanismHorizon.SHORT_TERM,
            data_requirements=[
                DataRequirement("daily_ohlcv_adjusted", "daily", 300, True, "eod"),
                DataRequirement("universe_pit", "daily", 300, True, "eod"),
            ],
            failure_conditions=[
                FailureCondition("fc_mom_001", "Momentum crash in regime change",
                                 "Monitor rolling OOS Sharpe decay", "fatal", True),
                FailureCondition("fc_mom_002", "Crowding eliminates edge",
                                 "Track turnover-adjusted returns vs gross", "degradation", True),
            ],
            entry_logic_description="Buy top-ranked momentum stocks at next-day open",
            exit_logic_description="Fixed holding period or rank deterioration",
            sizing_approach="Equal-weight within signal-strength tier",
            execution_requirements="Next-day open entry; limit orders preferred",
            validation_plan="Walk-forward vs ZCB across multiple regimes",
            baseline_comparison=("Equal-weight eligible-universe buy-and-hold, cash, "
                                 "and sector-adjusted momentum baselines."),
        )

    def scan(self, market_data: Dict[str, Any],
             fundamental_data: Dict[str, Any],
             as_of: date) -> List[DiscoverySignal]:
        """Generate momentum signals for all eligible securities on as_of.

        Args:
            market_data: Must contain 'adjusted_prices' mapping
                         symbol -> [(date, Decimal)] and 'universe' -> set of symbols.
            fundamental_data: Unused by T2 (price-only family).
            as_of: Valuation date.
        """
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
            # The 12-1 return is measured from t-252 sessions to t-21
            # sessions. Use the dated observations, not calendar-day slicing.
            momentum_history = window[:-self.SKIP_SESSIONS]
            if len(momentum_history) < 2:
                continue
            ret = float((momentum_history[-1][1] - momentum_history[0][1]) / momentum_history[0][1])
            # This is a long-only momentum family. A cross-section of losers
            # must not turn its least-bad name into a momentum buy.
            # Trend consistency uses the 11 non-overlapping one-month returns
            # across the same 12-1 measurement window.
            monthly_returns = []
            for i in range(11):
                idx = len(momentum_history) - 1 - i * self.SKIP_SESSIONS
                if idx >= self.SKIP_SESSIONS:
                    mr = float((momentum_history[idx][1] - momentum_history[idx - self.SKIP_SESSIONS][1]) / momentum_history[idx - self.SKIP_SESSIONS][1])
                    monthly_returns.append(mr)
            consistency = sum(1 for r in monthly_returns if r > 0) / max(len(monthly_returns), 1)
            if ret <= 0:
                continue
            consistency_multiplier = min(1.0, consistency / self.CONSISTENCY_THRESHOLD)
            scores[sym] = (ret * consistency_multiplier, ret, consistency)

        if not scores:
            return []

        # Cross-sectional ranking
        ranked = sorted(scores.items(), key=lambda x: (-x[1][0], x[0]))
        n = len(ranked)
        signals: List[DiscoverySignal] = []
        for rank_idx, (sym, (score, raw_return, consistency)) in enumerate(ranked):
            pctile = 1.0 - rank_idx / max(n, 1)
            if pctile < 0.60:
                continue
            instrument_uuid = resolve_instrument_uuid(market_data, sym)
            if instrument_uuid is None:
                logger.warning("Skipping %s momentum signal: no canonical PIT instrument ID", sym)
                continue

            if pctile >= 0.80:
                strength = SignalStrength.STRONG
                horizon = MechanismHorizon.SHORT_TERM
            else:
                strength = SignalStrength.MODERATE
                horizon = MechanismHorizon.MEDIUM_TERM

            signals.append(DiscoverySignal(
                signal_id=deterministic_signal_id(self.family_name, instrument_uuid, as_of, "momentum_12_1"),
                security_id=instrument_uuid,
                family_name=self.family_name,
                signal_date=as_of,
                signal_strength=strength,
                thesis=f"12-1 momentum rank {pctile:.0%}",
                supporting_evidence=[f"return_12_1={raw_return:.4f}", f"consistency_adjusted_score={score:.4f}", f"trend_consistency={consistency:.0%}", f"rank_pctile={pctile:.0%}"],
                contradicting_evidence=[],
                bear_case="Momentum reversal risk in regime change",
                estimated_edge=None,
                confidence_score=None,
                expected_horizon=horizon,
                causal_source_type=CausalSourceType.PRICE_PATTERN,
                causal_entity_id=sym,
                raw_features={"momentum_score": score, "raw_return_12_1": raw_return, "trend_consistency": consistency, "percentile": pctile},
            ))
        return signals
