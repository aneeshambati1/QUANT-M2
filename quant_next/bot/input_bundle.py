"""Strict JSON input contract for one operational paper-trading cycle."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Tuple
from zoneinfo import ZoneInfo
import hashlib
from uuid import UUID

from quant_next.discovery.forecast import (
    CalibrationMetrics,
    DistributionalForecast,
    DurationDistribution,
    ForecastDataGrade,
    HorizonForecast,
    QuantileEstimate,
)
from quant_next.bot.paper_bot import PaperMarketQuote
from quant_next.paper.market_restrictions import MarketExecutionRestrictions
from quant_next.portfolio.scenario_generation import (
    HistoricalReturnObservation,
    PITHistoricalReturnPanel,
)
from quant_next.market_state.axes import AxisEstimate, MarketStateAxes


class PaperBundleError(ValueError):
    """The operator-supplied paper-cycle JSON is invalid."""


@dataclass(frozen=True)
class PaperCycleBundle:
    exchange: str
    as_of: datetime
    quotes: Tuple[PaperMarketQuote, ...]
    forecasts: Tuple[DistributionalForecast, ...]
    return_panel: PITHistoricalReturnPanel
    sector_by_security: Mapping[UUID, str]
    tax_cost_rate_on_sales: Mapping[UUID, Decimal]
    market_state_axes: MarketStateAxes | None = None
    bundle_sha256: str = ""


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise PaperBundleError(f"{label} must be a JSON object")
    return value


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise PaperBundleError(f"{label} must be a JSON array")
    return value


def _required(obj: Mapping[str, Any], key: str, label: str) -> Any:
    if key not in obj:
        raise PaperBundleError(f"{label}.{key} is required")
    return obj[key]


def _decimal(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise PaperBundleError(f"{label} must be a decimal number") from exc
    if not result.is_finite():
        raise PaperBundleError(f"{label} must be finite")
    return result


def _integer(value: Any, label: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PaperBundleError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise PaperBundleError(f"{label} must be at least {minimum}")
    return value


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise PaperBundleError(f"{label} must be a boolean")
    return value


def _string(value: Any, label: str, *, non_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise PaperBundleError(f"{label} must be a string")
    result = value.strip()
    if non_empty and not result:
        raise PaperBundleError(f"{label} must be a non-empty string")
    return result


def _date(value: Any, label: str) -> date:
    if not isinstance(value, str):
        raise PaperBundleError(f"{label} must be an ISO date (YYYY-MM-DD)")
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise PaperBundleError(f"{label} must be an ISO date (YYYY-MM-DD)") from exc


def _datetime(value: Any, label: str) -> datetime:
    if not isinstance(value, str):
        raise PaperBundleError(f"{label} must be an ISO-8601 timestamp")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise PaperBundleError(f"{label} must be an ISO-8601 timestamp") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise PaperBundleError(f"{label} must include a timezone offset")
    return result


def _uuid(value: Any, label: str) -> UUID:
    if not isinstance(value, str):
        raise PaperBundleError(f"{label} must be a UUID string")
    try:
        return UUID(value)
    except (TypeError, ValueError, AttributeError) as exc:
        raise PaperBundleError(f"{label} must be a UUID") from exc


def _optional_decimal(obj: Mapping[str, Any], key: str, label: str):
    if obj.get(key) is None:
        return None
    return _decimal(obj[key], f"{label}.{key}")


def _parse_market_restrictions(raw: Any, label: str) -> MarketExecutionRestrictions | None:
    if raw is None:
        return None
    obj = _mapping(raw, label)
    status = _string(_required(obj, "market_status", label), f"{label}.market_status")
    surveillance_code = obj.get("surveillance_code")
    if surveillance_code is not None:
        surveillance_code = _string(surveillance_code, f"{label}.surveillance_code")
    try:
        return MarketExecutionRestrictions(
            trade_date=_date(_required(obj, "trade_date", label), f"{label}.trade_date"),
            market_status=status,
            buy_allowed=_boolean(_required(obj, "buy_allowed", label), f"{label}.buy_allowed"),
            sell_allowed=_boolean(_required(obj, "sell_allowed", label), f"{label}.sell_allowed"),
            source_ref=_string(_required(obj, "source_ref", label), f"{label}.source_ref"),
            source_sha256=_string(_required(obj, "source_sha256", label), f"{label}.source_sha256"),
            public_available_at=_datetime(
                _required(obj, "public_available_at", label),
                f"{label}.public_available_at",
            ),
            system_ingested_at=_datetime(
                _required(obj, "system_ingested_at", label),
                f"{label}.system_ingested_at",
            ),
            lower_price_band=_optional_decimal(obj, "lower_price_band", label),
            upper_price_band=_optional_decimal(obj, "upper_price_band", label),
            auction_only=_boolean(obj.get("auction_only", False), f"{label}.auction_only"),
            surveillance_code=surveillance_code,
        )
    except (TypeError, ValueError) as exc:
        raise PaperBundleError(f"{label}: {exc}") from exc

def _validate_market_restrictions_cutoff(
    restrictions: MarketExecutionRestrictions,
    decision_cutoff: datetime,
    label: str,
) -> None:
    """Reject restriction evidence that was not knowable at the decision cutoff."""
    if not isinstance(restrictions, MarketExecutionRestrictions):
        raise PaperBundleError(f"{label} must be a MarketExecutionRestrictions value")
    if (
        not isinstance(decision_cutoff, datetime)
        or decision_cutoff.tzinfo is None
        or decision_cutoff.utcoffset() is None
    ):
        raise PaperBundleError("decision cutoff must be timezone-aware")
    if restrictions.trade_date != decision_cutoff.astimezone(ZoneInfo("Asia/Kolkata")).date():
        raise PaperBundleError(
            f"{label}.trade_date must match the decision session"
        )
    if restrictions.public_available_at > decision_cutoff:
        raise PaperBundleError(
            f"{label} was unavailable at the decision cutoff: public_available_at exceeds the decision cutoff"
        )
    if restrictions.system_ingested_at > decision_cutoff:
        raise PaperBundleError(
            f"{label} was unavailable at the decision cutoff: system_ingested_at exceeds the decision cutoff"
        )


def _parse_quote(raw: Any, index: int) -> PaperMarketQuote:
    label = f"quotes[{index}]"
    obj = _mapping(raw, label)
    try:
        return PaperMarketQuote(
            security_id=_uuid(_required(obj, "security_id", label), f"{label}.security_id"),
            symbol=_string(_required(obj, "symbol", label), f"{label}.symbol"),
            exchange=_string(_required(obj, "exchange", label), f"{label}.exchange"),
            timestamp=_datetime(_required(obj, "timestamp", label), f"{label}.timestamp"),
            last_price=_decimal(_required(obj, "last_price", label), f"{label}.last_price"),
            bid=_decimal(_required(obj, "bid", label), f"{label}.bid"),
            ask=_decimal(_required(obj, "ask", label), f"{label}.ask"),
            volume=_integer(_required(obj, "volume", label), f"{label}.volume", minimum=1),
            volatility=_decimal(_required(obj, "volatility", label), f"{label}.volatility"),
            tick_size=_decimal(_required(obj, "tick_size", label), f"{label}.tick_size"),
            average_daily_volume=_optional_decimal(obj, "average_daily_volume", label),
            bid_size=_optional_decimal(obj, "bid_size", label),
            ask_size=_optional_decimal(obj, "ask_size", label),
            market_restrictions=_parse_market_restrictions(
                obj.get("market_restrictions"), f"{label}.market_restrictions"
            ),
        )
    except (TypeError, ValueError) as exc:
        raise PaperBundleError(f"{label}: {exc}") from exc


def _parse_calibration(raw: Any, label: str):
    if raw is None:
        return None
    obj = _mapping(raw, label)
    return CalibrationMetrics(
        sample_count=_integer(_required(obj, "sample_count", label), f"{label}.sample_count", minimum=0),
        calibrated=_boolean(_required(obj, "calibrated", label), f"{label}.calibrated"),
        method=_string(_required(obj, "method", label), f"{label}.method"),
        training_cutoff=_date(_required(obj, "training_cutoff", label), f"{label}.training_cutoff"),
        evaluation_start=_date(_required(obj, "evaluation_start", label), f"{label}.evaluation_start"),
        evaluation_end=_date(_required(obj, "evaluation_end", label), f"{label}.evaluation_end"),
        brier_score=_optional_decimal(obj, "brier_score", label),
        conformal_interval_coverage=_optional_decimal(
            obj, "conformal_interval_coverage", label
        ),
        nominal_interval_coverage=_optional_decimal(
            obj, "nominal_interval_coverage", label
        ),
        mean_absolute_calibration_error=_optional_decimal(
            obj, "mean_absolute_calibration_error", label
        ),
        horizon_sessions=_integer(
            _required(obj, "horizon_sessions", label),
            f"{label}.horizon_sessions",
            minimum=1,
        ),
        model_version=_string(
            _required(obj, "model_version", label),
            f"{label}.model_version",
        ),
    )


def _parse_horizon(raw: Any, index: int, forecast_label: str) -> HorizonForecast:
    label = f"{forecast_label}.horizons[{index}]"
    obj = _mapping(raw, label)
    duration_raw = _mapping(_required(obj, "duration", label), f"{label}.duration")
    duration = DurationDistribution(
        expected_sessions=_decimal(
            _required(duration_raw, "expected_sessions", f"{label}.duration"),
            f"{label}.duration.expected_sessions",
        ),
        q10_sessions=_decimal(
            _required(duration_raw, "q10_sessions", f"{label}.duration"),
            f"{label}.duration.q10_sessions",
        ),
        q50_sessions=_decimal(
            _required(duration_raw, "q50_sessions", f"{label}.duration"),
            f"{label}.duration.q50_sessions",
        ),
        q90_sessions=_decimal(
            _required(duration_raw, "q90_sessions", f"{label}.duration"),
            f"{label}.duration.q90_sessions",
        ),
        probability_thesis_invalidated_before_horizon=_optional_decimal(
            duration_raw, "probability_thesis_invalidated_before_horizon",
            f"{label}.duration",
        ),
    )
    quantiles = tuple(
        QuantileEstimate(
            level=_decimal(_required(_mapping(point, f"{label}.quantiles[{i}]"), "level", f"{label}.quantiles[{i}]"), f"{label}.quantiles[{i}].level"),
            value=_decimal(_required(_mapping(point, f"{label}.quantiles[{i}]"), "value", f"{label}.quantiles[{i}]"), f"{label}.quantiles[{i}].value"),
        )
        for i, point in enumerate(_list(_required(obj, "quantiles", label), f"{label}.quantiles"))
    )
    return HorizonForecast(
        horizon_sessions=_integer(_required(obj, "horizon_sessions", label), f"{label}.horizon_sessions", minimum=1),
        expected_return=_decimal(_required(obj, "expected_return", label), f"{label}.expected_return"),
        median_return=_decimal(_required(obj, "median_return", label), f"{label}.median_return"),
        quantiles=quantiles,
        expected_shortfall_05=_decimal(
            _required(obj, "expected_shortfall_05", label), f"{label}.expected_shortfall_05"
        ),
        probability_positive=_decimal(
            _required(obj, "probability_positive", label), f"{label}.probability_positive"
        ),
        duration=duration,
        calibration=_parse_calibration(obj.get("calibration"), f"{label}.calibration"),
        probability_right_tail=_optional_decimal(obj, "probability_right_tail", label),
        right_tail_threshold=_optional_decimal(obj, "right_tail_threshold", label),
    )


def _parse_forecast(raw: Any, index: int) -> DistributionalForecast:
    label = f"forecasts[{index}]"
    obj = _mapping(raw, label)
    try:
        grade = ForecastDataGrade(_string(_required(obj, "data_grade", label), f"{label}.data_grade"))
    except ValueError as exc:
        raise PaperBundleError(
            f"{label}.data_grade must be one of {[item.value for item in ForecastDataGrade]}"
        ) from exc
    horizons = tuple(
        _parse_horizon(item, i, label)
        for i, item in enumerate(_list(_required(obj, "horizons", label), f"{label}.horizons"))
    )
    forecast_values = dict(
        instrument_id=_uuid(_required(obj, "instrument_id", label), f"{label}.instrument_id"),
        cutoff_at=_datetime(_required(obj, "cutoff_at", label), f"{label}.cutoff_at"),
        model_version=_string(_required(obj, "model_version", label), f"{label}.model_version"),
        feature_version=_string(_required(obj, "feature_version", label), f"{label}.feature_version"),
        snapshot_id=_uuid(_required(obj, "snapshot_id", label), f"{label}.snapshot_id"),
        data_grade=grade,
        out_of_distribution_score=_decimal(
            _required(obj, "out_of_distribution_score", label),
            f"{label}.out_of_distribution_score",
        ),
        estimated_round_trip_cost=_decimal(
            _required(obj, "estimated_round_trip_cost", label),
            f"{label}.estimated_round_trip_cost",
        ),
        horizons=horizons,
        invalidation_triggers=tuple(
            _string(item, f"{label}.invalidation_triggers[{i}]")
            for i, item in enumerate(_list(obj.get("invalidation_triggers", []), f"{label}.invalidation_triggers"))
        ),
    )
    if obj.get("forecast_id") is not None:
        forecast_values["forecast_id"] = _uuid(obj["forecast_id"], f"{label}.forecast_id")
    return DistributionalForecast(**forecast_values)


def _parse_panel(raw: Any) -> PITHistoricalReturnPanel:
    label = "return_panel"
    obj = _mapping(raw, label)
    instrument_ids = tuple(
        _uuid(item, f"{label}.instrument_ids[{i}]")
        for i, item in enumerate(_list(_required(obj, "instrument_ids", label), f"{label}.instrument_ids"))
    )
    observations = []
    for index, raw_row in enumerate(_list(_required(obj, "observations", label), f"{label}.observations")):
        row_label = f"{label}.observations[{index}]"
        row = _mapping(raw_row, row_label)
        raw_returns = _mapping(
            _required(row, "instrument_returns", row_label),
            f"{row_label}.instrument_returns",
        )
        parsed_returns = {
            _uuid(key, f"{row_label}.instrument_returns key"):
                _decimal(value, f"{row_label}.instrument_returns[{key}]")
            for key, value in raw_returns.items()
        }
        observations.append(HistoricalReturnObservation(
            session_date=_date(_required(row, "session_date", row_label), f"{row_label}.session_date"),
            cash_return=_decimal(_required(row, "cash_return", row_label), f"{row_label}.cash_return"),
            instrument_returns=parsed_returns,
            available_at=(
                _datetime(row["available_at"], f"{row_label}.available_at")
                if row.get("available_at") is not None else None
            ),
        ))
    return PITHistoricalReturnPanel(
        snapshot_id=_uuid(_required(obj, "snapshot_id", label), f"{label}.snapshot_id"),
        cutoff_at=_datetime(_required(obj, "cutoff_at", label), f"{label}.cutoff_at"),
        provenance_ref=_string(_required(obj, "provenance_ref", label), f"{label}.provenance_ref"),
        instrument_ids=instrument_ids,
        observations=tuple(observations),
    )


def _parse_axis_estimate(raw: Any, label: str) -> AxisEstimate:
    obj = _mapping(raw, label)
    value = None if obj.get("value") is None else _decimal(obj["value"], f"{label}.value")
    flags = tuple(
        _string(item, f"{label}.quality_flags[{index}]")
        for index, item in enumerate(
            _list(obj.get("quality_flags", []), f"{label}.quality_flags")
        )
    )
    components_raw = _mapping(obj.get("components", {}), f"{label}.components")
    components = tuple(
        (
            _string(name, f"{label}.components key"),
            _decimal(component, f"{label}.components[{name}]"),
        )
        for name, component in sorted(components_raw.items())
    )
    try:
        return AxisEstimate(
            value=value,
            uncertainty=_decimal(
                _required(obj, "uncertainty", label), f"{label}.uncertainty"
            ),
            sample_count=_integer(
                _required(obj, "sample_count", label),
                f"{label}.sample_count",
                minimum=0,
            ),
            quality_flags=flags,
            components=components,
        )
    except (TypeError, ValueError) as exc:
        raise PaperBundleError(f"{label}: {exc}") from exc


def _parse_market_state_axes(raw: Any) -> MarketStateAxes | None:
    if raw is None:
        return None
    label = "market_state_axes"
    obj = _mapping(raw, label)
    snapshot_id = obj.get("input_snapshot_id")
    if snapshot_id is not None:
        snapshot_id = _string(snapshot_id, f"{label}.input_snapshot_id")
    try:
        return MarketStateAxes(
            as_of=_date(_required(obj, "as_of", label), f"{label}.as_of"),
            knowledge_cutoff=_datetime(
                _required(obj, "knowledge_cutoff", label),
                f"{label}.knowledge_cutoff",
            ),
            version=_string(_required(obj, "version", label), f"{label}.version"),
            trend_breadth=_parse_axis_estimate(
                _required(obj, "trend_breadth", label), f"{label}.trend_breadth"
            ),
            vol_stress=_parse_axis_estimate(
                _required(obj, "vol_stress", label), f"{label}.vol_stress"
            ),
            dispersion_corr=_parse_axis_estimate(
                _required(obj, "dispersion_corr", label), f"{label}.dispersion_corr"
            ),
            liquidity_surveillance=_parse_axis_estimate(
                _required(obj, "liquidity_surveillance", label),
                f"{label}.liquidity_surveillance",
            ),
            input_snapshot_id=snapshot_id,
        )
    except (TypeError, ValueError) as exc:
        raise PaperBundleError(f"{label}: {exc}") from exc


def load_paper_cycle_bundle(path: str | Path) -> PaperCycleBundle:
    """Read and validate a JSON bundle prepared by the licensed data/model layer."""
    bundle_path = Path(path)
    try:
        raw = json.loads(bundle_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PaperBundleError(f"cannot read bundle {bundle_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PaperBundleError(
            f"bundle is not valid JSON (line {exc.lineno}, column {exc.colno})"
        ) from exc
    return parse_paper_cycle_bundle(raw)


def parse_paper_cycle_bundle(raw: Any) -> PaperCycleBundle:
    """Validate a decoded v1 paper-cycle bundle document."""
    obj = _mapping(raw, "bundle")
    if _integer(_required(obj, "schema_version", "bundle"), "bundle.schema_version", minimum=1) != 1:
        raise PaperBundleError("unsupported bundle schema_version; expected 1")
    exchange = _string(_required(obj, "exchange", "bundle"), "bundle.exchange").upper()
    if exchange not in {"NSE", "BSE"}:
        raise PaperBundleError("exchange must be NSE or BSE")
    as_of = _datetime(_required(obj, "as_of", "bundle"), "bundle.as_of")
    quotes = tuple(
        _parse_quote(item, i)
        for i, item in enumerate(_list(_required(obj, "quotes", "bundle"), "bundle.quotes"))
    )
    for index, quote in enumerate(quotes):
        if quote.market_restrictions is not None:
            _validate_market_restrictions_cutoff(
                quote.market_restrictions,
                as_of,
                f"quotes[{index}].market_restrictions",
            )
    forecasts = tuple(
        _parse_forecast(item, i)
        for i, item in enumerate(_list(_required(obj, "forecasts", "bundle"), "bundle.forecasts"))
    )
    panel = _parse_panel(_required(obj, "return_panel", "bundle"))
    market_state_axes = _parse_market_state_axes(obj.get("market_state_axes"))
    if market_state_axes is not None:
        if market_state_axes.as_of != as_of.date():
            raise PaperBundleError("market_state_axes.as_of must match bundle.as_of date")
        if market_state_axes.knowledge_cutoff > panel.cutoff_at:
            raise PaperBundleError("market_state_axes.knowledge_cutoff cannot exceed return_panel.cutoff_at")
        if (
            market_state_axes.input_snapshot_id is not None
            and market_state_axes.input_snapshot_id != str(panel.snapshot_id)
        ):
            raise PaperBundleError("market_state_axes.input_snapshot_id must match return_panel.snapshot_id")
    sectors_raw = _mapping(obj.get("sectors", {}), "bundle.sectors")
    tax_raw = _mapping(obj.get("tax_cost_rate_on_sales", {}), "bundle.tax_cost_rate_on_sales")
    sectors = {
        _uuid(key, "bundle.sectors key"): _string(value, f"bundle.sectors[{key}]")
        for key, value in sectors_raw.items()
    }
    taxes = {
        _uuid(key, "bundle.tax_cost_rate_on_sales key"):
            _decimal(value, f"bundle.tax_cost_rate_on_sales[{key}]")
        for key, value in tax_raw.items()
    }
    quote_ids = {quote.security_id for quote in quotes}
    forecast_ids = {forecast.instrument_id for forecast in forecasts}
    if quote_ids != forecast_ids:
        raise PaperBundleError("quote and forecast instrument coverage must match exactly")
    if set(sectors) != quote_ids:
        raise PaperBundleError("a non-empty sector classification is required for every quoted instrument")
    if not set(taxes).issubset(quote_ids):
        raise PaperBundleError("tax-on-sale estimates contain an instrument outside the quote universe")
    for index, quote in enumerate(quotes):
        if quote.exchange != exchange:
            raise PaperBundleError(
                f"quotes[{index}] exchange {quote.exchange} does not match bundle exchange {exchange}"
            )
    canonical_bundle = json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    bundle_sha256 = hashlib.sha256(canonical_bundle.encode("utf-8")).hexdigest()
    return PaperCycleBundle(
        exchange=exchange,
        as_of=as_of,
        quotes=quotes,
        forecasts=forecasts,
        return_panel=panel,
        sector_by_security=sectors,
        tax_cost_rate_on_sales=taxes,
        market_state_axes=market_state_axes,
        bundle_sha256=bundle_sha256,
    )
