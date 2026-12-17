"""Tests for the provenance-graded exchange session calendar."""
from datetime import date

import pytest

from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar


def test_default_calendar_is_explicitly_weekend_only():
    cal = ExchangeCalendar("NSE")
    assert cal.grade is CalendarGrade.WEEKEND_ONLY
    assert cal.is_trading_day(date(2024, 1, 26))  # not known without a source file
    assert not cal.is_trading_day(date(2024, 1, 27))  # Saturday


def test_injected_holiday_file_changes_sessions_and_grade():
    cal = ExchangeCalendar("NSE")
    cal.add_holidays(
        [date(2024, 1, 26), date(2024, 3, 25)],
        source_id="NSE-2024-holiday-file-sha256:abc123",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
        note="Fixture only; production source hash must be the actual file hash.",
    )
    assert cal.grade is CalendarGrade.VERIFIED_OFFICIAL
    assert not cal.is_trading_day(date(2024, 1, 26))
    assert cal.coverage.holiday_count == 2
    assert cal.coverage.source_ids == ("NSE-2024-holiday-file-sha256:abc123",)


def test_trading_day_windows_exclude_weekends_and_injected_holidays():
    cal = ExchangeCalendar(
        "NSE",
        holidays=[date(2024, 1, 26)],
        source_id="fixture",
        grade=CalendarGrade.RECONSTRUCTED,
    )
    assert cal.last_n_trading_days(date(2024, 1, 29), 3) == [
        date(2024, 1, 24),
        date(2024, 1, 25),
        date(2024, 1, 29),
    ]


def test_shift_and_session_distance():
    cal = ExchangeCalendar("NSE", holidays=[date(2024, 1, 26)], source_id="fixture")
    assert cal.shift_trading_days(date(2024, 1, 25), 1) == date(2024, 1, 29)
    assert cal.shift_trading_days(date(2024, 1, 29), -1) == date(2024, 1, 25)
    assert cal.session_distance(date(2024, 1, 25), date(2024, 1, 29)) == 1
    assert cal.shift_trading_days(date(2024, 1, 27), 0) == date(2024, 1, 25)


def test_invalid_calendar_requests_fail_clearly():
    cal = ExchangeCalendar("NSE")
    with pytest.raises(ValueError):
        cal.trading_days(date(2024, 2, 2), date(2024, 2, 1))
    with pytest.raises(ValueError):
        cal.last_n_trading_days(date(2024, 1, 1), -1)
    with pytest.raises(ValueError):
        cal.add_holidays([date(2024, 1, 1)], source_id="")



def test_explicit_session_calendar_preserves_special_sessions_and_hashes_file(tmp_path):
    sessions_file = tmp_path / "sessions.csv"
    sessions_file.write_text(
        "session_date\n2025-01-03\n2025-01-04\n2025-01-06\n",
        encoding="utf-8",
    )
    cal = ExchangeCalendar("NSE")
    digest = cal.load_session_csv(
        sessions_file,
        source_id="fixture:official-session-file",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
    )
    assert len(digest) == 64
    assert cal.has_explicit_sessions
    assert cal.coverage.explicit_session_count == 3
    assert cal.trading_days(date(2025, 1, 1), date(2025, 1, 7)) == [
        date(2025, 1, 3), date(2025, 1, 4), date(2025, 1, 6),
    ]
    assert cal.is_trading_day(date(2025, 1, 4))
    assert not cal.is_trading_day(date(2025, 1, 7))
    assert cal.last_n_trading_days(date(2025, 1, 6), 2) == [
        date(2025, 1, 4), date(2025, 1, 6),
    ]
    assert cal.shift_trading_days(date(2025, 1, 3), 1) == date(2025, 1, 4)
    assert cal.shift_trading_days(date(2025, 1, 4), -1) == date(2025, 1, 3)


def test_explicit_session_calendar_rejects_ambiguous_or_mixed_inputs(tmp_path):
    unsorted = tmp_path / "unsorted.csv"
    unsorted.write_text("session_date\n2025-01-06\n2025-01-03\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unique and strictly increasing"):
        ExchangeCalendar("NSE").load_session_csv(
            unsorted, source_id="fixture", grade=CalendarGrade.VERIFIED_OFFICIAL,
        )

    duplicate = tmp_path / "duplicate.csv"
    duplicate.write_text("session_date\n2025-01-03\n2025-01-03\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unique and strictly increasing"):
        ExchangeCalendar("NSE").load_session_csv(
            duplicate, source_id="fixture", grade=CalendarGrade.VERIFIED_OFFICIAL,
        )

    cal = ExchangeCalendar("NSE")
    cal.add_sessions(
        [date(2025, 1, 3), date(2025, 1, 4)],
        source_id="fixture:sessions",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
    )
    with pytest.raises(ValueError, match="cannot mix"):
        cal.add_holidays([date(2025, 1, 6)], source_id="fixture:holidays")
    with pytest.raises(ValueError, match="exceeds"):
        cal.shift_trading_days(date(2025, 1, 4), 1)



def test_explicit_session_calendar_rejects_preexisting_holiday_calendar():
    cal = ExchangeCalendar(
        "NSE",
        holidays=[date(2025, 1, 6)],
        source_id="fixture:holiday-only",
        grade=CalendarGrade.RECONSTRUCTED,
    )
    with pytest.raises(ValueError, match="cannot mix"):
        cal.add_sessions(
            [date(2025, 1, 3), date(2025, 1, 4)],
            source_id="fixture:explicit-sessions",
            grade=CalendarGrade.VERIFIED_OFFICIAL,
        )



def test_explicit_session_csv_rejects_duplicate_normalized_headers(tmp_path):
    path = tmp_path / "duplicate-header.csv"
    path.write_text(
        "session_date, Session_Date \n2025-01-03,2025-01-04\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="header names must be unique"):
        ExchangeCalendar("NSE").load_session_csv(
            path, source_id="fixture:ambiguous-header",
            grade=CalendarGrade.VERIFIED_OFFICIAL,
        )


def test_explicit_session_csv_rejects_empty_header_names(tmp_path):
    path = tmp_path / "empty-header.csv"
    path.write_text("session_date, \n2025-01-03,ignored\n", encoding="utf-8")
    with pytest.raises(ValueError, match="header names must be non-empty"):
        ExchangeCalendar("NSE").load_session_csv(
            path, source_id="fixture:empty-header",
            grade=CalendarGrade.VERIFIED_OFFICIAL,
        )
