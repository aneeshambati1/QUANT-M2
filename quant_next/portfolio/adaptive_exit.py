"""Adaptive exit engine for position management.

Monitors existing positions against their original thesis and
competing opportunities. Generates EXIT signals when:
1. Thesis deterioration detected
2. Opportunity cost exceeds holding benefit
3. Instrument regime shifts adversely
4. Fixed holding period expires

RESEARCH BENCHMARK exit logic. Full joint optimizer will eventually
replace fixed rules with marginal-contribution analysis.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass
from enum import Enum
import logging

from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.instrument import InstrumentState, InstrumentRegime

logger = logging.getLogger(__name__)


class ExitReason(Enum):
    THESIS_DETERIORATION = "thesis_deterioration"
    OPPORTUNITY_COST = "opportunity_cost"
    REGIME_SHIFT = "regime_shift"
    HOLDING_PERIOD_EXPIRED = "holding_period_expired"
    RISK_KERNEL_OVERRIDE = "risk_kernel_override"


@dataclass(frozen=True)
class ExitSignal:
    security_id: UUID
    symbol: str
    reason: ExitReason
    urgency: str
    fraction_to_exit: Decimal
    explanation: str
    as_of: date


class AdaptiveExitEngine:
    MOMENTUM_RANK_COLLAPSE_THRESHOLD = 0.40
    REVERSAL_NORMALIZATION_THRESHOLD = 0.50
    MAX_HOLDING_DAYS_MOMENTUM = 60
    MAX_HOLDING_DAYS_REVERSAL = 10
    ADVERSE_REGIME_FRACTION = Decimal("0.50")

    def __init__(self, entry_dates: Dict[UUID, date],
                 entry_theses: Dict[UUID, str],
                 entry_families: Dict[UUID, str]):
        self.entry_dates = entry_dates
        self.entry_theses = entry_theses
        self.entry_families = entry_families

    def evaluate_exits(self, positions: Dict[UUID, Dict],
                       current_signals: Dict[str, DiscoverySignal],
                       instrument_states: Dict[str, InstrumentState],
                       as_of: date,
                       competing_signal_count: int = 0,
                       ) -> List[ExitSignal]:
        exits: List[ExitSignal] = []

        for sec_id, pos in positions.items():
            sym = pos.get("symbol", "")
            qty = pos.get("quantity", Decimal("0"))
            if qty <= 0:
                continue

            family = self.entry_families.get(sec_id, "unknown")
            entry_date = self.entry_dates.get(sec_id)
            days_held = (as_of - entry_date).days if entry_date else 0

            max_days = (self.MAX_HOLDING_DAYS_MOMENTUM if "momentum" in family
                        else self.MAX_HOLDING_DAYS_REVERSAL)
            if days_held >= max_days:
                exits.append(ExitSignal(
                    security_id=sec_id, symbol=sym,
                    reason=ExitReason.HOLDING_PERIOD_EXPIRED,
                    urgency="next_open", fraction_to_exit=Decimal("1.0"),
                    explanation=f"Held {days_held}d >= max {max_days}d for {family}",
                    as_of=as_of,
                ))
                continue

            current_sig = current_signals.get(sym)
            if current_sig and current_sig.confidence_score is not None:
                threshold = (self.MOMENTUM_RANK_COLLAPSE_THRESHOLD if "momentum" in family
                             else self.REVERSAL_NORMALIZATION_THRESHOLD)
                if "reversal" in family:
                    if current_sig.confidence_score < (1.0 - threshold):
                        exits.append(ExitSignal(
                            security_id=sec_id, symbol=sym,
                            reason=ExitReason.THESIS_DETERIORATION,
                            urgency="next_open", fraction_to_exit=Decimal("1.0"),
                            explanation=f"Reversal normalized: conf={current_sig.confidence_score:.2f}",
                            as_of=as_of,
                        ))
                        continue
                else:
                    if current_sig.confidence_score < threshold:
                        exits.append(ExitSignal(
                            security_id=sec_id, symbol=sym,
                            reason=ExitReason.THESIS_DETERIORATION,
                            urgency="next_open", fraction_to_exit=Decimal("1.0"),
                            explanation=f"Momentum collapsed: conf={current_sig.confidence_score:.2f} < {threshold}",
                            as_of=as_of,
                        ))
                        continue

            inst_state = instrument_states.get(sym)
            if inst_state and inst_state.regime == InstrumentRegime.HIGH_VOLATILITY:
                exits.append(ExitSignal(
                    security_id=sec_id, symbol=sym,
                    reason=ExitReason.REGIME_SHIFT,
                    urgency="immediate", fraction_to_exit=self.ADVERSE_REGIME_FRACTION,
                    explanation=f"Instrument entered HIGH_VOLATILITY regime",
                    as_of=as_of,
                ))
                continue

            if competing_signal_count >= 5 and days_held > 5:
                exits.append(ExitSignal(
                    security_id=sec_id, symbol=sym,
                    reason=ExitReason.OPPORTUNITY_COST,
                    urgency="end_of_day", fraction_to_exit=Decimal("0.25"),
                    explanation=f"{competing_signal_count} strong competitors; held {days_held}d",
                    as_of=as_of,
                ))

        logger.info("AdaptiveExitEngine: %d positions evaluated → %d exit signals",
                     len(positions), len(exits))
        return exits
