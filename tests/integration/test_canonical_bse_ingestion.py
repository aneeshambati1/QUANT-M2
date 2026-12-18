"""BSE local ingestion into the canonical PIT store."""
from datetime import date, datetime, timezone, timedelta
from hashlib import sha256
from decimal import Decimal
from uuid import UUID

import pytest
duckdb = pytest.importorskip("duckdb")

from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.exchange_calendar import ExchangeCalendar
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.providers.raw_archive import RawArchive
from quant_next.truth.identity_resolver import PITIdentityResolver
from quant_next.truth.universe_instrument import PITInstrumentUniverseBuilder
from quant_next.truth.source_registry import SourcePermissionStatus, SourceRegistration, SourceRegistry, SourceUse


BSE_HEADER = (
    "SC_CODE,SC_NAME,SC_GROUP,SC_ID,DATE,OPEN,HIGH,LOW,CLOSE,LAST,"
    "PREVCLOSE,NO_SH_SHD,NET_TRDVAL,NO_TRADES,DELIV_QTY,DELIV_PER,ISIN_CODE\n"
)
PERMISSION_CUTOFF = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)

BSE_ROW = (
    "500325,RELIANCE,A,500325,01-Jan-2024,2500,2550,2480,2540,2538,"
    "2495,1000000,2500000000,5000,605000,60.5,INE002A01018\n"
)

BSE_UDIFF_HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
    "XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,"
    "LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
    "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,"
    "Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4\n"
)
BSE_UDIFF_ROW = (
    "2026-12-18,2026-12-18,CM,BSE,STK,500002,INE117A01022,ABB,A,,,,,"
    "ABB INDIA LIMITED,7606.40,7669.90,7507.85,7507.85,7507.85,7525.10,"
    ",7507.69,,,5187,39239460.00,868,F1,1,,,,,\n"
)


