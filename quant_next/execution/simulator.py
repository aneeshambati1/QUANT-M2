"""Execution simulator with realistic market constraints."""

from dataclasses import dataclass
from datetime import datetime, date
from decimal import Decimal
from typing import Optional, Dict, List, Tuple
from uuid import UUID
import logging
import random

from quant_next.execution.events import OrderSide, OrderState, OrderStatus, OrderType
from quant_next.execution.order_manager import OrderManager
from quant_next.execution.event_store import EventStore
from quant_next.core.exceptions import ExecutionError

logger = logging.getLogger(__name__)


@dataclass
class SimulatorConfig:
    """Execution simulator configuration."""
    default_spread_bps: Decimal = Decimal('10')
    slippage_bps: Decimal = Decimal('5')
    market_impact_coefficient: Decimal = Decimal('0.1')
    max_participation_rate: Decimal = Decimal('0.02')
    circuit_breaker_threshold: Decimal = Decimal('0.10')
    partial_fill_probability: Decimal = Decimal('0.1')
    rejection_probability: Decimal = Decimal('0.01')


class ExecutionSimulator:
    """Simulate order execution with realistic constraints.
    
    Models: bid-ask spread, market impact, slippage, partial fills,
    circuit breakers, liquidity constraints.
    
    Does NOT assume every order fills at displayed price.
    """
    
    def __init__(self, order_manager: OrderManager,
                config: Optional[SimulatorConfig] = None):
        self.order_manager = order_manager
        self.config = config or SimulatorConfig()
        self._circuit_locked: Dict[UUID, bool] = {}
        self._daily_volumes: Dict[Tuple[UUID, date], int] = {}
    
    def set_daily_volume(self, security_id: UUID, trade_date: date,
                        volume: int) -> None:
        """Set daily volume for liquidity modeling."""
        self._daily_volumes[(security_id, trade_date)] = volume
    
    def set_circuit_lock(self, security_id: UUID, locked: bool) -> None:
        """Set circuit lock status for a security."""
        self._circuit_locked[security_id] = locked
    
    def simulate_order(self, order_id: UUID, 
                      current_price: Decimal,
                      available_volume: Optional[int] = None) -> Dict[str, object]:
        """Simulate execution of an order."""
        order = self.order_manager.get_order(order_id)
        if order is None:
            raise ExecutionError(f"Order {order_id} not found")
        
        if order.is_terminal:
            return {'status': 'terminal', 'message': 'Order already completed'}
        
        if self._circuit_locked.get(order.security_id, False):
            if order.side == OrderSide.BUY:
                return {'status': 'blocked', 'reason': 'upper_circuit_lock'}
            else:
                return {'status': 'blocked', 'reason': 'lower_circuit_lock'}
        
        if order.order_type == OrderType.MARKET:
            return self._simulate_market_order(order, current_price, available_volume)
        elif order.order_type == OrderType.LIMIT:
            return self._simulate_limit_order(order, current_price, available_volume)
        else:
            return {'status': 'unsupported', 'order_type': order.order_type.value}
    
    def _simulate_market_order(self, order: OrderState,
                              current_price: Decimal,
                              available_volume: Optional[int]) -> Dict[str, object]:
        """Simulate market order execution."""
        base_slippage = current_price * self.config.slippage_bps / Decimal('10000')
        
        impact = Decimal('0')
        if available_volume and available_volume > 0:
            participation = order.remaining_quantity / Decimal(str(available_volume))
            if participation > self.config.max_participation_rate:
                impact = current_price * self.config.market_impact_coefficient * participation
        
        if order.side == OrderSide.BUY:
            exec_price = current_price + base_slippage + impact
        else:
            exec_price = current_price - base_slippage - impact
        
        if random.random() < float(self.config.rejection_probability):
            self.order_manager.reject_order(order.order_id, "Simulated rejection")
            return {'status': 'rejected', 'reason': 'random_rejection'}
        
        fill_quantity = order.remaining_quantity
        if random.random() < float(self.config.partial_fill_probability):
            fill_quantity = order.remaining_quantity * Decimal('0.7')
        
        if available_volume:
            max_fill = Decimal(str(available_volume)) * self.config.max_participation_rate
            fill_quantity = min(fill_quantity, max_fill)
        
        fees = fill_quantity * exec_price * Decimal('0.001')
        self.order_manager.record_fill(
            order_id=order.order_id,
            fill_quantity=fill_quantity,
            fill_price=exec_price,
            fees=fees
        )
        
        return {
            'status': 'filled' if fill_quantity == order.remaining_quantity else 'partial',
            'fill_quantity': fill_quantity,
            'fill_price': exec_price,
            'slippage': abs(exec_price - current_price),
            'impact': impact
        }
    
    def _simulate_limit_order(self, order: OrderState,
                             current_price: Decimal,
                             available_volume: Optional[int]) -> Dict[str, object]:
        """Simulate limit order execution."""
        is_marketable = False
        if order.side == OrderSide.BUY and order.price >= current_price:
            is_marketable = True
        elif order.side == OrderSide.SELL and order.price <= current_price:
            is_marketable = True
        
        if not is_marketable:
            return {'status': 'resting', 'reason': 'limit_not_marketable'}
        
        exec_price = order.price
        
        fill_quantity = order.remaining_quantity
        if random.random() < float(self.config.partial_fill_probability):
            fill_quantity = order.remaining_quantity * Decimal('0.8')
        
        if available_volume:
            max_fill = Decimal(str(available_volume)) * self.config.max_participation_rate
            fill_quantity = min(fill_quantity, max_fill)
        
        fees = fill_quantity * exec_price * Decimal('0.001')
        self.order_manager.record_fill(
            order_id=order.order_id,
            fill_quantity=fill_quantity,
            fill_price=exec_price,
            fees=fees
        )
        
        return {
            'status': 'filled' if fill_quantity == order.remaining_quantity else 'partial',
            'fill_quantity': fill_quantity,
            'fill_price': exec_price
        }
    
    def simulate_end_of_day(self, trade_date: date) -> List[Dict]:
        """Simulate end-of-day processing."""
        results = []
        
        for order in self.order_manager.get_active_orders():
            if order.status in {OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED}:
                if order.remaining_quantity > 0:
                    self.order_manager.cancel_order(
                        order.order_id, 
                        reason="End of day expiry"
                    )
                    results.append({
                        'order_id': order.order_id,
                        'action': 'expired',
                        'remaining': order.remaining_quantity
                    })
        
        return results
