"""Command-line runner for one-session QUANT-M2 paper trading."""
from __future__ import annotations

import argparse
import json
import hashlib
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import yaml

from quant_next.bot.input_bundle import (
    PaperBundleError, load_paper_cycle_bundle, parse_paper_cycle_bundle,
)
from quant_next.bot.remote_bundle import fetch_market_data_bundle
from quant_next.bot.paper_bot import (
    PaperBotConfig, PaperBotCycleRejected, PaperTradingBot,
)
from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.accounting.opening_account_snapshot import (
    OpeningAccountSnapshot, OpeningAccountSnapshotError,
)
from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar

logger = logging.getLogger("quant_next.bot")


def _decimal_argument(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a decimal number") from exc
    if not result.is_finite() or result <= 0:
        raise argparse.ArgumentTypeError("must be positive and finite")
    return result


def load_paper_bot_config(path: Path | None) -> PaperBotConfig:
    if path is None:
        return PaperBotConfig()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise ValueError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("config root must be a YAML object")
    values = raw.get("paper_bot", raw)
    if not isinstance(values, dict):
        raise ValueError("paper_bot config must be a YAML object")
    allowed = {
        "horizon_sessions", "scenario_count", "block_length",
        "minimum_history_sessions", "scenario_seed",
        "max_quote_age_seconds", "max_forecast_age_seconds", "max_panel_age_seconds",
        "risk_aversion", "cvar_level",
        "minimum_calibration_samples", "maximum_ood_score", "minimum_order_value",
        "max_participation_rate", "require_market_restrictions",
    }
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ValueError(f"unknown paper_bot config keys: {', '.join(unknown)}")
    kwargs: dict[str, Any] = {}
    for key, value in values.items():
        if key in {"max_quote_age_seconds", "max_forecast_age_seconds", "max_panel_age_seconds"}:
            if isinstance(value, bool) or float(value) <= 0:
                raise ValueError(f"{key} must be positive")
            kwargs[{
                "max_quote_age_seconds": "max_quote_age",
                "max_forecast_age_seconds": "max_forecast_age",
                "max_panel_age_seconds": "max_panel_age",
            }[key]] = timedelta(seconds=float(value))
        elif key == "require_market_restrictions":
            if not isinstance(value, bool):
                raise ValueError("require_market_restrictions must be a YAML boolean")
            kwargs[key] = value
        elif key in {
            "risk_aversion", "cvar_level", "maximum_ood_score", "minimum_order_value",
            "max_participation_rate",
        }:
            kwargs[key] = Decimal(str(value))
        else:
            kwargs[key] = int(value)
    return PaperBotConfig(**kwargs)


def _load_config(path: Path | None) -> PaperBotConfig:
    """Backward-compatible alias for the shared config loader."""
    return load_paper_bot_config(path)


def _validate_calendar(
    bundle, calendar_csv: Path, date_column: str, *, attest_official: bool = False
) -> str:
    if not attest_official:
        raise ValueError(
            "calendar provenance is not verified: pass --attest-official-calendar "
            "only after confirming the file is the complete official exchange holiday list"
        )
    calendar = ExchangeCalendar(exchange=bundle.exchange)
    digest = calendar.load_holiday_csv(
        calendar_csv,
        date_column=date_column,
        source_id=f"operator-attested-{bundle.exchange}-calendar:{calendar_csv.name}",
        grade=CalendarGrade.OPERATOR_ATTESTED,
        note=(
            "Operator attestation only; the file is not independently authenticated "
            "as an official exchange calendar. Content hash is recorded in the session report."
        ),
    )
    if not calendar.holidays:
        raise ValueError("holiday calendar contains no holiday dates; refusing weekend-only coverage")
    session_dates = [row.session_date for row in bundle.return_panel.observations]
    session_dates.append(bundle.as_of.date())
    closed = sorted({day for day in session_dates if not calendar.is_trading_day(day)})
    if closed:
        preview = ", ".join(day.isoformat() for day in closed[:10])
        raise ValueError(
            f"bundle contains dates not recognized as {bundle.exchange} trading sessions: {preview}"
        )
    return digest


def _manifest_paths(state_dir: Path) -> tuple[Path, Path]:
    return state_dir / "paper-execution.sqlite", state_dir / "runtime-manifest.json"


def _read_manifest(path: Path, initial_cash: Decimal) -> dict[str, Any]:
    journal_path = path.parent / "paper-execution.sqlite"
    if path.exists():
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"runtime manifest is unreadable: {exc}") from exc
        if manifest.get("schema_version") != 1:
            raise ValueError("unsupported runtime manifest version")
        if not journal_path.exists() or journal_path.stat().st_size == 0:
            raise ValueError(
                "runtime manifest exists but the execution journal is missing or empty; "
                "refusing to start a new account from incomplete state"
            )
        if Decimal(str(manifest.get("initial_cash"))) != initial_cash:
            raise ValueError(
                "initial_cash differs from the existing paper account; "
                "use the original starting amount or a new state directory"
            )
        return manifest
    if journal_path.exists() and journal_path.stat().st_size > 0:
        raise ValueError(
            "execution journal exists but runtime manifest is missing; "
            "refusing to guess the original starting cash"
        )
    return {
        "schema_version": 1,
        "initial_cash": str(initial_cash),
        "last_completed_session": None,
    }


