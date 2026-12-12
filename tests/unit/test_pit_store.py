"""Stage 1 acceptance tests A/B/C/J on the PERSISTENT PIT store (DuckDB)."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from quant_next.truth.pit_model import PITRevision, TemporalMode, make_revision_id
from quant_next.truth.pit_store import PersistentPITStore


def dt(y, m, d, h=0):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


def _rev(rid, eps, eff, pub, ing, sup=None):
    return PITRevision(
        revision_id=rid, entity_key="NSE:INE002A01018", record_type="eps",
        payload={"eps": eps}, effective_from=eff,
        public_available_at=pub, system_ingested_at=ing,
        revision_recorded_at=pub, supersedes_revision_id=sup, source_id="filing")


@pytest.fixture
def store(tmp_path):
    s = PersistentPITStore(tmp_path / "pitdb")
    yield s
    s.close()


class TestA_NoLookAhead:
    def test_future_publication_excluded(self, store):
        store.append_revision(_rev("r1", "10", dt(2025,1,1), dt(2025,1,1), dt(2026,1,1)))
        store.append_revision(_rev("r2", "12", dt(2025,1,1), dt(2026,6,1), dt(2026,6,1), sup="r1"))
        sel = store.query_at("NSE:INE002A01018", "eps", dt(2025,6,1))
        assert sel.payload["eps"] == "10"
        sel2 = store.query_at("NSE:INE002A01018", "eps", dt(2026,7,1))
        assert sel2.payload["eps"] == "12"

    def test_future_ingestion_excluded_in_system_replay(self, store):
        store.append_revision(PITRevision(
            revision_id="old", entity_key="E", record_type="f", payload={"v":"1"},
            effective_from=dt(2018,1,1), public_available_at=dt(2018,1,1),
            system_ingested_at=dt(2026,1,1), revision_recorded_at=dt(2026,1,1),
            source_id="backfill"))
        assert store.query_at("E","f",dt(2019,1,1), mode=TemporalMode.HISTORICAL_PUBLIC) is not None
        assert store.query_at("E","f",dt(2019,1,1), mode=TemporalMode.SYSTEM_REPLAY) is None
        assert store.query_at("E","f",dt(2026,2,1), mode=TemporalMode.SYSTEM_REPLAY) is not None

    def test_unknown_public_time_excluded_strict(self, store):
        store.append_revision(PITRevision(
            revision_id="u", entity_key="E", record_type="f", payload={"v":"1"},
            effective_from=dt(2020,1,1), public_available_at=None,
            system_ingested_at=dt(2020,1,1), revision_recorded_at=dt(2020,1,1),
            availability_uncertain=True, source_id="x"))
        assert store.query_at("E","f",dt(2021,1,1)) is None


class TestB_AppendOnly:
    def test_supersession_does_not_mutate_original(self, store):
        store.append_revision(_rev("r1", "10", dt(2025,1,1), dt(2025,1,1), dt(2025,1,1)))
        store.append_revision(_rev("r2", "12", dt(2025,1,1), dt(2026,6,1), dt(2026,6,1), sup="r1"))
        hist = store.history("NSE:INE002A01018", "eps")
        assert len(hist) == 2
        r1 = next(r for r in hist if r.revision_id == "r1")
        assert r1.payload["eps"] == "10"
        assert r1.supersedes_revision_id is None
        r2 = next(r for r in hist if r.revision_id == "r2")
        assert r2.supersedes_revision_id == "r1"

    def test_idempotent_append(self, store):
        r = _rev("r1", "10", dt(2025,1,1), dt(2025,1,1), dt(2025,1,1))
        store.append_revision(r)
        store.append_revision(r)
        assert len(store.history("NSE:INE002A01018","eps")) == 1


class TestC_FutureAppendInvariance:
    def test_historical_query_unchanged_after_future_append(self, store):
        store.append_revision(_rev("r1", "10", dt(2025,1,1), dt(2025,1,1), dt(2025,1,1)))
        cutoff = dt(2025,6,1)
        before = store.query_at("NSE:INE002A01018","eps",cutoff)
        h_before = before.content_hash()
        store.append_revision(_rev("r2","999",dt(2025,1,1),dt(2026,6,1),dt(2026,6,1),sup="r1"))
        store.append_revision(_rev("r3","777",dt(2026,1,1),dt(2026,1,1),dt(2026,1,1)))
        after = store.query_at("NSE:INE002A01018","eps",cutoff)
        assert after.content_hash() == h_before
        assert after.payload["eps"] == "10"


class TestJ_StorageRecovery:
    def test_reopen_and_query(self, tmp_path):
        db = tmp_path / "pitdb"
        s = PersistentPITStore(db)
        s.append_revision(_rev("r1","10",dt(2025,1,1),dt(2025,1,1),dt(2025,1,1)))
        s.export_parquet()
        s.close()
        s2 = PersistentPITStore(db)
        sel = s2.query_at("NSE:INE002A01018","eps",dt(2025,6,1))
        assert sel.payload["eps"] == "10"
        assert (db/"parquet"/"pit_revisions.parquet").exists()
        s2.close()

    def test_raw_file_preservation(self, store):
        data = b"SYMBOL,SERIES,CLOSE\nRELIANCE,EQ,2500\n"
        h = store.store_raw_file(data, "nse", "test.csv", acquired_method="local")
        assert store.read_raw_file(h) == data
        h2 = store.store_raw_file(data, "nse", "test.csv")
        assert h2 == h
