"""Main paper trading engine."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal
from typing import Dict, List, Optional, Callable, Any
from uuid import UUID
from dataclasses import dataclass, field
import json
import logging
import hashlib
import os
import tempfile
from pathlib import Path

from quant_next.paper.portfolio import PaperPortfolio, PortfolioSnapshot
from quant_next.paper.broker import PaperBroker, PaperBrokerConfig
from quant_next.paper.market_restrictions import MarketExecutionRestrictions
from quant_next.evaluation.daily_mtm import DailyMTMCalculator
from quant_next.evaluation.metrics import PerformanceMetrics
from quant_next.execution.events import (
    FillReceivedEvent, OrderCreatedEvent, OrderRejectedEvent,
    OrderSubmittedEvent, OrderSide,
)

logger = logging.getLogger(__name__)


@dataclass
class TradingDayResult:
    """Results from a single trading day."""
    trade_date: date
    orders_submitted: int
    orders_filled: int
    orders_rejected: int
    fills_partial: int
    starting_nav: Decimal
    ending_nav: Decimal
    daily_pnl: Decimal
    daily_return: float
    snapshot: PortfolioSnapshot
    
    def to_dict(self) -> Dict:
        return {
            'trade_date': self.trade_date.isoformat(),
            'orders_submitted': self.orders_submitted,
            'orders_filled': self.orders_filled,
            'orders_rejected': self.orders_rejected,
            'fills_partial': self.fills_partial,
            'starting_nav': str(self.starting_nav),
            'ending_nav': str(self.ending_nav),
            'daily_pnl': str(self.daily_pnl),
            'daily_return': self.daily_return
        }


class PaperTradingEngine:
    """Complete paper trading engine.
    
    Orchestrates portfolio, broker, risk, and evaluation.
    Supports:
    - Continuous paper trading
    - Strategy callbacks for signal generation
    - Daily reconciliation
    - Performance tracking
    - Restart recovery
    
    This is the ONLY trading mode permitted. No live execution.
    """
    
    def __init__(
        self,
        initial_cash: Decimal = Decimal('1000000'),
        broker_config: Optional[PaperBrokerConfig] = None,
        execution_journal_path: Optional[str] = None,
        security_symbol_resolver: Optional[Callable[[UUID], str]] = None,
        opening_account_snapshot=None,
    ):
        self._execution_journal_path = execution_journal_path
        self._security_symbol_resolver = security_symbol_resolver
        self._opening_account_snapshot = opening_account_snapshot
        self.portfolio = PaperPortfolio(
            initial_cash=initial_cash,
            execution_journal_path=execution_journal_path,
            security_symbol_resolver=security_symbol_resolver,
            opening_account_snapshot=opening_account_snapshot,
        )
        self.broker = PaperBroker(config=broker_config)
        self.mtm_calculator = DailyMTMCalculator(
            self.portfolio.tax_lots,
            self.portfolio.cash_ledger,
            self.portfolio.nav_calculator
        )
        
        # State
        self._current_date: Optional[date] = (
            opening_account_snapshot.as_of if opening_account_snapshot is not None else None
        )
        self._security_prices: Dict[UUID, Decimal] = (
            dict(opening_account_snapshot.marks)
            if opening_account_snapshot is not None else {}
        )
        self._security_bids: Dict[UUID, Decimal] = {}
        self._security_asks: Dict[UUID, Decimal] = {}
        self._security_volumes: Dict[UUID, int] = {}
        self._security_volatilities: Dict[UUID, Decimal] = {}
        self._security_exchanges: Dict[UUID, str] = {}
        self._security_tick_sizes: Dict[UUID, Decimal] = {}
        self._security_market_restrictions: Dict[UUID, MarketExecutionRestrictions] = {}
        self._order_submission_dates: Dict[UUID, date] = {}
        self._daily_results: List[TradingDayResult] = []
        self._strategy_callback: Optional[Callable] = None
        self._is_running: bool = False
        
        # Statistics
        self._total_orders = 0
        self._total_fills = 0
        self._total_rejections = 0

        self._restore_runtime_state_from_journal()

        logger.info(
            "PaperTradingEngine initialized with opening NAV=%s",
            self.portfolio.current_nav,
        )
    

    @staticmethod
    def _exchange_session_date(timestamp: datetime) -> date:
        """Map an event timestamp to the NSE/BSE local session date.

        Legacy journal rows used naive datetime.utcnow() values. Treat those
        values as UTC during recovery; new submission events are timezone-aware.
        """
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            timestamp = timestamp.replace(tzinfo=ZoneInfo("UTC"))
        return timestamp.astimezone(ZoneInfo("Asia/Kolkata")).date()

    def _restore_runtime_state_from_journal(self) -> None:
        """Restore accounting via FillProcessor and engine metadata via the journal.

        The latest immutable market-mark snapshot is also restored, including
        sessions with no submitted orders or fills. Opening-account snapshots
        have already been restored into fresh ledgers before EventStore opened.
        """
        events = self.portfolio.event_store.get_all_events()
        created: Dict[UUID, OrderCreatedEvent] = {}
        submitted: Dict[UUID, OrderSubmittedEvent] = {}
        total_fills = 0
        total_rejections = 0
        event_dates: List[date] = []

        for event in events:
            if isinstance(event, OrderCreatedEvent):
                created[event.order_id] = event
            elif isinstance(event, OrderSubmittedEvent):
                submitted[event.order_id] = event
                event_dates.append(self._exchange_session_date(event.timestamp))
            elif isinstance(event, FillReceivedEvent):
                total_fills += 1
                event_dates.append(self._exchange_session_date(event.timestamp))
            elif isinstance(event, OrderRejectedEvent):
                total_rejections += 1
                event_dates.append(self._exchange_session_date(event.timestamp))

        self._total_orders = len(created)
        self._total_fills = total_fills
        self._total_rejections = total_rejections
        for order_id, submitted_event in submitted.items():
            state = self.portfolio.order_manager.get_order(order_id)
            created_event = created.get(order_id)
            if state is None or created_event is None or not state.is_active:
                continue
            self._order_submission_dates[order_id] = self._exchange_session_date(
                submitted_event.timestamp
            )
            self.portfolio._authorized_order_quantities[order_id] = state.original_quantity
            self.portfolio._order_limit_prices[order_id] = created_event.price

        if event_dates:
            candidates = list(event_dates)
            if self._current_date is not None:
                candidates.append(self._current_date)
            self._current_date = max(candidates)

        # Market snapshots are independently immutable/checksummed. They are
        # the authoritative mark source for restart NAV, even when a session
        # intentionally had no orders and therefore no execution events.
        latest_snapshot = self.portfolio.event_store.latest_market_snapshot()
        if latest_snapshot is not None:
            snapshot_date = latest_snapshot["session_date"]
            if self._current_date is None or snapshot_date >= self._current_date:
                self._current_date = snapshot_date
                self._security_prices = dict(latest_snapshot["prices"])
                self.portfolio.update_market_prices(
                    self._security_prices,
                    snapshot_date,
                )

        logger.info(
            "Restored paper runtime from journal: events=%d active_submitted=%d "
            "orders=%d fills=%d rejections=%d last_session=%s",
            len(events),
            len(self._order_submission_dates),
            self._total_orders,
            self._total_fills,
            self._total_rejections,
            self._current_date,
        )

    def set_strategy(self, callback: Callable[['PaperTradingEngine'], None]) -> None:
        """Set strategy callback for signal generation.
        
        The callback receives the engine and can call submit_order().
        It is invoked once per trading day after market open.
        
        Args:
            callback: Function(engine) -> None
        """
        self._strategy_callback = callback
        logger.info("Strategy callback registered")
    
    def update_market_data(self, trade_date: date,
                          prices: Dict[UUID, Decimal],
                          volumes: Optional[Dict[UUID, int]] = None,
                          volatilities: Optional[Dict[UUID, Decimal]] = None,
                          exchanges: Optional[Dict[UUID, str]] = None,
                          tick_sizes: Optional[Dict[UUID, Decimal]] = None,
                          market_snapshot_id: Optional[str] = None,
                          market_provenance_ref: Optional[str] = None,
                          market_restrictions: Optional[Dict[UUID, MarketExecutionRestrictions]] = None,
                          bids: Optional[Dict[UUID, Decimal]] = None,
                          asks: Optional[Dict[UUID, Decimal]] = None) -> None:
        """Validate a complete market-data update before mutating engine state.

        Last prices are NAV marks; optional bid/ask maps are executable reference
        prices. Missing liquidity remains unknown and never receives a default.
        """
        if type(trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if not isinstance(prices, dict):
            raise TypeError("prices must be a mapping")
        price_map = dict(prices)
        for security_id, price in price_map.items():
            if not isinstance(security_id, UUID):
                raise TypeError("price map keys must be instrument UUIDs")
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError("NAV mark prices must be positive finite Decimals")

        volume_map = dict(volumes or {})
        volatility_map = dict(volatilities or {})
        exchange_map_raw = dict(exchanges or {})
        tick_map = dict(tick_sizes or {})
        restriction_map = dict(market_restrictions or {})
        bid_map = dict(bids or {})
        ask_map = dict(asks or {})

        for name, values in (
            ("volume", volume_map), ("volatility", volatility_map),
            ("exchange", exchange_map_raw), ("tick-size", tick_map),
            ("market restriction", restriction_map), ("bid", bid_map), ("ask", ask_map),
        ):
            if set(values) - set(price_map):
                raise ValueError(f"{name} map contains instruments without current NAV marks")
            if any(not isinstance(key, UUID) for key in values):
                raise TypeError(f"{name} map keys must be instrument UUIDs")

        for security_id, volume in volume_map.items():
            if isinstance(volume, bool) or not isinstance(volume, int) or volume < 0:
                raise ValueError(f"volume for {security_id} must be a non-negative integer")
        for security_id, volatility in volatility_map.items():
            if (
                not isinstance(volatility, Decimal)
                or not volatility.is_finite()
                or volatility < 0
            ):
                raise ValueError(f"volatility for {security_id} must be a finite non-negative Decimal")
        normalized_exchanges: Dict[UUID, str] = {}
        for security_id, exchange in exchange_map_raw.items():
            if not isinstance(exchange, str) or not exchange.strip():
                raise ValueError(f"exchange for {security_id} must be non-empty")
            normalized_exchanges[security_id] = exchange.strip().upper()
        for security_id, tick_size in tick_map.items():
            if (
                not isinstance(tick_size, Decimal)
                or not tick_size.is_finite()
                or tick_size <= 0
            ):
                raise ValueError(f"tick size for {security_id} must be a positive finite Decimal")

        if set(bid_map) != set(ask_map):
            raise ValueError("bid and ask maps must contain identical instrument coverage")
        for security_id in bid_map:
            bid, ask = bid_map[security_id], ask_map[security_id]
            if any(
                not isinstance(value, Decimal) or not value.is_finite() or value <= 0
                for value in (bid, ask)
            ):
                raise ValueError("bid and ask quotes must be positive finite Decimals")
            if bid > ask:
                raise ValueError("crossed quote rejected: bid exceeds ask")

        for security_id, restriction in restriction_map.items():
            if not isinstance(restriction, MarketExecutionRestrictions):
                raise ValueError("market restrictions must map instrument UUIDs to typed restriction snapshots")
            if restriction.trade_date != trade_date:
                raise ValueError("market restriction date does not match market data session")

        if (market_snapshot_id is None) != (market_provenance_ref is None):
            raise ValueError("market snapshot ID and provenance reference must be supplied together")
        if market_snapshot_id is not None and (
            not isinstance(market_snapshot_id, str) or not market_snapshot_id.strip()
            or not isinstance(market_provenance_ref, str) or not market_provenance_ref.strip()
        ):
            raise ValueError("market snapshot ID and provenance reference must be non-empty")

        # All input checks have passed. Mutate the engine and portfolio only now.
        self._current_date = trade_date
        self._security_prices = price_map
        self._security_bids = bid_map
        self._security_asks = ask_map
        self._security_volumes = volume_map
        self._security_volatilities = volatility_map
        self._security_exchanges = normalized_exchanges
        self._security_tick_sizes = tick_map
        self._security_market_restrictions = restriction_map
        self.portfolio.update_market_prices(price_map, trade_date)
        if market_snapshot_id is not None:
            self.portfolio.event_store.save_market_snapshot(
                trade_date, market_snapshot_id, market_provenance_ref, price_map
            )
        logger.debug("Market data updated for %s: %s securities", trade_date, len(price_map))

    def submit_order(self, security_id: UUID, side: str,
                    quantity: Decimal, price: Decimal,
                    order_type: str = "limit") -> Optional[UUID]:
        """Submit an order through the full pipeline.
        
        This is the primary interface for strategies.
        
        Args:
            security_id: Security to trade
            side: 'buy' or 'sell'
            quantity: Order quantity
            price: Limit/reference price
            order_type: 'limit' or 'market'
            
        Returns:
            Order ID if submitted, None if pre-rejected
        """
        if security_id not in self._security_prices:
            logger.warning(f"No price for security {security_id}")
            return None
        
        self._total_orders += 1
        
        order_id = self.portfolio.submit_order(
            security_id=security_id,
            side=side,
            quantity=quantity,
            price=price,
            order_type=order_type,
            security_prices=self._security_prices,
            as_of=self._current_date
        )
        
        if order_id is not None and self._current_date is not None:
            self._order_submission_dates[order_id] = self._current_date

        if order_id is None:
            self._total_rejections += 1
        
        return order_id
    
    def process_day(self) -> TradingDayResult:
        """Process a complete trading day.
        
        Steps:
        1. Invoke strategy callback (if set)
        2. Simulate fills for pending orders
        3. Take end-of-day snapshot
        4. Record results
        
        Returns:
            TradingDayResult
        """
        if self._current_date is None:
            raise RuntimeError("Must call update_market_data() before process_day()")
        
        starting_nav = self.portfolio.current_nav
        
        # Step 1: Strategy callback
        orders_before = self._total_orders
        if self._strategy_callback:
            try:
                self._strategy_callback(self)
            except Exception as e:
                logger.error(f"Strategy callback error: {e}")
        
        orders_submitted = self._total_orders - orders_before
        
        # Step 2: Simulate fills
        fills_today = 0
        partial_fills = 0
        rejections_today = 0
        
        active_orders = self.portfolio.order_manager.get_active_orders()
        
        for order in active_orders:
            if order.security_id not in self._security_prices:
                continue
            
            # Orders may only fill from a later supplied trading session.
            # This prevents same-close signal/fill look-ahead.
            submitted_on = self._order_submission_dates.get(order.order_id)
            if submitted_on is None or submitted_on >= self._current_date:
                continue

            # NAV uses last trade; execution uses the side-specific touch when
            # a two-sided quote is supplied. Never simulate both sides from
            # a stale/ambiguous last-traded price when executable quotes exist.
            if order.side is OrderSide.BUY:
                ref_price = self._security_asks.get(order.security_id, self._security_prices[order.security_id])
            else:
                ref_price = self._security_bids.get(order.security_id, self._security_prices[order.security_id])
            volume = self._security_volumes.get(order.security_id)
            vol = self._security_volatilities.get(order.security_id)
            if volume is None or volume <= 0 or vol is None or vol < 0:
                logger.warning(
                    "Skipping paper fill for %s: valid volume and volatility are required",
                    order.order_id
                )
                continue

            # Simulate the next-session fill using the order's stored limit.
            result = self.broker.simulate_fill(
                security_id=order.security_id,
                side=order.side,
                order_type=order.order_type,
                quantity=order.remaining_quantity,
                limit_price=self.portfolio.get_order_limit_price(order.order_id),
                reference_price=ref_price,
                daily_volume=volume,
                volatility=vol,
                trade_date=self._current_date,
                exchange=self._security_exchanges.get(order.security_id),
                tick_size=self._security_tick_sizes.get(order.security_id),
                market_restrictions=self._security_market_restrictions.get(order.security_id),
                reference_price_is_executable_quote=order.security_id in self._security_bids,
            )
            
            if result['filled']:
                success = self.portfolio.record_fill(
                    order_id=order.order_id,
                    fill_quantity=result['fill_quantity'],
                    fill_price=result['fill_price'],
                    fees=result['fees'],
                    execution_metadata={
                        "fee_model": result.get("fee_model", "unknown"),
                        "fee_breakdown": result.get("fee_breakdown"),
                        "tick_size_used": result.get("tick_size_used"),
                        "tick_size_source": result.get("tick_size_source"),
                        "market_restriction_ref": result.get("market_restriction_ref"),
                        "market_restriction_sha256": result.get("market_restriction_sha256"),
                        "market_restriction_public_available_at": result.get("market_restriction_public_available_at"),
                        "market_restriction_system_ingested_at": result.get("market_restriction_system_ingested_at"),
                        "execution_timestamp_basis": "daily_bar_eod_proxy",
                        "pricing_basis": "next_session_side_specific_bid_ask" if order.security_id in self._security_bids else "next_session_supplied_reference_bar",
                        "execution_reference_price": str(result.get("reference_price")),
                        "execution_reference_side": "ASK" if order.side is OrderSide.BUY and order.security_id in self._security_asks else ("BID" if order.side is OrderSide.SELL and order.security_id in self._security_bids else "LAST"),
                    },
                    # The daily-bar simulator is an EOD proxy, not an intraday
                    # exchange fill. Anchor accounting/availability to the
                    # supplied session in the exchange's local timezone.
                    fill_timestamp=datetime.combine(
                        self._current_date,
                        time(15, 30),
                        tzinfo=ZoneInfo("Asia/Kolkata"),
                    ),
                )
                
                if success:
                    fills_today += 1
                    self._total_fills += 1
                    
                    if result.get('is_partial', False):
                        partial_fills += 1
            else:
                rejections_today += 1
        
        # Step 3: End-of-day snapshot
        snapshot = self.portfolio.take_snapshot(
            security_prices=self._security_prices,
            trade_date=self._current_date
        )
        
        # Step 4: MTM calculation
        self.mtm_calculator.calculate_daily_mtm(
            trade_date=self._current_date,
            security_prices=self._security_prices
        )
        
        # Calculate daily return
        daily_return = 0.0
        if starting_nav > 0:
            daily_return = float((snapshot.nav - starting_nav) / starting_nav)
        
        result = TradingDayResult(
            trade_date=self._current_date,
            orders_submitted=orders_submitted,
            orders_filled=fills_today,
            orders_rejected=rejections_today,
            fills_partial=partial_fills,
            starting_nav=starting_nav,
            ending_nav=snapshot.nav,
            daily_pnl=snapshot.daily_pnl,
            daily_return=daily_return,
            snapshot=snapshot
        )
        
        self._daily_results.append(result)
        
        logger.info(
            f"Day {self._current_date}: NAV={snapshot.nav:.2f}, "
            f"P&L={snapshot.daily_pnl:+.2f}, "
            f"Orders={orders_submitted}, Fills={fills_today}"
        )
        
        return result
    
    def run_backtest(self, start_date: date, end_date: date,
                    price_data: Dict[UUID, Dict[date, Decimal]],
                    volume_data: Optional[Dict[UUID, Dict[date, int]]] = None
                    ) -> List[TradingDayResult]:
        """Run a complete backtest over a date range.
        
        Args:
            start_date: Backtest start
            end_date: Backtest end
            price_data: Prices by security and date
            volume_data: Volumes by security and date (optional)
            
        Returns:
            List of daily results
        """
        self._is_running = True
        results = []
        
        # Generate trading dates (skip weekends)
        current = start_date
        while current <= end_date:
            if current.weekday() < 5:  # Mon-Fri
                # Get prices for this date
                day_prices = {}
                day_volumes = {}
                
                for sec_id, prices in price_data.items():
                    if current in prices:
                        day_prices[sec_id] = prices[current]
                
                if volume_data:
                    for sec_id, volumes in volume_data.items():
                        if current in volumes:
                            day_volumes[sec_id] = volumes[current]
                
                if day_prices:
                    self.update_market_data(current, day_prices, day_volumes)
                    result = self.process_day()
                    results.append(result)
            
            current += timedelta(days=1)
        
        self._is_running = False
        
        logger.info(f"Backtest complete: {len(results)} trading days")
        return results
    
    def get_performance_summary(self) -> Dict:
        """Get overall performance summary."""
        if not self._daily_results:
            return {'error': 'No results'}
        
        returns = [r.daily_return for r in self._daily_results]
        
        import numpy as np
        metrics = PerformanceMetrics.compute_all_metrics(np.array(returns))
        
        return {
            'start_date': self._daily_results[0].trade_date.isoformat(),
            'end_date': self._daily_results[-1].trade_date.isoformat(),
            'trading_days': len(self._daily_results),
            'starting_nav': str(self._daily_results[0].starting_nav),
            'ending_nav': str(self._daily_results[-1].ending_nav),
            'total_orders': self._total_orders,
            'total_fills': self._total_fills,
            'total_rejections': self._total_rejections,
            'fill_rate': self._total_fills / self._total_orders if self._total_orders > 0 else 0,
            **metrics
        }
    
    def get_portfolio_state(self) -> Dict:
        """Get current portfolio state for inspection."""
        return {
            'portfolio_summary': self.portfolio.get_summary(),
            'positions': {
                str(k): v for k, v in self.portfolio.get_positions().items()
            },
            'risk_status': {
                'is_halted': self.portfolio.risk_authority.is_halted,
                'halt_reason': self.portfolio.risk_authority.halt_reason,
                'drawdown': str(self.portfolio.current_drawdown)
            },
            'broker_stats': self.broker.get_fill_statistics()
        }
    
    def validate_state(self) -> List[str]:
        """Validate complete system state."""
        errors = []
        
        # Portfolio integrity
        errors.extend(self.portfolio.validate_integrity())
        
        # Check for negative NAV
        if self.portfolio.current_nav < 0:
            errors.append(f"Negative NAV: {self.portfolio.current_nav}")
        
        return errors
    
    def save_state(self, filepath: str) -> None:
        """Write an atomic, checksummed operator status report.

        This is NOT a restorable account snapshot. It deliberately does not
        serialize opening holdings, tax-lot lineage, cash restrictions,
        corporate-action deduplication state, market inputs, or risk authority
        state. Restart recovery is performed from the append-only execution
        journal for journal-backed fills and order metadata. A separately
        verified opening-account snapshot/reconciliation is required when the
        account contains externally seeded positions or cash movements.
        """
        if not isinstance(filepath, str) or not filepath.strip():
            raise ValueError("filepath must be a non-empty string")
        state = {
            "schema_version": 1,
            "artifact_type": "operator_status_report",
            "restorable_account_state": False,
            "saved_at": datetime.utcnow().isoformat(),
            "current_date": self._current_date.isoformat() if self._current_date else None,
            "portfolio_summary": self.portfolio.get_summary(),
            "total_orders": self._total_orders,
            "total_fills": self._total_fills,
            "total_rejections": self._total_rejections,
            "num_snapshots": len(self.portfolio._snapshots),
            "num_daily_results": len(self._daily_results),
            "execution_journal_path_configured": self._execution_journal_path is not None,
            "limitations": [
                "status/reporting artifact only; not a complete account backup",
                "opening holdings and cash seeded outside journal events are not restored",
                "tax-lot and corporate-action provenance require a separately reconciled account snapshot",
                "market prices, quotes, forecasts, return panels and sector/tax inputs are not persisted",
                "risk policy configuration and operator attestations are not persisted",
            ],
        }
        canonical = json.dumps(
            state, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False, default=str,
        )
        envelope = {
            # Retain legacy top-level status fields for existing operator tooling.
            "schema_version": state["schema_version"],
            "artifact_type": state["artifact_type"],
            "restorable_account_state": False,
            "saved_at": state["saved_at"],
            "portfolio_summary": state["portfolio_summary"],
            "payload": state,
            "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        }
        target = Path(filepath).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(
            envelope, sort_keys=True, indent=2, ensure_ascii=False,
            allow_nan=False, default=str,
        ) + "\n"
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=str(target.parent),
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
            try:
                directory_fd = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                logger.debug("Directory fsync unavailable for %s", target.parent)
        except Exception:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    logger.exception("Could not remove temporary status file %s", temp_path)
            raise

        logger.info("Paper status report saved to %s (not a restorable account snapshot)", target)
    
    def reset(self) -> None:
        """Reset an in-memory engine; durable journals are append-only."""
        if self._execution_journal_path is not None:
            raise RuntimeError(
                "A durable execution journal cannot be reset in place; "
                "start a new engine with a new journal path."
            )
        initial_cash = (
            Decimal("0") if self._opening_account_snapshot is not None
            else self.portfolio._initial_nav
        )
        
        self.portfolio = PaperPortfolio(
            initial_cash=initial_cash,
            execution_journal_path=self._execution_journal_path,
            security_symbol_resolver=self._security_symbol_resolver,
            opening_account_snapshot=self._opening_account_snapshot,
        )
        self.mtm_calculator = DailyMTMCalculator(
            self.portfolio.tax_lots,
            self.portfolio.cash_ledger,
            self.portfolio.nav_calculator
        )
        
        self._current_date = (
            self._opening_account_snapshot.as_of
            if self._opening_account_snapshot is not None else None
        )
        self._security_prices = (
            dict(self._opening_account_snapshot.marks)
            if self._opening_account_snapshot is not None else {}
        )
        self._security_bids = {}
        self._security_asks = {}
        self._security_volumes = {}
        self._security_volatilities = {}
        self._security_exchanges = {}
        self._security_tick_sizes = {}
        self._security_market_restrictions = {}
        self._order_submission_dates = {}
        self._daily_results = []
        self._total_orders = 0
        self._total_fills = 0
        self._total_rejections = 0
        
        logger.info("PaperTradingEngine reset")
    def close(self) -> None:
        """Flush the SQLite execution journal before process/artifact shutdown."""
        self.portfolio.event_store.close()
