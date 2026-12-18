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
import hashlib
import re
from decimal import Decimal
from typing import Optional, Sequence, Mapping
from uuid import UUID, uuid4

from quant_next.truth.pit_model import to_utc, TemporalMode
from quant_next.truth.identity_resolver import resolve_identity, PITIdentityResolver
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.source_registry import SourceRegistry, SourceUse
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
    delivery_qty: Optional[int]
    delivery_pct: Optional[Decimal]
    source_file_hash: str
    source_id: str
    public_available_at: Optional[datetime]
    system_ingested_at: datetime
    parser_version: Optional[str]
    identity_resolved: bool
    availability_uncertain: bool = True
    availability_evidence_hash: Optional[str] = None



@dataclass(frozen=True)
class BSEFileIngestResult:
    file_hash: str
    requested_date: date
    internal_date: Optional[date]
    observations: int
    rows_persisted: int
    parse_errors: int
    skipped_duplicate: bool
    quarantined: bool

class CanonicalHistoricalPipeline:
    """Availability-aware raw EOD history and PIT universe service."""

    def __init__(
        self,
        store: PersistentPITStore,
        ingestion_engine: NSEIngestionEngine,
        security_master: PITSecurityMaster,
        universe_builder: PITInstrumentUniverseBuilder,
        source_registry: SourceRegistry,
        bse_provider: Optional[BSEBhavcopyProvider] = None,
    ) -> None:
        if ingestion_engine.pit_store is not store:
            raise ValueError("NSE ingestion engine must write to the same PIT store")
        if security_master.store is not store:
            raise ValueError("PIT security master must use the same PIT store")
        if universe_builder.security_master is not security_master:
            raise ValueError("universe builder must use the supplied PIT security master")
        if not isinstance(source_registry, SourceRegistry):
            raise TypeError("source_registry must be a SourceRegistry backed by the same PIT store")
        if source_registry._store is not store:
            raise ValueError("source registry must use the supplied PIT store")
        self.source_registry = source_registry
        self.store = store
        self.ingestion_engine = ingestion_engine
        self.security_master = security_master
        self.universe_builder = universe_builder
        self.bse_provider = bse_provider or BSEBhavcopyProvider()

    def _authorize_source(
        self,
        source_id: str,
        *,
        permission_cutoff: datetime,
        use: SourceUse,
    ) -> None:
        if (
            not isinstance(permission_cutoff, datetime)
            or permission_cutoff.tzinfo is None
            or permission_cutoff.utcoffset() is None
        ):
            raise ValueError("permission_cutoff must be a timezone-aware datetime")
        if not isinstance(use, SourceUse):
            raise TypeError("use must be a SourceUse")
        self.source_registry.authorize(
            source_id,
            "eod_ohlcv",
            use,
            knowledge_cutoff=permission_cutoff,
            effective_at=permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )

    def ingest_nse_directory(
        self,
        directory,
        start_date: date,
        end_date: date,
        source_id: str = "nse_bhavcopy",
        *,
        permission_cutoff: datetime,
        use: SourceUse = SourceUse.RESEARCH,
        availability_evidence_by_date: Optional[Mapping[date, tuple[datetime, str]]] = None,
    ):
        """Ingest local NSE files only after a source-specific permission check."""
        self._authorize_source(source_id, permission_cutoff=permission_cutoff, use=use)
        return self.ingestion_engine.ingest_directory(
            directory, start_date, end_date, source_id=source_id,
            availability_evidence_by_date=availability_evidence_by_date,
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


    @staticmethod
    def _bse_date_from_filename(filename: str) -> Optional[date]:
        """Extract an explicit YYYYMMDD/ISO date from a local BSE filename."""
        match = re.search(r"(?<!\d)(20\d{6})(?!\d)", filename)
        if match:
            try:
                return datetime.strptime(match.group(1), "%Y%m%d").date()
            except ValueError:
                return None
        match = re.search(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)", filename)
        if match:
            try:
                return date.fromisoformat(match.group(1))
            except ValueError:
                return None
        return None

    def ingest_bse_directory(
        self,
        directory,
        start_date: date,
        end_date: date,
        source_id: str = "bse_bhavcopy",
        *,
        permission_cutoff: datetime,
        use: SourceUse = SourceUse.RESEARCH,
        availability_evidence_by_date: Optional[Mapping[date, tuple[datetime, str]]] = None,
    ) -> tuple[BSEFileIngestResult, ...]:
        """Ingest operator-supplied BSE files only after a source-permission check.

        Files with mixed internal dates or an internal date different from the
        requested/filename date are raw-archived and quarantined. No downloader
        is invoked. Licence tags remain those configured on the BSE provider.
        """
        self._authorize_source(source_id, permission_cutoff=permission_cutoff, use=use)
        from pathlib import Path

        root = Path(directory)
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"BSE input directory does not exist: {root}")
        if end_date < start_date:
            raise ValueError("end_date must be on or after start_date")
        run_id = uuid4().hex
        started_at = datetime.now(timezone.utc)
        parser_version = "bse-cash-udiff-v2"
        self.store.record_ingestion_run(
            run_id=run_id,
            source_id=source_id,
            started_at=started_at,
            parser_version=parser_version,
            notes=f"Started local BSE directory ingestion: {root}",
        )

        # Keep BSE identity revisions attributed to the BSE feed; do not reuse
        # the NSE engine's resolver whose source ID is intentionally NSE.
        bse_identity_resolver = PITIdentityResolver(store=self.store, source_id=source_id)
        results: list[BSEFileIngestResult] = []
        rows_persisted = 0
        rows_error = 0
        duplicate_count = 0
        run_error: Optional[str] = None
        try:
            for file_path in sorted(root.iterdir()):
                if not file_path.is_file():
                    continue
                requested_date = self._bse_date_from_filename(file_path.name)
                if requested_date is None or not start_date <= requested_date <= end_date:
                    continue
                raw = file_path.read_bytes()
                file_hash = hashlib.sha256(raw).hexdigest()
                prior = self.store.con.execute(
                    "SELECT 1 FROM fact_source_files WHERE file_hash=?",
                    [file_hash],
                ).fetchone()
                publication_evidence = (availability_evidence_by_date or {}).get(requested_date)
                evidence_already_applied = False
                if publication_evidence is not None:
                    evidence_already_applied = self.store.con.execute(
                        """SELECT 1 FROM fact_eod_ohlcv_raw
                           WHERE source_file_hash=? AND availability_evidence_hash=?
                           LIMIT 1""",
                        [file_hash, publication_evidence[1]],
                    ).fetchone() is not None
                if prior is not None and (
                    publication_evidence is None or evidence_already_applied
                ):
                    duplicate_count += 1
                    results.append(BSEFileIngestResult(
                        file_hash=file_hash,
                        requested_date=requested_date,
                        internal_date=None,
                        observations=0,
                        rows_persisted=0,
                        parse_errors=0,
                        skipped_duplicate=True,
                        quarantined=False,
                    ))
                    continue

                if prior is None:
                    self.store.store_raw_file(
                        raw,
                        source_id=source_id,
                        original_name=file_path.name,
                        requested_date=requested_date,
                        parser_version=parser_version,
                        license_tag=self.bse_provider.metadata().licence_tag,
                        acquired_method="local",
                    )
                parsed = self.bse_provider.parse_with_errors(
                    raw.decode("utf-8-sig", errors="replace"),
                    trade_date=requested_date,
                    source_label=str(file_path),
                )
                mixed_dates = any(
                    issue.category == "mixed_internal_dates"
                    for issue in parsed.parse_errors
                )
                invalid_internal_dates = any(
                    issue.category == "invalid_internal_date"
                    for issue in parsed.parse_errors
                )
                mismatch = mixed_dates or invalid_internal_dates or (
                    parsed.internal_date is not None
                    and parsed.internal_date != requested_date
                )
                for issue in parsed.parse_errors:
                    self.store.record_quality_issue(
                        entity_key=f"bse_parse:{file_hash[:16]}:{issue.row_number}",
                        severity=issue.severity,
                        category=issue.category,
                        detail=issue.detail,
                        source_file_hash=file_hash,
                        raw_row=issue.raw_row,
                    )
                if mismatch:
                    if mixed_dates:
                        detail = "BSE file contains multiple internal trade dates; file quarantined"
                    elif invalid_internal_dates:
                        detail = "BSE UDiFF file contains rows with missing or invalid TradDt; file quarantined"
                    else:
                        detail = (
                            f"BSE internal date {parsed.internal_date} != requested "
                            f"{requested_date}; file quarantined"
                        )
                    self.store.record_quality_issue(
                        entity_key=f"bse_date_mismatch:{file_hash[:16]}",
                        severity="error",
                        category="date_mismatch",
                        detail=detail,
                        source_file_hash=file_hash,
                    )
                    persisted_this_file = 0
                else:
                    now = datetime.now(timezone.utc)
                    persisted_this_file = 0
                    for observation in parsed.observations:
                        identity = resolve_identity(
                            observation.exchange.value,
                            observation.isin,
                            observation.symbol,
                        )
                        bse_identity_resolver.register(
                            identity,
                            observation.trade_date,
                            source_file_hash=file_hash,
                        )
                        provenance = observation.provenance
                        inserted = self.store.insert_eod({
                            "instrument_id": identity.instrument_id,
                            "issuer_id": identity.issuer_id,
                            "isin": identity.isin,
                            "exchange": observation.exchange.value,
                            "symbol": observation.symbol,
                            "trade_date": observation.trade_date,
                            "series": observation.series,
                            "prev_close": observation.prev_close,
                            "open": observation.open,
                            "high": observation.high,
                            "low": observation.low,
                            "close": observation.close,
                            "last_price": observation.last,
                            "volume": observation.volume,
                            "turnover": observation.turnover,
                            "num_trades": observation.trades,
                            "deliverable_qty": observation.delivery_qty,
                            "delivery_pct": observation.delivery_pct,
                            "trading_status": None,
                            "identity_resolved": identity.identity_resolved,
                            "source_file_hash": file_hash,
                            "source_id": source_id,
                            "parser_version": parser_version,
                            "public_available_at": (
                                (availability_evidence_by_date or {}).get(requested_date, (None, None))[0]
                                if requested_date in (availability_evidence_by_date or {})
                                else (provenance.available_at if provenance else None)
                            ),
                            "system_ingested_at": now,
                            "availability_uncertain": requested_date not in (availability_evidence_by_date or {}),
                            "availability_evidence_hash": (
                                (availability_evidence_by_date or {}).get(requested_date, (None, None))[1]
                                if requested_date in (availability_evidence_by_date or {}) else None
                            ),
                        })
                        if inserted:
                            persisted_this_file += 1
                        if not identity.identity_resolved:
                            self.store.record_quality_issue(
                                entity_key=f"bse_identity_unresolved:{file_hash[:16]}:{observation.symbol}",
                                severity="warning",
                                category="identity_unresolved",
                                detail="BSE row has no checksum-valid ISIN; raw observation retained without instrument identity",
                                source_file_hash=file_hash,
                            )
                rows_persisted += persisted_this_file
                rows_error += len(parsed.parse_errors) + (1 if mismatch else 0)
                results.append(BSEFileIngestResult(
                    file_hash=file_hash,
                    requested_date=requested_date,
                    internal_date=parsed.internal_date,
                    observations=len(parsed.observations),
                    rows_persisted=persisted_this_file,
                    parse_errors=len(parsed.parse_errors),
                    skipped_duplicate=False,
                    quarantined=mismatch,
                ))
        except Exception as exc:
            run_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.store.record_ingestion_run(
                run_id=run_id,
                source_id=source_id,
                started_at=started_at,
                finished_at=datetime.now(timezone.utc),
                parser_version=parser_version,
                files_seen=len(results),
                rows_ok=rows_persisted,
                rows_error=rows_error,
                notes=run_error or f"duplicate_files={duplicate_count}; root={root}",
            )
        return tuple(results)

    def ingest_corporate_actions(
        self,
        actions,
        source_id: str,
        *,
        permission_cutoff: datetime,
        use: SourceUse = SourceUse.RESEARCH,
    ) -> tuple[str, ...]:
        """Persist source-attributed CA revisions after a source permission check."""
        from quant_next.truth.corporate_actions_v2 import ExtendedCorporateAction
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("source_id must be non-empty")
        self.source_registry.authorize(
            source_id, "corporate_actions", use,
            knowledge_cutoff=permission_cutoff,
            effective_at=permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        rows = tuple(actions)
        if not rows:
            raise ValueError("at least one corporate action is required")
        persisted = []
        for action in rows:
            if not isinstance(action, ExtendedCorporateAction):
                raise TypeError("actions must contain ExtendedCorporateAction values")
            if action.source_id != source_id:
                raise ValueError("each corporate action must carry the authorized source_id")
            if not action.source_hash or not re.fullmatch(r"[0-9a-f]{64}", action.source_hash):
                raise ValueError("each corporate action requires a lowercase SHA-256 source_hash")
            if not action.source_url:
                raise ValueError("each corporate action requires a source_url")
            try:
                UUID(action.instrument_id)
            except ValueError as exc:
                raise ValueError("corporate-action instrument_id must be a canonical UUID") from exc
            persisted.append(self.store.append_corporate_action_revision(action))
        return tuple(persisted)

    def load_corporate_action_timeline(
        self,
        instrument_id: UUID | str | None = None,
        *,
        permission_cutoff: Optional[datetime] = None,
        use: Optional[SourceUse] = None,
    ):
        """Load persisted CA revisions and re-check each source's permitted use."""
        key = self._instrument_key(instrument_id) if instrument_id is not None else None
        actions = self.store.list_corporate_action_revisions(key)
        if actions and (permission_cutoff is None or use is None):
            raise ValueError("corporate-action timeline requires permission_cutoff and use")
        if actions:
            if (
                not isinstance(permission_cutoff, datetime)
                or permission_cutoff.tzinfo is None
                or permission_cutoff.utcoffset() is None
            ):
                raise ValueError("permission_cutoff must be timezone-aware")
            if not isinstance(use, SourceUse):
                raise TypeError("use must be a SourceUse")
            for source_id in sorted({action.source_id for action in actions if action.source_id}):
                self.source_registry.authorize(
                    source_id,
                    "corporate_actions",
                    use,
                    knowledge_cutoff=permission_cutoff,
                    effective_at=permission_cutoff,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
        return self.store.load_corporate_action_timeline(key)

    def ingest_corporate_actions(
        self,
        actions,
        source_id: str,
        *,
        permission_cutoff: datetime,
        use: SourceUse = SourceUse.RESEARCH,
    ) -> tuple[str, ...]:
        """Persist source-attributed CA revisions after a source permission check."""
        from quant_next.truth.corporate_actions_v2 import ExtendedCorporateAction
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("source_id must be non-empty")
        self.source_registry.authorize(
            source_id,
            "corporate_actions",
            use,
            knowledge_cutoff=permission_cutoff,
            effective_at=permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        rows = tuple(actions)
        if not rows:
            raise ValueError("at least one corporate action is required")
        persisted = []
        for action in rows:
            if not isinstance(action, ExtendedCorporateAction):
                raise TypeError("actions must contain ExtendedCorporateAction values")
            if action.source_id != source_id:
                raise ValueError("each corporate action must carry the authorized source_id")
            if not action.source_hash or not re.fullmatch(r"[0-9a-f]{64}", action.source_hash):
                raise ValueError("each corporate action requires a lowercase SHA-256 source_hash")
            if not action.source_url:
                raise ValueError("each corporate action requires a source_url")
            try:
                UUID(action.instrument_id)
            except ValueError as exc:
                raise ValueError("corporate-action instrument_id must be a canonical UUID") from exc
            persisted.append(self.store.append_corporate_action_revision(action))
        return tuple(persisted)

    def load_corporate_action_timeline(
        self,
        instrument_id: UUID | str | None = None,
        *,
        permission_cutoff: Optional[datetime] = None,
        use: Optional[SourceUse] = None,
    ):
        """Load persisted CA revisions and re-check each source's permitted use."""
        key = self._instrument_key(instrument_id) if instrument_id is not None else None
        actions = self.store.list_corporate_action_revisions(key)
        if actions and (permission_cutoff is None or use is None):
            raise ValueError("corporate-action timeline requires permission_cutoff and use")
        if actions:
            if (
                not isinstance(permission_cutoff, datetime)
                or permission_cutoff.tzinfo is None
                or permission_cutoff.utcoffset() is None
            ):
                raise ValueError("permission_cutoff must be timezone-aware")
            if not isinstance(use, SourceUse):
                raise TypeError("use must be a SourceUse")
            for source_id in sorted({action.source_id for action in actions if action.source_id}):
                self.source_registry.authorize(
                    source_id,
                    "corporate_actions",
                    use,
                    knowledge_cutoff=permission_cutoff,
                    effective_at=permission_cutoff,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
        return self.store.load_corporate_action_timeline(key)

    def raw_eod_history(
        self,
        instrument_id: UUID | str,
        start_date: date,
        end_date: date,
        knowledge_cutoff: datetime,
        series: Optional[Sequence[str]] = None,
        *,
        permission_cutoff: datetime,
        use: SourceUse,
        mode: TemporalMode = TemporalMode.SYSTEM_REPLAY,
    ) -> list[PITRawEODRecord]:
        """Select one EOD revision per session using one explicit availability clock.

        HISTORICAL_PUBLIC follows verified publisher availability and excludes
        uncertain timestamps. SYSTEM_REPLAY follows actual local ingestion time.
        These modes are deliberately not combined: downloaded-later historical
        archives can be replayed in public time without pretending the system
        possessed them at the simulated date.
        """
        if end_date < start_date:
            raise ValueError("end_date must be on or after start_date")
        if (
            not isinstance(knowledge_cutoff, datetime)
            or knowledge_cutoff.tzinfo is None
            or knowledge_cutoff.utcoffset() is None
        ):
            raise ValueError("knowledge_cutoff must be timezone-aware")
        if (
            not isinstance(permission_cutoff, datetime)
            or permission_cutoff.tzinfo is None
            or permission_cutoff.utcoffset() is None
        ):
            raise ValueError("permission_cutoff must be timezone-aware")
        if not isinstance(use, SourceUse):
            raise TypeError("use must be a SourceUse")
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be a TemporalMode")

        key = self._instrument_key(instrument_id)
        cutoff = to_utc(knowledge_cutoff).replace(tzinfo=None)
        if mode is TemporalMode.HISTORICAL_PUBLIC:
            availability_clause = (
                "public_available_at IS NOT NULL "
                "AND public_available_at <= ? "
                "AND availability_uncertain = FALSE "
                "AND availability_evidence_hash IS NOT NULL"
            )
        else:
            availability_clause = "system_ingested_at <= ?"
        params: list[object] = [
            key, start_date, end_date, knowledge_cutoff.date(), cutoff,
        ]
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
                       num_trades, deliverable_qty, delivery_pct, source_file_hash,
                       source_id, public_available_at, system_ingested_at, parser_version,
                       identity_resolved, availability_uncertain, availability_evidence_hash,
                       ROW_NUMBER() OVER (
                           PARTITION BY trade_date, COALESCE(series, '')
                           ORDER BY
                               CASE WHEN public_available_at IS NULL THEN 1 ELSE 0 END,
                               public_available_at DESC,
                               system_ingested_at DESC,
                               source_file_hash DESC,
                               row_fingerprint DESC
                       ) AS revision_rank
                FROM fact_eod_ohlcv_raw
                WHERE instrument_id=?
                  AND trade_date BETWEEN ? AND ?
                  AND trade_date <= CAST(? AS DATE)
                  AND {availability_clause}
                  {series_clause}
            )
            SELECT instrument_id, exchange, symbol, trade_date, series, isin, issuer_id,
                   open, high, low, close, last_price, prev_close, volume, turnover,
                   num_trades, deliverable_qty, delivery_pct, source_file_hash,
                   source_id, public_available_at, system_ingested_at, parser_version,
                   identity_resolved, availability_uncertain, availability_evidence_hash
            FROM eligible
            WHERE revision_rank=1
            ORDER BY trade_date, series
            """,
            params,
        ).fetchall()

        for authorized_source_id in sorted({str(row[19]) for row in rows}):
            self.source_registry.authorize(
                authorized_source_id,
                "eod_ohlcv",
                use,
                knowledge_cutoff=permission_cutoff,
                effective_at=permission_cutoff,
                mode=TemporalMode.SYSTEM_REPLAY,
            )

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
                delivery_qty=int(row[16]) if row[16] is not None else None,
                delivery_pct=Decimal(row[17]) if row[17] is not None else None,
                source_file_hash=row[18],
                source_id=str(row[19]),
                public_available_at=row[20].replace(tzinfo=timezone.utc) if row[20] is not None else None,
                system_ingested_at=row[21].replace(tzinfo=timezone.utc),
                parser_version=row[22],
                identity_resolved=bool(row[23]),
                availability_uncertain=bool(row[24]),
                availability_evidence_hash=row[25],
            ))
        return result

    def raw_close_series(
        self,
        instrument_id: UUID | str,
        start_date: date,
        end_date: date,
        knowledge_cutoff: datetime,
        series: Optional[Sequence[str]] = None,
        *,
        permission_cutoff: datetime,
        use: SourceUse,
        mode: TemporalMode = TemporalMode.SYSTEM_REPLAY,
    ) -> list[tuple[date, Decimal]]:
        """Return raw closes only; never silently apply unverified CA factors."""
        records = self.raw_eod_history(
            instrument_id, start_date, end_date, knowledge_cutoff, series,
            permission_cutoff=permission_cutoff,
            use=use,
            mode=mode,
        )
        return [
            (record.trade_date, record.close)
            for record in records
            if record.close is not None
        ]
