"""Append-only single-use registry for frozen research holdouts.

The registry records snapshot and manifest digests before evaluation, then
permits exactly one evaluation digest. It does not itself encrypt or restrict
access to the underlying dataset; operational access controls must keep the
snapshot unavailable to model developers until the evaluation is authorised.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class SealedHoldoutError(RuntimeError):
    """Base error for sealed holdout lifecycle violations."""


class SealedHoldoutCorruptionError(SealedHoldoutError):
    """Raised when persisted holdout events fail integrity validation."""


def _timestamp(value: Optional[datetime], field: str) -> datetime:
    selected = value or datetime.now(timezone.utc)
    if (
        not isinstance(selected, datetime)
        or selected.tzinfo is None
        or selected.utcoffset() is None
    ):
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return selected.astimezone(timezone.utc)


def _digest(value: str, field: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class SealedHoldoutRegistry:
    """Local append-only, single-use holdout lifecycle registry.

    This is a single-writer research control, not a distributed lock service.
    Back it up with the trial ledger and keep the underlying holdout data in a
    separately access-controlled store.
    """

    FROZEN = "frozen"
    EVALUATED = "evaluated"

    def __init__(self, path: str | Path) -> None:
        raw_path = str(path)
        if not raw_path.strip():
            raise ValueError("holdout registry path must be non-empty")
        if raw_path != ":memory:":
            Path(raw_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.path = raw_path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(
            raw_path, timeout=30, isolation_level=None, check_same_thread=False
        )
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS holdout_events (
                event_id TEXT PRIMARY KEY,
                holdout_id TEXT NOT NULL,
                sequence_number INTEGER NOT NULL CHECK (sequence_number > 0),
                event_type TEXT NOT NULL CHECK (event_type IN ('frozen', 'evaluated')),
                occurred_at TEXT NOT NULL,
                snapshot_sha256 TEXT NOT NULL,
                manifest_sha256 TEXT NOT NULL,
                evaluation_sha256 TEXT,
                event_hash TEXT NOT NULL,
                UNIQUE (holdout_id, sequence_number)
            )
            """
        )
        self._db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_holdout_snapshot_single_identity
            ON holdout_events (snapshot_sha256)
            WHERE event_type = 'frozen'
            """
        )
        self._db.execute(
            """
            CREATE TRIGGER IF NOT EXISTS holdout_events_no_update
            BEFORE UPDATE ON holdout_events
            BEGIN
                SELECT RAISE(ABORT, 'sealed holdout registry is append-only');
            END
            """
        )
        self._db.execute(
            """
            CREATE TRIGGER IF NOT EXISTS holdout_events_no_delete
            BEFORE DELETE ON holdout_events
            BEGIN
                SELECT RAISE(ABORT, 'sealed holdout registry is append-only');
            END
            """
        )
        self.get_events()

    @staticmethod
    def _event_hash(
        event_id: str,
        holdout_id: str,
        sequence_number: int,
        event_type: str,
        occurred_at: str,
        snapshot_sha256: str,
        manifest_sha256: str,
        evaluation_sha256: Optional[str],
    ) -> str:
        payload = {
            "event_id": event_id,
            "holdout_id": holdout_id,
            "sequence_number": sequence_number,
            "event_type": event_type,
            "occurred_at": occurred_at,
            "snapshot_sha256": snapshot_sha256,
            "manifest_sha256": manifest_sha256,
            "evaluation_sha256": evaluation_sha256,
        }
        return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()

    def _append(
        self,
        holdout_id: str,
        event_type: str,
        occurred_at: datetime,
        snapshot_sha256: str,
        manifest_sha256: str,
        evaluation_sha256: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                last = self._db.execute(
                    """
                    SELECT sequence_number, event_type, occurred_at,
                           snapshot_sha256, manifest_sha256
                    FROM holdout_events WHERE holdout_id = ?
                    ORDER BY sequence_number DESC LIMIT 1
                    """,
                    (holdout_id,),
                ).fetchone()
                if event_type == self.FROZEN:
                    if last is not None:
                        raise SealedHoldoutError("holdout has already been frozen")
                    duplicate = self._db.execute(
                        """
                        SELECT holdout_id FROM holdout_events
                        WHERE event_type = 'frozen' AND snapshot_sha256 = ?
                        LIMIT 1
                        """,
                        (snapshot_sha256,),
                    ).fetchone()
                    if duplicate is not None:
                        raise SealedHoldoutError(
                            "a frozen snapshot cannot be registered under another holdout ID"
                        )
                    sequence = 1
                else:
                    if last is None:
                        raise SealedHoldoutError("holdout must be frozen before evaluation")
                    if last[1] != self.FROZEN:
                        raise SealedHoldoutError("sealed holdout has already been evaluated")
                    frozen_at = datetime.fromisoformat(last[2])
                    if occurred_at <= frozen_at:
                        raise SealedHoldoutError("holdout evaluation must occur after freeze")
                    if snapshot_sha256 != last[3] or manifest_sha256 != last[4]:
                        raise SealedHoldoutError(
                            "evaluation snapshot and manifest must match the frozen holdout"
                        )
                    sequence = int(last[0]) + 1

                occurred_text = occurred_at.isoformat()
                event_id = hashlib.sha256(
                    f"{holdout_id}:{sequence}:{occurred_text}:{event_type}".encode("utf-8")
                ).hexdigest()
                digest = self._event_hash(
                    event_id, holdout_id, sequence, event_type, occurred_text,
                    snapshot_sha256, manifest_sha256, evaluation_sha256,
                )
                self._db.execute(
                    """
                    INSERT INTO holdout_events (
                        event_id, holdout_id, sequence_number, event_type,
                        occurred_at, snapshot_sha256, manifest_sha256,
                        evaluation_sha256, event_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event_id, holdout_id, sequence, event_type, occurred_text,
                        snapshot_sha256, manifest_sha256, evaluation_sha256, digest,
                    ),
                )
                self._db.execute("COMMIT")
                return {
                    "event_id": event_id,
                    "holdout_id": holdout_id,
                    "sequence_number": sequence,
                    "event_type": event_type,
                    "occurred_at": occurred_text,
                    "snapshot_sha256": snapshot_sha256,
                    "manifest_sha256": manifest_sha256,
                    "evaluation_sha256": evaluation_sha256,
                    "event_hash": digest,
                }
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def freeze_holdout(
        self,
        holdout_id: str,
        *,
        snapshot_sha256: str,
        manifest_sha256: str,
        frozen_at: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Freeze a uniquely identified dataset snapshot before evaluation."""
        if not isinstance(holdout_id, str) or not holdout_id.strip():
            raise ValueError("holdout_id must be non-empty")
        _digest(snapshot_sha256, "snapshot_sha256")
        _digest(manifest_sha256, "manifest_sha256")
        return self._append(
            holdout_id.strip(), self.FROZEN, _timestamp(frozen_at, "frozen_at"),
            snapshot_sha256, manifest_sha256,
        )

    def record_evaluation(
        self,
        holdout_id: str,
        *,
        evaluation_sha256: str,
        evaluated_at: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Record the only permitted evaluation of a frozen holdout."""
        if not isinstance(holdout_id, str) or not holdout_id.strip():
            raise ValueError("holdout_id must be non-empty")
        _digest(evaluation_sha256, "evaluation_sha256")
        record = self.get_holdout(holdout_id.strip())
        if record["state"] != self.FROZEN:
            raise SealedHoldoutError("sealed holdout has already been evaluated")
        return self._append(
            holdout_id.strip(), self.EVALUATED,
            _timestamp(evaluated_at, "evaluated_at"),
            record["snapshot_sha256"], record["manifest_sha256"],
            evaluation_sha256,
        )

    def get_events(self, holdout_id: Optional[str] = None) -> list[dict[str, Any]]:
        if holdout_id is not None and (
            not isinstance(holdout_id, str) or not holdout_id.strip()
        ):
            raise ValueError("holdout_id must be a non-empty string or None")
        with self._lock:
            if holdout_id is None:
                rows = self._db.execute(
                    """
                    SELECT event_id, holdout_id, sequence_number, event_type,
                           occurred_at, snapshot_sha256, manifest_sha256,
                           evaluation_sha256, event_hash
                    FROM holdout_events ORDER BY holdout_id, sequence_number
                    """
                ).fetchall()
            else:
                rows = self._db.execute(
                    """
                    SELECT event_id, holdout_id, sequence_number, event_type,
                           occurred_at, snapshot_sha256, manifest_sha256,
                           evaluation_sha256, event_hash
                    FROM holdout_events WHERE holdout_id = ?
                    ORDER BY sequence_number
                    """,
                    (holdout_id.strip(),),
                ).fetchall()

        events: list[dict[str, Any]] = []
        sequences: dict[str, int] = {}
        states: dict[str, str] = {}
        for row in rows:
            event_id, key, sequence, event_type, occurred, snapshot_hash, manifest_hash, evaluation_hash, stored_hash = row
            expected = sequences.get(key, 1)
            if sequence != expected:
                raise SealedHoldoutCorruptionError(
                    f"holdout {key} has sequence {sequence}; expected {expected}"
                )
            if event_type not in {self.FROZEN, self.EVALUATED}:
                raise SealedHoldoutCorruptionError("unknown holdout event type")
            previous = states.get(key)
            if (previous is None and event_type != self.FROZEN) or (
                previous is not None and (previous != self.FROZEN or event_type != self.EVALUATED)
            ):
                raise SealedHoldoutCorruptionError("invalid sealed holdout lifecycle transition")
            expected_hash = self._event_hash(
                event_id, key, sequence, event_type, occurred,
                snapshot_hash, manifest_hash, evaluation_hash,
            )
            if stored_hash != expected_hash:
                raise SealedHoldoutCorruptionError(
                    f"holdout event {event_id} failed its content hash"
                )
            _digest(snapshot_hash, "snapshot_sha256")
            _digest(manifest_hash, "manifest_sha256")
            if event_type == self.FROZEN and evaluation_hash is not None:
                raise SealedHoldoutCorruptionError("freeze event cannot contain evaluation digest")
            if event_type == self.EVALUATED:
                _digest(evaluation_hash, "evaluation_sha256")
                frozen = datetime.fromisoformat(events[-1]["occurred_at"])
                evaluated = datetime.fromisoformat(occurred)
                if evaluated <= frozen:
                    raise SealedHoldoutCorruptionError("evaluation timestamp does not follow freeze")
                if (
                    snapshot_hash != events[-1]["snapshot_sha256"]
                    or manifest_hash != events[-1]["manifest_sha256"]
                ):
                    raise SealedHoldoutCorruptionError("holdout identity changed after freeze")
            sequences[key] = expected + 1
            states[key] = event_type
            events.append({
                "event_id": event_id,
                "holdout_id": key,
                "sequence_number": sequence,
                "event_type": event_type,
                "occurred_at": occurred,
                "snapshot_sha256": snapshot_hash,
                "manifest_sha256": manifest_hash,
                "evaluation_sha256": evaluation_hash,
                "event_hash": stored_hash,
            })
        return events

    def get_holdout(self, holdout_id: str) -> dict[str, Any]:
        events = self.get_events(holdout_id)
        if not events:
            raise KeyError(f"sealed holdout {holdout_id} not found")
        frozen = events[0]
        evaluated = events[1] if len(events) > 1 else None
        return {
            "holdout_id": holdout_id,
            "snapshot_sha256": frozen["snapshot_sha256"],
            "manifest_sha256": frozen["manifest_sha256"],
            "frozen_at": frozen["occurred_at"],
            "evaluation_sha256": evaluated["evaluation_sha256"] if evaluated else None,
            "evaluated_at": evaluated["occurred_at"] if evaluated else None,
            "evaluation_count": 1 if evaluated else 0,
            "state": events[-1]["event_type"],
            "events": events,
        }

    def content_fingerprint(self) -> str:
        events = self.get_events()
        return hashlib.sha256(_canonical(events).encode("utf-8")).hexdigest()

    def close(self) -> None:
        with self._lock:
            self._db.close()
