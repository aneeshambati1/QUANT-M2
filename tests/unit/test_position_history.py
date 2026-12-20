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


def history(fills, actions=(), verified=True, opening_positions=None):
    return PositionHistory(
        fills=fills,
        corporate_actions=actions,
        coverage_start=START,
        coverage_end=END,
        coverage_verified=verified,
        opening_positions=opening_positions,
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


def test_opening_positions_seed_history_before_start_day_actions_and_fills():
    security, successor = uuid4(), uuid4()
    h = history(
        fills=[
            fill(security, date(2024, 1, 3), PositionSide.SELL, "3", 1),
        ],
        actions=[
            action("opening-split", date(2024, 1, 1), security, security, "2", True),
            action("opening-demerger", date(2024, 1, 2), security, successor, "0.25", True),
        ],
        opening_positions={security: Decimal("10")},
    )
    snap = h.positions_as_of(date(2024, 1, 4))
    # Opening 10 -> split 20 -> demerger retains 20 and adds 5 -> sell 3.
    assert snap.quantity(security) == Decimal("17")
    assert snap.quantity(successor) == Decimal("5")
    assert snap.applied_action_ids == ("opening-split", "opening-demerger")


def test_opening_position_quantities_are_strictly_validated():
    security = uuid4()
    with pytest.raises(ValueError, match="non-negative Decimals"):
        history([], opening_positions={security: Decimal("-1")})
    with pytest.raises(ValueError, match="non-negative Decimals"):
        history([], opening_positions={security: Decimal("NaN")})
    with pytest.raises(TypeError, match="canonical UUIDs"):
        history([], opening_positions={"RELIANCE": Decimal("10")})


def test_event_store_constructor_accepts_opening_positions():
    # The event-store adapter must preserve the same seed semantics as direct
    # PositionHistory construction, even when the captured window starts mid-life.
    from quant_next.execution.event_store import EventStore

    security = uuid4()
    position_history = PositionHistory.from_event_store(
        EventStore(),
        corporate_actions=(),
        coverage_start=START,
        coverage_end=END,
        coverage_verified=True,
        opening_positions={security: Decimal("7")},
    )
    assert position_history.positions_as_of(date(2024, 1, 2)).quantity(security) == Decimal("7")


def test_event_store_fill_timestamp_is_converted_to_exchange_session_date():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from quant_next.execution.events import (
        EventType, FillReceivedEvent, OrderSide,
    )

    security, order_id, fill_id = uuid4(), uuid4(), uuid4()
    event = FillReceivedEvent(
        event_id=uuid4(),
        event_type=EventType.FILL_RECEIVED,
        timestamp=datetime(2024, 1, 1, 19, 30, tzinfo=timezone.utc),
        order_id=order_id,
        security_id=security,
        sequence_number=1,
        fill_id=fill_id,
        fill_quantity=Decimal("10"),
        fill_price=Decimal("100"),
    )

    class StubEventStore:
        def get_all_events(self):
            return [event]

        def get_order_state(self, requested_order_id):
            assert requested_order_id == order_id
            return SimpleNamespace(side=OrderSide.BUY)

    position_history = PositionHistory.from_event_store(
        StubEventStore(),
        corporate_actions=(),
        coverage_start=date(2024, 1, 1),
        coverage_end=date(2024, 12, 31),
        coverage_verified=True,
    )

    # 19:30 UTC on Jan 1 is 01:00 IST on Jan 2.
    assert position_history.positions_as_of(date(2024, 1, 1)).quantity(security) == Decimal("0")
    assert position_history.positions_as_of(date(2024, 1, 2)).quantity(security) == Decimal("10")


def test_event_store_naive_fill_requires_broker_trade_date_override():
    from datetime import datetime
    from types import SimpleNamespace

    from quant_next.execution.events import (
        EventType, FillReceivedEvent, OrderSide,
    )

    security, order_id, fill_id = uuid4(), uuid4(), uuid4()
    event = FillReceivedEvent(
        event_id=uuid4(),
        event_type=EventType.FILL_RECEIVED,
        timestamp=datetime(2024, 1, 2, 1, 0),
        order_id=order_id,
        security_id=security,
        sequence_number=1,
        fill_id=fill_id,
        fill_quantity=Decimal("5"),
        fill_price=Decimal("100"),
    )

    class StubEventStore:
        def get_all_events(self):
            return [event]

        def get_order_state(self, requested_order_id):
            return SimpleNamespace(side=OrderSide.BUY)

    with pytest.raises(PositionHistoryIncompleteError, match="naive timestamp"):
        PositionHistory.from_event_store(
            StubEventStore(),
            corporate_actions=(),
            coverage_start=START,
            coverage_end=END,
            coverage_verified=True,
        )

    mapped = PositionHistory.from_event_store(
        StubEventStore(),
        corporate_actions=(),
        coverage_start=START,
        coverage_end=END,
        coverage_verified=True,
        trade_dates_by_fill_id={fill_id: date(2024, 1, 3)},
    )
    assert mapped.positions_as_of(date(2024, 1, 3)).quantity(security) == Decimal("5")


def test_position_fill_rejects_non_decimal_non_finite_and_invalid_identity():
    security = uuid4()
    with pytest.raises(ValueError, match="positive finite Decimal"):
        PositionFill(uuid4(), security, START, PositionSide.BUY, Decimal("NaN"), 1)
    with pytest.raises(ValueError, match="positive finite Decimal"):
        PositionFill(uuid4(), security, START, PositionSide.BUY, 1.0, 1)
    with pytest.raises(TypeError, match="canonical UUIDs"):
        PositionFill(uuid4(), "RELIANCE", START, PositionSide.BUY, Decimal("1"), 1)
    with pytest.raises(ValueError, match="non-negative integer"):
        PositionFill(uuid4(), security, START, PositionSide.BUY, Decimal("1"), True)


def test_corporate_action_rejects_non_finite_ratio_and_non_boolean_retention():
    security = uuid4()
    with pytest.raises(ValueError, match="positive finite Decimal"):
        PositionCorporateAction(
            "bad-ratio", START, security, security, Decimal("Infinity"),
            True, "source",
        )
    with pytest.raises(TypeError, match="retain_source"):
        PositionCorporateAction(
            "bad-retention", START, security, security, Decimal("2"),
            1, "source",
        )


def test_position_history_rejects_untyped_coverage_attestation():
    with pytest.raises(TypeError, match="coverage_verified must be a boolean"):
        PositionHistory(
            fills=(),
            corporate_actions=(),
            coverage_start=START,
            coverage_end=END,
            coverage_verified="yes",
        )

def test_event_store_rejects_trade_date_override_for_unknown_fill():
    from quant_next.execution.event_store import EventStore

    with pytest.raises(PositionHistoryIncompleteError, match="unknown fill IDs"):
        PositionHistory.from_event_store(
            EventStore(),
            corporate_actions=(),
            coverage_start=START,
            coverage_end=END,
            coverage_verified=True,
            trade_dates_by_fill_id={uuid4(): date(2024, 1, 2)},
        )
