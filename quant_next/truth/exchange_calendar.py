"""Exchange-session calendar with explicit provenance and conservative defaults.

A weekend-only calendar is intentionally graded as incomplete. Production use
requires an official, versioned holiday file for the exchange and year.
"""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Iterable, Optional


class CalendarGrade(str, Enum):
    WEEKEND_ONLY = "weekend_only"
    OPERATOR_ATTESTED = "operator_attested"
    RECONSTRUCTED = "reconstructed"
    VERIFIED_OFFICIAL = "verified_official"


@dataclass(frozen=True)
class CalendarCoverage:
    exchange: str
    grade: CalendarGrade
    holiday_count: int
    source_ids: tuple[str, ...]
    note: str


class ExchangeCalendar:
    """Trading-session calendar for one exchange.

    Holidays are never inferred. With no injected holiday data, only weekends
    are excluded and :attr:`grade` remains WEEKEND_ONLY.
    """

    def __init__(
        self,
        exchange: str = "NSE",
        holidays: Optional[Iterable[date]] = None,
        source_id: Optional[str] = None,
        grade: CalendarGrade = CalendarGrade.WEEKEND_ONLY,
        note: str = "",
    ) -> None:
        normalized_exchange = exchange.strip().upper()
        if not normalized_exchange:
            raise ValueError("exchange must be non-empty")
        self.exchange = normalized_exchange
        self._holidays: set[date] = set()
        self._sources: dict[str, CalendarGrade] = {}
        self._note = note or "Weekend-only calendar; exchange holidays not verified."
        self._grade = CalendarGrade.WEEKEND_ONLY
        if holidays is not None:
            if not source_id:
                raise ValueError("source_id is required when holidays are supplied")
            self.add_holidays(holidays, source_id=source_id, grade=grade, note=note)

    @property
    def grade(self) -> CalendarGrade:
        return self._grade

    @property
    def coverage(self) -> CalendarCoverage:
        return CalendarCoverage(
            exchange=self.exchange,
            grade=self._grade,
            holiday_count=len(self._holidays),
            source_ids=tuple(sorted(self._sources)),
            note=self._note,
        )

    @property
    def holidays(self) -> frozenset[date]:
        return frozenset(self._holidays)

    def add_holidays(
        self,
        holidays: Iterable[date],
        source_id: str,
        grade: CalendarGrade = CalendarGrade.VERIFIED_OFFICIAL,
        note: str = "",
    ) -> None:
        """Add holidays from a named source; the source grade stays visible."""
        if not source_id or not source_id.strip():
            raise ValueError("source_id must be non-empty")
        if not isinstance(grade, CalendarGrade):
            grade = CalendarGrade(grade)
        values = set(holidays)
        if any(type(d) is not date for d in values):
            raise TypeError("holidays must be datetime.date values, not datetimes")
        self._holidays.update(values)
        self._sources[source_id.strip()] = grade
        ranks = {
            CalendarGrade.WEEKEND_ONLY: 0,
            CalendarGrade.OPERATOR_ATTESTED: 1,
            CalendarGrade.RECONSTRUCTED: 1,
            CalendarGrade.VERIFIED_OFFICIAL: 2,
        }
        best = max(self._sources.values(), key=lambda g: ranks[g])
        self._grade = best
        self._note = note or f"Holiday dates loaded from: {', '.join(sorted(self._sources))}."

    def load_holiday_csv(
        self,
        path: str | Path,
        date_column: str,
        source_id: str,
        grade: CalendarGrade,
        note: str = "",
    ) -> str:
        """Load an operator-selected holiday CSV and retain its content hash.

        The caller must choose the grade explicitly; the loader never assumes
        that a local file is official. The returned source hash can be placed
        in the evidence register and deployment manifest.
        """
        file_path = Path(path)
        raw = file_path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                raise ValueError("holiday CSV must have a header row")
            lookup = {name.strip().lower(): name for name in reader.fieldnames}
            column = lookup.get(date_column.strip().lower())
            if column is None:
                raise ValueError(f"holiday CSV is missing date column {date_column!r}")
            holidays = []
            for row_number, row in enumerate(reader, start=2):
                raw_value = (row.get(column) or "").strip()
                if not raw_value:
                    raise ValueError(f"empty holiday date at CSV row {row_number}")
                try:
                    holidays.append(date.fromisoformat(raw_value))
                except ValueError as exc:
                    raise ValueError(
                        f"invalid ISO holiday date {raw_value!r} at CSV row {row_number}"
                    ) from exc
        self.add_holidays(
            holidays,
            source_id=source_id,
            grade=grade,
            note=note or f"Loaded {len(holidays)} holiday rows; sha256={digest}",
        )
        return digest

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self._holidays

    def trading_days(self, start: date, end: date) -> list[date]:
        """Return exchange sessions in the inclusive [start, end] interval."""
        if end < start:
            raise ValueError("end must be on or after start")
        result: list[date] = []
        day = start
        while day <= end:
            if self.is_trading_day(day):
                result.append(day)
            day += timedelta(days=1)
        return result

    def last_n_trading_days(self, as_of: date, count: int, include_as_of: bool = True) -> list[date]:
        """Return up to count sessions, oldest first, ending at/before as_of."""
        if count < 0:
            raise ValueError("count cannot be negative")
        if count == 0:
            return []
        day = as_of if include_as_of else as_of - timedelta(days=1)
        result: list[date] = []
        while len(result) < count:
            if self.is_trading_day(day):
                result.append(day)
            day -= timedelta(days=1)
        result.reverse()
        return result

    def shift_trading_days(self, anchor: date, sessions: int) -> date:
        """Move by signed exchange sessions, rolling a closed anchor in direction.

        With sessions=0, a closed anchor rolls backward to its previous session.
        """
        if sessions == 0:
            day = anchor
            while not self.is_trading_day(day):
                day -= timedelta(days=1)
            return day
        direction = 1 if sessions > 0 else -1
        remaining = abs(sessions)
        day = anchor
        while remaining:
            day += timedelta(days=direction)
            if self.is_trading_day(day):
                remaining -= 1
        return day

    def session_distance(self, start: date, end: date) -> int:
        """Number of session steps from start to end; handles reversed dates."""
        if start == end:
            return 0
        if end > start:
            return len(self.trading_days(start + timedelta(days=1), end))
        return -len(self.trading_days(end, start - timedelta(days=1)))
