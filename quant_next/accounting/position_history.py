"""Point-in-time position reconstruction from fills and corporate actions.

The ledger is deliberately separate from the mutable current tax-lot book.
It replays immutable fills plus explicit corporate-action transformations.
A history is usable for historical NAV only when the operator has attested
that fill and corporate-action coverage is complete for the requested date.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Iterable, Mapping, Optional, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo

from quant_next.execution.events import FillReceivedEvent, OrderSide


class PositionHistoryIncompleteError(RuntimeError):
    """Raised when a point-in-time position answer lacks complete source coverage."""


class PositionSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class PositionFill:
    fill_id: UUID
    security_id: UUID
    trade_date: date
    side: PositionSide
    quantity: Decimal
    sequence_number: int

    def __post_init__(self) -> None:
        if not isinstance(self.fill_id, UUID) or not isinstance(self.security_id, UUID):
            raise TypeError("fill_id and security_id must be canonical UUIDs")
        if type(self.trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if not isinstance(self.side, PositionSide):
            raise TypeError("side must be a PositionSide")
        if (
            not isinstance(self.quantity, Decimal)
            or not self.quantity.is_finite()
            or self.quantity <= 0
        ):
            raise ValueError("fill quantity must be a positive finite Decimal")
        if (
            isinstance(self.sequence_number, bool)
            or not isinstance(self.sequence_number, int)
            or self.sequence_number < 0
        ):
            raise ValueError("sequence_number must be a non-negative integer")


@dataclass(frozen=True)
class PositionCorporateAction:
    """A verified quantity transformation effective before that session's fills.

    Same-security actions (split/bonus) multiply the share quantity in place.
    Cross-security actions can retain the source (demerger) or replace it
    (merger/conversion). Rights subscriptions should be represented as a BUY
    fill only when an actual allotment has occurred.
    """

    action_id: str
    effective_date: date
    source_security_id: UUID
    target_security_id: UUID
    quantity_ratio: Decimal
    retain_source: bool
    source_id: str
    source_hash: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id.strip():
            raise ValueError("corporate action ID is required")
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ValueError("corporate action source ID is required")
        if type(self.effective_date) is not date:
            raise TypeError("corporate-action effective_date must be a datetime.date")
        if not isinstance(self.source_security_id, UUID) or not isinstance(self.target_security_id, UUID):
            raise TypeError("corporate-action security IDs must be canonical UUIDs")
        if (
            not isinstance(self.quantity_ratio, Decimal)
            or not self.quantity_ratio.is_finite()
            or self.quantity_ratio <= 0
        ):
            raise ValueError("corporate-action quantity ratio must be a positive finite Decimal")
        if not isinstance(self.retain_source, bool):
            raise TypeError("retain_source must be a boolean")
        if self.source_hash is not None and (
            not isinstance(self.source_hash, str) or not self.source_hash.strip()
        ):
            raise ValueError("source_hash must be a non-empty string or None")


@dataclass(frozen=True)
class PositionHistorySnapshot:
    as_of: date
    positions: Tuple[Tuple[UUID, Decimal], ...]
    source_coverage_verified: bool
    coverage_start: date
    coverage_end: date
    applied_action_ids: Tuple[str, ...]

    def quantity(self, security_id: UUID) -> Decimal:
        return dict(self.positions).get(security_id, Decimal("0"))

    @property
    def total_positions(self) -> int:
        return sum(1 for _, quantity in self.positions if quantity > 0)


class PositionHistory:
    """Reconstruct settled/economic share quantities as-of a trade date.

    The output is an economic position view, not a broker-settlement ledger.
    Fill side and trade date are taken from immutable execution events. The
    caller must supply a verified corporate-action history, explicit opening
    positions at the start of its coverage window (when the account was not
    flat), and attest complete source coverage; otherwise historical NAV use
    fails closed. Opening quantities represent holdings immediately before
    actions and fills on coverage_start.
    """

    def __init__(
        self,
        fills: Iterable[PositionFill],
        corporate_actions: Iterable[PositionCorporateAction],
        coverage_start: date,
        coverage_end: date,
        coverage_verified: bool,
        opening_positions: Optional[Mapping[UUID, Decimal]] = None,
    ) -> None:
        if type(coverage_start) is not date or type(coverage_end) is not date:
            raise TypeError("position-history coverage bounds must be datetime.date values")
        if coverage_end < coverage_start:
            raise ValueError("position-history coverage interval is reversed")
        if not isinstance(coverage_verified, bool):
            raise TypeError("coverage_verified must be a boolean")
        fill_list = tuple(fills)
        action_list = tuple(corporate_actions)
        if any(not isinstance(item, PositionFill) for item in fill_list):
            raise TypeError("fills must contain PositionFill values")
        if any(not isinstance(item, PositionCorporateAction) for item in action_list):
            raise TypeError("corporate_actions must contain PositionCorporateAction values")
        fill_ids = [item.fill_id for item in fill_list]
        action_ids = [item.action_id for item in action_list]
        if len(set(fill_ids)) != len(fill_ids):
            raise ValueError("duplicate fill IDs in position history")
        if len(set(action_ids)) != len(action_ids):
            raise ValueError("duplicate corporate-action IDs in position history")
        if any(not coverage_start <= item.trade_date <= coverage_end for item in fill_list):
            raise ValueError("fill lies outside declared source coverage")
        if any(not coverage_start <= item.effective_date <= coverage_end for item in action_list):
            raise ValueError("corporate action lies outside declared source coverage")
        self._fills = tuple(sorted(
            fill_list, key=lambda item: (item.trade_date, item.sequence_number, str(item.fill_id))
        ))
        self._actions = tuple(sorted(
            action_list, key=lambda item: (item.effective_date, item.action_id)
        ))
        seed_positions: dict[UUID, Decimal] = {}
        for security_id, quantity in (opening_positions or {}).items():
            if not isinstance(security_id, UUID):
                raise TypeError("opening position keys must be canonical UUIDs")
            if (
                not isinstance(quantity, Decimal)
                or not quantity.is_finite()
                or quantity < 0
            ):
                raise ValueError("opening position quantities must be finite non-negative Decimals")
            if quantity > 0:
                seed_positions[security_id] = quantity
        self._opening_positions = seed_positions
        self.coverage_start = coverage_start
        self.coverage_end = coverage_end
        self.coverage_verified = coverage_verified

    @classmethod
    def from_event_store(
        cls,
        event_store,
        corporate_actions: Iterable[PositionCorporateAction],
        coverage_start: date,
        coverage_end: date,
        coverage_verified: bool,
        trade_dates_by_fill_id: Optional[Mapping[UUID, date]] = None,
        opening_positions: Optional[Mapping[UUID, Decimal]] = None,
        session_timezone: str = "Asia/Kolkata",
    ) -> "PositionHistory":
        """Build fill rows from the execution event store.

        A broker-confirmed trade-date override may be supplied by fill ID.
        Otherwise, timezone-aware event timestamps are converted into the
        configured exchange session timezone (Asia/Kolkata by default) before
        deriving the trade date. Naive timestamps require an explicit override.
        """
        overrides = dict(trade_dates_by_fill_id or {})
        if not isinstance(session_timezone, str) or not session_timezone.strip():
            raise ValueError("session_timezone must be a non-empty IANA timezone")
        exchange_timezone = ZoneInfo(session_timezone)
        if any(not isinstance(fill_id, UUID) for fill_id in overrides):
            raise TypeError("trade-date override keys must be fill UUIDs")
        if any(type(day) is not date for day in overrides.values()):
            raise TypeError("trade-date overrides must be datetime.date values")
        fills = []
        observed_fill_ids = set()
        for event in event_store.get_all_events():
            if not isinstance(event, FillReceivedEvent):
                continue
            observed_fill_ids.add(event.fill_id)
            state = event_store.get_order_state(event.order_id)
            if state is None:
                raise PositionHistoryIncompleteError(
                    f"execution fill {event.fill_id} has no order-side metadata"
                )
            timestamp = event.timestamp
            aware_timestamp = timestamp.tzinfo is not None and timestamp.utcoffset() is not None
            if not aware_timestamp and event.fill_id not in overrides:
                raise PositionHistoryIncompleteError(
                    f"fill {event.fill_id} has a naive timestamp and no broker trade-date override"
                )
            if event.fill_id in overrides:
                trade_date = overrides[event.fill_id]
            elif aware_timestamp:
                trade_date = timestamp.astimezone(exchange_timezone).date()
            else:
                raise PositionHistoryIncompleteError(
                    f"fill {event.fill_id} has no usable exchange trade date"
                )
            side = PositionSide.BUY if state.side is OrderSide.BUY else PositionSide.SELL
            fills.append(PositionFill(
                fill_id=event.fill_id,
                security_id=event.security_id,
                trade_date=trade_date,
                side=side,
                quantity=event.fill_quantity,
                sequence_number=event.sequence_number,
            ))
        unknown_overrides = set(overrides) - observed_fill_ids
        if unknown_overrides:
            raise PositionHistoryIncompleteError(
                "broker trade-date overrides reference unknown fill IDs: "
                + ", ".join(sorted(str(item) for item in unknown_overrides))
            )
        return cls(
            fills=fills,
            corporate_actions=corporate_actions,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            coverage_verified=coverage_verified,
            opening_positions=opening_positions,
        )

    def positions_as_of(
        self,
        as_of: date,
        require_complete: bool = True,
    ) -> PositionHistorySnapshot:
        if as_of < self.coverage_start or as_of > self.coverage_end:
            raise PositionHistoryIncompleteError(
                f"requested date {as_of} is outside position-history coverage "
                f"[{self.coverage_start}, {self.coverage_end}]"
            )
        if require_complete and not self.coverage_verified:
            raise PositionHistoryIncompleteError(
                "fill/corporate-action source coverage has not been verified"
            )

        positions: dict[UUID, Decimal] = dict(self._opening_positions)
        actions_by_date: dict[date, list[PositionCorporateAction]] = {}
        fills_by_date: dict[date, list[PositionFill]] = {}
        for action in self._actions:
            if action.effective_date <= as_of:
                actions_by_date.setdefault(action.effective_date, []).append(action)
        for fill in self._fills:
            if fill.trade_date <= as_of:
                fills_by_date.setdefault(fill.trade_date, []).append(fill)

        applied: list[str] = []
        timeline = sorted(set(actions_by_date) | set(fills_by_date))
        for session_date in timeline:
            # Corporate actions are effective before that session's executions.
            for action in actions_by_date.get(session_date, []):
                source_quantity = positions.get(action.source_security_id, Decimal("0"))
                if source_quantity <= 0:
                    applied.append(action.action_id)
                    continue
                transferred = source_quantity * action.quantity_ratio
                if action.source_security_id == action.target_security_id:
                    positions[action.source_security_id] = transferred
                else:
                    positions[action.target_security_id] = (
                        positions.get(action.target_security_id, Decimal("0")) + transferred
                    )
                    if not action.retain_source:
                        positions[action.source_security_id] = Decimal("0")
                applied.append(action.action_id)

            for fill in fills_by_date.get(session_date, []):
                current = positions.get(fill.security_id, Decimal("0"))
                if fill.side is PositionSide.BUY:
                    positions[fill.security_id] = current + fill.quantity
                else:
                    if current < fill.quantity:
                        raise PositionHistoryIncompleteError(
                            f"sell fill {fill.fill_id} exceeds reconstructed position "
                            f"({current} available, {fill.quantity} sold)"
                        )
                    positions[fill.security_id] = current - fill.quantity

        normalized = tuple(sorted(
            ((security_id, quantity) for security_id, quantity in positions.items() if quantity > 0),
            key=lambda item: str(item[0]),
        ))
        return PositionHistorySnapshot(
            as_of=as_of,
            positions=normalized,
            source_coverage_verified=self.coverage_verified,
            coverage_start=self.coverage_start,
            coverage_end=self.coverage_end,
            applied_action_ids=tuple(applied),
        )
