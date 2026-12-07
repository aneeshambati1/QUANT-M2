"""Unit tests for tax lot ledger."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_lots import TaxLotLedger, TaxLot, Disposal
from quant_next.core.enums import HoldingPeriod, TaxLotMethod
from quant_next.core.exceptions import TaxLotError, InsufficientFundsError


class TestTaxLotLedger:
    """Test suite for TaxLotLedger."""
    
    def test_acquire_creates_lot(self):
        """Test that acquisition creates a tax lot."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        lot = ledger.acquire(
            security_id=security_id,
            acquisition_date=date(2020, 1, 1),
            price=Decimal('100'),
            quantity=Decimal('100'),
            acquisition_costs=Decimal('10'),
            stt_paid=True
        )
        
        assert lot.security_id == security_id
        assert lot.quantity == Decimal('100')
        assert lot.remaining_quantity == Decimal('100')
        assert lot.acquisition_costs == Decimal('10')
        assert lot.fifo_rank == 1
    
    def test_fifo_ordering(self):
        """Test FIFO ordering of lots."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        # Acquire three lots on different dates
        lot1 = ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('50'))
        lot2 = ledger.acquire(security_id, date(2020, 2, 1), Decimal('110'), Decimal('50'))
        lot3 = ledger.acquire(security_id, date(2020, 3, 1), Decimal('120'), Decimal('50'))
        
        assert lot1.fifo_rank == 1
        assert lot2.fifo_rank == 2
        assert lot3.fifo_rank == 3
        
        # Dispose 75 units - should take all of lot1 and half of lot2
        disposals = ledger.dispose(security_id, date(2020, 6, 1), Decimal('75'), Decimal('150'))
        
        assert len(disposals) == 2
        assert disposals[0].lot_id == lot1.lot_id
        assert disposals[0].quantity == Decimal('50')
        assert disposals[1].lot_id == lot2.lot_id
        assert disposals[1].quantity == Decimal('25')
        
        # Verify remaining quantities
        assert ledger.get_total_position(security_id) == Decimal('75')
    
    def test_holding_period_classification(self):
        """Test holding period classification."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        # Acquire lot
        lot = ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        
        # Dispose before 12 months - short term
        disposals = ledger.dispose(security_id, date(2020, 12, 31), Decimal('50'), Decimal('120'))
        assert disposals[0].holding_period == HoldingPeriod.SHORT_TERM
        
        # Dispose after 12 months - long term
        disposals = ledger.dispose(security_id, date(2021, 1, 2), Decimal('50'), Decimal('130'))
        assert disposals[0].holding_period == HoldingPeriod.LONG_TERM
    
    def test_insufficient_quantity_error(self):
        """Test error when disposing more than available."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('50'))
        
        with pytest.raises(InsufficientFundsError):
            ledger.dispose(security_id, date(2020, 6, 1), Decimal('100'), Decimal('120'))
    
    def test_cost_basis_calculation(self):
        """Test cost basis calculation including acquisition costs."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        lot = ledger.acquire(
            security_id=security_id,
            acquisition_date=date(2020, 1, 1),
            price=Decimal('100'),
            quantity=Decimal('100'),
            acquisition_costs=Decimal('50')  # ₹0.50 per unit
        )
        
        # Cost basis per unit should include acquisition costs
        expected_cost_per_unit = Decimal('100.50')
        assert lot.cost_basis_per_unit == expected_cost_per_unit
        
        # Total cost basis
        assert lot.total_cost_basis == Decimal('10050')
    
    def test_realized_gain_loss_calculation(self):
        """Test realized gain/loss calculation."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        # Acquire at 100 with 10 costs
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'), Decimal('10'))
        
        # Sell at 150 with 15 costs
        disposals = ledger.dispose(security_id, date(2020, 6, 1), Decimal('100'), Decimal('150'), Decimal('15'))
        
        # Gain = (150 * 100) - (100 * 100 + 10) - 15 = 15000 - 10010 - 15 = 4975
        expected_gain = Decimal('4975')
        assert disposals[0].realized_gain_loss == expected_gain
    
    def test_get_realized_gains_losses(self):
        """Test aggregation of realized gains/losses."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        # Create short-term gain
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('50'))
        ledger.dispose(security_id, date(2020, 6, 1), Decimal('50'), Decimal('120'))
        
        # Create long-term loss
        ledger.acquire(security_id, date(2019, 1, 1), Decimal('100'), Decimal('50'))
        ledger.dispose(security_id, date(2020, 6, 1), Decimal('50'), Decimal('80'))
        
        gains_losses = ledger.get_realized_gains_losses()
        
        assert gains_losses['short_term_gain'] > 0
        assert gains_losses['long_term_loss'] > 0
    
    def test_validate_fifo_integrity(self):
        """Test FIFO integrity validation."""
        ledger = TaxLotLedger()
        security_id = uuid4()
        
        # Normal operations should pass validation
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        ledger.dispose(security_id, date(2020, 6, 1), Decimal('50'), Decimal('120'))
        
        errors = ledger.validate_fifo_integrity()
        assert len(errors) == 0
