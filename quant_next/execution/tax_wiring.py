"""Standalone compatibility adapter for fill-shaped tax P&L inputs.

This helper directly records supplied buys/sells in TaxAwarePnLComputer and
keeps process-local reference deduplication. It is not registered as an
EventStore handler and is not durable across restarts.

The canonical execution integration lives in FillProcessor: it projects
already-booked Disposal records into realized P&L without booking a second
acquisition or disposal.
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
    """Compatibility adapter; not the durable EventStore fill integration."""

    def __init__(self, tax_computer: TaxAwarePnLComputer):
        self._computer = tax_computer
        self._fill_count = 0
        self._closed_trades: List[ClosedTradePnL] = []
        self._fill_refs: Dict[str, tuple] = {}

    def on_buy_fill(self, symbol: str, trade_date: date, quantity: int,
                    price_per_share: Decimal,
                    fmv_on_grandfathering: Optional[Decimal] = None,
                    reference_id: Optional[str] = None) -> None:
        """Apply an observed buy fill exactly once when its source ID is supplied."""
        payload = (
            "BUY", symbol, trade_date, quantity, price_per_share,
            fmv_on_grandfathering,
        )
        if reference_id is not None:
            if not reference_id.strip():
                raise ValueError("reference_id must be non-empty when supplied")
            previous = self._fill_refs.get(reference_id)
            if previous is not None:
                if previous[0] != payload:
                    raise ValueError(
                        f"fill reference {reference_id!r} was reused with a different payload"
                    )
                return

        self._computer.record_buy(
            symbol, trade_date, quantity, price_per_share,
            fmv_on_grandfathering, reference_id=reference_id,
        )
        if reference_id is not None:
            self._fill_refs[reference_id] = (payload, [])
        self._fill_count += 1
        logger.debug(
            "TAX WIRE BUY: %s %d @ %s on %s ref=%s",
            symbol, quantity, price_per_share, trade_date, reference_id,
        )

    def on_sell_fill(self, symbol: str, trade_date: date, quantity: int,
                     price_per_share: Decimal,
                     reference_id: Optional[str] = None) -> List[ClosedTradePnL]:
        """Apply an observed sell exactly once; unmatched fills fail closed."""
        payload = ("SELL", symbol, trade_date, quantity, price_per_share)
        if reference_id is not None:
            if not reference_id.strip():
                raise ValueError("reference_id must be non-empty when supplied")
            previous = self._fill_refs.get(reference_id)
            if previous is not None:
                if previous[0] != payload:
                    raise ValueError(
                        f"fill reference {reference_id!r} was reused with a different payload"
                    )
                return list(previous[1])

        closed = self._computer.record_sell(
            symbol, trade_date, quantity, price_per_share,
            reference_id=reference_id,
        )
        if not closed:
            raise RuntimeError(
                f"observed SELL fill {reference_id or '<unreferenced>'} could not be "
                "matched to open tax lots; reconcile the fill and ledger before continuing"
            )
        if reference_id is not None:
            self._fill_refs[reference_id] = (payload, list(closed))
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
