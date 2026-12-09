"""Unit tests for DurableEventStore (Batch 2C)."""
import pytest
import tempfile
from pathlib import Path
from decimal import Decimal

from quant_next.persistence.durable_event_store import DurableEventStore


class TestAppendAndRecovery:
    def test_append_persists_to_journal(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableEventStore(Path(td) / "test.journal", Path(td) / "snaps")
            entry = store.append_event("ORDER_CREATED", {"order_id": "abc"})
            assert entry.sequence == 1
            assert store.get_event_count() == 1
            assert (Path(td) / "test.journal").exists()

    def test_recovery_replays_all_events(self):
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "test.journal"
            sd = Path(td) / "snaps"
            store1 = DurableEventStore(jp, sd)
            for i in range(5):
                store1.append_event(f"EVT_{i}", {"i": i})
            store2 = DurableEventStore(jp, sd)
            stats = store2.recover()
            assert stats["entries_replayed"] == 5
            assert store2.get_event_count() == 5
            assert store2.is_recovered

    def test_recovery_with_snapshot_skips_old_entries(self):
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "test.journal"
            sd = Path(td) / "snaps"
            store = DurableEventStore(jp, sd)
            store.append_event("EVT_0", {"i": 0})
            store.append_event("EVT_1", {"i": 1})
            store._take_snapshot()
            store.append_event("EVT_2", {"i": 2})
            store.append_event("EVT_3", {"i": 3})
            store2 = DurableEventStore(jp, sd)
            stats = store2.recover()
            assert stats["snapshot_loaded"] is True
            assert stats["entries_replayed"] == 2
            assert store2.get_event_count() == 4

    def test_empty_journal_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableEventStore(Path(td) / "empty.journal", Path(td) / "snaps")
            stats = store.recover()
            assert stats["entries_replayed"] == 0
            assert stats["snapshot_loaded"] is False
            assert store.is_recovered


class TestEventQuery:
    def test_get_all_events(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableEventStore(Path(td) / "test.journal", Path(td) / "snaps")
            store.append_event("BUY", {"sym": "A"})
            store.append_event("SELL", {"sym": "B"})
            store.append_event("BUY", {"sym": "C"})
            assert len(store.get_events()) == 3

    def test_filter_by_event_type(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableEventStore(Path(td) / "test.journal", Path(td) / "snaps")
            store.append_event("BUY", {"sym": "A"})
            store.append_event("SELL", {"sym": "B"})
            store.append_event("BUY", {"sym": "C"})
            buys = store.get_events("BUY")
            assert len(buys) == 2
            sells = store.get_events("SELL")
            assert len(sells) == 1


class TestStatistics:
    def test_statistics_complete(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableEventStore(Path(td) / "test.journal", Path(td) / "snaps")
            store.append_event("TEST", {})
            stats = store.statistics()
            assert stats["event_count"] == 1
            assert stats["journal_sequence"] == 1
            assert stats["recovered"] is False
            assert "snapshots_available" in stats

    def test_auto_snapshot_at_interval(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableEventStore(Path(td) / "test.journal", Path(td) / "snaps")
            store.SNAPSHOT_INTERVAL = 3
            for i in range(6):
                store.append_event(f"EVT_{i}", {"i": i})
            stats = store.statistics()
            assert stats["snapshots_available"] >= 2
