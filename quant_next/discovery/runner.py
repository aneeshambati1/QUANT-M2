"""End-to-end point-in-time discovery runner for canonical backtest sessions.

This runner reads only the existing canonical PIT store. It never downloads
market data, promotes source grades, infers missing history, or fabricates
sector classifications. Its primary output is a source market-input JSON file
with the exact strategy_routing object consumed by the canonical bundle
assembler and historical backtest CLI.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.discovery.pit_pipeline import PITDiscoveryPipeline
from quant_next.discovery.reversal_family import ReversalFamily
from quant_next.discovery.rotation_family import RotationFamily
from quant_next.discovery.volatility_timing_family import VolatilityTimingFamily
from quant_next.research.pit_factor_model import PITSectorClassification
from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar
from quant_next.truth.historical_materializer import (
    CanonicalHistoricalFeatureMaterializer,
    HistoricalMaterializationError,
)
from quant_next.truth.identity_resolver import PITIdentityResolver
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.source_registry import SourceRegistry, SourceUse
from quant_next.truth.universe_instrument import PITInstrumentUniverseBuilder


IST = ZoneInfo("Asia/Kolkata")
ALL_FAMILIES = (
    "momentum_cross_sectional",
    "reversal_cross_sectional",
    "sector_rotation",
    "volatility_timing",
)
_FAMILY_BUILDERS = {
    "momentum_cross_sectional": MomentumFamily,
    "reversal_cross_sectional": ReversalFamily,
    "sector_rotation": RotationFamily,
    "volatility_timing": VolatilityTimingFamily,
}


class PITDiscoveryRunError(ValueError):
    """The requested discovery run cannot be built from eligible PIT evidence."""


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
            default=str,
        )
        + "\n"
    ).encode("utf-8")


def _write_atomic(path: Path, value: Any) -> str:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _json_bytes(value)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return hashlib.sha256(payload).hexdigest()


def _read_market_input(path: Path, as_of: date) -> tuple[dict[str, Any], bytes]:
    try:
        raw = path.expanduser().read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except OSError as exc:
        raise PITDiscoveryRunError(f"cannot read market input {path}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PITDiscoveryRunError("market input must be valid UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise PITDiscoveryRunError("market input must be a JSON object")
    if document.get("schema_version") != 1 or document.get("operation") != "paper_session_market_inputs":
        raise PITDiscoveryRunError(
            "market input must use schema_version 1 and operation paper_session_market_inputs"
        )
    paper_cycle = document.get("paper_cycle")
    metadata = document.get("backtest_metadata")
    if not isinstance(paper_cycle, dict) or not isinstance(metadata, dict):
        raise PITDiscoveryRunError(
            "market input must contain paper_cycle and backtest_metadata objects"
        )
    if "strategy_routing" in metadata:
        raise PITDiscoveryRunError(
            "market input already has strategy_routing; use a fresh source file rather than silently replacing it"
        )
    as_of_raw = paper_cycle.get("as_of")
    if not isinstance(as_of_raw, str):
        raise PITDiscoveryRunError("paper_cycle.as_of must be an ISO-8601 timestamp")
    try:
        market_decision = datetime.fromisoformat(as_of_raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PITDiscoveryRunError("paper_cycle.as_of must be an ISO-8601 timestamp") from exc
    if market_decision.tzinfo is None or market_decision.utcoffset() is None:
        raise PITDiscoveryRunError("paper_cycle.as_of must include a timezone offset")
    if market_decision.astimezone(IST).date() != as_of:
        raise PITDiscoveryRunError(
            "market input decision date does not match --as-of-date in Asia/Kolkata"
        )
    return document, raw


def _selected_families(raw: str | None):
    names = ALL_FAMILIES if raw is None or not raw.strip() or raw.strip().lower() == "all" else tuple(
        item.strip() for item in raw.split(",") if item.strip()
    )
    if not names or len(names) != len(set(names)):
        raise PITDiscoveryRunError("--families must contain unique, non-empty family names")
    unknown = sorted(set(names) - set(_FAMILY_BUILDERS))
    if unknown:
        raise PITDiscoveryRunError(
            f"unknown discovery families: {', '.join(unknown)}; choices: {', '.join(ALL_FAMILIES)}"
        )
    return tuple(_FAMILY_BUILDERS[name]() for name in names)


def _authorize(
    registry: SourceRegistry,
    source_id: str,
    data_type: str,
    use: SourceUse,
    permission_cutoff: datetime,
) -> None:
    registry.authorize(
        source_id,
        data_type,
        use,
        knowledge_cutoff=permission_cutoff,
        effective_at=permission_cutoff,
        mode=TemporalMode.SYSTEM_REPLAY,
    )


def run_pit_discovery(args) -> dict[str, Any]:
    """Run PIT universe construction, materialization, discovery and backtest handoff."""
    for name, value in (
        ("knowledge_cutoff", args.knowledge_cutoff),
        ("permission_cutoff", args.permission_cutoff),
    ):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise PITDiscoveryRunError(f"{name} must be timezone-aware")
    if args.start_date > args.as_of_date:
        raise PITDiscoveryRunError("--start-date must be on or before --as-of-date")
    if args.knowledge_cutoff.astimezone(IST).date() != args.as_of_date:
        raise PITDiscoveryRunError(
            "--knowledge-cutoff must fall on --as-of-date in Asia/Kolkata"
        )
    if args.permission_cutoff < args.knowledge_cutoff:
        raise PITDiscoveryRunError(
            "--permission-cutoff must be no earlier than the decision knowledge cutoff"
        )
    if args.minimum_listing_sessions < 0:
        raise PITDiscoveryRunError("--minimum-listing-sessions cannot be negative")
    if not args.series or any(not item.strip() for item in args.series.split(",")):
        raise PITDiscoveryRunError("--series must contain one or more comma-separated series codes")

    mode = TemporalMode(args.mode)
    use = SourceUse(args.use)
    selected_families = _selected_families(args.families)
    family_names = [family.family_name for family in selected_families]
    rotation_requested = "sector_rotation" in family_names

    input_document, input_bytes = _read_market_input(args.market_input, args.as_of_date)
    raw_quotes = input_document["paper_cycle"].get("quotes")
    if not isinstance(raw_quotes, list) or not raw_quotes:
        raise PITDiscoveryRunError(
            "paper_session_market_inputs.paper_cycle.quotes must contain the exact canonical backtest universe"
        )
    backtest_quote_ids = []
    for index, raw_quote in enumerate(raw_quotes):
        if not isinstance(raw_quote, dict):
            raise PITDiscoveryRunError(
                f"paper_cycle.quotes[{index}] must be a JSON object"
            )
        try:
            security_id = UUID(str(raw_quote.get("security_id")))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PITDiscoveryRunError(
                f"paper_cycle.quotes[{index}].security_id must be a canonical UUID"
            ) from exc
        if security_id in backtest_quote_ids:
            raise PITDiscoveryRunError(
                f"paper_cycle.quotes contains duplicate security ID {security_id}"
            )
        backtest_quote_ids.append(security_id)
    backtest_quote_ids = tuple(sorted(backtest_quote_ids, key=lambda value: value.hex))
    input_path = args.market_input.expanduser().resolve()
    output_path = args.output.expanduser().resolve()
    report_path = args.report_output.expanduser().resolve()
    if output_path == input_path:
        raise PITDiscoveryRunError("--output must differ from --market-input; original evidence is preserved")
    if report_path in {input_path, output_path}:
        raise PITDiscoveryRunError("--report-output must be a separate file from market input/output")

    calendar = ExchangeCalendar(exchange=args.exchange)
    calendar_sha256 = calendar.load_session_csv(
        args.calendar_sessions_csv,
        date_column=args.calendar_sessions_date_column,
        source_id=args.calendar_source_id,
        grade=CalendarGrade(args.calendar_grade),
        note=f"Operator-supplied {args.exchange} session schedule; grade is an attestation.",
    )
    if not calendar.has_explicit_sessions:
        raise PITDiscoveryRunError("an explicit exchange-session CSV is required")
    if calendar.grade is not CalendarGrade.VERIFIED_OFFICIAL:
        raise PITDiscoveryRunError(
            "run-pit-discovery requires a VERIFIED_OFFICIAL explicit exchange-session calendar"
        )
    expected_sessions = tuple(calendar.trading_days(args.start_date, args.as_of_date))
    if not expected_sessions or expected_sessions[-1] != args.as_of_date:
        raise PITDiscoveryRunError(
            "--as-of-date must be an exchange session in the supplied calendar"
        )

    store_path = args.store_dir / "pit.duckdb"
    if not store_path.exists():
        raise PITDiscoveryRunError(f"PIT store does not exist: {args.store_dir}")

    store = PersistentPITStore(args.store_dir)
    try:
        registry = SourceRegistry(store)
        _authorize(
            registry,
            args.calendar_source_id,
            "exchange_calendar",
            use,
            args.permission_cutoff,
        )
        security_master = PITSecurityMaster(store)
        universe_builder = PITInstrumentUniverseBuilder(security_master, calendar)
        universe = universe_builder.build(
            exchange=args.exchange,
            as_of=args.as_of_date,
            knowledge_cutoff=args.knowledge_cutoff,
            allowed_series=frozenset(
                item.strip().upper() for item in args.series.split(",")
            ),
            minimum_listing_sessions=args.minimum_listing_sessions,
            mode=mode,
        )
        if not universe.members:
            raise PITDiscoveryRunError(
                "PIT security master produced no eligible listed securities for the requested session"
            )
        members_by_id = {member.instrument_id: member for member in universe.members}
        missing_quote_members = set(backtest_quote_ids) - set(members_by_id)
        if missing_quote_members:
            raise PITDiscoveryRunError(
                "backtest quote universe contains instruments not active in the PIT security master: "
                + ", ".join(str(item) for item in sorted(missing_quote_members, key=lambda value: value.hex)[:10])
            )
        # Discovery must scan exactly the same instrument IDs as quotes,
        # forecasts and the return panel in CanonicalBacktestSession.
        selected_members = tuple(members_by_id[item] for item in backtest_quote_ids)

        authorized_security_sources: set[str] = set()
        authorized_issuer_sources: set[str] = set()
        sector_classifications: dict[Any, PITSectorClassification] = {}
        sector_missing = 0
        if rotation_requested:
            for member in selected_members:
                security = security_master.get_security(
                    str(member.instrument_id),
                    knowledge_cutoff=args.knowledge_cutoff,
                    effective_at=args.as_of_date,
                    mode=mode,
                )
                if security is None or security.revision_id != member.security_revision_id:
                    raise PITDiscoveryRunError(
                        f"security-master revision changed during PIT universe resolution for {member.instrument_id}"
                    )
                if security.source_id not in authorized_security_sources:
                    _authorize(
                        registry,
                        security.source_id,
                        args.security_master_data_type,
                        use,
                        args.permission_cutoff,
                    )
                    authorized_security_sources.add(security.source_id)
                if not member.issuer_id:
                    sector_missing += 1
                    continue
                issuer = security_master.get_issuer(
                    member.issuer_id,
                    knowledge_cutoff=args.knowledge_cutoff,
                    effective_at=args.as_of_date,
                    mode=mode,
                )
                if issuer is None:
                    sector_missing += 1
                    continue
                if issuer.source_id not in authorized_issuer_sources:
                    _authorize(
                        registry,
                        issuer.source_id,
                        args.issuer_master_data_type,
                        use,
                        args.permission_cutoff,
                    )
                    authorized_issuer_sources.add(issuer.source_id)
                classification = security_master.get_sector_classification(
                    str(member.instrument_id),
                    knowledge_cutoff=args.knowledge_cutoff,
                    effective_at=args.as_of_date,
                    mode=mode,
                )
                if classification is None:
                    sector_missing += 1
                    continue
                sector_classifications[member.instrument_id] = classification

        if not rotation_requested:
            for source_id in sorted({member.source_id for member in selected_members}):
                if source_id not in authorized_security_sources:
                    _authorize(
                        registry,
                        source_id,
                        args.security_master_data_type,
                        use,
                        args.permission_cutoff,
                    )
                    authorized_security_sources.add(source_id)

        universe_evidence = {
            member.instrument_id: {
                "security_revision_id": member.security_revision_id,
                "security_source_id": member.source_id,
                "issuer_id": member.issuer_id or "",
                "exchange": member.exchange,
                "symbol": member.symbol,
                "series": member.series or "",
                "listing_date": member.listing_date.isoformat(),
                "sessions_since_listing": member.sessions_since_listing,
            }
            for member in selected_members
        }

        ingestion = NSEIngestionEngine(
            pit_store=store,
            provider=NSEBhavcopyProvider(),
            identity_resolver=PITIdentityResolver(store=store),
        )
        canonical = CanonicalHistoricalPipeline(
            store,
            ingestion,
            security_master,
            universe_builder,
            registry,
            bse_provider=BSEBhavcopyProvider(),
        )
        materializer = CanonicalHistoricalFeatureMaterializer(
            canonical,
            calendar,
            currency=args.currency,
            require_complete_sessions=True,
        )

        adjusted_bars = []
        excluded_instruments: list[dict[str, str]] = []
        corporate_action_revision_ids: set[str] = set()
        eod_source_ids: set[str] = set()
        eod_source_hashes: set[str] = set()
        for member in selected_members:
            eligible_start = max(args.start_date, member.listing_date)
            member_sessions = tuple(calendar.trading_days(eligible_start, args.as_of_date))
            if not member_sessions:
                excluded_instruments.append({
                    "instrument_id": str(member.instrument_id),
                    "symbol": member.symbol,
                    "reason": "no exchange sessions after the PIT listing date in the requested window",
                })
                continue
            try:
                bars, _basis_id, ca_revision_ids = materializer.build_adjusted_bars(
                    member.instrument_id,
                    member_sessions[0],
                    args.as_of_date,
                    args.knowledge_cutoff,
                    permission_cutoff=args.permission_cutoff,
                    use=use,
                    mode=mode,
                    series=(member.series or args.series.split(",")[0].strip().upper(),),
                )
            except HistoricalMaterializationError as exc:
                excluded_instruments.append({
                    "instrument_id": str(member.instrument_id),
                    "symbol": member.symbol,
                    "reason": str(exc),
                })
                continue
            adjusted_bars.extend(bars)
            corporate_action_revision_ids.update(ca_revision_ids)
            eod_source_ids.update(bar.source_id for bar in bars)
            eod_source_hashes.update(bar.source_hash for bar in bars)

        if not adjusted_bars:
            reasons = "; ".join(item["reason"] for item in excluded_instruments[:5])
            raise PITDiscoveryRunError(
                "no securities produced complete, source-authorized PIT adjusted bars"
                + (f": {reasons}" if reasons else "")
            )

        symbol_by_security = {
            member.instrument_id: member.symbol
            for member in selected_members
        }
        discovery_universe_ids = tuple(member.instrument_id for member in selected_members)
        discovery = PITDiscoveryPipeline(selected_families).scan(
            adjusted_bars,
            universe_ids=discovery_universe_ids,
            symbol_by_security=symbol_by_security,
            expected_sessions=expected_sessions,
            as_of=args.as_of_date,
            knowledge_cutoff=args.knowledge_cutoff,
            mode=mode,
            sector_classifications=sector_classifications if rotation_requested else None,
            universe_evidence=universe_evidence,
            calendar_provenance={
                "source_id": args.calendar_source_id,
                "source_sha256": calendar_sha256,
                "grade": calendar.grade.value,
                "exchange": args.exchange,
            },
        )
        routing_payload = discovery.strategy_routing_payload()
        routing_bytes = _json_bytes(routing_payload)
        routing_sha256 = hashlib.sha256(routing_bytes).hexdigest()

        # The canonical paper-cycle allocator also consumes sector labels.
        # When rotation is requested, replace any caller-supplied/current
        # sector map with the exact same PIT issuer revisions used by discovery.
        pit_sector_map = None
        paper_cycle = dict(input_document["paper_cycle"])
        if rotation_requested:
            raw_quotes = paper_cycle.get("quotes")
            if not isinstance(raw_quotes, list) or not raw_quotes:
                raise PITDiscoveryRunError(
                    "sector_rotation requires paper_cycle.quotes so PIT sector evidence can be bound to the exact backtest universe"
                )
            pit_sector_map = {}
            seen_quote_ids = set()
            universe_ids = set(discovery_universe_ids)
            for index, raw_quote in enumerate(raw_quotes):
                if not isinstance(raw_quote, dict):
                    raise PITDiscoveryRunError(
                        f"paper_cycle.quotes[{index}] must be a JSON object"
                    )
                raw_security_id = raw_quote.get("security_id")
                try:
                    security_id = UUID(str(raw_security_id))
                except (ValueError, TypeError, AttributeError) as exc:
                    raise PITDiscoveryRunError(
                        f"paper_cycle.quotes[{index}].security_id must be a canonical UUID"
                    ) from exc
                if security_id in seen_quote_ids:
                    raise PITDiscoveryRunError(
                        f"paper_cycle.quotes contains duplicate security ID {security_id}"
                    )
                seen_quote_ids.add(security_id)
                if security_id not in universe_ids:
                    raise PITDiscoveryRunError(
                        f"backtest quote {security_id} is outside the exact PIT security-master universe"
                    )
                classification = sector_classifications.get(security_id)
                if classification is None:
                    raise PITDiscoveryRunError(
                        f"backtest quote {security_id} lacks PIT issuer-sector evidence"
                    )
                pit_sector_map[str(security_id)] = classification.sector
            paper_cycle["sectors"] = pit_sector_map

        augmented_market_input = dict(input_document)
        if rotation_requested:
            augmented_market_input["paper_cycle"] = paper_cycle
        metadata = dict(input_document["backtest_metadata"])
        metadata["strategy_routing"] = routing_payload
        augmented_market_input["backtest_metadata"] = metadata
        output_sha256 = _write_atomic(output_path, augmented_market_input)

        scan_report = asdict(discovery.report)
        report = {
            "schema_version": 1,
            "operation": "pit_discovery_run",
            "execution_mode": "RESEARCH_ONLY",
            "evidence_classification": {
                "source_permission_registry": "CHECKED_AT_PERMISSION_CUTOFF",
                "licence_entitlement": "REVIEWER_MAINTAINED_NOT_INDEPENDENTLY_VERIFIED",
                "universe_grade": universe.data_grade.value,
                "calendar_grade": calendar.grade.value,
                "profitability": "NOT_VALIDATED",
                "strategy_promotion": "NOT_AUTHORIZED",
                "real_money_execution": "NOT_PERFORMED",
            },
            "exchange": args.exchange,
            "series": sorted({item.strip().upper() for item in args.series.split(",")}),
            "as_of": args.as_of_date.isoformat(),
            "knowledge_cutoff": args.knowledge_cutoff.isoformat(),
            "permission_cutoff": args.permission_cutoff.isoformat(),
            "temporal_mode": mode.value,
            "families": family_names,
            "calendar": {
                "source_id": args.calendar_source_id,
                "source_sha256": calendar_sha256,
                "session_count": len(expected_sessions),
            },
            "universe": {
                "security_master_members": len(universe.members),
                "backtest_quote_universe_members": len(selected_members),
                "eligible_instrument_count": discovery.report.eligible_instrument_count,
                "excluded_unknown_listing_date": universe.excluded_unknown_listing_date,
                "excluded_below_minimum_seasoning": universe.excluded_below_minimum_seasoning,
                "data_grade": universe.data_grade.value,
                "security_master_revision_ids": sorted(
                    member.security_revision_id for member in selected_members
                ),
                "security_master_source_ids": sorted(
                    {member.source_id for member in selected_members}
                ),
            },
            "sector_evidence": {
                "required": rotation_requested,
                "classified_instruments": len(sector_classifications),
                "missing_or_unclassified_instruments": sector_missing,
                "security_master_data_type": args.security_master_data_type,
                "issuer_master_data_type": args.issuer_master_data_type,
                "authorized_security_sources": sorted(authorized_security_sources),
                "authorized_issuer_sources": sorted(authorized_issuer_sources),
            },
            "market_data": {
                "adjusted_bar_count": len(adjusted_bars),
                "eod_source_ids": sorted(eod_source_ids),
                "eod_source_hashes": sorted(eod_source_hashes),
                "corporate_action_revision_ids": sorted(corporate_action_revision_ids),
                "excluded_instruments": excluded_instruments,
            },
            "scan": scan_report,
            "scan_signals_sha256": discovery.report.signals_sha256,
            "strategy_routing_sha256": routing_sha256,
            "strategy_routing": routing_payload,
            "backtest_handoff": {
                "source_market_input": str(input_path),
                "source_market_input_sha256": hashlib.sha256(input_bytes).hexdigest(),
                "routed_market_input": str(output_path),
                "routed_market_input_sha256": output_sha256,
                "assembler_field": "backtest_metadata.strategy_routing",
                "routing_attached": True,
                "pit_sector_map_written_to_paper_cycle": rotation_requested,
                "pit_sector_count": len(pit_sector_map) if pit_sector_map is not None else 0,
                "bundle_assembly_still_required": True,
                "note": (
                    "This command adds routing to an already prepared market-input document. "
                    "Quotes, return panels, forecasts, tax estimates and market restrictions "
                    "must still be independently sourced and validated by the canonical assembler."
                ),
            },
        }
        report_sha256 = _write_atomic(report_path, report)
        return {
            "status": "completed",
            "as_of": args.as_of_date.isoformat(),
            "family_count": len(family_names),
            "signal_count": len(discovery.signals),
            "eligible_instrument_count": discovery.report.eligible_instrument_count,
            "excluded_instrument_count": len(excluded_instruments),
            "routed_market_input": str(output_path),
            "routed_market_input_sha256": output_sha256,
            "report": str(report_path),
            "report_sha256": report_sha256,
        }
    finally:
        store.close()
