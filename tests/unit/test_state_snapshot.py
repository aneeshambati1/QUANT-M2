"""Unit tests for StateSnapshotter."""
import pytest, tempfile
from pathlib import Path
from decimal import Decimal
from quant_next.persistence.state_snapshot import StateSnapshotter, SnapshotMetadata

class TestSnapshotCapture:
    def test_capture_creates_file(self):
        with tempfile.TemporaryDirectory() as td:
            ss = StateSnapshotter(Path(td))
            meta = ss.capture(Decimal("1000000"), {"A": {"qty": 100}}, Decimal("500000"), 42)
            assert meta.valid is True
            assert meta.nav == "1000000"
            assert meta.journal_sequence == 42
            assert len(list(Path(td).glob("snapshot_*.json"))) == 1

    def test_load_latest_valid(self):
        with tempfile.TemporaryDirectory() as td:
            ss = StateSnapshotter(Path(td))
            ss.capture(Decimal("100"), {}, Decimal("100"), 1)
            ss.capture(Decimal("200"), {}, Decimal("200"), 2)
            loaded = ss.load_latest_valid()
            assert loaded is not None
            assert loaded["metadata"]["nav"] == "200"

    def test_list_snapshots(self):
        with tempfile.TemporaryDirectory() as td:
            ss = StateSnapshotter(Path(td))
            for i in range(3):
                ss.capture(Decimal(str(i*100)), {}, Decimal("0"), i)
            assert len(ss.list_snapshots()) == 3

class TestSnapshotValidation:
    def test_corrupt_snapshot_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            ss = StateSnapshotter(Path(td))
            ss.capture(Decimal("100"), {}, Decimal("100"), 1)
            files = list(Path(td).glob("snapshot_*.json"))
            files[0].write_text("{invalid json}")
            assert ss.load_latest_valid() is None

    def test_no_snapshots_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            ss = StateSnapshotter(Path(td))
            assert ss.load_latest_valid() is None


    def test_capture_rejects_non_finite_or_invalid_snapshot_values(self):
        with tempfile.TemporaryDirectory() as td:
            ss = StateSnapshotter(Path(td))
            with pytest.raises(ValueError, match="finite Decimal"):
                ss.capture(Decimal("NaN"), {}, Decimal("100"), 1)
            with pytest.raises(ValueError, match="finite Decimal"):
                ss.capture(Decimal("100"), {}, Decimal("Infinity"), 1)
            with pytest.raises(ValueError, match="non-negative integer"):
                ss.capture(Decimal("100"), {}, Decimal("100"), -1)
            with pytest.raises(ValueError, match="non-finite or non-JSON"):
                ss.capture(
                    Decimal("100"), {"A": {"quantity": float("nan")}},
                    Decimal("100"), 1,
                )

    def test_metadata_tampering_invalidates_snapshot_even_when_payload_checksum_is_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            ss = StateSnapshotter(Path(td))
            ss.capture(Decimal("100"), {}, Decimal("100"), 1)
            path = list(Path(td).glob("snapshot_*.json"))[0]
            record = __import__("json").loads(path.read_text())
            record["metadata"]["journal_sequence"] = 999
            path.write_text(__import__("json").dumps(record))
            assert ss.load_latest_valid() is None
