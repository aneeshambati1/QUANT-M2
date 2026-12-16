"""Event-based historical position reconstruction tests."""
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.accounting.position_history import (
    PositionCorporateAction,
    PositionFill,
    PositionHistory,
    PositionHistoryIncompleteError,
    PositionSide,
)


START = date(2024, 1, 1)
END = date(2024, 12, 31)


def fill(security_id, day, side, quantity, sequence):
    return PositionFill(
        fill_id=uuid4(),
        security_id=security_id,
        trade_date=day,
        side=side,
        quantity=Decimal(quantity),
        sequence_number=sequence,
    )


def action(action_id, day, source, target, ratio, retain):
    return PositionCorporateAction(
        action_id=action_id,
        effective_date=day,
        source_security_id=source,
        target_security_id=target,
        quantity_ratio=Decimal(ratio),
        retain_source=retain,
        source_id="verified-exchange-circular",
        source_hash="sha256:fixture",
    )


def history(fills, actions=(), verified=True):
    return PositionHistory(
        fills=fills,
        corporate_actions=actions,
        coverage_start=START,
        coverage_end=END,
        coverage_verified=verified,
    )


def test_positions_reconstruct_buys_sells_and_same_security_split():
    security = uuid4()
    h = history(
        fills=[
            fill(security, date(2024, 1, 2), PositionSide.BUY, "10", 1),
            fill(security, date(2024, 6, 3), PositionSide.SELL, "3", 3),
        ],
        actions=[
            action("split-1", date(2024, 5, 1), security, security, "2", True),
        ],
    )
    before_split = h.positions_as_of(date(2024, 4, 30))
    after_split_before_sell = h.positions_as_of(date(2024, 5, 2))
    after_sell = h.positions_as_of(date(2024, 6, 4))

    assert before_split.quantity(security) == Decimal("10")
    assert after_split_before_sell.quantity(security) == Decimal("20")
    assert after_sell.quantity(security) == Decimal("17")
    assert after_sell.applied_action_ids == ("split-1",)


def test_merger_converts_source_quantity_to_successor_quantity():
    source, successor = uuid4(), uuid4()
    h = history(
        fills=[fill(source, date(2024, 1, 2), PositionSide.BUY, "100", 1)],
        actions=[action("merger-1", date(2024, 7, 1), source, successor, "0.5", False)],
    )
    snap = h.positions_as_of(date(2024, 7, 2))
    assert snap.quantity(source) == Decimal("0")
    assert snap.quantity(successor) == Decimal("50")


def test_demerger_retains_parent_and_adds_successor():
    parent, demerged = uuid4(), uuid4()
    h = history(
        fills=[fill(parent, date(2024, 1, 2), PositionSide.BUY, "40", 1)],
        actions=[action("demerger-1", date(2024, 8, 1), parent, demerged, "0.25", True)],
    )
    snap = h.positions_as_of(date(2024, 8, 2))
    assert snap.quantity(parent) == Decimal("40")
    assert snap.quantity(demerged) == Decimal("10")


def test_future_fills_and_actions_do_not_leak_into_earlier_snapshot():
    source, successor = uuid4(), uuid4()
    h = history(
        fills=[
            fill(source, date(2024, 1, 2), PositionSide.BUY, "20", 1),
            fill(source, date(2024, 10, 1), PositionSide.BUY, "5", 2),
        ],
        actions=[action("split-future", date(2024, 9, 1), source, source, "2", True)],
    )
    early = h.positions_as_of(date(2024, 6, 1))
    later = h.positions_as_of(date(2024, 10, 2))
    assert early.quantity(source) == Decimal("20")
    assert later.quantity(source) == Decimal("45")


def test_unverified_coverage_fails_closed_for_nav_use():
    security = uuid4()
    h = history(
        [fill(security, date(2024, 1, 2), PositionSide.BUY, "10", 1)],
        verified=False,
    )
    with pytest.raises(PositionHistoryIncompleteError, match="not been verified"):
        h.positions_as_of(date(2024, 2, 1))


def test_requested_date_outside_coverage_is_rejected():
    h = history([])
    with pytest.raises(PositionHistoryIncompleteError, match="outside"):
        h.positions_as_of(date(2023, 12, 31))


def test_oversell_in_replayed_events_is_an_integrity_error():
    security = uuid4()
    h = history([
        fill(security, date(2024, 1, 2), PositionSide.BUY, "5", 1),
        fill(security, date(2024, 1, 3), PositionSide.SELL, "6", 2),
    ])
    with pytest.raises(PositionHistoryIncompleteError, match="exceeds reconstructed position"):
        h.positions_as_of(date(2024, 1, 4))


def test_duplicate_fill_and_action_ids_are_rejected():
    security = uuid4()
    duplicate = fill(security, date(2024, 1, 2), PositionSide.BUY, "5", 1)
    with pytest.raises(ValueError, match="duplicate fill"):
        history([duplicate, duplicate])
    duplicate_action = action("same", date(2024, 2, 1), security, security, "2", True)
    with pytest.raises(ValueError, match="duplicate corporate-action"):
        history([], [duplicate_action, duplicate_action])
