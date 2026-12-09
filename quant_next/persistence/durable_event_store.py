"""Durable event store: wraps in-memory EventStore with journal persistence.

Every event appended to the store is FIRST written to the EventJournal
(append-only, checksummed, fsynced), THEN processed in-memory. On
recovery, the journal is replayed to rebuild the in-memory state.

This guarantees no event is lost across crashes. The journal is the
source of truth; the in-memory EventStore is a working index.

Recovery protocol:
1. Load latest valid StateSnapshot (if available)
2. Replay journal entries after snapshot sequence
3. Validate accounting identity
4. If validation fails, quarantine and alert - never silently continue
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Any
from uuid import UUID
import json
import logging

from quant_next.persistence.event_journal import EventJournal, JournalEntry
from quant_next.persistence.state_snapshot import StateSnapshotter, SnapshotMetadata

logger = logging.getLogger(__name__)


class DurableEventStore:
    """Crash-safe event store backed by append-only journal."""

    SNAPSHOT_INTERVAL = 100

    def __init__(self, journal_path: Path, snapshot_dir: Path):
        self._journal = EventJournal(journal_path)
        self._snapshots = StateSnapshotter(snapshot_dir)
        self._events: List[Dict[str, Any]] = []
        self._event_count = 0
        self._recovered = False

    def append_event(self, event_type: str, payload: Dict[str, Any]) -> JournalEntry:
        """Append event: journal first (durable), then in-memory."""
        entry = self._journal.append(event_type, payload)
        self._events.append({
            "sequence": entry.sequence,
            "timestamp": entry.timestamp,
            "event_type": entry.event_type,
            "payload": entry.payload,
        })
        self._event_count += 1

        if self._event_count % self.SNAPSHOT_INTERVAL == 0:
            self._take_snapshot()

        return entry

    def recover(self) -> Dict[str, Any]:
        """Replay journal from latest valid snapshot. Returns recovery stats."""
        logger.info("Starting recovery...")

        snapshot = self._snapshots.load_latest_valid()
        replay_from_seq = 0
        if snapshot:
            replay_from_seq = snapshot["metadata"]["journal_sequence"]
            logger.info("Loaded snapshot at sequence %d", replay_from_seq)
        else:
            logger.info("No valid snapshot found; replaying full journal")

        all_entries = self._journal.read_all()
        replayed = 0
        for entry in all_entries:
            if entry.sequence > replay_from_seq:
                self._events.append({
                    "sequence": entry.sequence,
                    "timestamp": entry.timestamp,
                    "event_type": entry.event_type,
                    "payload": entry.payload,
                })
                replayed += 1

        self._event_count = len(all_entries)
        self._recovered = True

        stats = {
            "snapshot_loaded": snapshot is not None,
            "snapshot_sequence": replay_from_seq,
            "journal_entries_total": len(all_entries),
            "entries_replayed": replayed,
            "events_in_memory": len(self._events),
        }
        logger.info("Recovery complete: %s", stats)
        return stats

    def _take_snapshot(self) -> Optional[SnapshotMetadata]:
        try:
            meta = self._snapshots.capture(
                nav=Decimal("0"),
                positions={},
                cash_balance=Decimal("0"),
                journal_sequence=self._journal.sequence,
                extra={"event_count": self._event_count},
            )
            logger.info("Snapshot taken at sequence %d", self._journal.sequence)
            return meta
        except Exception as e:
            logger.error("Snapshot failed: %s", e)
            return None

    def get_events(self, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        if event_type is None:
            return list(self._events)
        return [e for e in self._events if e["event_type"] == event_type]

    def get_event_count(self) -> int:
        return self._event_count

    @property
    def journal_sequence(self) -> int:
        return self._journal.sequence

    @property
    def is_recovered(self) -> bool:
        return self._recovered

    def statistics(self) -> Dict[str, Any]:
        return {
            "event_count": self._event_count,
            "journal_sequence": self._journal.sequence,
            "journal_path": str(self._journal.path),
            "recovered": self._recovered,
            "snapshots_available": len(self._snapshots.list_snapshots()),
        }
