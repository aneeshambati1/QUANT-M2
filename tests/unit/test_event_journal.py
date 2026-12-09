"""Unit tests for EventJournal durable persistence."""
import pytest, json, tempfile
from pathlib import Path
from quant_next.persistence.event_journal import EventJournal, JournalEntry

class TestJournalAppend:
    def test_append_creates_entry(self):
        with tempfile.TemporaryDirectory() as td:
            j = EventJournal(Path(td) / "test.journal")
            entry = j.append("ORDER_CREATED", {"order_id": "abc", "qty": 100})
            assert entry.sequence == 1
            assert entry.event_type == "ORDER_CREATED"
            assert len(entry.checksum) == 64

    def test_sequential_numbering(self):
        with tempfile.TemporaryDirectory() as td:
            j = EventJournal(Path(td) / "test.journal")
            e1 = j.append("A", {})
            e2 = j.append("B", {})
            e3 = j.append("C", {})
            assert e1.sequence == 1 and e2.sequence == 2 and e3.sequence == 3

    def test_read_all_returns_ordered(self):
        with tempfile.TemporaryDirectory() as td:
            j = EventJournal(Path(td) / "test.journal")
            for i in range(5):
                j.append(f"EVT_{i}", {"i": i})
            entries = j.read_all()
            assert len(entries) == 5
            assert [e.sequence for e in entries] == [1,2,3,4,5]

class TestJournalRecovery:
    def test_reload_preserves_sequence(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test.journal"
            j1 = EventJournal(p)
            j1.append("A", {"x": 1})
            j1.append("B", {"x": 2})
            j2 = EventJournal(p)
            assert j2.sequence == 2
            assert len(j2.read_all()) == 2

    def test_corrupt_entry_quarantined(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test.journal"
            j = EventJournal(p)
            j.append("GOOD", {"ok": True})
            with open(p, "a") as f:
                f.write('{"sequence":99,"checksum":"bad"}\n')
            j2 = EventJournal(p)
            assert j2.sequence == 1
            assert (p.with_suffix(".corrupt")).exists()

    def test_empty_journal(self):
        with tempfile.TemporaryDirectory() as td:
            j = EventJournal(Path(td) / "empty.journal")
            assert j.sequence == 0
            assert j.read_all() == []

class TestJournalIntegrity:
    def test_checksum_validates(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test.journal"
            j = EventJournal(p)
            j.append("TEST", {"data": "value"})
            text = p.read_text()
            p.write_text(text.replace('"value"', '"tampered"'))
            j2 = EventJournal(p)
            assert j2.sequence == 0
