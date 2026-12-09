"""Wires FillProcessor events into TaxAwarePnLComputer.

Observes fill events emitted by the execution layer and automatically
records buys/sells in the tax-aware P&L computer. This is a READ-ONLY
overlay - it never modifies fills, orders, or accounting records.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional
from uuid import UUID
import logging

from quant_next.accounting.tax_aware_pnl import TaxAwarePnLComputer, ClosedTradePnL
from quant_next.accounting.tax_engine import GainType

logger = logging.getLogger(__name__)


class FillTaxWire:
    """Connects fill events to tax-aware P&L computation."""

    def __init__(self, tax_computer: TaxAwarePnLComputer):
        self._computer = tax_computer
        self._fill_count = 0
        self._closed_trades: List[ClosedTradePnL] = []

    def on_buy_fill(self, symbol: str, trade_date: date, quantity: int,
                    price_per_share: Decimal,
                    fmv_on_grandfathering: Optional[Decimal] = None) -> None:
        self._computer.record_buy(symbol, trade_date, quantity, price_per_share,
                                  fmv_on_grandfathering)
        self._fill_count += 1
        logger.debug("TAX WIRE BUY: %s %d @ %s on %s", symbol, quantity, price_per_share, trade_date)

    def on_sell_fill(self, symbol: str, trade_date: date, quantity: int,
                     price_per_share: Decimal) -> List[ClosedTradePnL]:
        closed = self._computer.record_sell(symbol, trade_date, quantity, price_per_share)
        self._fill_count += 1
        self._closed_trades.extend(closed)
        for ct in closed:
            logger.info(
                "TAX WIRE CLOSE: %s %d | %s | gross=%s tax=%s net=%s",
                ct.symbol, ct.quantity, ct.gain_type.value,
                ct.gross_pnl, ct.tax_computation.total_tax, ct.net_pnl_after_tax,
            )
        return closed

    def get_summary(self):
        return self._computer.get_portfolio_summary()

    def get_closed_trades(self) -> List[ClosedTradePnL]:
        return list(self._closed_trades)

    @property
    def fill_count(self) -> int:
        return self._fill_count
