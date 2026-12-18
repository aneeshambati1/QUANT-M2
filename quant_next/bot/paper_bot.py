"""Operational paper-trading bot: target portfolio -> risk-authorised orders.

This module connects the PIT forecast/scenario stack to the paper broker.
It never creates forecasts or invents missing data. Every cycle requires
calibrated forecasts, a complete aligned PIT return panel, fresh two-sided
quotes, and tax-on-sale estimates for every incumbent holding.

The bot is deliberately paper-only. There is no live broker adapter in this
package and no code path here can route an order to a real exchange.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal, ROUND_FLOOR
from typing import Mapping, Optional, Tuple
from uuid import UUID

from quant_next.discovery.forecast import DistributionalForecast
from quant_next.paper.trading_engine import PaperTradingEngine, TradingDayResult
from quant_next.paper.market_restrictions import MarketExecutionRestrictions
from quant_next.portfolio.scenario_generation import (
    MovingBlockBootstrapScenarioGenerator,
    PITHistoricalReturnPanel,
    ScenarioGenerationRejected,
)
from quant_next.portfolio.forecast_conditioning import (
    ScenarioConditioningRejected,
    condition_joint_scenarios,
)
from quant_next.market_state.axes import MarketStateAxes
from quant_next.market_state.policy import (
    MarketStatePolicyAdjustment,
    compute_market_state_policy_adjustment,
)
from quant_next.portfolio.scenario_optimizer import (
    PortfolioCandidate,
    ScenarioOptimizationRejected,
    ScenarioOptimizationResult,
    ScenarioPortfolioOptimizer,
)
from quant_next.risk.limits import LimitSeverity, LimitType
from quant_next.core.exceptions import OrderError

_ZERO = Decimal("0")
_ONE = Decimal("1")


class PaperBotCycleRejected(RuntimeError):
    """A paper cycle was stopped before any new order was submitted."""


@dataclass(frozen=True)
class PaperMarketQuote:
    """Fresh, two-sided quote plus liquidity inputs for one PIT instrument."""

    security_id: UUID
    symbol: str
    exchange: str
    timestamp: datetime
    last_price: Decimal
    bid: Decimal
    ask: Decimal
    volume: int
    volatility: Decimal
    tick_size: Decimal
    market_restrictions: Optional[MarketExecutionRestrictions] = None
    average_daily_volume: Optional[Decimal] = None
    bid_size: Optional[Decimal] = None
    ask_size: Optional[Decimal] = None

    def __post_init__(self) -> None:
        if not isinstance(self.security_id, UUID):
            raise TypeError("security_id must be a UUID from the PIT security master")
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise ValueError("symbol is required")
        if not isinstance(self.exchange, str) or not self.exchange.strip():
            raise ValueError("exchange is required")
        if (
            not isinstance(self.timestamp, datetime)
            or self.timestamp.tzinfo is None
            or self.timestamp.utcoffset() is None
        ):
            raise ValueError("quote timestamp must be a timezone-aware datetime")
        for name, value in (
            ("last_price", self.last_price),
            ("bid", self.bid),
            ("ask", self.ask),
            ("tick_size", self.tick_size),
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a positive finite Decimal")
        if self.bid > self.ask:
            raise ValueError("quote is crossed: bid exceeds ask")
        for name, value in (
            ("last_price", self.last_price),
            ("bid", self.bid),
            ("ask", self.ask),
        ):
            if (value / self.tick_size) % _ONE != 0:
                raise ValueError(f"{name} is not aligned to the instrument tick size")
        if isinstance(self.volume, bool) or not isinstance(self.volume, int) or self.volume <= 0:
            raise ValueError("volume must be a positive integer")
        if (
            not isinstance(self.volatility, Decimal)
            or not self.volatility.is_finite()
            or self.volatility < 0
        ):
            raise ValueError("volatility must be a finite non-negative Decimal")
        if self.market_restrictions is not None and not isinstance(
            self.market_restrictions, MarketExecutionRestrictions
        ):
            raise TypeError("market_restrictions must be MarketExecutionRestrictions or None")
        if self.average_daily_volume is not None and (
            not isinstance(self.average_daily_volume, Decimal)
            or not self.average_daily_volume.is_finite()
            or self.average_daily_volume <= 0
        ):
            raise ValueError("average_daily_volume must be a positive finite Decimal or None")
        for name, value in (("bid_size", self.bid_size), ("ask_size", self.ask_size)):
            if value is not None and (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or value <= 0
            ):
                raise ValueError(f"{name} must be a positive finite Decimal or None")
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "exchange", self.exchange.strip().upper())


@dataclass(frozen=True)
class PaperBotConfig:
    """Risk and operating limits for the paper bot."""

    horizon_sessions: int = 63
    scenario_count: int = 256
    block_length: int = 5
    minimum_history_sessions: int = 252
    scenario_seed: int = 0
    max_quote_age: timedelta = timedelta(seconds=90)
    max_forecast_age: timedelta = timedelta(days=1)
    max_panel_age: timedelta = timedelta(days=7)
    risk_aversion: Decimal = Decimal("1")
    cvar_level: Decimal = Decimal("0.05")
    minimum_calibration_samples: int = 100
    maximum_ood_score: Decimal = Decimal("0.20")
    minimum_order_value: Decimal = Decimal("1000")
    max_participation_rate: Decimal = Decimal("0.01")
    require_market_restrictions: bool = False
    require_optimizer_capacity: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.require_market_restrictions, bool):
            raise TypeError("require_market_restrictions must be a boolean")
        if not isinstance(self.require_optimizer_capacity, bool):
            raise TypeError("require_optimizer_capacity must be a boolean")
        for name, value in (
            ("horizon_sessions", self.horizon_sessions),
            ("scenario_count", self.scenario_count),
            ("block_length", self.block_length),
            ("minimum_history_sessions", self.minimum_history_sessions),
            ("scenario_seed", self.scenario_seed),
            ("minimum_calibration_samples", self.minimum_calibration_samples),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
        if self.horizon_sessions < 1:
            raise ValueError("horizon_sessions must be positive")
        if self.scenario_count < 1 or self.block_length < 1:
            raise ValueError("scenario_count and block_length must be positive")
        if self.minimum_history_sessions < self.block_length:
            raise ValueError("minimum history must be at least the block length")
        if self.scenario_seed < 0:
            raise ValueError("scenario_seed must be non-negative")
        if self.minimum_calibration_samples < 1:
            raise ValueError("minimum_calibration_samples must be positive")
        for name, value in (
            ("max_quote_age", self.max_quote_age),
            ("max_forecast_age", self.max_forecast_age),
            ("max_panel_age", self.max_panel_age),
        ):
            if not isinstance(value, timedelta) or value <= timedelta(0):
                raise ValueError(f"{name} must be a positive timedelta")
        for name, value in (
            ("risk_aversion", self.risk_aversion),
            ("cvar_level", self.cvar_level),
            ("maximum_ood_score", self.maximum_ood_score),
            ("minimum_order_value", self.minimum_order_value),
            ("max_participation_rate", self.max_participation_rate),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if self.risk_aversion < 0:
            raise ValueError("risk_aversion cannot be negative")
        if not Decimal("0") < self.cvar_level <= _ONE:
            raise ValueError("cvar_level must be in (0, 1]")
        if not Decimal("0") <= self.maximum_ood_score <= _ONE:
            raise ValueError("maximum_ood_score must be in [0, 1]")
        if self.minimum_order_value < 0:
            raise ValueError("minimum_order_value cannot be negative")
        if not Decimal("0") < self.max_participation_rate <= _ONE:
            raise ValueError("max_participation_rate must be in (0, 1]")


@dataclass(frozen=True)
class PaperOrderDecision:
    security_id: UUID
    symbol: str
    action: str
    quantity: Decimal
    limit_price: Decimal
    status: str
    order_id: Optional[UUID] = None
    reason: str = ""


@dataclass(frozen=True)
class PaperBotCycleResult:
    trade_date: date
    nav: Decimal
    cash_weight: Decimal
    scenario_set_id: UUID
    optimization: ScenarioOptimizationResult
    settlement: TradingDayResult
    orders: Tuple[PaperOrderDecision, ...]
    market_state_adjustment: Optional[MarketStatePolicyAdjustment] = None
    market_state_version: Optional[str] = None
    market_state_snapshot_id: Optional[str] = None
    market_state_knowledge_cutoff: Optional[datetime] = None
    strategy_entry_filter_applied: bool = False
    strategy_entry_eligible_count: Optional[int] = None
    cancelled_pending_buy_order_ids: Tuple[UUID, ...] = ()

    @property
    def submitted_order_count(self) -> int:
        return sum(1 for item in self.orders if item.order_id is not None)


class PaperTradingBot:
    """Run one validated PIT decision cycle and submit paper orders.

    The caller supplies quotes, calibrated per-security forecasts, and the
    common PIT return panel. The engine settles previous-session orders before
    optimizing a new target book. Every submitted order is independently
    authorized by RiskAuthority and fills only through the paper broker.
    """

    def __init__(
        self,
        engine: PaperTradingEngine,
        config: Optional[PaperBotConfig] = None,
    ) -> None:
        self.engine = engine
        self.config = config or PaperBotConfig()
        self.engine.broker.config.max_participation_rate = self.config.max_participation_rate
        self.engine.broker.config.require_participation_limit = True
        self.engine.broker.config.require_market_restrictions = self.config.require_market_restrictions
        if getattr(engine, "_strategy_callback", None) is not None:
            raise ValueError(
                "PaperTradingBot requires exclusive ownership of the paper engine; "
                "remove the separate strategy callback"
            )
        self._generator = MovingBlockBootstrapScenarioGenerator(
            scenario_count=self.config.scenario_count,
            block_length=self.config.block_length,
            minimum_history_sessions=self.config.minimum_history_sessions,
            seed=self.config.scenario_seed,
        )
        self._last_cycle_date: Optional[date] = getattr(engine, "_current_date", None)

    def _build_optimizer_from_risk_limits(
        self,
        market_state_axes: Optional[MarketStateAxes] = None,
    ) -> ScenarioPortfolioOptimizer:
        """Derive hard limits from RiskAuthority and optional PIT state adjustment.

        Market state changes only optimizer conservatism; it never relaxes
        independent hard exposure boundaries. A 1% buffer keeps discrete
        whole-share targets inside strict risk checks.
        """
        active_hard = [
            limit
            for limit in self.engine.portfolio.risk_authority.get_active_limits()
            if limit.severity is LimitSeverity.HARD
        ]
        position_caps = [
            limit.threshold * Decimal("0.99")
            for limit in active_hard
            if limit.limit_type is LimitType.POSITION_SIZE
            and limit.scope in {"security", "portfolio"}
        ]
        sector_caps = [
            limit.threshold * Decimal("0.99")
            for limit in active_hard
            if limit.limit_type is LimitType.SECTOR_CONCENTRATION
        ]
        reserve_floors = [
            limit.threshold
            for limit in active_hard
            if limit.limit_type is LimitType.CASH_RESERVE
        ]
        reserve_floors.extend(
            _ONE - limit.threshold * Decimal("0.99")
            for limit in active_hard
            if limit.limit_type is LimitType.GROSS_EXPOSURE
        )

        if not position_caps or not sector_caps or not reserve_floors:
            raise PaperBotCycleRejected(
                "active RiskAuthority policy must define position, sector, "
                "gross-exposure and/or cash-reserve hard limits"
            )
        max_position = min(position_caps)
        max_sector = min(sector_caps)
        min_cash = max(reserve_floors)
        risk_aversion = self.config.risk_aversion
        if market_state_axes is not None:
            adjustment = compute_market_state_policy_adjustment(market_state_axes)
            min_cash += adjustment.cash_reserve_addon
            risk_aversion *= adjustment.risk_aversion_multiplier
        if max_position <= 0 or max_sector <= 0 or min_cash >= _ONE:
            raise PaperBotCycleRejected(
                "active hard risk limits and market-state policy leave no feasible paper-trading allocation"
            )

        return ScenarioPortfolioOptimizer(
            min_cash_reserve=min_cash,
            max_sector_weight=max_sector,
            max_position_weight=max_position,
            max_positions=None,
            risk_aversion=risk_aversion,
            cvar_level=self.config.cvar_level,
            minimum_calibration_samples=self.config.minimum_calibration_samples,
            maximum_ood_score=self.config.maximum_ood_score,
            execution_cost_model=self.engine.broker.cost_model,
            require_capacity_inputs=self.config.require_optimizer_capacity,
        )

    def run_cycle(
        self,
        *,
        as_of: datetime,
        quotes: Tuple[PaperMarketQuote, ...],
        forecasts: Tuple[DistributionalForecast, ...],
        return_panel: PITHistoricalReturnPanel,
        sector_by_security: Optional[Mapping[UUID, str]] = None,
        tax_cost_rate_on_sales: Optional[Mapping[UUID, Decimal]] = None,
        market_snapshot_id: Optional[str] = None,
        market_provenance_ref: Optional[str] = None,
        market_state_axes: Optional[MarketStateAxes] = None,
        entry_eligible_security_ids: Optional[Tuple[UUID, ...]] = None,
    ) -> PaperBotCycleResult:
        """Mark the portfolio, settle prior orders, optimize, and submit orders.

        Tax cost rates are fractions of the market value sold. They are required
        for every incumbent because tax lots can make selling materially
        different from buying. New candidates default to zero incremental
        tax-on-sale cost until they become holdings.
        """
        if (
            not isinstance(as_of, datetime)
            or as_of.tzinfo is None
            or as_of.utcoffset() is None
        ):
            raise PaperBotCycleRejected("as_of must be a timezone-aware datetime")
        if not isinstance(return_panel, PITHistoricalReturnPanel):
            raise TypeError("return_panel must be a PITHistoricalReturnPanel")
        if not isinstance(quotes, (tuple, list)) or not quotes:
            raise PaperBotCycleRejected("quotes must be a non-empty sequence")
        if not isinstance(forecasts, (tuple, list)) or not forecasts:
            raise PaperBotCycleRejected("forecasts must be a non-empty sequence")
        if sector_by_security is not None:
            if not isinstance(sector_by_security, Mapping):
                raise TypeError("sector_by_security must be a mapping")
            if any(
                not isinstance(key, UUID) or not isinstance(value, str) or not value.strip()
                for key, value in sector_by_security.items()
            ):
                raise ValueError("sector_by_security must map UUIDs to non-empty strings")
        if tax_cost_rate_on_sales is not None:
            if not isinstance(tax_cost_rate_on_sales, Mapping):
                raise TypeError("tax_cost_rate_on_sales must be a mapping")
            if any(
                not isinstance(key, UUID)
                or not isinstance(value, Decimal)
                or not value.is_finite()
                or not Decimal("0") <= value <= _ONE
                for key, value in tax_cost_rate_on_sales.items()
            ):
                raise ValueError("tax_cost_rate_on_sales must map UUIDs to finite rates in [0, 1]")
        # Apply the decision-session PIT sector map before settling any
        # prior-session order. RiskAuthority uses the same map for both new
        # orders and pre-fill revalidation; unknown labels share one fallback
        # bucket rather than bypassing sector concentration checks.
        self.engine.portfolio.set_sector_classifications(
            dict(sector_by_security or {})
        )
        trade_date = as_of.astimezone(ZoneInfo("Asia/Kolkata")).date()
        if market_state_axes is not None:
            if not isinstance(market_state_axes, MarketStateAxes):
                raise TypeError("market_state_axes must be MarketStateAxes or None")
            if market_state_axes.as_of != trade_date:
                raise PaperBotCycleRejected(
                    "market-state axes date must match the paper decision session"
                )
            if market_state_axes.knowledge_cutoff > return_panel.cutoff_at:
                raise PaperBotCycleRejected(
                    "market-state axes knowledge cutoff is newer than the PIT return panel"
                )
            if (
                market_state_axes.input_snapshot_id is not None
                and market_state_axes.input_snapshot_id != str(return_panel.snapshot_id)
            ):
                raise PaperBotCycleRejected(
                    "market-state axes snapshot does not match the PIT return panel"
                )
        if self._last_cycle_date is not None and trade_date <= self._last_cycle_date:
            raise PaperBotCycleRejected(
                f"duplicate or out-of-order paper cycle: {trade_date}"
            )
        panel_age = as_of - return_panel.cutoff_at
        if panel_age < timedelta(0) or panel_age > self.config.max_panel_age:
            raise PaperBotCycleRejected("PIT return panel is from the future or is stale")

        quote_by_id = self._validate_quotes(as_of, quotes)
        forecast_by_id = self._validate_forecasts(as_of, forecasts)
        panel_ids = set(return_panel.instrument_ids)
        if panel_ids != set(forecast_by_id):
            raise PaperBotCycleRejected(
                "PIT return panel and forecast coverage must match exactly"
            )
        if set(quote_by_id) != panel_ids:
            raise PaperBotCycleRejected(
                "fresh quote coverage must match the forecast/scenario universe exactly"
            )
        entry_filter_enabled = entry_eligible_security_ids is not None
        if entry_filter_enabled:
            if not isinstance(entry_eligible_security_ids, tuple):
                raise TypeError("entry_eligible_security_ids must be a tuple of UUID values or None")
            if any(not isinstance(item, UUID) for item in entry_eligible_security_ids):
                raise TypeError("entry_eligible_security_ids must contain only UUID values")
            if len(set(entry_eligible_security_ids)) != len(entry_eligible_security_ids):
                raise PaperBotCycleRejected("entry_eligible_security_ids contains duplicate instruments")
            unknown_eligible = set(entry_eligible_security_ids) - panel_ids
            if unknown_eligible:
                raise PaperBotCycleRejected(
                    "strategy entry-eligible instruments must be within the complete PIT quote/forecast universe"
                )
            eligible_entry_ids = set(entry_eligible_security_ids)
        else:
            eligible_entry_ids = panel_ids
        if self.config.require_optimizer_capacity and any(
            quote.average_daily_volume is None for quote in quote_by_id.values()
        ):
            raise PaperBotCycleRejected(
                "optimizer capacity mode requires source-backed ADV for every security"
            )
        if sector_by_security is None or set(sector_by_security) != panel_ids:
            raise PaperBotCycleRejected(
                "sector classifications must cover the complete quote/forecast universe exactly"
            )
        if tax_cost_rate_on_sales is not None and not set(tax_cost_rate_on_sales).issubset(panel_ids):
            raise PaperBotCycleRejected(
                "tax-on-sale estimates contain securities outside the active PIT universe"
            )
        if any(item.cutoff_at > return_panel.cutoff_at for item in forecasts):
            raise PaperBotCycleRejected(
                "a forecast is newer than the PIT return panel used for scenarios"
            )

        # Validate calibration and scenario history before mutating the engine.
        for forecast in forecasts:
            try:
                eligible, reason = forecast.allocation_eligibility(
                    self.config.horizon_sessions,
                    minimum_calibration_samples=self.config.minimum_calibration_samples,
                    maximum_ood_score=self.config.maximum_ood_score,
                )
            except KeyError as exc:
                raise PaperBotCycleRejected(
                    f"forecast lacks the configured {self.config.horizon_sessions}-session horizon"
                ) from exc
            if not eligible:
                raise PaperBotCycleRejected(
                    f"forecast for {forecast.instrument_id} is not allocation eligible: {reason}"
                )
        try:
            historical_scenarios = self._generator.generate(
                return_panel, horizon_sessions=self.config.horizon_sessions
            )
            scenarios = condition_joint_scenarios(
                historical_scenarios,
                forecast_by_id,
                minimum_calibration_samples=self.config.minimum_calibration_samples,
                maximum_ood_score=self.config.maximum_ood_score,
            )
        except ScenarioGenerationRejected as exc:
            raise PaperBotCycleRejected(f"scenario generation rejected: {exc}") from exc
        except ScenarioConditioningRejected as exc:
            raise PaperBotCycleRejected(f"forecast scenario conditioning rejected: {exc}") from exc

        current_positions = self.engine.portfolio.get_positions()
        active_orders = self.engine.portfolio.order_manager.get_active_orders()
        cancelled_buy_orders = tuple(
            order for order in active_orders
            if entry_filter_enabled
            and order.side.value == "buy"
            and order.security_id not in eligible_entry_ids
        )
        pending_buy_ids = {
            order.security_id for order in active_orders
            if order.side.value == "buy"
            and order.security_id not in {item.security_id for item in cancelled_buy_orders}
        }
        expected_incumbent_ids = set(current_positions) | pending_buy_ids
        missing_holding_quotes = expected_incumbent_ids - set(quote_by_id)
        missing_holding_forecasts = expected_incumbent_ids - set(forecast_by_id)
        if missing_holding_quotes or missing_holding_forecasts:
            raise PaperBotCycleRejected(
                "every incumbent and pending-buy security requires a fresh quote and calibrated forecast"
            )
        sale_tax = dict(tax_cost_rate_on_sales or {})
        for security_id in expected_incumbent_ids:
            rate = sale_tax.get(security_id)
            if (
                not isinstance(rate, Decimal)
                or not rate.is_finite()
                or not Decimal("0") <= rate <= _ONE
            ):
                raise PaperBotCycleRejected(
                    f"a valid tax-on-sale estimate is required for incumbent/pending buy {security_id}"
                )
        for security_id, position in current_positions.items():
            quantity = position.get("quantity", _ZERO)
            if not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity < 0:
                raise PaperBotCycleRejected(
                    f"invalid current equity quantity for incumbent {security_id}"
                )
            if quantity != quantity.to_integral_value():
                raise PaperBotCycleRejected(
                    f"fractional equity quantity found for incumbent {security_id}"
                )

        # Settle prior-session fills before sizing the new target portfolio.
        prices = {sid: quote.last_price for sid, quote in quote_by_id.items()}
        volumes = {sid: quote.volume for sid, quote in quote_by_id.items()}
        volatilities = {sid: quote.volatility for sid, quote in quote_by_id.items()}
        exchanges = {sid: quote.exchange for sid, quote in quote_by_id.items()}
        # Validate independent hard-risk policy before settling the session.
        # A missing or infeasible policy must not consume the one permitted
        # processing pass for this exchange date.
        optimizer = self._build_optimizer_from_risk_limits(market_state_axes)

        cancelled_order_ids = []
        for order in cancelled_buy_orders:
            try:
                self.engine.portfolio.order_manager.cancel_order(
                    order.order_id,
                    reason=(
                        "Cancelled before settlement: today's PIT regime route "
                        "does not select this instrument for new entries."
                    ),
                )
            except OrderError as exc:
                raise PaperBotCycleRejected(
                    f"unable to cancel a pending buy outside today's strategy route: {order.order_id}"
                ) from exc
            cancelled_order_ids.append(order.order_id)

        tick_sizes = {sid: quote.tick_size for sid, quote in quote_by_id.items()}
        bids = {sid: quote.bid for sid, quote in quote_by_id.items()}
        asks = {sid: quote.ask for sid, quote in quote_by_id.items()}
        market_restrictions = {
            sid: quote.market_restrictions
            for sid, quote in quote_by_id.items()
            if quote.market_restrictions is not None
        }
        self.engine.update_market_data(
            trade_date, prices, volumes, volatilities, exchanges, tick_sizes,
            market_snapshot_id=market_snapshot_id,
            market_provenance_ref=market_provenance_ref,
            market_restrictions=market_restrictions,
            bids=bids,
            asks=asks,
        )
        settlement = self.engine.process_day()
        self._last_cycle_date = trade_date

        nav = self.engine.portfolio.current_nav
        if not nav.is_finite() or nav <= 0:
            raise PaperBotCycleRejected("portfolio NAV is unavailable or non-positive")
        current_positions = self.engine.portfolio.get_positions()
        candidates = []
        sector_map = sector_by_security
        for security_id in sorted(forecast_by_id, key=lambda item: item.hex):
            position = current_positions.get(security_id, {})
            is_incumbent = security_id in current_positions
            if (
                entry_filter_enabled
                and security_id not in eligible_entry_ids
                and not is_incumbent
            ):
                continue
            quote = quote_by_id[security_id]
            quantity = position.get("quantity", _ZERO)
            current_weight = quantity * quote.last_price / nav
            sector = sector_map.get(security_id, "UNKNOWN")
            # An incumbent outside the selected discovery family remains in
            # the risk optimizer so it may be held or reduced, but this
            # session's selected family cannot add to that position.
            incumbent_max_weight = (
                current_weight
                if entry_filter_enabled and is_incumbent
                and security_id not in eligible_entry_ids
                else Decimal("1")
            )
            if incumbent_max_weight <= 0:
                continue
            if not isinstance(sector, str) or not sector.strip():
                raise PaperBotCycleRejected(
                    f"invalid sector classification for {quote.symbol}"
                )
            candidates.append(
                PortfolioCandidate(
                    forecast=forecast_by_id[security_id],
                    sector=sector.strip().upper(),
                    current_weight=current_weight,
                    max_weight=incumbent_max_weight,
                    tax_cost_rate_on_sales=sale_tax.get(security_id, _ZERO),
                    reference_price=quote.last_price,
                    average_daily_volume=quote.average_daily_volume,
                    volatility=quote.volatility,
                    observed_spread_bps=(
                        (quote.ask - quote.bid)
                        / ((quote.ask + quote.bid) / Decimal("2"))
                        * Decimal("10000")
                    ),
                )
            )

        try:
            optimization = optimizer.optimize(tuple(candidates), scenarios, portfolio_value=nav)
        except (ScenarioOptimizationRejected, ValueError) as exc:
            raise PaperBotCycleRejected(f"portfolio decision rejected: {exc}") from exc

        active_security_ids = {
            order.security_id
            for order in self.engine.portfolio.order_manager.get_active_orders()
        }
        decisions = []
        for allocation in optimization.allocations:
            security_id = allocation.instrument_id
            quote = quote_by_id[security_id]
            current_quantity = current_positions.get(security_id, {}).get(
                "quantity", _ZERO
            )
            target_value = nav * allocation.target_weight
            target_quantity = (target_value / quote.last_price).to_integral_value(
                rounding=ROUND_FLOOR
            )
            delta = target_quantity - current_quantity
            if delta == 0:
                continue
            side = "buy" if delta > 0 else "sell"
            limit_price = quote.ask if delta > 0 else quote.bid
            if security_id in active_security_ids:
                decisions.append(PaperOrderDecision(
                    security_id=security_id, symbol=quote.symbol,
                    action=side.upper(), quantity=abs(delta),
                    limit_price=limit_price, status="PENDING_ORDER_EXISTS",
                    reason="An earlier order for this security is still active; no duplicate submitted.",
                ))
                continue
            if abs(delta) * quote.last_price < self.config.minimum_order_value:
                decisions.append(PaperOrderDecision(
                    security_id=security_id, symbol=quote.symbol,
                    action=side.upper(), quantity=abs(delta),
                    limit_price=limit_price, status="BELOW_MINIMUM_ORDER_VALUE",
                    reason="Target change is below the configured minimum trade value.",
                ))
                continue

            order_id = self.engine.submit_order(
                security_id=security_id,
                side=side,
                quantity=abs(delta),
                price=limit_price,
                order_type="limit",
            )
            if order_id is None:
                decisions.append(PaperOrderDecision(
                    security_id=security_id, symbol=quote.symbol,
                    action=side.upper(), quantity=abs(delta),
                    limit_price=limit_price, status="RISK_REJECTED",
                    reason="Independent RiskAuthority declined the order.",
                ))
                continue

            order_state = self.engine.portfolio.order_manager.get_order(order_id)
            approved_quantity = order_state.original_quantity if order_state is not None else abs(delta)
            decisions.append(PaperOrderDecision(
                security_id=security_id, symbol=quote.symbol,
                action=side.upper(), quantity=approved_quantity,
                limit_price=limit_price, status=(
                    "SUBMITTED" if approved_quantity == abs(delta)
                    else "SUBMITTED_RISK_CLIPPED"
                ),
                order_id=order_id,
                reason=allocation.reason,
            ))

        return PaperBotCycleResult(
            trade_date=trade_date,
            nav=nav,
            cash_weight=optimization.cash_weight,
            scenario_set_id=optimization.scenario_set_id,
            optimization=optimization,
            settlement=settlement,
            orders=tuple(decisions),
            market_state_adjustment=(
                compute_market_state_policy_adjustment(market_state_axes)
                if market_state_axes is not None else None
            ),
            market_state_version=(
                market_state_axes.version if market_state_axes is not None else None
            ),
            market_state_snapshot_id=(
                market_state_axes.input_snapshot_id
                if market_state_axes is not None else None
            ),
            market_state_knowledge_cutoff=(
                market_state_axes.knowledge_cutoff
                if market_state_axes is not None else None
            ),
            strategy_entry_filter_applied=entry_filter_enabled,
            strategy_entry_eligible_count=(
                len(eligible_entry_ids) if entry_filter_enabled else None
            ),
            cancelled_pending_buy_order_ids=tuple(cancelled_order_ids),
        )

    def _validate_quotes(
        self, as_of: datetime, quotes: Tuple[PaperMarketQuote, ...]
    ) -> dict[UUID, PaperMarketQuote]:
        if not quotes:
            raise PaperBotCycleRejected("no market quotes supplied")
        result: dict[UUID, PaperMarketQuote] = {}
        for quote in quotes:
            if not isinstance(quote, PaperMarketQuote):
                raise TypeError("quotes must contain PaperMarketQuote values")
            if quote.security_id in result:
                raise PaperBotCycleRejected(
                    f"duplicate quote for instrument {quote.security_id}"
                )
            if self.config.require_market_restrictions and quote.market_restrictions is None:
                raise PaperBotCycleRejected(
                    f"source-attributed market restrictions are required for {quote.symbol}"
                )
            if quote.market_restrictions is not None:
                restriction = quote.market_restrictions
                if restriction.trade_date != as_of.astimezone(ZoneInfo("Asia/Kolkata")).date():
                    raise PaperBotCycleRejected(
                        f"market restriction date does not match the quote session for {quote.symbol}"
                    )
                if (
                    restriction.public_available_at > as_of
                    or restriction.system_ingested_at > as_of
                ):
                    raise PaperBotCycleRejected(
                        f"market restriction evidence for {quote.symbol} was not knowable at the decision cutoff"
                    )
            age = as_of - quote.timestamp
            if age < timedelta(0) or age > self.config.max_quote_age:
                raise PaperBotCycleRejected(
                    f"quote for {quote.symbol} is future-dated or stale"
                )
            result[quote.security_id] = quote
        return result

    def _validate_forecasts(
        self, as_of: datetime, forecasts: Tuple[DistributionalForecast, ...]
    ) -> dict[UUID, DistributionalForecast]:
        if not forecasts:
            raise PaperBotCycleRejected("no calibrated forecasts supplied")
        result: dict[UUID, DistributionalForecast] = {}
        for forecast in forecasts:
            if not isinstance(forecast, DistributionalForecast):
                raise TypeError("forecasts must contain DistributionalForecast values")
            if forecast.instrument_id in result:
                raise PaperBotCycleRejected(
                    f"duplicate forecast for instrument {forecast.instrument_id}"
                )
            age = as_of - forecast.cutoff_at
            if age < timedelta(0) or age > self.config.max_forecast_age:
                raise PaperBotCycleRejected(
                    f"forecast for {forecast.instrument_id} is future-dated or stale"
                )
            result[forecast.instrument_id] = forecast
        return result
