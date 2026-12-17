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

    def test_recovery_ignores_opaque_snapshot_and_replays_every_event(self):
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "test.journal"
            sd = Path(td) / "snaps"
            store = DurableEventStore(jp, sd)
            store.append_event("EVT_0", {"i": 0})
            store.append_event("EVT_1", {"i": 1})
            # This is only a diagnostic snapshot; the generic event store
            # cannot prove that it contains restorable portfolio state.
            store._snapshots.capture(
                Decimal("0"), {}, Decimal("0"), 2, extra={"placeholder": True}
            )
            store.append_event("EVT_2", {"i": 2})
            store.append_event("EVT_3", {"i": 3})
            store2 = DurableEventStore(jp, sd)
            stats = store2.recover()
            assert stats["snapshot_loaded"] is False
            assert stats["entries_replayed"] == 4
            assert store2.get_event_count() == 4
            assert [event["sequence"] for event in store2.get_events()] == [1, 2, 3, 4]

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

    def test_generic_store_never_creates_placeholder_snapshots(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableEventStore(Path(td) / "test.journal", Path(td) / "snaps")
            for i in range(6):
                store.append_event(f"EVT_{i}", {"i": i})
            stats = store.statistics()
            assert stats["snapshots_available"] == 0
            assert stats["snapshot_restoration"] == "disabled_without_domain_reducer"


    def test_recovery_fails_without_publishing_partial_history_when_journal_corrupt(self):
        from quant_next.persistence.event_journal import JournalIntegrityError

        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "broken.journal"
            store = DurableEventStore(jp, Path(td) / "snaps")
            store.append_event("GOOD", {"value": 1})
            with open(jp, "a", encoding="utf-8") as handle:
                handle.write("{invalid-json}\\n")
            recovered = DurableEventStore(jp, Path(td) / "snaps")
            with pytest.raises(JournalIntegrityError):
                recovered.recover()
            assert recovered.is_recovered is False
            assert recovered.get_events() == []
