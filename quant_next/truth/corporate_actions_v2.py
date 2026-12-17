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
    """PIT corporate action with explicit ratio semantics.

    For SPLIT, numerator/denominator is total post-split shares per old share
    (a 2:1 split is 2/1). For BONUS, it is bonus shares per existing share
    (a 1:1 bonus is 1/1, producing 2 total shares per old share).
    """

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
    source_id: Optional[str] = None
    availability_uncertain: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "action_type", ExtendedCAType(self.action_type))
        for field_name in ("action_id", "instrument_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")
        if self.issuer_id is not None and (
            not isinstance(self.issuer_id, str) or not self.issuer_id.strip()
        ):
            raise ValueError("issuer_id must be a non-empty string or None")
        if isinstance(self.revision_number, bool) or (
            not isinstance(self.revision_number, int) or self.revision_number < 1
        ):
            raise ValueError("revision_number must be a positive integer")
        if not isinstance(self.revision_id, str):
            raise TypeError("revision_id must be a string")
        if not isinstance(self.description, str):
            raise TypeError("description must be a string")
        if not isinstance(self.system_ingested_at, datetime) or (
            self.system_ingested_at.tzinfo is None
            or self.system_ingested_at.utcoffset() is None
        ):
            raise ValueError("system_ingested_at must be timezone-aware")
        for field_name in ("public_available_at", "announced_at"):
            value = getattr(self, field_name)
            if value is not None and (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise ValueError(f"{field_name} must be timezone-aware")
        if (
            self.announced_at is not None
            and self.public_available_at is not None
            and self.public_available_at < self.announced_at
        ):
            raise ValueError("public_available_at cannot precede announced_at")
        if self.public_available_at is not None and self.system_ingested_at < self.public_available_at:
            raise ValueError("system_ingested_at cannot precede public_available_at")
        for field_name in ("ex_date", "record_date", "effective_date"):
            value = getattr(self, field_name)
            if value is not None and type(value) is not date:
                raise TypeError(f"{field_name} must be datetime.date or None")
        if (
            self.ex_date is not None
            and self.record_date is not None
            and self.record_date < self.ex_date
        ):
            raise ValueError("record_date must be on or after ex_date")
        for field_name in (
            "successor_isin", "successor_instrument_id",
            "predecessor_instrument_id", "source_url", "source_hash", "source_id",
        ):
            value = getattr(self, field_name)
            if value is not None and (
                not isinstance(value, str) or not value.strip()
            ):
                raise ValueError(f"{field_name} must be a non-empty string or None")
        if not isinstance(self.availability_uncertain, bool):
            raise TypeError("availability_uncertain must be a boolean")
        if (
            not isinstance(self.cash_amount_per_share, Decimal)
            or not self.cash_amount_per_share.is_finite()
            or self.cash_amount_per_share < 0
        ):
            raise ValueError("cash_amount_per_share must be a non-negative finite Decimal")
        if isinstance(self.ratio_numerator, bool) or not isinstance(self.ratio_numerator, int):
            raise TypeError("ratio_numerator must be an integer")
        if isinstance(self.ratio_denominator, bool) or not isinstance(self.ratio_denominator, int):
            raise TypeError("ratio_denominator must be an integer")
        if self.ratio_numerator <= 0 or self.ratio_denominator <= 0:
            raise ValueError("corporate-action ratios must be strictly positive integers")
        if self.rights_subscription_price is not None and (
            not isinstance(self.rights_subscription_price, Decimal)
            or not self.rights_subscription_price.is_finite()
            or self.rights_subscription_price <= 0
        ):
            raise ValueError("rights_subscription_price must be a positive finite Decimal or None")
        if self.rights_ratio is not None and (
            not isinstance(self.rights_ratio, str) or not self.rights_ratio.strip()
        ):
            raise ValueError("rights_ratio must be a non-empty string or None")
        if self.action_type == ExtendedCAType.RIGHTS and (
            self.rights_subscription_price is None or self.rights_ratio is None
        ):
            raise ValueError("rights issues require rights_ratio and rights_subscription_price")
        if self.rights_ratio is not None:
            parts = self.rights_ratio.split(":")
            if (
                len(parts) != 2
                or any(not part.isdigit() or int(part) <= 0 for part in parts)
            ):
                raise ValueError("rights_ratio must be positive 'new_shares:existing_shares'")
        if self.action_type in {
            ExtendedCAType.SPLIT, ExtendedCAType.BONUS,
            ExtendedCAType.DIVIDEND, ExtendedCAType.RIGHTS,
        } and self.ex_date is None:
            raise ValueError(f"{self.action_type.value} requires an ex_date")
        if self.action_type == ExtendedCAType.BUYBACK and (
            self.record_date is None and self.effective_date is None
        ):
            raise ValueError("buyback requires a record_date or effective_date")
        if self.action_type in {ExtendedCAType.MERGER, ExtendedCAType.DEMERGER} and (
            self.successor_instrument_id is None and self.successor_isin is None
        ):
            raise ValueError("merger/demerger requires a successor instrument or ISIN")
        if self.action_type == ExtendedCAType.DEMERGER:
            if self.demerger_allocation_pct is None:
                raise ValueError("demerger_allocation_pct is required; no default allocation is assumed")
            if (
                not isinstance(self.demerger_allocation_pct, Decimal)
                or not self.demerger_allocation_pct.is_finite()
                or not Decimal("0") <= self.demerger_allocation_pct <= Decimal("1")
            ):
                raise ValueError("demerger_allocation_pct must be a finite Decimal in [0, 1]")
        elif self.demerger_allocation_pct is not None:
            if (
                not isinstance(self.demerger_allocation_pct, Decimal)
                or not self.demerger_allocation_pct.is_finite()
                or not Decimal("0") <= self.demerger_allocation_pct <= Decimal("1")
            ):
                raise ValueError("demerger_allocation_pct must be a finite Decimal in [0, 1]")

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
        """Historical-price multiplier for split/bonus actions.

        A 2-for-1 split doubles shares and halves the comparable historical
        price, so the price factor is denominator / numerator. Cash dividends
        and rights issues require a reference close and use the method below.
        """
        if self.action_type == ExtendedCAType.SPLIT:
            return Decimal(self.ratio_denominator) / Decimal(self.ratio_numerator)
        if self.action_type == ExtendedCAType.BONUS:
            return Decimal(self.ratio_denominator) / Decimal(
                self.ratio_numerator + self.ratio_denominator
            )
        return Decimal("1")

    def quantity_multiplier(self) -> Decimal:
        """Share-count multiplier for split/bonus actions."""
        if self.action_type == ExtendedCAType.SPLIT:
            return Decimal(self.ratio_numerator) / Decimal(self.ratio_denominator)
        if self.action_type == ExtendedCAType.BONUS:
            return Decimal(
                self.ratio_numerator + self.ratio_denominator
            ) / Decimal(self.ratio_denominator)
        return Decimal("1")

    def price_adjustment_factor_for_reference(
        self, previous_close: Decimal
    ) -> Decimal:
        """Return a price multiplier using the prior session's raw close.

        Dividends and rights issues are reference-price dependent; treating
        them as a constant factor would be incorrect.
        """
        if (
            not isinstance(previous_close, Decimal)
            or not previous_close.is_finite()
            or previous_close <= 0
        ):
            raise ValueError("previous_close must be a positive finite Decimal")
        if self.action_type in (ExtendedCAType.SPLIT, ExtendedCAType.BONUS):
            return self.price_adjustment_factor()
        if self.action_type == ExtendedCAType.DIVIDEND:
            adjusted_close = previous_close - self.cash_amount_per_share
            if adjusted_close <= 0:
                raise ValueError("dividend cannot be greater than or equal to previous_close")
            return adjusted_close / previous_close
        if self.action_type == ExtendedCAType.RIGHTS:
            new_shares, existing_shares = (
                int(part) for part in self.rights_ratio.split(":")
            )
            terp = (
                Decimal(existing_shares) * previous_close
                + Decimal(new_shares) * self.rights_subscription_price
            ) / Decimal(existing_shares + new_shares)
            return terp / previous_close
        return Decimal("1")

    def demerger_cost_allocation(self, original_cost: Decimal) -> Dict[str, Decimal]:
        if (
            not isinstance(original_cost, Decimal)
            or not original_cost.is_finite()
            or original_cost < 0
        ):
            raise ValueError("original_cost must be a non-negative finite Decimal")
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
        if not isinstance(ca, ExtendedCorporateAction):
            raise TypeError("ca must be an ExtendedCorporateAction")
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
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("instrument_id must be a non-empty string")
        if type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if (
            not isinstance(decision_cutoff, datetime)
            or decision_cutoff.tzinfo is None
            or decision_cutoff.utcoffset() is None
        ):
            raise ValueError("decision_cutoff must be timezone-aware")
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


    def get_historical_adjusting_actions(
        self, instrument_id: str, trade_date: date, as_of_date: date,
        decision_cutoff: datetime, *, mode=None,
    ) -> List[ExtendedCorporateAction]:
        """Resolve corporate-action revisions for events after a bar and by as-of."""
        from quant_next.truth.pit_model import TemporalMode
        if mode is None:
            mode = TemporalMode.HISTORICAL_PUBLIC
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be an explicit TemporalMode")
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("instrument_id must be a non-empty string")
        if type(trade_date) is not date or type(as_of_date) is not date:
            raise TypeError("trade_date and as_of_date must be datetime.date values")
        if as_of_date < trade_date:
            raise ValueError("as_of_date cannot precede trade_date")
        if not isinstance(decision_cutoff, datetime) or decision_cutoff.tzinfo is None or decision_cutoff.utcoffset() is None:
            raise ValueError("decision_cutoff must be timezone-aware")
        cutoff = decision_cutoff.astimezone(timezone.utc)
        eligible = []
        for action in self._actions.get(instrument_id, []):
            if mode is TemporalMode.HISTORICAL_PUBLIC:
                visible = (
                    not action.availability_uncertain
                    and action.public_available_at is not None
                    and action.public_available_at.astimezone(timezone.utc) <= cutoff
                )
            else:
                visible = action.system_ingested_at.astimezone(timezone.utc) <= cutoff
            if visible:
                eligible.append(action)
        by_id: Dict[str, List[ExtendedCorporateAction]] = {}
        for action in eligible:
            by_id.setdefault(action.action_id, []).append(action)
        selected = []
        for action_id, revisions in by_id.items():
            highest = max(item.revision_number for item in revisions)
            latest = [item for item in revisions if item.revision_number == highest]
            if len(latest) != 1:
                raise ValueError(f"ambiguous latest revision for corporate action {action_id}")
            action = latest[0]
            if action.ex_date is not None and trade_date < action.ex_date <= as_of_date:
                selected.append(action)
        return sorted(selected, key=lambda item: (item.ex_date or date.min, item.action_id))

    def cumulative_adjustment_factor(self, instrument_id: str, trade_date: date,
                                      decision_cutoff: datetime) -> Decimal:
        """Cumulative split/bonus historical-price multiplier.

        Dividend and rights adjustments require the relevant prior close and
        must use price_adjustment_factor_for_reference() per action.
        """
        cas = self.get_applicable(instrument_id, trade_date, decision_cutoff)
        factor = Decimal("1")
        for ca in cas:
            factor *= ca.price_adjustment_factor()
        return factor

    def historical_price_factor(
        self,
        instrument_id: str,
        trade_date: date,
        as_of_date: date,
        decision_cutoff: datetime,
        *,
        previous_close_by_ex_date: Optional[Dict[date, Decimal]] = None,
    ) -> Decimal:
        """Adjust a historical bar for actions effective after it and known by as-of.

        The action revision is selected using both public and ingestion clocks
        before its ex-date is considered. This avoids applying a later
        correction to an earlier replay. Dividend and rights factors require
        the raw close from the immediately preceding exchange session, supplied
        by the caller; missing reference data fails closed.

        Merger/demerger price continuity is intentionally unsupported here:
        those events require successor-instrument and valuation handling rather
        than a scalar adjustment to the predecessor's price series.
        """
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("instrument_id must be a non-empty string")
        if type(trade_date) is not date or type(as_of_date) is not date:
            raise TypeError("trade_date and as_of_date must be datetime.date values")
        if as_of_date < trade_date:
            raise ValueError("as_of_date cannot precede trade_date")
        if (
            not isinstance(decision_cutoff, datetime)
            or decision_cutoff.tzinfo is None
            or decision_cutoff.utcoffset() is None
        ):
            raise ValueError("decision_cutoff must be timezone-aware")
        references = previous_close_by_ex_date or {}
        known_by_id: Dict[str, List[ExtendedCorporateAction]] = {}
        for action in self._actions.get(instrument_id, []):
            if action.was_known_by(decision_cutoff):
                known_by_id.setdefault(action.action_id, []).append(action)

        factor = Decimal("1")
        for action_id, revisions in known_by_id.items():
            highest = max(item.revision_number for item in revisions)
            latest = [item for item in revisions if item.revision_number == highest]
            if len(latest) != 1:
                raise ValueError(f"ambiguous latest revision for corporate action {action_id}")
            action = latest[0]
            if action.ex_date is None or not trade_date < action.ex_date <= as_of_date:
                continue
            if action.action_type in (ExtendedCAType.MERGER, ExtendedCAType.DEMERGER):
                raise ValueError(
                    f"{action.action_type.value} {action_id} requires explicit successor-series handling"
                )
            if action.action_type in (ExtendedCAType.DIVIDEND, ExtendedCAType.RIGHTS):
                previous_close = references.get(action.ex_date)
                if previous_close is None:
                    raise ValueError(
                        f"missing prior-session raw close for {action.action_type.value} {action_id} "
                        f"on ex-date {action.ex_date}"
                    )
                factor *= action.price_adjustment_factor_for_reference(previous_close)
            else:
                factor *= action.price_adjustment_factor()
        if not factor.is_finite() or factor <= 0:
            raise ValueError("historical corporate-action factor must be positive and finite")
        return factor
