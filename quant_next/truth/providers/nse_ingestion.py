"""Robust NSE archive ingestion with persistence into the canonical PIT store.

Batch 1A (D17/D18): raw preserved before parsing; internal-date mismatch quarantined
(raw archived + issue, observations NOT persisted); structured per-row parse errors
recorded; EOD rows persisted via store.insert_eod with deterministic ISIN identity;
persistent dedup by hash. Optional PIT store duck-typed (no DuckDB import at load).
Ingestion-run registry recording deferred to Batch 1B.
"""
from __future__ import annotations
import csv, io, re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Mapping
from dataclasses import dataclass
from uuid import uuid4
import logging
from quant_next.truth.providers.base import RawObservation, ExchangeCode, ParseErrorRecord
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider, NSEBhavcopyFormat
from quant_next.truth.providers.raw_archive import RawArchive
from quant_next.truth.identity_resolver import resolve_identity, PITIdentityResolver
logger = logging.getLogger(__name__)
PARSER_VERSION = "2.0"

@dataclass(frozen=True)
class IngestResult:
    file_hash: str
    requested_date: date
    internal_date: Optional[date]
    observations: int
    parse_errors: int
    skipped_duplicate: bool
    date_mismatch: bool
    error_details: List[str]
    rows_persisted: int = 0
    quarantined: bool = False
    identity_unresolved: int = 0

@dataclass(frozen=True)
class DataQualityIssue:
    file_hash: str
    row_number: int
    severity: str
    category: str
    detail: str
    raw_row: Optional[str] = None

