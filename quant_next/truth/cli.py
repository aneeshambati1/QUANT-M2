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
import hashlib
from uuid import UUID

from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.coverage_report import CoverageGrade, PITCoverageReporter
from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar
from quant_next.truth.corporate_actions_v2 import ExtendedCAType, ExtendedCorporateAction
from quant_next.truth.historical_materializer import CanonicalHistoricalFeatureMaterializer
from quant_next.truth.pit_feature_store import PITFeatureStore
from quant_next.truth.pit_model import TemporalMode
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
    ingest.add_argument("--publication-evidence-csv", type=Path,
                        help="CSV with trade_date,public_available_at; archived and linked by SHA-256")
    ingest.add_argument("--output", type=Path)

    ca_ingest = commands.add_parser(
        "ingest-corporate-actions",
        help="append source-attributed corporate-action revisions from an operator-supplied JSON file",
    )
    ca_ingest.add_argument("--store-dir", type=Path, required=True)
    ca_ingest.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    ca_ingest.add_argument("--source-id", required=True)
    ca_ingest.add_argument("--actions-json", type=Path, required=True)
    ca_ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    ca_ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse), required=True)
    ca_ingest.add_argument("--output", type=Path)

    materialize = commands.add_parser(
        "materialize-features",
        help="build source-authorized PIT adjusted bars and one-session features for one instrument",
    )
    materialize.add_argument("--store-dir", type=Path, required=True)
    materialize.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    materialize.add_argument("--instrument-id", required=True)
    materialize.add_argument("--series", default="EQ")
    materialize.add_argument("--currency", default="INR")
    materialize.add_argument("--start-date", type=_iso_date, required=True)
    materialize.add_argument("--as-of-date", type=_iso_date, required=True)
    materialize.add_argument("--decision-cutoff", type=_iso_datetime, required=True)
    materialize.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    materialize.add_argument("--mode", choices=tuple(x.value for x in TemporalMode),
                             default=TemporalMode.HISTORICAL_PUBLIC.value)
    materialize.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                             default=SourceUse.BACKTEST.value)
    materialize.add_argument("--calendar-holidays-csv", type=Path, required=True)
    materialize.add_argument("--calendar-date-column", default="holiday_date")
    materialize.add_argument("--calendar-source-id", required=True)
    materialize.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                             default=CalendarGrade.VERIFIED_OFFICIAL.value)
    materialize.add_argument("--allow-incomplete-session-calendar", action="store_true",
                              help="exploratory only; skips verified calendar and consecutive-session checks")
    materialize.add_argument("--output", type=Path)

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


