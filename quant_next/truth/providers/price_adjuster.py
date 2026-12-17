"""As-of-correct adjusted price series computation."""

from datetime import date
from decimal import Decimal
from typing import List, Dict, Optional, Tuple
import logging

from quant_next.truth.providers.base import RawObservation, CorporateActionEvent

logger = logging.getLogger(__name__)


class PriceAdjuster:
    """Computes split/bonus-adjusted prices using only CAs known as-of query date.

    A corporate action is applied only after its ex-date and only when its
    announcement date proves it was public by the query cutoff. Missing
    announcement dates fail closed rather than silently introducing look-ahead.
    """

    def __init__(self):
        self._observations: Dict[str, List[RawObservation]] = {}
        self._cas: Dict[str, List[CorporateActionEvent]] = {}

    def add_observations(self, symbol: str, obs: List[RawObservation]) -> None:
        self._observations[symbol] = sorted(obs, key=lambda o: o.trade_date)

    def add_corporate_actions(self, symbol: str,
                               cas: List[CorporateActionEvent]) -> None:
        self._cas[symbol] = sorted(cas, key=lambda c: c.ex_date)

    def get_adjusted_prices(self, symbol: str, as_of: date,
                             start_date: date, end_date: date
                             ) -> List[Tuple[date, Decimal]]:
        """Return [(date, adjusted_close)] for dates in [start, end].

        Only CAs with ex_date <= as_of are applied. This is the PIT guarantee.
        """
        obs = self._observations.get(symbol, [])
        cas = [
            c for c in self._cas.get(symbol, [])
            if (
                c.ex_date <= as_of
                and c.announcement_date is not None
                and c.announcement_date <= as_of
                and c.action_type in ("SPLIT", "BONUS")
            )
        ]
        # Sort CAs by ex_date descending so we accumulate factors forward→back
        cas_sorted = sorted(cas, key=lambda c: c.ex_date, reverse=True)

        result: List[Tuple[date, Decimal]] = []
        for o in obs:
            if o.trade_date < start_date or o.trade_date > end_date:
                continue
            factor = Decimal("1")
            for ca in cas_sorted:
                if ca.ex_date <= o.trade_date:
                    break  # CA already reflected in this price
                factor *= ca.price_adjustment_factor
            result.append((o.trade_date, o.close * factor))
        return result
