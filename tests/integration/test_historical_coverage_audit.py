"""Point-in-time historical coverage audit tests using synthetic evidence only."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from quant_next.truth.coverage_report import CoverageGrade
from quant_next.truth.historical_coverage import (
    HistoricalCoverageAuditor,
    HistoricalCoverageError,
    HistoricalCoverageStatus,
    HistoricalSourceEvidence,
    InstrumentSessionEvidence,
    InstrumentSessionStatus,
)
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.source_registry import (
    SourcePermissionStatus,
    SourceRegistration,
    SourceRegistry,
    SourceUse,
)

UTC = timezone.utc
CUTOFF = datetime.now(UTC) + timedelta(days=1)


def _register_source(registry, source_id, data_type, *, permitted=True):
    reviewed = datetime(2024, 1, 2, 9, 0, tzinfo=UTC)
    ingested = datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    registry.register(SourceRegistration(
        source_id=source_id,
        provider_name=f"Fixture authority for {source_id}",
        source_type="operator_supplied_historical_evidence",
        data_types=(data_type,),
        permission_status=SourcePermissionStatus.RESEARCH_ONLY,
        allowed_uses=(SourceUse.BACKTEST,) if permitted else (SourceUse.RESEARCH,),
        effective_from=datetime(2020, 1, 1, tzinfo=UTC),
        public_available_at=datetime(2024, 1, 2, 8, 0, tzinfo=UTC),
        system_ingested_at=ingested,
        revision_recorded_at=datetime(2024, 1, 2, 10, 5, tzinfo=UTC),
        source_timezone="Asia/Kolkata",
        timestamp_semantics="source_publication_and_system_ingestion",
        terms_reference=f"fixture:terms:{source_id}",
        licence_document_sha256="a" * 64,
        review_reference=f"fixture:review:{source_id}",
        reviewed_by="unit-test-reviewer",
        reviewed_at=reviewed,
    ))


def _archive_evidence(store, registry, source_id, data_type, payload, *, permitted=True):
    raw = payload
    file_hash = store.store_raw_file(
        raw,
        source_id,
        f"{source_id}.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="operator_supplied_test_fixture",
    )
    _register_source(registry, source_id, data_type, permitted=permitted)
    return HistoricalSourceEvidence(
        source_id=source_id,
        file_sha256=file_hash,
        public_available_at=datetime(2024, 1, 2, 8, 0, tzinfo=UTC),
        system_ingested_at=datetime.now(UTC),
        grade=CoverageGrade.VERIFIED_EXCHANGE,
    )


@pytest.fixture
def audit_context(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    registry = SourceRegistry(store)
    calendar = _archive_evidence(
        store, registry, "calendar:nse:fixture", "exchange_calendar",
        b"session_date\n2025-01-02\n2025-01-03\n",
    )
    universe = _archive_evidence(
        store, registry, "universe:nse:fixture", "historical_universe_status",
        b"session_date,instrument_id,status,series\n"
        b"2025-01-02,INS-A,trading_required,EQ\n"
        b"2025-01-02,INS-B,suspended,\n"
        b"2025-01-02,INS-C,delisted,\n"
        b"2025-01-03,INS-A,trading_required,EQ\n"
        b"2025-01-03,INS-B,trading_required,EQ\n"
        b"2025-01-03,INS-C,delisted,\n",
    )
    eod = _archive_evidence(
        store, registry, "eod:nse:fixture", "eod_ohlcv",
        b"trade_date,instrument_id,series,close\n"
        b"2025-01-02,INS-A,EQ,101\n"
        b"2025-01-03,INS-A,EQ,101\n"
        b"2025-01-03,INS-B,EQ,99\n",
    )
    try:
        yield store, registry, calendar, universe, eod
    finally:
        store.close()


def _insert_eod(
    store, *, instrument, day, source_hash, public_at=None, ingested_at=None,
    source_id="eod:nse:fixture", resolved=True, unknown_availability=False,
    series="EQ",
):
    if public_at is None and not unknown_availability:
        public_at = datetime.combine(day, time(13, 30), tzinfo=UTC)
    if ingested_at is None:
        ingested_at = datetime.now(UTC)
    store.insert_eod({
        "instrument_id": instrument,
        "exchange": "NSE",
        "symbol": instrument,
        "trade_date": day,
        "series": series,
        "open": Decimal("100"),
        "high": Decimal("102"),
        "low": Decimal("99"),
        "close": Decimal("101"),
        "volume": 1000,
        "turnover": Decimal("101000"),
        "identity_resolved": resolved,
        "source_file_hash": source_hash,
        "source_id": source_id,
        "parser_version": "synthetic-test-v1",
        "public_available_at": public_at,
        "system_ingested_at": ingested_at,
    })


def _evidence_rows():
    day1, day2 = date(2025, 1, 2), date(2025, 1, 3)
    return (
        InstrumentSessionEvidence(day1, "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
        InstrumentSessionEvidence(day1, "INS-B", InstrumentSessionStatus.SUSPENDED),
        InstrumentSessionEvidence(day1, "INS-C", InstrumentSessionStatus.DELISTED),
        InstrumentSessionEvidence(day2, "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
        InstrumentSessionEvidence(day2, "INS-B", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
        InstrumentSessionEvidence(day2, "INS-C", InstrumentSessionStatus.DELISTED),
    )



def _archive_custom_universe(store, registry, source_id, rows):
    lines = ["session_date,instrument_id,status,series"]
    for row in rows:
        lines.append(
            ",".join((
                row.session_date.isoformat(),
                row.instrument_id,
                row.status.value,
                row.series or "",
            ))
        )
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return _archive_evidence(
        store, registry, source_id, "historical_universe_status", payload
    )

def _archive_custom_eod(store, registry, source_id, rows):
    lines = ["trade_date,instrument_id,series,close"]
    for day, instrument_id, series, close in rows:
        lines.append(
            ",".join((day.isoformat(), instrument_id, series, str(close)))
        )
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return _archive_evidence(store, registry, source_id, "eod_ohlcv", payload)


def _run(
    store, registry, calendar, universe, eod, rows=None, *,
    delisted_complete=True, include_eod_grade=True,
):
    auditor = HistoricalCoverageAuditor(store, registry)
    return auditor.audit(
        exchange="NSE",
        start_date=date(2025, 1, 2),
        end_date=date(2025, 1, 3),
        expected_sessions=(date(2025, 1, 2), date(2025, 1, 3)),
        instrument_session_evidence=rows,
        calendar_source=calendar,
        universe_source=universe,
        knowledge_cutoff=CUTOFF,
        scope="Synthetic complete historical universe fixture; not real exchange evidence",
        delisted_history_attested_complete=delisted_complete,
        eod_source_grades=(
            {eod.source_id: eod.grade}
            if include_eod_grade else {}
        ),
    )


def test_complete_audit_counts_delisted_and_suspended_names_without_claiming_survivorship_free(audit_context):
    store, registry, calendar, universe, eod = audit_context
    _insert_eod(store, instrument="INS-A", day=date(2025, 1, 2), source_hash=eod.file_sha256)
    _insert_eod(store, instrument="INS-A", day=date(2025, 1, 3), source_hash=eod.file_sha256)
    _insert_eod(store, instrument="INS-B", day=date(2025, 1, 3), source_hash=eod.file_sha256)

    report = _run(store, registry, calendar, universe, eod)
    assert report.status is HistoricalCoverageStatus.COMPLETE
    assert report.grade is CoverageGrade.VERIFIED_EXCHANGE
    assert report.expected_observations == 3
    assert report.observed_expected_observations == 3
    assert report.missing_observations == 0
    assert report.delisted_instrument_count == 1
    assert report.suspended_instrument_sessions == 1
    assert report.survivorship_free_claim is False
    report.require_backtest_eligible()
    assert report.content_sha256 == report.as_dict()["content_sha256"]


def test_missing_trading_row_marks_coverage_partial(audit_context):
    store, registry, calendar, universe, eod = audit_context
    _insert_eod(store, instrument="INS-A", day=date(2025, 1, 2), source_hash=eod.file_sha256)
    _insert_eod(store, instrument="INS-A", day=date(2025, 1, 3), source_hash=eod.file_sha256)

    report = _run(store, registry, calendar, universe, eod)
    assert report.status is HistoricalCoverageStatus.PARTIAL
    assert report.duplicate_universe_status_records == 0
    assert report.missing_observations == 1
    with pytest.raises(HistoricalCoverageError, match="not complete"):
        report.require_backtest_eligible()


def test_explicit_statuses_do_not_treat_suspended_or_delisted_as_missing_prices(audit_context):
    store, registry, calendar, universe, eod = audit_context
    _insert_eod(store, instrument="INS-A", day=date(2025, 1, 2), source_hash=eod.file_sha256)
    _insert_eod(store, instrument="INS-A", day=date(2025, 1, 3), source_hash=eod.file_sha256)
    _insert_eod(store, instrument="INS-B", day=date(2025, 1, 3), source_hash=eod.file_sha256)

    report = _run(store, registry, calendar, universe, eod)
    assert report.missing_observations == 0
    assert report.not_yet_listed_instrument_sessions == 0
    assert report.official_no_trade_instrument_sessions == 0


def test_unregistered_backtest_source_is_unverifiable(audit_context):
    store, registry, calendar, universe, eod = audit_context
    source_id = "eod:nse:unpermitted-fixture"
    raw_hash = store.store_raw_file(
        b"trade_date,instrument_id,close\n"
        b"2025-01-02,INS-A,100\n"
        b"2025-01-03,INS-A,101\n"
        b"2025-01-03,INS-B,99\n",
        source_id,
        "unpermitted-eod.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="operator_supplied_test_fixture",
    )
    _register_source(registry, source_id, "eod_ohlcv", permitted=False)
    unpermitted = HistoricalSourceEvidence(
        source_id=source_id,
        file_sha256=raw_hash,
        public_available_at=datetime(2024, 1, 2, 8, 0, tzinfo=UTC),
        system_ingested_at=datetime.now(UTC),
        grade=CoverageGrade.VERIFIED_EXCHANGE,
    )
    _insert_eod(
        store, instrument="INS-A", day=date(2025, 1, 2),
        source_hash=raw_hash, source_id=source_id,
    )

    report = _run(store, registry, calendar, universe, unpermitted)
    assert report.status is HistoricalCoverageStatus.UNVERIFIABLE
    assert report.unauthorized_eod_sources == 1
    assert report.grade is CoverageGrade.UNVERIFIED


def test_missing_raw_archive_bytes_are_not_accepted_as_evidence(audit_context):
    store, registry, calendar, universe, eod = audit_context
    _insert_eod(
        store, instrument="INS-A", day=date(2025, 1, 2),
        source_hash="b" * 64,
    )
    report = _run(store, registry, calendar, universe, eod)
    assert report.status is HistoricalCoverageStatus.UNVERIFIABLE
    assert report.corrupt_or_missing_raw_files >= 1


def test_unknown_availability_and_unresolved_identity_are_counted(audit_context):
    store, registry, calendar, universe, eod = audit_context
    _insert_eod(
        store, instrument="INS-A", day=date(2025, 1, 2),
        source_hash=eod.file_sha256, unknown_availability=True,
    )
    _insert_eod(
        store, instrument="INS-A", day=date(2025, 1, 3),
        source_hash=eod.file_sha256, resolved=False,
    )

    report = _run(store, registry, calendar, universe, eod)
    assert report.unknown_availability_rows == 1
    assert report.unresolved_identity_rows == 1
    assert report.status is HistoricalCoverageStatus.UNVERIFIABLE


def test_unknown_or_missing_universe_status_fails_closed(audit_context):
    store, registry, calendar, universe, eod = audit_context
    rows = (
        InstrumentSessionEvidence(date(2025, 1, 2), "INS-A", InstrumentSessionStatus.UNKNOWN),
        InstrumentSessionEvidence(date(2025, 1, 3), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
    )
    _insert_eod(store, instrument="INS-A", day=date(2025, 1, 3), source_hash=eod.file_sha256)
    universe = _archive_custom_universe(
        store, registry, "universe:nse:unknown-fixture", rows
    )
    report = _run(store, registry, calendar, universe, eod)
    assert report.status is HistoricalCoverageStatus.UNVERIFIABLE
    assert report.missing_universe_sessions == 0


def test_duplicate_universe_rows_are_visible_as_data_issues(audit_context):
    store, registry, calendar, universe, eod = audit_context
    rows = _evidence_rows() + (_evidence_rows()[0],)
    universe = _archive_custom_universe(
        store, registry, "universe:nse:duplicate-fixture", rows
    )
    report = _run(store, registry, calendar, universe, eod)
    assert report.status is HistoricalCoverageStatus.PARTIAL
    assert report.duplicate_universe_status_records == 1


def test_eod_source_requires_its_own_quality_grade(audit_context):
    store, registry, calendar, universe, eod = audit_context
    _insert_eod(
        store, instrument="INS-A", day=date(2025, 1, 2),
        source_hash=eod.file_sha256,
    )
    report = _run(
        store, registry, calendar, universe, eod,
        include_eod_grade=False,
    )
    assert report.status is HistoricalCoverageStatus.UNVERIFIABLE
    assert report.ungraded_eod_sources == 1
    assert report.eod_source_ids == (eod.source_id,)


def test_coverage_keeps_distinct_exchange_series_for_one_instrument(audit_context):
    store, registry, calendar, universe, eod = audit_context
    rows = (
        InstrumentSessionEvidence(date(2025, 1, 2), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
        InstrumentSessionEvidence(date(2025, 1, 2), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "BE"),
        InstrumentSessionEvidence(date(2025, 1, 3), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
        InstrumentSessionEvidence(date(2025, 1, 3), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "BE"),
    )
    universe = _archive_custom_universe(
        store, registry, "universe:nse:multi-series-fixture", rows
    )
    eod = _archive_custom_eod(
        store,
        registry,
        "eod:nse:multi-series-fixture",
        (
            (date(2025, 1, 2), "INS-A", "EQ", "101"),
            (date(2025, 1, 2), "INS-A", "BE", "101"),
            (date(2025, 1, 3), "INS-A", "EQ", "102"),
            (date(2025, 1, 3), "INS-A", "BE", "102"),
        ),
    )
    for day in (date(2025, 1, 2), date(2025, 1, 3)):
        for series in ("EQ", "BE"):
            _insert_eod(
                store,
                instrument="INS-A",
                day=day,
                source_hash=eod.file_sha256,
                series=series,
                source_id=eod.source_id,
            )
    report = _run(store, registry, calendar, universe, eod)
    assert report.expected_observations == 4
    assert report.observed_expected_observations == 4
    assert report.missing_observations == 0
    assert report.duplicate_universe_status_records == 0
    assert report.unique_historical_instruments == 1


def test_caller_supplied_universe_rows_must_match_archived_bytes(audit_context):
    store, registry, calendar, universe, eod = audit_context
    forged_rows = (
        InstrumentSessionEvidence(
            date(2025, 1, 2), "INS-FORGED",
            InstrumentSessionStatus.TRADING_REQUIRED, "EQ",
        ),
        InstrumentSessionEvidence(
            date(2025, 1, 3), "INS-FORGED",
            InstrumentSessionStatus.TRADING_REQUIRED, "EQ",
        ),
    )
    with pytest.raises(HistoricalCoverageError, match="differ from the archived"):
        _run(store, registry, calendar, universe, eod, rows=forged_rows)


def test_multi_series_coverage_does_not_collapse_series_or_mark_it_duplicate(audit_context):
    store, registry, calendar, universe, eod = audit_context
    rows = (
        InstrumentSessionEvidence(date(2025, 1, 2), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
        InstrumentSessionEvidence(date(2025, 1, 2), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "BE"),
        InstrumentSessionEvidence(date(2025, 1, 3), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "EQ"),
        InstrumentSessionEvidence(date(2025, 1, 3), "INS-A", InstrumentSessionStatus.TRADING_REQUIRED, "BE"),
    )
    universe = _archive_custom_universe(
        store, registry, "universe:nse:multi-series-fixture", rows
    )
    eod = _archive_custom_eod(
        store,
        registry,
        "eod:nse:multi-series-fixture",
        (
            (date(2025, 1, 2), "INS-A", "EQ", "101"),
            (date(2025, 1, 2), "INS-A", "BE", "101"),
            (date(2025, 1, 3), "INS-A", "EQ", "102"),
            (date(2025, 1, 3), "INS-A", "BE", "102"),
        ),
    )
    for day in (date(2025, 1, 2), date(2025, 1, 3)):
        for series in ("EQ", "BE"):
            _insert_eod(
                store, instrument="INS-A", day=day,
                source_hash=eod.file_sha256, series=series,
                source_id=eod.source_id,
            )
    report = _run(store, registry, calendar, universe, eod)
    assert report.expected_observations == 4
    assert report.observed_expected_observations == 4
    assert report.missing_observations == 0
    assert report.duplicate_universe_status_records == 0
    assert report.unique_historical_instruments == 1


def test_conflicting_same_time_eod_revisions_are_unverifiable(audit_context):
    store, registry, calendar, universe, eod = audit_context
    day = date(2025, 1, 2)
    public_at = datetime(2025, 1, 2, 13, 30, tzinfo=UTC)
    correction_bytes = (
        b"trade_date,instrument_id,series,close\n"
        b"2025-01-02,INS-A,EQ,102\n"
    )
    correction_hash = store.store_raw_file(
        correction_bytes,
        eod.source_id,
        "same-time-correction.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="operator_supplied_test_fixture",
    )
    # Both raw files are archived before either row is system-ingested.
    ingested_at = datetime.now(UTC)
    _insert_eod(
        store, instrument="INS-A", day=day,
        source_hash=eod.file_sha256,
        public_at=public_at, ingested_at=ingested_at,
    )
    _insert_eod(
        store, instrument="INS-A", day=day,
        source_hash=correction_hash,
        public_at=public_at, ingested_at=ingested_at,
    )
    report = _run(store, registry, calendar, universe, eod)
    assert report.ambiguous_latest_revisions == 1
    assert report.status is HistoricalCoverageStatus.UNVERIFIABLE
