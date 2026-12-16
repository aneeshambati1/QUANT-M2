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
    revision_number: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "action_type", ExtendedCAType(self.action_type))
        if not self.action_id.strip() or not self.instrument_id.strip():
            raise ValueError("corporate-action and instrument IDs are required")
        if self.revision_number < 1:
            raise ValueError("revision_number must be positive")
        if self.system_ingested_at.tzinfo is None or self.system_ingested_at.utcoffset() is None:
            raise ValueError("system_ingested_at must be timezone-aware")
        for field_name in ("public_available_at", "announced_at"):
            value = getattr(self, field_name)
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError(f"{field_name} must be timezone-aware")
        if self.public_available_at is not None and self.system_ingested_at < self.public_available_at:
            raise ValueError("system_ingested_at cannot precede public_available_at")
        if self.action_type in (ExtendedCAType.SPLIT, ExtendedCAType.BONUS):
            if self.ratio_numerator <= 0 or self.ratio_denominator <= 0:
                raise ValueError("split/bonus ratios must be strictly positive")
        if self.action_type == ExtendedCAType.DEMERGER:
            if self.demerger_allocation_pct is None:
                raise ValueError("demerger_allocation_pct is required; no default allocation is assumed")
            if not Decimal("0") <= self.demerger_allocation_pct <= Decimal("1"):
                raise ValueError("demerger_allocation_pct must be in [0, 1]")

    def was_known_by(self, cutoff: datetime) -> bool:
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("decision_cutoff must be timezone-aware")
        if self.public_available_at is None:
            return False
        cutoff_utc = cutoff.astimezone(timezone.utc)
        return (
            self.public_available_at.astimezone(timezone.utc) <= cutoff_utc
            and self.system_ingested_at.astimezone(timezone.utc) <= cutoff_utc
        )

    def price_adjustment_factor(self) -> Decimal:
        if self.action_type in (ExtendedCAType.SPLIT, ExtendedCAType.BONUS):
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
        if self.demerger_allocation_pct is None:
            raise ValueError("demerger cost allocation has not been verified")
        alloc = self.demerger_allocation_pct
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
        same_revision = [
            action for action in existing
            if action.action_id == ca.action_id
            and action.revision_number == ca.revision_number
        ]
        if same_revision:
            if same_revision[0] == ca:
                return
            raise ValueError(
                f"conflicting payloads for corporate action {ca.action_id} revision {ca.revision_number}"
            )
        self._actions[key] = existing + [ca]

    def get_applicable(self, instrument_id: str, trade_date: date,
                       decision_cutoff: datetime) -> List[ExtendedCorporateAction]:
        actions = self._actions.get(instrument_id, [])
        known_by_id: Dict[str, List[ExtendedCorporateAction]] = {}
        for ca in actions:
            if ca.was_known_by(decision_cutoff):
                known_by_id.setdefault(ca.action_id, []).append(ca)

        # Resolve latest revision before applying ex-date. A correction may move
        # or cancel an action; filtering first would leak the old revision.
        selected: List[ExtendedCorporateAction] = []
        for action_id, revisions in known_by_id.items():
            highest = max(item.revision_number for item in revisions)
            latest = [item for item in revisions if item.revision_number == highest]
            if len(latest) != 1:
                raise ValueError(f"ambiguous latest revision for corporate action {action_id}")
            selected.append(latest[0])

        applicable = [
            ca for ca in selected
            if ca.ex_date is not None and ca.ex_date <= trade_date
        ]
        return sorted(applicable, key=lambda c: (c.ex_date or date.min, c.action_id))

    def cumulative_adjustment_factor(self, instrument_id: str, trade_date: date,
                                      decision_cutoff: datetime) -> Decimal:
        cas = self.get_applicable(instrument_id, trade_date, decision_cutoff)
        factor = Decimal("1")
        for ca in cas:
            factor *= ca.price_adjustment_factor()
        return factor
