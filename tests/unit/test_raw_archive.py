"""Tests for RawArchive (Stage 1B/1D)."""
import pytest
from pathlib import Path
from datetime import date
from quant_next.truth.providers.raw_archive import RawArchive


class TestRawArchive:
    def test_store_and_read(self, tmp_path):
        arc = RawArchive(tmp_path)
        data = b"SYMBOL,CLOSE\nRELIANCE,2500\n"
        rec = arc.store(data, "nse", "test.csv", requested_date=date(2024,1,1))
        assert rec.file_hash == RawArchive.compute_hash(data)
        assert rec.byte_length == len(data)
        assert arc.read(rec.file_hash, "nse") == data

    def test_idempotent_store(self, tmp_path):
        arc = RawArchive(tmp_path)
        data = b"same content"
        r1 = arc.store(data, "src", "a.csv")
        r2 = arc.store(data, "src", "a.csv")
        assert r1.file_hash == r2.file_hash
        assert arc.read(r1.file_hash, "src") == data

    def test_different_content_different_hash(self, tmp_path):
        arc = RawArchive(tmp_path)
        r1 = arc.store(b"content A", "src", "a.csv")
        r2 = arc.store(b"content B", "src", "b.csv")
        assert r1.file_hash != r2.file_hash

    def test_missing_file_raises(self, tmp_path):
        arc = RawArchive(tmp_path)
        with pytest.raises(KeyError):
            arc.read("nonexistent_hash", "src")

    def test_exists_check(self, tmp_path):
        arc = RawArchive(tmp_path)
        data = b"test"
        rec = arc.store(data, "src", "t.csv")
        assert arc.exists(rec.file_hash, "src")
        assert not arc.exists("fake", "src")

    def test_compute_hash_deterministic(self):
        data = b"deterministic test"
        assert RawArchive.compute_hash(data) == RawArchive.compute_hash(data)