def _load_opening_snapshot(
    state_dir: Path,
    manifest: dict[str, Any],
    expected_opening_cash: Decimal,
) -> OpeningAccountSnapshot | None:
    """Load and verify the immutable opening snapshot referenced by the manifest."""
    snapshot_name = manifest.get("opening_snapshot_file")
    snapshot_hash = manifest.get("opening_snapshot_sha256")
    canonical_path = state_dir / "opening-account-snapshot.json"
    if snapshot_name is None and snapshot_hash is None:
        if canonical_path.exists():
            raise ValueError(
                "opening account snapshot file exists but the runtime manifest does not reference it"
            )
        return None
    if snapshot_name != canonical_path.name or not isinstance(snapshot_hash, str):
        raise ValueError("runtime manifest opening snapshot reference is invalid")
    if not canonical_path.exists():
        raise ValueError("runtime manifest references a missing opening account snapshot")
    snapshot = OpeningAccountSnapshot.from_file(canonical_path)
    if snapshot.snapshot_sha256 != snapshot_hash:
        raise ValueError("opening account snapshot checksum does not match runtime manifest")
    if snapshot.opening_cash != expected_opening_cash:
        raise ValueError(
            "initial_cash does not match the verified opening snapshot cash balance"
        )
    last_completed = manifest.get("last_completed_session")
    if last_completed is None or date.fromisoformat(last_completed) < snapshot.as_of:
        raise ValueError("runtime manifest last_completed_session predates the opening snapshot")
    return snapshot


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True, default=str)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, path)


def init_paper_account(args: argparse.Namespace) -> int:
    """Create a new paper account, optionally seeded from a reconciled opening snapshot."""
    state_dir = args.state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    journal_path, manifest_path = _manifest_paths(state_dir)
    if manifest_path.exists():
        raise ValueError("paper account is already initialized; use its existing state directory")
    if journal_path.exists() and journal_path.stat().st_size > 0:
        raise ValueError(
            "a non-empty execution journal already exists without a manifest; manual recovery is required"
        )

    source_snapshot_path = getattr(args, "opening_account_snapshot", None)
    opening_snapshot = None
    engine_initial_cash = args.initial_cash
    last_completed_session = None
    snapshot_file = None
    snapshot_hash = None
    account_id = str(uuid4())
    if source_snapshot_path is not None:
        opening_snapshot = OpeningAccountSnapshot.from_file(source_snapshot_path)
        if opening_snapshot.opening_cash != args.initial_cash:
            raise ValueError(
                "--initial-cash must equal the cash balance in the verified opening snapshot"
            )
        snapshot_file = state_dir / "opening-account-snapshot.json"
        opening_snapshot.write(snapshot_file)
        snapshot_hash = opening_snapshot.snapshot_sha256
        engine_initial_cash = Decimal("0")
        last_completed_session = opening_snapshot.as_of.isoformat()
        account_id = opening_snapshot.account_id

    engine = PaperTradingEngine(
        initial_cash=engine_initial_cash,
        execution_journal_path=str(journal_path),
        opening_account_snapshot=opening_snapshot,
    )
    engine.close()
    manifest = {
        "schema_version": 1,
        "account_id": account_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "initial_cash": str(args.initial_cash),
        "last_completed_session": last_completed_session,
        "last_report": None,
        "risk_halted": False,
        "risk_halt_reason": "",
        "execution_journal": str(journal_path),
        "opening_snapshot_file": snapshot_file.name if snapshot_file else None,
        "opening_snapshot_sha256": snapshot_hash,
        "opening_snapshot_as_of": opening_snapshot.as_of.isoformat() if opening_snapshot else None,
        "opening_snapshot_source_id": (
            opening_snapshot.source.get("source_id") if opening_snapshot else None
        ),
        "opening_snapshot_source_grade": (
            opening_snapshot.source.get("source_grade") if opening_snapshot else None
        ),
        "opening_snapshot_reconciliation_reference": (
            opening_snapshot.source.get("reconciliation_reference") if opening_snapshot else None
        ),
        "opening_snapshot_reconciled_by": (
            opening_snapshot.source.get("reconciled_by") if opening_snapshot else None
        ),
        "opening_snapshot_reconciled_at": (
            opening_snapshot.source.get("reconciled_at") if opening_snapshot else None
        ),
    }
    _write_json_atomic(manifest_path, manifest)
    print(json.dumps({
        "execution_mode": "PAPER",
        "account_initialized": True,
        "account_id": manifest["account_id"],
        "initial_cash_inr": str(args.initial_cash),
        "opening_snapshot_sha256": snapshot_hash,
        "opening_snapshot_as_of": manifest["opening_snapshot_as_of"],
        "state_dir": str(state_dir),
    }, indent=2))
    return 0