def _read_publication_evidence_csv(path: Path) -> dict[date, datetime]:
    """Read one explicitly supplied publisher timestamp for each session date."""
    if not path.exists() or not path.is_file():
        raise ValueError(f"publication evidence CSV does not exist: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("publication evidence CSV must have a header")
        columns = {name.strip().lower(): name for name in reader.fieldnames}
        if not {"trade_date", "public_available_at"}.issubset(columns):
            raise ValueError("publication evidence CSV requires trade_date,public_available_at columns")
        result = {}
        for line, row in enumerate(reader, start=2):
            try:
                day = date.fromisoformat((row.get(columns["trade_date"]) or "").strip())
                published = _iso_datetime((row.get(columns["public_available_at"]) or "").strip())
            except Exception as exc:
                raise ValueError(f"invalid publication evidence at CSV line {line}: {exc}") from exc
            if published.date() < day:
                raise ValueError(f"publication timestamp precedes trade date at CSV line {line}")
            if day in result:
                raise ValueError(f"duplicate publication evidence for {day}")
            result[day] = published
    if not result:
        raise ValueError("publication evidence CSV contains no rows")
    return result


def _ingest_corporate_actions(args: argparse.Namespace) -> int:
    if not args.actions_json.exists() or not args.actions_json.is_file():
        raise ValueError(f"corporate-action JSON file does not exist: {args.actions_json}")
    raw = args.actions_json.read_bytes()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("corporate-action input must be UTF-8 JSON") from exc
    if not isinstance(payload, list) or not payload:
        raise ValueError("corporate-action JSON must contain a non-empty array")
    evidence_hash = hashlib.sha256(raw).hexdigest()

    def parse_day(value, field):
        if value is None:
            return None
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} must use YYYY-MM-DD or be null") from exc

    def parse_time(value, field):
        if value is None:
            return None
        return _iso_datetime(value)

    from decimal import Decimal
    actions = []
    for index, row in enumerate(payload):
        if not isinstance(row, dict):
            raise ValueError(f"corporate-action array item {index} must be an object")
        actions.append(ExtendedCorporateAction(
            action_id=row["action_id"],
            instrument_id=row["instrument_id"],
            issuer_id=row.get("issuer_id"),
            action_type=ExtendedCAType(row["action_type"]),
            announced_at=parse_time(row.get("announced_at"), "announced_at"),
            public_available_at=parse_time(row.get("public_available_at"), "public_available_at"),
            system_ingested_at=parse_time(row.get("system_ingested_at"), "system_ingested_at"),
            ex_date=parse_day(row.get("ex_date"), "ex_date"),
            record_date=parse_day(row.get("record_date"), "record_date"),
            effective_date=parse_day(row.get("effective_date"), "effective_date"),
            ratio_numerator=int(row.get("ratio_numerator", 1)),
            ratio_denominator=int(row.get("ratio_denominator", 1)),
            cash_amount_per_share=Decimal(str(row.get("cash_amount_per_share", "0"))),
            rights_subscription_price=(
                Decimal(str(row["rights_subscription_price"]))
                if row.get("rights_subscription_price") is not None else None
            ),
            rights_ratio=row.get("rights_ratio"),
            demerger_allocation_pct=(
                Decimal(str(row["demerger_allocation_pct"]))
                if row.get("demerger_allocation_pct") is not None else None
            ),
            successor_isin=row.get("successor_isin"),
            successor_instrument_id=row.get("successor_instrument_id"),
            predecessor_instrument_id=row.get("predecessor_instrument_id"),
            source_url=row.get("source_url"),
            source_hash=row.get("source_hash") or evidence_hash,
            revision_id=row.get("revision_id", ""),
            description=row.get("description", ""),
            revision_number=int(row.get("revision_number", 1)),
            source_id=args.source_id,
            availability_uncertain=bool(row.get("availability_uncertain", False)),
        ))

    store = PersistentPITStore(args.store_dir)
    try:
        store.store_raw_file(
            raw, args.source_id, args.actions_json.name,
            license_tag="OPERATOR_SUPPLIED_CA_EVIDENCE",
            acquired_method="operator_supplied_local",
        )
        security_master = PITSecurityMaster(store)
        calendar = ExchangeCalendar(exchange=args.exchange)
        universe = PITInstrumentUniverseBuilder(security_master, calendar)
        nse = NSEIngestionEngine(pit_store=store, provider=NSEBhavcopyProvider(),
                                 identity_resolver=PITIdentityResolver(store=store))
        pipeline = CanonicalHistoricalPipeline(
            store, nse, security_master, universe, SourceRegistry(store),
            bse_provider=BSEBhavcopyProvider(),
        )
        revisions = pipeline.ingest_corporate_actions(
            actions, args.source_id,
            permission_cutoff=args.permission_cutoff,
            use=SourceUse(args.use),
        )
        _write_json(args.output, {
            "operation": "ingest_corporate_actions",
            "source_id": args.source_id,
            "input_sha256": evidence_hash,
            "revisions_persisted": len(revisions),
            "revision_ids": list(revisions),
            "permission_use": args.use,
            "source_registry_check": "PASSED",
            "legal_or_source_validation": "NOT_INDEPENDENTLY_PERFORMED",
        })
        return 0
    finally:
        store.close()


