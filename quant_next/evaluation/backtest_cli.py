"""Runnable entry point for canonical, prepared-session historical simulations."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo
from uuid import UUID

from quant_next.bot.cli import load_paper_bot_config
from quant_next.bot.input_bundle import PaperBundleError, parse_paper_cycle_bundle
from quant_next.evaluation.canonical_backtest import (
    BacktestPreRegistration, CanonicalBacktestRejected,
    CanonicalBacktestSession, CanonicalEngineBacktester,
)
from quant_next.evaluation.experiment_manifest import ExperimentManifest
from quant_next.evaluation.trial_ledger import SQLiteTrialLedger
from quant_next.paper.broker import PaperBrokerConfig
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.research.causal_dedup import CausalSourceType
from quant_next.research.mechanism_spec import MechanismHorizon


class HistoricalBacktestBundleError(ValueError):
    """Malformed or incomplete historical simulation input."""


def _obj(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise HistoricalBacktestBundleError(f"{label} must be a JSON object")
    return value


def _req(obj: dict, key: str, label: str) -> Any:
    if key not in obj:
        raise HistoricalBacktestBundleError(f"{label}.{key} is required")
    return obj[key]


def _str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HistoricalBacktestBundleError(f"{label} must be a non-empty string")
    return value.strip()


def _dec(value: Any, label: str, *, positive: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise HistoricalBacktestBundleError(f"{label} must be a decimal")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HistoricalBacktestBundleError(f"{label} must be a decimal") from exc
    if not result.is_finite() or (positive and result <= 0):
        raise HistoricalBacktestBundleError(f"{label} must be finite" + (" and positive" if positive else ""))
    return result


def _calendar(raw: Any) -> tuple[tuple[date, ...], dict]:
    obj = _obj(raw, "exchange_calendar")
    source_ref = _str(_req(obj, "source_ref", "exchange_calendar"), "exchange_calendar.source_ref")
    grade = _str(_req(obj, "grade", "exchange_calendar"), "exchange_calendar.grade")
    digest = _str(_req(obj, "sha256", "exchange_calendar"), "exchange_calendar.sha256").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise HistoricalBacktestBundleError("exchange_calendar.sha256 must be a 64-character SHA-256 digest")
    raw_dates = _req(obj, "sessions", "exchange_calendar")
    if not isinstance(raw_dates, list) or not raw_dates:
        raise HistoricalBacktestBundleError("exchange_calendar.sessions must be a non-empty array")
    dates = []
    for index, value in enumerate(raw_dates):
        if not isinstance(value, str):
            raise HistoricalBacktestBundleError(f"exchange_calendar.sessions[{index}] must be YYYY-MM-DD")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise HistoricalBacktestBundleError(f"exchange_calendar.sessions[{index}] is not a date") from exc
        if parsed.isoformat() != value:
            raise HistoricalBacktestBundleError(f"exchange_calendar.sessions[{index}] must be canonical YYYY-MM-DD")
        dates.append(parsed)
    result = tuple(dates)
    if tuple(sorted(set(result))) != result:
        raise HistoricalBacktestBundleError("exchange calendar dates must be unique and strictly increasing")
    canonical_dates = json.dumps(
        [day.isoformat() for day in result],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    expected_digest = hashlib.sha256(canonical_dates).hexdigest()
    if digest != expected_digest:
        raise HistoricalBacktestBundleError(
            "exchange_calendar.sha256 does not match the canonical ordered session-date array"
        )
    return result, {"source_ref": source_ref, "grade": grade, "sha256": digest}


def _aware_datetime(value: Any, label: str) -> datetime:
    if not isinstance(value, str):
        raise HistoricalBacktestBundleError(f"{label} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HistoricalBacktestBundleError(f"{label} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HistoricalBacktestBundleError(f"{label} must include a timezone")
    return parsed


def _parse_strategy_routing(raw: Any, label: str) -> dict:
    """Parse optional categorical regime + family discovery input for a canonical session."""
    if raw is None:
        return {
            "aggregate_market_state": None,
            "discovery_signals": (),
            "aggregate_market_state_knowledge_cutoff": None,
            "aggregate_market_state_source_ref": None,
            "aggregate_market_state_source_sha256": None,
            "discovery_source_ref": None,
            "discovery_source_sha256": None,
        }
    obj = _obj(raw, f"{label}.strategy_routing")
    schema_version = obj.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version != 1
    ):
        raise HistoricalBacktestBundleError(
            f"{label}.strategy_routing.schema_version must be integer 1"
        )
    state_raw = _obj(
        _req(obj, "aggregate_market_state", f"{label}.strategy_routing"),
        f"{label}.strategy_routing.aggregate_market_state",
    )
    try:
        regime = MarketRegime(_str(
            _req(state_raw, "regime", f"{label}.strategy_routing.aggregate_market_state"),
            f"{label}.strategy_routing.aggregate_market_state.regime",
        ))
    except ValueError as exc:
        raise HistoricalBacktestBundleError(
            f"{label}.strategy_routing.aggregate_market_state.regime is unknown"
        ) from exc

    def optional_number(value: Any, name: str) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise HistoricalBacktestBundleError(f"{name} must be numeric or null")
        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise HistoricalBacktestBundleError(f"{name} must be numeric or null") from exc
        import math
        if not math.isfinite(result):
            raise HistoricalBacktestBundleError(f"{name} must be finite")
        return result

    try:
        state_as_of = date.fromisoformat(_str(
            _req(state_raw, "as_of", f"{label}.strategy_routing.aggregate_market_state"),
            f"{label}.strategy_routing.aggregate_market_state.as_of",
        ))
        state = AggregateMarketState(
            as_of=state_as_of,
            regime=regime,
            advance_decline_ratio=optional_number(
                state_raw.get("advance_decline_ratio"),
                f"{label}.strategy_routing.aggregate_market_state.advance_decline_ratio",
            ),
            pct_above_50dma=optional_number(
                state_raw.get("pct_above_50dma"),
                f"{label}.strategy_routing.aggregate_market_state.pct_above_50dma",
            ),
            pct_above_200dma=optional_number(
                state_raw.get("pct_above_200dma"),
                f"{label}.strategy_routing.aggregate_market_state.pct_above_200dma",
            ),
            median_realized_vol_20d=optional_number(
                state_raw.get("median_realized_vol_20d"),
                f"{label}.strategy_routing.aggregate_market_state.median_realized_vol_20d",
            ),
            vol_regime_percentile=optional_number(
                state_raw.get("vol_regime_percentile"),
                f"{label}.strategy_routing.aggregate_market_state.vol_regime_percentile",
            ),
            cross_sectional_return_std_20d=optional_number(
                state_raw.get("cross_sectional_return_std_20d"),
                f"{label}.strategy_routing.aggregate_market_state.cross_sectional_return_std_20d",
            ),
            universe_median_return_60d=optional_number(
                state_raw.get("universe_median_return_60d"),
                f"{label}.strategy_routing.aggregate_market_state.universe_median_return_60d",
            ),
            n_securities=_req(
                state_raw, "n_securities",
                f"{label}.strategy_routing.aggregate_market_state",
            ),
            data_quality_flag=_str(
                _req(state_raw, "data_quality_flag", f"{label}.strategy_routing.aggregate_market_state"),
                f"{label}.strategy_routing.aggregate_market_state.data_quality_flag",
            ),
        )
    except (TypeError, ValueError) as exc:
        if isinstance(exc, HistoricalBacktestBundleError):
            raise
        raise HistoricalBacktestBundleError(
            f"{label}.strategy_routing.aggregate_market_state is invalid: {exc}"
        ) from exc

    raw_signals = obj.get("discovery_signals", [])
    if not isinstance(raw_signals, list):
        raise HistoricalBacktestBundleError(
            f"{label}.strategy_routing.discovery_signals must be an array"
        )
    signals = []
    for signal_index, raw_signal in enumerate(raw_signals):
        signal_label = f"{label}.strategy_routing.discovery_signals[{signal_index}]"
        item = _obj(raw_signal, signal_label)
        def signal_string(key: str) -> str:
            return _str(_req(item, key, signal_label), f"{signal_label}.{key}")
        def string_list(key: str) -> list[str]:
            value = _req(item, key, signal_label)
            if not isinstance(value, list) or any(
                not isinstance(entry, str) or not entry.strip() for entry in value
            ):
                raise HistoricalBacktestBundleError(
                    f"{signal_label}.{key} must be an array of non-empty strings"
                )
            return value

        try:
            signal_date = date.fromisoformat(signal_string("signal_date"))
            strength = SignalStrength(signal_string("signal_strength"))
            horizon = MechanismHorizon(signal_string("expected_horizon"))
            causal_raw = item.get("causal_source_type")
            causal_type = CausalSourceType(causal_raw) if causal_raw is not None else None
            edge_raw = item.get("estimated_edge")
            edge = _dec(edge_raw, f"{signal_label}.estimated_edge") if edge_raw is not None else None
            confidence_raw = item.get("confidence_score")
            if confidence_raw is not None and (
                isinstance(confidence_raw, bool)
                or not isinstance(confidence_raw, (int, float))
            ):
                raise ValueError("confidence_score must be a JSON number or null")
            confidence = None if confidence_raw is None else float(confidence_raw)
            if confidence is not None and (not 0.0 <= confidence <= 1.0):
                raise ValueError("confidence_score must be finite and in [0, 1]")
            event_raw = item.get("causal_event_date")
            event_date = _aware_datetime(event_raw, f"{signal_label}.causal_event_date") if event_raw is not None else None
            raw_features = item.get("raw_features", {})
            if not isinstance(raw_features, dict):
                raise ValueError("raw_features must be an object")
            signals.append(DiscoverySignal(
                signal_id=UUID(signal_string("signal_id")),
                security_id=UUID(signal_string("security_id")),
                family_name=signal_string("family_name"),
                signal_date=signal_date,
                signal_strength=strength,
                thesis=signal_string("thesis"),
                supporting_evidence=string_list("supporting_evidence"),
                contradicting_evidence=string_list("contradicting_evidence"),
                bear_case=signal_string("bear_case"),
                estimated_edge=edge,
                confidence_score=confidence,
                expected_horizon=horizon,
                executability_notes=item.get("executability_notes", ""),
                circuit_risk=item.get("circuit_risk", False),
                liquidity_assessment=item.get("liquidity_assessment", ""),
                causal_source_type=causal_type,
                causal_entity_id=item.get("causal_entity_id", ""),
                causal_event_date=event_date,
                raw_features=raw_features,
            ))
        except (ValueError, TypeError) as exc:
            raise HistoricalBacktestBundleError(
                f"{signal_label} is invalid: {exc}"
            ) from exc

    source_digest = _str(
        _req(obj, "source_sha256", f"{label}.strategy_routing"),
        f"{label}.strategy_routing.source_sha256",
    )
    if not re.fullmatch(r"[0-9a-f]{64}", source_digest):
        raise HistoricalBacktestBundleError(
            f"{label}.strategy_routing.source_sha256 must be lowercase SHA-256"
        )
    discovery_source_ref_raw = obj.get("discovery_source_ref")
    discovery_source_sha_raw = obj.get("discovery_source_sha256")
    if discovery_source_ref_raw is None and discovery_source_sha_raw is None:
        discovery_source_ref = None
        discovery_source_sha = None
    else:
        discovery_source_ref = _str(
            _req(obj, "discovery_source_ref", f"{label}.strategy_routing"),
            f"{label}.strategy_routing.discovery_source_ref",
        )
        discovery_source_sha = _str(
            _req(obj, "discovery_source_sha256", f"{label}.strategy_routing"),
            f"{label}.strategy_routing.discovery_source_sha256",
        )
        if not re.fullmatch(r"[0-9a-f]{64}", discovery_source_sha):
            raise HistoricalBacktestBundleError(
                f"{label}.strategy_routing.discovery_source_sha256 must be lowercase SHA-256"
            )

    return {
        "aggregate_market_state": state,
        "discovery_signals": tuple(signals),
        "discovery_source_ref": discovery_source_ref,
        "discovery_source_sha256": discovery_source_sha,
        "aggregate_market_state_knowledge_cutoff": _aware_datetime(
            _req(obj, "knowledge_cutoff", f"{label}.strategy_routing"),
            f"{label}.strategy_routing.knowledge_cutoff",
        ),
        "aggregate_market_state_source_ref": _str(
            _req(obj, "source_ref", f"{label}.strategy_routing"),
            f"{label}.strategy_routing.source_ref",
        ),
        "aggregate_market_state_source_sha256": source_digest,
    }


def _session(raw: Any, index: int) -> CanonicalBacktestSession:
    label = f"sessions[{index}]"
    row = _obj(raw, label)
    cycle_raw = _obj(_req(row, "paper_cycle", label), f"{label}.paper_cycle")
    meta = _obj(_req(row, "backtest_metadata", label), f"{label}.backtest_metadata")
    try:
        cycle = parse_paper_cycle_bundle(cycle_raw)
        missing_adv = [quote.symbol for quote in cycle.quotes if quote.average_daily_volume is None]
        if missing_adv:
            raise HistoricalBacktestBundleError(
                f"{label} is missing average_daily_volume for: {', '.join(missing_adv[:10])}"
            )
        missing_restrictions = [
            quote.symbol for quote in cycle.quotes if quote.market_restrictions is None
        ]
        if missing_restrictions:
            raise HistoricalBacktestBundleError(
                f"{label} is missing source-attributed market restrictions for: "
                f"{', '.join(missing_restrictions[:10])}"
            )
        for quote in cycle.quotes:
            restrictions = quote.market_restrictions
            if restrictions.trade_date != cycle.as_of.astimezone(ZoneInfo("Asia/Kolkata")).date():
                raise HistoricalBacktestBundleError(
                    f"{label} market restrictions for {quote.symbol} have the wrong trade_date"
                )
            if (
                restrictions.public_available_at > cycle.as_of
                or restrictions.system_ingested_at > cycle.as_of
            ):
                raise HistoricalBacktestBundleError(
                    f"{label} market restrictions for {quote.symbol} were unavailable at the decision cutoff"
                )
        quote_ids = {quote.security_id for quote in cycle.quotes}
        missing_tax = quote_ids - set(cycle.tax_cost_rate_on_sales)
        if missing_tax:
            symbols_by_id = {quote.security_id: quote.symbol for quote in cycle.quotes}
            names = [symbols_by_id[item] for item in sorted(missing_tax, key=lambda value: value.hex)]
            raise HistoricalBacktestBundleError(
                f"{label} is missing explicit per-security tax-on-sale estimates for: "
                f"{', '.join(names[:10])}"
            )
        strategy_routing = _parse_strategy_routing(
            meta.get("strategy_routing"), f"{label}.backtest_metadata"
        )
        delisted = _req(meta, "delisted_security_count", f"{label}.backtest_metadata")
        if isinstance(delisted, bool) or not isinstance(delisted, int) or delisted < 0:
            raise HistoricalBacktestBundleError(f"{label}.backtest_metadata.delisted_security_count must be a non-negative integer")
        return CanonicalBacktestSession(
            decision_at=cycle.as_of,
            quotes=cycle.quotes,
            forecasts=cycle.forecasts,
            return_panel=cycle.return_panel,
            sector_by_security=cycle.sector_by_security,
            tax_cost_rate_on_sales=cycle.tax_cost_rate_on_sales,
            tax_estimate_source_ref=_str(_req(meta, "tax_estimate_source_ref", label), f"{label}.tax_estimate_source_ref"),
            tax_policy_grade=_str(_req(meta, "tax_policy_grade", label), f"{label}.tax_policy_grade"),
            data_snapshot_id=_str(_req(meta, "data_snapshot_id", label), f"{label}.data_snapshot_id"),
            market_snapshot_id=_str(_req(meta, "market_snapshot_id", label), f"{label}.market_snapshot_id"),
            market_provenance_ref=_str(_req(meta, "market_provenance_ref", label), f"{label}.market_provenance_ref"),
            coverage_grade=_str(_req(meta, "coverage_grade", label), f"{label}.coverage_grade"),
            delisted_security_count=delisted,
            cash_return_label=_str(_req(meta, "cash_return_label", label), f"{label}.cash_return_label"),
            nifty_500_tri_return=_dec(_req(meta, "nifty_500_tri_return", label), f"{label}.nifty_500_tri_return"),
            nifty_500_tri_source_ref=_str(_req(meta, "nifty_500_tri_source_ref", label), f"{label}.nifty_500_tri_source_ref"),
            investable_universe_return=_dec(_req(meta, "investable_universe_return", label), f"{label}.investable_universe_return"),
            investable_universe_source_ref=_str(_req(meta, "investable_universe_source_ref", label), f"{label}.investable_universe_source_ref"),
            market_state_axes=cycle.market_state_axes,
            **strategy_routing,
        )
    except (PaperBundleError, CanonicalBacktestRejected, TypeError, ValueError) as exc:
        if isinstance(exc, HistoricalBacktestBundleError):
            raise
        raise HistoricalBacktestBundleError(f"{label}: {exc}") from exc


def load_historical_backtest_bundle(path: str | Path) -> tuple[dict, str]:
    """Validate and materialize a prepared historical-session JSON bundle."""
    source = Path(path)
    try:
        payload = source.read_bytes()
    except OSError as exc:
        raise HistoricalBacktestBundleError(f"cannot read {source}: {exc}") from exc
    digest = hashlib.sha256(payload).hexdigest()
    try:
        doc = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HistoricalBacktestBundleError("bundle must be valid UTF-8 JSON") from exc
    obj = _obj(doc, "bundle")
    if isinstance(obj.get("schema_version"), bool) or obj.get("schema_version") != 1:
        raise HistoricalBacktestBundleError("schema_version must be integer 1")

    exp = _obj(_req(obj, "experiment", "bundle"), "experiment")
    manifest = ExperimentManifest(
        experiment_name=_str(_req(exp, "experiment_name", "experiment"), "experiment.experiment_name"),
        code_version=_str(_req(exp, "code_version", "experiment"), "experiment.code_version"),
        data_snapshot_id=_str(_req(exp, "data_snapshot_id", "experiment"), "experiment.data_snapshot_id"),
        dependencies=_obj(exp.get("dependencies", {}), "experiment.dependencies"),
        parameters=_obj(exp.get("parameters", {}), "experiment.parameters"),
        random_seeds=_obj(exp.get("random_seeds", {}), "experiment.random_seeds"),
        model_versions=_obj(exp.get("model_versions", {}), "experiment.model_versions"),
        cost_assumptions=_obj(exp.get("cost_assumptions", {}), "experiment.cost_assumptions"),
        tax_assumptions=_obj(exp.get("tax_assumptions", {}), "experiment.tax_assumptions"),
        execution_assumptions=_obj(exp.get("execution_assumptions", {}), "experiment.execution_assumptions"),
        hypothesis=exp.get("hypothesis"),
        notes=exp.get("notes", ""),
    )
    for key, value in manifest.random_seeds.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise HistoricalBacktestBundleError(f"experiment.random_seeds.{key} must be a non-negative integer")
    if manifest.hypothesis is not None and (not isinstance(manifest.hypothesis, str) or not manifest.hypothesis.strip()):
        raise HistoricalBacktestBundleError("experiment.hypothesis must be a non-empty string or null")
    if not isinstance(manifest.notes, str):
        raise HistoricalBacktestBundleError("experiment.notes must be a string")
    if not re.fullmatch(r"[0-9a-f]{40}", manifest.code_version):
        raise HistoricalBacktestBundleError(
            "experiment.code_version must be the exact 40-character lowercase Git commit SHA"
        )

    pre = _obj(_req(obj, "pre_registration", "bundle"), "pre_registration")
    budget = _req(pre, "trial_budget", "pre_registration")
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 1:
        raise HistoricalBacktestBundleError("pre_registration.trial_budget must be positive integer")
    prereg = BacktestPreRegistration(
        minimum_net_excess_return=_dec(_req(pre, "minimum_net_excess_return", "pre_registration"), "pre_registration.minimum_net_excess_return"),
        maximum_drawdown=_dec(_req(pre, "maximum_drawdown", "pre_registration"), "pre_registration.maximum_drawdown"),
        trial_budget=budget,
        kill_rule=_str(_req(pre, "kill_rule", "pre_registration"), "pre_registration.kill_rule"),
        benchmark_id=pre.get("benchmark_id", "NIFTY_500_TRI"),
    )

    calendar_dates, calendar_meta = _calendar(_req(obj, "exchange_calendar", "bundle"))
    aums_raw = _req(obj, "aum_levels", "bundle")
    costs_raw = _req(obj, "cost_multipliers", "bundle")
    if not isinstance(aums_raw, list) or len(aums_raw) < 2:
        raise HistoricalBacktestBundleError("aum_levels needs at least two levels")
    if not isinstance(costs_raw, list) or len(costs_raw) < 3:
        raise HistoricalBacktestBundleError("cost_multipliers must include 1x, 2x and 3x")
    aums = tuple(_dec(x, f"aum_levels[{i}]", positive=True) for i, x in enumerate(aums_raw))
    costs = tuple(_dec(x, f"cost_multipliers[{i}]", positive=True) for i, x in enumerate(costs_raw))
    if len(set(aums)) != len(aums) or len(set(costs)) != len(costs):
        raise HistoricalBacktestBundleError("AUM levels and cost multipliers must be unique")
    if not {Decimal("1"), Decimal("2"), Decimal("3")}.issubset(set(costs)):
        raise HistoricalBacktestBundleError("cost_multipliers must include exactly the required 1x, 2x and 3x bands (additional bands are allowed)")

    raw_sessions = _req(obj, "sessions", "bundle")
    if not isinstance(raw_sessions, list) or len(raw_sessions) < 2:
        raise HistoricalBacktestBundleError("sessions must contain at least two decision sessions")
    sessions = tuple(_session(row, i) for i, row in enumerate(raw_sessions))
    decision_dates = tuple(
        row.decision_at.astimezone(ZoneInfo("Asia/Kolkata")).date()
        for row in sessions
    )
    if any(b <= a for a, b in zip(decision_dates, decision_dates[1:])):
        raise HistoricalBacktestBundleError("sessions must be strictly chronological with unique decision dates")
    calendar_idx = {day: index for index, day in enumerate(calendar_dates)}
    missing = [day.isoformat() for day in decision_dates if day not in calendar_idx]
    if missing:
        raise HistoricalBacktestBundleError("decision dates absent from exchange calendar: " + ", ".join(missing[:10]))
    indexes = [calendar_idx[day] for day in decision_dates]
    if indexes != list(range(indexes[0], indexes[0] + len(indexes))):
        raise HistoricalBacktestBundleError("sessions has gaps against exchange_calendar; incomplete periods are rejected")

    # Return history must be a known, gap-free slice of the same exchange calendar.
    for session_index, session in enumerate(sessions):
        panel = session.return_panel
        panel_dates = tuple(row.session_date for row in panel.observations)
        unknown_rows = [
            row.session_date.isoformat() for row in panel.observations
            if row.available_at is None
        ]
        if unknown_rows:
            raise HistoricalBacktestBundleError(
                f"sessions[{session_index}] has return rows with unknown availability timestamps: "
                + ", ".join(unknown_rows[:10])
            )
        missing_panel_dates = [
            day.isoformat() for day in panel_dates if day not in calendar_idx
        ]
        if missing_panel_dates:
            raise HistoricalBacktestBundleError(
                f"sessions[{session_index}] return observations are absent from exchange_calendar: "
                + ", ".join(missing_panel_dates[:10])
            )
        panel_indexes = [calendar_idx[day] for day in panel_dates]
        if panel_indexes != list(range(panel_indexes[0], panel_indexes[0] + len(panel_indexes))):
            raise HistoricalBacktestBundleError(
                f"sessions[{session_index}] return panel has missing exchange sessions"
            )

    # Pin evaluation metadata and the exact input bytes in each trial manifest.
    manifest.parameters = {
        **dict(manifest.parameters),
        "input_bundle_sha256": digest,
        "exchange_calendar_sha256": calendar_meta["sha256"],
    }
    manifest.config_hash = manifest.compute_hash()
    return {
        "manifest": manifest,
        "preregistration": prereg,
        "aum_levels": aums,
        "cost_multipliers": costs,
        "sessions": sessions,
        "exchange_calendar": calendar_meta,
    }, digest


def _validate_sessions_for_bot_config(sessions, config) -> None:
    """Reject sessions the configured paper engine cannot safely consume."""
    for index, session in enumerate(sessions):
        label = f"sessions[{index}]"
        panel_age = session.decision_at - session.return_panel.cutoff_at
        if panel_age < timedelta(0) or panel_age > config.max_panel_age:
            raise HistoricalBacktestBundleError(f"{label} PIT return panel is future-dated or stale")
        if len(session.return_panel.observations) < config.minimum_history_sessions:
            raise HistoricalBacktestBundleError(
                f"{label} has {len(session.return_panel.observations)} return observations; "
                f"{config.minimum_history_sessions} required by the paper scenario engine"
            )
        for quote in session.quotes:
            age = session.decision_at - quote.timestamp
            if age < timedelta(0) or age > config.max_quote_age:
                raise HistoricalBacktestBundleError(
                    f"{label} quote for {quote.symbol} is future-dated or stale"
                )
        for forecast in session.forecasts:
            age = session.decision_at - forecast.cutoff_at
            if age < timedelta(0) or age > config.max_forecast_age:
                raise HistoricalBacktestBundleError(
                    f"{label} forecast for {forecast.instrument_id} is future-dated or stale"
                )
            eligible, reason = forecast.allocation_eligibility(
                config.horizon_sessions,
                minimum_calibration_samples=config.minimum_calibration_samples,
                maximum_ood_score=config.maximum_ood_score,
            )
            if not eligible:
                raise HistoricalBacktestBundleError(
                    f"{label} forecast for {forecast.instrument_id} is not allocation eligible: {reason}"
                )


def _write_atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, sort_keys=True, default=str, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-backtest",
        description="Canonical QUANT-M2 historical simulation using the paper decision stack.",
    )
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--bot-config", type=Path, default=Path("configs/paper_bot.yaml"))
    parser.add_argument("--trial-ledger", type=Path, default=Path("artifacts/historical/trials.sqlite"))
    parser.add_argument("--journal-dir", type=Path, default=Path("artifacts/historical/execution_journals"))
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ledger = None
    try:
        bundle, input_hash = load_historical_backtest_bundle(args.bundle)
        bot_config = load_paper_bot_config(args.bot_config)
        _validate_sessions_for_bot_config(bundle["sessions"], bot_config)
        ledger = SQLiteTrialLedger(args.trial_ledger)
        runner = CanonicalEngineBacktester(
            trial_ledger=ledger,
            broker_config=PaperBrokerConfig(),
            bot_config=bot_config,
            execution_journal_dir=args.journal_dir,
        )
        result = runner.run_grid(
            bundle["sessions"],
            aum_levels=bundle["aum_levels"],
            cost_multipliers=bundle["cost_multipliers"],
            manifest=bundle["manifest"],
            pre_registration=bundle["preregistration"],
        )
        output = {
            "schema_version": 1,
            "operation": "canonical_historical_backtest",
            "execution_mode": "PAPER_SIMULATION",
            "evidence_classification": {
                "simulation_status": "PAPER_SIMULATION_ONLY",
                "input_provenance": "DECLARED_BY_CALLER_NOT_INDEPENDENTLY_AUTHENTICATED",
                "historical_validation": "NOT_ESTABLISHED_BY_THIS_RUNNER",
                "profitability": "NOT_VALIDATED",
                "strategy_promotion": "NOT_AUTHORIZED",
                "real_money_execution": "NOT_PERFORMED",
            },
            "input_bundle_sha256": input_hash,
            "exchange_calendar": bundle["exchange_calendar"],
            "experiment_name": bundle["manifest"].experiment_name,
            "code_version": bundle["manifest"].code_version,
            "session_count": len(bundle["sessions"]),
            "trial_ledger": ledger.statistics(),
            "trial_ledger_fingerprint": ledger.content_fingerprint(),
            "report": asdict(result),
            "limitations": [
                "The CLI runs prepared PIT sessions; it does not acquire or authenticate historical data.",
                "Source grades and provenance references supplied in the bundle require independent review.",
                "Default broker fees are unverified unless a reconciled effective-dated fee schedule is configured in code.",
                "Marked NAV excludes final statutory capital-gains-tax settlement and terminal liquidation costs.",
                "Passing a historical screen does not establish future profitability or promotion eligibility.",
            ],
        }
        _write_atomic(args.output, output)
        print(json.dumps({
            "status": "completed_with_failures" if result.failures else "completed",
            "trials": result.trial_count,
            "successes": len(result.results),
            "failures": len(result.failures),
            "report": str(args.output),
        }, indent=2))
        return 1 if result.failures else 0
    except (HistoricalBacktestBundleError, CanonicalBacktestRejected, PaperBundleError, ValueError, TypeError, OSError) as exc:
        print(f"quant-m2-backtest: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        if ledger is not None:
            ledger.close()


if __name__ == "__main__":
    raise SystemExit(main())
