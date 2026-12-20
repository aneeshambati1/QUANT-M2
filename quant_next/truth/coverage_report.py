"""PIT store coverage and source-grade reporting."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum
from typing import Mapping, Optional, Tuple


class CoverageGrade(str, Enum):
    VERIFIED_EXCHANGE = "verified_exchange"
    RECONSTRUCTED = "reconstructed"
    CONSERVATIVE_LAG = "conservative_lag"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class TableCoverage:
    table_name: str
    record_count: int
    date_column: Optional[str]
    first_date: Optional[date | datetime]
    last_date: Optional[date | datetime]
    grade: CoverageGrade
    note: str


@dataclass(frozen=True)
class CoverageReport:
    generated_at: datetime
    tables: Tuple[TableCoverage, ...]

    def as_dict(self) -> dict:
        return {
            "generated_at": self.generated_at.isoformat(),
            "tables": [
                {
                    "table_name": row.table_name,
                    "record_count": row.record_count,
                    "date_column": row.date_column,
                    "first_date": row.first_date.isoformat() if row.first_date else None,
                    "last_date": row.last_date.isoformat() if row.last_date else None,
                    "grade": row.grade.value,
                    "note": row.note,
                }
                for row in self.tables
            ],
        }


# Table/column names are static constants: caller data never becomes SQL text.
_TABLES = (
    ("pit_revisions", "effective_from", "Point-in-time revision valid-time coverage."),
    ("tax_policy_revisions", "effective_from", "Immutable effective-dated tax policy revisions; source grade is explicit."),
    ("fact_source_files", "requested_date", "Requested file dates; not a guarantee of exchange coverage."),
    ("fact_ingestion_runs", "started_at", "Operational ingestion-run timestamps."),
    ("fact_schema_versions", "applied_at", "Database schema migration timestamps."),
    ("fact_eod_ohlcv_raw", "trade_date", "Raw exchange EOD observations; availability timestamp may be a conservative approximation."),
    ("fact_data_quality_issues", "detected_at", "Recorded data-quality issue timestamps."),
    ("dim_issuer", "recorded_at", "Issuer dimension recording timestamps."),
    ("dim_security_master", "valid_from", "Security-master valid-time coverage."),
    ("security_identifier_history", "effective_from", "Identifier effective-time coverage."),
    ("security_corporate_lineage", "effective_date", "Corporate lineage effective dates."),
    ("fact_corporate_actions", "ex_date", "Corporate-action ex-date coverage, not announcement coverage."),
    ("fact_surveillance_daily", "effective_date", "Surveillance effective-date coverage."),
    ("fact_fundamental_filings", "period_end", "Filing period-end coverage; availability is tracked separately."),
    ("fact_fundamental_values_pit", "period_end", "Fundamental period-end coverage; availability is tracked separately."),
    ("fact_shareholding_pit", "quarter_end", "Shareholding quarter-end coverage."),
    ("fact_index_constituents_pit", "effective_date", "Index constituent effective-date coverage."),
    ("fact_macro_market_daily", "obs_date", "Macro observation-date coverage."),
    ("fact_exchange_documents", "publication_timestamp", "Exchange document publication timestamps."),
)


class PITCoverageReporter:
    """Reports coverage without promoting a table's source grade automatically."""

    def __init__(
        self,
        pit_store,
        grade_overrides: Optional[Mapping[str, CoverageGrade]] = None,
        notes_overrides: Optional[Mapping[str, str]] = None,
    ) -> None:
        if pit_store is None or not hasattr(pit_store, "con"):
            raise TypeError("pit_store must expose a DuckDB connection as .con")
        self.store = pit_store
        self.grade_overrides = {
            name: CoverageGrade(value)
            for name, value in (grade_overrides or {}).items()
        }
        self.notes_overrides = dict(notes_overrides or {})

    def build(self) -> CoverageReport:
        result = []
        for table_name, date_column, default_note in _TABLES:
            # The names above are constants, not user-supplied identifiers.
            count = int(self.store.con.execute(
                f"SELECT COUNT(*) FROM {table_name}"
            ).fetchone()[0])
            first_value, last_value = self.store.con.execute(
                f"SELECT MIN({date_column}), MAX({date_column}) FROM {table_name}"
            ).fetchone()
            grade = self.grade_overrides.get(
                table_name,
                CoverageGrade.CONSERVATIVE_LAG
                if table_name == "fact_eod_ohlcv_raw"
                else CoverageGrade.UNVERIFIED,
            )
            note = self.notes_overrides.get(table_name, default_note)
            if count == 0:
                note = f"{note} No records currently present."
            result.append(TableCoverage(
                table_name=table_name,
                record_count=count,
                date_column=date_column,
                first_date=first_value,
                last_date=last_value,
                grade=grade,
                note=note,
            ))
        return CoverageReport(
            generated_at=datetime.now(timezone.utc),
            tables=tuple(result),
        )
