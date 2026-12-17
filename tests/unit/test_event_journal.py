"""Unit tests for EventJournal durable persistence."""
import pytest, json, tempfile
from pathlib import Path
from quant_next.persistence.event_journal import (\n    EventJournal, JournalEntry, JournalIntegrityError,\n)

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
            with pytest.raises(JournalIntegrityError, match="recovery stopped"):
                EventJournal(p)
            assert (p.with_suffix(".journal.corrupt")).exists()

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
            with pytest.raises(JournalIntegrityError, match="checksum mismatch"):
                EventJournal(p)


    def test_sequence_gap_is_quarantined_and_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "gap.journal"
            j = EventJournal(p)
            j.append("FIRST", {"value": 1})
            # A correctly checksummed but missing sequence is still corruption.
            import hashlib
            envelope = {
                "sequence": 3,
                "timestamp": "2026-12-17T00:00:00",
                "event_type": "THIRD",
                "payload": {"value": 3},
            }
            checksum = hashlib.sha256(
                json.dumps(envelope, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
            ).hexdigest()
            with open(p, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({**envelope, "checksum": checksum}, sort_keys=True) + "\\n")
            with pytest.raises(JournalIntegrityError, match="expected 2"):
                EventJournal(p)
            assert p.with_suffix(".journal.corrupt").exists()

    def test_non_finite_payload_is_rejected_without_consuming_sequence(self):
        with tempfile.TemporaryDirectory() as td:
            j = EventJournal(Path(td) / "finite.journal")
            with pytest.raises(ValueError, match="finite JSON"):
                j.append("BAD", {"value": float("nan")})
            assert j.sequence == 0
            good = j.append("GOOD", {"value": 1})
            assert good.sequence == 1
