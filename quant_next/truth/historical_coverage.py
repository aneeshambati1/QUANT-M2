"""Session- and instrument-level historical coverage audit.

This module audits supplied evidence; it does not infer the exchange calendar,
reconstruct missing instruments, or certify that a provider's claimed universe
is complete. It checks raw-file integrity, point-in-time availability,
registered BACKTEST permissions, and row coverage against an explicit
historical instrument-status snapshot for every expected exchange session.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from enum import Enum
from typing import Iterable, Mapping, Optional, Tuple

from quant_next.truth.coverage_report import CoverageGrade
from quant_next.truth.source_registry import SourceRegistry, SourceUse
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_store import PersistentPITStore


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UTC = timezone.utc


class HistoricalCoverageError(ValueError):
    """Raised when an audit request or its provenance contract is malformed."""


class InstrumentSessionStatus(str, Enum):
    TRADING_REQUIRED = "trading_required"
    SUSPENDED = "suspended"
    DELISTED = "delisted"
    NOT_YET_LISTED = "not_yet_listed"
    OFFICIAL_NO_TRADE = "official_no_trade"
    UNKNOWN = "unknown"


class HistoricalCoverageStatus(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNVERIFIABLE = "unverifiable"


@dataclass(frozen=True)
class HistoricalSourceEvidence:
    """One source file required by the coverage audit, already raw-archived."""

    source_id: str
    file_sha256: str
    public_available_at: datetime
    system_ingested_at: datetime
    grade: CoverageGrade

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ValueError("source_id must be non-empty")
        if not isinstance(self.file_sha256, str) or not _SHA256.fullmatch(self.file_sha256):
            raise ValueError("file_sha256 must be a lowercase SHA-256 digest")
        for name, value in (
            ("public_available_at", self.public_available_at),
            ("system_ingested_at", self.system_ingested_at),
        ):
            if (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise ValueError(f"{name} must be timezone-aware")
        try:
            grade = CoverageGrade(self.grade)
        except (TypeError, ValueError) as exc:
            raise ValueError("source grade is invalid") from exc
        object.__setattr__(self, "grade", grade)


@dataclass(frozen=True)
class InstrumentSessionEvidence:
    """Source-backed status for one instrument on one expected exchange session.

    TRADING_REQUIRED rows must provide a series (normally EQ/BE). Exclusion
    statuses are explicit evidence, not a way to hide a missing price row.
    """

    session_date: date
    instrument_id: str
    status: InstrumentSessionStatus
    series: Optional[str] = None

    def __post_init__(self) -> None:
        if type(self.session_date) is not date:
            raise TypeError("session_date must be datetime.date")
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise ValueError("instrument_id must be non-empty")
        try:
            status = InstrumentSessionStatus(self.status)
        except (TypeError, ValueError) as exc:
            raise ValueError("instrument session status is invalid") from exc
        object.__setattr__(self, "status", status)
        if self.series is not None:
            if not isinstance(self.series, str) or not self.series.strip():
                raise ValueError("series must be a non-empty string or None")
            object.__setattr__(self, "series", self.series.strip().upper())
        if status is InstrumentSessionStatus.TRADING_REQUIRED and self.series is None:
            raise ValueError("TRADING_REQUIRED evidence must specify its exchange series")


@dataclass(frozen=True)
class HistoricalCoverageReport:
    exchange: str
    scope: str
    start_date: date
    end_date: date
    knowledge_cutoff: datetime
    status: HistoricalCoverageStatus
    grade: CoverageGrade
    expected_sessions: int
    sessions_with_universe_snapshot: int
    expected_observations: int
    observed_expected_observations: int
    missing_observations: int
    unexpected_observations: int
    ambiguous_latest_revisions: int
    unresolved_identity_rows: int
    unknown_availability_rows: int
    future_or_post_cutoff_rows: int
    unauthorized_eod_sources: int
    corrupt_or_missing_raw_files: int
    missing_universe_sessions: int
    sessions_with_no_expected_rows: int
    delisted_instrument_count: int
    suspended_instrument_sessions: int
    not_yet_listed_instrument_sessions: int
    official_no_trade_instrument_sessions: int
    duplicate_universe_status_records: int
    unique_historical_instruments: int
    calendar_source_sha256: str
    universe_source_sha256: str
    eod_source_ids: Tuple[str, ...]
    eod_source_grades: Tuple[Tuple[str, str], ...]
    ungraded_eod_sources: int
    delisted_history_attested_complete: bool
    survivorship_free_claim: bool = False
    limitations: Tuple[str, ...] = (
        "Coverage is measured only against the supplied session calendar and "
        "historical-universe file.",
        "A source/operator completeness attestation is not independent proof "
        "that all listed, suspended or delisted instruments have been captured.",
        "This report does not certify corporate-action, benchmark, fundamental, "
        "surveillance or tax-policy completeness.",
        "Coverage evidence is an audit artifact, not a forecast or trading signal.",
    )

    @property
    def coverage_ratio(self) -> Optional[float]:
        if self.expected_observations == 0:
            return None
        return self.observed_expected_observations / self.expected_observations

    @property
    def content_sha256(self) -> str:
        payload = self.as_dict(include_generated_hash=False)
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def require_backtest_eligible(self) -> None:
        if self.status is not HistoricalCoverageStatus.COMPLETE:
            raise HistoricalCoverageError(
                f"historical coverage status is {self.status.value}, not complete"
            )
        if self.grade is not CoverageGrade.VERIFIED_EXCHANGE:
            raise HistoricalCoverageError(
                f"historical coverage grade is {self.grade.value}, not verified_exchange"
            )
        if not self.delisted_history_attested_complete:
            raise HistoricalCoverageError(
                "delisted-history completeness has not been attested by the registered source"
            )

    def as_dict(self, include_generated_hash: bool = True) -> dict:
        result = {
            "exchange": self.exchange,
            "scope": self.scope,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "knowledge_cutoff": self.knowledge_cutoff.isoformat(),
            "status": self.status.value,
            "grade": self.grade.value,
            "expected_sessions": self.expected_sessions,
            "sessions_with_universe_snapshot": self.sessions_with_universe_snapshot,
            "expected_observations": self.expected_observations,
            "observed_expected_observations": self.observed_expected_observations,
            "coverage_ratio": self.coverage_ratio,
            "missing_observations": self.missing_observations,
            "unexpected_observations": self.unexpected_observations,
            "ambiguous_latest_revisions": self.ambiguous_latest_revisions,
            "unresolved_identity_rows": self.unresolved_identity_rows,
            "unknown_availability_rows": self.unknown_availability_rows,
            "future_or_post_cutoff_rows": self.future_or_post_cutoff_rows,
            "unauthorized_eod_sources": self.unauthorized_eod_sources,
            "corrupt_or_missing_raw_files": self.corrupt_or_missing_raw_files,
            "missing_universe_sessions": self.missing_universe_sessions,
            "sessions_with_no_expected_rows": self.sessions_with_no_expected_rows,
            "delisted_instrument_count": self.delisted_instrument_count,
            "suspended_instrument_sessions": self.suspended_instrument_sessions,
            "not_yet_listed_instrument_sessions": self.not_yet_listed_instrument_sessions,
            "official_no_trade_instrument_sessions": self.official_no_trade_instrument_sessions,
            "duplicate_universe_status_records": self.duplicate_universe_status_records,
            "unique_historical_instruments": self.unique_historical_instruments,
            "calendar_source_sha256": self.calendar_source_sha256,
            "universe_source_sha256": self.universe_source_sha256,
            "eod_source_ids": list(self.eod_source_ids),
            "eod_source_grades": [
                {"source_id": source_id, "grade": grade}
                for source_id, grade in self.eod_source_grades
            ],
            "ungraded_eod_sources": self.ungraded_eod_sources,
            "delisted_history_attested_complete": self.delisted_history_attested_complete,
            "survivorship_free_claim": False,
            "limitations": list(self.limitations),
        }
        if include_generated_hash:
            result["content_sha256"] = self.content_sha256
        return result


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(_UTC)


def _store_timestamp(value: Optional[datetime]) -> Optional[datetime]:
    """DuckDB stores the PIT store's UTC-normalized timestamp without tzinfo."""
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=_UTC)
    return value.astimezone(_UTC)


