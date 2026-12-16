"""SQLite-backed append-only journal for execution events."""
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Tuple
from uuid import UUID

from quant_next.execution.events import (
    ExecutionEvent, EventType, OrderCreatedEvent, OrderSubmittedEvent,
    FillReceivedEvent, OrderCancelledEvent, OrderRejectedEvent,
    OrderSide, OrderType,
)

_ENUM_TYPES = {c.__name__: c for c in (EventType, OrderSide, OrderType)}
_EVENT_TYPES = {
    EventType.ORDER_CREATED: OrderCreatedEvent,
    EventType.ORDER_SUBMITTED: OrderSubmittedEvent,
    EventType.FILL_RECEIVED: FillReceivedEvent,
    EventType.ORDER_CANCELLED: OrderCancelledEvent,
    EventType.ORDER_REJECTED: OrderRejectedEvent,
}


def _encode(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, UUID):
        return {"__quant_type__": "uuid", "value": str(value)}
    if isinstance(value, datetime):
        return {"__quant_type__": "datetime", "value": value.isoformat()}
    if isinstance(value, date):
        return {"__quant_type__": "date", "value": value.isoformat()}
    if isinstance(value, Decimal):
        return {"__quant_type__": "decimal", "value": str(value)}
    if isinstance(value, Enum):
        return {"__quant_type__": "enum", "class": type(value).__name__, "value": value.value}
    if isinstance(value, dict):
        return {str(k): _encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(v) for v in value]
    raise TypeError(f"Unsupported event value type: {type(value).__name__}")


def _decode(value: Dict[str, Any]) -> Any:
    kind = value.get("__quant_type__")
    if kind is None:
        return value
    raw = value.get("value")
    if kind == "uuid":
        return UUID(raw)
    if kind == "datetime":
        return datetime.fromisoformat(raw)
    if kind == "date":
        return date.fromisoformat(raw)
    if kind == "decimal":
        return Decimal(raw)
    if kind == "enum":
        enum_cls = _ENUM_TYPES.get(value.get("class"))
        if enum_cls is None:
            raise ValueError(f"Unknown event enum {value.get('class')}")
        return enum_cls(raw)
    raise ValueError(f"Unknown event value type {kind}")


def serialize_execution_event(event: ExecutionEvent) -> str:
    from dataclasses import fields
    payload = {f.name: _encode(getattr(event, f.name)) for f in fields(event)}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def deserialize_execution_event(payload: str) -> ExecutionEvent:
    data = json.loads(payload, object_hook=_decode)
    kind = data.get("event_type")
    if not isinstance(kind, EventType):
        kind = EventType(kind)
        data["event_type"] = kind
    return _EVENT_TYPES.get(kind, ExecutionEvent)(**data)


class SQLiteExecutionEventJournal:
    """SQLite journal with immutable rows and FULL-synchronous commits."""

    def __init__(self, path: str):
        if not isinstance(path, str) or not path.strip():
            raise ValueError("journal path must be a non-empty string")
        if path != ":memory:":
            Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS execution_events (
                sequence_number INTEGER NOT NULL UNIQUE,
                event_id TEXT PRIMARY KEY,
                content_hash TEXT NOT NULL UNIQUE,
                payload_version INTEGER NOT NULL,
                payload_json TEXT NOT NULL
            )
        """)

    def append(self, sequence_number: int, event_id: str,
               content_hash: str, payload_json: str) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    """INSERT INTO execution_events
                    (sequence_number,event_id,content_hash,payload_version,payload_json)
                    VALUES (?,?,?,1,?)""",
                    (sequence_number, event_id, content_hash, payload_json),
                )
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def load(self) -> List[Tuple[int, str, str, str]]:
        with self._lock:
            rows = self._db.execute(
                """SELECT sequence_number,event_id,content_hash,payload_json
                FROM execution_events ORDER BY sequence_number"""
            ).fetchall()
        return [(int(a), str(b), str(c), str(d)) for a,b,c,d in rows]

    def close(self) -> None:
        with self._lock:
            self._db.close()
