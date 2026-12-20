"""Append-only SQLite ledger for preregistered research trials.

Every started trial is retained, including failed and rejected trials, so
multiple-testing corrections cannot silently omit unsuccessful experiments.
The ledger stores manifest and result payloads with an integrity hash and
permits exactly one terminal transition from STARTED to COMPLETED or FAILED.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional
from uuid import UUID, uuid4

from quant_next.evaluation.experiment_manifest import ExperimentManifest


class TrialLedgerError(RuntimeError):
    """Base error for research trial ledger failures."""


class TrialLedgerCorruptionError(TrialLedgerError):
    """Raised when persisted event content or ordering fails validation."""


class TrialState:
    STARTED = "started"
    COMPLETED = "completed"
    FAILED = "failed"
    TERMINAL = frozenset({COMPLETED, FAILED})


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
            default=str,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"trial payload is not finite JSON data: {exc}") from exc


class SQLiteTrialLedger:
    """Durable append-only research trial history.

    The SQLite database is local single-writer research infrastructure. Back it
    up with the repository's normal encrypted backup process; it is not a
    distributed or hosted multi-node ledger.
    """

    def __init__(self, path: str | Path) -> None:
        raw_path = str(path)
        if not raw_path.strip():
            raise ValueError("trial ledger path must be non-empty")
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
            CREATE TABLE IF NOT EXISTS trial_events (
                event_id TEXT PRIMARY KEY,
                trial_id TEXT NOT NULL,
                sequence_number INTEGER NOT NULL CHECK (sequence_number > 0),
                state TEXT NOT NULL CHECK (state IN ('started', 'completed', 'failed')),
                occurred_at TEXT NOT NULL,
                manifest_id TEXT NOT NULL,
                manifest_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                UNIQUE (trial_id, sequence_number)
            )
            """
        )
        self._db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_trial_events_trial_sequence
            ON trial_events (trial_id, sequence_number)
            """
        )
        self._db.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trial_events_no_update
            BEFORE UPDATE ON trial_events
            BEGIN
                SELECT RAISE(ABORT, 'trial ledger is append-only');
            END
            """
        )
        self._db.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trial_events_no_delete
            BEFORE DELETE ON trial_events
            BEGIN
                SELECT RAISE(ABORT, 'trial ledger is append-only');
            END
            """
        )
        # Fail at open, not at a later reporting step, if an existing ledger is
        # corrupt or contains an invalid transition.
        self.get_events()

    @staticmethod
    def _event_hash(
        event_id: str,
        trial_id: str,
        sequence_number: int,
        state: str,
        occurred_at: str,
        manifest_id: str,
        manifest_hash: str,
        payload_json: str,
    ) -> str:
        envelope = {
            "event_id": event_id,
            "trial_id": trial_id,
            "sequence_number": sequence_number,
            "state": state,
            "occurred_at": occurred_at,
            "manifest_id": manifest_id,
            "manifest_hash": manifest_hash,
            "payload_json": payload_json,
        }
        return hashlib.sha256(_canonical_json(envelope).encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_manifest(manifest: ExperimentManifest) -> str:
        if not isinstance(manifest, ExperimentManifest):
            raise TypeError("manifest must be an ExperimentManifest")
        if not manifest.experiment_name.strip():
            raise TrialLedgerError("experiment_name is required")
        if not manifest.code_version.strip():
            raise TrialLedgerError("code_version is required for a research trial")
        if not manifest.data_snapshot_id.strip():
            raise TrialLedgerError("data_snapshot_id is required for a research trial")
        if not manifest.config_hash or manifest.compute_hash() != manifest.config_hash:
            raise TrialLedgerError("manifest must have a valid, precomputed config_hash")
        try:
            _canonical_json(manifest.to_dict())
        except ValueError as exc:
            raise TrialLedgerError(f"manifest contains non-serializable values: {exc}") from exc
        return manifest.compute_hash()

    def _append_event(
        self,
        trial_id: UUID,
        state: str,
        manifest_id: UUID,
        manifest_hash: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(trial_id, UUID) or not isinstance(manifest_id, UUID):
            raise TypeError("trial_id and manifest_id must be UUIDs")
        if state not in {TrialState.STARTED, TrialState.COMPLETED, TrialState.FAILED}:
            raise ValueError(f"unsupported trial state: {state}")
        payload_data = dict(payload)
        _canonical_json(payload_data)  # Validate before opening the transaction.
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                last = self._db.execute(
                    """
                    SELECT sequence_number, state, manifest_id, manifest_hash
                    FROM trial_events WHERE trial_id = ?
                    ORDER BY sequence_number DESC LIMIT 1
                    """,
                    (str(trial_id),),
                ).fetchone()
                if last is None:
                    if state != TrialState.STARTED:
                        raise TrialLedgerError("a trial must start before it can finish")
                    trial_count = self._db.execute(
                        "SELECT COUNT(DISTINCT trial_id) FROM trial_events"
                    ).fetchone()[0]
                    payload_data["trial_number"] = int(trial_count) + 1
                    sequence_number = 1
                else:
                    if last[1] != TrialState.STARTED:
                        raise TrialLedgerError("a terminal trial cannot be changed")
                    if state == TrialState.STARTED:
                        raise TrialLedgerError("trial has already been started")
                    if str(manifest_id) != last[2] or manifest_hash != last[3]:
                        raise TrialLedgerError("terminal event manifest does not match start event")
                    sequence_number = int(last[0]) + 1

                payload_json = _canonical_json(payload_data)
                occurred_at = datetime.now(timezone.utc).isoformat()
                event_id = str(uuid4())
                trial_id_text = str(trial_id)
                manifest_id_text = str(manifest_id)
                digest = self._event_hash(
                    event_id, trial_id_text, sequence_number, state, occurred_at,
                    manifest_id_text, manifest_hash, payload_json,
                )
                self._db.execute(
                    """
                    INSERT INTO trial_events (
                        event_id, trial_id, sequence_number, state, occurred_at,
                        manifest_id, manifest_hash, payload_json, event_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event_id, trial_id_text, sequence_number, state, occurred_at,
                        manifest_id_text, manifest_hash, payload_json, digest,
                    ),
                )
                self._db.execute("COMMIT")
                return {
                    "event_id": event_id,
                    "trial_id": trial_id_text,
                    "sequence_number": sequence_number,
                    "state": state,
                    "occurred_at": occurred_at,
                    "manifest_id": manifest_id_text,
                    "manifest_hash": manifest_hash,
                    "payload": payload_data,
                    "event_hash": digest,
                }
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def start_trial(
        self,
        manifest: ExperimentManifest,
        *,
        hypothesis_id: Optional[UUID] = None,
        metadata: Optional[Mapping[str, Any]] = None,
        trial_id: Optional[UUID] = None,
    ) -> UUID:
        """Persist a preregistered trial before model/backtest execution."""
        manifest_hash = self._validate_manifest(manifest)
        if hypothesis_id is not None and not isinstance(hypothesis_id, UUID):
            raise TypeError("hypothesis_id must be a UUID or None")
        if metadata is not None and not isinstance(metadata, Mapping):
            raise TypeError("metadata must be a mapping")
        selected_id = trial_id or uuid4()
        payload = {
            "trial_number": self.total_trials() + 1,
            "hypothesis_id": str(hypothesis_id) if hypothesis_id else None,
            "manifest": manifest.to_dict(),
            "metadata": dict(metadata or {}),
        }
        self._append_event(
            selected_id, TrialState.STARTED, manifest.manifest_id,
            manifest_hash, payload,
        )
        return selected_id

    def complete_trial(
        self,
        trial_id: UUID,
        *,
        results_summary: Mapping[str, Any],
        conclusion: str,
        passed_promotion_gate: bool,
        promotion_reason: Optional[str] = None,
    ) -> dict[str, Any]:
        """Append terminal results; promotion is recorded, never inferred."""
        if not isinstance(results_summary, Mapping):
            raise TypeError("results_summary must be a mapping")
        if not isinstance(conclusion, str) or not conclusion.strip():
            raise ValueError("conclusion must be non-empty")
        if not isinstance(passed_promotion_gate, bool):
            raise TypeError("passed_promotion_gate must be a boolean")
        start = self._get_start_event(trial_id)
        payload = {
            "results_summary": dict(results_summary),
            "conclusion": conclusion,
            "passed_promotion_gate": passed_promotion_gate,
            "promotion_reason": promotion_reason,
        }
        return self._append_event(
            trial_id, TrialState.COMPLETED, UUID(start["manifest_id"]),
            start["manifest_hash"], payload,
        )

    def fail_trial(
        self,
        trial_id: UUID,
        *,
        error_type: str,
        message: str,
    ) -> dict[str, Any]:
        """Append a failure record; failed trials remain in multiple-test counts."""
        if not isinstance(error_type, str) or not error_type.strip():
            raise ValueError("error_type must be non-empty")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("failure message must be non-empty")
        start = self._get_start_event(trial_id)
        return self._append_event(
            trial_id, TrialState.FAILED, UUID(start["manifest_id"]),
            start["manifest_hash"],
            {"error_type": error_type, "message": message},
        )

    def _get_start_event(self, trial_id: UUID) -> dict[str, Any]:
        if not isinstance(trial_id, UUID):
            raise TypeError("trial_id must be a UUID")
        for event in self.get_events(trial_id):
            if event["state"] == TrialState.STARTED:
                return event
        raise TrialLedgerError(f"trial {trial_id} has not been started")

    def get_events(self, trial_id: Optional[UUID] = None) -> list[dict[str, Any]]:
        """Read and verify events; corrupt hashes or transitions fail closed."""
        if trial_id is not None and not isinstance(trial_id, UUID):
            raise TypeError("trial_id must be a UUID or None")
        with self._lock:
            if trial_id is None:
                rows = self._db.execute(
                    """
                    SELECT event_id, trial_id, sequence_number, state, occurred_at,
                           manifest_id, manifest_hash, payload_json, event_hash
                    FROM trial_events ORDER BY trial_id, sequence_number
                    """
                ).fetchall()
            else:
                rows = self._db.execute(
                    """
                    SELECT event_id, trial_id, sequence_number, state, occurred_at,
                           manifest_id, manifest_hash, payload_json, event_hash
                    FROM trial_events WHERE trial_id = ? ORDER BY sequence_number
                    """,
                    (str(trial_id),),
                ).fetchall()

        events: list[dict[str, Any]] = []
        expected_sequences: dict[str, int] = {}
        last_states: dict[str, str] = {}
        for row in rows:
            event_id, trial_text, sequence, state, occurred, manifest_text, manifest_hash, payload_json, stored_hash = row
            expected_sequence = expected_sequences.get(trial_text, 1)
            if sequence != expected_sequence:
                raise TrialLedgerCorruptionError(
                    f"trial {trial_text} has sequence {sequence}; expected {expected_sequence}"
                )
            expected_sequences[trial_text] = expected_sequence + 1
            expected_hash = self._event_hash(
                event_id, trial_text, sequence, state, occurred,
                manifest_text, manifest_hash, payload_json,
            )
            if stored_hash != expected_hash:
                raise TrialLedgerCorruptionError(
                    f"trial event {event_id} failed its content hash"
                )
            previous_state = last_states.get(trial_text)
            if previous_state is None and state != TrialState.STARTED:
                raise TrialLedgerCorruptionError("trial history does not begin with STARTED")
            if previous_state is not None and (
                previous_state != TrialState.STARTED or state == TrialState.STARTED
            ):
                raise TrialLedgerCorruptionError("invalid trial state transition")
            last_states[trial_text] = state
            try:
                payload = json.loads(payload_json)
            except json.JSONDecodeError as exc:
                raise TrialLedgerCorruptionError("trial event payload is invalid JSON") from exc
            events.append({
                "event_id": event_id,
                "trial_id": trial_text,
                "sequence_number": sequence,
                "state": state,
                "occurred_at": occurred,
                "manifest_id": manifest_text,
                "manifest_hash": manifest_hash,
                "payload": payload,
                "event_hash": stored_hash,
            })
        return events

    def get_trial(self, trial_id: UUID) -> dict[str, Any]:
        events = self.get_events(trial_id)
        if not events:
            raise KeyError(f"trial {trial_id} not found")
        return {
            "trial_id": str(trial_id),
            "events": events,
            "start": events[0],
            "terminal": events[-1] if len(events) > 1 else None,
            "state": events[-1]["state"],
        }

    def list_trials(self) -> list[dict[str, Any]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for event in self.get_events():
            grouped.setdefault(event["trial_id"], []).append(event)
        return [
            {
                "trial_id": trial_id,
                "trial_number": events[0]["payload"]["trial_number"],
                "state": events[-1]["state"],
                "started_at": events[0]["occurred_at"],
                "finished_at": events[-1]["occurred_at"] if len(events) > 1 else None,
                "manifest_id": events[0]["manifest_id"],
                "manifest_hash": events[0]["manifest_hash"],
                "passed_promotion_gate": (
                    events[-1]["payload"].get("passed_promotion_gate")
                    if events[-1]["state"] == TrialState.COMPLETED else False
                ),
            }
            for trial_id, events in grouped.items()
        ]

    def total_trials(self) -> int:
        """Count every preregistered trial, including failed and incomplete trials."""
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(DISTINCT trial_id) FROM trial_events"
            ).fetchone()
        return int(row[0])

    def content_fingerprint(self) -> str:
        """Hash the fully verified, ordered ledger event history.

        get_events() validates every event content hash and state transition
        before this digest is computed. The fingerprint therefore changes when
        any started, completed or failed trial event is appended.
        """
        events = self.get_events()
        canonical = _canonical_json(events)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def statistics(self) -> dict[str, int]:
        trials = self.list_trials()
        counts = {state: 0 for state in (
            TrialState.STARTED, TrialState.COMPLETED, TrialState.FAILED
        )}
        for trial in trials:
            counts[trial["state"]] += 1
        return {"total_trials": len(trials), **counts}

    def close(self) -> None:
        with self._lock:
            self._db.close()