@pytest.fixture
def service(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    master = PITSecurityMaster(store)
    identity = PITIdentityResolver(store=store)
    ingestion = NSEIngestionEngine(
        archive=RawArchive(tmp_path / "raw"),
        pit_store=store,
        identity_resolver=identity,
    )
    bse = BSEBhavcopyProvider(licence_tag="OPERATOR-VERIFIED-TEST")
    universe = PITInstrumentUniverseBuilder(
        master, ExchangeCalendar("BSE")
    )
    registry = SourceRegistry(store)
    registry.register(SourceRegistration(
        source_id="bse_bhavcopy",
        provider_name="Fixture BSE Provider",
        source_type="licensed_market_data",
        data_types=("eod_ohlcv",),
        permission_status=SourcePermissionStatus.RESEARCH_ONLY,
        allowed_uses=(SourceUse.RESEARCH, SourceUse.BACKTEST),
        effective_from=datetime(2020, 1, 1, tzinfo=timezone.utc),
        public_available_at=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        system_ingested_at=datetime(2026, 12, 16, 8, 5, tzinfo=timezone.utc),
        revision_recorded_at=datetime(2026, 12, 16, 8, 6, tzinfo=timezone.utc),
        source_timezone="Asia/Kolkata",
        timestamp_semantics="exchange_event_time",
        terms_reference="fixture:terms",
        licence_document_sha256=sha256(b"fixture licence").hexdigest(),
        review_reference="fixture:review",
        reviewed_by="fixture:reviewer",
        reviewed_at=datetime(2026, 12, 16, 8, 4, tzinfo=timezone.utc),
    ))
    pipeline = CanonicalHistoricalPipeline(
        store, ingestion, master, universe, registry, bse_provider=bse
    )
    try:
        yield store, pipeline
    finally:
        store.close()


def test_bse_file_is_raw_archived_and_persisted_under_canonical_identity(tmp_path, service):
    store, pipeline = service
    directory = tmp_path / "bse"
    directory.mkdir()
    (directory / "20240101.csv").write_text(
        BSE_HEADER + BSE_ROW, encoding="utf-8"
    )

    result = pipeline.ingest_bse_directory(
        directory, date(2024, 1, 1), date(2024, 1, 1), permission_cutoff=PERMISSION_CUTOFF
    )
    assert len(result) == 1
    assert result[0].observations == 1
    assert result[0].rows_persisted == 1
    assert not result[0].quarantined

    row = store.con.execute(
        "SELECT instrument_id, public_available_at, system_ingested_at "
        "FROM fact_eod_ohlcv_raw WHERE exchange='BSE'"
    ).fetchone()
    assert row is not None
    instrument_id = UUID(row[0])
    identity_source = store.con.execute(
        "SELECT source_id FROM pit_revisions "
        "WHERE record_type='security_master' AND entity_key=?",
        [instrument_id.hex],
    ).fetchone()
    assert identity_source is not None
    assert identity_source[0] == "bse_bhavcopy"
    assert row[1].tzinfo is None  # DuckDB UTC storage is normalized on write
    assert row[2].tzinfo is None
    history = pipeline.raw_eod_history(
        instrument_id,
        date(2024, 1, 1),
        date(2024, 1, 1),
        datetime.now(timezone.utc) + timedelta(seconds=1),
        permission_cutoff=PERMISSION_CUTOFF,
        use=SourceUse.BACKTEST,
    )
    assert len(history) == 1
    assert history[0].exchange == "BSE"
    assert history[0].close == Decimal("2540")
    assert history[0].series == "A"
    assert history[0].volume == 1000000
    assert history[0].delivery_qty == 605000
    assert history[0].delivery_pct == Decimal("60.5")


def test_current_bse_udiff_file_ingests_to_canonical_pit_store(tmp_path, service):
    store, pipeline = service
    directory = tmp_path / "bse"
    directory.mkdir()
    filename = "BhavCopy_BSE_CM_0_0_0_20261218_F_0000.CSV"
    (directory / filename).write_text(
        BSE_UDIFF_HEADER + BSE_UDIFF_ROW,
        encoding="utf-8",
    )

    result = pipeline.ingest_bse_directory(
        directory,
        date(2026, 12, 18),
        date(2026, 12, 18),
        permission_cutoff=PERMISSION_CUTOFF,
    )

    assert len(result) == 1
    assert result[0].observations == 1
    assert result[0].rows_persisted == 1
    assert result[0].internal_date == date(2026, 12, 18)
    assert not result[0].quarantined

    row = store.con.execute(
        "SELECT symbol, isin, series, open, close, volume, turnover, num_trades "
        "FROM fact_eod_ohlcv_raw WHERE exchange='BSE'"
    ).fetchone()
    assert row is not None
    assert row[0] == "ABB"
    assert row[1] == "INE117A01022"
    assert row[2] == "A"
    assert Decimal(row[3]) == Decimal("7606.40")
    assert Decimal(row[4]) == Decimal("7507.85")
    assert int(row[5]) == 5187
    assert Decimal(row[6]) == Decimal("39239460.00")
    assert int(row[7]) == 868


def test_bse_udiff_file_with_missing_row_date_is_quarantined(tmp_path, service):
    store, pipeline = service
    directory = tmp_path / "bse"
    directory.mkdir()
    filename = "BhavCopy_BSE_CM_0_0_0_20261218_F_0000.CSV"
    invalid_row = BSE_UDIFF_ROW.replace("2026-12-18", "")
    (directory / filename).write_text(
        BSE_UDIFF_HEADER + invalid_row,
        encoding="utf-8",
    )

    result = pipeline.ingest_bse_directory(
        directory,
        date(2026, 12, 18),
        date(2026, 12, 18),
        permission_cutoff=PERMISSION_CUTOFF,
    )

    assert len(result) == 1
    assert result[0].quarantined
    assert result[0].observations == 0
    assert result[0].rows_persisted == 0
    assert result[0].parse_errors == 1
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_eod_ohlcv_raw WHERE exchange='BSE'"
    ).fetchone()[0] == 0
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_data_quality_issues WHERE category='invalid_internal_date'"
    ).fetchone()[0] == 1


def test_bse_udiff_download_output_flows_into_canonical_pit_store(tmp_path, service, monkeypatch):
    from quant_next.truth.providers.bse_downloader import BSEUDiffArchiveDownloader

    store, pipeline = service
    directory = tmp_path / "bse"
    downloader = BSEUDiffArchiveDownloader(directory, delay_sec=0)
    monkeypatch.setattr(
        downloader,
        "_fetch",
        lambda url: (BSE_UDIFF_HEADER + BSE_UDIFF_ROW).encode("utf-8"),
    )

    downloaded = downloader.download_day(date(2026, 12, 18))
    assert downloaded.status == "downloaded"
    assert downloaded.row_count == 1
    assert downloaded.csv_sha256 == sha256(
        (BSE_UDIFF_HEADER + BSE_UDIFF_ROW).encode("utf-8")
    ).hexdigest()

    ingested = pipeline.ingest_bse_directory(
        directory,
        date(2026, 12, 18),
        date(2026, 12, 18),
        permission_cutoff=PERMISSION_CUTOFF,
    )
    assert len(ingested) == 1
    assert ingested[0].rows_persisted == 1
    assert ingested[0].internal_date == date(2026, 12, 18)
    persisted = store.con.execute(
        "SELECT symbol, isin, series, close FROM fact_eod_ohlcv_raw WHERE exchange='BSE'"
    ).fetchone()
    assert persisted is not None
    assert persisted[:3] == ("ABB", "INE117A01022", "A")
    assert Decimal(persisted[3]) == Decimal("7507.85")


