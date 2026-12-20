"""Adversarial integrity tests for the active SQLite execution journal."""
import json
import sqlite3
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.core.exceptions import ExecutionError
from quant_next.execution.event_store import EventStore
from quant_next.execution.events import (
    EventType,
    FillReceivedEvent,
    OrderCreatedEvent,
    OrderSubmittedEvent,
    OrderSide,
    OrderType,
)


def _create_event(*, sequence=0, metadata=None):
    return OrderCreatedEvent(
        event_id=uuid4(),
        event_type=EventType.ORDER_CREATED,
        timestamp=datetime(2026, 12, 17, 10, 0),
        order_id=uuid4(),
        security_id=uuid4(),
        sequence_number=sequence,
        metadata=metadata or {},
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("10"),
        price=Decimal("100"),
    )


def _fill_event(order):
    return FillReceivedEvent(
        event_id=uuid4(),
        event_type=EventType.FILL_RECEIVED,
        timestamp=datetime(2026, 12, 17, 10, 1),
        order_id=order.order_id,
        security_id=order.security_id,
        sequence_number=0,
        fill_quantity=Decimal("10"),
        fill_price=Decimal("100"),
        fees=Decimal("1"),
        broker_fill_id="broker-fill-001",
    )


def test_complete_event_digest_detects_tampered_fill_price(tmp_path):
    path = tmp_path / "execution.sqlite3"
    store = EventStore(journal_path=str(path))
    order = _create_event()
    store.append(order)
    store.append(OrderSubmittedEvent(
        event_id=uuid4(),
        event_type=EventType.ORDER_SUBMITTED,
        timestamp=datetime(2026, 12, 17, 10, 0, 30),
        order_id=order.order_id,
        security_id=order.security_id,
        sequence_number=0,
    ))
    store.append(_fill_event(order))
    store.close()

    # Simulate offline tampering by disabling only the test database trigger.
    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER execution_events_no_update")
    row = connection.execute(
        "SELECT payload_json FROM execution_events WHERE sequence_number = 3"
    ).fetchone()
    payload = json.loads(row[0])
    payload["fill_price"]["value"] = "101"
    connection.execute(
        "UPDATE execution_events SET payload_json = ? WHERE sequence_number = 3",
        (json.dumps(payload, sort_keys=True, separators=(",", ":")),),
    )
    connection.commit()
    connection.close()

    with pytest.raises(ExecutionError, match="content hash mismatch"):
        EventStore(journal_path=str(path))


def test_execution_journal_rejects_sequence_gaps_on_recovery(tmp_path):
    path = tmp_path / "execution.sqlite3"
    store = EventStore(journal_path=str(path))
    store.append(_create_event())
    store.append(_create_event())
    store.close()

    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER execution_events_no_delete")
    connection.execute("DELETE FROM execution_events WHERE sequence_number = 1")
    connection.commit()
    connection.close()

    with pytest.raises(ExecutionError, match="sequence"):
        EventStore(journal_path=str(path))


def test_execution_journal_rows_are_immutable(tmp_path):
    path = tmp_path / "execution.sqlite3"
    store = EventStore(journal_path=str(path))
    store.append(_create_event())
    connection = store._journal._db

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute(
            "UPDATE execution_events SET payload_json = '{}' WHERE sequence_number = 1"
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM execution_events WHERE sequence_number = 1")
    store.close()


def test_event_store_rejects_non_contiguous_caller_sequence():
    store = EventStore()
    with pytest.raises(ExecutionError, match="expected 1"):
        store.append(_create_event(sequence=3))


def test_execution_event_hash_rejects_non_finite_metadata():
    store = EventStore()
    event = _create_event(metadata={"bad_metric": float("nan")})
    with pytest.raises(ValueError, match="non-finite float"):
        store.append(event)
