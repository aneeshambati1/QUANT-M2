"""Persistent ingestion-run audit metadata tests."""
from datetime import date, datetime, timezone

import pytest

duckdb = pytest.importorskip("duckdb")

from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.providers.raw_archive import RawArchive
from quant_next.truth.identity_resolver import PITIdentityResolver


LEGACY = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,"
    "TIMESTAMP,TOTALTRADES,ISIN\n"
    "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,"
    "01-JAN-2024,5000,INE002A01018\n"
)


@pytest.fixture
def store(tmp_path):
    instance = PersistentPITStore(tmp_path / "pit")
    try:
        yield instance
    finally:
        instance.close()


def test_run_can_be_started_then_finalized_idempotently(store):
    started = datetime(2024, 1, 1, 10, tzinfo=timezone.utc)
    run_id = store.record_ingestion_run(
        run_id="unit-run-1",
        source_id="nse_bhavcopy",
        started_at=started,
        parser_version="test",
    )
    assert run_id == "unit-run-1"
    open_run = store.get_ingestion_run(run_id)
    assert open_run is not None
    assert open_run["finished_at"] is None

    store.record_ingestion_run(
        run_id=run_id,
        source_id="nse_bhavcopy",
        started_at=started,
        finished_at=datetime(2024, 1, 1, 10, 5, tzinfo=timezone.utc),
        parser_version="test",
        files_seen=2,
        rows_ok=100,
        rows_error=3,
        notes="finished",
    )
    final = store.get_ingestion_run(run_id)
    assert final is not None
    assert final["files_seen"] == 2
    assert final["rows_ok"] == 100
    assert final["rows_error"] == 3
    assert final["finished_at"] > final["started_at"]
    assert store.list_ingestion_runs(source_id="nse_bhavcopy")[0]["run_id"] == run_id


def test_run_rejects_mutated_identity_or_negative_counts(store):
    started = datetime(2024, 1, 1, tzinfo=timezone.utc)
    store.record_ingestion_run(
        run_id="unit-run-2", source_id="nse_bhavcopy", started_at=started
    )
    with pytest.raises(ValueError):
        store.record_ingestion_run(
            run_id="unit-run-2", source_id="bse_bhavcopy", started_at=started
        )
    with pytest.raises(ValueError):
        store.record_ingestion_run(
            source_id="nse_bhavcopy", started_at=started, files_seen=-1
        )


def test_nse_directory_ingestion_persists_run_evidence(tmp_path, store):
    archive_dir = tmp_path / "archive"
    data_dir = tmp_path / "bhavcopy"
    data_dir.mkdir()
    (data_dir / "PR010124.csv").write_text(LEGACY, encoding="utf-8")
    engine = NSEIngestionEngine(
        archive=RawArchive(archive_dir),
        pit_store=store,
        identity_resolver=PITIdentityResolver(store=store),
    )

    results = engine.ingest_directory(
        data_dir, date(2024, 1, 1), date(2024, 1, 1)
    )
    assert len(results) == 1
    assert results[0].rows_persisted == 1

    runs = store.list_ingestion_runs(source_id="nse_bhavcopy")
    assert len(runs) == 1
    assert runs[0]["finished_at"] is not None
    assert runs[0]["files_seen"] == 1
    assert runs[0]["rows_ok"] == 1
    assert runs[0]["rows_error"] == 0
