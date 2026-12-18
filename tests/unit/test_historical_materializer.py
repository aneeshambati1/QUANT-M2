"""Tests for canonical raw-EOD to PIT feature materialization."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from quant_next.truth.canonical_pipeline import PITRawEODRecord
from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar
from quant_next.truth.feature_engineering import PITFeatureEngineeringConfig
from quant_next.truth.historical_materializer import (
    CanonicalHistoricalFeatureMaterializer,
    HistoricalMaterializationError,
)
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.source_registry import SourceUse


IST = ZoneInfo("Asia/Kolkata")


class FakeTimeline:
    def get_historical_adjusting_actions(self, *args, **kwargs):
        return ()

    def historical_price_factor(self, *args, **kwargs):
        return Decimal("1")


class FakePipeline:
    def __init__(self, rows):
        self.rows = rows
        self.store = object()

    def raw_eod_history(self, instrument_id, start, end, cutoff, **kwargs):
        return [row for row in self.rows if start <= row.trade_date <= end]

    def load_corporate_action_timeline(self, instrument_id, **kwargs):
        return FakeTimeline()


def _row(instrument, day, value, *, resolved=True, uncertain=False):
    return PITRawEODRecord(
        instrument_id=instrument,
        exchange="NSE",
        symbol="TEST",
        trade_date=day,
        series="EQ",
        isin="INE000A01000",
        issuer_id="ISSUER-1",
        open=Decimal(value),
        high=Decimal(value),
        low=Decimal(value),
        close=Decimal(value),
        last_price=Decimal(value),
        prev_close=None,
        volume=1000,
        turnover=Decimal(value) * 1000,
        num_trades=100,
        delivery_qty=None,
        delivery_pct=None,
        source_file_hash="a" * 64,
        source_id="fixture:eod",
        public_available_at=datetime.combine(day, time(19), IST),
        system_ingested_at=datetime(2026, 12, 18, 0, tzinfo=timezone.utc),
        parser_version="fixture",
        identity_resolved=resolved,
        availability_uncertain=uncertain,
        availability_evidence_hash="b" * 64,
    )


def test_materializer_creates_point_in_time_adjusted_bars_and_features():
    instrument = uuid4()
    calendar = ExchangeCalendar("NSE")
    sessions = calendar.trading_days(date(2024, 1, 1), date(2025, 2, 1))[-253:]
    calendar.add_sessions(
        sessions,
        source_id="fixture:official-calendar",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
    )
    rows = [_row(instrument, day, str(100 + index)) for index, day in enumerate(sessions)]
    pipeline = FakePipeline(rows)
    materializer = CanonicalHistoricalFeatureMaterializer(
        pipeline, calendar, feature_config=PITFeatureEngineeringConfig(),
    )
    as_of = sessions[-1]
    cutoff = datetime.combine(as_of, time(20), IST)
    result = materializer.materialize_session(
        instrument, sessions[0], as_of, cutoff,
        permission_cutoff=datetime(2026, 12, 18, 1, tzinfo=timezone.utc),
        use=SourceUse.BACKTEST,
        mode=TemporalMode.HISTORICAL_PUBLIC,
        persist=False,
    )
    assert result.raw_bar_count == 253
    assert len(result.adjusted_bars) == 253
    assert {item.feature_name for item in result.feature_snapshots} == {
        "momentum_12_1",
        "momentum_6_2",
        "momentum_12_7",
        "short_term_reversal_1m",
        "realized_volatility_63",
        "realized_volatility_252",
        "average_daily_turnover_20",
        "price_vs_sma_50",
    }
    assert all(item.adjustment_basis_id == result.adjustment_basis_id for item in result.adjusted_bars)
    assert result.adjusted_bars[-1].turnover == rows[-1].turnover
    assert result.mode is TemporalMode.HISTORICAL_PUBLIC


def test_materializer_rejects_unresolved_identity_and_bad_source_hash():
    instrument = uuid4()
    day = date(2025, 1, 2)
    row = _row(instrument, day, "100", resolved=False)
    calendar = ExchangeCalendar("NSE")
    calendar.add_sessions(
        [day], source_id="fixture:official-calendar",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
    )
    materializer = CanonicalHistoricalFeatureMaterializer(FakePipeline([row]), calendar)
    cutoff = datetime(2025, 1, 2, 20, tzinfo=IST)
    with pytest.raises(HistoricalMaterializationError, match="unresolved instrument identity"):
        materializer.build_adjusted_bars(
            instrument, day, day, cutoff,
            permission_cutoff=datetime(2026, 12, 18, 1, tzinfo=timezone.utc),
            use=SourceUse.BACKTEST, mode=TemporalMode.HISTORICAL_PUBLIC,
        )

    row = _row(instrument, day, "100")
    object.__setattr__(row, "source_file_hash", "not-a-hash")
    calendar = ExchangeCalendar("NSE")
    calendar.add_sessions(
        [day], source_id="fixture:official-calendar",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
    )
    materializer = CanonicalHistoricalFeatureMaterializer(FakePipeline([row]), calendar)
    with pytest.raises(HistoricalMaterializationError, match="invalid EOD source hash"):
        materializer.build_adjusted_bars(
            instrument, day, day, cutoff,
            permission_cutoff=datetime(2026, 12, 18, 1, tzinfo=timezone.utc),
            use=SourceUse.BACKTEST, mode=TemporalMode.HISTORICAL_PUBLIC,
        )


def test_adjustment_basis_is_stable_when_known_action_set_is_unchanged():
    first = CanonicalHistoricalFeatureMaterializer._adjustment_basis_id(
        (), TemporalMode.HISTORICAL_PUBLIC,
    )
    later = CanonicalHistoricalFeatureMaterializer._adjustment_basis_id(
        (), TemporalMode.HISTORICAL_PUBLIC,
    )
    system = CanonicalHistoricalFeatureMaterializer._adjustment_basis_id(
        (), TemporalMode.SYSTEM_REPLAY,
    )
    assert first == later
    assert first != system
