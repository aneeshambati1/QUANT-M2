"""Tests for TaxLotLedger (existing suite, updated for calendar-month HP)."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_lots import TaxLotLedger, TaxLot, Disposal
from quant_next.core.enums import HoldingPeriod, TaxLotMethod
from quant_next.core.exceptions import TaxLotError, InsufficientFundsError


class TestTaxLotLedger:
    def test_acquire_creates_lot(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        lot = ledger.acquire(security_id, date(2024, 1, 15), Decimal('100'), Decimal('50'))
        assert lot.security_id == security_id
        assert lot.acquisition_date == date(2024, 1, 15)
        assert lot.acquisition_price == Decimal('100')
        assert lot.quantity == Decimal('50')
        assert lot.remaining_quantity == Decimal('50')
        assert lot.fifo_rank == 1

    def test_fifo_ordering(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        lot1 = ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('100'))
        lot2 = ledger.acquire(security_id, date(2024, 2, 1), Decimal('110'), Decimal('50'))
        lot3 = ledger.acquire(security_id, date(2024, 3, 1), Decimal('120'), Decimal('75'))
        lots = ledger.get_lots_for_security(security_id)
        assert len(lots) == 3
        assert lots[0].lot_id == lot1.lot_id
        assert lots[1].lot_id == lot2.lot_id
        assert lots[2].lot_id == lot3.lot_id

    def test_holding_period_classification(self):
        """Calendar-month rule: 12 months exactly = STCG, 12mo+1d holding = LTCG."""
        ledger = TaxLotLedger()
        security_id = uuid4()

        # Acquired 2020-01-01, disposed 2021-01-02
        # Holding = 2020-01-01 through 2021-01-01 = exactly 12 months -> STCG
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        disposals = ledger.dispose(security_id, date(2021, 1, 2), Decimal('50'), Decimal('130'))
        assert len(disposals) == 1
        assert disposals[0].holding_period == HoldingPeriod.SHORT_TERM

        # Acquired 2020-01-01, disposed 2021-01-03
        # Holding = 2020-01-01 through 2021-01-02 = 12mo + 1d -> LTCG
        security_id2 = uuid4()
        ledger.acquire(security_id2, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        disposals2 = ledger.dispose(security_id2, date(2021, 1, 3), Decimal('50'), Decimal('130'))
        assert len(disposals2) == 1
        assert disposals2[0].holding_period == HoldingPeriod.LONG_TERM

    def test_insufficient_quantity_error(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('50'))
        with pytest.raises(InsufficientFundsError):
            ledger.dispose(security_id, date(2024, 6, 1), Decimal('100'), Decimal('120'))

    def test_cost_basis_calculation(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('10'),
                       acquisition_costs=Decimal('50'))
        cost = ledger.get_cost_basis(security_id)
        assert cost == Decimal('1050')
        avg = ledger.get_average_cost(security_id)
        assert avg == Decimal('105.00')

    def test_realized_gain_loss_calculation(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('10'))
        disposals = ledger.dispose(security_id, date(2024, 6, 1), Decimal('5'), Decimal('150'))
        assert len(disposals) == 1
        assert disposals[0].realized_gain_loss == Decimal('250.00')

    def test_get_realized_gains_losses(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('20'))
        ledger.dispose(security_id, date(2024, 6, 1), Decimal('10'), Decimal('150'))
        ledger.dispose(security_id, date(2025, 6, 1), Decimal('10'), Decimal('80'))
        gains = ledger.get_realized_gains_losses(security_id)
        assert gains['short_term_gain'] == Decimal('500.00')
        assert gains['long_term_loss'] == Decimal('200.00')

    def test_validate_fifo_integrity(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('50'))
        ledger.acquire(security_id, date(2024, 2, 1), Decimal('110'), Decimal('30'))
        errors = ledger.validate_fifo_integrity()
        assert len(errors) == 0
