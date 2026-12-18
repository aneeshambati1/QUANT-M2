"""Durable event index backed by the complete verified journal.

This generic store has no portfolio reducer and therefore cannot restore a
complete account snapshot. It deliberately does NOT create zero-NAV/empty
snapshots or skip earlier events. Recovery verifies and replays the entire
journal. Snapshot restoration belongs to a domain-specific reducer that can
validate accounting identity before it is introduced.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from quant_next.persistence.event_journal import EventJournal, JournalEntry
from quant_next.persistence.state_snapshot import StateSnapshotter

logger = logging.getLogger(__name__)


class DurableEventStore:
    """Crash-recoverable append-only event index.

    Journal integrity is verified before any recovered state is published.
    This generic class has no event reducer, so snapshots are diagnostic only
    and are never used as a replay offset.
    """

    def __init__(self, journal_path: Path, snapshot_dir: Path):
        self._journal = EventJournal(journal_path)
        self._snapshots = StateSnapshotter(snapshot_dir)
        self._events: List[Dict[str, Any]] = []
        self._event_count = 0
        self._recovered = False
        self._lock = threading.RLock()

    def append_event(self, event_type: str, payload: Dict[str, Any]) -> JournalEntry:
        """Persist and fsync the event before exposing it in the in-memory index."""
        with self._lock:
            entry = self._journal.append(event_type, payload)
            self._events.append({
                "sequence": entry.sequence,
                "timestamp": entry.timestamp,
                "event_type": entry.event_type,
                "payload": entry.payload,
            })
            self._event_count = len(self._events)
            self._recovered = False
            return entry

    def recover(self) -> Dict[str, Any]:
        """Verify and replay every journal event; never trust an opaque snapshot."""
        logger.info("Starting full journal recovery...")
        # read_all validates every line and sequence. Build in a local list so
        # an integrity failure cannot publish a partial recovered history.
        entries = self._journal.read_all()
        recovered_events = [
            {
                "sequence": entry.sequence,
                "timestamp": entry.timestamp,
                "event_type": entry.event_type,
                "payload": entry.payload,
            }
            for entry in entries
        ]
        with self._lock:
            self._events = recovered_events
            self._event_count = len(recovered_events)
            self._recovered = True

        stats = {
            "snapshot_loaded": False,
            "snapshot_sequence": 0,
            "journal_entries_total": len(entries),
            "entries_replayed": len(entries),
            "events_in_memory": len(recovered_events),
            "snapshot_restoration": "disabled_without_domain_reducer",
        }
        logger.info("Full journal recovery complete: %s", stats)
        return stats

    def get_events(self, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            events = list(self._events)
            if event_type is None:
                return events
            return [event for event in events if event["event_type"] == event_type]

    def get_event_count(self) -> int:
        with self._lock:
            return self._event_count

    @property
    def journal_sequence(self) -> int:
        return self._journal.sequence

    @property
    def is_recovered(self) -> bool:
        with self._lock:
            return self._recovered

    def statistics(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "event_count": self._event_count,
                "journal_sequence": self._journal.sequence,
                "journal_path": str(self._journal.path),
                "recovered": self._recovered,
                "snapshots_available": len(self._snapshots.list_snapshots()),
                "snapshot_restoration": "disabled_without_domain_reducer",
            }
