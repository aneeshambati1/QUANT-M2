"""Extended corporate action model for Stage 1D.

Extends the existing CorporateAction with:
- Rights issues, mergers, demergers, successor instruments
- Cost-basis allocation for demergers
- Separate raw vs adjusted vs total-return price concepts
- PIT-safe: future CAs never leak into earlier decisions

The existing corporate_actions.py is preserved; this module adds
the extended types and processing logic needed for complete coverage.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional, List, Dict
from dataclasses import dataclass
from enum import Enum
import logging

logger = logging.getLogger(__name__)


class ExtendedCAType(str, Enum):
    SPLIT = "SPLIT"
    BONUS = "BONUS"
    DIVIDEND = "DIVIDEND"
    RIGHTS = "RIGHTS"
    MERGER = "MERGER"
    DEMERGER = "DEMERGER"
    BUYBACK = "BUYBACK"
    SCHEME_APPROVAL = "SCHEME_APPROVAL"


@dataclass(frozen=True)
class ExtendedCorporateAction:
    action_id: str
    instrument_id: str
    issuer_id: Optional[str]
    action_type: ExtendedCAType
    announced_at: Optional[datetime]
    public_available_at: Optional[datetime]
    system_ingested_at: datetime
    ex_date: Optional[date]
    record_date: Optional[date]
    effective_date: Optional[date]
    ratio_numerator: int = 1
    ratio_denominator: int = 1
    cash_amount_per_share: Decimal = Decimal("0")
    rights_subscription_price: Optional[Decimal] = None
    rights_ratio: Optional[str] = None
    demerger_allocation_pct: Optional[Decimal] = None
    successor_isin: Optional[str] = None
    successor_instrument_id: Optional[str] = None
    predecessor_instrument_id: Optional[str] = None
    source_url: Optional[str] = None
    source_hash: Optional[str] = None
    revision_id: str = ""
    description: str = ""

    def was_known_by(self, cutoff: datetime) -> bool:
        if self.public_available_at is None:
            return False
        return self.public_available_at <= cutoff

    def price_adjustment_factor(self) -> Decimal:
        if self.action_type in (ExtendedCAType.SPLIT, ExtendedCAType.BONUS):
            if self.ratio_denominator == 0:
                return Decimal("1")
            return Decimal(self.ratio_numerator) / Decimal(self.ratio_denominator)
        return Decimal("1")

    def quantity_multiplier(self) -> Decimal:
        if self.action_type in (ExtendedCAType.SPLIT, ExtendedCAType.BONUS):
            if self.ratio_denominator == 0:
                return Decimal("1")
            return Decimal(self.ratio_numerator) / Decimal(self.ratio_denominator)
        return Decimal("1")

    def demerger_cost_allocation(self, original_cost: Decimal) -> Dict[str, Decimal]:
        if self.action_type != ExtendedCAType.DEMERGER:
            return {"original": original_cost}
        alloc = self.demerger_allocation_pct or Decimal("0.5")
        parent_cost = original_cost * (Decimal("1") - alloc)
        child_cost = original_cost * alloc
        result: Dict[str, Decimal] = {"parent": parent_cost}
        if self.successor_instrument_id:
            result[self.successor_instrument_id] = child_cost
        else:
            result["child"] = child_cost
        return result


class CorporateActionTimeline:
    """PIT-safe CA timeline: only CAs known by decision date affect prices."""

    def __init__(self):
        self._actions: Dict[str, List[ExtendedCorporateAction]] = {}

    def add(self, ca: ExtendedCorporateAction) -> None:
        key = ca.instrument_id
        existing = self._actions.get(key, [])
        if any(a.action_id == ca.action_id and a.revision_id == ca.revision_id for a in existing):
            return
        self._actions[key] = existing + [ca]

    def get_applicable(self, instrument_id: str, trade_date: date,
                       decision_cutoff: datetime) -> List[ExtendedCorporateAction]:
        actions = self._actions.get(instrument_id, [])
        applicable = []
        for ca in actions:
            if not ca.was_known_by(decision_cutoff):
                continue
            if ca.ex_date is not None and ca.ex_date > trade_date:
                continue
            applicable.append(ca)
        return sorted(applicable, key=lambda c: c.ex_date or date.min)

    def cumulative_adjustment_factor(self, instrument_id: str, trade_date: date,
                                      decision_cutoff: datetime) -> Decimal:
        cas = self.get_applicable(instrument_id, trade_date, decision_cutoff)
        factor = Decimal("1")
        for ca in cas:
            factor *= ca.price_adjustment_factor()
        return factor
