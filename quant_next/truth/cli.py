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
from datetime import date
from pathlib import Path
from typing import Any

from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.coverage_report import PITCoverageReporter
from quant_next.truth.exchange_calendar import ExchangeCalendar
from quant_next.truth.identity_resolver import PITIdentityResolver
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.universe_instrument import PITInstrumentUniverseBuilder


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must use YYYY-MM-DD") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-data",
        description="Ingest operator-supplied NSE/BSE EOD files into the QUANT-M2 PIT store.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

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
        pipeline = CanonicalHistoricalPipeline(
            store=store,
            ingestion_engine=nse_engine,
            security_master=security_master,
            universe_builder=universe_builder,
            bse_provider=bse_provider,
        )

        if exchange == "NSE":
            results = pipeline.ingest_nse_directory(
                args.directory, args.start_date, args.end_date, source_id=source_id
            )
        else:
            results = pipeline.ingest_bse_directory(
                args.directory, args.start_date, args.end_date, source_id=source_id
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
            "license_validation": "NOT_PERFORMED",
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
                "licence clearance, verified public availability, a production "
                "security master, or forecast eligibility."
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
        if args.command == "ingest-local":
            return _ingest_local(args)
        return _read_store(args)
    except Exception as exc:
        print(f"quant-m2-data: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