def _materialize_features(args: argparse.Namespace) -> int:
    if not (args.store_dir / "pit.duckdb").exists():
        raise ValueError(f"PIT store does not exist: {args.store_dir}")
    if args.as_of_date < args.start_date:
        raise ValueError("--as-of-date must be on or after --start-date")
    try:
        instrument_id = UUID(args.instrument_id)
    except ValueError as exc:
        raise ValueError("--instrument-id must be a canonical UUID") from exc

    store = PersistentPITStore(args.store_dir)
    try:
        calendar = ExchangeCalendar(exchange=args.exchange)
        calendar_sha = calendar.load_holiday_csv(
            args.calendar_holidays_csv,
            date_column=args.calendar_date_column,
            source_id=args.calendar_source_id,
            grade=CalendarGrade(args.calendar_grade),
            note="Operator-supplied exchange holiday calendar; grade is an attestation.",
        )
        security_master = PITSecurityMaster(store)
        universe = PITInstrumentUniverseBuilder(security_master, calendar)
        nse = NSEIngestionEngine(
            pit_store=store,
            provider=NSEBhavcopyProvider(),
            identity_resolver=PITIdentityResolver(store=store),
        )
        pipeline = CanonicalHistoricalPipeline(
            store, nse, security_master, universe, SourceRegistry(store),
            bse_provider=BSEBhavcopyProvider(),
        )
        materializer = CanonicalHistoricalFeatureMaterializer(
            pipeline,
            calendar,
            feature_store=PITFeatureStore(store),
            currency=args.currency,
            require_complete_sessions=not args.allow_incomplete_session_calendar,
        )
        result = materializer.materialize_session(
            instrument_id,
            args.start_date,
            args.as_of_date,
            args.decision_cutoff,
            permission_cutoff=args.permission_cutoff,
            use=SourceUse(args.use),
            mode=TemporalMode(args.mode),
            series=(args.series,),
            persist=True,
        )
        _write_json(args.output, {
            "schema_version": 1,
            "operation": "canonical_pit_feature_materialization",
            "instrument_id": str(result.instrument_id),
            "as_of_date": result.as_of_date.isoformat(),
            "decision_cutoff": result.decision_cutoff.isoformat(),
            "temporal_mode": result.mode.value,
            "raw_bar_count": result.raw_bar_count,
            "adjusted_bar_count": len(result.adjusted_bars),
            "feature_snapshots": [
                {
                    "feature_name": item.feature_name,
                    "value": str(item.value),
                    "unit": item.unit,
                    "feature_version": item.feature_version,
                    "input_snapshot_id": item.input_snapshot_id,
                    "effective_at": item.effective_at.isoformat(),
                    "public_available_at": (
                        item.public_available_at.isoformat() if item.public_available_at else None
                    ),
                    "availability_uncertain": item.availability_uncertain,
                }
                for item in result.feature_snapshots
            ],
            "adjustment_basis_id": result.adjustment_basis_id,
            "corporate_action_revisions": list(result.corporate_action_revisions),
            "source_ids": list(result.source_ids),
            "source_hashes": list(result.source_hashes),
            "calendar_grade": result.calendar_grade,
            "calendar_file_sha256": calendar_sha,
            "feature_store": "APPENDED",
            "forecast_training": "NOT_PERFORMED",
            "benchmark_or_tax_materialization": "NOT_PERFORMED",
        })
        return 0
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
        availability_evidence_by_date = None
        availability_evidence_sha256 = None
        if args.publication_evidence_csv is not None:
            availability_evidence_by_date_raw = _read_publication_evidence_csv(
                args.publication_evidence_csv
            )
            evidence_bytes = args.publication_evidence_csv.read_bytes()
            availability_evidence_sha256 = store.store_raw_file(
                evidence_bytes,
                f"{source_id}_publication_evidence",
                args.publication_evidence_csv.name,
                license_tag="OPERATOR_ATTESTED_PUBLICATION_EVIDENCE",
                acquired_method="operator_supplied_local_evidence",
            )
            availability_evidence_by_date = {
                day: (published_at, availability_evidence_sha256)
                for day, published_at in availability_evidence_by_date_raw.items()
            }
            outside = [
                day.isoformat() for day in availability_evidence_by_date
                if not args.start_date <= day <= args.end_date
            ]
            if outside:
                raise ValueError(
                    "publication evidence contains dates outside the requested range: "
                    + ", ".join(outside[:5])
                )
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
                availability_evidence_by_date=availability_evidence_by_date,
            )
        else:
            results = pipeline.ingest_bse_directory(
                args.directory, args.start_date, args.end_date,
                source_id=source_id, permission_cutoff=args.permission_cutoff,
                use=permission_use,
                availability_evidence_by_date=availability_evidence_by_date,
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
                "availability_uncertain": result.requested_date not in (availability_evidence_by_date or {}),
                "availability_evidence_sha256": (
                    availability_evidence_sha256
                    if result.requested_date in (availability_evidence_by_date or {}) else None
                ),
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
            "publication_evidence_sha256": availability_evidence_sha256,
            "publication_evidence_dates": len(availability_evidence_by_date or {}),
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
        if args.command == "ingest-corporate-actions":
            return _ingest_corporate_actions(args)
        if args.command == "materialize-features":
            return _materialize_features(args)
        if args.command == "audit-coverage":
            return _audit_coverage(args)
        return _read_store(args)
    except Exception as exc:
        print(f"quant-m2-data: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
