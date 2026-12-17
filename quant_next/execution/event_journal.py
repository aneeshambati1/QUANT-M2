"""SQLite-backed append-only journal for execution events."""
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
import json
import hashlib
import math
import re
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
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Execution event contains a non-finite float")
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
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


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
        columns = {
            row[1] for row in self._db.execute("PRAGMA table_info(execution_events)")
        }
        if "hash_version" not in columns:
            # Existing rows were written with the original base-event digest.
            self._db.execute(
                "ALTER TABLE execution_events "
                "ADD COLUMN hash_version INTEGER NOT NULL DEFAULT 1"
            )
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS paper_market_snapshots (
                session_date TEXT PRIMARY KEY,
                snapshot_id TEXT NOT NULL,
                provenance_ref TEXT NOT NULL,
                marks_json TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            )
        """)
        self._db.execute("""
            CREATE TRIGGER IF NOT EXISTS paper_market_snapshots_no_update
            BEFORE UPDATE ON paper_market_snapshots
            BEGIN
                SELECT RAISE(ABORT, 'paper market snapshots are immutable');
            END
        """)
        self._db.execute("""
            CREATE TRIGGER IF NOT EXISTS paper_market_snapshots_no_delete
            BEFORE DELETE ON paper_market_snapshots
            BEGIN
                SELECT RAISE(ABORT, 'paper market snapshots are immutable');
            END
        """)
        self._db.execute("""
            CREATE TRIGGER IF NOT EXISTS execution_events_no_update
            BEFORE UPDATE ON execution_events
            BEGIN
                SELECT RAISE(ABORT, 'execution journal is append-only');
            END
        """)
        self._db.execute("""
            CREATE TRIGGER IF NOT EXISTS execution_events_no_delete
            BEFORE DELETE ON execution_events
            BEGIN
                SELECT RAISE(ABORT, 'execution journal is append-only');
            END
        """)

    def append(self, sequence_number: int, event_id: str,
               content_hash: str, payload_json: str) -> None:
        if (
            isinstance(sequence_number, bool)
            or not isinstance(sequence_number, int)
            or sequence_number < 1
        ):
            raise ValueError("execution journal sequence must be a positive integer")
        try:
            canonical_event_id = str(UUID(event_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("execution journal event_id must be a UUID") from exc
        if canonical_event_id != event_id:
            raise ValueError("execution journal event_id must use canonical UUID format")
        if (
            not isinstance(content_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", content_hash) is None
        ):
            raise ValueError("execution journal content_hash must be lowercase SHA-256")
        if not isinstance(payload_json, str):
            raise TypeError("execution journal payload must be serialized JSON")
        try:
            event = deserialize_execution_event(payload_json)
        except Exception as exc:
            raise ValueError(f"execution journal payload is invalid: {exc}") from exc
        if str(event.event_id) != event_id or event.sequence_number != sequence_number:
            raise ValueError("execution journal columns do not match the serialized event")
        if event.compute_hash() != content_hash:
            raise ValueError("execution journal content_hash does not match full event payload")

        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                current = self._db.execute(
                    "SELECT COALESCE(MAX(sequence_number), 0) FROM execution_events"
                ).fetchone()[0]
                expected_sequence = int(current) + 1
                if sequence_number != expected_sequence:
                    raise ValueError(
                        f"execution journal sequence {sequence_number} is not the expected {expected_sequence}"
                    )
                self._db.execute(
                    """INSERT INTO execution_events
                    (sequence_number,event_id,content_hash,payload_version,hash_version,payload_json)
                    VALUES (?,?,?,1,2,?)""",
                    (sequence_number, event_id, content_hash, payload_json),
                )
                self._db.execute("COMMIT")
            except Exception:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def load(self) -> List[Tuple[int, str, str, str, int]]:
        with self._lock:
            integrity = self._db.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise ValueError(f"execution SQLite journal integrity check failed: {integrity}")
            rows = self._db.execute(
                """SELECT sequence_number,event_id,content_hash,payload_version,hash_version,payload_json
                FROM execution_events ORDER BY sequence_number"""
            ).fetchall()

        result: List[Tuple[int, str, str, str]] = []
        for expected_sequence, row in enumerate(rows, 1):
            sequence_number, event_id, content_hash, payload_version, hash_version, payload_json = row
            if (
                isinstance(sequence_number, bool)
                or not isinstance(sequence_number, int)
                or sequence_number != expected_sequence
            ):
                raise ValueError(
                    f"execution journal sequence {sequence_number!r} is not the expected {expected_sequence}"
                )
            if payload_version != 1:
                raise ValueError(f"unsupported execution journal payload version {payload_version!r}")
            if hash_version not in (1, 2):
                raise ValueError(f"unsupported execution journal hash version {hash_version!r}")
            try:
                canonical_event_id = str(UUID(event_id))
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError("execution journal contains an invalid event_id") from exc
            if canonical_event_id != event_id:
                raise ValueError("execution journal contains a non-canonical event_id")
            if (
                not isinstance(content_hash, str)
                or re.fullmatch(r"[0-9a-f]{64}", content_hash) is None
            ):
                raise ValueError("execution journal contains an invalid content_hash")
            try:
                event = deserialize_execution_event(payload_json)
            except Exception as exc:
                raise ValueError(f"execution journal contains an invalid event payload: {exc}") from exc
            if event.event_id != UUID(event_id) or event.sequence_number != sequence_number:
                raise ValueError("execution journal row does not match its serialized event")
            result.append((sequence_number, event_id, content_hash, payload_json, hash_version))
        return result


    def save_market_snapshot(self, session_date: date, snapshot_id: str,
                             provenance_ref: str, prices: Dict[UUID, Decimal]) -> str:
        """Persist one immutable, checksummed close-mark set for a session."""
        if type(session_date) is not date:
            raise TypeError("market snapshot session_date must be datetime.date")
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            raise ValueError("market snapshot snapshot_id must be non-empty")
        if not isinstance(provenance_ref, str) or not provenance_ref.strip():
            raise ValueError("market snapshot provenance_ref must be non-empty")
        if not isinstance(prices, dict) or not prices:
            raise ValueError("market snapshot requires a non-empty price map")
        encoded_marks = []
        for security_id, price in sorted(
            prices.items(),
            key=lambda item: item[0].hex if isinstance(item[0], UUID) else str(item[0]),
        ):
            if not isinstance(security_id, UUID):
                raise TypeError("market snapshot keys must be instrument UUIDs")
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError("market snapshot prices must be positive finite Decimals")
            encoded_marks.append({"instrument_id": str(security_id), "price": str(price)})
        payload = {
            "session_date": session_date.isoformat(),
            "snapshot_id": snapshot_id,
            "provenance_ref": provenance_ref,
            "marks": encoded_marks,
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        content_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        recorded_at = datetime.now(timezone.utc).isoformat()
        with self._lock:
            if self._db is None:
                raise RuntimeError("execution journal is closed")
            existing = self._db.execute(
                "SELECT snapshot_id, provenance_ref, marks_json, content_hash "
                "FROM paper_market_snapshots WHERE session_date=?",
                (session_date.isoformat(),),
            ).fetchone()
            if existing is not None:
                existing_payload = {
                    "session_date": session_date.isoformat(),
                    "snapshot_id": existing[0],
                    "provenance_ref": existing[1],
                    "marks": json.loads(existing[2]),
                }
                existing_canonical = json.dumps(
                    existing_payload, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, allow_nan=False,
                )
                verified_hash = hashlib.sha256(existing_canonical.encode("utf-8")).hexdigest()
                if verified_hash != existing[3]:
                    raise ValueError("stored paper market snapshot failed checksum validation")
                if existing[3] != content_hash:
                    raise ValueError(f"immutable market snapshot already exists for {session_date}")
                return content_hash
            self._db.execute(
                "INSERT INTO paper_market_snapshots "
                "(session_date,snapshot_id,provenance_ref,marks_json,content_hash,recorded_at) "
                "VALUES (?,?,?,?,?,?)",
                (
                    session_date.isoformat(), snapshot_id, provenance_ref,
                    json.dumps(encoded_marks, sort_keys=True, separators=(",", ":")),
                    content_hash, recorded_at,
                ),
            )
        return content_hash

    def get_market_snapshot(self, session_date: date) -> Dict[str, Any] | None:
        """Load and verify one immutable market-mark snapshot."""
        if type(session_date) is not date:
            raise TypeError("market snapshot session_date must be datetime.date")
        with self._lock:
            if self._db is None:
                raise RuntimeError("execution journal is closed")
            row = self._db.execute(
                "SELECT snapshot_id, provenance_ref, marks_json, content_hash, recorded_at "
                "FROM paper_market_snapshots WHERE session_date=?",
                (session_date.isoformat(),),
            ).fetchone()
        if row is None:
            return None
        marks = json.loads(row[2])
        payload = {
            "session_date": session_date.isoformat(),
            "snapshot_id": row[0],
            "provenance_ref": row[1],
            "marks": marks,
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if digest != row[3]:
            raise ValueError("stored paper market snapshot failed checksum validation")
        prices: Dict[UUID, Decimal] = {}
        for mark in marks:
            security_id = UUID(mark["instrument_id"])
            price = Decimal(mark["price"])
            if not price.is_finite() or price <= 0:
                raise ValueError("stored market snapshot contains an invalid price")
            if security_id in prices:
                raise ValueError("stored market snapshot contains duplicate instrument marks")
            prices[security_id] = price
        return {
            "session_date": session_date,
            "snapshot_id": row[0],
            "provenance_ref": row[1],
            "prices": prices,
            "content_hash": digest,
            "recorded_at": row[4],
        }


    def latest_market_snapshot(self) -> Dict[str, Any] | None:
        """Load the newest immutable market snapshot and verify its checksum."""
        with self._lock:
            if self._db is None:
                raise RuntimeError("execution journal is closed")
            row = self._db.execute(
                "SELECT session_date FROM paper_market_snapshots ORDER BY session_date DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return self.get_market_snapshot(date.fromisoformat(row[0]))

    def checkpoint(self) -> None:
        """Checkpoint WAL so a copied paper state is self-contained."""
        with self._lock:
            if self._db is None:
                return
            row = self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if row and int(row[0]) != 0:
                raise RuntimeError("SQLite execution journal WAL checkpoint is busy")

    def close(self) -> None:
        with self._lock:
            if self._db is None:
                return
            self.checkpoint()
            self._db.close()
            self._db = None