def _cycle_report(result) -> dict[str, Any]:
    optimization = result.optimization
    return {
        "schema_version": 1,
        "execution_mode": "PAPER",
        "execution_cost_model": {
            "type": "legacy_simplified_estimate",
            "grade": "unverified",
            "warning": "Configure and reconcile an effective-dated broker fee schedule before using paper P&L as execution evidence.",
        },
        "trade_date": result.trade_date.isoformat(),
        "nav_inr": str(result.nav),
        "cash_weight": str(result.cash_weight),
        "scenario_set_id": str(result.scenario_set_id),
        "scenario_horizon_sessions": optimization.horizon_sessions,
        "market_state": (
            {
                "version": result.market_state_version,
                "input_snapshot_id": result.market_state_snapshot_id,
                "knowledge_cutoff": (
                    result.market_state_knowledge_cutoff.isoformat()
                    if result.market_state_knowledge_cutoff else None
                ),
                "stress_score": str(result.market_state_adjustment.stress_score),
                "uncertainty_score": str(result.market_state_adjustment.uncertainty_score),
                "risk_aversion_multiplier": str(
                    result.market_state_adjustment.risk_aversion_multiplier
                ),
                "cash_reserve_addon": str(
                    result.market_state_adjustment.cash_reserve_addon
                ),
                "notes": list(result.market_state_adjustment.notes),
                "policy_grade": "explicit_bounded_research_heuristic",
            }
            if result.market_state_adjustment is not None else None
        ),
        "expected_terminal_wealth": str(optimization.expected_terminal_wealth),
        "expected_log_wealth": str(optimization.expected_log_wealth),
        "cvar_loss": str(optimization.cvar_loss),
        "objective_value": str(optimization.objective_value),
        "turnover_weight": str(optimization.turnover_weight),
        "transaction_cost_weight": str(optimization.transaction_cost_weight),
        "estimated_tax_cost_weight": str(optimization.estimated_tax_cost_weight),
        "iterations": optimization.iterations,
        "settlement": result.settlement.to_dict(),
        "orders": [
            {
                "security_id": str(order.security_id),
                "symbol": order.symbol,
                "action": order.action,
                "quantity": str(order.quantity),
                "limit_price": str(order.limit_price),
                "status": order.status,
                "order_id": str(order.order_id) if order.order_id else None,
                "reason": order.reason,
            }
            for order in result.orders
        ],
        "target_portfolio": [
            {
                "security_id": str(item.instrument_id),
                "sector": item.sector,
                "current_weight": str(item.current_weight),
                "target_weight": str(item.target_weight),
                "action": item.action,
                "reason": item.reason,
            }
            for item in optimization.allocations
        ],
    }


