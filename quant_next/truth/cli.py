"""Operator CLI for local NSE/BSE EOD files and PIT-store inspection.

No network downloader, licence assertion, source-grade promotion, or forecasting
is performed here. Local files are raw-archived and ingested into the existing
canonical PIT store; unresolved rows remain unresolved.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
import csv
import re

from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.coverage_report import CoverageGrade, PITCoverageReporter
from quant_next.truth.exchange_calendar import ExchangeCalendar
from quant_next.truth.historical_coverage import (
    HistoricalCoverageAuditor,
    HistoricalSourceEvidence,
    InstrumentSessionEvidence,
    InstrumentSessionStatus,
)
from quant_next.truth.identity_resolver import PITIdentityResolver
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.source_registry import SourcePermissionStatus, SourceRegistration, SourceRegistry, SourceUse
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.universe_instrument import PITInstrumentUniverseBuilder


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must use YYYY-MM-DD") from exc


def _iso_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("datetime must be ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("datetime must include a timezone offset")
    return parsed


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-data",
        description="Ingest operator-supplied NSE/BSE EOD files into the QUANT-M2 PIT store.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    register = commands.add_parser(
        "register-source",
        help="append a reviewed source-permission revision to the PIT store",
    )
    register.add_argument("--store-dir", type=Path, required=True)
    register.add_argument("--source-id", required=True)
    register.add_argument("--provider-name", required=True)
    register.add_argument("--source-type", required=True)
    register.add_argument("--data-types", required=True, help="comma-separated values, including eod_ohlcv")
    register.add_argument("--permission-status", choices=tuple(x.value for x in SourcePermissionStatus), required=True)
    register.add_argument("--allowed-uses", default="", help="comma-separated research,backtest,paper,production")
    register.add_argument("--effective-from", type=_iso_datetime, required=True)
    register.add_argument("--public-available-at", type=_iso_datetime, required=True)
    register.add_argument("--system-ingested-at", type=_iso_datetime, required=True)
    register.add_argument("--revision-recorded-at", type=_iso_datetime, required=True)
    register.add_argument("--source-timezone", default="Asia/Kolkata")
    register.add_argument("--timestamp-semantics", default="exchange_event_time")
    register.add_argument("--terms-reference")
    register.add_argument("--licence-document-sha256")
    register.add_argument("--review-reference")
    register.add_argument("--reviewed-by")
    register.add_argument("--reviewed-at", type=_iso_datetime)
    register.add_argument("--effective-to", type=_iso_datetime)
    register.add_argument("--supersedes-revision-id")
    register.add_argument("--revision-reason", default="source permission registration")
    register.add_argument("--output", type=Path)

    ingest = commands.add_parser(
        "ingest-local",
        help="archive and ingest local NSE/BSE CSV files (no network download)",
    )
    ingest.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    ingest.add_argument("--directory", type=Path, required=True)
    ingest.add_argument("--start-date", type=_iso_date, required=True)
    ingest.add_argument("--end-date", type=_iso_date, required=True)
    ingest.add_argument("--store-dir", type=Path, required=True)
    ingest.add_argument(
        "--license-tag",
        default="UNVERIFIED",
        help="source licence/provenance label to record; defaults to UNVERIFIED",
    )
    ingest.add_argument(
        "--confirm-authorized-use",
        action="store_true",
        help="attest that you are entitled to use the supplied source files; this is not verified by the CLI",
    )
    ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse), required=True)
    ingest.add_argument("--output", type=Path)

    coverage = commands.add_parser(
        "coverage",
        help="print PIT table coverage and explicitly retained source grades",
    )
    coverage.add_argument("--store-dir", type=Path, required=True)
    coverage.add_argument("--output", type=Path)

    runs = commands.add_parser(
        "runs",
        help="print immutable ingestion-run audit records",
    )
    runs.add_argument("--store-dir", type=Path, required=True)
    runs.add_argument("--source-id")

    audit = commands.add_parser(
        "audit-coverage",
        help="audit daily EOD rows against explicit, archived PIT calendar and universe files",
    )
    audit.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    audit.add_argument("--start-date", type=_iso_date, required=True)
    audit.add_argument("--end-date", type=_iso_date, required=True)
    audit.add_argument("--store-dir", type=Path, required=True)
    audit.add_argument("--calendar-file", type=Path, required=True)
    audit.add_argument("--calendar-source-id", required=True)
    audit.add_argument("--calendar-public-available-at", type=_iso_datetime, required=True)
    audit.add_argument("--calendar-grade", choices=tuple(x.value for x in CoverageGrade), default=CoverageGrade.UNVERIFIED.value)
    audit.add_argument("--universe-file", type=Path, required=True)
    audit.add_argument("--universe-source-id", required=True)
    audit.add_argument("--universe-public-available-at", type=_iso_datetime, required=True)
    audit.add_argument("--universe-grade", choices=tuple(x.value for x in CoverageGrade), default=CoverageGrade.UNVERIFIED.value)
    audit.add_argument("--knowledge-cutoff", type=_iso_datetime, required=True)
    audit.add_argument("--scope", required=True, help="precise universe definition and evidence scope")
    audit.add_argument(
        "--eod-source-grade",
        action="append",
        default=[],
        metavar="SOURCE_ID=GRADE",
        help="explicit data-quality grade for each EOD source observed in the PIT store; repeat per source",
    )
    audit.add_argument(
        "--attest-delisted-history-complete",
        action="store_true",
        help="operator attestation that the submitted universe file includes historical delisted names",
    )
    audit.add_argument("--output", type=Path)

    return parser


def _write_json(path: Path | None, payload: dict[str, Any]) -> None:
    rendered = json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n"
    if path is None:
        print(rendered, end="")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _unresolved_count(store: PersistentPITStore, file_hash: str) -> int:
    row = store.con.execute(
        """
        SELECT COUNT(*) FROM fact_data_quality_issues
        WHERE source_file_hash=? AND category='identity_unresolved'
        """,
        [file_hash],
    ).fetchone()
    return int(row[0]) if row else 0


def _register_source(args: argparse.Namespace) -> int:
    data_types = tuple(item.strip() for item in args.data_types.split(",") if item.strip())
    allowed_uses = tuple(SourceUse(item.strip()) for item in args.allowed_uses.split(",") if item.strip())
    store = PersistentPITStore(args.store_dir)
    try:
        registration = SourceRegistration(
            source_id=args.source_id,
            provider_name=args.provider_name,
            source_type=args.source_type,
            data_types=data_types,
            permission_status=SourcePermissionStatus(args.permission_status),
            allowed_uses=allowed_uses,
            effective_from=args.effective_from,
            public_available_at=args.public_available_at,
            system_ingested_at=args.system_ingested_at,
            revision_recorded_at=args.revision_recorded_at,
            source_timezone=args.source_timezone,
            timestamp_semantics=args.timestamp_semantics,
            terms_reference=args.terms_reference,
            licence_document_sha256=args.licence_document_sha256,
            review_reference=args.review_reference,
            reviewed_by=args.reviewed_by,
            reviewed_at=args.reviewed_at,
            effective_to=args.effective_to,
            supersedes_revision_id=args.supersedes_revision_id,
            revision_reason=args.revision_reason,
        )
        revision_id = SourceRegistry(store).register(registration)
        _write_json(args.output, {
            "operation": "register_source_permission",
            "source_id": args.source_id,
            "revision_id": revision_id,
            "permission_status": registration.permission_status.value,
            "allowed_uses": [item.value for item in registration.allowed_uses],
            "source_registry": "APPENDED",
            "legal_validation": "NOT_PERFORMED",
        })
        return 0
    finally:
        store.close()


def _safe_source_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
        raise ValueError(f"{label} must contain only letters, digits, dot, underscore, colon or hyphen")
    return value


def _archive_audit_source(
    store: PersistentPITStore,
    *,
    path: Path,
    source_id: str,
    public_available_at: datetime,
    grade: CoverageGrade,
) -> HistoricalSourceEvidence:
    source_id = _safe_source_id(source_id, "source_id")
    if not path.exists() or not path.is_file():
        raise ValueError(f"evidence file does not exist: {path}")
    data = path.read_bytes()
    digest = store.store_raw_file(
        data,
        source_id,
        path.name,
        license_tag="OPERATOR_SUPPLIED_REQUIRES_REVIEW",
        acquired_method="operator_supplied_local_evidence",
    )
    row = store.con.execute(
        "SELECT ingested_at FROM fact_source_files WHERE file_hash=? AND source_id=?",
        [digest, source_id],
    ).fetchone()
    if row is None or row[0] is None:
        raise ValueError("archived source file lacks a recorded system-ingestion timestamp")
    ingested = row[0]
    if ingested.tzinfo is None or ingested.utcoffset() is None:
        ingested = ingested.replace(tzinfo=timezone.utc)
    return HistoricalSourceEvidence(
        source_id=source_id,
        file_sha256=digest,
        public_available_at=public_available_at,
        system_ingested_at=ingested,
        grade=grade,
    )


def _read_calendar_sessions(path: Path) -> tuple[date, ...]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("calendar CSV must have a header")
        columns = {name.strip().lower(): name for name in reader.fieldnames}
        column = columns.get("session_date")
        if column is None:
            raise ValueError("calendar CSV requires a session_date column")
        sessions = []
        for line, row in enumerate(reader, start=2):
            value = (row.get(column) or "").strip()
            try:
                sessions.append(date.fromisoformat(value))
            except ValueError as exc:
                raise ValueError(f"invalid session_date at calendar CSV line {line}: {value!r}") from exc
    if not sessions:
        raise ValueError("calendar CSV contains no sessions")
    if tuple(sorted(set(sessions))) != tuple(sessions):
        raise ValueError("calendar sessions must be unique and strictly increasing")
    return tuple(sessions)


def _read_instrument_status(path: Path) -> tuple[InstrumentSessionEvidence, ...]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("historical universe CSV must have a header")
        columns = {name.strip().lower(): name for name in reader.fieldnames}
        required = {"session_date", "instrument_id", "status"}
        missing = sorted(required - set(columns))
        if missing:
            raise ValueError(
                "historical universe CSV is missing columns: " + ", ".join(missing)
            )
        results = []
        for line, row in enumerate(reader, start=2):
            try:
                session = date.fromisoformat((row.get(columns["session_date"]) or "").strip())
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
                    session_date=session,
                    instrument_id=instrument,
                    status=status,
                    series=series or None,
                ))
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    f"invalid historical universe evidence at CSV line {line}: {exc}"
                ) from exc
    if not results:
        raise ValueError("historical universe CSV contains no instrument-session status records")
    return tuple(results)


def _audit_coverage(args: argparse.Namespace) -> int:
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    sessions = _read_calendar_sessions(args.calendar_file)
    universe_rows = _read_instrument_status(args.universe_file)
    store = PersistentPITStore(args.store_dir)
    try:
        calendar_evidence = _archive_audit_source(
            store,
            path=args.calendar_file,
            source_id=args.calendar_source_id,
            public_available_at=args.calendar_public_available_at,
            grade=CoverageGrade(args.calendar_grade),
        )
        universe_evidence = _archive_audit_source(
            store,
            path=args.universe_file,
            source_id=args.universe_source_id,
            public_available_at=args.universe_public_available_at,
            grade=CoverageGrade(args.universe_grade),
        )
        eod_source_grades = {}
        for item in args.eod_source_grade:
            if "=" not in item:
                raise ValueError("--eod-source-grade must use SOURCE_ID=GRADE")
            source_id, grade_value = item.split("=", 1)
            source_id = _safe_source_id(source_id.strip(), "EOD source ID")
            if source_id in eod_source_grades:
                raise ValueError(f"duplicate --eod-source-grade for {source_id}")
            eod_source_grades[source_id] = CoverageGrade(grade_value.strip())

        report = HistoricalCoverageAuditor(
            store, SourceRegistry(store)
        ).audit(
            exchange=args.exchange,
            start_date=args.start_date,
            end_date=args.end_date,
            expected_sessions=sessions,
            instrument_session_evidence=universe_rows,
            calendar_source=calendar_evidence,
            universe_source=universe_evidence,
            knowledge_cutoff=args.knowledge_cutoff,
            scope=args.scope,
            delisted_history_attested_complete=args.attest_delisted_history_complete,
            eod_source_grades=eod_source_grades,
        )
        payload = {
            "schema_version": 1,
            "operation": "historical_point_in_time_coverage_audit",
            "operator_attestations": {
                "calendar_grade": args.calendar_grade,
                "universe_grade": args.universe_grade,
                "eod_source_grades": {
                    source_id: grade.value
                    for source_id, grade in sorted(eod_source_grades.items())
                },
                "delisted_history_complete": args.attest_delisted_history_complete,
                "legal_source_permission": "CHECKED_AGAINST_BITEMPORAL_SOURCE_REGISTRY",
            },
            "calendar_file_sha256": calendar_evidence.file_sha256,
            "universe_file_sha256": universe_evidence.file_sha256,
            "report": report.as_dict(),
        }
        _write_json(args.output, payload)
        return 0 if report.status.value == "complete" else 2
    finally:
        store.close()


def _ingest_local(args: argparse.Namespace) -> int:
    if not args.confirm_authorized_use:
        raise ValueError(
            "local import requires --confirm-authorized-use; the flag records "
            "your attestation but does not validate source terms or grant rights"
        )
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    if not args.directory.exists() or not args.directory.is_dir():
        raise ValueError(f"input directory does not exist: {args.directory}")
    if not args.license_tag.strip():
        raise ValueError("--license-tag cannot be blank")

    exchange = args.exchange
    source_id = f"{exchange.lower()}_bhavcopy"
    store = PersistentPITStore(args.store_dir)
    try:
        security_master = PITSecurityMaster(store)
        calendar = ExchangeCalendar(exchange=exchange)
        universe_builder = PITInstrumentUniverseBuilder(
            security_master=security_master,
            calendar=calendar,
        )
        nse_provider = NSEBhavcopyProvider(
            licence_tag=args.license_tag.strip(),
            redistribution_allowed=False,
        )
        bse_provider = BSEBhavcopyProvider(
            licence_tag=args.license_tag.strip(),
            redistribution_allowed=False,
        )
        nse_engine = NSEIngestionEngine(
            pit_store=store,
            provider=nse_provider,
            identity_resolver=PITIdentityResolver(store=store),
        )
        source_registry = SourceRegistry(store)
        pipeline = CanonicalHistoricalPipeline(
            store=store,
            ingestion_engine=nse_engine,
            security_master=security_master,
            universe_builder=universe_builder,
            source_registry=source_registry,
            bse_provider=bse_provider,
        )
        permission_use = SourceUse(args.use)
        if exchange == "NSE":
            results = pipeline.ingest_nse_directory(
                args.directory, args.start_date, args.end_date,
                source_id=source_id, permission_cutoff=args.permission_cutoff,
                use=permission_use,
            )
        else:
            results = pipeline.ingest_bse_directory(
                args.directory, args.start_date, args.end_date,
                source_id=source_id, permission_cutoff=args.permission_cutoff,
                use=permission_use,
            )

        rows = []
        partial = False
        total_observations = 0
        total_persisted = 0
        total_parse_errors = 0
        total_unresolved = 0
        for result in results:
            unresolved = getattr(result, "identity_unresolved", None)
            if unresolved is None:
                unresolved = _unresolved_count(store, result.file_hash)
            record = {
                "file_hash": result.file_hash,
                "requested_date": result.requested_date.isoformat(),
                "internal_date": (
                    result.internal_date.isoformat() if result.internal_date else None
                ),
                "observations": result.observations,
                "rows_persisted": result.rows_persisted,
                "parse_errors": result.parse_errors,
                "identity_unresolved": unresolved,
                "skipped_duplicate": result.skipped_duplicate,
                "quarantined": result.quarantined,
            }
            rows.append(record)
            total_observations += result.observations
            total_persisted += result.rows_persisted
            total_parse_errors += result.parse_errors
            total_unresolved += unresolved
            partial = partial or bool(
                result.parse_errors or unresolved or result.quarantined
            )

        if not results:
            partial = True
        coverage = PITCoverageReporter(store).build().as_dict()
        payload = {
            "schema_version": 1,
            "operation": "local_eod_ingestion",
            "exchange": exchange,
            "source_id": source_id,
            "license_tag_recorded": args.license_tag.strip(),
            "operator_authorized_use_attested": True,
            "license_validation": "NOT_INDEPENDENTLY_PERFORMED",
            "source_permission_registry_check": "PASSED",
            "permission_use": permission_use.value,
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "source_grade": "UNVERIFIED_OR_CONSERVATIVE_LAG",
            "calendar_validation": "NOT_PERFORMED",
            "network_access": "NOT_USED",
            "requested_range": {
                "start": args.start_date.isoformat(),
                "end": args.end_date.isoformat(),
            },
            "files_seen": len(results),
            "observations": total_observations,
            "rows_persisted": total_persisted,
            "parse_errors": total_parse_errors,
            "identity_unresolved": total_unresolved,
            "status": "PARTIAL_OR_REVIEW_REQUIRED" if partial else "INGESTED",
            "files": rows,
            "coverage": coverage,
            "warning": (
                "Ingestion is not evidence of complete exchange-session coverage, "
                "legal entitlement, verified public availability, a production "
                "security master, or forecast eligibility. Source registry entries "
                "are reviewer-maintained audit records, not independent legal validation."
            ),
        }
        _write_json(args.output, payload)
        return 2 if partial else 0
    finally:
        store.close()


def _read_store(args: argparse.Namespace) -> int:
    if not (args.store_dir / "pit.duckdb").exists():
        raise ValueError(f"PIT store does not exist: {args.store_dir}")
    store = PersistentPITStore(args.store_dir)
    try:
        if args.command == "coverage":
            payload = PITCoverageReporter(store).build().as_dict()
        else:
            payload = {
                "schema_version": 1,
                "ingestion_runs": store.list_ingestion_runs(source_id=args.source_id),
            }
        _write_json(args.output, payload)
        return 0
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "register-source":
            return _register_source(args)
        if args.command == "ingest-local":
            return _ingest_local(args)
        if args.command == "audit-coverage":
            return _audit_coverage(args)
        return _read_store(args)
    except Exception as exc:
        print(f"quant-m2-data: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
