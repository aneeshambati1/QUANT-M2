"""Intraday activation scheduler: 4 checkpoints + event triggers.

The system does not sleep through the session. It activates at:
  09:15 IST  open        - verify overnight gaps, execute battle plan
  12:30 IST  midday      - re-verify theses, refresh predictions
  15:00 IST  pre-close   - final rebalance, trim risk into close
  15:45 IST  post-close  - reconcile, record outcomes, prep night run

PLUS event-triggered activation whenever NewsEngine.detect_breaking fires.
Each activation verifies every position against its thesis and current
evidence, then delegates to the allocator. Never bypasses the Risk Kernel.
"""

from datetime import date, datetime, time, timedelta
from typing import Callable, Dict, List, Optional
from dataclasses import dataclass, field
import logging

from quant_next.intelligence.news_engine import NewsEngine
from quant_next.intelligence.predictive_engine import Prediction

logger = logging.getLogger(__name__)

CHECKPOINTS = (
    ("open", time(9, 15)),
    ("midday", time(12, 30)),
    ("pre_close", time(15, 0)),
    ("post_close", time(15, 45)),
)


@dataclass(frozen=True)
class Activation:
    kind: str
    scheduled_at: datetime
    reason: str


@dataclass(frozen=True)
class PositionVerdict:
    symbol: str
    action: str
    reason: str
    urgency: str


@dataclass(frozen=True)
class ActivationReport:
    activation: Activation
    verdicts: List[PositionVerdict]
    n_positions_checked: int
    breaking_events: int


class IntradayScheduler:
    STOP_LOSS_FRACTION = 0.08
    THESIS_DECAY_PROB = 0.45

    def __init__(self, news_engine: Optional[NewsEngine] = None,
                 breaking_threshold: float = 0.35):
        self._news = news_engine
        self._breaking_threshold = breaking_threshold
        self._last_event_activation: Optional[datetime] = None
        self._event_cooldown_minutes = 15.0

    def plan_day(self, day: date) -> List[Activation]:
        return [
            Activation(kind=name, scheduled_at=datetime.combine(day, t),
                       reason=f"Scheduled {name} checkpoint")
            for name, t in CHECKPOINTS
        ]

    def check_event_trigger(self, now: datetime) -> Optional[Activation]:
        if self._news is None:
            return None
        if (self._last_event_activation is not None and
                (now - self._last_event_activation).total_seconds()
                < self._event_cooldown_minutes * 60):
            return None
        breaking = self._news.detect_breaking(now, threshold=self._breaking_threshold)
        if not breaking:
            return None
        self._last_event_activation = now
        syms = sorted({s for ev in breaking for s in ev.entities})
        return Activation(
            kind="event_triggered", scheduled_at=now,
            reason=f"Breaking news: {len(breaking)} events, entities={syms[:5]}")

    def verify_positions(self, positions, predictions, current_prices,
                         now) -> List[PositionVerdict]:
        verdicts: List[PositionVerdict] = []
        for sym, pos in positions.items():
            entry_price = float(pos.get("entry_price", 0.0))
            qty = float(pos.get("quantity", 0.0))
            if qty <= 0:
                continue
            price = current_prices.get(sym, entry_price)

            if entry_price > 0 and (price / entry_price - 1.0) <= -self.STOP_LOSS_FRACTION:
                verdicts.append(PositionVerdict(
                    symbol=sym, action="exit",
                    reason=f"Stop breached: {price/entry_price-1:.1%} from entry",
                    urgency="immediate"))
                continue

            pred = predictions.get(sym)
            if pred is not None and pred.prob_up < self.THESIS_DECAY_PROB:
                verdicts.append(PositionVerdict(
                    symbol=sym, action="exit",
                    reason=f"Thesis decayed: prob_up={pred.prob_up:.2f}",
                    urgency="next_checkpoint"))
                continue

            if self._news is not None and self._news.has_structural_negative(sym, now):
                verdicts.append(PositionVerdict(
                    symbol=sym, action="exit",
                    reason="Structural damage news detected",
                    urgency="immediate"))
                continue

            if pred is not None and pred.prob_up >= 0.70 and pred.confidence >= 0.5:
                verdicts.append(PositionVerdict(
                    symbol=sym, action="add",
                    reason=f"Thesis reinforced: prob_up={pred.prob_up:.2f}",
                    urgency="next_checkpoint"))
                continue

            verdicts.append(PositionVerdict(
                symbol=sym, action="hold", reason="Thesis intact, no trigger",
                urgency="next_checkpoint"))
        return verdicts

    def run_activation(self, activation, positions, predictions,
                       current_prices) -> ActivationReport:
        verdicts = self.verify_positions(positions, predictions,
                                         current_prices, activation.scheduled_at)
        n_breaking = 0
        if self._news is not None:
            n_breaking = len(self._news.detect_breaking(activation.scheduled_at))
        logger.info("Activation %s @ %s: %d positions, %d verdicts, %d breaking",
                    activation.kind, activation.scheduled_at,
                    len(positions), len(verdicts), n_breaking)
        return ActivationReport(
            activation=activation, verdicts=verdicts,
            n_positions_checked=len(positions), breaking_events=n_breaking)