class NSEIngestionEngine:
    def __init__(self, archive=None, provider=None, pit_store=None, identity_resolver=None):
        if archive is None and pit_store is None:
            raise ValueError("Either a RawArchive or a pit_store is required")
        self.archive = archive
        self.provider = provider or NSEBhavcopyProvider()
        self.pit_store = pit_store
        self.identity_resolver = identity_resolver or PITIdentityResolver(store=pit_store)
        self._seen_hashes: set = set()
        self.quality_issues: List[DataQualityIssue] = []
    def _already_archived(self, file_hash, source_id):
        if file_hash in self._seen_hashes: return True
        if self.pit_store is not None:
            try: self.pit_store.read_raw_file(file_hash); return True
            except KeyError: return False
        if self.archive is not None: return self.archive.exists(file_hash, source_id)
        return False
    def _store_raw(self, raw, source_id, name, requested_date, internal_date):
        if self.pit_store is not None:
            return self.pit_store.store_raw_file(raw, source_id, name, requested_date=requested_date,
                internal_date=internal_date, parser_version=PARSER_VERSION,
                license_tag=self.provider.metadata().licence_tag, acquired_method="local")
        rec = self.archive.store(raw, source_id, name, requested_date=requested_date,
                                 internal_date=internal_date, parser_version=PARSER_VERSION)
        return rec.file_hash
    def _issue(self, file_hash, row_number, severity, category, detail, raw_row=None):
        self.quality_issues.append(DataQualityIssue(file_hash, row_number, severity, category, detail, raw_row))
        if self.pit_store is not None:
            self.pit_store.record_quality_issue(entity_key=f"{category}:{file_hash[:12]}:{row_number}",
                severity=severity, category=category, detail=detail, source_file_hash=file_hash, raw_row=raw_row)
    def ingest_file(self, file_path, requested_date, source_id="nse_bhavcopy", fmt=None,
                    public_available_at=None, availability_uncertain=True,
                    availability_evidence_hash=None):
        raw = file_path.read_bytes(); file_hash = RawArchive.compute_hash(raw)
        already_archived = self._already_archived(file_hash, source_id)
        if already_archived and availability_evidence_hash is None:
            return IngestResult(file_hash=file_hash, requested_date=requested_date, internal_date=None,
                observations=0, parse_errors=0, skipped_duplicate=True, date_mismatch=False, error_details=[])
        if already_archived and self.pit_store is not None and availability_evidence_hash is not None:
            prior = self.pit_store.con.execute(
                "SELECT 1 FROM fact_eod_ohlcv_raw WHERE source_file_hash=? AND availability_evidence_hash=? LIMIT 1",
                [file_hash, availability_evidence_hash],
            ).fetchone()
            if prior is not None:
                return IngestResult(file_hash=file_hash, requested_date=requested_date, internal_date=None,
                    observations=0, parse_errors=0, skipped_duplicate=True, date_mismatch=False, error_details=[])
        if not isinstance(availability_uncertain, bool):
            raise TypeError("availability_uncertain must be a boolean")
        if public_available_at is not None:
            if not isinstance(public_available_at, datetime) or public_available_at.tzinfo is None or public_available_at.utcoffset() is None:
                raise ValueError("public_available_at override must be timezone-aware")
            if public_available_at.date() < requested_date:
                raise ValueError("public_available_at override cannot precede the trade date")
        elif not availability_uncertain:
            raise ValueError("verified availability requires an explicit public_available_at override")
        if availability_evidence_hash is not None and not re.fullmatch(r"[0-9a-f]{64}", availability_evidence_hash):
            raise ValueError("availability_evidence_hash must be a lowercase SHA-256 digest")
        if not availability_uncertain and availability_evidence_hash is None:
            raise ValueError("verified availability requires an archived evidence-file SHA-256 digest")
        text = raw.decode("utf-8", errors="replace")
        internal_date = self._extract_internal_date(text, fmt)
        if not already_archived:
            self._store_raw(raw, source_id, file_path.name, requested_date, internal_date)
            self._seen_hashes.add(file_hash)
        result = self.provider.parse_with_errors(text, requested_date, fmt=fmt, source_label=str(file_path))
        date_integrity_errors = {"invalid_internal_date", "mixed_internal_dates"}
        date_integrity_failed = any(
            issue.category in date_integrity_errors
            for issue in result.parse_errors
        )
        if internal_date is None and not date_integrity_failed:
            internal_date = result.internal_date
        date_mismatch = date_integrity_failed or (
            internal_date is not None and internal_date != requested_date
        )
        if date_integrity_failed:
            self._issue(
                file_hash, 0, "error", "date_integrity_failure",
                "NSE UDiFF file contains missing, invalid or mixed row trading dates; file quarantined",
            )
            logger.warning("Quarantined %s: invalid or mixed NSE UDiFF trading dates", file_path.name)
        elif date_mismatch:
            self._issue(file_hash, 0, "error", "date_mismatch",
                        f"Internal date {internal_date} != requested {requested_date}; quarantined")
            logger.warning("Quarantined %s: internal=%s requested=%s", file_path.name, internal_date, requested_date)
        for err in result.parse_errors:
            self._issue(file_hash, err.row_number, err.severity, err.category, err.detail, err.raw_row)
        unresolved = sum(1 for o in result.observations if o.isin is None)
        if unresolved:
            self._issue(file_hash, -1, "warning", "missing_isin", f"{unresolved} rows have unresolved identity (no valid ISIN)")
        if availability_uncertain:
            self._issue(
                file_hash, -1, "warning", "availability_approximation",
                "EOD public_available_at uses the conservative 19:00 IST approximation; not verified publication evidence",
            )
        else:
            self._issue(
                file_hash, -1, "warning", "availability_evidence_attestation",
                f"Operator supplied a publication timestamp with evidence SHA-256 {availability_evidence_hash}; source authenticity is not independently verified",
            )
        rows_persisted = 0
        if not date_mismatch and self.pit_store is not None:
            now = datetime.now(timezone.utc)
            for o in result.observations:
                res = resolve_identity(o.exchange.value, o.isin, o.symbol)
                self.identity_resolver.register(res, o.trade_date, source_file_hash=file_hash)
                row = self._eod_row(
                    o, res, file_hash, now, source_id, availability_uncertain,
                    availability_evidence_hash,
                )
                if public_available_at is not None:
                    row["public_available_at"] = public_available_at
                if self.pit_store.insert_eod(row): rows_persisted += 1
        return IngestResult(file_hash=file_hash, requested_date=requested_date, internal_date=internal_date,
            observations=len(result.observations), parse_errors=len(result.parse_errors),
            skipped_duplicate=False, date_mismatch=date_mismatch, error_details=[e.detail for e in result.parse_errors],
            rows_persisted=rows_persisted, quarantined=date_mismatch, identity_unresolved=unresolved)
    @staticmethod
    def _eod_row(o, res, file_hash, now, source_id, availability_uncertain=True,
                 availability_evidence_hash=None):
        return {"instrument_id": res.instrument_id, "issuer_id": res.issuer_id, "isin": res.isin,
            "exchange": o.exchange.value, "symbol": o.symbol, "trade_date": o.trade_date, "series": o.series,
            "prev_close": o.prev_close, "open": o.open, "high": o.high, "low": o.low, "close": o.close,
            "last_price": o.last, "volume": o.volume, "turnover": o.turnover, "num_trades": o.trades,
            "deliverable_qty": o.delivery_qty, "delivery_pct": o.delivery_pct, "trading_status": None,
            "identity_resolved": res.identity_resolved, "source_file_hash": file_hash, "source_id": source_id, "parser_version": PARSER_VERSION,
            "public_available_at": o.provenance.available_at if o.provenance else None,
            "system_ingested_at": now, "availability_uncertain": availability_uncertain,
            "availability_evidence_hash": availability_evidence_hash}
    def ingest_directory(
        self, directory, start_date, end_date, source_id="nse_bhavcopy",
        availability_evidence_by_date: Optional[Mapping[date, tuple[datetime, str]]] = None,
    ):
        results = []
        run_id = uuid4().hex
        started_at = datetime.now(timezone.utc)
        if self.pit_store is not None:
            self.pit_store.record_ingestion_run(
                run_id=run_id, source_id=source_id, started_at=started_at,
                parser_version=PARSER_VERSION, notes=f"Started directory ingestion: {directory}",
            )
        run_error = None
        try:
            for f in sorted(directory.glob("*.csv")):
                d = self._parse_date_from_filename(f.stem)
                if d is None or d < start_date or d > end_date:
                    continue
                evidence = (availability_evidence_by_date or {}).get(d)
                if evidence is None:
                    results.append(self.ingest_file(f, d, source_id=source_id))
                else:
                    public_at, evidence_hash = evidence
                    results.append(self.ingest_file(
                        f, d, source_id=source_id,
                        public_available_at=public_at,
                        availability_uncertain=False,
                        availability_evidence_hash=evidence_hash,
                    ))
        except Exception as exc:
            run_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if self.pit_store is not None:
                self.pit_store.record_ingestion_run(
                    run_id=run_id,
                    source_id=source_id,
                    started_at=started_at,
                    finished_at=datetime.now(timezone.utc),
                    parser_version=PARSER_VERSION,
                    files_seen=len(results),
                    rows_ok=sum(r.rows_persisted for r in results),
                    rows_error=sum(r.parse_errors for r in results) +
                               sum(1 for r in results if r.date_mismatch),
                    notes=run_error or (
                        f"directory={directory}; duplicate_files="
                        f"{sum(1 for r in results if r.skipped_duplicate)}"
                    ),
                )
        logger.info("Ingested %d files from %s (%d rows persisted, %d errors, %d duplicates)",
            len(results), directory, sum(r.rows_persisted for r in results),
            sum(r.parse_errors for r in results) + sum(1 for r in results if r.date_mismatch),
            sum(1 for r in results if r.skipped_duplicate))
        return results
    @staticmethod
    def _extract_internal_date(text, fmt=None):
        """Return a date only when every source row agrees on its own date."""
        try:
            reader = csv.DictReader(io.StringIO(text))
            header_names = {
                str(name).strip().upper()
                for name in (reader.fieldnames or [])
                if name is not None
            }
            if not header_names:
                return None
            official_udiff = bool(header_names.intersection({
                "TCKRSYMB", "OPNPRIC", "HGHPRIC", "LWPRIC",
                "CLSPRIC", "TTLTRADGVOL", "TTLTRFVAL",
            }))
            if official_udiff:
                if "TRADDT" not in header_names:
                    return None
                observed = set()
                for row in reader:
                    normalized = {
                        str(key).strip().upper(): (value or "").strip()
                        for key, value in row.items()
                        if key is not None
                    }
                    raw_value = normalized.get("TRADDT", "")
                    try:
                        parsed = date.fromisoformat(raw_value)
                    except (TypeError, ValueError):
                        return None
                    observed.add(parsed)
                return next(iter(observed)) if len(observed) == 1 else None
            if "TIMESTAMP" in header_names:
                observed = set()
                for row in reader:
                    normalized = {
                        str(key).strip().upper(): (value or "").strip()
                        for key, value in row.items()
                        if key is not None
                    }
                    raw_value = normalized.get("TIMESTAMP", "")
                    parsed = None
                    for date_format in ("%d-%b-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
                        try:
                            parsed = datetime.strptime(raw_value, date_format).date()
                            break
                        except ValueError:
                            continue
                    if parsed is None:
                        return None
                    observed.add(parsed)
                return next(iter(observed)) if len(observed) == 1 else None
        except (csv.Error, TypeError, ValueError):
            return None
        return None
    @staticmethod
    def _parse_date_from_filename(stem):
        m = re.match(r"PR(\d{2})(\d{2})(\d{2})", stem)
        if m:
            day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3)) + 2000
            try: return date(year, month, day)
            except ValueError: return None
        m2 = re.match(r"cm(\d{2})(\w{3})(\d{4})", stem, re.IGNORECASE)
        if m2:
            try: return datetime.strptime(m2.group(0)[2:], "%d%b%Y").date()
            except ValueError: return None
        return None