def _assert_session_attempt_reconciled(manifest: dict[str, Any]) -> None:
    """Refuse to replay a session whose previous execution may have side effects."""
    attempt = manifest.get("session_attempt")
    if attempt is None:
        return
    if not isinstance(attempt, dict) or attempt.get("state") not in {"completed", "acknowledged"}:
        attempted_date = (
            attempt.get("session_date", "unknown")
            if isinstance(attempt, dict) else "unknown"
        )
        state = attempt.get("state", "unknown") if isinstance(attempt, dict) else "invalid"
        raise ValueError(
            f"paper session {attempted_date} has an unresolved prior attempt "
            f"(state={state}); reconcile the journal and operator report before retrying"
        )


def _pin_paper_configuration(
    manifest: dict[str, Any],
    config_path: Path,
) -> str:
    """Pin exact operating YAML bytes to the paper-account manifest."""
    config_path = Path(config_path)
    try:
        content = config_path.read_bytes()
    except OSError as exc:
        raise ValueError(f"cannot read paper configuration {config_path}: {exc}") from exc
    digest = hashlib.sha256(content).hexdigest()
    existing_digest = manifest.get("paper_config_sha256")
    existing_path = manifest.get("paper_config_path")
    if existing_digest is not None and existing_digest != digest:
        raise ValueError(
            "paper configuration differs from the version pinned to this account; "
            "do not continue the same paper track with changed risk/optimizer settings"
        )
    if existing_path is not None and existing_path != str(config_path):
        raise ValueError(
            "paper configuration path differs from the path pinned to this account"
        )
    # Hard RiskAuthority limits are generated from DefaultLimits rather than
    # the YAML optimiser config. Pin their semantic fields separately so a
    # code-side hard-limit change cannot silently mix into the same paper run.
    from quant_next.risk.limits import DefaultLimits

    risk_limits = []
    for limit in DefaultLimits().to_risk_limits():
        payload = limit.to_dict()
        for generated_field in ("limit_id", "effective_from", "approved_at"):
            payload.pop(generated_field, None)
        risk_limits.append(payload)
    risk_limits.sort(
        key=lambda item: (
            item["limit_type"], item["scope"], item.get("scope_identifier") or ""
        )
    )
    risk_digest = hashlib.sha256(json.dumps(
        risk_limits, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")).hexdigest()
    existing_risk_digest = manifest.get("risk_policy_sha256")
    if existing_risk_digest is not None and existing_risk_digest != risk_digest:
        raise ValueError(
            "hard RiskAuthority policy differs from the version pinned to this account; "
            "do not continue the same paper track with changed hard risk limits"
        )
    manifest.setdefault("paper_config_sha256", digest)
    manifest.setdefault("paper_config_path", str(config_path))
    manifest.setdefault("risk_policy_sha256", risk_digest)
    manifest.setdefault(
        "paper_config_pinned_at",
        datetime.now(timezone.utc).isoformat(),
    )
    return digest


def run_paper_session(args: argparse.Namespace) -> int:
    if args.bundle is not None:
        bundle = load_paper_cycle_bundle(args.bundle)
    else:
        api_key = os.environ.get(args.api_key_env, "")
        if not api_key:
            raise ValueError(
                f"required market-data API secret is not set in environment variable {args.api_key_env}"
            )
        document = fetch_market_data_bundle(
            args.bundle_url, api_key,
            auth_header=os.getenv("QUANT_MARKET_DATA_AUTH_HEADER", "Authorization"),
            auth_scheme=os.getenv("QUANT_MARKET_DATA_AUTH_SCHEME", "Bearer"),
        )
        bundle = parse_paper_cycle_bundle(document)
    config = _load_config(args.config)
    calendar_hash = _validate_calendar(
        bundle, args.calendar_csv, args.calendar_date_column,
        attest_official=args.attest_official_calendar,
    )

    state_dir = args.state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    journal_path, manifest_path = _manifest_paths(state_dir)
    manifest = _read_manifest(manifest_path, args.initial_cash)
    config_sha256 = _pin_paper_configuration(manifest, args.config)
    opening_snapshot = _load_opening_snapshot(state_dir, manifest, args.initial_cash)
    engine_initial_cash = Decimal("0") if opening_snapshot is not None else args.initial_cash
    _assert_session_attempt_reconciled(manifest)
    previous_session = manifest.get("last_completed_session")
    if previous_session and bundle.as_of.date() <= date.fromisoformat(previous_session):
        raise ValueError(
            f"session {bundle.as_of.date()} is not after last completed session {previous_session}"
        )

    report_path = args.report_dir / f"paper-session-{bundle.as_of.date().isoformat()}.json"
    if report_path.exists():
        raise ValueError(f"report already exists for session {bundle.as_of.date()}: {report_path}")

    attempt_started = datetime.now(timezone.utc).isoformat()
    manifest["session_attempt"] = {
        "session_date": bundle.as_of.date().isoformat(),
        "state": "running",
        "started_at": attempt_started,
    }
    _write_json_atomic(manifest_path, manifest)

    engine = None
    try:
        engine = PaperTradingEngine(
            initial_cash=engine_initial_cash,
            execution_journal_path=str(journal_path),
            opening_account_snapshot=opening_snapshot,
        )
        reconciliation = engine.portfolio.reconcile_accounting()
        if reconciliation:
            raise ValueError(
                "execution journal accounting reconciliation failed: "
                + "; ".join(reconciliation[:10])
            )
        if engine.portfolio.event_store.has_critical_failures():
            raise ValueError("execution journal has unresolved critical accounting deliveries")

        if manifest.get("risk_halted"):
            engine.portfolio.risk_authority.emergency_halt(
                str(manifest.get("risk_halt_reason") or "Persisted risk halt")
            )
        bot = PaperTradingBot(engine, config)
        result = bot.run_cycle(
            as_of=bundle.as_of, quotes=bundle.quotes, forecasts=bundle.forecasts,
            return_panel=bundle.return_panel, sector_by_security=bundle.sector_by_security,
            tax_cost_rate_on_sales=bundle.tax_cost_rate_on_sales,
            market_snapshot_id=bundle.bundle_sha256,
            market_state_axes=bundle.market_state_axes,
            market_provenance_ref=bundle.return_panel.provenance_ref,
        )
        integrity_errors = engine.validate_state()
        if integrity_errors:
            raise ValueError(
                "paper account failed post-session integrity checks: " + "; ".join(integrity_errors[:10])
            )

        report = _cycle_report(result)
        report["runtime_configuration"] = {
            "config_path": str(args.config),
            "config_sha256": config_sha256,
            "config_change_policy": "blocked_without_new_paper_account",
        }
        report["market_data"] = {
            "exchange": bundle.exchange,
            "calendar_operator_attestation": True,
            "quote_count": len(bundle.quotes),
            "forecast_count": len(bundle.forecasts),
            "return_observation_count": len(bundle.return_panel.observations),
            "return_panel_snapshot_id": str(bundle.return_panel.snapshot_id),
            "return_panel_provenance": bundle.return_panel.provenance_ref,
            "bundle_sha256": bundle.bundle_sha256,
            "calendar_grade": CalendarGrade.OPERATOR_ATTESTED.value,
            "calendar_sha256": calendar_hash,
        }
        report["account_health"] = {
            "risk_halted": engine.portfolio.risk_authority.is_halted,
            "risk_halt_reason": engine.portfolio.risk_authority.halt_reason,
            "active_orders": len(engine.portfolio.order_manager.get_active_orders()),
            "accounting_reconciliation": "passed",
            "portfolio_integrity": "passed",
        }
        _write_json_atomic(report_path, report)
        completed_at = datetime.now(timezone.utc).isoformat()
        manifest.update({
            "initial_cash": str(args.initial_cash),
            "last_completed_session": result.trade_date.isoformat(),
            "last_report": str(report_path),
            "last_calendar_sha256": calendar_hash,
            "execution_journal": str(journal_path),
            "risk_halted": engine.portfolio.risk_authority.is_halted,
            "risk_halt_reason": engine.portfolio.risk_authority.halt_reason,
            "session_attempt": {
                "session_date": result.trade_date.isoformat(),
                "state": "completed",
                "started_at": attempt_started,
                "completed_at": completed_at,
            },
        })
        _write_json_atomic(manifest_path, manifest)
        print(json.dumps({"report": str(report_path), "result": report}, indent=2))
        return 0
    except Exception:
        failed_at = datetime.now(timezone.utc).isoformat()
        if engine is not None:
            manifest.update({
                "risk_halted": engine.portfolio.risk_authority.is_halted,
                "risk_halt_reason": engine.portfolio.risk_authority.halt_reason,
            })
        manifest["session_attempt"] = {
            "session_date": bundle.as_of.date().isoformat(),
            "state": "failed",
            "started_at": attempt_started,
            "failed_at": failed_at,
            "failure": "paper session failed; reconcile the execution journal before retrying",
        }
        _write_json_atomic(manifest_path, manifest)
        raise
    finally:
        if engine is not None:
            engine.close()



def show_status(args: argparse.Namespace) -> int:
    state_dir = args.state_dir
    journal_path, manifest_path = _manifest_paths(state_dir)
    if not journal_path.exists():
        raise ValueError(f"no paper execution journal at {journal_path}")
    manifest = _read_manifest(manifest_path, args.initial_cash)
    opening_snapshot = _load_opening_snapshot(state_dir, manifest, args.initial_cash)
    engine = PaperTradingEngine(
        initial_cash=Decimal("0") if opening_snapshot is not None else args.initial_cash,
        execution_journal_path=str(journal_path),
        opening_account_snapshot=opening_snapshot,
    )
    positions = engine.portfolio.get_positions()
    cash = engine.portfolio.cash_ledger.get_position()
    valuation = {
        "status": "NOT_RECONSTRUCTED",
        "reason": (
            "No checksummed market-mark snapshot matches the last completed session, "
            "or the snapshot does not cover every open holding; do not treat cash-only valuation "
            "as portfolio NAV."
        ),
    }
    last_session_text = manifest.get("last_completed_session")
    session_attempt = manifest.get("session_attempt")
    attempt_is_resolved = (
        session_attempt is None
        or (
            isinstance(session_attempt, dict)
            and session_attempt.get("state") in {"completed", "acknowledged"}
        )
    )
    if last_session_text and attempt_is_resolved:
        last_session = date.fromisoformat(last_session_text)
        if (
            opening_snapshot is not None
            and last_session == opening_snapshot.as_of
            and set(positions).issubset(set(opening_snapshot.marks))
        ):
            engine.portfolio.update_market_prices(opening_snapshot.marks, last_session)
            reconstructed_nav = engine.portfolio.current_nav
            if reconstructed_nav.is_finite() and reconstructed_nav > 0:
                valuation = {
                    "status": "RECONSTRUCTED",
                    "as_of": last_session.isoformat(),
                    "nav_inr": str(reconstructed_nav),
                    "market_snapshot_id": "opening-account-snapshot",
                    "market_snapshot_sha256": opening_snapshot.snapshot_sha256,
                    "provenance_ref": opening_snapshot.source.get("source_id"),
                    "source_grade": opening_snapshot.source.get("source_grade"),
                    "reconciliation_reference": opening_snapshot.source.get("reconciliation_reference"),
                    "reconciled_by": opening_snapshot.source.get("reconciled_by"),
                    "reconciled_at": opening_snapshot.source.get("reconciled_at"),
                    "marked_holdings": len(positions),
                    "available_marks": len(opening_snapshot.marks),
                }
        else:
            market_snapshot = engine.portfolio.event_store.get_market_snapshot(last_session)
            if market_snapshot is not None and set(positions).issubset(set(market_snapshot["prices"])):
                engine.portfolio.update_market_prices(market_snapshot["prices"], last_session)
                reconstructed_nav = engine.portfolio.current_nav
                if reconstructed_nav.is_finite() and reconstructed_nav > 0:
                    valuation = {
                        "status": "RECONSTRUCTED",
                        "as_of": last_session.isoformat(),
                        "nav_inr": str(reconstructed_nav),
                        "market_snapshot_id": market_snapshot["snapshot_id"],
                        "market_snapshot_sha256": market_snapshot["content_hash"],
                        "provenance_ref": market_snapshot["provenance_ref"],
                        "marked_holdings": len(positions),
                        "available_marks": len(market_snapshot["prices"]),
                    }
    reconciliation_errors = engine.portfolio.reconcile_accounting()
    integrity_errors = engine.validate_state()
    critical_delivery_failures = engine.portfolio.event_store.get_failed_deliveries()
    if manifest.get("risk_halted") and not engine.portfolio.risk_authority.is_halted:
        engine.portfolio.risk_authority.emergency_halt(
            str(manifest.get("risk_halt_reason") or "Persisted risk halt")
        )
    risk_halted = engine.portfolio.risk_authority.is_halted
    health_critical = bool(
        reconciliation_errors or integrity_errors or critical_delivery_failures
    )
    session_attempt = manifest.get("session_attempt")
    unresolved_attempt = bool(
        session_attempt is not None
        and (
            not isinstance(session_attempt, dict)
            or session_attempt.get("state") not in {"completed", "acknowledged"}
        )
    )
    account_health = (
        "CRITICAL" if health_critical else (
            "HALTED" if risk_halted or unresolved_attempt else "HEALTHY"
        )
    )
    status = {
        "execution_mode": "PAPER",
        "last_completed_session": manifest.get("last_completed_session"),
        "last_report": manifest.get("last_report"),
        "session_attempt": session_attempt,
        "journal_events": len(engine.portfolio.event_store.get_all_events()),
        "active_orders": [
            {
                "order_id": str(order.order_id),
                "security_id": str(order.security_id),
                "side": order.side.value,
                "remaining_quantity": str(order.remaining_quantity),
                "status": order.status.value,
            }
            for order in engine.portfolio.order_manager.get_active_orders()
        ],
        "positions": {
            str(security_id): {
                "quantity": str(position["quantity"]),
                "cost_basis": str(position["cost_basis"]),
            }
            for security_id, position in positions.items()
        },
        "cash_inr": {
            "settled": str(cash.settled_cash),
            "unsettled_receivables": str(cash.unsettled_receivables),
            "unsettled_payables": str(cash.unsettled_payables),
            "restricted": str(cash.restricted_cash),
            "available": str(engine.portfolio.available_cash),
        },
        "valuation": valuation,
        "risk": {
            "halted": risk_halted,
            "halt_reason": engine.portfolio.risk_authority.halt_reason,
        },
        "account_health": {
            "status": account_health,
            "accounting_reconciliation": (
                "passed" if not reconciliation_errors else "failed"
            ),
            "reconciliation_errors": reconciliation_errors,
            "portfolio_integrity": "passed" if not integrity_errors else "failed",
            "integrity_errors": integrity_errors,
            "critical_delivery_failures": critical_delivery_failures,
        },
    }
    print(json.dumps(status, indent=2))
    engine.close()
    return 2 if health_critical or risk_halted or unresolved_attempt else 0


def resolve_session_attempt(args: argparse.Namespace) -> int:
    """Acknowledge a failed session only after journal reconciliation and no-replay review."""
    journal_path, manifest_path = _manifest_paths(args.state_dir)
    if not manifest_path.exists() or not journal_path.exists():
        raise ValueError("paper account manifest and execution journal are both required")
    manifest = _read_manifest(manifest_path, args.initial_cash)
    opening_snapshot = _load_opening_snapshot(args.state_dir, manifest, args.initial_cash)
    attempt = manifest.get("session_attempt")
    if not isinstance(attempt, dict) or attempt.get("state") not in {"running", "failed"}:
        raise ValueError("there is no unresolved running or failed paper session attempt")
    if attempt.get("session_date") != args.session_date.isoformat():
        raise ValueError("session_date does not match the unresolved paper session attempt")
    reason = args.reason.strip()
    if not reason or len(reason) > 500:
        raise ValueError("resolution reason must contain 1 to 500 non-whitespace characters")
    if not args.confirm_journal_reconciled:
        raise ValueError("explicit journal-reconciliation confirmation is required")

    engine = PaperTradingEngine(
        initial_cash=Decimal("0") if opening_snapshot is not None else args.initial_cash,
        execution_journal_path=str(journal_path),
        opening_account_snapshot=opening_snapshot,
    )
    try:
        active_orders = engine.portfolio.order_manager.get_active_orders()
        if active_orders and not getattr(args, "cancel_active_orders", False):
            raise ValueError(
                f"{len(active_orders)} active order(s) remain; inspect them and rerun with "
                "--cancel-active-orders to record explicit paper cancellations"
            )
        for order in active_orders:
            engine.portfolio.order_manager.cancel_order(
                order.order_id,
                reason=f"operator session recovery: {reason}",
            )
        reconciliation = engine.portfolio.reconcile_accounting()
        critical_failures = engine.portfolio.event_store.get_failed_deliveries()
        if reconciliation or critical_failures:
            raise ValueError(
                "cannot acknowledge session while accounting reconciliation or event delivery is failing"
            )
        prior_completed = manifest.get("last_completed_session")
        if prior_completed and args.session_date <= date.fromisoformat(prior_completed):
            raise ValueError("unresolved session date is not after the last completed session")
        now = datetime.now(timezone.utc).isoformat()
        manifest["last_completed_session"] = args.session_date.isoformat()
        attempt.update({
            "state": "acknowledged",
            "acknowledged_at": now,
            "resolution_reason": reason,
        "cancelled_active_orders": len(active_orders),
            "resolution": "operator_reviewed_journal_and_skipped_replay",
        })
        manifest["session_attempt"] = attempt
        _write_json_atomic(manifest_path, manifest)
    finally:
        engine.close()

    print(json.dumps({
        "execution_mode": "PAPER",
        "session_date": args.session_date.isoformat(),
        "session_attempt": "acknowledged",
        "last_completed_session": manifest["last_completed_session"],
        "risk_halted": bool(manifest.get("risk_halted", False)),
        "risk_halt_reason": manifest.get("risk_halt_reason", ""),
        "resolution_reason": reason,
    }, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m quant_next.bot",
        description="QUANT-M2 operational paper-trading runner (paper only).",
    )
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="validate inputs and run one paper session")
    bundle_group = run_parser.add_mutually_exclusive_group(required=True)
    bundle_group.add_argument("--bundle", type=Path, help="local JSON market/forecast bundle")
    bundle_group.add_argument("--bundle-url", help="HTTPS endpoint returning a QUANT-M2 schema v1 bundle")
    run_parser.add_argument("--api-key-env", default="QUANT_MARKET_DATA_API_KEY",
                            help="environment variable containing the secret for --bundle-url")
    run_parser.add_argument("--calendar-csv", type=Path, required=True, help="exchange holiday CSV")
    run_parser.add_argument("--calendar-date-column", default="date")
    run_parser.add_argument(
        "--attest-official-calendar", action="store_true",
        help="attest that the supplied CSV is the complete official exchange holiday list",
    )
    run_parser.add_argument("--config", type=Path)
    run_parser.add_argument("--state-dir", type=Path, default=Path("state/paper"))
    run_parser.add_argument("--report-dir", type=Path, default=Path("reports/paper"))
    run_parser.add_argument("--initial-cash", type=_decimal_argument, default=Decimal("1000000"))
    run_parser.set_defaults(handler=run_paper_session)

    init_parser = subparsers.add_parser("init", help="initialize a flat or reconciled opening-snapshot paper account")
    init_parser.add_argument("--state-dir", type=Path, default=Path("state/paper"))
    init_parser.add_argument("--initial-cash", type=_decimal_argument, default=Decimal("1000000"))
    init_parser.add_argument(
        "--opening-account-snapshot", type=Path,
        help="optional checksummed JSON snapshot exported from reconciled broker/bank/accounting ledgers",
    )
    init_parser.set_defaults(handler=init_paper_account)

    resolve_parser = subparsers.add_parser(
        "resolve-session-attempt",
        help="acknowledge a failed session after manual journal reconciliation; never replays it",
    )
    resolve_parser.add_argument("--state-dir", type=Path, default=Path("state/paper"))
    resolve_parser.add_argument("--initial-cash", type=_decimal_argument, default=Decimal("1000000"))
    resolve_parser.add_argument("--session-date", type=date.fromisoformat, required=True)
    resolve_parser.add_argument("--reason", required=True)
    resolve_parser.add_argument(
        "--cancel-active-orders", action="store_true",
        help="explicitly cancel any remaining active paper orders before acknowledging and skipping replay",
    )
    resolve_parser.add_argument(
        "--confirm-journal-reconciled", action="store_true", required=True,
        help="confirm the paper execution journal and any partial session effects were reviewed",
    )
    resolve_parser.set_defaults(handler=resolve_session_attempt)

    status_parser = subparsers.add_parser("status", help="inspect the persisted paper account")
    status_parser.add_argument("--state-dir", type=Path, default=Path("state/paper"))
    status_parser.add_argument("--initial-cash", type=_decimal_argument, default=Decimal("1000000"))
    status_parser.set_defaults(handler=show_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        return args.handler(args)
    except (PaperBundleError, PaperBotCycleRejected, ValueError, TypeError, OSError) as exc:
        logger.error("Paper session stopped: %s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
