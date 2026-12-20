from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from quant_next.evaluation.backtest_cli import _parse_strategy_routing
from quant_next.discovery.pit_pipeline import (
    PITDiscoveryPipeline,
    PITDiscoveryScanRejected,
)
from quant_next.discovery.volatility_timing_family import VolatilityTimingFamily
from quant_next.discovery.rotation_family import RotationFamily
from quant_next.research.pit_factor_model import PITSectorClassification
from quant_next.truth.feature_engineering import PITAdjustedBar
from quant_next.truth.pit_model import TemporalMode


IST = ZoneInfo("Asia/Kolkata")
SECURITY = UUID(int=9001)
CUTOFF_TIME = time(16, 0)


def _price_history(*, missing_index=None, uncertain_index=None):
    start = date(2025, 1, 1)
    rows = []
    close = Decimal("100")
    for index in range(130):
        day = start + timedelta(days=index)
        if index > 0:
            # A high-volatility history followed by a compressed final month.
            change = (
                Decimal("1.01") if index % 2 else Decimal("0.99")
            ) if index <= 109 else (
                Decimal("1.0001") if index % 2 else Decimal("0.9999")
            )
            close *= change
        if index == missing_index:
            continue
        session_at = datetime.combine(day, time(15, 30), tzinfo=IST)
        rows.append(PITAdjustedBar(
            instrument_id=SECURITY,
            session_date=session_at,
            adjusted_close=close,
            traded_price=close,
            volume=100_000,
            currency="INR",
            turnover=Decimal("6000000"),
            effective_at=session_at,
            public_available_at=session_at + timedelta(minutes=15),
            system_ingested_at=session_at + timedelta(minutes=20),
            source_id="synthetic-fixture",
            source_hash="a" * 64,
            adjustment_basis_id="fixture-adjustment-v1",
            availability_uncertain=index == uncertain_index,
        ))
    return start, rows


def _scan(
    rows,
    *,
    mode=TemporalMode.HISTORICAL_PUBLIC,
    family=None,
    sector_classifications=None,
    universe_evidence=None,
    calendar_provenance=None,
):
    start = rows[0].session_date.astimezone(IST).date()
    end = date(2025, 1, 1) + timedelta(days=129)
    sessions = tuple(start + timedelta(days=index) for index in range((end - start).days + 1))
    return PITDiscoveryPipeline((family or VolatilityTimingFamily(),)).scan(
        rows,
        universe_ids=(SECURITY,),
        symbol_by_security={SECURITY: "TEST"},
        expected_sessions=sessions,
        as_of=end,
        knowledge_cutoff=datetime.combine(end, CUTOFF_TIME, tzinfo=IST),
        mode=mode,
        sector_classifications=sector_classifications,
        universe_evidence=universe_evidence,
        calendar_provenance=calendar_provenance,
    )


def test_pit_pipeline_runs_existing_family_on_cutoff_eligible_bars():
    _, rows = _price_history()
    result = _scan(rows)

    assert result.report.eligible_instrument_count == 1
    assert result.report.eligible_bar_count == 130
    assert result.report.family_signal_counts == (("volatility_timing", 1),)
    assert len(result.signals) == 1
    assert result.signals[0].family_name == "volatility_timing"
    assert result.signals[0].signal_date == result.report.as_of
    assert result.aggregate_market_state.as_of == result.report.as_of
    assert result.aggregate_market_state.n_securities == 1
    assert result.aggregate_market_state.data_quality_flag == "insufficient"
    repeated = _scan(rows)
    assert result.report.input_sha256 == repeated.report.input_sha256
    assert result.report.signals_sha256 == repeated.report.signals_sha256
    assert result.source_ref.endswith(result.report.input_sha256)
    session_inputs = result.canonical_session_inputs()
    assert session_inputs["discovery_signals"] == result.signals
    assert session_inputs["discovery_source_ref"] == result.source_ref
    assert session_inputs["discovery_source_sha256"] == result.report.input_sha256
    assert session_inputs["aggregate_market_state"] == result.aggregate_market_state
    assert session_inputs["aggregate_market_state_knowledge_cutoff"] == result.report.knowledge_cutoff.astimezone(IST)
    assert session_inputs["aggregate_market_state_source_ref"] == result.source_ref
    assert session_inputs["aggregate_market_state_source_sha256"] == result.report.input_sha256


