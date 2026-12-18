"""Operator CLI for PIT data ingestion, feature preparation and forecast research.

The CLI can download optional public NSE daily reports, archive operator-supplied
NSE/BSE files, materialize PIT features, fit/evaluate frozen forecasts, and
build forecast objects from stored feature revisions. It never certifies data
rights, promotes source grades, manufactures missing market inputs or routes
live orders; unresolved source and identity records remain fail-closed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone, time as dt_time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
import csv
import re
import hashlib
import math
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.coverage_report import CoverageGrade, PITCoverageReporter
from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar
from quant_next.truth.corporate_actions_v2 import ExtendedCAType, ExtendedCorporateAction
from quant_next.truth.historical_materializer import CanonicalHistoricalFeatureMaterializer
from quant_next.truth.feature_engineering import PITFeatureEngineeringConfig
from quant_next.evaluation.pit_dataset import PITTrainingDatasetBuilder
from quant_next.evaluation.pit_linear_baseline import PITTrainingExample, PITLinearRidgeConfig
from quant_next.evaluation.pit_distributional_forecaster import (
    PITCalibrationApproval,
    PITDistributionalConfig,
    PITDistributionalForecaster,
)
from quant_next.evaluation.pit_feature_forecast_builder import (
    PITFeatureForecastBuilder,
    PITFeatureForecastRequest,
    forecast_to_paper_bundle_dict,
)
from quant_next.discovery.forecast import DurationDistribution, ForecastDataGrade
from quant_next.truth.pit_feature_store import PITFeatureStore
from quant_next.portfolio.scenario_generation import HistoricalReturnObservation, PITHistoricalReturnPanel
from quant_next.truth.pit_model import PITRevision, TemporalMode, make_revision_id
from quant_next.paper.market_restrictions import parse_normalized_market_restrictions_csv_by_session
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
from quant_next.truth.providers.nse_downloader import NSEArchiveDownloader
from quant_next.truth.providers.bse_downloader import BSEUDiffArchiveDownloader
from quant_next.truth.universe_instrument import PITInstrumentUniverseBuilder, PITUniverseDataGrade
from quant_next.discovery.runner import run_pit_discovery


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


    download_nse = commands.add_parser(
        "download-nse-range",
        help="download official NSE daily bhavcopy archives for explicit exchange sessions",
    )
    download_nse.add_argument("--start-date", type=_iso_date, required=True)
    download_nse.add_argument("--end-date", type=_iso_date, required=True)
    download_nse.add_argument("--directory", type=Path, required=True)
    download_nse.add_argument("--store-dir", type=Path, required=True,
                              help="PIT store containing reviewed data and calendar source permissions")
    download_nse.add_argument("--source-id", default="nse:cm:public_reports:udiff_bhavcopy",
                              help="exact registered source ID for this public-report product")
    download_nse.add_argument("--permission-cutoff", type=_iso_datetime, required=True,
                              help="timezone-aware cutoff at which reviewed permissions must already be knowable")
    download_nse.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                              default=SourceUse.BACKTEST.value)
    download_nse.add_argument("--calendar-sessions-csv", type=Path, required=True,
                              help="CSV of actual exchange sessions, including special weekend sessions")
    download_nse.add_argument("--calendar-sessions-date-column", default="session_date")
    download_nse.add_argument("--calendar-source-id", required=True)
    download_nse.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                              default=CalendarGrade.VERIFIED_OFFICIAL.value)
    download_nse.add_argument("--delay-seconds", type=float, default=1.5)
    download_nse.add_argument("--max-retries", type=int, default=3)
    download_nse.add_argument("--timeout-seconds", type=int, default=30)
    download_nse.add_argument("--confirm-public-report-use", action="store_true",
                              help="attest that this download is within the terms for the selected public reports")
    download_nse.add_argument("--output", type=Path)

    download_bse = commands.add_parser(
        "download-bse-range",
        help="download official BSE UDiFF equity bhavcopy files for explicit exchange sessions",
    )
    download_bse.add_argument("--start-date", type=_iso_date, required=True)
    download_bse.add_argument("--end-date", type=_iso_date, required=True)
    download_bse.add_argument("--directory", type=Path, required=True)
    download_bse.add_argument("--store-dir", type=Path, required=True,
                              help="PIT store containing reviewed BSE data and calendar permissions")
    download_bse.add_argument("--source-id", default="bse:cm:public_reports:udiff_bhavcopy",
                              help="exact registered source ID for this BSE public-report product")
    download_bse.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    download_bse.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                              default=SourceUse.BACKTEST.value)
    download_bse.add_argument("--calendar-sessions-csv", type=Path, required=True,
                              help="CSV of actual BSE exchange sessions, including special sessions")
    download_bse.add_argument("--calendar-sessions-date-column", default="session_date")
    download_bse.add_argument("--calendar-source-id", required=True)
    download_bse.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                              default=CalendarGrade.VERIFIED_OFFICIAL.value)
    download_bse.add_argument("--delay-seconds", type=float, default=1.5)
    download_bse.add_argument("--max-retries", type=int, default=3)
    download_bse.add_argument("--timeout-seconds", type=int, default=30)
    download_bse.add_argument("--confirm-public-report-use", action="store_true",
                              help="attest that the intended download/use is within applicable BSE terms")
    download_bse.add_argument("--output", type=Path)

    ingest = commands.add_parser(
        "ingest-local",
        help="archive and ingest local NSE/BSE CSV files (no network download)",
    )
    ingest.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    ingest.add_argument("--directory", type=Path, required=True)
    ingest.add_argument("--start-date", type=_iso_date, required=True)
    ingest.add_argument("--end-date", type=_iso_date, required=True)
    ingest.add_argument("--store-dir", type=Path, required=True)
    ingest.add_argument("--source-id",
                        help="registered source ID; defaults to nse_bhavcopy or bse_bhavcopy")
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

    master_ingest = commands.add_parser(
        "ingest-security-master",
        help="append dated issuer/instrument security-master rows from a source-authorized CSV",
    )
    master_ingest.add_argument("--store-dir", type=Path, required=True)
    master_ingest.add_argument("--security-master-csv", type=Path, required=True)
    master_ingest.add_argument("--source-id", required=True)
    master_ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    master_ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                               default=SourceUse.BACKTEST.value)
    master_ingest.add_argument("--license-tag", default="OPERATOR_SUPPLIED_REQUIRES_REVIEW")
    master_ingest.add_argument("--confirm-authorized-use", action="store_true",
                               help="attest entitlement to use the supplied security-master file; this does not grant rights")
    master_ingest.add_argument("--output", type=Path)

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

    restrictions_ingest = commands.add_parser(
        "ingest-market-restrictions",
        help="append source-authorized, effective-dated buy/sell restrictions and price bands from normalized CSV",
    )
    restrictions_ingest.add_argument("--store-dir", type=Path, required=True)
    restrictions_ingest.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    restrictions_ingest.add_argument("--restrictions-csv", type=Path, required=True)
    restrictions_ingest.add_argument("--source-id", required=True)
    restrictions_ingest.add_argument("--start-date", type=_iso_date, required=True)
    restrictions_ingest.add_argument("--end-date", type=_iso_date, required=True)
    restrictions_ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    restrictions_ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                                     default=SourceUse.BACKTEST.value)
    restrictions_ingest.add_argument("--confirm-authorized-use", action="store_true")
    restrictions_ingest.add_argument("--output", type=Path)

    sector_ingest = commands.add_parser(
        "ingest-sector-classifications",
        help="append source-authorized PIT issuer-sector revisions from normalized CSV",
    )
    sector_ingest.add_argument("--store-dir", type=Path, required=True)
    sector_ingest.add_argument("--classifications-csv", type=Path, required=True)
    sector_ingest.add_argument("--source-id", required=True)
    sector_ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    sector_ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                               default=SourceUse.BACKTEST.value)
    sector_ingest.add_argument("--license-tag", default="OPERATOR_SUPPLIED_SECTOR_EVIDENCE")
    sector_ingest.add_argument("--confirm-authorized-use", action="store_true")
    sector_ingest.add_argument("--output", type=Path)

    quote_ingest = commands.add_parser(
        "ingest-historical-quotes",
        help="append source-authorized, timestamped best-bid/ask quote snapshots for PIT instruments",
    )
    quote_ingest.add_argument("--store-dir", type=Path, required=True)
    quote_ingest.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    quote_ingest.add_argument("--quotes-csv", type=Path, required=True)
    quote_ingest.add_argument("--source-id", required=True)
    quote_ingest.add_argument("--adv-source-id",
                              help="separately reviewed source ID for optional average_daily_volume values")
    quote_ingest.add_argument("--start-date", type=_iso_date, required=True)
    quote_ingest.add_argument("--end-date", type=_iso_date, required=True)
    quote_ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    quote_ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                              default=SourceUse.BACKTEST.value)
    quote_ingest.add_argument("--license-tag", default="OPERATOR_SUPPLIED_HISTORICAL_QUOTES")
    quote_ingest.add_argument("--confirm-authorized-use", action="store_true")
    quote_ingest.add_argument("--output", type=Path)

    return_panel_ingest = commands.add_parser(
        "ingest-pit-return-panel",
        help="ingest a complete, permission-gated aligned return grid plus a separate cash-return series",
    )
    return_panel_ingest.add_argument("--store-dir", type=Path, required=True)
    return_panel_ingest.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    return_panel_ingest.add_argument("--instrument-ids-file", type=Path, required=True)
    return_panel_ingest.add_argument("--returns-csv", type=Path, required=True)
    return_panel_ingest.add_argument("--cash-returns-csv", type=Path, required=True)
    return_panel_ingest.add_argument("--return-source-id", required=True)
    return_panel_ingest.add_argument("--cash-source-id", required=True)
    return_panel_ingest.add_argument("--start-date", type=_iso_date, required=True)
    return_panel_ingest.add_argument("--end-date", type=_iso_date, required=True)
    return_panel_ingest.add_argument("--calendar-sessions-csv", type=Path, required=True,
                                     help="complete official exchange-session calendar for the requested period")
    return_panel_ingest.add_argument("--calendar-sessions-date-column", default="session_date")
    return_panel_ingest.add_argument("--calendar-source-id", required=True)
    return_panel_ingest.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                                     default=CalendarGrade.VERIFIED_OFFICIAL.value)
    return_panel_ingest.add_argument("--cutoff-at", type=_iso_datetime, required=True)
    return_panel_ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    return_panel_ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                                     default=SourceUse.BACKTEST.value)
    return_panel_ingest.add_argument("--confirm-authorized-use", action="store_true")
    return_panel_ingest.add_argument("--output", type=Path, required=True)

    benchmark_ingest = commands.add_parser(
        "ingest-benchmark-returns",
        help="import source-authorized daily Nifty 500 TRI or investable-universe benchmark returns",
    )
    benchmark_ingest.add_argument("--store-dir", type=Path, required=True)
    benchmark_ingest.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    benchmark_ingest.add_argument("--benchmark-kind", choices=("nifty_500_tri", "investable_universe"), required=True)
    benchmark_ingest.add_argument("--benchmark-csv", type=Path, required=True)
    benchmark_ingest.add_argument("--source-id", required=True)
    benchmark_ingest.add_argument("--start-date", type=_iso_date, required=True)
    benchmark_ingest.add_argument("--end-date", type=_iso_date, required=True)
    benchmark_ingest.add_argument("--calendar-sessions-csv", type=Path, required=True)
    benchmark_ingest.add_argument("--calendar-sessions-date-column", default="session_date")
    benchmark_ingest.add_argument("--calendar-source-id", required=True)
    benchmark_ingest.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                                   default=CalendarGrade.VERIFIED_OFFICIAL.value)
    benchmark_ingest.add_argument("--cutoff-at", type=_iso_datetime, required=True)
    benchmark_ingest.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    benchmark_ingest.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                                  default=SourceUse.BACKTEST.value)
    benchmark_ingest.add_argument("--confirm-authorized-use", action="store_true")
    benchmark_ingest.add_argument("--output", type=Path, required=True)

    enrich_market_input = commands.add_parser(
        "enrich-pit-market-input",
        help="attach source-authorized PIT market restrictions and issuer sectors to a new session market-input JSON",
    )
    enrich_market_input.add_argument("--store-dir", type=Path, required=True)
    enrich_market_input.add_argument("--market-input", type=Path, required=True)
    enrich_market_input.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    enrich_market_input.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                                     default=SourceUse.BACKTEST.value)
    enrich_market_input.add_argument("--return-panel-json", type=Path,
                                     help="optional output of ingest-pit-return-panel; must be aligned to the exact decision cutoff and quote universe")
    enrich_market_input.add_argument("--nifty-500-tri-source-id",
                                     help="registered benchmark_tri source ID for NIFTY 500 TRI")
    enrich_market_input.add_argument("--investable-universe-source-id",
                                     help="registered universe_benchmark source ID for the predeclared investable-universe benchmark")
    enrich_market_input.add_argument("--output", type=Path, required=True,
                                     help="new file; existing output is never overwritten")

    discovery = commands.add_parser(
        "run-pit-discovery",
        help="build a source-authorized PIT universe, run discovery families, and attach routing to a canonical market-input file",
    )
    discovery.add_argument("--store-dir", type=Path, required=True)
    discovery.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    discovery.add_argument("--start-date", type=_iso_date, required=True)
    discovery.add_argument("--as-of-date", type=_iso_date, required=True)
    discovery.add_argument("--knowledge-cutoff", type=_iso_datetime, required=True)
    discovery.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    discovery.add_argument("--series", default="EQ", help="comma-separated PIT listing series, e.g. EQ")
    discovery.add_argument("--currency", default="INR")
    discovery.add_argument("--mode", choices=tuple(x.value for x in TemporalMode),
                           default=TemporalMode.HISTORICAL_PUBLIC.value)
    discovery.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                           default=SourceUse.BACKTEST.value)
    discovery.add_argument("--minimum-listing-sessions", type=int, default=1)
    discovery.add_argument("--families", default="all",
                           help="comma-separated family names or all: momentum_cross_sectional,reversal_cross_sectional,sector_rotation,volatility_timing")
    discovery.add_argument("--calendar-sessions-csv", type=Path, required=True,
                           help="explicit exchange-session CSV; strict VERIFIED_OFFICIAL calendar required")
    discovery.add_argument("--calendar-sessions-date-column", default="session_date")
    discovery.add_argument("--calendar-source-id", required=True,
                           help="source registered for exchange_calendar in SourceRegistry")
    discovery.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                           default=CalendarGrade.VERIFIED_OFFICIAL.value)
    discovery.add_argument("--security-master-data-type", default="security_master",
                           help="SourceRegistry data type for selected security-master revisions")
    discovery.add_argument("--issuer-master-data-type", default="issuer_master",
                           help="SourceRegistry data type for issuer/sector revisions when sector_rotation is selected")
    discovery.add_argument("--market-input", type=Path, required=True,
                           help="source-backed paper_session_market_inputs JSON for this exact decision session")
    discovery.add_argument("--output", type=Path, required=True,
                           help="new routed market-input JSON; the original market input is never overwritten")
    discovery.add_argument("--report-output", type=Path, required=True,
                           help="audit report JSON for this PIT discovery run")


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
    materialize.add_argument("--calendar-sessions-csv", type=Path,
                              help="CSV of actual exchange sessions; required for strict materialization")
    materialize.add_argument("--calendar-sessions-date-column", default="session_date")
    materialize.add_argument("--calendar-holidays-csv", type=Path,
                              help="weekday holiday list; exploratory only, cannot represent special sessions")
    materialize.add_argument("--calendar-date-column", default="holiday_date")
    materialize.add_argument("--calendar-source-id", required=True)
    materialize.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                             default=CalendarGrade.VERIFIED_OFFICIAL.value)
    materialize.add_argument("--allow-incomplete-session-calendar", action="store_true",
                              help="exploratory only; skips verified calendar and consecutive-session checks")
    materialize.add_argument("--output", type=Path)


    export_universe = commands.add_parser(
        "export-pit-universe",
        help="export a source-authorized historical instrument universe from the PIT security master",
    )
    export_universe.add_argument("--store-dir", type=Path, required=True)
    export_universe.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    export_universe.add_argument("--as-of-date", type=_iso_date, required=True)
    export_universe.add_argument("--knowledge-cutoff", type=_iso_datetime, required=True)
    export_universe.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    export_universe.add_argument("--mode", choices=tuple(x.value for x in TemporalMode),
                                 default=TemporalMode.HISTORICAL_PUBLIC.value)
    export_universe.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                                 default=SourceUse.BACKTEST.value)
    export_universe.add_argument("--allowed-series", default="EQ",
                                 help="comma-separated PIT security-master series, e.g. EQ or EQ,BE")
    export_universe.add_argument("--minimum-listing-sessions", type=int, default=1)
    export_universe.add_argument("--data-grade", choices=tuple(x.value for x in PITUniverseDataGrade),
                                 default=PITUniverseDataGrade.UNVERIFIED.value)
    export_universe.add_argument("--confirm-verified-exchange-universe", action="store_true",
                                 help="attest that evidence justifies VERIFIED_EXCHANGE; not independently verified")
    export_universe.add_argument("--calendar-sessions-csv", type=Path,
                                 help="CSV of actual exchange sessions; required in strict mode")
    export_universe.add_argument("--calendar-sessions-date-column", default="session_date")
    export_universe.add_argument("--calendar-holidays-csv", type=Path,
                                 help="weekday holiday list; exploratory only")
    export_universe.add_argument("--calendar-date-column", default="holiday_date")
    export_universe.add_argument("--calendar-source-id", required=True)
    export_universe.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                                 default=CalendarGrade.VERIFIED_OFFICIAL.value)
    export_universe.add_argument("--allow-incomplete-session-calendar", action="store_true")
    export_universe.add_argument("--output", type=Path, required=True,
                                 help="CSV with ordered instrument IDs and PIT security metadata")
    export_universe.add_argument("--report-output", type=Path,
                                 help="optional JSON report with permission revisions and exclusions")

    materialize_batch = commands.add_parser(
        "materialize-features-batch",
        help="materialize canonical PIT features for an explicit instrument-ID universe in one session",
    )
    materialize_batch.add_argument("--store-dir", type=Path, required=True)
    materialize_batch.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    materialize_batch.add_argument("--instrument-ids-file", type=Path, required=True,
                                   help="CSV containing a canonical instrument_id column")
    materialize_batch.add_argument("--series", default="EQ",
                                   help="comma-separated exchange series, e.g. EQ or EQ,BE")
    materialize_batch.add_argument("--currency", default="INR")
    materialize_batch.add_argument("--start-date", type=_iso_date, required=True)
    materialize_batch.add_argument("--as-of-date", type=_iso_date, required=True)
    materialize_batch.add_argument("--decision-cutoff", type=_iso_datetime, required=True)
    materialize_batch.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    materialize_batch.add_argument("--mode", choices=tuple(x.value for x in TemporalMode),
                                   default=TemporalMode.HISTORICAL_PUBLIC.value)
    materialize_batch.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                                   default=SourceUse.BACKTEST.value)
    materialize_batch.add_argument("--calendar-sessions-csv", type=Path,
                                   help="CSV of actual exchange sessions; required for strict materialization")
    materialize_batch.add_argument("--calendar-sessions-date-column", default="session_date")
    materialize_batch.add_argument("--calendar-holidays-csv", type=Path,
                                   help="weekday holiday list; exploratory only")
    materialize_batch.add_argument("--calendar-date-column", default="holiday_date")
    materialize_batch.add_argument("--calendar-source-id", required=True)
    materialize_batch.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                                   default=CalendarGrade.VERIFIED_OFFICIAL.value)
    materialize_batch.add_argument("--allow-incomplete-session-calendar", action="store_true",
                                   help="exploratory only; skips verified calendar and consecutive-session checks")
    materialize_batch.add_argument("--fail-fast", action="store_true",
                                   help="stop after the first instrument-level materialization failure")
    materialize_batch.add_argument("--output", type=Path)

    dataset = commands.add_parser(
        "build-pit-training-dataset",
        help="build source-authorized PIT features and matured forward labels for a supplied instrument universe",
    )
    dataset.add_argument("--store-dir", type=Path, required=True)
    dataset.add_argument("--exchange", choices=("NSE", "BSE"), required=True)
    dataset.add_argument("--instrument-ids-file", type=Path, required=True,
                         help="CSV with one canonical instrument_id column; must include delisted securities")
    dataset.add_argument("--series", default="EQ")
    dataset.add_argument("--currency", default="INR")
    dataset.add_argument("--start-date", type=_iso_date, required=True)
    dataset.add_argument("--dataset-cutoff", type=_iso_date, required=True,
                         help="last exchange session whose labels are fully known")
    dataset.add_argument("--training-knowledge-cutoff", type=_iso_datetime, required=True)
    dataset.add_argument("--session-cutoff-time", default="23:59:00",
                         help="Asia/Kolkata time at which daily feature information is deemed available")
    dataset.add_argument("--horizon-sessions", type=int, choices=(21, 63, 126, 189, 252, 378), required=True)
    dataset.add_argument("--sample-stride-sessions", type=int)
    dataset.add_argument("--permission-cutoff", type=_iso_datetime, required=True)
    dataset.add_argument("--mode", choices=tuple(x.value for x in TemporalMode),
                         default=TemporalMode.HISTORICAL_PUBLIC.value)
    dataset.add_argument("--use", choices=tuple(x.value for x in SourceUse),
                         default=SourceUse.BACKTEST.value)
    dataset.add_argument("--calendar-sessions-csv", type=Path,
                         help="CSV of actual exchange sessions; required for strict dataset builds")
    dataset.add_argument("--calendar-sessions-date-column", default="session_date")
    dataset.add_argument("--calendar-holidays-csv", type=Path,
                         help="weekday holiday list; exploratory only, cannot represent special sessions")
    dataset.add_argument("--calendar-date-column", default="holiday_date")
    dataset.add_argument("--calendar-source-id", required=True)
    dataset.add_argument("--calendar-grade", choices=tuple(x.value for x in CalendarGrade),
                         default=CalendarGrade.VERIFIED_OFFICIAL.value)
    dataset.add_argument("--allow-incomplete-session-calendar", action="store_true",
                         help="exploratory only; skips official-calendar and consecutive-session enforcement")
    dataset.add_argument("--persist-features", action="store_true",
                         help="append generated PIT feature revisions to the PIT store")
    dataset.add_argument("--output", type=Path, required=True)


    fit_forecaster = commands.add_parser(
        "fit-pit-forecaster",
        help="fit the frozen three-window PIT distributional forecaster from a verified dataset bundle",
    )
    fit_forecaster.add_argument("--dataset-json", type=Path, required=True)
    fit_forecaster.add_argument("--training-cutoff", type=_iso_date, required=True)
    fit_forecaster.add_argument("--evaluation-start", type=_iso_date, required=True)
    fit_forecaster.add_argument("--evaluation-cutoff", type=_iso_date, required=True)
    fit_forecaster.add_argument("--minimum-training-samples", type=int, default=30)
    fit_forecaster.add_argument("--minimum-residual-samples", type=int, default=100)
    fit_forecaster.add_argument("--minimum-evaluation-samples", type=int, default=100)
    fit_forecaster.add_argument("--ridge-alpha", default="1.0")
    fit_forecaster.add_argument("--nominal-interval-coverage", default="0.90")
    fit_forecaster.add_argument("--model-output", type=Path, required=True)
    fit_forecaster.add_argument("--report-output", type=Path, required=True)


    forecast_session = commands.add_parser(
        "forecast-pit-session",
        help="build deterministic distributional forecasts from stored PIT features for one session",
    )
    forecast_session.add_argument("--store-dir", type=Path, required=True)
    forecast_session.add_argument("--model-json", type=Path, required=True)
    forecast_session.add_argument("--request-json", type=Path, required=True,
                                  help="JSON containing one session and per-instrument duration/OOD/cost inputs")
    forecast_session.add_argument("--mode", choices=tuple(x.value for x in TemporalMode),
                                  default=TemporalMode.HISTORICAL_PUBLIC.value)
    forecast_session.add_argument("--approval-json", type=Path,
                                  help="optional independent reviewer attestation for the exact frozen model report")
    forecast_session.add_argument("--output", type=Path, required=True)

    walk_forward = commands.add_parser(
        "walk-forward-pit-forecaster",
        help="fit sequential expanding-window PIT forecasters from a predeclared split manifest",
    )
    walk_forward.add_argument("--dataset-json", type=Path, required=True)
    walk_forward.add_argument("--split-manifest-json", type=Path, required=True,
                              help="ordered JSON array of training_cutoff/evaluation_start/evaluation_cutoff windows")
    walk_forward.add_argument("--model-output-dir", type=Path, required=True)
    walk_forward.add_argument("--report-output", type=Path, required=True)
    walk_forward.add_argument("--minimum-training-samples", type=int, default=30)
    walk_forward.add_argument("--minimum-residual-samples", type=int, default=100)
    walk_forward.add_argument("--minimum-evaluation-samples", type=int, default=100)
    walk_forward.add_argument("--ridge-alpha", default="1.0")
    walk_forward.add_argument("--nominal-interval-coverage", default="0.90")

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
            availability_uncertain=bool(row.get("availability_uncertain", True)),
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




def _ingest_market_restrictions(args: argparse.Namespace) -> int:
    """Import a normalized, source-authorized restrictions CSV as immutable PIT revisions."""
    if not args.confirm_authorized_use:
        raise ValueError(
            "market-restriction import requires --confirm-authorized-use; "
            "the flag records an operator attestation and does not grant rights"
        )
    if not args.restrictions_csv.is_file():
        raise ValueError(f"market restriction CSV does not exist: {args.restrictions_csv}")
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    raw = args.restrictions_csv.read_bytes()
    records, digest = parse_normalized_market_restrictions_csv_by_session(raw)
    outside = sorted({
        trade_date for _, trade_date in records
        if not args.start_date <= trade_date <= args.end_date
    })
    if outside:
        raise ValueError(
            "market restriction CSV contains dates outside the requested range: "
            + ", ".join(day.isoformat() for day in outside[:10])
        )

    use = SourceUse(args.use)
    store = PersistentPITStore(args.store_dir)
    ingested_at = datetime.now(timezone.utc)
    try:
        authorization = SourceRegistry(store).authorize(
            args.source_id,
            "market_restrictions",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        store.con.execute("BEGIN TRANSACTION")
        try:
            archive_hash = store.store_raw_file(
                raw,
                args.source_id,
                args.restrictions_csv.name,
                license_tag="OPERATOR_SUPPLIED_MARKET_RESTRICTIONS",
                acquired_method="operator_supplied_local",
            )
            security_master = PITSecurityMaster(store)
            revision_ids = []
            skipped_existing = 0
            for (instrument_id, trade_date), item in sorted(
                records.items(), key=lambda pair: (pair[0][1], pair[0][0].hex)
            ):
                entity_key = f"{instrument_id}|{trade_date.isoformat()}"
                record_type = "market_execution_restrictions"
                existing = store.con.execute(
                    "SELECT revision_id FROM pit_revisions "
                    "WHERE entity_key=? AND record_type=? AND source_hash=? "
                    "ORDER BY revision_recorded_at DESC LIMIT 1",
                    [entity_key, record_type, digest],
                ).fetchone()
                if existing:
                    revision_ids.append(existing[0])
                    skipped_existing += 1
                    continue
                effective_from = datetime.combine(
                    trade_date, dt_time.min, tzinfo=ZoneInfo("Asia/Kolkata")
                )
                security = security_master.get_security(
                    str(instrument_id),
                    knowledge_cutoff=ingested_at,
                    effective_at=effective_from,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
                if security is None or security.exchange != args.exchange:
                    raise ValueError(
                        f"market restriction row {instrument_id}/{trade_date} "
                        f"does not resolve to a PIT {args.exchange} security at that session"
                    )
                previous = store.query_at(
                    entity_key,
                    record_type,
                    knowledge_cutoff=ingested_at,
                    effective_at=effective_from,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
                payload = {
                    "instrument_id": str(instrument_id),
                    "exchange": args.exchange,
                    "trade_date": trade_date.isoformat(),
                    "market_status": item.market_status,
                    "buy_allowed": item.buy_allowed,
                    "sell_allowed": item.sell_allowed,
                    "lower_price_band": str(item.lower_price_band) if item.lower_price_band is not None else None,
                    "upper_price_band": str(item.upper_price_band) if item.upper_price_band is not None else None,
                    "auction_only": item.auction_only,
                    "surveillance_code": item.surveillance_code,
                    "source_ref": item.source_ref,
                    "source_file_sha256": digest,
                    "public_available_at": item.public_available_at.isoformat(),
                    "source_system_ingested_at": item.system_ingested_at.isoformat(),
                    "local_system_ingested_at": ingested_at.isoformat(),
                    "permission_revision_id": authorization.revision_id,
                }
                revision_id = make_revision_id(
                    entity_key,
                    record_type,
                    digest,
                    ingested_at,
                    nonce=json.dumps(payload, sort_keys=True, separators=(",", ":")),
                )
                store.append_revision(PITRevision(
                    revision_id=revision_id,
                    entity_key=entity_key,
                    record_type=record_type,
                    payload=payload,
                    effective_from=effective_from,
                    public_available_at=item.public_available_at,
                    vendor_available_at=item.system_ingested_at,
                    system_ingested_at=ingested_at,
                    revision_recorded_at=ingested_at,
                    source_published_at=item.public_available_at,
                    source_timezone=str(item.public_available_at.tzinfo),
                    supersedes_revision_id=previous.revision_id if previous else None,
                    source_id=args.source_id,
                    source_hash=digest,
                    revision_reason="market_restriction_import",
                    availability_uncertain=False,
                ))
                revision_ids.append(revision_id)
            store.con.execute("COMMIT")
        except Exception:
            store.con.execute("ROLLBACK")
            raise
        _write_json(args.output, {
            "schema_version": 1,
            "operation": "pit_market_restriction_import",
            "exchange": args.exchange,
            "source_id": args.source_id,
            "permission_use": use.value,
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "source_permission_revision_id": authorization.revision_id,
            "archive_file_sha256": archive_hash,
            "input_file_sha256": digest,
            "rows_in_file": len(records),
            "revisions_persisted": len(records) - skipped_existing,
            "already_imported_rows": skipped_existing,
            "distinct_instruments": len({instrument_id for instrument_id, _ in records}),
            "distinct_sessions": len({trade_date for _, trade_date in records}),
            "revision_ids": revision_ids,
            "permission_attestation": "OPERATOR_CONFIRMED_NOT_INDEPENDENTLY_VERIFIED",
            "coverage_grade": "UNVERIFIED_REQUIRES_EXCHANGE_RECONCILIATION",
            "status": "IMPORTED_REQUIRES_SESSION_AND_COVERAGE_REVIEW",
        })
        return 0
    finally:
        store.close()


def _ingest_sector_classifications(args: argparse.Namespace) -> int:
    """Append reviewed effective-dated issuer sector classifications."""
    if not args.confirm_authorized_use:
        raise ValueError(
            "sector classification import requires --confirm-authorized-use; "
            "the flag records operator attestation but does not validate licence terms"
        )
    if not args.classifications_csv.is_file():
        raise ValueError(f"sector classification CSV does not exist: {args.classifications_csv}")
    raw = args.classifications_csv.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("sector classification CSV must be UTF-8") from exc
    reader = csv.DictReader(decoded.splitlines())
    if not reader.fieldnames:
        raise ValueError("sector classification CSV has no header")
    columns = {str(name).strip().lower(): name for name in reader.fieldnames if name}
    required = {"issuer_id", "legal_name", "sector", "effective_from"}
    missing = sorted(required - set(columns))
    if missing:
        raise ValueError(
            "sector classification CSV is missing required columns: " + ", ".join(missing)
        )

    def cell(row: dict[str, Any], field: str) -> str:
        name = columns.get(field)
        return (row.get(name) or "").strip() if name else ""

    rows = []
    seen = set()
    for line_number, row in enumerate(reader, start=2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"sector classification CSV row {line_number} is malformed")
        if not any((value or "").strip() for value in row.values()):
            continue
        issuer_id = cell(row, "issuer_id")
        legal_name = cell(row, "legal_name")
        sector = cell(row, "sector")
        effective_raw = cell(row, "effective_from")
        if not issuer_id or not legal_name or not sector or not effective_raw:
            raise ValueError(
                f"issuer_id, legal_name, sector and effective_from are required at CSV line {line_number}"
            )
        try:
            effective_from = date.fromisoformat(effective_raw)
        except ValueError as exc:
            raise ValueError(
                f"effective_from at CSV line {line_number} must use YYYY-MM-DD"
            ) from exc
        public_raw = cell(row, "public_available_at")
        public_available_at = _iso_datetime(public_raw) if public_raw else None
        uncertainty_raw = cell(row, "availability_uncertain").lower()
        if uncertainty_raw in {"", "true", "1", "yes"}:
            availability_uncertain = True
        elif uncertainty_raw in {"false", "0", "no"}:
            availability_uncertain = False
        else:
            raise ValueError(
                f"availability_uncertain at CSV line {line_number} must be true/false"
            )
        if public_available_at is None and not availability_uncertain:
            raise ValueError(
                f"sector CSV line {line_number} claims certain availability without public_available_at"
            )
        source_hash = cell(row, "source_hash") or digest
        if not re.fullmatch(r"[0-9a-f]{64}", source_hash):
            raise ValueError(
                f"source_hash at CSV line {line_number} must be lowercase SHA-256"
            )
        key = (issuer_id, effective_from)
        if key in seen:
            raise ValueError(
                f"duplicate issuer/effective_from sector classification at CSV line {line_number}"
            )
        seen.add(key)
        rows.append({
            "issuer_id": issuer_id,
            "legal_name": legal_name,
            "sector": sector,
            "effective_from": effective_from,
            "public_available_at": public_available_at,
            "availability_uncertain": availability_uncertain,
            "source_hash": source_hash,
        })
    if not rows:
        raise ValueError("sector classification CSV contains no records")

    use = SourceUse(args.use)
    store = PersistentPITStore(args.store_dir)
    ingested_at = datetime.now(timezone.utc)
    try:
        authorization = SourceRegistry(store).authorize(
            args.source_id,
            "sector_classification",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        store.con.execute("BEGIN TRANSACTION")
        try:
            archive_hash = store.store_raw_file(
                raw,
                args.source_id,
                args.classifications_csv.name,
                license_tag=args.license_tag,
                acquired_method="operator_supplied_local",
            )
            master = PITSecurityMaster(store)
            revision_ids = []
            skipped_existing = 0
            for row in rows:
                prior = store.con.execute(
                    "SELECT revision_id FROM pit_revisions WHERE entity_key=? "
                    "AND record_type='issuer_master' AND source_id=? AND source_hash=? "
                    "ORDER BY revision_recorded_at DESC LIMIT 1",
                    [row["issuer_id"], args.source_id, row["source_hash"]],
                ).fetchone()
                if prior:
                    revision_ids.append(prior[0])
                    skipped_existing += 1
                    continue
                master.register_issuer(
                    issuer_id=row["issuer_id"],
                    legal_name=row["legal_name"],
                    effective_from=row["effective_from"],
                    public_available_at=row["public_available_at"],
                    source_id=args.source_id,
                    sector=row["sector"],
                    system_ingested_at=ingested_at,
                    source_hash=row["source_hash"],
                    availability_uncertain=row["availability_uncertain"],
                )
                revision = store.con.execute(
                    "SELECT revision_id FROM pit_revisions WHERE entity_key=? "
                    "AND record_type='issuer_master' AND source_id=? AND source_hash=? "
                    "ORDER BY revision_recorded_at DESC LIMIT 1",
                    [row["issuer_id"], args.source_id, row["source_hash"]],
                ).fetchone()
                revision_ids.append(revision[0] if revision else None)
            store.con.execute("COMMIT")
        except Exception:
            store.con.execute("ROLLBACK")
            raise
        _write_json(args.output, {
            "schema_version": 1,
            "operation": "pit_sector_classification_import",
            "source_id": args.source_id,
            "permission_use": use.value,
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "source_permission_revision_id": authorization.revision_id,
            "archive_file_sha256": archive_hash,
            "input_file_sha256": digest,
            "rows_in_file": len(rows),
            "revisions_persisted": len(rows) - skipped_existing,
            "already_imported_rows": skipped_existing,
            "unique_issuers": len({row["issuer_id"] for row in rows}),
            "uncertain_availability_rows": sum(row["availability_uncertain"] for row in rows),
            "revision_ids": revision_ids,
            "status": "IMPORTED_REQUIRES_PIT_IDENTITY_AND_COVERAGE_REVIEW",
        })
        return 0
    finally:
        store.close()





def _ingest_historical_quotes(args: argparse.Namespace) -> int:
    """Import source-authorized, effective-time bid/ask quote snapshots."""
    if not args.confirm_authorized_use:
        raise ValueError(
            "historical quote import requires --confirm-authorized-use; "
            "the flag records an operator attestation and does not grant rights"
        )
    if not args.quotes_csv.is_file():
        raise ValueError(f"historical quote CSV does not exist: {args.quotes_csv}")
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    raw = args.quotes_csv.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("historical quote CSV must be UTF-8") from exc
    reader = csv.DictReader(decoded.splitlines())
    if not reader.fieldnames:
        raise ValueError("historical quote CSV has no header")
    columns = {str(name).strip().lower(): name for name in reader.fieldnames if name}
    required = {
        "instrument_id", "exchange", "symbol", "timestamp", "last_price",
        "bid", "ask", "volume", "volatility", "tick_size", "source_ref",
        "public_available_at", "system_ingested_at",
    }
    missing = sorted(required - set(columns))
    if missing:
        raise ValueError("historical quote CSV is missing required columns: " + ", ".join(missing))

    def cell(row: dict[str, Any], name: str) -> str:
        column = columns.get(name)
        return (row.get(column) or "").strip() if column else ""

    def decimal_cell(row: dict[str, Any], name: str, *, positive: bool = False) -> Decimal | None:
        value = cell(row, name)
        if not value:
            return None
        try:
            parsed = Decimal(value)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"{name} must be a finite decimal") from exc
        if not parsed.is_finite() or (positive and parsed <= 0):
            raise ValueError(f"{name} must be a finite {'positive ' if positive else ''}decimal")
        return parsed

    records = []
    seen = set()
    ist = ZoneInfo("Asia/Kolkata")
    for line_number, row in enumerate(reader, start=2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"historical quote CSV row {line_number} is malformed")
        if not any((value or "").strip() for value in row.values()):
            continue
        try:
            instrument_id = UUID(cell(row, "instrument_id"))
            exchange = cell(row, "exchange").upper()
            symbol = cell(row, "symbol").upper()
            timestamp = _iso_datetime(cell(row, "timestamp"))
            last_price = decimal_cell(row, "last_price", positive=True)
            bid = decimal_cell(row, "bid", positive=True)
            ask = decimal_cell(row, "ask", positive=True)
            volatility = decimal_cell(row, "volatility")
            tick_size = decimal_cell(row, "tick_size", positive=True)
            public_available_at = _iso_datetime(cell(row, "public_available_at"))
            vendor_available_at = _iso_datetime(cell(row, "system_ingested_at"))
            volume_raw = cell(row, "volume")
            volume = int(volume_raw)
            source_ref = cell(row, "source_ref")
        except (ValueError, TypeError, ArithmeticError) as exc:
            raise ValueError(f"invalid historical quote CSV row {line_number}: {exc}") from exc
        if exchange != args.exchange:
            raise ValueError(f"historical quote CSV row {line_number} exchange does not match {args.exchange}")
        if not symbol or not source_ref:
            raise ValueError(f"symbol and source_ref are required at quote CSV line {line_number}")
        if isinstance(volume, bool) or volume <= 0 or str(volume) != volume_raw:
            raise ValueError(f"volume at quote CSV line {line_number} must be a positive integer")
        if last_price is None or bid is None or ask is None or volatility is None or tick_size is None:
            raise ValueError(f"last_price/bid/ask/volatility/tick_size are required at quote CSV line {line_number}")
        if bid > ask:
            raise ValueError(f"crossed bid/ask quote at CSV line {line_number}")
        if volatility < 0:
            raise ValueError(f"volatility at quote CSV line {line_number} cannot be negative")
        for name, value in (("last_price", last_price), ("bid", bid), ("ask", ask)):
            if (value / tick_size) % Decimal("1") != 0:
                raise ValueError(f"{name} at quote CSV line {line_number} is not aligned to tick_size")
        quote_date = timestamp.astimezone(ist).date()
        if not args.start_date <= quote_date <= args.end_date:
            raise ValueError(f"quote timestamp at CSV line {line_number} is outside the requested date range")
        if public_available_at > args.permission_cutoff or vendor_available_at > args.permission_cutoff:
            raise ValueError(f"quote availability at CSV line {line_number} is later than --permission-cutoff")

        average_daily_volume = decimal_cell(row, "average_daily_volume", positive=True)
        bid_size = decimal_cell(row, "bid_size", positive=True)
        ask_size = decimal_cell(row, "ask_size", positive=True)
        if (bid_size is None) != (ask_size is None):
            raise ValueError(f"bid_size and ask_size must either both be present or both be absent at CSV line {line_number}")
        if average_daily_volume is not None and not args.adv_source_id:
            raise ValueError(
                f"average_daily_volume at CSV line {line_number} requires --adv-source-id "
                "with derived_volume_adv permission"
            )
        key = (instrument_id, timestamp)
        if key in seen:
            raise ValueError(f"duplicate quote snapshot for instrument/time at CSV line {line_number}")
        seen.add(key)
        records.append({
            "instrument_id": instrument_id,
            "exchange": exchange,
            "symbol": symbol,
            "timestamp": timestamp,
            "last_price": last_price,
            "bid": bid,
            "ask": ask,
            "volume": volume,
            "volatility": volatility,
            "tick_size": tick_size,
            "average_daily_volume": average_daily_volume,
            "bid_size": bid_size,
            "ask_size": ask_size,
            "source_ref": source_ref,
            "public_available_at": public_available_at,
            "vendor_available_at": vendor_available_at,
        })
    if not records:
        raise ValueError("historical quote CSV contains no records")

    use = SourceUse(args.use)
    store = PersistentPITStore(args.store_dir)
    ingested_at = datetime.now(timezone.utc)
    try:
        registry = SourceRegistry(store)
        quote_authorization = registry.authorize(
            args.source_id,
            "historical_quotes",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        adv_authorization = None
        if args.adv_source_id and any(row["average_daily_volume"] is not None for row in records):
            adv_authorization = registry.authorize(
                args.adv_source_id,
                "derived_volume_adv",
                use,
                knowledge_cutoff=args.permission_cutoff,
                effective_at=args.permission_cutoff,
                mode=TemporalMode.SYSTEM_REPLAY,
            )

        security_master = PITSecurityMaster(store)
        store.con.execute("BEGIN TRANSACTION")
        try:
            archive_hash = store.store_raw_file(
                raw,
                args.source_id,
                args.quotes_csv.name,
                license_tag=args.license_tag,
                acquired_method="operator_supplied_local",
            )
            revision_ids = []
            skipped_existing = 0
            for row in records:
                security = security_master.get_security(
                    str(row["instrument_id"]),
                    knowledge_cutoff=args.permission_cutoff,
                    effective_at=row["timestamp"],
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
                if security is None or security.exchange != args.exchange or security.symbol.upper() != row["symbol"]:
                    raise ValueError(
                        f"quote instrument/symbol/exchange does not match the PIT security master: "
                        f"{row['instrument_id']} {row['symbol']} {row['exchange']} at {row['timestamp'].isoformat()}"
                    )
                entity_key = str(row["instrument_id"])
                record_type = "historical_quote_snapshot"
                existing = store.con.execute(
                    "SELECT revision_id FROM pit_revisions WHERE entity_key=? AND record_type=? "
                    "AND source_id=? AND source_hash=? AND effective_from=? "
                    "ORDER BY revision_recorded_at DESC LIMIT 1",
                    [entity_key, record_type, args.source_id, digest, row["timestamp"]],
                ).fetchone()
                if existing:
                    revision_ids.append(existing[0])
                    skipped_existing += 1
                    continue
                payload = {
                    "instrument_id": str(row["instrument_id"]),
                    "exchange": row["exchange"],
                    "symbol": row["symbol"],
                    "timestamp": row["timestamp"].isoformat(),
                    "last_price": str(row["last_price"]),
                    "bid": str(row["bid"]),
                    "ask": str(row["ask"]),
                    "volume": row["volume"],
                    "volatility": str(row["volatility"]),
                    "tick_size": str(row["tick_size"]),
                    "average_daily_volume": str(row["average_daily_volume"]) if row["average_daily_volume"] is not None else None,
                    "bid_size": str(row["bid_size"]) if row["bid_size"] is not None else None,
                    "ask_size": str(row["ask_size"]) if row["ask_size"] is not None else None,
                    "source_ref": row["source_ref"],
                    "public_available_at": row["public_available_at"].isoformat(),
                    "vendor_available_at": row["vendor_available_at"].isoformat(),
                    "quote_source_file_sha256": digest,
                    "quote_source_id": args.source_id,
                    "quote_permission_revision_id": quote_authorization.revision_id,
                    "adv_source_id": args.adv_source_id if row["average_daily_volume"] is not None else None,
                    "adv_permission_revision_id": adv_authorization.revision_id if (
                        adv_authorization is not None and row["average_daily_volume"] is not None
                    ) else None,
                }
                previous = store.query_at(
                    entity_key,
                    record_type,
                    knowledge_cutoff=ingested_at,
                    effective_at=row["timestamp"],
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
                revision_id = make_revision_id(
                    entity_key,
                    record_type,
                    digest,
                    ingested_at,
                    nonce=json.dumps(payload, sort_keys=True, separators=(",", ":")),
                )
                store.append_revision(PITRevision(
                    revision_id=revision_id,
                    entity_key=entity_key,
                    record_type=record_type,
                    payload=payload,
                    effective_from=row["timestamp"],
                    public_available_at=row["public_available_at"],
                    vendor_available_at=row["vendor_available_at"],
                    system_ingested_at=ingested_at,
                    revision_recorded_at=ingested_at,
                    source_published_at=row["public_available_at"],
                    source_timezone=str(row["public_available_at"].tzinfo),
                    supersedes_revision_id=previous.revision_id if previous else None,
                    source_id=args.source_id,
                    source_hash=digest,
                    revision_reason="historical_quote_snapshot_import",
                    availability_uncertain=False,
                ))
                revision_ids.append(revision_id)
            store.con.execute("COMMIT")
        except Exception:
            store.con.execute("ROLLBACK")
            raise
        _write_json(args.output, {
            "schema_version": 1,
            "operation": "pit_historical_quote_import",
            "exchange": args.exchange,
            "source_id": args.source_id,
            "source_permission_revision_id": quote_authorization.revision_id,
            "adv_source_id": args.adv_source_id if adv_authorization is not None else None,
            "adv_permission_revision_id": adv_authorization.revision_id if adv_authorization is not None else None,
            "permission_use": use.value,
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "archive_file_sha256": archive_hash,
            "input_file_sha256": digest,
            "rows_in_file": len(records),
            "revisions_persisted": len(records) - skipped_existing,
            "already_imported_rows": skipped_existing,
            "distinct_instruments": len({row["instrument_id"] for row in records}),
            "distinct_sessions": len({row["timestamp"].astimezone(ist).date() for row in records}),
            "snapshots_with_best_quote_sizes": sum(row["bid_size"] is not None for row in records),
            "snapshots_with_average_daily_volume": sum(row["average_daily_volume"] is not None for row in records),
            "revision_ids": revision_ids,
            "status": "IMPORTED_REQUIRES_TIME_AND_UNIVERSE_COVERAGE_REVIEW",
        })
        return 0
    finally:
        store.close()




def _ingest_pit_return_panel(args: argparse.Namespace) -> int:
    """Import a complete normalized return grid and explicit cash series as PIT revisions."""
    if args.output.exists():
        raise ValueError(f"return panel output already exists; refusing overwrite: {args.output}")
    if not args.confirm_authorized_use:
        raise ValueError(
            "return-panel import requires --confirm-authorized-use; "
            "the flag records an operator attestation and does not grant rights"
        )
    for label, path in (
        ("instrument ID file", args.instrument_ids_file),
        ("returns CSV", args.returns_csv),
        ("cash returns CSV", args.cash_returns_csv),
    ):
        if not path.is_file():
            raise ValueError(f"{label} does not exist: {path}")
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    if args.cutoff_at.astimezone(ZoneInfo("Asia/Kolkata")).date() > args.end_date:
        raise ValueError("--cutoff-at cannot follow --end-date")

    calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
        args,
        args.exchange,
        require_explicit_sessions=True,
        require_verified_grade=True,
    )
    expected_sessions = tuple(calendar.trading_days(args.start_date, args.end_date))
    if not expected_sessions:
        raise ValueError("the supplied verified session calendar contains no sessions in the requested return-panel period")
    calendar_raw = args.calendar_sessions_csv.read_bytes()

    instrument_ids, instrument_file_sha = _read_instrument_ids(args.instrument_ids_file)
    if len(instrument_ids) != len(set(instrument_ids)) or not instrument_ids:
        raise ValueError("instrument ID file must contain a non-empty unique universe")
    universe = set(instrument_ids)

    returns_raw = args.returns_csv.read_bytes()
    cash_raw = args.cash_returns_csv.read_bytes()
    return_hash = hashlib.sha256(returns_raw).hexdigest()
    cash_hash = hashlib.sha256(cash_raw).hexdigest()

    def read_csv(path: Path, raw: bytes, label: str, required: set[str]):
        try:
            decoded = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{label} must be UTF-8") from exc
        reader = csv.DictReader(decoded.splitlines())
        if not reader.fieldnames:
            raise ValueError(f"{label} has no header")
        columns = {str(name).strip().lower(): name for name in reader.fieldnames if name}
        missing = sorted(required - set(columns))
        if missing:
            raise ValueError(f"{label} is missing columns: " + ", ".join(missing))
        def cell(row: dict[str, Any], name: str) -> str:
            column = columns.get(name)
            return (row.get(column) or "").strip() if column else ""
        return reader, cell

    return_reader, return_cell = read_csv(
        args.returns_csv,
        returns_raw,
        "returns CSV",
        {
            "session_date", "instrument_id", "simple_return",
            "public_available_at", "vendor_available_at", "source_ref",
        },
    )
    cash_reader, cash_cell = read_csv(
        args.cash_returns_csv,
        cash_raw,
        "cash-return CSV",
        {
            "session_date", "cash_return",
            "public_available_at", "vendor_available_at", "source_ref",
        },
    )

    return_rows: dict[tuple[UUID, date], dict[str, Any]] = {}
    return_dates = set()
    ist = ZoneInfo("Asia/Kolkata")
    for line_number, row in enumerate(return_reader, start=2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"returns CSV row {line_number} is malformed")
        try:
            instrument_id = UUID(return_cell(row, "instrument_id"))
            session_date = date.fromisoformat(return_cell(row, "session_date"))
            value = Decimal(return_cell(row, "simple_return"))
            public_available_at = _iso_datetime(return_cell(row, "public_available_at"))
            vendor_available_at = _iso_datetime(return_cell(row, "vendor_available_at"))
            source_ref = return_cell(row, "source_ref")
        except (TypeError, ValueError, InvalidOperation) as exc:
            raise ValueError(f"invalid returns CSV row {line_number}: {exc}") from exc
        if instrument_id not in universe:
            raise ValueError(f"returns CSV row {line_number} contains instrument outside the requested universe")
        if not args.start_date <= session_date <= args.end_date:
            raise ValueError(f"returns CSV row {line_number} is outside the requested date range")
        if not value.is_finite() or value <= Decimal("-1"):
            raise ValueError(f"simple_return at row {line_number} must be finite and greater than -100%")
        if public_available_at > args.cutoff_at or vendor_available_at > args.cutoff_at:
            raise ValueError(f"return observation at row {line_number} was not available by --cutoff-at")
        if not source_ref:
            raise ValueError(f"source_ref is required at returns CSV row {line_number}")
        key = (instrument_id, session_date)
        if key in return_rows:
            raise ValueError(f"duplicate instrument/session return at CSV row {line_number}")
        return_rows[key] = {
            "value": value,
            "public_available_at": public_available_at,
            "vendor_available_at": vendor_available_at,
            "source_ref": source_ref,
        }
        return_dates.add(session_date)

    cash_rows: dict[date, dict[str, Any]] = {}
    for line_number, row in enumerate(cash_reader, start=2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"cash-return CSV row {line_number} is malformed")
        try:
            session_date = date.fromisoformat(cash_cell(row, "session_date"))
            value = Decimal(cash_cell(row, "cash_return"))
            public_available_at = _iso_datetime(cash_cell(row, "public_available_at"))
            vendor_available_at = _iso_datetime(cash_cell(row, "vendor_available_at"))
            source_ref = cash_cell(row, "source_ref")
        except (TypeError, ValueError, InvalidOperation) as exc:
            raise ValueError(f"invalid cash-return CSV row {line_number}: {exc}") from exc
        if not args.start_date <= session_date <= args.end_date:
            raise ValueError(f"cash-return CSV row {line_number} is outside the requested date range")
        if not value.is_finite() or value <= Decimal("-1"):
            raise ValueError(f"cash_return at row {line_number} must be finite and greater than -100%")
        if public_available_at > args.cutoff_at or vendor_available_at > args.cutoff_at:
            raise ValueError(f"cash return at row {line_number} was not available by --cutoff-at")
        if not source_ref:
            raise ValueError(f"source_ref is required at cash-return CSV row {line_number}")
        if session_date in cash_rows:
            raise ValueError(f"duplicate cash return for session {session_date}")
        cash_rows[session_date] = {
            "value": value,
            "public_available_at": public_available_at,
            "vendor_available_at": vendor_available_at,
            "source_ref": source_ref,
        }

    if not return_rows or not cash_rows:
        raise ValueError("returns and cash-return CSVs must both contain records")
    if return_dates != set(cash_rows):
        missing_cash = sorted(day for day in return_dates - set(cash_rows))
        missing_asset = sorted(day for day in set(cash_rows) - return_dates)
        raise ValueError(
            f"cash/asset return session coverage mismatch; missing_cash={missing_cash[:5]}, "
            f"missing_asset={missing_asset[:5]}"
        )
    expected_keys = {(instrument_id, day) for day in return_dates for instrument_id in universe}
    if set(return_rows) != expected_keys:
        missing = sorted(expected_keys - set(return_rows), key=lambda item: (item[1], item[0].hex))
        extra = sorted(set(return_rows) - expected_keys, key=lambda item: (item[1], item[0].hex))
        raise ValueError(
            f"return panel has incomplete instrument/session grid; "
            f"missing={[(str(i), d.isoformat()) for i, d in missing[:5]]}, "
            f"extra={[(str(i), d.isoformat()) for i, d in extra[:5]]}"
        )
    ordered_dates = tuple(sorted(return_dates))
    if ordered_dates[0] < args.start_date or ordered_dates[-1] > args.end_date:
        raise ValueError("return panel session dates are outside the requested period")
    if set(ordered_dates) != set(expected_sessions):
        missing = sorted(set(expected_sessions) - set(ordered_dates))
        unexpected = sorted(set(ordered_dates) - set(expected_sessions))
        raise ValueError(
            "return panel must cover every verified exchange session in the requested range; "
            f"missing={missing[:5]}, unexpected={unexpected[:5]}"
        )

    use = SourceUse(args.use)
    store = PersistentPITStore(args.store_dir)
    ingested_at = datetime.now(timezone.utc)
    try:
        registry = SourceRegistry(store)
        return_authorization = registry.authorize(
            args.return_source_id,
            "historical_return_panel",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        cash_authorization = registry.authorize(
            args.cash_source_id,
            "cash_rate",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        calendar_authorization = registry.authorize(
            args.calendar_source_id,
            "exchange_calendar",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        security_master = PITSecurityMaster(store)
        for (instrument_id, session_date), row in return_rows.items():
            effective_at = datetime.combine(
                session_date, dt_time.min, tzinfo=ZoneInfo("Asia/Kolkata")
            )
            security = security_master.get_security(
                str(instrument_id),
                knowledge_cutoff=args.cutoff_at,
                effective_at=effective_at,
                mode=TemporalMode.SYSTEM_REPLAY,
            )
            if security is None or security.exchange != args.exchange:
                raise ValueError(
                    f"return panel instrument {instrument_id} does not resolve to a PIT "
                    f"{args.exchange} security on {session_date}"
                )
        store.con.execute("BEGIN TRANSACTION")
        try:
            calendar_archive_hash = store.store_raw_file(
                calendar_raw,
                args.calendar_source_id,
                args.calendar_sessions_csv.name,
                license_tag="OPERATOR_SUPPLIED_VERIFIED_EXCHANGE_CALENDAR",
                acquired_method="operator_supplied_local",
            )
            return_archive_hash = store.store_raw_file(
                returns_raw,
                args.return_source_id,
                args.returns_csv.name,
                license_tag="OPERATOR_SUPPLIED_PIT_RETURN_PANEL",
                acquired_method="operator_supplied_local",
            )
            cash_archive_hash = store.store_raw_file(
                cash_raw,
                args.cash_source_id,
                args.cash_returns_csv.name,
                license_tag="OPERATOR_SUPPLIED_CASH_RETURN_SERIES",
                acquired_method="operator_supplied_local",
            )
            return_revision_ids = []
            cash_revision_ids = []
            skipped_returns = 0
            skipped_cash = 0
            for (instrument_id, session_date), row in sorted(
                return_rows.items(), key=lambda item: (item[0][1], item[0][0].hex)
            ):
                entity_key = f"{instrument_id}|{session_date.isoformat()}"
                existing = store.con.execute(
                    "SELECT revision_id FROM pit_revisions WHERE entity_key=? "
                    "AND record_type='daily_return_observation' AND source_id=? "
                    "AND source_hash=? AND effective_from=? LIMIT 1",
                    [
                        entity_key, args.return_source_id, return_hash,
                        datetime.combine(session_date, dt_time.min, tzinfo=ist),
                    ],
                ).fetchone()
                if existing:
                    return_revision_ids.append(existing[0])
                    skipped_returns += 1
                    continue
                effective_from = datetime.combine(session_date, dt_time.min, tzinfo=ist)
                previous = store.query_at(
                    entity_key,
                    "daily_return_observation",
                    knowledge_cutoff=ingested_at,
                    effective_at=effective_from,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
                payload = {
                    "instrument_id": str(instrument_id),
                    "session_date": session_date.isoformat(),
                    "simple_return": str(row["value"]),
                    "source_ref": row["source_ref"],
                    "source_file_sha256": return_hash,
                    "source_archive_sha256": return_archive_hash,
                    "public_available_at": row["public_available_at"].isoformat(),
                    "vendor_available_at": row["vendor_available_at"].isoformat(),
                    "permission_revision_id": return_authorization.revision_id,
                }
                revision_id = make_revision_id(
                    entity_key,
                    "daily_return_observation",
                    return_hash,
                    ingested_at,
                    nonce=json.dumps(payload, sort_keys=True, separators=(",", ":")),
                )
                store.append_revision(PITRevision(
                    revision_id=revision_id,
                    entity_key=entity_key,
                    record_type="daily_return_observation",
                    payload=payload,
                    effective_from=effective_from,
                    public_available_at=row["public_available_at"],
                    vendor_available_at=row["vendor_available_at"],
                    system_ingested_at=ingested_at,
                    revision_recorded_at=ingested_at,
                    source_published_at=row["public_available_at"],
                    source_timezone=str(row["public_available_at"].tzinfo),
                    supersedes_revision_id=previous.revision_id if previous else None,
                    source_id=args.return_source_id,
                    source_hash=return_hash,
                    revision_reason="historical_return_observation_import",
                    availability_uncertain=False,
                ))
                return_revision_ids.append(revision_id)

            for session_date, row in sorted(cash_rows.items()):
                entity_key = f"CASH|{session_date.isoformat()}"
                effective_from = datetime.combine(session_date, dt_time.min, tzinfo=ist)
                existing = store.con.execute(
                    "SELECT revision_id FROM pit_revisions WHERE entity_key=? "
                    "AND record_type='daily_cash_return' AND source_id=? "
                    "AND source_hash=? AND effective_from=? LIMIT 1",
                    [
                        entity_key, args.cash_source_id, cash_hash,
                        effective_from,
                    ],
                ).fetchone()
                if existing:
                    cash_revision_ids.append(existing[0])
                    skipped_cash += 1
                    continue
                previous = store.query_at(
                    entity_key,
                    "daily_cash_return",
                    knowledge_cutoff=ingested_at,
                    effective_at=effective_from,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
                payload = {
                    "session_date": session_date.isoformat(),
                    "cash_return": str(row["value"]),
                    "source_ref": row["source_ref"],
                    "source_file_sha256": cash_hash,
                    "source_archive_sha256": cash_archive_hash,
                    "public_available_at": row["public_available_at"].isoformat(),
                    "vendor_available_at": row["vendor_available_at"].isoformat(),
                    "permission_revision_id": cash_authorization.revision_id,
                }
                revision_id = make_revision_id(
                    entity_key,
                    "daily_cash_return",
                    cash_hash,
                    ingested_at,
                    nonce=json.dumps(payload, sort_keys=True, separators=(",", ":")),
                )
                store.append_revision(PITRevision(
                    revision_id=revision_id,
                    entity_key=entity_key,
                    record_type="daily_cash_return",
                    payload=payload,
                    effective_from=effective_from,
                    public_available_at=row["public_available_at"],
                    vendor_available_at=row["vendor_available_at"],
                    system_ingested_at=ingested_at,
                    revision_recorded_at=ingested_at,
                    source_published_at=row["public_available_at"],
                    source_timezone=str(row["public_available_at"].tzinfo),
                    supersedes_revision_id=previous.revision_id if previous else None,
                    source_id=args.cash_source_id,
                    source_hash=cash_hash,
                    revision_reason="daily_cash_return_import",
                    availability_uncertain=False,
                ))
                cash_revision_ids.append(revision_id)
            store.con.execute("COMMIT")
        except Exception:
            store.con.execute("ROLLBACK")
            raise
    finally:
        store.close()

    observations = []
    for session_date in ordered_dates:
        instrument_returns = {
            instrument_id: return_rows[(instrument_id, session_date)]["value"]
            for instrument_id in instrument_ids
        }
        times = [
            return_rows[(instrument_id, session_date)][field]
            for instrument_id in instrument_ids
            for field in ("public_available_at", "vendor_available_at")
        ] + [
            cash_rows[session_date]["public_available_at"],
            cash_rows[session_date]["vendor_available_at"],
        ]
        available_at = max(times)
        observations.append(HistoricalReturnObservation(
            session_date=session_date,
            cash_return=cash_rows[session_date]["value"],
            instrument_returns=instrument_returns,
            available_at=available_at,
        ))
    canonical_panel = {
        "cutoff_at": args.cutoff_at.isoformat(),
        "instrument_ids": [str(item) for item in instrument_ids],
        "observations": [
            {
                "session_date": item.session_date.isoformat(),
                "cash_return": str(item.cash_return),
                "instrument_returns": {
                    str(key): str(value) for key, value in sorted(
                        item.instrument_returns.items(), key=lambda pair: pair[0].hex
                    )
                },
                "available_at": item.available_at.isoformat() if item.available_at else None,
            }
            for item in observations
        ],
        "return_source_sha256": return_hash,
        "cash_source_sha256": cash_hash,
        "return_source_id": args.return_source_id,
        "cash_source_id": args.cash_source_id,
    }
    panel_digest = hashlib.sha256(
        json.dumps(canonical_panel, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    panel = PITHistoricalReturnPanel(
        snapshot_id=uuid5(UUID("c0c9a1b5-8f25-4d5e-ae67-7f7d86ef0c74"), panel_digest),
        cutoff_at=args.cutoff_at,
        provenance_ref=f"sha256:{panel_digest}",
        instrument_ids=tuple(instrument_ids),
        observations=tuple(observations),
    )
    panel_json = {
        "snapshot_id": str(panel.snapshot_id),
        "cutoff_at": panel.cutoff_at.isoformat(),
        "provenance_ref": panel.provenance_ref,
        "instrument_ids": [str(item) for item in panel.instrument_ids],
        "observations": canonical_panel["observations"],
    }
    _write_json(args.output, {
        "schema_version": 1,
        "operation": "pit_historical_return_panel",
        "exchange": args.exchange,
        "start_date": args.start_date.isoformat(),
        "end_date": args.end_date.isoformat(),
        "cutoff_at": args.cutoff_at.isoformat(),
        "instrument_ids_file_sha256": _read_instrument_ids(args.instrument_ids_file)[1],
        "return_source_id": args.return_source_id,
        "cash_source_id": args.cash_source_id,
        "calendar_source_id": args.calendar_source_id,
        "return_source_permission_revision_id": return_authorization.revision_id,
        "cash_source_permission_revision_id": cash_authorization.revision_id,
        "calendar_permission_revision_id": calendar_authorization.revision_id,
        "calendar_grade": calendar.grade.value,
        "calendar_mode": calendar_mode,
        "calendar_session_count": len(expected_sessions),
        "calendar_file_sha256": calendar_sha,
        "calendar_archive_sha256": calendar_archive_hash,
        "return_file_sha256": return_hash,
        "cash_file_sha256": cash_hash,
        "return_archive_sha256": return_archive_hash,
        "cash_archive_sha256": cash_archive_hash,
        "return_revision_ids": return_revision_ids,
        "cash_revision_ids": cash_revision_ids,
        "return_rows_imported": len(return_revision_ids) - skipped_returns,
        "cash_rows_imported": len(cash_revision_ids) - skipped_cash,
        "return_rows_total": len(return_rows),
        "cash_rows_total": len(cash_rows),
        "already_imported_return_rows": skipped_returns,
        "already_imported_cash_rows": skipped_cash,
        "source_coverage_grade": "REQUIRES_EXCHANGE_CALENDAR_AND_TOTAL_RETURN_RECONCILIATION",
        "return_panel": panel_json,
        "return_panel_sha256": panel.content_fingerprint(),
    })
    return 0




def _ingest_benchmark_returns(args: argparse.Namespace) -> int:
    """Persist daily benchmark return revisions from source-authorized TRI levels."""
    if args.output.exists():
        raise ValueError(f"benchmark output already exists; refusing overwrite: {args.output}")
    if not args.confirm_authorized_use:
        raise ValueError(
            "benchmark import requires --confirm-authorized-use; "
            "the flag records an operator attestation and does not grant data rights"
        )
    if not args.benchmark_csv.is_file():
        raise ValueError(f"benchmark CSV does not exist: {args.benchmark_csv}")
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    if args.cutoff_at.astimezone(ZoneInfo("Asia/Kolkata")).date() < args.end_date:
        raise ValueError("--cutoff-at must fall on or after --end-date in Asia/Kolkata")

    calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
        args,
        args.exchange,
        require_explicit_sessions=True,
        require_verified_grade=True,
    )
    expected_sessions = tuple(calendar.trading_days(args.start_date, args.end_date))
    if not expected_sessions:
        raise ValueError("verified exchange calendar has no benchmark sessions in the requested period")
    first_prior_session = calendar.shift_trading_days(args.start_date, -1)
    raw = args.benchmark_csv.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    calendar_raw = args.calendar_sessions_csv.read_bytes()

    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("benchmark CSV must be UTF-8") from exc
    reader = csv.DictReader(decoded.splitlines())
    if not reader.fieldnames:
        raise ValueError("benchmark CSV has no header")
    columns = {str(name).strip().lower(): name for name in reader.fieldnames if name}
    required = {
        "session_date", "benchmark_level", "previous_session_date",
        "previous_benchmark_level", "public_available_at",
        "vendor_available_at", "source_ref",
    }
    missing = sorted(required - set(columns))
    if missing:
        raise ValueError("benchmark CSV is missing columns: " + ", ".join(missing))

    def cell(row: dict[str, Any], name: str) -> str:
        column = columns.get(name)
        return (row.get(column) or "").strip() if column else ""

    rows: dict[date, dict[str, Any]] = {}
    previous_level_by_date: dict[date, Decimal] = {}
    for line_number, row in enumerate(reader, start=2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"benchmark CSV row {line_number} is malformed")
        try:
            session_date = date.fromisoformat(cell(row, "session_date"))
            previous_session_date = date.fromisoformat(cell(row, "previous_session_date"))
            level = Decimal(cell(row, "benchmark_level"))
            previous_level = Decimal(cell(row, "previous_benchmark_level"))
            public_available_at = _iso_datetime(cell(row, "public_available_at"))
            vendor_available_at = _iso_datetime(cell(row, "vendor_available_at"))
        except (TypeError, ValueError, InvalidOperation) as exc:
            raise ValueError(f"invalid benchmark CSV row {line_number}: {exc}") from exc
        if session_date not in expected_sessions:
            raise ValueError(f"benchmark CSV row {line_number} is not an expected exchange session")
        if session_date in rows:
            raise ValueError(f"duplicate benchmark session {session_date}")
        expected_previous = calendar.shift_trading_days(session_date, -1)
        if previous_session_date != expected_previous:
            raise ValueError(
                f"benchmark CSV row {line_number} has previous_session_date={previous_session_date}; "
                f"expected {expected_previous}"
            )
        if (
            not level.is_finite() or level <= 0
            or not previous_level.is_finite() or previous_level <= 0
        ):
            raise ValueError(f"benchmark levels at row {line_number} must be positive finite decimals")
        if public_available_at > args.cutoff_at or vendor_available_at > args.cutoff_at:
            raise ValueError(f"benchmark row {line_number} was not available by --cutoff-at")
        source_ref = cell(row, "source_ref")
        if not source_ref:
            raise ValueError(f"source_ref is required at benchmark CSV row {line_number}")
        simple_return = (level / previous_level) - Decimal("1")
        if not simple_return.is_finite() or simple_return <= Decimal("-1"):
            raise ValueError(f"computed benchmark return at row {line_number} must be finite and greater than -100%")
        rows[session_date] = {
            "level": level,
            "previous_level": previous_level,
            "previous_session_date": previous_session_date,
            "simple_return": simple_return,
            "public_available_at": public_available_at,
            "vendor_available_at": vendor_available_at,
            "source_ref": source_ref,
        }
        previous_level_by_date[session_date] = level

    if set(rows) != set(expected_sessions):
        missing_sessions = sorted(set(expected_sessions) - set(rows))
        raise ValueError(
            f"benchmark TRI must cover every verified exchange session; missing={missing_sessions[:10]}"
        )
    ordered_sessions = tuple(sorted(rows))
    for previous_day, current_day in zip(ordered_sessions, ordered_sessions[1:]):
        current_previous_level = rows[current_day]["previous_level"]
        prior_level = rows[previous_day]["level"]
        if current_previous_level != prior_level:
            raise ValueError(
                f"benchmark level chain is discontinuous: previous level for {current_day} "
                f"does not equal the TRI level at {previous_day}"
            )
    if first_prior_session is None:
        raise ValueError("verified exchange calendar must include the session immediately before start-date")
    if rows[ordered_sessions[0]]["previous_session_date"] != first_prior_session:
        raise ValueError("first benchmark row does not link to the prior exchange session")

    use = SourceUse(args.use)
    required_type = (
        "benchmark_tri" if args.benchmark_kind == "nifty_500_tri"
        else "universe_benchmark"
    )
    benchmark_id = (
        "NIFTY_500_TRI" if args.benchmark_kind == "nifty_500_tri"
        else "INVESTABLE_UNIVERSE"
    )
    store = PersistentPITStore(args.store_dir)
    ingested_at = datetime.now(timezone.utc)
    try:
        registry = SourceRegistry(store)
        benchmark_authorization = registry.authorize(
            args.source_id,
            required_type,
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        calendar_authorization = registry.authorize(
            args.calendar_source_id,
            "exchange_calendar",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        store.con.execute("BEGIN TRANSACTION")
        try:
            benchmark_archive_hash = store.store_raw_file(
                raw,
                args.source_id,
                args.benchmark_csv.name,
                license_tag="OPERATOR_SUPPLIED_BENCHMARK_TRI",
                acquired_method="operator_supplied_local",
            )
            calendar_archive_hash = store.store_raw_file(
                calendar_raw,
                args.calendar_source_id,
                args.calendar_sessions_csv.name,
                license_tag="OPERATOR_SUPPLIED_VERIFIED_EXCHANGE_CALENDAR",
                acquired_method="operator_supplied_local",
            )
            revision_ids = []
            skipped_existing = 0
            ist = ZoneInfo("Asia/Kolkata")
            for session_date in ordered_sessions:
                row = rows[session_date]
                entity_key = f"{benchmark_id}|{session_date.isoformat()}"
                effective_from = datetime.combine(session_date, dt_time.min, tzinfo=ist)
                existing = store.con.execute(
                    "SELECT revision_id FROM pit_revisions WHERE entity_key=? "
                    "AND record_type='benchmark_return_observation' AND source_id=? "
                    "AND source_hash=? AND effective_from=? LIMIT 1",
                    [entity_key, "benchmark_return_observation", args.source_id, digest, effective_from],
                ).fetchone()
                if existing:
                    revision_ids.append(existing[0])
                    skipped_existing += 1
                    continue
                previous = store.query_at(
                    entity_key,
                    "benchmark_return_observation",
                    knowledge_cutoff=ingested_at,
                    effective_at=effective_from,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
                payload = {
                    "benchmark_id": benchmark_id,
                    "benchmark_kind": args.benchmark_kind,
                    "exchange": args.exchange,
                    "session_date": session_date.isoformat(),
                    "benchmark_level": str(row["level"]),
                    "previous_session_date": row["previous_session_date"].isoformat(),
                    "previous_benchmark_level": str(row["previous_level"]),
                    "simple_return": str(row["simple_return"]),
                    "source_ref": row["source_ref"],
                    "source_file_sha256": digest,
                    "source_archive_sha256": benchmark_archive_hash,
                    "public_available_at": row["public_available_at"].isoformat(),
                    "vendor_available_at": row["vendor_available_at"].isoformat(),
                    "permission_revision_id": benchmark_authorization.revision_id,
                    "calendar_source_id": args.calendar_source_id,
                    "calendar_sha256": calendar_sha,
                    "calendar_archive_sha256": calendar_archive_hash,
                    "calendar_grade": calendar.grade.value,
                    "calendar_permission_revision_id": calendar_authorization.revision_id,
                }
                revision_id = make_revision_id(
                    entity_key,
                    "benchmark_return_observation",
                    digest,
                    ingested_at,
                    nonce=json.dumps(payload, sort_keys=True, separators=(",", ":")),
                )
                store.append_revision(PITRevision(
                    revision_id=revision_id,
                    entity_key=entity_key,
                    record_type="benchmark_return_observation",
                    payload=payload,
                    effective_from=effective_from,
                    public_available_at=row["public_available_at"],
                    vendor_available_at=row["vendor_available_at"],
                    system_ingested_at=ingested_at,
                    revision_recorded_at=ingested_at,
                    source_published_at=row["public_available_at"],
                    source_timezone=str(row["public_available_at"].tzinfo),
                    supersedes_revision_id=previous.revision_id if previous else None,
                    source_id=args.source_id,
                    source_hash=digest,
                    revision_reason="benchmark_total_return_observation_import",
                    availability_uncertain=False,
                ))
                revision_ids.append(revision_id)
            store.con.execute("COMMIT")
        except Exception:
            store.con.execute("ROLLBACK")
            raise
    finally:
        store.close()

    observations = [
        {
            "session_date": day.isoformat(),
            "benchmark_level": str(rows[day]["level"]),
            "previous_session_date": rows[day]["previous_session_date"].isoformat(),
            "previous_benchmark_level": str(rows[day]["previous_level"]),
            "simple_return": str(rows[day]["simple_return"]),
            "public_available_at": rows[day]["public_available_at"].isoformat(),
            "vendor_available_at": rows[day]["vendor_available_at"].isoformat(),
            "source_ref": rows[day]["source_ref"],
            "revision_id": revision_id,
        }
        for day, revision_id in zip(ordered_sessions, revision_ids)
    ]
    _write_json(args.output, {
        "schema_version": 1,
        "operation": "pit_benchmark_return_series",
        "benchmark_id": benchmark_id,
        "benchmark_kind": args.benchmark_kind,
        "exchange": args.exchange,
        "source_id": args.source_id,
        "source_data_type": required_type,
        "source_permission_revision_id": benchmark_authorization.revision_id,
        "source_file_sha256": digest,
        "source_archive_sha256": benchmark_archive_hash,
        "calendar_source_id": args.calendar_source_id,
        "calendar_permission_revision_id": calendar_authorization.revision_id,
        "calendar_grade": calendar.grade.value,
        "calendar_sha256": calendar_sha,
        "calendar_archive_sha256": calendar_archive_hash,
        "start_date": args.start_date.isoformat(),
        "end_date": args.end_date.isoformat(),
        "cutoff_at": args.cutoff_at.isoformat(),
        "permission_cutoff": args.permission_cutoff.isoformat(),
        "observation_count": len(observations),
        "revision_ids": revision_ids,
        "already_imported_rows": skipped_existing,
        "status": "IMPORTED_REQUIRES_INDEPENDENT_BENCHMARK_METHOD_AND_COVERAGE_REVIEW",
        "observations": observations,
    })
    return 0



def _enrich_pit_market_input(args: argparse.Namespace) -> int:
    """Attach PIT restrictions and PIT issuer sectors to a new session input file.

    Every quote must resolve to (1) one restriction revision for the exact
    instrument/session, available by the decision cutoff, and (2) a source-
    attributed PIT issuer-sector link available at the same cutoff. No default
    OPEN state or UNCLASSIFIED sector is fabricated here.
    """
    if not args.market_input.is_file():
        raise ValueError(f"market input file does not exist: {args.market_input}")
    if args.output.exists():
        raise ValueError(f"output already exists; refusing overwrite: {args.output}")
    if args.output.resolve() == args.market_input.resolve():
        raise ValueError("output must be a new file distinct from the original market input")

    raw = args.market_input.read_bytes()
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("market input must be valid UTF-8 JSON") from exc
    if (
        not isinstance(document, dict)
        or type(document.get("schema_version")) is not int
        or document["schema_version"] != 1
        or document.get("operation") != "paper_session_market_inputs"
    ):
        raise ValueError("market input must use schema_version 1 and operation paper_session_market_inputs")
    paper_cycle = document.get("paper_cycle")
    if not isinstance(paper_cycle, dict):
        raise ValueError("market input paper_cycle must be a JSON object")
    raw_as_of = paper_cycle.get("as_of")
    if not isinstance(raw_as_of, str):
        raise ValueError("paper_cycle.as_of must be a timezone-aware ISO-8601 timestamp")
    decision_cutoff = _iso_datetime(raw_as_of)
    ist = ZoneInfo("Asia/Kolkata")
    session_date = decision_cutoff.astimezone(ist).date()
    exchange = str(paper_cycle.get("exchange", document.get("exchange", ""))).upper()
    if exchange not in {"NSE", "BSE"}:
        raise ValueError("paper_cycle.exchange or market-input exchange must be NSE or BSE")
    quotes = paper_cycle.get("quotes")
    if not isinstance(quotes, list) or not quotes:
        raise ValueError("paper_cycle.quotes must be a non-empty array")

    parsed_ids = []
    seen_ids = set()
    for index, quote in enumerate(quotes):
        if not isinstance(quote, dict):
            raise ValueError(f"paper_cycle.quotes[{index}] must be an object")
        try:
            instrument_id = UUID(quote["security_id"])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"paper_cycle.quotes[{index}].security_id must be a UUID") from exc
        if instrument_id in seen_ids:
            raise ValueError(f"duplicate quote instrument in paper-cycle input: {instrument_id}")
        seen_ids.add(instrument_id)
        if str(quote.get("exchange", "")).upper() != exchange:
            raise ValueError(f"paper_cycle.quotes[{index}].exchange does not match {exchange}")
        parsed_ids.append((index, instrument_id, quote))

    use = SourceUse(args.use)
    store = PersistentPITStore(args.store_dir)
    try:
        registry = SourceRegistry(store)
        security_master = PITSecurityMaster(store)
        permission_cache = {}
        def authorize(source_id: str, data_type: str):
            key = (source_id, data_type)
            if key not in permission_cache:
                permission_cache[key] = registry.authorize(
                    source_id,
                    data_type,
                    use,
                    knowledge_cutoff=args.permission_cutoff,
                    effective_at=args.permission_cutoff,
                    mode=TemporalMode.SYSTEM_REPLAY,
                )
            return permission_cache[key]

        quote_revision_ids = []
        restriction_revision_ids = []
        sector_revision_ids = []
        source_ids = set()
        source_hashes = set()
        permission_revision_ids = set()
        enriched_quotes = [dict(item) for item in quotes]
        sectors = {}
        effective_at = datetime.combine(session_date, dt_time.min, tzinfo=ist)

        for index, instrument_id, original_quote in parsed_ids:
            quote_revision = store.query_at(
                str(instrument_id),
                "historical_quote_snapshot",
                knowledge_cutoff=decision_cutoff,
                effective_at=decision_cutoff,
                mode=TemporalMode.HISTORICAL_PUBLIC,
                require_vendor=True,
            )
            if quote_revision is None or quote_revision.availability_uncertain:
                raise ValueError(
                    f"no verified, decision-time historical quote snapshot for "
                    f"{instrument_id} on {session_date}"
                )
            quote_payload = quote_revision.payload
            quote_timestamp = _iso_datetime(quote_payload.get("timestamp", ""))
            if (
                quote_timestamp.astimezone(ist).date() != session_date
                or quote_timestamp > decision_cutoff
            ):
                raise ValueError(
                    f"quote snapshot for {instrument_id} is not from the requested decision session"
                )
            if quote_revision.public_available_at is None or quote_revision.vendor_available_at is None:
                raise ValueError(f"quote revision {quote_revision.revision_id} lacks source availability clocks")
            if quote_payload.get("exchange") != exchange:
                raise ValueError(f"quote revision for {instrument_id} belongs to a different exchange")
            security_for_quote = security_master.get_security(
                str(instrument_id),
                knowledge_cutoff=decision_cutoff,
                effective_at=effective_at,
                mode=TemporalMode.HISTORICAL_PUBLIC,
            )
            if (
                security_for_quote is None
                or security_for_quote.exchange != exchange
                or security_for_quote.symbol.upper() != str(quote_payload.get("symbol", "")).upper()
            ):
                raise ValueError(
                    f"historical quote symbol/exchange does not match the PIT security master for {instrument_id}"
                )
            quote_authorization = authorize(quote_revision.source_id, "historical_quotes")
            permission_revision_ids.add(quote_authorization.revision_id)
            quote_data = dict(original_quote)
            quote_data.update({
                "security_id": str(instrument_id),
                "symbol": quote_payload["symbol"],
                "exchange": quote_payload["exchange"],
                "timestamp": quote_timestamp.isoformat(),
                "last_price": quote_payload["last_price"],
                "bid": quote_payload["bid"],
                "ask": quote_payload["ask"],
                "volume": quote_payload["volume"],
                "volatility": quote_payload["volatility"],
                "tick_size": quote_payload["tick_size"],
                "average_daily_volume": quote_payload.get("average_daily_volume"),
                "bid_size": quote_payload.get("bid_size"),
                "ask_size": quote_payload.get("ask_size"),
            })
            adv_source_id = quote_payload.get("adv_source_id")
            if quote_payload.get("average_daily_volume") is not None:
                if not adv_source_id:
                    raise ValueError(f"quote revision for {instrument_id} contains ADV without a separate source ID")
                adv_authorization = authorize(adv_source_id, "derived_volume_adv")
                permission_revision_ids.add(adv_authorization.revision_id)
                adv_source_hash = quote_payload.get("adv_source_hash")
                if not isinstance(adv_source_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", adv_source_hash):
                    raise ValueError(f"quote revision for {instrument_id} contains ADV without a source hash")
                source_ids.add(adv_source_id)
                source_hashes.add(adv_source_hash)
            quote_revision_ids.append(quote_revision.revision_id)
            source_ids.add(quote_revision.source_id)
            source_hashes.add(quote_revision.source_hash)
            enriched_quotes[index] = quote_data

            entity_key = f"{instrument_id}|{session_date.isoformat()}"
            restriction_revision = store.query_at(
                entity_key,
                "market_execution_restrictions",
                knowledge_cutoff=decision_cutoff,
                effective_at=effective_at,
                mode=TemporalMode.HISTORICAL_PUBLIC,
                require_vendor=True,
            )
            if restriction_revision is None or restriction_revision.availability_uncertain:
                raise ValueError(
                    f"no verified, decision-time market restriction revision for "
                    f"{instrument_id} on {session_date}"
                )
            restriction_payload = restriction_revision.payload
            restriction_authorization = authorize(restriction_revision.source_id, "market_restrictions")
            permission_revision_ids.add(restriction_authorization.revision_id)
            for required in ("market_status", "buy_allowed", "sell_allowed", "source_ref"):
                if required not in restriction_payload:
                    raise ValueError(f"market restriction revision {restriction_revision.revision_id} lacks {required}")
            if restriction_revision.public_available_at is None:
                raise ValueError(f"market restriction revision {restriction_revision.revision_id} lacks public availability")
            if restriction_revision.vendor_available_at is None:
                raise ValueError(f"market restriction revision {restriction_revision.revision_id} lacks vendor availability")
            enriched_quotes[index]["market_restrictions"] = {
                "trade_date": session_date.isoformat(),
                "market_status": restriction_payload["market_status"],
                "buy_allowed": restriction_payload["buy_allowed"],
                "sell_allowed": restriction_payload["sell_allowed"],
                "source_ref": restriction_payload["source_ref"],
                "source_sha256": restriction_payload["source_file_sha256"],
                "public_available_at": restriction_revision.public_available_at.isoformat(),
                "system_ingested_at": restriction_revision.vendor_available_at.isoformat(),
                "lower_price_band": restriction_payload.get("lower_price_band"),
                "upper_price_band": restriction_payload.get("upper_price_band"),
                "auction_only": restriction_payload.get("auction_only", False),
                "surveillance_code": restriction_payload.get("surveillance_code"),
            }
            restriction_revision_ids.append(restriction_revision.revision_id)
            source_ids.add(restriction_revision.source_id)
            source_hashes.add(restriction_revision.source_hash)

            sector_classification = security_master.get_sector_classification(
                str(instrument_id),
                knowledge_cutoff=decision_cutoff,
                effective_at=session_date,
                mode=TemporalMode.HISTORICAL_PUBLIC,
            )
            if sector_classification is None or sector_classification.availability_uncertain:
                raise ValueError(
                    f"no verified, decision-time PIT issuer-sector classification for "
                    f"{instrument_id} on {session_date}"
                )
            security_revision = store.query_at(
                str(instrument_id),
                PITSecurityMaster.SECURITY_RECORD,
                knowledge_cutoff=decision_cutoff,
                effective_at=effective_at,
                mode=TemporalMode.HISTORICAL_PUBLIC,
            )
            if security_revision is None or not security_revision.payload.get("issuer_id"):
                raise ValueError(f"security {instrument_id} has no PIT issuer link at {session_date}")
            issuer_id = security_revision.payload["issuer_id"]
            issuer_revision = store.query_at(
                issuer_id,
                PITSecurityMaster.ISSUER_RECORD,
                knowledge_cutoff=decision_cutoff,
                effective_at=effective_at,
                mode=TemporalMode.HISTORICAL_PUBLIC,
            )
            if issuer_revision is None or issuer_revision.availability_uncertain:
                raise ValueError(f"issuer {issuer_id} has no verified PIT sector revision at {session_date}")
            security_authorization = authorize(security_revision.source_id, "security_master")
            sector_authorization = authorize(issuer_revision.source_id, "sector_classification")
            permission_revision_ids.update({
                security_authorization.revision_id,
                sector_authorization.revision_id,
            })
            sectors[str(instrument_id)] = sector_classification.sector
            sector_revision_ids.append(sector_classification.revision_id)
            source_ids.update({security_revision.source_id, issuer_revision.source_id})
            source_hashes.update({security_revision.source_hash, issuer_revision.source_hash})

        benchmark_revision_ids = []
        benchmark_metadata = {}
        benchmark_source_rows = (
            ("nifty_500_tri", args.nifty_500_tri_source_id, "NIFTY_500_TRI", "benchmark_tri"),
            ("investable_universe", args.investable_universe_source_id, "INVESTABLE_UNIVERSE", "universe_benchmark"),
        )
        supplied_benchmark_sources = [source_id for _, source_id, _, _ in benchmark_source_rows if source_id]
        if supplied_benchmark_sources and len(supplied_benchmark_sources) != 2:
            raise ValueError(
                "provide both --nifty-500-tri-source-id and --investable-universe-source-id, or neither"
            )
        for label, source_id, benchmark_id, data_type in benchmark_source_rows:
            if not source_id:
                continue
            entity_key = f"{benchmark_id}|{session_date.isoformat()}"
            revision = store.query_at(
                entity_key,
                "benchmark_return_observation",
                knowledge_cutoff=decision_cutoff,
                effective_at=effective_at,
                mode=TemporalMode.HISTORICAL_PUBLIC,
                require_vendor=True,
            )
            if revision is None or revision.availability_uncertain:
                raise ValueError(
                    f"no verified, decision-time {label} benchmark return for {session_date}"
                )
            payload = revision.payload
            if (
                payload.get("benchmark_id") != benchmark_id
                or payload.get("benchmark_kind") != label
                or not isinstance(payload.get("simple_return"), str)
                or not isinstance(payload.get("source_ref"), str)
                or not payload.get("source_ref")
            ):
                raise ValueError(f"PIT {label} benchmark revision has invalid payload")
            benchmark_authorization = authorize(source_id, data_type)
            benchmark_calendar_source_id = payload.get("calendar_source_id")
            benchmark_calendar_hash = payload.get("calendar_sha256")
            if (
                payload.get("calendar_grade") != CalendarGrade.VERIFIED_OFFICIAL.value
                or not isinstance(benchmark_calendar_source_id, str)
                or not benchmark_calendar_source_id
                or not isinstance(benchmark_calendar_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", benchmark_calendar_hash)
            ):
                raise ValueError(f"PIT {label} benchmark is missing verified official calendar provenance")
            benchmark_calendar_authorization = authorize(
                benchmark_calendar_source_id, "exchange_calendar"
            )
            if revision.source_id != source_id:
                raise ValueError(
                    f"PIT {label} benchmark revision source does not match supplied source ID"
                )
            permission_revision_ids.update({
                benchmark_authorization.revision_id,
                benchmark_calendar_authorization.revision_id,
            })
            source_ids.update({revision.source_id, benchmark_calendar_source_id})
            source_hashes.update({revision.source_hash, benchmark_calendar_hash})
            benchmark_revision_ids.append(revision.revision_id)
            if label == "nifty_500_tri":
                benchmark_metadata.update({
                    "nifty_500_tri_return": payload["simple_return"],
                    "nifty_500_tri_source_ref": payload["source_ref"],
                })
            else:
                benchmark_metadata.update({
                    "investable_universe_return": payload["simple_return"],
                    "investable_universe_source_ref": payload["source_ref"],
                })

        return_panel_provenance = None
        if args.return_panel_json is not None:
            if not args.return_panel_json.is_file():
                raise ValueError(f"return-panel JSON does not exist: {args.return_panel_json}")
            panel_raw = args.return_panel_json.read_bytes()
            try:
                panel_doc = json.loads(panel_raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("return-panel JSON must be valid UTF-8 JSON") from exc
            if (
                not isinstance(panel_doc, dict)
                or type(panel_doc.get("schema_version")) is not int
                or panel_doc.get("schema_version") != 1
                or panel_doc.get("operation") != "pit_historical_return_panel"
                or not isinstance(panel_doc.get("return_panel"), dict)
            ):
                raise ValueError("return-panel file must be schema_version 1 pit_historical_return_panel")
            from quant_next.bot.input_bundle import _parse_panel, PaperBundleError
            try:
                panel = _parse_panel(panel_doc["return_panel"])
            except PaperBundleError as exc:
                raise ValueError(f"return-panel failed canonical PIT schema validation: {exc}") from exc
            if panel.cutoff_at != decision_cutoff:
                raise ValueError("return-panel cutoff_at must exactly match paper_cycle.as_of")
            expected_ids = {item[1] for item in parsed_ids}
            if set(panel.instrument_ids) != expected_ids:
                raise ValueError("return-panel instrument universe must exactly match the session quote universe")
            return_source_id = panel_doc.get("return_source_id")
            cash_source_id = panel_doc.get("cash_source_id")
            calendar_source_id = panel_doc.get("calendar_source_id")
            return_hash = panel_doc.get("return_file_sha256")
            cash_hash = panel_doc.get("cash_file_sha256")
            calendar_hash = panel_doc.get("calendar_file_sha256")
            if not isinstance(return_source_id, str) or not return_source_id:
                raise ValueError("return-panel source ID is missing")
            if not isinstance(cash_source_id, str) or not cash_source_id:
                raise ValueError("cash-return source ID is missing")
            if not isinstance(calendar_source_id, str) or not calendar_source_id:
                raise ValueError("return-panel exchange-calendar source ID is missing")
            if panel_doc.get("calendar_grade") != CalendarGrade.VERIFIED_OFFICIAL.value:
                raise ValueError("return-panel must be built with a VERIFIED_OFFICIAL exchange-session calendar")
            for label, digest in (
                ("return-panel", return_hash),
                ("cash-return", cash_hash),
                ("exchange-calendar", calendar_hash),
            ):
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ValueError(f"{label} source hash must be lowercase SHA-256")
            return_permission = authorize(return_source_id, "historical_return_panel")
            cash_permission = authorize(cash_source_id, "cash_rate")
            calendar_permission = authorize(calendar_source_id, "exchange_calendar")
            permission_revision_ids.update({
                return_permission.revision_id,
                cash_permission.revision_id,
                calendar_permission.revision_id,
            })
            source_ids.update({return_source_id, cash_source_id, calendar_source_id})
            source_hashes.update({return_hash, cash_hash, calendar_hash})
            return_panel_provenance = {
                "snapshot_id": str(panel.snapshot_id),
                "cutoff_at": panel.cutoff_at.isoformat(),
                "provenance_ref": panel.provenance_ref,
                "return_source_id": return_source_id,
                "cash_source_id": cash_source_id,
                "calendar_source_id": calendar_source_id,
                "return_file_sha256": return_hash,
                "cash_file_sha256": cash_hash,
                "calendar_file_sha256": calendar_hash,
                "calendar_permission_revision_id": calendar_permission.revision_id,
                "return_revision_ids": panel_doc.get("return_revision_ids", []),
                "cash_revision_ids": panel_doc.get("cash_revision_ids", []),
                "observation_count": len(panel.observations),
                "instrument_count": len(panel.instrument_ids),
            }

        enriched = dict(document)
        enriched_cycle = dict(paper_cycle)
        enriched_cycle["quotes"] = enriched_quotes
        enriched_cycle["sectors"] = sectors
        if return_panel_provenance is not None:
            enriched_cycle["return_panel"] = panel_doc["return_panel"]
        enriched["paper_cycle"] = enriched_cycle
        prior_metadata = document.get("backtest_metadata", {})
        if not isinstance(prior_metadata, dict):
            raise ValueError("backtest_metadata must be an object when supplied")
        enriched["backtest_metadata"] = {
            **prior_metadata,
            **benchmark_metadata,
            "pit_enrichment": {
                "operation": "pit_restrictions_and_sector_enrichment",
                "input_file_sha256": hashlib.sha256(raw).hexdigest(),
                "decision_cutoff": decision_cutoff.isoformat(),
                "session_date": session_date.isoformat(),
                "permission_cutoff": args.permission_cutoff.isoformat(),
                "permission_use": use.value,
                "quote_revision_ids": quote_revision_ids,
                "restriction_revision_ids": restriction_revision_ids,
                "sector_revision_ids": sector_revision_ids,
                "benchmark_revision_ids": benchmark_revision_ids,
                "return_panel": return_panel_provenance,
                "permission_revision_ids": sorted(permission_revision_ids),
                "source_ids": sorted(source_ids),
                "source_hashes": sorted(source_hashes),
                "restriction_snapshot_count": len(restriction_revision_ids),
                "sector_classification_count": len(sector_revision_ids),
                "status": (
                    "ENRICHED_REQUIRES_TAX_AND_COVERAGE_REVIEW"
                    if return_panel_provenance is not None and len(benchmark_revision_ids) == 2
                    else "ENRICHED_REQUIRES_BENCHMARK_TAX_AND_COVERAGE_REVIEW"
                    if return_panel_provenance is not None
                    else "ENRICHED_REQUIRES_RETURN_PANEL_BENCHMARK_TAX_AND_COVERAGE_REVIEW"
                ),
            },
        }
        # This is an intermediate market-input stage: forecasts and the
        # aligned return panel are joined later by quant-m2-assemble-backtest.
        # Validate the restriction object and decision-time clocks here without
        # requiring those downstream fields prematurely.
        from quant_next.bot.input_bundle import (
            _parse_market_restrictions,
            _validate_market_restrictions_cutoff,
            PaperBundleError,
        )
        try:
            for index, quote in enumerate(enriched_quotes):
                restriction = _parse_market_restrictions(
                    quote.get("market_restrictions"),
                    f"paper_cycle.quotes[{index}].market_restrictions",
                )
                _validate_market_restrictions_cutoff(
                    restriction,
                    decision_cutoff,
                    f"paper_cycle.quotes[{index}].market_restrictions",
                )
            if set(sectors) != {str(item[1]) for item in parsed_ids}:
                raise PaperBundleError("PIT sectors must cover the quote universe exactly")
        except PaperBundleError as exc:
            raise ValueError(f"enriched market inputs failed restriction/sector validation: {exc}") from exc

        rendered = json.dumps(enriched, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.output.with_name(f".{args.output.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
            if args.output.exists():
                raise ValueError(f"output appeared during enrichment; refusing overwrite: {args.output}")
            os.replace(temporary, args.output)
        finally:
            if temporary.exists():
                temporary.unlink()
        _write_json(None, {
            "operation": "pit_market_input_enrichment",
            "status": "completed_requires_other_data_families",
            "output": str(args.output),
            "input_sha256": hashlib.sha256(raw).hexdigest(),
            "quote_count": len(quote_revision_ids),
            "restriction_count": len(restriction_revision_ids),
            "sector_count": len(sector_revision_ids),
            "return_panel_attached": return_panel_provenance is not None,
            "permission_revision_count": len(permission_revision_ids),
        })
        return 0
    finally:
        store.close()



def _load_exchange_calendar(
    args: argparse.Namespace,
    exchange: str,
    *,
    require_explicit_sessions: bool,
    require_verified_grade: bool = False,
) -> tuple[ExchangeCalendar, str, str]:
    """Load an exact session calendar, or an explicitly exploratory holiday approximation."""
    calendar = ExchangeCalendar(exchange=exchange)
    sessions_path = getattr(args, "calendar_sessions_csv", None)
    holidays_path = getattr(args, "calendar_holidays_csv", None)
    if sessions_path is not None and holidays_path is not None:
        raise ValueError("choose either --calendar-sessions-csv or --calendar-holidays-csv, not both")
    grade = CalendarGrade(args.calendar_grade)
    if sessions_path is not None:
        digest = calendar.load_session_csv(
            sessions_path,
            date_column=args.calendar_sessions_date_column,
            source_id=args.calendar_source_id,
            grade=grade,
            note=f"Operator-supplied {exchange} explicit session schedule; grade is an attestation.",
        )
        mode = "explicit_sessions"
    elif holidays_path is not None:
        if require_explicit_sessions:
            raise ValueError(
                "strict historical work requires --calendar-sessions-csv with every actual "
                "exchange session; a weekday/holiday approximation omits special sessions"
            )
        if grade is CalendarGrade.VERIFIED_OFFICIAL:
            raise ValueError(
                "a holiday-only file cannot be graded VERIFIED_OFFICIAL as a complete session "
                "schedule; use an explicit session CSV or an exploratory grade"
            )
        digest = calendar.load_holiday_csv(
            holidays_path,
            date_column=args.calendar_date_column,
            source_id=args.calendar_source_id,
            grade=grade,
            note=f"Operator-supplied {exchange} holiday list; weekdays are otherwise assumed.",
        )
        mode = "weekday_plus_holidays_approximation"
    else:
        raise ValueError("supply --calendar-sessions-csv (preferred) or --calendar-holidays-csv")
    if require_verified_grade and calendar.grade is not CalendarGrade.VERIFIED_OFFICIAL:
        raise ValueError("strict historical work requires a VERIFIED_OFFICIAL explicit session calendar")
    return calendar, digest, mode


def _download_nse_range(args: argparse.Namespace) -> int:
    if not args.confirm_public_report_use:
        raise ValueError(
            "download requires --confirm-public-report-use; the flag records "
            "your attestation and does not grant rights to chargeable bulk data"
        )
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    if args.delay_seconds < 0 or args.max_retries < 1 or args.timeout_seconds < 1:
        raise ValueError("delay must be non-negative; retries and timeout must be positive")
    calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
        args, "NSE", require_explicit_sessions=True,
    )
    sessions = tuple(calendar.trading_days(args.start_date, args.end_date))
    if not sessions:
        raise ValueError("the requested date range contains no NSE sessions in the supplied calendar")

    permission_use = SourceUse(args.use)
    store = PersistentPITStore(args.store_dir)
    try:
        registry = SourceRegistry(store)
        eod_authorization = registry.authorize(
            args.source_id,
            "eod_ohlcv",
            permission_use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        calendar_authorization = registry.authorize(
            args.calendar_source_id,
            "exchange_calendar",
            permission_use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        downloader = NSEArchiveDownloader(
            args.directory,
            delay_sec=args.delay_seconds,
            max_retries=args.max_retries,
            timeout_sec=args.timeout_seconds,
        )
        report = downloader.download_sessions(sessions)
        _write_json(args.output, {
            "schema_version": 1,
            "operation": "nse_public_report_download",
            "exchange": "NSE",
            "start_date": args.start_date.isoformat(),
            "end_date": args.end_date.isoformat(),
            "source_id": args.source_id,
            "permission_use": permission_use.value,
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "source_permission_revision_id": eod_authorization.revision_id,
            "calendar_source_id": args.calendar_source_id,
            "calendar_permission_revision_id": calendar_authorization.revision_id,
            "calendar_grade": calendar.grade.value,
            "calendar_mode": calendar_mode,
            "calendar_session_count": len(sessions),
            "calendar_file_sha256": calendar_sha,
            "operator_use_attestation": "CONFIRMED_NOT_INDEPENDENTLY_VERIFIED",
            "requested_sessions": report.requested,
            "downloaded": report.downloaded,
            "failed": report.failed,
            "skipped_existing": report.skipped_existing,
            "failed_dates": [day.isoformat() for day in report.failed_dates],
            "files": [
                {
                    "trade_date": item.trade_date.isoformat(),
                    "status": item.status,
                    "csv_path": item.file_path,
                    "bytes_downloaded": item.bytes_downloaded,
                    "error": item.error,
                    "archive_path": item.archive_path,
                    "archive_sha256": item.archive_sha256,
                    "csv_sha256": item.csv_sha256,
                }
                for item in report.results
            ],
            "next_step": "Import with the same --source-id and a valid permission cutoff; supply actual publication-time evidence before strict historical-public materialization.",
        })
        return 0 if report.failed == 0 else 1
    finally:
        store.close()


def _download_bse_range(args: argparse.Namespace) -> int:
    if not args.confirm_public_report_use:
        raise ValueError(
            "download requires --confirm-public-report-use; the flag records "
            "your attestation and does not grant rights to chargeable bulk data"
        )
    if args.end_date < args.start_date:
        raise ValueError("--end-date must be on or after --start-date")
    if (
        not isinstance(args.delay_seconds, (int, float))
        or isinstance(args.delay_seconds, bool)
        or not math.isfinite(args.delay_seconds)
        or args.delay_seconds < 0
        or isinstance(args.max_retries, bool)
        or not isinstance(args.max_retries, int)
        or args.max_retries < 1
        or isinstance(args.timeout_seconds, bool)
        or not isinstance(args.timeout_seconds, int)
        or args.timeout_seconds < 1
    ):
        raise ValueError("delay must be finite/non-negative; retries and timeout must be positive")

    calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
        args, "BSE", require_explicit_sessions=True,
    )
    sessions = tuple(calendar.trading_days(args.start_date, args.end_date))
    if not sessions:
        raise ValueError("the requested date range contains no BSE sessions in the supplied calendar")

    permission_use = SourceUse(args.use)
    store = PersistentPITStore(args.store_dir)
    try:
        registry = SourceRegistry(store)
        eod_authorization = registry.authorize(
            args.source_id,
            "eod_ohlcv",
            permission_use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        calendar_authorization = registry.authorize(
            args.calendar_source_id,
            "exchange_calendar",
            permission_use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        downloader = BSEUDiffArchiveDownloader(
            args.directory,
            delay_sec=args.delay_seconds,
            max_retries=args.max_retries,
            timeout_sec=args.timeout_seconds,
        )
        report = downloader.download_sessions(sessions)
        _write_json(args.output, {
            "schema_version": 1,
            "operation": "bse_public_report_download",
            "exchange": "BSE",
            "format": "UDIFF_EQUITY",
            "start_date": args.start_date.isoformat(),
            "end_date": args.end_date.isoformat(),
            "source_id": args.source_id,
            "permission_use": permission_use.value,
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "source_permission_revision_id": eod_authorization.revision_id,
            "calendar_source_id": args.calendar_source_id,
            "calendar_permission_revision_id": calendar_authorization.revision_id,
            "calendar_grade": calendar.grade.value,
            "calendar_mode": calendar_mode,
            "calendar_session_count": len(sessions),
            "calendar_file_sha256": calendar_sha,
            "operator_use_attestation": "CONFIRMED_NOT_INDEPENDENTLY_VERIFIED",
            "requested_sessions": report.requested,
            "downloaded": report.downloaded,
            "failed": report.failed,
            "skipped_existing": report.skipped_existing,
            "failed_dates": [day.isoformat() for day in report.failed_dates],
            "files": [
                {
                    "trade_date": item.trade_date.isoformat(),
                    "status": item.status,
                    "csv_path": item.file_path,
                    "bytes_downloaded": item.bytes_downloaded,
                    "row_count": item.row_count,
                    "error": item.error,
                    "archive_path": item.archive_path,
                    "archive_sha256": item.archive_sha256,
                    "csv_sha256": item.csv_sha256,
                }
                for item in report.results
            ],
            "next_step": (
                "Import with quant-m2-data ingest-local --exchange BSE and the same "
                "--source-id; supply actual publication-time evidence before strict "
                "historical-public materialization."
            ),
        })
        return 0 if report.failed == 0 else 1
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
        calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
            args,
            args.exchange,
            require_explicit_sessions=not args.allow_incomplete_session_calendar,
            require_verified_grade=not args.allow_incomplete_session_calendar,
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
            "calendar_mode": calendar_mode,
            "feature_store": "APPENDED",
            "forecast_training": "NOT_PERFORMED",
            "benchmark_or_tax_materialization": "NOT_PERFORMED",
        })
        return 0
    finally:
        store.close()


def _export_pit_universe(args: argparse.Namespace) -> int:
    """Export a PIT security-master universe with bitemporal permissions."""
    if not (args.store_dir / "pit.duckdb").exists():
        raise ValueError(f"PIT store does not exist: {args.store_dir}")
    if args.minimum_listing_sessions < 0:
        raise ValueError("--minimum-listing-sessions cannot be negative")
    raw_series = [item.strip().upper() for item in args.allowed_series.split(",") if item.strip()]
    if not raw_series:
        raise ValueError("--allowed-series must contain at least one explicit series")
    if len(raw_series) != len(set(raw_series)):
        raise ValueError("--allowed-series contains duplicate values")
    series_policy = frozenset(raw_series)
    data_grade = PITUniverseDataGrade(args.data_grade)
    if data_grade is PITUniverseDataGrade.VERIFIED_EXCHANGE:
        if not args.confirm_verified_exchange_universe:
            raise ValueError(
                "VERIFIED_EXCHANGE requires --confirm-verified-exchange-universe; "
                "this flag is an operator attestation, not independent verification"
            )
        if args.allow_incomplete_session_calendar:
            raise ValueError("VERIFIED_EXCHANGE is incompatible with an incomplete session calendar")

    store = PersistentPITStore(args.store_dir)
    try:
        calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
            args,
            args.exchange,
            require_explicit_sessions=not args.allow_incomplete_session_calendar,
            require_verified_grade=not args.allow_incomplete_session_calendar,
        )
        if args.as_of_date not in calendar.trading_days(args.as_of_date, args.as_of_date):
            raise ValueError("--as-of-date must be an exchange session in the supplied calendar")
        registry = SourceRegistry(store)
        use = SourceUse(args.use)
        calendar_authorization = registry.authorize(
            args.calendar_source_id,
            "exchange_calendar",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        security_master = PITSecurityMaster(store)
        builder = PITInstrumentUniverseBuilder(
            security_master,
            calendar,
            data_grade=data_grade,
        )
        snapshot = builder.build(
            exchange=args.exchange,
            as_of=args.as_of_date,
            knowledge_cutoff=args.knowledge_cutoff,
            allowed_series=series_policy,
            minimum_listing_sessions=args.minimum_listing_sessions,
            mode=TemporalMode(args.mode),
        )

        source_authorizations = {}
        for source_id in sorted({member.source_id for member in snapshot.members}):
            authorization = registry.authorize(
                source_id,
                "security_master",
                use,
                knowledge_cutoff=args.permission_cutoff,
                effective_at=args.permission_cutoff,
                mode=TemporalMode.SYSTEM_REPLAY,
            )
            source_authorizations[source_id] = {
                "permission_revision_id": authorization.revision_id,
                "licence_document_sha256": authorization.source_document_sha256,
                "review_reference": authorization.review_reference,
                "reviewer": authorization.reviewer,
                "permission_status": authorization.permission_status.value,
            }

        output_path = args.output
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = output_path.with_suffix(output_path.suffix + ".tmp")
        fields = [
            "instrument_id", "exchange", "symbol", "isin", "issuer_id", "series",
            "listing_date", "sessions_since_listing", "security_revision_id",
            "source_id", "history_window_20", "history_window_63",
        ]
        try:
            with temporary.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                for member in snapshot.members:
                    writer.writerow({
                        "instrument_id": str(member.instrument_id),
                        "exchange": member.exchange,
                        "symbol": member.symbol,
                        "isin": member.isin or "",
                        "issuer_id": member.issuer_id or "",
                        "series": member.series or "",
                        "listing_date": member.listing_date.isoformat(),
                        "sessions_since_listing": member.sessions_since_listing,
                        "security_revision_id": member.security_revision_id,
                        "source_id": member.source_id,
                        "history_window_20": ";".join(
                            day.isoformat() for day in member.history_window_20
                        ),
                        "history_window_63": ";".join(
                            day.isoformat() for day in member.history_window_63
                        ),
                    })
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, output_path)
        finally:
            temporary.unlink(missing_ok=True)

        csv_hash = hashlib.sha256(output_path.read_bytes()).hexdigest()
        report = {
            "schema_version": 1,
            "operation": "pit_universe_export",
            "exchange": snapshot.exchange,
            "as_of_date": snapshot.as_of.isoformat(),
            "knowledge_cutoff": snapshot.knowledge_cutoff.isoformat(),
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "permission_use": use.value,
            "temporal_mode": args.mode,
            "allowed_series": sorted(series_policy),
            "minimum_listing_sessions": args.minimum_listing_sessions,
            "data_grade": snapshot.data_grade.value,
            "data_grade_attestation": (
                "OPERATOR_ATTESTED_NOT_INDEPENDENTLY_VERIFIED"
                if snapshot.data_grade is PITUniverseDataGrade.VERIFIED_EXCHANGE
                else "NOT_ASSERTED_VERIFIED_EXCHANGE"
            ),
            "calendar_grade": snapshot.calendar_grade.value,
            "calendar_mode": calendar_mode,
            "calendar_file_sha256": calendar_sha,
            "calendar_permission_revision_id": calendar_authorization.revision_id,
            "security_source_permissions": source_authorizations,
            "session_window_20": [day.isoformat() for day in snapshot.session_window_20],
            "session_window_63": [day.isoformat() for day in snapshot.session_window_63],
            "members": len(snapshot.members),
            "excluded_unknown_listing_date": snapshot.excluded_unknown_listing_date,
            "excluded_below_minimum_seasoning": snapshot.excluded_below_minimum_seasoning,
            "instrument_ids_csv": str(output_path),
            "instrument_ids_csv_sha256": csv_hash,
            "next_command": "quant-m2-data materialize-features-batch",
        }
        _write_json(args.report_output, report)
        return 0
    finally:
        store.close()



def _materialize_features_batch(args: argparse.Namespace) -> int:
    """Materialize one decision session for an explicit, reviewed instrument universe."""
    if not (args.store_dir / "pit.duckdb").exists():
        raise ValueError(f"PIT store does not exist: {args.store_dir}")
    if args.as_of_date < args.start_date:
        raise ValueError("--as-of-date must be on or after --start-date")
    instrument_ids, instrument_file_sha256 = _read_instrument_ids(args.instrument_ids_file)
    raw_series = [item.strip().upper() for item in args.series.split(",") if item.strip()]
    if not raw_series:
        raise ValueError("--series must contain at least one comma-separated series")
    if len(raw_series) != len(set(raw_series)):
        raise ValueError("--series contains duplicate values")
    if not re.fullmatch(r"[A-Z]{3}", args.currency):
        raise ValueError("--currency must be a three-letter uppercase ISO code")
    series = tuple(raw_series)

    store = PersistentPITStore(args.store_dir)
    try:
        calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
            args,
            args.exchange,
            require_explicit_sessions=not args.allow_incomplete_session_calendar,
            require_verified_grade=not args.allow_incomplete_session_calendar,
        )
        security_master = PITSecurityMaster(store)
        universe = PITInstrumentUniverseBuilder(security_master, calendar)
        ingestion = NSEIngestionEngine(
            pit_store=store,
            provider=NSEBhavcopyProvider(),
            identity_resolver=PITIdentityResolver(store=store),
        )
        pipeline = CanonicalHistoricalPipeline(
            store,
            ingestion,
            security_master,
            universe,
            SourceRegistry(store),
            bse_provider=BSEBhavcopyProvider(),
        )
        materializer = CanonicalHistoricalFeatureMaterializer(
            pipeline,
            calendar,
            feature_store=PITFeatureStore(store),
            currency=args.currency,
            require_complete_sessions=not args.allow_incomplete_session_calendar,
        )
        results = []
        failures = 0
        for instrument_id in instrument_ids:
            try:
                result = materializer.materialize_session(
                    instrument_id,
                    args.start_date,
                    args.as_of_date,
                    args.decision_cutoff,
                    permission_cutoff=args.permission_cutoff,
                    use=SourceUse(args.use),
                    mode=TemporalMode(args.mode),
                    series=series,
                    persist=True,
                )
                results.append({
                    "instrument_id": str(result.instrument_id),
                    "status": "materialized",
                    "raw_bar_count": result.raw_bar_count,
                    "adjusted_bar_count": len(result.adjusted_bars),
                    "feature_snapshot_count": len(result.feature_snapshots),
                    "adjustment_basis_id": result.adjustment_basis_id,
                    "corporate_action_revisions": list(result.corporate_action_revisions),
                    "source_ids": list(result.source_ids),
                    "source_hashes": list(result.source_hashes),
                    "calendar_grade": result.calendar_grade,
                })
            except Exception as exc:
                failures += 1
                results.append({
                    "instrument_id": str(instrument_id),
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                if args.fail_fast:
                    break

        attempted = len(results)
        skipped_ids = [str(value) for value in instrument_ids[attempted:]]
        successes = sum(1 for row in results if row["status"] == "materialized")
        payload = {
            "schema_version": 1,
            "operation": "canonical_pit_feature_batch_materialization",
            "exchange": args.exchange,
            "start_date": args.start_date.isoformat(),
            "as_of_date": args.as_of_date.isoformat(),
            "decision_cutoff": args.decision_cutoff.isoformat(),
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "permission_use": args.use,
            "temporal_mode": args.mode,
            "series": list(series),
            "currency": args.currency,
            "instrument_ids_file_sha256": instrument_file_sha256,
            "requested_instruments": len(instrument_ids),
            "attempted_instruments": attempted,
            "materialized_instruments": successes,
            "failed_instruments": failures,
            "not_attempted_instruments": skipped_ids,
            "calendar_grade": calendar.grade.value,
            "calendar_file_sha256": calendar_sha,
            "calendar_mode": calendar_mode,
            "allow_incomplete_session_calendar": args.allow_incomplete_session_calendar,
            "feature_store": "APPENDED",
            "results": results,
            "status": "complete" if failures == 0 and not skipped_ids else "partial",
            "forecast_training": "NOT_PERFORMED",
            "benchmark_or_tax_materialization": "NOT_PERFORMED",
        }
        _write_json(args.output, payload)
        return 0 if failures == 0 and not skipped_ids else 1
    finally:
        store.close()



def _fit_pit_forecaster(args: argparse.Namespace) -> int:
    if not args.dataset_json.exists() or not args.dataset_json.is_file():
        raise ValueError(f"dataset bundle does not exist: {args.dataset_json}")
    raw_bytes = args.dataset_json.read_bytes()
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("dataset bundle must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise ValueError("unsupported PIT dataset bundle schema")
    supplied_bundle_hash = payload.get("dataset_bundle_sha256")
    if not isinstance(supplied_bundle_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied_bundle_hash):
        raise ValueError("dataset bundle is missing a valid dataset_bundle_sha256")
    unhashed = dict(payload)
    del unhashed["dataset_bundle_sha256"]
    canonical = json.dumps(
        unhashed, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    computed_bundle_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if computed_bundle_hash != supplied_bundle_hash:
        raise ValueError("dataset bundle integrity check failed")
    if payload.get("operation") != "pit_training_dataset":
        raise ValueError("input is not a PIT training dataset bundle")
    dataset_cutoff = _iso_date(payload.get("dataset_cutoff", ""))
    if args.evaluation_cutoff > dataset_cutoff:
        raise ValueError("evaluation cutoff cannot exceed the dataset cutoff")
    if not isinstance(payload.get("examples"), list) or not payload["examples"]:
        raise ValueError("dataset bundle contains no training examples")

    examples = []
    for index, item in enumerate(payload["examples"], start=1):
        if not isinstance(item, dict):
            raise ValueError(f"dataset example {index} must be an object")
        if not item.get("label_snapshot_id"):
            raise ValueError(f"dataset example {index} lacks label source provenance")
        features = item.get("features")
        if not isinstance(features, dict) or not features:
            raise ValueError(f"dataset example {index} has no feature vector")
        try:
            examples.append(PITTrainingExample(
                instrument_id=UUID(item["instrument_id"]),
                feature_as_of=_iso_date(item["feature_as_of"]),
                target_start=_iso_date(item["target_start"]),
                target_end=_iso_date(item["target_end"]),
                target_horizon_sessions=int(item["target_horizon_sessions"]),
                feature_snapshot_id=item["feature_snapshot_id"],
                feature_version=item["feature_version"],
                features={key: Decimal(value) for key, value in features.items()},
                target_return=Decimal(item["target_return"]),
                label_snapshot_id=item["label_snapshot_id"],
            ))
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError(f"invalid PIT training example {index}: {exc}") from exc

    config = PITDistributionalConfig(
        ridge=PITLinearRidgeConfig(
            ridge_alpha=Decimal(args.ridge_alpha),
            minimum_samples=args.minimum_training_samples,
        ),
        minimum_residual_samples=args.minimum_residual_samples,
        minimum_evaluation_samples=args.minimum_evaluation_samples,
        nominal_interval_coverage=Decimal(args.nominal_interval_coverage),
    )
    model = PITDistributionalForecaster.fit(
        tuple(examples),
        training_cutoff=args.training_cutoff,
        evaluation_start=args.evaluation_start,
        evaluation_cutoff=args.evaluation_cutoff,
        config=config,
    )
    model_artifact_sha256 = model.save(args.model_output)
    report = model.training_report
    metrics = report.calibration.metrics
    output = {
        "schema_version": 1,
        "operation": "pit_distributional_forecaster_fit",
        "dataset_bundle_sha256": supplied_bundle_hash,
        "dataset_cutoff": dataset_cutoff.isoformat(),
        "training_cutoff": report.training_cutoff.isoformat(),
        "residual_pool_end": report.residual_pool_end.isoformat(),
        "evaluation_start": metrics.evaluation_start.isoformat(),
        "evaluation_end": report.evaluation_end.isoformat(),
        "model_id": model.model_id,
        "model_version": model.model_version,
        "model_artifact_sha256": model_artifact_sha256,
        "model_artifact_path": str(args.model_output),
        "training_sample_count": report.training_sample_count,
        "residual_sample_count": report.residual_sample_count,
        "evaluation_sample_count": report.evaluation_sample_count,
        "residual_pool_sha256": report.residual_pool_sha256,
        "evaluation_report_sha256": report.evaluation_report_sha256,
        "metrics": {
            "sample_count": metrics.sample_count,
            "calibrated": metrics.calibrated,
            "method": metrics.method,
            "brier_score": str(metrics.brier_score) if metrics.brier_score is not None else None,
            "conformal_interval_coverage": (
                str(metrics.conformal_interval_coverage)
                if metrics.conformal_interval_coverage is not None else None
            ),
            "nominal_interval_coverage": (
                str(metrics.nominal_interval_coverage)
                if metrics.nominal_interval_coverage is not None else None
            ),
            "mean_absolute_calibration_error": (
                str(metrics.mean_absolute_calibration_error)
                if metrics.mean_absolute_calibration_error is not None else None
            ),
            "mean_pinball_loss": str(report.calibration.mean_pinball_loss),
            "expected_return_mae": str(report.calibration.expected_return_mae),
            "observed_positive_rate": str(report.calibration.observed_positive_rate),
            "quantile_hit_rates": [
                {"quantile": str(level), "hit_rate": str(rate)}
                for level, rate in report.calibration.quantile_hit_rates
            ],
        },
        "approval_required": True,
        "allocation_eligible": model.allocation_eligible,
        "promotion": "NOT_PERFORMED",
        "real_money_execution": "NOT_PERFORMED",
    }
    _write_json(args.report_output, output)
    return 0



def _forecast_pit_session(args: argparse.Namespace) -> int:
    if not args.store_dir.is_dir() or not (args.store_dir / "pit.duckdb").exists():
        raise ValueError(f"PIT store does not exist: {args.store_dir}")
    if not args.model_json.is_file():
        raise ValueError(f"forecast model artifact does not exist: {args.model_json}")
    if not args.request_json.is_file():
        raise ValueError(f"forecast request file does not exist: {args.request_json}")

    model_bytes = args.model_json.read_bytes()
    model_sha256 = hashlib.sha256(model_bytes).hexdigest()
    forecaster = PITDistributionalForecaster.load(args.model_json)
    request_bytes = args.request_json.read_bytes()
    try:
        payload = json.loads(request_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("forecast request must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise ValueError("forecast request schema_version must be integer 1")
    if payload.get("operation") != "pit_forecast_session":
        raise ValueError("forecast request operation must be pit_forecast_session")
    raw_requests = payload.get("requests")
    if not isinstance(raw_requests, list) or not raw_requests:
        raise ValueError("forecast request must contain a non-empty requests array")
    mode = TemporalMode(args.mode)

    approval = None
    if args.approval_json is not None:
        if not args.approval_json.is_file():
            raise ValueError(f"approval file does not exist: {args.approval_json}")
        try:
            approval_raw = json.loads(args.approval_json.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("approval file must be readable UTF-8 JSON") from exc
        if not isinstance(approval_raw, dict):
            raise ValueError("approval file must contain a JSON object")
        try:
            approval = PITCalibrationApproval(
                model_id=approval_raw["model_id"],
                evaluation_report_sha256=approval_raw["evaluation_report_sha256"],
                reviewer_ref=approval_raw["reviewer_ref"],
                approved_at=_iso_datetime(approval_raw["approved_at"]),
                rationale=approval_raw["rationale"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid PIT calibration approval: {exc}") from exc

    parsed_requests = []
    seen = set()
    for index, raw in enumerate(raw_requests):
        label = f"requests[{index}]"
        if not isinstance(raw, dict):
            raise ValueError(f"{label} must be an object")
        try:
            instrument_id = UUID(raw["instrument_id"])
            feature_as_of = _iso_date(raw["feature_as_of"])
            cutoff_at = _iso_datetime(raw["cutoff_at"])
            data_grade = ForecastDataGrade(raw.get("data_grade", ForecastDataGrade.UNVERIFIED.value))
            duration_raw = raw["duration"]
            if not isinstance(duration_raw, dict):
                raise ValueError("duration must be an object")
            duration = DurationDistribution(
                expected_sessions=Decimal(str(duration_raw["expected_sessions"])),
                q10_sessions=Decimal(str(duration_raw["q10_sessions"])),
                q50_sessions=Decimal(str(duration_raw["q50_sessions"])),
                q90_sessions=Decimal(str(duration_raw["q90_sessions"])),
                probability_thesis_invalidated_before_horizon=(
                    Decimal(str(duration_raw["probability_thesis_invalidated_before_horizon"]))
                    if duration_raw.get("probability_thesis_invalidated_before_horizon") is not None
                    else None
                ),
            )
            request = PITFeatureForecastRequest(
                instrument_id=instrument_id,
                feature_as_of=feature_as_of,
                cutoff_at=cutoff_at,
                data_grade=data_grade,
                out_of_distribution_score=Decimal(str(raw["out_of_distribution_score"])),
                estimated_round_trip_cost=Decimal(str(raw["estimated_round_trip_cost"])),
                duration=duration,
            )
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError(f"invalid {label}: {exc}") from exc
        key = (request.instrument_id, request.feature_as_of, request.cutoff_at)
        if key in seen:
            raise ValueError(f"duplicate forecast request for instrument/session: {label}")
        seen.add(key)
        parsed_requests.append(request)

    session_dates = {request.feature_as_of for request in parsed_requests}
    cutoffs = {request.cutoff_at for request in parsed_requests}
    if len(session_dates) != 1 or len(cutoffs) != 1:
        raise ValueError("all forecast requests must share one feature_as_of session and one cutoff_at")
    feature_as_of = next(iter(session_dates))
    cutoff_at = next(iter(cutoffs))

    store = PersistentPITStore(args.store_dir)
    try:
        builder = PITFeatureForecastBuilder(PITFeatureStore(store), forecaster)
        results = []
        for request in sorted(parsed_requests, key=lambda item: item.instrument_id.hex):
            built = builder.build(request, mode=mode, approval=approval)
            forecast = built.forecast
            horizon = forecast.horizons[0].horizon_sessions
            eligible, eligibility_reason = forecast.allocation_eligibility(horizon)
            results.append({
                "forecast": forecast_to_paper_bundle_dict(forecast),
                "provenance": {
                    "input_snapshot_id": built.input_snapshot_id,
                    "feature_revision_ids": list(built.feature_revision_ids),
                    "source_ids": list(built.source_ids),
                    "source_hashes": list(built.source_hashes),
                    "allocation_eligible": eligible,
                    "allocation_eligibility_reason": eligibility_reason,
                },
            })
        output = {
            "schema_version": 1,
            "operation": "pit_forecast_session",
            "temporal_mode": mode.value,
            "feature_as_of": feature_as_of.isoformat(),
            "cutoff_at": cutoff_at.isoformat(),
            "model_id": forecaster.model_id,
            "model_version": forecaster.model_version,
            "model_artifact_sha256": model_sha256,
            "request_sha256": hashlib.sha256(request_bytes).hexdigest(),
            "approval_required": True,
            "approval_supplied": approval is not None,
            "promotion": "NOT_PERFORMED",
            "real_money_execution": "NOT_PERFORMED",
            "forecasts": results,
            "limitations": [
                "OOD score, estimated round-trip cost and duration distribution are explicit caller-supplied assumptions.",
                "This command does not create quotes, ADV, restrictions, sectors, return panels, benchmarks or tax estimates.",
                "Unapproved or non-VERIFIED_PIT forecasts remain allocation-ineligible.",
                "A successful forecast build is not a strategy backtest, profitability claim or promotion decision.",
            ],
        }
        _write_json(args.output, output)
    finally:
        store.close()
    print(json.dumps({
        "status": "completed",
        "forecast_count": len(parsed_requests),
        "allocation_eligible_count": sum(
            bool(item["provenance"]["allocation_eligible"]) for item in results
        ),
        "output": str(args.output),
    }, indent=2))
    return 0


def _walk_forward_pit_forecaster(args: argparse.Namespace) -> int:
    if not args.split_manifest_json.exists() or not args.split_manifest_json.is_file():
        raise ValueError(f"split manifest does not exist: {args.split_manifest_json}")
    raw = args.split_manifest_json.read_bytes()
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("split manifest must be valid UTF-8 JSON") from exc
    if not isinstance(manifest, list) or len(manifest) < 2:
        raise ValueError("walk-forward manifest must contain at least two chronological folds")
    folds = []
    previous = None
    for index, item in enumerate(manifest, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"fold {index} must be an object")
        try:
            training_cutoff = _iso_date(item["training_cutoff"])
            evaluation_start = _iso_date(item["evaluation_start"])
            evaluation_cutoff = _iso_date(item["evaluation_cutoff"])
        except (KeyError, TypeError) as exc:
            raise ValueError(f"fold {index} must define all three split dates") from exc
        if not training_cutoff < evaluation_start < evaluation_cutoff:
            raise ValueError(f"fold {index} must satisfy training_cutoff < evaluation_start < evaluation_cutoff")
        if previous is not None:
            if training_cutoff <= previous["training_cutoff"]:
                raise ValueError("walk-forward training cutoffs must strictly increase")
            if not previous["evaluation_start"] <= training_cutoff <= previous["evaluation_cutoff"]:
                raise ValueError("each later training cutoff must fall inside the prior fold's OOS window")
            if evaluation_start < previous["evaluation_cutoff"]:
                raise ValueError("walk-forward OOS evaluation windows must not overlap")
        fold = {
            "fold": index,
            "training_cutoff": training_cutoff,
            "evaluation_start": evaluation_start,
            "evaluation_cutoff": evaluation_cutoff,
        }
        folds.append(fold)
        previous = fold

    args.model_output_dir.mkdir(parents=True, exist_ok=True)
    fold_reports = []
    for fold in folds:
        number = fold["fold"]
        model_path = args.model_output_dir / f"fold-{number:02d}-model.json"
        report_path = args.model_output_dir / f"fold-{number:02d}-report.json"
        fold_args = argparse.Namespace(
            dataset_json=args.dataset_json,
            training_cutoff=fold["training_cutoff"],
            evaluation_start=fold["evaluation_start"],
            evaluation_cutoff=fold["evaluation_cutoff"],
            minimum_training_samples=args.minimum_training_samples,
            minimum_residual_samples=args.minimum_residual_samples,
            minimum_evaluation_samples=args.minimum_evaluation_samples,
            ridge_alpha=args.ridge_alpha,
            nominal_interval_coverage=args.nominal_interval_coverage,
            model_output=model_path,
            report_output=report_path,
        )
        _fit_pit_forecaster(fold_args)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        fold_reports.append({
            "fold": number,
            "training_cutoff": fold["training_cutoff"].isoformat(),
            "evaluation_start": fold["evaluation_start"].isoformat(),
            "evaluation_cutoff": fold["evaluation_cutoff"].isoformat(),
            "model_id": report["model_id"],
            "model_version": report["model_version"],
            "model_artifact_sha256": report["model_artifact_sha256"],
            "evaluation_report_sha256": report["evaluation_report_sha256"],
            "training_sample_count": report["training_sample_count"],
            "residual_sample_count": report["residual_sample_count"],
            "evaluation_sample_count": report["evaluation_sample_count"],
            "metrics": report["metrics"],
            "approval_required": report["approval_required"],
            "allocation_eligible": report["allocation_eligible"],
        })
    dataset_payload = json.loads(args.dataset_json.read_text(encoding="utf-8"))
    summary = {
        "schema_version": 1,
        "operation": "pit_distributional_walk_forward",
        "dataset_bundle_sha256": dataset_payload.get("dataset_bundle_sha256"),
        "split_manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "fold_count": len(fold_reports),
        "folds": fold_reports,
        "total_oos_observations": sum(row["evaluation_sample_count"] for row in fold_reports),
        "allocation_eligible": False,
        "promotion": "NOT_PERFORMED",
        "real_money_execution": "NOT_PERFORMED",
    }
    _write_json(args.report_output, summary)
    return 0


def _read_instrument_ids(path: Path) -> tuple[tuple[UUID, ...], str]:
    if not path.exists() or not path.is_file():
        raise ValueError(f"instrument ID file does not exist: {path}")
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(text.splitlines()))
    if not rows:
        raise ValueError("instrument ID file is empty")
    if rows[0] and rows[0][0].strip().lower() == "instrument_id":
        values = [row[0].strip() for row in rows[1:] if row and row[0].strip()]
    else:
        values = [row[0].strip() for row in rows if row and row[0].strip()]
    if not values:
        raise ValueError("instrument ID file contains no instrument IDs")
    instruments = []
    for index, value in enumerate(values, start=1):
        try:
            parsed = UUID(value)
        except ValueError as exc:
            raise ValueError(f"invalid canonical UUID at instrument list row {index}: {value!r}") from exc
        if str(parsed) != value.lower():
            raise ValueError(f"instrument ID at row {index} must use canonical UUID notation")
        instruments.append(parsed)
    if len(instruments) != len(set(instruments)):
        raise ValueError("instrument ID file contains duplicates")
    return tuple(instruments), hashlib.sha256(raw).hexdigest()


def _build_pit_training_dataset(args: argparse.Namespace) -> int:
    if not (args.store_dir / "pit.duckdb").exists():
        raise ValueError(f"PIT store does not exist: {args.store_dir}")
    if args.dataset_cutoff < args.start_date:
        raise ValueError("--dataset-cutoff must be on or after --start-date")
    instrument_ids, instrument_file_sha256 = _read_instrument_ids(args.instrument_ids_file)
    try:
        session_time = dt_time.fromisoformat(args.session_cutoff_time)
    except ValueError as exc:
        raise ValueError("--session-cutoff-time must be an ISO time such as 23:59:00") from exc
    if session_time.tzinfo is not None:
        raise ValueError("--session-cutoff-time must not include a timezone; Asia/Kolkata is used")
    ist = ZoneInfo("Asia/Kolkata")
    if (
        not isinstance(args.training_knowledge_cutoff, datetime)
        or args.training_knowledge_cutoff.tzinfo is None
        or args.training_knowledge_cutoff.utcoffset() is None
    ):
        raise ValueError("--training-knowledge-cutoff must be timezone-aware")
    if args.training_knowledge_cutoff.astimezone(ist).date() != args.dataset_cutoff:
        raise ValueError("--training-knowledge-cutoff must fall on --dataset-cutoff in Asia/Kolkata")
    if (
        not isinstance(args.permission_cutoff, datetime)
        or args.permission_cutoff.tzinfo is None
        or args.permission_cutoff.utcoffset() is None
    ):
        raise ValueError("--permission-cutoff must be timezone-aware")
    if not isinstance(args.use, str) or args.use not in {item.value for item in SourceUse}:
        raise ValueError("--use is invalid")
    mode = TemporalMode(args.mode)
    use = SourceUse(args.use)

    store = PersistentPITStore(args.store_dir)
    run_id = uuid4().hex
    started_at = datetime.now(timezone.utc)
    store.record_ingestion_run(
        run_id=run_id,
        source_id="pit_training_dataset_builder",
        started_at=started_at,
        parser_version="pit-dataset-v1",
        notes="Started operator-driven point-in-time dataset build.",
    )
    run_error = None
    rows_written = 0
    try:
        calendar, calendar_sha, calendar_mode = _load_exchange_calendar(
            args,
            args.exchange,
            require_explicit_sessions=not args.allow_incomplete_session_calendar,
            require_verified_grade=not args.allow_incomplete_session_calendar,
        )
        if not args.allow_incomplete_session_calendar and (
            not calendar.has_explicit_sessions
            or calendar.grade is not CalendarGrade.VERIFIED_OFFICIAL
        ):
            raise ValueError(
                "strict dataset build requires an explicit VERIFIED_OFFICIAL session_date calendar"
            )
        sessions = tuple(calendar.trading_days(args.start_date, args.dataset_cutoff))
        if not sessions or sessions[-1] != args.dataset_cutoff:
            raise ValueError("--dataset-cutoff must be a trading session in the supplied calendar")
        session_cutoffs = {
            day: datetime.combine(day, session_time, tzinfo=ist)
            for day in sessions
        }
        if args.training_knowledge_cutoff < session_cutoffs[args.dataset_cutoff]:
            raise ValueError("training knowledge cutoff must be no earlier than the dataset session cutoff")

        security_master = PITSecurityMaster(store)
        universe = PITInstrumentUniverseBuilder(security_master, calendar)
        ingestion = NSEIngestionEngine(
            pit_store=store,
            provider=NSEBhavcopyProvider(),
            identity_resolver=PITIdentityResolver(store=store),
        )
        pipeline = CanonicalHistoricalPipeline(
            store, ingestion, security_master, universe, SourceRegistry(store),
            bse_provider=BSEBhavcopyProvider(),
        )
        feature_store = PITFeatureStore(store) if args.persist_features else None
        feature_config = PITFeatureEngineeringConfig()
        required_bars = feature_config.required_bars
        if len(sessions) <= required_bars:
            raise ValueError(
                f"need more than {required_bars} exchange sessions for at least one matured feature/label candidate"
            )
        materializer = CanonicalHistoricalFeatureMaterializer(
            pipeline,
            calendar,
            feature_config=feature_config,
            feature_store=feature_store,
            currency=args.currency,
            require_complete_sessions=not args.allow_incomplete_session_calendar,
        )
        feature_snapshots = []
        label_bars = []
        source_ids = set()
        source_hashes = set()
        ca_revision_ids = set()
        features_built = 0
        # At each session cutoff, compute features only from information
        # visible by that cutoff. The label-price panel is materialized once
        # at the final dataset knowledge cutoff, separately from predictors.
        decision_sessions = sessions[required_bars - 1:-1]
        for instrument_id in instrument_ids:
            for decision_day in decision_sessions:
                result = materializer.materialize_session(
                    instrument_id,
                    args.start_date,
                    decision_day,
                    session_cutoffs[decision_day],
                    permission_cutoff=args.permission_cutoff,
                    use=use,
                    mode=mode,
                    series=(args.series,),
                    persist=args.persist_features,
                )
                feature_snapshots.extend(result.feature_snapshots)
                features_built += len(result.feature_snapshots)
                source_ids.update(result.source_ids)
                source_hashes.update(result.source_hashes)
                ca_revision_ids.update(result.corporate_action_revisions)

            bars, _basis_id, revision_ids = materializer.build_adjusted_bars(
                instrument_id,
                args.start_date,
                args.dataset_cutoff,
                args.training_knowledge_cutoff,
                permission_cutoff=args.permission_cutoff,
                use=use,
                mode=mode,
                series=(args.series,),
            )
            label_bars.extend(bars)
            source_ids.update(bar.source_id for bar in bars)
            source_hashes.update(bar.source_hash for bar in bars)
            ca_revision_ids.update(revision_ids)

        examples, report = PITTrainingDatasetBuilder().build(
            feature_snapshots,
            label_bars,
            expected_sessions=sessions,
            session_cutoffs=session_cutoffs,
            training_cutoff=args.dataset_cutoff,
            training_knowledge_cutoff=args.training_knowledge_cutoff,
            horizon_sessions=args.horizon_sessions,
            required_features=(
                "momentum_12_1",
                "short_term_reversal_1m",
                "realized_volatility_63",
                "average_daily_turnover_20",
                "price_vs_sma_50",
            ),
            mode=mode,
            sample_stride_sessions=args.sample_stride_sessions,
        )
        if not examples:
            raise ValueError("no matured, non-overlapping training examples were produced")
        payload = {
            "schema_version": 1,
            "operation": "pit_training_dataset",
            "dataset_cutoff": args.dataset_cutoff.isoformat(),
            "training_knowledge_cutoff": args.training_knowledge_cutoff.isoformat(),
            "temporal_mode": mode.value,
            "exchange": args.exchange,
            "series": args.series,
            "currency": args.currency,
            "horizon_sessions": args.horizon_sessions,
            "required_features": [
                "momentum_12_1",
                "short_term_reversal_1m",
                "realized_volatility_63",
                "average_daily_turnover_20",
                "price_vs_sma_50",
            ],
            "feature_version": feature_config.feature_version,
            "instrument_ids": [str(item) for item in instrument_ids],
            "instrument_ids_file_sha256": instrument_file_sha256,
            "session_count": len(sessions),
            "session_cutoff_schedule_sha256": report.session_cutoff_schedule_sha256,
            "calendar_grade": calendar.grade.value,
            "calendar_file_sha256": calendar_sha,
            "calendar_mode": calendar_mode,
            "features_materialized": features_built,
            "label_bars_materialized": len(label_bars),
            "persisted_features": bool(args.persist_features),
            "source_ids": sorted(source_ids),
            "source_hashes": sorted(source_hashes),
            "corporate_action_revision_ids": sorted(ca_revision_ids),
            "dataset_report": {
                "candidate_feature_snapshots": report.candidate_feature_snapshots,
                "accepted_examples": report.accepted_examples,
                "rejected_missing_features": report.rejected_missing_features,
                "rejected_unavailable_features": report.rejected_unavailable_features,
                "rejected_unmatured_labels": report.rejected_unmatured_labels,
                "rejected_missing_label_bars": report.rejected_missing_label_bars,
                "rejected_adjustment_basis_changes": report.rejected_adjustment_basis_changes,
                "skipped_overlapping_windows": report.skipped_overlapping_windows,
                "dataset_sha256": report.dataset_sha256,
            },
            "examples": [
                {
                    "instrument_id": str(row.instrument_id),
                    "feature_as_of": row.feature_as_of.isoformat(),
                    "target_start": row.target_start.isoformat(),
                    "target_end": row.target_end.isoformat(),
                    "target_horizon_sessions": row.target_horizon_sessions,
                    "feature_snapshot_id": row.feature_snapshot_id,
                    "label_snapshot_id": row.label_snapshot_id,
                    "feature_version": row.feature_version,
                    "features": {key: str(value) for key, value in sorted(row.features.items())},
                    "target_return": str(row.target_return),
                }
                for row in examples
            ],
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        payload["dataset_bundle_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        _write_json(args.output, payload)
        rows_written = len(examples)
        return 0
    except Exception as exc:
        run_error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        store.record_ingestion_run(
            run_id=run_id,
            source_id="pit_training_dataset_builder",
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            parser_version="pit-dataset-v1",
            files_seen=len(instrument_ids),
            rows_ok=rows_written,
            rows_error=1 if run_error else 0,
            notes=run_error or f"features_built={features_built if 'features_built' in locals() else 0}",
        )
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
    source_id = (args.source_id or f"{exchange.lower()}_bhavcopy").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", source_id):
        raise ValueError("--source-id must contain only letters, digits, dot, underscore, colon or hyphen")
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


def _ingest_security_master(args: argparse.Namespace) -> int:
    """Append a fully validated local PIT security-master CSV after permission review."""
    if not args.confirm_authorized_use:
        raise ValueError(
            "security-master import requires --confirm-authorized-use; "
            "the flag records operator attestation but does not validate licence terms"
        )
    if not args.security_master_csv.exists() or not args.security_master_csv.is_file():
        raise ValueError(f"security-master CSV does not exist: {args.security_master_csv}")
    raw = args.security_master_csv.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("security-master CSV must be UTF-8") from exc
    reader = csv.DictReader(decoded.splitlines())
    if not reader.fieldnames:
        raise ValueError("security-master CSV has no header")
    columns = {str(name).strip().lower(): name for name in reader.fieldnames if name}
    required = {"exchange", "symbol", "effective_from"}
    missing = sorted(required - set(columns))
    if missing:
        raise ValueError("security-master CSV is missing required columns: " + ", ".join(missing))

    def cell(row, field):
        name = columns.get(field)
        return (row.get(name) or "").strip() if name else ""

    def parse_date(value, field):
        if not value:
            return None
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{field} must use YYYY-MM-DD; got {value!r}") from exc

    def parse_availability(value, field):
        if not value:
            return None
        try:
            return _iso_datetime(value)
        except ValueError as exc:
            raise ValueError(f"{field} must be timezone-aware ISO-8601: {value!r}") from exc

    records = []
    seen = set()
    for line_number, row in enumerate(reader, start=2):
        if not any((value or "").strip() for value in row.values()):
            continue
        exchange = cell(row, "exchange").upper()
        symbol = cell(row, "symbol").upper()
        if exchange not in {"NSE", "BSE"} or not symbol:
            raise ValueError(f"invalid exchange/symbol at CSV line {line_number}")
        effective_from = parse_date(cell(row, "effective_from"), "effective_from")
        if effective_from is None:
            raise ValueError(f"effective_from is required at CSV line {line_number}")
        isin = cell(row, "isin") or None
        instrument_id = cell(row, "instrument_id") or None
        if not isin and not instrument_id:
            raise ValueError(
                f"CSV line {line_number} needs a checksum-valid ISIN or a previously verified instrument_id"
            )
        issuer_id = cell(row, "issuer_id") or None
        series = cell(row, "series").upper() or None
        listing_date = parse_date(cell(row, "listing_date"), "listing_date")
        delisting_date = parse_date(cell(row, "delisting_date"), "delisting_date")
        public_available_at = parse_availability(
            cell(row, "public_available_at"), "public_available_at"
        )
        uncertainty_text = cell(row, "availability_uncertain").lower()
        if uncertainty_text in {"", "true", "1", "yes"}:
            availability_uncertain = True
        elif uncertainty_text in {"false", "0", "no"}:
            availability_uncertain = False
        else:
            raise ValueError(
                f"availability_uncertain at CSV line {line_number} must be true/false"
            )
        if public_available_at is None and not availability_uncertain:
            raise ValueError(
                f"CSV line {line_number} claims verified availability without public_available_at"
            )
        row_hash = cell(row, "source_hash") or digest
        if not re.fullmatch(r"[0-9a-f]{64}", row_hash):
            raise ValueError(f"source_hash at CSV line {line_number} must be lowercase SHA-256")
        revision_reason = cell(row, "revision_reason") or "security_master_import"
        identity_key = (
            f"{exchange}:{isin.strip().upper()}" if isin
            else f"{exchange}:{instrument_id.strip().lower()}"
        )
        revision_key = (identity_key, effective_from)
        if revision_key in seen:
            raise ValueError(
                f"duplicate instrument/effective_from security-master row at CSV line {line_number}"
            )
        seen.add(revision_key)
        records.append({
            "exchange": exchange,
            "symbol": symbol,
            "isin": isin,
            "instrument_id": instrument_id,
            "issuer_id": issuer_id,
            "series": series,
            "effective_from": effective_from,
            "listing_date": listing_date,
            "delisting_date": delisting_date,
            "delisting_reason": cell(row, "delisting_reason") or None,
            "public_available_at": public_available_at,
            "availability_uncertain": availability_uncertain,
            "source_hash": row_hash,
            "revision_reason": revision_reason,
            "line_number": line_number,
        })
    if not records:
        raise ValueError("security-master CSV contains no records")

    store = PersistentPITStore(args.store_dir)
    try:
        use = SourceUse(args.use)
        authorization = SourceRegistry(store).authorize(
            args.source_id,
            "security_master",
            use,
            knowledge_cutoff=args.permission_cutoff,
            effective_at=args.permission_cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        store.con.execute("BEGIN TRANSACTION")
        try:
            archive_hash = store.store_raw_file(
                raw,
                args.source_id,
                args.security_master_csv.name,
                license_tag=args.license_tag,
                acquired_method="operator_supplied_local",
            )
            master = PITSecurityMaster(store)
            ingested_at = datetime.now(timezone.utc)
            revision_ids = []
            instrument_ids = []
            for record in records:
                instrument_id = master.register_security(
                    exchange=record["exchange"],
                    symbol=record["symbol"],
                    effective_from=record["effective_from"],
                    public_available_at=record["public_available_at"],
                    source_id=args.source_id,
                    isin=record["isin"],
                    instrument_id=record["instrument_id"],
                    issuer_id=record["issuer_id"],
                    series=record["series"],
                    listing_date=record["listing_date"],
                    delisting_date=record["delisting_date"],
                    delisting_reason=record["delisting_reason"],
                    system_ingested_at=ingested_at,
                    source_hash=record["source_hash"],
                    revision_reason=record["revision_reason"],
                    availability_uncertain=record["availability_uncertain"],
                )
                revision = store.con.execute(
                    "SELECT revision_id FROM pit_revisions WHERE entity_key=? "
                    "AND record_type='security_master' AND source_id=? "
                    "AND source_hash=? ORDER BY system_ingested_at DESC LIMIT 1",
                    [instrument_id, args.source_id, record["source_hash"]],
                ).fetchone()
                revision_ids.append(revision[0] if revision else None)
                instrument_ids.append(instrument_id)
            payload = {
                "schema_version": 1,
                "operation": "pit_security_master_import",
                "source_id": args.source_id,
                "permission_use": use.value,
                "permission_cutoff": args.permission_cutoff.isoformat(),
                "source_permission_revision_id": authorization.revision_id,
                "operator_authorized_use_attested": True,
                "licence_validation": "NOT_INDEPENDENTLY_PERFORMED",
                "archive_file_sha256": archive_hash,
                "input_file_sha256": digest,
                "rows_imported": len(records),
                "nse_rows": sum(1 for row in records if row["exchange"] == "NSE"),
                "bse_rows": sum(1 for row in records if row["exchange"] == "BSE"),
                "unresolved_issuer_rows": sum(1 for row in records if row["issuer_id"] is None),
                "availability_uncertain_rows": sum(1 for row in records if row["availability_uncertain"]),
                "instrument_ids": instrument_ids,
                "security_revision_ids": revision_ids,
                "status": "IMPORTED_REQUIRES_COVERAGE_AND_IDENTITY_REVIEW",
            }
            store.con.execute("COMMIT")
        except Exception:
            store.con.execute("ROLLBACK")
            raise
        _write_json(args.output, payload)
        return 0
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
        if args.command == "download-nse-range":
            return _download_nse_range(args)
        if args.command == "download-bse-range":
            return _download_bse_range(args)
        if args.command == "ingest-local":
            return _ingest_local(args)
        if args.command == "ingest-security-master":
            return _ingest_security_master(args)
        if args.command == "ingest-corporate-actions":
            return _ingest_corporate_actions(args)
        if args.command == "ingest-market-restrictions":
            return _ingest_market_restrictions(args)
        if args.command == "ingest-sector-classifications":
            return _ingest_sector_classifications(args)
        if args.command == "ingest-historical-quotes":
            return _ingest_historical_quotes(args)
        if args.command == "ingest-pit-return-panel":
            return _ingest_pit_return_panel(args)
        if args.command == "ingest-benchmark-returns":
            return _ingest_benchmark_returns(args)
        if args.command == "enrich-pit-market-input":
            return _enrich_pit_market_input(args)
        if args.command == "run-pit-discovery":
            result = run_pit_discovery(args)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0
        if args.command == "materialize-features":
            return _materialize_features(args)
        if args.command == "export-pit-universe":
            return _export_pit_universe(args)
        if args.command == "materialize-features-batch":
            return _materialize_features_batch(args)
        if args.command == "build-pit-training-dataset":
            return _build_pit_training_dataset(args)
        if args.command == "fit-pit-forecaster":
            return _fit_pit_forecaster(args)
        if args.command == "forecast-pit-session":
            return _forecast_pit_session(args)
        if args.command == "walk-forward-pit-forecaster":
            return _walk_forward_pit_forecaster(args)
        if args.command == "audit-coverage":
            return _audit_coverage(args)
        return _read_store(args)
    except Exception as exc:
        print(f"quant-m2-data: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
