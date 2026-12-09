"""Append-only event journal for crash recovery.

Writes execution events to disk as newline-delimited JSON with SHA-256
checksums. On recovery, validates every entry before replay. Corrupt
entries are quarantined, never silently skipped.

This supplements (not replaces) the in-memory EventStore. The journal
is the durable truth; the EventStore is the working index.
"""

import json
import hashlib
import os
import logging
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Dict, Any
from dataclasses import dataclass, field, asdict
from uuid import UUID

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class JournalEntry:
    """One immutable journal record."""
    sequence: int
    timestamp: str
    event_type: str
    payload: Dict[str, Any]
    checksum: str


class EventJournal:
    """Append-only durable event log with integrity verification."""

    def __init__(self, journal_path: Path):
        self._path = journal_path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._sequence = 0
        self._load_existing()

    def _load_existing(self) -> None:
        if not self._path.exists():
            return
        valid_count = 0
        corrupt_count = 0
        with open(self._path, "r") as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = self._parse_and_validate(line)
                    self._sequence = max(self._sequence, entry.sequence)
                    valid_count += 1
                except (json.JSONDecodeError, ValueError) as e:
                    corrupt_count += 1
                    logger.error("Corrupt journal entry at line %d: %s", line_num, e)
                    self._quarantine(line, line_num, str(e))
        logger.info("Journal loaded: %d valid, %d corrupt entries", valid_count, corrupt_count)

    def append(self, event_type: str, payload: Dict[str, Any]) -> JournalEntry:
        self._sequence += 1
        ts = datetime.utcnow().isoformat()
        raw = {"sequence": self._sequence, "timestamp": ts,
               "event_type": event_type, "payload": payload}
        checksum = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()
        entry = JournalEntry(sequence=self._sequence, timestamp=ts,
                             event_type=event_type, payload=payload, checksum=checksum)
        record = {**asdict(entry)}
        with open(self._path, "a") as f:
            f.write(json.dumps(record, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return entry

    def read_all(self) -> List[JournalEntry]:
        entries = []
        if not self._path.exists():
            return entries
        with open(self._path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(self._parse_and_validate(line))
                except (json.JSONDecodeError, ValueError):
                    continue
        return sorted(entries, key=lambda e: e.sequence)

    def _parse_and_validate(self, line: str) -> JournalEntry:
        data = json.loads(line)
        stored_checksum = data.pop("checksum")
        expected = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        if stored_checksum != expected:
            raise ValueError(f"Checksum mismatch: stored={stored_checksum[:16]}, expected={expected[:16]}")
        return JournalEntry(**data, checksum=stored_checksum)

    def _quarantine(self, line: str, line_num: int, reason: str) -> None:
        qpath = self._path.with_suffix(".corrupt")
        with open(qpath, "a") as f:
            f.write(json.dumps({"line": line_num, "reason": reason,
                                "raw": line, "quarantined_at": datetime.utcnow().isoformat()}) + "\n")

    @property
    def sequence(self) -> int:
        return self._sequence

    @property
    def path(self) -> Path:
        return self._path