def test_bse_duplicate_file_is_skipped_and_not_double_counted(tmp_path, service):
    store, pipeline = service
    directory = tmp_path / "bse"
    directory.mkdir()
    (directory / "20240101.csv").write_text(BSE_HEADER + BSE_ROW, encoding="utf-8")

    first = pipeline.ingest_bse_directory(
        directory, date(2024, 1, 1), date(2024, 1, 1), permission_cutoff=PERMISSION_CUTOFF
    )
    second = pipeline.ingest_bse_directory(
        directory, date(2024, 1, 1), date(2024, 1, 1), permission_cutoff=PERMISSION_CUTOFF
    )
    assert first[0].rows_persisted == 1
    assert second[0].skipped_duplicate
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_eod_ohlcv_raw WHERE exchange='BSE'"
    ).fetchone()[0] == 1


def test_bse_internal_date_mismatch_is_archived_but_quarantined(tmp_path, service):
    store, pipeline = service
    directory = tmp_path / "bse"
    directory.mkdir()
    (directory / "20240102.csv").write_text(BSE_HEADER + BSE_ROW, encoding="utf-8")

    result = pipeline.ingest_bse_directory(
        directory, date(2024, 1, 2), date(2024, 1, 2), permission_cutoff=PERMISSION_CUTOFF
    )
    assert result[0].quarantined
    assert result[0].rows_persisted == 0
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_source_files"
    ).fetchone()[0] == 1
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_eod_ohlcv_raw WHERE exchange='BSE'"
    ).fetchone()[0] == 0
    assert store.con.execute(
        "SELECT COUNT(*) FROM fact_data_quality_issues WHERE category='date_mismatch'"
    ).fetchone()[0] == 1


def test_bse_archived_file_can_be_enriched_with_publication_evidence(tmp_path, service):
    store, pipeline = service
    directory = tmp_path / "bse"
    directory.mkdir()
    (directory / "20240101.csv").write_text(BSE_HEADER + BSE_ROW, encoding="utf-8")
    first = pipeline.ingest_bse_directory(
        directory, date(2024, 1, 1), date(2024, 1, 1),
        permission_cutoff=PERMISSION_CUTOFF,
    )
    assert first[0].rows_persisted == 1

    evidence_hash = sha256(b"fixture publication evidence").hexdigest()
    published_at = datetime(2024, 1, 1, 19, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    enriched = pipeline.ingest_bse_directory(
        directory,
        date(2024, 1, 1),
        date(2024, 1, 1),
        permission_cutoff=PERMISSION_CUTOFF,
        availability_evidence_by_date={date(2024, 1, 1): (published_at, evidence_hash)},
    )
    assert enriched[0].rows_persisted == 1
    assert not enriched[0].skipped_duplicate
    rows = store.con.execute(
        """SELECT availability_uncertain, availability_evidence_hash
           FROM fact_eod_ohlcv_raw WHERE exchange='BSE'
           ORDER BY availability_uncertain DESC"""
    ).fetchall()
    assert rows == [(True, None), (False, evidence_hash)]

    instrument_id = UUID(store.con.execute(
        "SELECT instrument_id FROM fact_eod_ohlcv_raw WHERE exchange='BSE' LIMIT 1"
    ).fetchone()[0])
    history = pipeline.raw_eod_history(
        instrument_id,
        date(2024, 1, 1),
        date(2024, 1, 1),
        datetime(2024, 1, 2, 20, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        permission_cutoff=PERMISSION_CUTOFF,
        use=SourceUse.BACKTEST,
        mode=__import__("quant_next.truth.pit_model", fromlist=["TemporalMode"]).TemporalMode.HISTORICAL_PUBLIC,
    )
    assert len(history) == 1
    assert history[0].availability_uncertain is False
    assert history[0].availability_evidence_hash == evidence_hash