class HistoricalCoverageAuditor:
    """Audit PIT EOD rows against explicit session and historical-universe files."""

    def __init__(self, pit_store: PersistentPITStore, source_registry: SourceRegistry):
        if not isinstance(pit_store, PersistentPITStore):
            raise TypeError("pit_store must be a PersistentPITStore")
        if not isinstance(source_registry, SourceRegistry):
            raise TypeError("source_registry must be a SourceRegistry")
        if getattr(source_registry, "_store", None) is not pit_store:
            raise ValueError("source_registry and pit_store must share the same PIT store")
        self.store = pit_store
        self.source_registry = source_registry

    def _read_verified_raw_file(self, source: HistoricalSourceEvidence) -> Optional[bytes]:
        row = self.store.con.execute(
            "SELECT source_id, byte_length, ingested_at "
            "FROM fact_source_files WHERE file_hash=? AND source_id=?",
            [source.file_sha256, source.source_id],
        ).fetchone()
        if row is None or row[0] != source.source_id:
            return None
        archived_at = _store_timestamp(row[2])
        if archived_at is None or _utc(source.system_ingested_at) < archived_at:
            return None
        try:
            raw = self.store.read_raw_file(source.file_sha256)
        except (KeyError, OSError, ValueError):
            return None
        if len(raw) != int(row[1]) or hashlib.sha256(raw).hexdigest() != source.file_sha256:
            return None
        return raw

    @staticmethod
    def _parse_calendar(raw: bytes) -> tuple[date, ...]:
        try:
            handle = io.StringIO(raw.decode("utf-8-sig"), newline="")
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                raise ValueError("calendar CSV must have a header")
            columns = {name.strip().lower(): name for name in reader.fieldnames}
            column = columns.get("session_date")
            if column is None:
                raise ValueError("calendar CSV must contain session_date")
            sessions = []
            for line, row in enumerate(reader, start=2):
                value = (row.get(column) or "").strip()
                sessions.append(date.fromisoformat(value))
        except (UnicodeDecodeError, csv.Error, ValueError) as exc:
            raise HistoricalCoverageError(f"calendar evidence CSV is malformed: {exc}") from exc
        if not sessions:
            raise HistoricalCoverageError("calendar evidence CSV contains no sessions")
        if tuple(sorted(set(sessions))) != tuple(sessions):
            raise HistoricalCoverageError("calendar sessions must be unique and strictly chronological")
        return tuple(sessions)

    @staticmethod
    def _parse_universe(raw: bytes) -> tuple[InstrumentSessionEvidence, ...]:
        try:
            handle = io.StringIO(raw.decode("utf-8-sig"), newline="")
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                raise ValueError("historical universe CSV must have a header")
            columns = {name.strip().lower(): name for name in reader.fieldnames}
            missing = {"session_date", "instrument_id", "status"} - set(columns)
            if missing:
                raise ValueError(
                    "historical universe CSV missing columns: " + ", ".join(sorted(missing))
                )
            results = []
            for line, row in enumerate(reader, start=2):
                day = date.fromisoformat((row.get(columns["session_date"]) or "").strip())
                instrument = (row.get(columns["instrument_id"]) or "").strip()
                status = InstrumentSessionStatus(
                    (row.get(columns["status"]) or "").strip().lower()
                )
                series_column = columns.get("series")
                series = (
                    (row.get(series_column) or "").strip().upper()
                    if series_column else None
                )
                results.append(InstrumentSessionEvidence(
                    session_date=day,
                    instrument_id=instrument,
                    status=status,
                    series=series or None,
                ))
        except (UnicodeDecodeError, csv.Error, TypeError, ValueError) as exc:
            raise HistoricalCoverageError(f"historical universe CSV is malformed: {exc}") from exc
        if not results:
            raise HistoricalCoverageError("historical universe CSV contains no instrument-session records")
        return tuple(results)

    def _authorize(
        self,
        source_id: str,
        data_type: str,
        session_date: date,
        knowledge_cutoff: datetime,
    ) -> bool:
        effective_at = datetime.combine(session_date, time.min, tzinfo=_UTC)
        try:
            self.source_registry.require(
                source_id,
                data_type,
                SourceUse.BACKTEST,
                knowledge_cutoff=knowledge_cutoff,
                effective_at=effective_at,
                mode=TemporalMode.SYSTEM_REPLAY,
            )
            return True
        except Exception:
            return False

    def audit(
        self,
        *,
        exchange: str,
        start_date: date,
        end_date: date,
        expected_sessions: Optional[Iterable[date]] = None,
        instrument_session_evidence: Optional[Iterable[InstrumentSessionEvidence]] = None,
        calendar_source: HistoricalSourceEvidence,
        universe_source: HistoricalSourceEvidence,
        knowledge_cutoff: datetime,
        scope: str,
        delisted_history_attested_complete: bool = False,
        eod_source_grades: Optional[Mapping[str, CoverageGrade]] = None,
    ) -> HistoricalCoverageReport:
        exchange_key = exchange.strip().upper() if isinstance(exchange, str) else ""
        if exchange_key not in {"NSE", "BSE"}:
            raise ValueError("exchange must be NSE or BSE")
        if type(start_date) is not date or type(end_date) is not date or end_date < start_date:
            raise ValueError("start_date/end_date must be dates with end_date >= start_date")
        cutoff = _utc(knowledge_cutoff)
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("scope must describe the exact historical universe")
        if not isinstance(calendar_source, HistoricalSourceEvidence):
            raise TypeError("calendar_source must be HistoricalSourceEvidence")
        if not isinstance(universe_source, HistoricalSourceEvidence):
            raise TypeError("universe_source must be HistoricalSourceEvidence")
        if not isinstance(delisted_history_attested_complete, bool):
            raise TypeError("delisted_history_attested_complete must be boolean")
        if eod_source_grades is not None and not isinstance(eod_source_grades, Mapping):
            raise TypeError("eod_source_grades must be a mapping of source IDs to CoverageGrade")
        grade_map = {}
        for source_id, grade in (eod_source_grades or {}).items():
            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError("EOD source-grade keys must be non-empty source IDs")
            try:
                grade_map[source_id] = CoverageGrade(grade)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid EOD source grade for {source_id!r}") from exc

        calendar_bytes = self._read_verified_raw_file(calendar_source)
        universe_bytes = self._read_verified_raw_file(universe_source)
        if calendar_bytes is None:
            raise HistoricalCoverageError("calendar source file is missing, corrupt, or ingested after its claimed system time")
        if universe_bytes is None:
            raise HistoricalCoverageError("historical universe source file is missing, corrupt, or ingested after its claimed system time")
        archived_sessions = self._parse_calendar(calendar_bytes)
        archived_universe_rows = self._parse_universe(universe_bytes)

        sessions = archived_sessions if expected_sessions is None else tuple(expected_sessions)
        if not sessions:
            raise HistoricalCoverageError("expected session calendar is empty")
        if sessions != archived_sessions:
            raise HistoricalCoverageError("caller session list differs from the archived calendar CSV")
        if any(type(day) is not date or not start_date <= day <= end_date for day in sessions):
            raise ValueError("expected sessions must be dates inside the requested range")
        if tuple(sorted(set(sessions))) != sessions:
            raise ValueError("expected sessions must be unique and strictly chronological")

        evidence_rows = (
            archived_universe_rows
            if instrument_session_evidence is None
            else tuple(instrument_session_evidence)
        )
        if any(not isinstance(row, InstrumentSessionEvidence) for row in evidence_rows):
            raise TypeError("instrument_session_evidence contains an invalid row")
        if evidence_rows != archived_universe_rows:
            raise HistoricalCoverageError(
                "caller instrument-session rows differ from the archived historical-universe CSV"
            )
        session_set = set(sessions)
        if any(row.session_date not in session_set for row in evidence_rows):
            raise ValueError("universe evidence contains a date outside the expected sessions")

        invalid_source_times = 0
        for source in (calendar_source, universe_source):
            if source.public_available_at > cutoff or source.system_ingested_at > cutoff:
                invalid_source_times += 1
        corrupt_files = 0

        calendar_auth_failures = sum(
            not self._authorize(
                calendar_source.source_id,
                "exchange_calendar",
                day,
                cutoff,
            )
            for day in sessions
        )
        universe_auth_failures = sum(
            not self._authorize(
                universe_source.source_id,
                "historical_universe_status",
                day,
                cutoff,
            )
            for day in sessions
        )

        states_by_key: dict[tuple[date, str, str], InstrumentSessionEvidence] = {}
        duplicate_status_records = 0
        for row in evidence_rows:
            key = (row.session_date, row.instrument_id, row.series or "")
            if key in states_by_key:
                duplicate_status_records += 1
            else:
                states_by_key[key] = row

        snapshots_by_date: dict[date, int] = {}
        for row in states_by_key.values():
            snapshots_by_date[row.session_date] = snapshots_by_date.get(row.session_date, 0) + 1
        missing_universe_sessions = sum(day not in snapshots_by_date for day in sessions)
        sessions_with_snapshot = sum(day in snapshots_by_date for day in sessions)

        expected_keys: set[tuple[date, str, str]] = set()
        statuses: dict[tuple[date, str, str], InstrumentSessionStatus] = {}
        unknown_statuses = 0
        delisted_ids: set[str] = set()
        suspended_count = 0
        not_listed_count = 0
        official_no_trade_count = 0
        for row in states_by_key.values():
            key = (row.session_date, row.instrument_id, row.series or "")
            statuses[key] = row.status
            if row.status is InstrumentSessionStatus.TRADING_REQUIRED:
                expected_keys.add((row.session_date, row.instrument_id, row.series or ""))
            elif row.status is InstrumentSessionStatus.SUSPENDED:
                suspended_count += 1
            elif row.status is InstrumentSessionStatus.DELISTED:
                delisted_ids.add(row.instrument_id)
            elif row.status is InstrumentSessionStatus.NOT_YET_LISTED:
                not_listed_count += 1
            elif row.status is InstrumentSessionStatus.OFFICIAL_NO_TRADE:
                official_no_trade_count += 1
            elif row.status is InstrumentSessionStatus.UNKNOWN:
                unknown_statuses += 1

        raw_rows = self.store.con.execute(
            """
            SELECT instrument_id, trade_date, COALESCE(series, 'EQ'), source_id,
                   source_file_hash, identity_resolved, public_available_at,
                   system_ingested_at
            FROM fact_eod_ohlcv_raw
            WHERE exchange=? AND trade_date>=? AND trade_date<=?
            ORDER BY trade_date, instrument_id, series, public_available_at DESC,
                     system_ingested_at DESC
            """,
            [exchange_key, start_date, end_date],
        ).fetchall()

        unknown_availability = 0
        future_rows = 0
        unresolved_rows = 0
        unauthorized_eod = 0
        ambiguous_revisions = 0
        eod_sources: set[str] = set()
        raw_file_cache: dict[tuple[str, str], bool] = {}
        authorization_cache: dict[tuple[str, date], bool] = {}
        latest_by_key: dict[tuple[date, str, str], tuple[datetime, datetime, str, str]] = {}
        invalid_eod_file_count = 0

        for row in raw_rows:
            instrument_id, trade_day, series, source_id, file_hash, identity_resolved, public_at, ingested_at = row
            public_utc = _store_timestamp(public_at)
            ingested_utc = _store_timestamp(ingested_at)
            if public_utc is None or ingested_utc is None:
                unknown_availability += 1
                continue
            if public_utc > cutoff or ingested_utc > cutoff or trade_day > cutoff.date():
                future_rows += 1
                continue
            if not instrument_id or not identity_resolved:
                unresolved_rows += 1
                continue
            if not source_id or source_id == "unknown" or not file_hash:
                invalid_eod_file_count += 1
                continue

            eod_sources.add(source_id)
            auth_key = (source_id, trade_day)
            if auth_key not in authorization_cache:
                authorization_cache[auth_key] = self._authorize(
                    source_id, "eod_ohlcv", trade_day, cutoff
                )
            if not authorization_cache[auth_key]:
                unauthorized_eod += 1
                continue

            file_key = (source_id, file_hash)
            if file_key not in raw_file_cache:
                archive_row = self.store.con.execute(
                    "SELECT byte_length, ingested_at FROM fact_source_files "
                    "WHERE file_hash=? AND source_id=?",
                    [file_hash, source_id],
                ).fetchone()
                if archive_row is None:
                    raw_file_cache[file_key] = False
                else:
                    archive_ingested_at = _store_timestamp(archive_row[1])
                    if archive_ingested_at is None or ingested_utc < archive_ingested_at:
                        raw_file_cache[file_key] = False
                    else:
                        try:
                            raw_data = self.store.read_raw_file(file_hash)
                            raw_file_cache[file_key] = (
                                len(raw_data) == int(archive_row[0])
                                and hashlib.sha256(raw_data).hexdigest() == file_hash
                            )
                        except (KeyError, OSError, ValueError):
                            raw_file_cache[file_key] = False
            if not raw_file_cache[file_key]:
                invalid_eod_file_count += 1
                continue

            key = (trade_day, str(instrument_id), str(series or "EQ").upper())
            prior = latest_by_key.get(key)
            candidate = (public_utc, ingested_utc, str(file_hash), source_id)
            if prior is None or candidate[:2] > prior[:2]:
                latest_by_key[key] = candidate
            elif candidate[:2] == prior[:2] and candidate[2] != prior[2]:
                ambiguous_revisions += 1

        observed_keys = set(latest_by_key)
        missing_keys = expected_keys - observed_keys
        unexpected_keys = observed_keys - expected_keys
        observed_expected = len(expected_keys & observed_keys)
        expected_by_day: dict[date, int] = {}
        observed_by_day: dict[date, int] = {}
        for day, _instrument, _series in expected_keys:
            expected_by_day[day] = expected_by_day.get(day, 0) + 1
        for day, _instrument, _series in expected_keys & observed_keys:
            observed_by_day[day] = observed_by_day.get(day, 0) + 1
        sessions_with_no_expected_rows = sum(
            expected_by_day.get(day, 0) > 0 and observed_by_day.get(day, 0) == 0
            for day in sessions
        )

        ungraded_eod_sources = len(eod_sources - set(grade_map))
        unverifiable_data_count = (
            unknown_availability
            + future_rows
            + unresolved_rows
            + ambiguous_revisions
            + unknown_statuses
        )
        source_failure_count = (
            invalid_source_times
            + ungraded_eod_sources
            + calendar_auth_failures
            + universe_auth_failures
            + unauthorized_eod
            + corrupt_files
            + invalid_eod_file_count
            + unverifiable_data_count
        )
        data_issue_count = (
            len(missing_keys)
            + len(unexpected_keys)
            + ambiguous_revisions
            + unresolved_rows
            + unknown_availability
            + future_rows
            + duplicate_status_records
            + unknown_statuses
            + missing_universe_sessions
        )
        grade_ranks = {
            CoverageGrade.UNVERIFIED: 0,
            CoverageGrade.CONSERVATIVE_LAG: 1,
            CoverageGrade.RECONSTRUCTED: 2,
            CoverageGrade.VERIFIED_EXCHANGE: 3,
        }
        source_grades = (
            [calendar_source.grade, universe_source.grade]
            + [grade_map.get(source_id, CoverageGrade.UNVERIFIED) for source_id in eod_sources]
        )
        combined_grade = min(source_grades, key=lambda value: grade_ranks[value])
        if source_failure_count or unknown_statuses or invalid_source_times:
            status = HistoricalCoverageStatus.UNVERIFIABLE
            combined_grade = CoverageGrade.UNVERIFIED
        elif data_issue_count:
            status = HistoricalCoverageStatus.PARTIAL
        elif (
            combined_grade is CoverageGrade.VERIFIED_EXCHANGE
            and delisted_history_attested_complete
        ):
            status = HistoricalCoverageStatus.COMPLETE
        else:
            status = HistoricalCoverageStatus.UNVERIFIABLE
            if combined_grade is CoverageGrade.VERIFIED_EXCHANGE:
                combined_grade = CoverageGrade.UNVERIFIED

        return HistoricalCoverageReport(
            exchange=exchange_key,
            scope=scope.strip(),
            start_date=start_date,
            end_date=end_date,
            knowledge_cutoff=cutoff,
            status=status,
            grade=combined_grade,
            expected_sessions=len(sessions),
            sessions_with_universe_snapshot=sessions_with_snapshot,
            expected_observations=len(expected_keys),
            observed_expected_observations=observed_expected,
            missing_observations=len(missing_keys),
            unexpected_observations=len(unexpected_keys),
            ambiguous_latest_revisions=ambiguous_revisions,
            unresolved_identity_rows=unresolved_rows,
            unknown_availability_rows=unknown_availability,
            future_or_post_cutoff_rows=future_rows,
            unauthorized_eod_sources=unauthorized_eod,
            corrupt_or_missing_raw_files=(
                corrupt_files + invalid_eod_file_count
            ),
            missing_universe_sessions=missing_universe_sessions,
            sessions_with_no_expected_rows=sessions_with_no_expected_rows,
            delisted_instrument_count=len(delisted_ids),
            suspended_instrument_sessions=suspended_count,
            not_yet_listed_instrument_sessions=not_listed_count,
            official_no_trade_instrument_sessions=official_no_trade_count,
            duplicate_universe_status_records=duplicate_status_records,
            unique_historical_instruments=len({row.instrument_id for row in states_by_key.values()}),
            calendar_source_sha256=calendar_source.file_sha256,
            universe_source_sha256=universe_source.file_sha256,
            eod_source_ids=tuple(sorted(eod_sources)),
            eod_source_grades=tuple(sorted(
                (source_id, grade_map[source_id].value)
                for source_id in eod_sources if source_id in grade_map
            )),
            ungraded_eod_sources=ungraded_eod_sources,
            delisted_history_attested_complete=delisted_history_attested_complete,
            survivorship_free_claim=False,
            limitations=(
                "Coverage is measured only against the supplied session calendar and historical-universe file.",
                "Source grades are caller/operator attestations; they do not independently authenticate an exchange seal, source licence, or complete historical universe.",
                "The delisted-history-complete flag is an operator attestation, not independent proof that all listed, suspended or delisted instruments have been captured.",
                "This report does not certify corporate-action, benchmark, fundamental, surveillance or tax-policy completeness.",
                "Coverage evidence is an audit artifact, not a forecast or trading signal.",
            ),
        )


__all__ = [
    "HistoricalCoverageAuditor",
    "HistoricalCoverageError",
    "HistoricalCoverageReport",
    "HistoricalCoverageStatus",
    "HistoricalSourceEvidence",
    "InstrumentSessionEvidence",
    "InstrumentSessionStatus",
]
