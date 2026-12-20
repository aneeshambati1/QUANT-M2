"""T1 Sector/Industry Rotation discovery family.

Hypothesis: Capital flows between sectors create persistent relative-strength
trends that can be exploited by rotating into strengthening sectors and
avoiding weakening ones. Driven by institutional rebalancing cycles,
macro regime shifts, and earnings revision clustering.

Counterparty: Slow-moving mandate-constrained funds, retail sector anchoring.

CANDIDATE baseline. Signal strength is rank-based, NOT probability of profit.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import List, Dict, Any, Tuple
from uuid import UUID, uuid4
import logging
from statistics import median

from quant_next.discovery.price_series import ordered_asof_prices
from quant_next.discovery.base import DiscoveryFamily, DiscoverySignal, SignalStrength, resolve_instrument_uuid, deterministic_signal_id
from quant_next.research.mechanism_spec import (
    MechanismSpec, MechanismHorizon, DataRequirement, FailureCondition,
)
from quant_next.research.causal_dedup import CausalSourceType

logger = logging.getLogger(__name__)


class RotationFamily(DiscoveryFamily):
    LOOKBACK_SESSIONS = 60
    MIN_VALID_OBS = LOOKBACK_SESSIONS + 1
    TOP_SECTOR_PCTILE = 0.30
    STRONG_THRESHOLD = 0.15
    MIN_SECTOR_CONSTITUENTS = 3

    @property
    def family_name(self) -> str:
        return "sector_rotation"

    def get_required_data_types(self) -> List[str]:
        return ["daily_ohlcv_adjusted", "sector_map", "universe_pit"]

    def get_mechanism_spec(self) -> MechanismSpec:
        return MechanismSpec(
            name="Sector Relative-Strength Rotation (60 sessions)",
            family="rotation",
            hypothesis=(
                "Sectors with improving 60-session relative strength attract "
                "institutional flows that persist due to mandate constraints "
                "and benchmark-aware rebalancing."
            ),
            counterparty="Mandate-constrained funds, retail sector anchoring",
            horizon=MechanismHorizon.MEDIUM_TERM,
            data_requirements=[
                DataRequirement("daily_ohlcv_adjusted", "daily", 90, True, "eod"),
                DataRequirement("sector_map", "static", 0, False, "monthly"),
            ],
            failure_conditions=[
                FailureCondition("fc_rot_001", "Regime shift invalidates sector trend",
                                 "Monitor aggregate market state transitions", "fatal", True),
                FailureCondition("fc_rot_002", "Crowding eliminates rotation edge",
                                 "Track turnover-adjusted returns vs gross", "degradation", True),
            ],
            entry_logic_description="Buy top-ranked stocks within strongest sectors",
            exit_logic_description="Hold until sector rank deteriorates or 120 days",
            sizing_approach="Equal-weight within sector; proposal cap 25%, subject to RiskAuthority",
            execution_requirements="Next-day open; stagger entries across sector",
            validation_plan="Walk-forward vs ZCB; compare against T2 momentum complementarity",
            baseline_comparison=("Equal-weight broad-market and equal-weight sector "
                                 "buy-and-hold baselines."),
        )

    def scan(self, market_data: Dict[str, Any],
             fundamental_data: Dict[str, Any],
             as_of: date) -> List[DiscoverySignal]:
        adj_prices = market_data.get("adjusted_prices", {})
        universe = market_data.get("universe", set())
        sector_map = market_data.get("sector_map", {})

        if not sector_map:
            logger.warning("RotationFamily: no sector_map provided; returning empty")
            return []

        stock_returns: Dict[str, float] = {}
        for sym in sorted(universe):
            series = adj_prices.get(sym, [])
            window = ordered_asof_prices(series, as_of=as_of)
            if len(window) < self.MIN_VALID_OBS:
                continue
            ret = float((window[-1][1] - window[-self.LOOKBACK_SESSIONS - 1][1]) / window[-self.LOOKBACK_SESSIONS - 1][1])
            stock_returns[sym] = ret

        if not stock_returns:
            return []

        sector_rets: Dict[str, List[float]] = {}
        for sym, ret in sorted(stock_returns.items()):
            sec = sector_map.get(sym)
            if sec:
                sector_rets.setdefault(sec, []).append(ret)

        # Use the universe's equal-stock median as a robust market reference.
        # A sector must have positive absolute return AND positive excess
        # return; ranking the least-bad sector in a market selloff is not a
        # valid long-only rotation entry.
        market_median_return = median(stock_returns.values())
        sector_avg = {
            sector: median(returns)
            for sector, returns in sector_rets.items()
            if len(returns) >= self.MIN_SECTOR_CONSTITUENTS
        }
        sector_excess = {
            sector: sector_return - market_median_return
            for sector, sector_return in sector_avg.items()
            if sector_return > 0 and sector_return > market_median_return
        }
        if not sector_excess:
            return []

        ranked_sectors = sorted(sector_excess.items(), key=lambda x: x[1], reverse=True)
        sector_rank = {sector: index for index, (sector, _) in enumerate(ranked_sectors)}
        n_sec = len(ranked_sectors)
        top_n = max(int(n_sec * self.TOP_SECTOR_PCTILE), 1)
        strong_sectors = {s for s, _ in ranked_sectors[:top_n]}

        signals: List[DiscoverySignal] = []
        for sym, ret in stock_returns.items():
            sec = sector_map.get(sym)
            if sec not in strong_sectors:
                continue
            sec_rank_pctile = sector_rank[sec] / n_sec
            strength = SignalStrength.STRONG if sec_rank_pctile < self.STRONG_THRESHOLD else SignalStrength.MODERATE

            instrument_uuid = resolve_instrument_uuid(market_data, sym)
            if instrument_uuid is None:
                logger.warning("Skipping %s rotation signal: no canonical PIT instrument ID", sym)
                continue
            sector_absolute_return = sector_avg[sec]
            sector_excess_return = sector_excess[sec]
            signals.append(DiscoverySignal(
                signal_id=deterministic_signal_id(self.family_name, instrument_uuid, as_of, f"sector_rotation:{sec}"),
                security_id=instrument_uuid,
                family_name=self.family_name,
                signal_date=as_of,
                signal_strength=strength,
                thesis=(f"Sector {sec} has positive 60-session return "
                        f"{sector_absolute_return:.4f} and excess vs cross-sectional median "
                        f"{sector_excess_return:.4f}; stock ret={ret:.4f}"),
                supporting_evidence=[
                    f"sector={sec}", f"stock_ret={ret:.4f}",
                    f"sector_return_60d={sector_absolute_return:.4f}",
                    f"sector_excess_60d={sector_excess_return:.4f}",
                ],
                contradicting_evidence=[],
                bear_case="Sector rotation may reverse on macro regime change",
                estimated_edge=None,
                confidence_score=None,
                expected_horizon=MechanismHorizon.MEDIUM_TERM,
                causal_source_type=CausalSourceType.PRICE_PATTERN,
                causal_entity_id=sym,
                raw_features={
                    "sector": sec,
                    "stock_return_60d": ret,
                    "sector_return_60d": sector_absolute_return,
                    "sector_excess_return_60d": sector_excess_return,
                    "market_median_return_60d": market_median_return,
                    "sector_rank_pctile": sec_rank_pctile,
                },
            ))

        return signals
