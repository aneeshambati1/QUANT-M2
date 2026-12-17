"""Append-only, fail-closed event journal.

The journal is a local, single-writer, fsynced JSONL log. Every line has a
SHA-256 checksum and a contiguous sequence number. Corruption is quarantined
for diagnosis and raises JournalIntegrityError: the reader never skips a bad
line and continues with a partial event history.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


class JournalIntegrityError(RuntimeError):
    """Raised when journal contents cannot be proven complete and ordered."""


class JournalWriteError(RuntimeError):
    """Raised after an append failure leaves the writer state uncertain."""


@dataclass(frozen=True)
class JournalEntry:
    """One immutable journal record."""
    sequence: int
    timestamp: str
    event_type: str
    payload: Dict[str, Any]
    checksum: str


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"journal payload is not finite JSON data: {exc}") from exc


class EventJournal:
    """Append-only durable event log with strict integrity verification.

    This implementation coordinates threads sharing one EventJournal object.
    It is intentionally not a multi-process/distributed writer.
    """

    def __init__(self, journal_path: Path):
        self._path = Path(journal_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._sequence = 0
        self._lock = threading.RLock()
        self._faulted = False
        self._load_existing()

    def _checksum(self, envelope: Dict[str, Any]) -> str:
        return hashlib.sha256(_canonical_json(envelope).encode("utf-8")).hexdigest()

    def _parse_and_validate(self, line: str, expected_sequence: int) -> JournalEntry:
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise JournalIntegrityError(f"invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise JournalIntegrityError("journal row must be a JSON object")

        required = {"sequence", "timestamp", "event_type", "payload", "checksum"}
        if set(data) != required:
            raise JournalIntegrityError("journal row has missing or unexpected fields")

        stored_checksum = data["checksum"]
        if not isinstance(stored_checksum, str) or len(stored_checksum) != 64:
            raise JournalIntegrityError("journal checksum must be a 64-character SHA-256 hex digest")
        try:
            int(stored_checksum, 16)
        except ValueError as exc:
            raise JournalIntegrityError("journal checksum is not hexadecimal") from exc

        envelope = {key: value for key, value in data.items() if key != "checksum"}
        try:
            expected_checksum = self._checksum(envelope)
        except ValueError as exc:
            raise JournalIntegrityError(str(exc)) from exc
        if stored_checksum != expected_checksum:
            raise JournalIntegrityError(
                f"checksum mismatch at sequence {data.get('sequence')}"
            )

        sequence = data["sequence"]
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence != expected_sequence:
            raise JournalIntegrityError(
                f"journal sequence {sequence!r} is not the expected {expected_sequence}"
            )
        timestamp = data["timestamp"]
        if not isinstance(timestamp, str) or not timestamp.strip():
            raise JournalIntegrityError("journal timestamp must be a non-empty ISO string")
        try:
            datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise JournalIntegrityError("journal timestamp is not valid ISO-8601") from exc
        event_type = data["event_type"]
        if not isinstance(event_type, str) or not event_type.strip():
            raise JournalIntegrityError("journal event_type must be non-empty")
        payload = data["payload"]
        if not isinstance(payload, dict):
            raise JournalIntegrityError("journal payload must be a JSON object")

        return JournalEntry(
            sequence=sequence,
            timestamp=timestamp,
            event_type=event_type,
            payload=payload,
            checksum=stored_checksum,
        )

    def _quarantine(self, line: str, line_num: int, reason: str) -> None:
        qpath = self._path.with_suffix(self._path.suffix + ".corrupt")
        record = {
            "line": line_num,
            "reason": reason,
            "raw": line,
            "quarantined_at": datetime.utcnow().isoformat(),
        }
        with open(qpath, "a", encoding="utf-8") as handle:
            handle.write(_canonical_json(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _load_existing(self) -> None:
        if not self._path.exists():
            return
        with self._lock, open(self._path, "r", encoding="utf-8") as handle:
            expected_sequence = 1
            for line_num, raw_line in enumerate(handle, 1):
                line = raw_line.rstrip("\r\n")
                try:
                    if not line.strip():
                        raise JournalIntegrityError("blank journal row is not permitted")
                    entry = self._parse_and_validate(line, expected_sequence)
                except JournalIntegrityError as exc:
                    try:
                        self._quarantine(line, line_num, str(exc))
                    except OSError:
                        logger.exception("Could not quarantine corrupt journal line %d", line_num)
                    raise JournalIntegrityError(
                        f"journal integrity failure at line {line_num}: {exc}; "
                        "recovery stopped without skipping the row"
                    ) from exc
                expected_sequence += 1
            self._sequence = expected_sequence - 1
        logger.info("Journal loaded: %d verified entries", self._sequence)

    def append(self, event_type: str, payload: Dict[str, Any]) -> JournalEntry:
        """Validate, append, flush and fsync before advancing the sequence."""
        with self._lock:
            if self._faulted:
                raise JournalWriteError(
                    "journal writer is faulted after an earlier append failure; reopen and validate it"
                )
            if not isinstance(event_type, str) or not event_type.strip():
                raise ValueError("event_type must be a non-empty string")
            if not isinstance(payload, dict):
                raise TypeError("journal payload must be a dictionary")
            payload_copy = dict(payload)
            timestamp = datetime.utcnow().isoformat()
            next_sequence = self._sequence + 1
            envelope = {
                "sequence": next_sequence,
                "timestamp": timestamp,
                "event_type": event_type,
                "payload": payload_copy,
            }
            checksum = self._checksum(envelope)
            record = {**envelope, "checksum": checksum}
            line = _canonical_json(record) + "\n"
            entry = JournalEntry(
                sequence=next_sequence,
                timestamp=timestamp,
                event_type=event_type,
                payload=payload_copy,
                checksum=checksum,
            )
            try:
                with open(self._path, "a", encoding="utf-8", newline="") as handle:
                    handle.write(line)
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError as exc:
                # A partial append may have reached disk. Do not reuse the
                # sequence or append more rows until a fresh open validates it.
                self._faulted = True
                raise JournalWriteError(
                    "journal append failed; writer is faulted pending reopen/integrity check"
                ) from exc
            self._sequence = next_sequence
            return entry

    def read_all(self) -> List[JournalEntry]:
        """Read the entire journal, raising on the first invalid or missing row."""
        with self._lock:
            entries: List[JournalEntry] = []
            if not self._path.exists():
                return entries
            with open(self._path, "r", encoding="utf-8") as handle:
                expected_sequence = 1
                for line_num, raw_line in enumerate(handle, 1):
                    line = raw_line.rstrip("\r\n")
                    try:
                        if not line.strip():
                            raise JournalIntegrityError("blank journal row is not permitted")
                        entry = self._parse_and_validate(line, expected_sequence)
                    except JournalIntegrityError as exc:
                        try:
                            self._quarantine(line, line_num, str(exc))
                        except OSError:
                            logger.exception("Could not quarantine corrupt journal line %d", line_num)
                        raise JournalIntegrityError(
                            f"journal integrity failure at line {line_num}: {exc}; "
                            "read stopped without returning a partial history"
                        ) from exc
                    entries.append(entry)
                    expected_sequence += 1
            return entries

    @property
    def sequence(self) -> int:
        with self._lock:
            return self._sequence

    @property
    def path(self) -> Path:
        return self._path