def test_future_bars_do_not_change_the_point_in_time_discovery_hash():
    _, rows = _price_history()
    original = _scan(rows)
    future_day = original.report.as_of + timedelta(days=1)
    future_at = datetime.combine(future_day, time(15, 30), tzinfo=IST)
    future = PITAdjustedBar(
        instrument_id=SECURITY,
        session_date=future_at,
        adjusted_close=Decimal("999"),
        traded_price=Decimal("999"),
        volume=100_000,
        currency="INR",
        effective_at=future_at,
        public_available_at=future_at + timedelta(minutes=15),
        system_ingested_at=future_at + timedelta(minutes=20),
        source_id="future-fixture",
        source_hash="b" * 64,
        adjustment_basis_id="fixture-adjustment-v1",
    )
    appended = _scan([*rows, future])
    assert appended.report.input_sha256 == original.report.input_sha256
    assert appended.report.signals_sha256 == original.report.signals_sha256
    assert appended.report.excluded_future_session == 1


def test_historically_uncertain_bar_is_excluded_and_breaks_contiguous_history():
    _, rows = _price_history(uncertain_index=10)
    with pytest.raises(PITDiscoveryScanRejected, match="no universe instruments"):
        _scan(rows)


def test_missing_exchange_session_excludes_instrument_instead_of_stretching_lookback():
    _, rows = _price_history(missing_index=10)
    with pytest.raises(PITDiscoveryScanRejected, match="no universe instruments"):
        _scan(rows)


def test_duplicate_cutoff_eligible_bars_fail_closed():
    _, rows = _price_history()
    duplicate = rows[20]
    with pytest.raises(PITDiscoveryScanRejected, match="ambiguous duplicate"):
        _scan([*rows, duplicate])


def test_system_replay_uses_ingestion_clock_not_public_clock():
    _, rows = _price_history(uncertain_index=10)
    # The feature was unavailable under the historical-public clock but was
    # present in the system's replay archive by the chosen system cutoff.
    result = _scan(rows, mode=TemporalMode.SYSTEM_REPLAY)
    assert result.report.eligible_instrument_count == 1
    assert result.report.eligible_bar_count == 130


def test_historical_public_hash_ignores_later_internal_ingestion_metadata():
    from dataclasses import replace

    _, rows = _price_history()
    original = _scan(rows)
    revised_archive_metadata = [
        replace(row, system_ingested_at=row.system_ingested_at + timedelta(days=365))
        for row in rows
    ]
    changed = _scan(revised_archive_metadata)
    assert changed.report.input_sha256 == original.report.input_sha256


def test_universe_symbol_map_must_be_exact_and_unambiguous():
    _, rows = _price_history()
    pipeline = PITDiscoveryPipeline((VolatilityTimingFamily(),))
    end = date(2025, 1, 1) + timedelta(days=129)
    sessions = tuple(date(2025, 1, 1) + timedelta(days=i) for i in range(130))
    with pytest.raises(ValueError, match="every and only PIT universe"):
        pipeline.scan(
            rows,
            universe_ids=(SECURITY,),
            symbol_by_security={},
            expected_sessions=sessions,
            as_of=end,
            knowledge_cutoff=datetime.combine(end, CUTOFF_TIME, tzinfo=IST),
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )



def test_pit_pipeline_exposes_source_reported_20_session_turnover_to_families():
    captured = {}
    family = VolatilityTimingFamily()
    family.scan = lambda market_data, _fundamentals, _as_of: (
        captured.update(market_data) or []
    )
    _, rows = _price_history()
    result = _scan(rows, family=family)

    assert result.signals == ()
    assert captured["average_daily_turnover_20"]["TEST"] == Decimal("6000000")


def test_source_reported_turnover_is_part_of_the_pit_discovery_input_hash():
    from dataclasses import replace

    _, rows = _price_history()
    original = _scan(rows)
    changed_turnover = [
        replace(row, turnover=Decimal("7000000"))
        for row in rows
    ]
    changed = _scan(changed_turnover)

    assert changed.report.input_sha256 != original.report.input_sha256



def _sector_classification(*, public_available_at=None, system_ingested_at=None, sector="Industrials", source_hash=None):
    end = date(2025, 1, 1) + timedelta(days=129)
    effective_at = datetime.combine(end, time(15, 30), tzinfo=IST)
    return PITSectorClassification(
        sector=sector,
        effective_at=effective_at,
        public_available_at=public_available_at or effective_at + timedelta(minutes=20),
        system_ingested_at=system_ingested_at or effective_at + timedelta(days=365),
        source_id="fixture:pit-sector",
        source_hash=source_hash or "c" * 64,
        revision_id="d" * 32,
        availability_uncertain=False,
    )


def test_rotation_family_receives_effective_dated_pit_sector_map():
    captured = {}
    family = RotationFamily()
    family.scan = lambda market_data, _fundamentals, _as_of: (
        captured.update(market_data) or []
    )
    _, rows = _price_history()
    classification = _sector_classification()
    result = _scan(
        rows,
        family=family,
        sector_classifications={SECURITY: classification},
    )

    assert result.signals == ()
    assert captured["sector_map"] == {"TEST": "Industrials"}


