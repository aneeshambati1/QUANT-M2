"""Canonical point-in-time historical market-data query path.

The legacy HistoricalIngestionPipeline remains for compatibility. This module
provides a separate pipeline over the canonical DuckDB PIT store and security
master. It returns raw prices only; corporate-action adjusted prices are not
exposed until the exchange ratio convention has been verified against real
samples and the CA-v2 feeder is connected.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional, Sequence
from uuid import UUID

from quant_next.truth.pit_model import to_utc
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.universe_instrument import (
    PITInstrumentUniverseBuilder,
    PITUniverseSnapshot,
)


@dataclass(frozen=True)
class PITRawEODRecord:
    instrument_id: UUID
    exchange: str
    symbol: Optional[str]
    trade_date: date
    series: Optional[str]
    isin: Optional[str]
    issuer_id: Optional[str]
    open: Optional[Decimal]
    high: Optional[Decimal]
    low: Optional[Decimal]
    close: Optional[Decimal]
    last_price: Optional[Decimal]
    prev_close: Optional[Decimal]
    volume: Optional[int]
    turnover: Optional[Decimal]
    num_trades: Optional[int]
    source_file_hash: str
    public_available_at: datetime
    system_ingested_at: datetime
    parser_version: Optional[str]
    identity_resolved: bool


class CanonicalHistoricalPipeline:
    """Availability-aware raw EOD history and PIT universe service."""

    def __init__(
        self,
        store: PersistentPITStore,
        ingestion_engine: NSEIngestionEngine,
        security_master: PITSecurityMaster,
        universe_builder: PITInstrumentUniverseBuilder,
    ) -> None:
        if ingestion_engine.pit_store is not store:
            raise ValueError("NSE ingestion engine must write to the same PIT store")
        if security_master.store is not store:
            raise ValueError("PIT security master must use the same PIT store")
        if universe_builder.security_master is not security_master:
            raise ValueError("universe builder must use the supplied PIT security master")
        self.store = store
        self.ingestion_engine = ingestion_engine
        self.security_master = security_master
        self.universe_builder = universe_builder

    def ingest_nse_directory(
        self,
        directory,
        start_date: date,
        end_date: date,
        source_id: str = "nse_bhavcopy",
    ):
        """Ingest local NSE files via immutable raw archive and PIT persistence."""
        return self.ingestion_engine.ingest_directory(
            directory, start_date, end_date, source_id=source_id
        )

    def build_universe(
        self,
        exchange: str,
        as_of: date,
        knowledge_cutoff: datetime,
        allowed_series: frozenset[str],
        minimum_listing_sessions: int = 1,
    ) -> PITUniverseSnapshot:
        return self.universe_builder.build(
            exchange=exchange,
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            allowed_series=allowed_series,
            minimum_listing_sessions=minimum_listing_sessions,
        )

    @staticmethod
    def _instrument_key(instrument_id: UUID | str) -> str:
        try:
            return UUID(str(instrument_id)).hex
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("instrument_id must be a canonical UUID or UUID string") from exc

    def raw_eod_history(
        self,
        instrument_id: UUID | str,
        start_date: date,
        end_date: date,
        knowledge_cutoff: datetime,
        series: Optional[Sequence[str]] = None,
    ) -> list[PITRawEODRecord]:
        """Select latest public+ingested EOD revision per session and series.

        Future information is excluded independently by both
        public_available_at and system_ingested_at. Corrections become visible
        only once both clocks pass the requested cutoff.
        """
        if end_date < start_date:
            raise ValueError("end_date must be on or after start_date")
        if knowledge_cutoff.tzinfo is None or knowledge_cutoff.utcoffset() is None:
            raise ValueError("knowledge_cutoff must be timezone-aware")
        key = self._instrument_key(instrument_id)
        cutoff = to_utc(knowledge_cutoff).replace(tzinfo=None)
        params: list[object] = [key, start_date, end_date, cutoff, cutoff]
        series_clause = ""
        if series is not None:
            allowed = tuple(sorted({item.strip().upper() for item in series if item.strip()}))
            if not allowed:
                return []
            placeholders = ",".join("?" for _ in allowed)
            series_clause = f" AND UPPER(COALESCE(series, '')) IN ({placeholders})"
            params.extend(allowed)

        rows = self.store.con.execute(
            f"""
            WITH eligible AS (
                SELECT instrument_id, exchange, symbol, trade_date, series, isin, issuer_id,
                       open, high, low, close, last_price, prev_close, volume, turnover,
                       num_trades, source_file_hash, public_available_at,
                       system_ingested_at, parser_version, identity_resolved,
                       ROW_NUMBER() OVER (
                           PARTITION BY trade_date, COALESCE(series, '')
                           ORDER BY system_ingested_at DESC,
                                    public_available_at DESC,
                                    source_file_hash DESC,
                                    row_fingerprint DESC
                       ) AS revision_rank
                FROM fact_eod_ohlcv_raw
                WHERE instrument_id=?
                  AND trade_date BETWEEN ? AND ?
                  AND trade_date <= CAST(? AS DATE)
                  AND public_available_at IS NOT NULL
                  AND public_available_at <= ?
                  AND system_ingested_at <= ?
                  {series_clause}
            )
            SELECT instrument_id, exchange, symbol, trade_date, series, isin, issuer_id,
                   open, high, low, close, last_price, prev_close, volume, turnover,
                   num_trades, source_file_hash, public_available_at,
                   system_ingested_at, parser_version, identity_resolved
            FROM eligible
            WHERE revision_rank=1
            ORDER BY trade_date, series
            """,
            # The first cutoff parameter is also used to prevent post-cutoff trade dates.
            [key, start_date, end_date, knowledge_cutoff.date(), cutoff, cutoff, *params[5:]],
        ).fetchall()

        result: list[PITRawEODRecord] = []
        for row in rows:
            result.append(PITRawEODRecord(
                instrument_id=UUID(str(row[0])),
                exchange=row[1],
                symbol=row[2],
                trade_date=row[3],
                series=row[4],
                isin=row[5],
                issuer_id=row[6],
                open=Decimal(row[7]) if row[7] is not None else None,
                high=Decimal(row[8]) if row[8] is not None else None,
                low=Decimal(row[9]) if row[9] is not None else None,
                close=Decimal(row[10]) if row[10] is not None else None,
                last_price=Decimal(row[11]) if row[11] is not None else None,
                prev_close=Decimal(row[12]) if row[12] is not None else None,
                volume=int(row[13]) if row[13] is not None else None,
                turnover=Decimal(row[14]) if row[14] is not None else None,
                num_trades=int(row[15]) if row[15] is not None else None,
                source_file_hash=row[16],
                public_available_at=row[17].replace(tzinfo=timezone.utc),
                system_ingested_at=row[18].replace(tzinfo=timezone.utc),
                parser_version=row[19],
                identity_resolved=bool(row[20]),
            ))
        return result

    def raw_close_series(
        self,
        instrument_id: UUID | str,
        start_date: date,
        end_date: date,
        knowledge_cutoff: datetime,
        series: Optional[Sequence[str]] = None,
    ) -> list[tuple[date, Decimal]]:
        """Return raw closes only; never silently apply unverified CA factors."""
        records = self.raw_eod_history(
            instrument_id, start_date, end_date, knowledge_cutoff, series
        )
        return [
            (record.trade_date, record.close)
            for record in records
            if record.close is not None
        ]
