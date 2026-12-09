"""Tax-aware post-trade P&L computation.

Integrates IndianTaxEngine with the fill processor to compute
realized P&L net of tax for each closed position. Tracks FIFO
tax lots per symbol and produces auditable P&L statements.

This module does NOT modify fills or orders. It observes completed
trades and computes tax consequences as a read-only overlay.
"""

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
from collections import deque
import logging

from quant_next.accounting.tax_engine import (
    IndianTaxEngine, TaxLot, TaxComputation, GainType,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClosedTradePnL:
    symbol: str
    quantity: int
    entry_date: date
    entry_price: Decimal
    exit_date: date
    exit_price: Decimal
    gross_pnl: Decimal
    gain_type: GainType
    tax_computation: TaxComputation
    net_pnl_after_tax: Decimal


@dataclass(frozen=True)
class PortfolioTaxSummary:
    total_gross_pnl: Decimal
    total_stcg_tax: Decimal
    total_ltcg_tax: Decimal
    total_tax: Decimal
    total_net_pnl: Decimal
    n_stcg_trades: int
    n_ltcg_trades: int
    fy_ltcg_utilized_exemption: Decimal


class TaxAwarePnLComputer:
    """Compute realized P&L net of Indian capital gains tax using FIFO."""

    def __init__(self, total_income_excluding_cg: Decimal = Decimal("0")):
        self._tax_engine = IndianTaxEngine(total_income_excluding_cg)
        self._lots: Dict[str, deque] = {}
        self._closed_trades: List[ClosedTradePnL] = []
        self._fy_ltcg_gains: Decimal = Decimal("0")

    def record_buy(self, symbol: str, trade_date: date, quantity: int,
                   price_per_share: Decimal,
                   fmv_on_grandfathering: Optional[Decimal] = None) -> None:
        lot = TaxLot(
            symbol=symbol, acquisition_date=trade_date,
            quantity=quantity, cost_per_share=price_per_share,
            fmv_on_grandfathering_date=fmv_on_grandfathering,
        )
        self._lots.setdefault(symbol, deque()).append(lot)

    def record_sell(self, symbol: str, trade_date: date, quantity: int,
                    price_per_share: Decimal) -> List[ClosedTradePnL]:
        if symbol not in self._lots or not self._lots[symbol]:
            logger.warning("SELL %s %d but no lots available", symbol, quantity)
            return []

        remaining = quantity
        closed: List[ClosedTradePnL] = []
        lots = self._lots[symbol]

        while remaining > 0 and lots:
            lot = lots[0]
            consume_qty = min(remaining, lot.quantity)
            sale_proceeds = price_per_share * consume_qty
            cost_basis = lot.cost_per_share * consume_qty

            gain_type = self._tax_engine.classify_gain(lot.acquisition_date, trade_date)

            if gain_type == GainType.LTCG:
                scaled_lot = TaxLot(
                    symbol=symbol, acquisition_date=lot.acquisition_date,
                    quantity=consume_qty, cost_per_share=lot.cost_per_share,
                    fmv_on_grandfathering_date=lot.fmv_on_grandfathering_date,
                )
                tax_comp = self._tax_engine.compute_ltcg(
                    sale_proceeds, scaled_lot, self._fy_ltcg_gains)
                self._fy_ltcg_gains += max(tax_comp.gross_gain, Decimal("0"))
            else:
                tax_comp = self._tax_engine.compute_stcg(sale_proceeds, cost_basis)

            gross_pnl = sale_proceeds - cost_basis
            net_pnl = gross_pnl - tax_comp.total_tax

            pnl = ClosedTradePnL(
                symbol=symbol, quantity=consume_qty,
                entry_date=lot.acquisition_date, entry_price=lot.cost_per_share,
                exit_date=trade_date, exit_price=price_per_share,
                gross_pnl=gross_pnl, gain_type=gain_type,
                tax_computation=tax_comp, net_pnl_after_tax=net_pnl,
            )
            closed.append(pnl)
            self._closed_trades.append(pnl)

            remaining -= consume_qty
            if consume_qty >= lot.quantity:
                lots.popleft()
            else:
                lots[0] = TaxLot(
                    symbol=lot.symbol, acquisition_date=lot.acquisition_date,
                    quantity=lot.quantity - consume_qty,
                    cost_per_share=lot.cost_per_share,
                    fmv_on_grandfathering_date=lot.fmv_on_grandfathering_date,
                )

        return closed

    def get_portfolio_summary(self) -> PortfolioTaxSummary:
        total_gross = sum(t.gross_pnl for t in self._closed_trades)
        stcg_tax = sum(t.tax_computation.total_tax for t in self._closed_trades
                       if t.gain_type == GainType.STCG)
        ltcg_tax = sum(t.tax_computation.total_tax for t in self._closed_trades
                       if t.gain_type == GainType.LTCG)
        total_tax = stcg_tax + ltcg_tax
        total_net = sum(t.net_pnl_after_tax for t in self._closed_trades)
        n_stcg = sum(1 for t in self._closed_trades if t.gain_type == GainType.STCG)
        n_ltcg = sum(1 for t in self._closed_trades if t.gain_type == GainType.LTCG)

        return PortfolioTaxSummary(
            total_gross_pnl=total_gross, total_stcg_tax=stcg_tax,
            total_ltcg_tax=ltcg_tax, total_tax=total_tax,
            total_net_pnl=total_net, n_stcg_trades=n_stcg,
            n_ltcg_trades=n_ltcg, fy_ltcg_utilized_exemption=self._fy_ltcg_gains,
        )

    def get_closed_trades(self) -> List[ClosedTradePnL]:
        return list(self._closed_trades)

    def reset_fy(self) -> None:
        self._fy_ltcg_gains = Decimal("0")
