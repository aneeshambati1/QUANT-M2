"""Batch 1A REAL DuckDB PIT-store integration (auto-skipped when duckdb absent)."""
import pytest
from datetime import date, datetime, timezone
duckdb=pytest.importorskip("duckdb")
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.pit_model import PITRevision
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.providers.raw_archive import RawArchive
from quant_next.truth.identity_resolver import PITIdentityResolver
LEG=("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
     "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,01-JAN-2024,5000,INE002A01018\n")
WRONG=LEG.replace("01-JAN-2024","15-JAN-2024")
NSE_UDIFF_HEADER = (
    "TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,"
    "LastPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,DlvryQty,DlvryPct\n"
)
NSE_UDIFF_ROW = (
    "2024-01-01,TEST,EQ,INE117A01022,10,11,9,10,10,9,1000,10000,10,500,50\n"
)

D=lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
@pytest.fixture
def store(tmp_path):
    s=PersistentPITStore(tmp_path/"pit"); yield s; s.close()
def _engine(tmp_path,store):
    return NSEIngestionEngine(archive=RawArchive(tmp_path/"arc"),pit_store=store,identity_resolver=PITIdentityResolver(store=store))
class TestIngestToPIT:
    def test_eod_row_persisted_and_queryable(self,tmp_path,store):
        f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        res=_engine(tmp_path,store).ingest_file(f,date(2024,1,1)); assert res.rows_persisted==1
        row=store.con.execute("SELECT symbol,isin,series,close,identity_resolved,exchange FROM fact_eod_ohlcv_raw WHERE symbol='RELIANCE'").fetchone()
        assert row[0]=="RELIANCE" and row[1]=="INE002A01018" and row[2]=="EQ" and float(row[3])==2540.0 and row[4] is True and row[5]=="NSE"
    def test_raw_file_and_dedup_persistent(self,tmp_path,store):
        f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        r1=_engine(tmp_path,store).ingest_file(f,date(2024,1,1)); r2=_engine(tmp_path,store).ingest_file(f,date(2024,1,1))
        assert not r1.skipped_duplicate and r2.skipped_duplicate
        assert store.con.execute("SELECT COUNT(*) FROM fact_eod_ohlcv_raw").fetchone()[0]==1
        assert store.con.execute("SELECT COUNT(*) FROM fact_source_files").fetchone()[0]==1
    def test_quarantine_persists_no_eod(self,tmp_path,store):
        f=tmp_path/"PR010124.csv"; f.write_text(WRONG)
        res=_engine(tmp_path,store).ingest_file(f,date(2024,1,1)); assert res.quarantined
        assert store.con.execute("SELECT COUNT(*) FROM fact_eod_ohlcv_raw").fetchone()[0]==0
        assert store.con.execute("SELECT COUNT(*) FROM fact_source_files").fetchone()[0]==1
        assert store.con.execute("SELECT COUNT(*) FROM fact_data_quality_issues WHERE category='date_mismatch'").fetchone()[0]==1
    def test_identity_revision_registered(self,tmp_path,store):
        f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        _engine(tmp_path,store).ingest_file(f,date(2024,1,1))
        assert store.con.execute("SELECT COUNT(*) FROM pit_revisions WHERE record_type='security_master'").fetchone()[0]==1
    def test_golden_query_append_invariance_through_store(self,tmp_path,store):
        r1=PITRevision(revision_id="h1",entity_key="E1",record_type="fundamental",payload={"eps":"10"},effective_from=D("2024-01-01"),
            public_available_at=D("2024-01-01T18:00"),system_ingested_at=D("2024-01-01T18:00"),revision_recorded_at=D("2024-01-01T18:00"))
        store.append_revision(r1); before=store.query_at("E1","fundamental",D("2024-06-01"))
        store.append_revision(PITRevision(revision_id="h2",entity_key="E1",record_type="fundamental",payload={"eps":"99"},effective_from=D("2025-01-01"),
            public_available_at=D("2025-01-01T18:00"),system_ingested_at=D("2025-01-01T18:00"),revision_recorded_at=D("2025-01-01T18:00")))
        store.append_revision(PITRevision(revision_id="bad",entity_key="E1",record_type="fundamental",payload={"corrupt":True},effective_from=D("2024-01-01"),
            public_available_at=D("2025-06-01"),system_ingested_at=D("2025-06-01"),revision_recorded_at=D("2025-06-01")))
        after=store.query_at("E1","fundamental",D("2024-06-01"))
        assert before.revision_id==after.revision_id=="h1" and after.payload=={"eps":"10"}
    def test_parquet_export(self,tmp_path,store):
        f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        _engine(tmp_path,store).ingest_file(f,date(2024,1,1)); store.export_parquet()
        assert (store.parquet_dir/"eod_ohlcv_raw.parquet").exists()


def test_nse_udiff_missing_trading_date_is_quarantined(tmp_path, store):
    path = tmp_path / "udiff-missing-date.csv"
    row = NSE_UDIFF_ROW.replace("2024-01-01", "")
    path.write_text(NSE_UDIFF_HEADER + row, encoding="utf-8")

    result = _engine(tmp_path, store).ingest_file(path, date(2024, 1, 1))

    assert result.quarantined
    assert result.date_mismatch
    assert result.internal_date is None
    assert result.rows_persisted == 0
    assert result.parse_errors == 1
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_eod_ohlcv_raw WHERE exchange='NSE'"
    ).fetchone()[0] == 0
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_data_quality_issues WHERE category='invalid_internal_date'"
    ).fetchone()[0] == 1
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_data_quality_issues WHERE category='date_integrity_failure'"
    ).fetchone()[0] == 1


def test_nse_udiff_mixed_trading_dates_quarantine_entire_file(tmp_path, store):
    path = tmp_path / "udiff-mixed-date.csv"
    second = NSE_UDIFF_ROW.replace("2024-01-01", "2024-01-02").replace("TEST", "TEST2")
    path.write_text(NSE_UDIFF_HEADER + NSE_UDIFF_ROW + second, encoding="utf-8")

    result = _engine(tmp_path, store).ingest_file(path, date(2024, 1, 1))

    assert result.quarantined
    assert result.date_mismatch
    assert result.internal_date is None
    assert result.observations == 2
    assert result.rows_persisted == 0
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_eod_ohlcv_raw WHERE exchange='NSE'"
    ).fetchone()[0] == 0
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_data_quality_issues WHERE category='mixed_internal_dates'"
    ).fetchone()[0] == 1
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_data_quality_issues WHERE category='date_integrity_failure'"
    ).fetchone()[0] == 1