def test_rotation_family_refuses_missing_sector_evidence():
    family = RotationFamily()
    _, rows = _price_history()

    with pytest.raises(PITDiscoveryScanRejected, match="requires source-attributed"):
        _scan(rows, family=family)


def test_sector_classification_must_be_public_by_historical_knowledge_cutoff():
    family = RotationFamily()
    _, rows = _price_history()
    end = date(2025, 1, 1) + timedelta(days=129)
    cutoff = datetime.combine(end, CUTOFF_TIME, tzinfo=IST)
    classification = _sector_classification(
        public_available_at=cutoff + timedelta(seconds=1)
    )

    with pytest.raises(PITDiscoveryScanRejected, match="was not public"):
        _scan(
            rows,
            family=family,
            sector_classifications={SECURITY: classification},
        )


def test_sector_classification_provenance_changes_pit_discovery_hash():
    _, rows = _price_history()
    family_a = RotationFamily()
    family_a.scan = lambda _market_data, _fundamentals, _as_of: []
    family_b = RotationFamily()
    family_b.scan = lambda _market_data, _fundamentals, _as_of: []
    first = _scan(
        rows,
        family=family_a,
        sector_classifications={SECURITY: _sector_classification(source_hash="c" * 64)},
    )
    second = _scan(
        rows,
        family=family_b,
        sector_classifications={SECURITY: _sector_classification(source_hash="e" * 64)},
    )

    assert first.report.input_sha256 != second.report.input_sha256



def test_strategy_routing_payload_round_trips_through_backtest_parser():
    _, rows = _price_history()
    result = _scan(rows)

    # The handoff is a real JSON contract, not merely a Python-object contract.
    payload = json.loads(json.dumps(result.strategy_routing_payload(), allow_nan=False))
    parsed = _parse_strategy_routing(
        payload,
        "synthetic-pit-discovery",
    )

    assert parsed["aggregate_market_state"] == result.aggregate_market_state
    assert parsed["discovery_signals"] == result.signals
    assert parsed["aggregate_market_state_knowledge_cutoff"] == result.report.knowledge_cutoff
    assert parsed["aggregate_market_state_source_ref"] == result.source_ref
    assert parsed["discovery_source_ref"] == result.source_ref
    assert parsed["aggregate_market_state_source_sha256"] == result.report.input_sha256



def test_discovery_hash_binds_calendar_provenance():
    _, rows = _price_history()
    family = VolatilityTimingFamily()
    calendar_a = {
        "source_id": "fixture:calendar",
        "source_sha256": "a" * 64,
        "grade": "verified_official",
        "exchange": "NSE",
    }
    calendar_b = {**calendar_a, "source_sha256": "b" * 64}

    first = _scan(rows, family=family, calendar_provenance=calendar_a)
    second = _scan(rows, family=family, calendar_provenance=calendar_b)

    assert first.report.input_sha256 != second.report.input_sha256


def test_discovery_hash_binds_exact_pit_security_master_revision():
    _, rows = _price_history()
    family_a = VolatilityTimingFamily()
    family_a.scan = lambda _market_data, _fundamentals, _as_of: []
    family_b = VolatilityTimingFamily()
    family_b.scan = lambda _market_data, _fundamentals, _as_of: []
    evidence_a = {
        SECURITY: {
            "security_revision_id": "revision-a",
            "security_source_id": "fixture:security",
            "exchange": "NSE",
            "symbol": "TEST",
            "series": "EQ",
        }
    }
    evidence_b = {
        SECURITY: {
            "security_revision_id": "revision-b",
            "security_source_id": "fixture:security",
            "exchange": "NSE",
            "symbol": "TEST",
            "series": "EQ",
        }
    }
    first = _scan(rows, family=family_a, universe_evidence=evidence_a)
    second = _scan(rows, family=family_b, universe_evidence=evidence_b)

    assert first.report.input_sha256 != second.report.input_sha256


def test_discovery_rejects_missing_eligible_security_master_revision_evidence():
    _, rows = _price_history()
    with pytest.raises(PITDiscoveryScanRejected, match="missing eligible security-master revisions"):
        _scan(
            rows,
            family=VolatilityTimingFamily(),
            universe_evidence={},
        )


def test_calendar_provenance_requires_source_sha256():
    _, rows = _price_history()
    with pytest.raises(ValueError, match="calendar_provenance.source_sha256"):
        _scan(
            rows,
            calendar_provenance={
                "source_id": "fixture:calendar",
                "source_sha256": "not-a-digest",
                "grade": "verified_official",
                "exchange": "NSE",
            },
        )
