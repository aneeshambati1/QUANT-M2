"""Unit tests for tax calculator."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_calculator import TaxCalculator
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.loss_pools import LossPoolManager
from quant_next.core.enums import HoldingPeriod


class TestTaxCalculator:
    """Test suite for TaxCalculator."""
    
    def test_stcg_tax_calculation(self):
        """Test short-term capital gains tax calculation."""
        ledger = TaxLotLedger()
        loss_pools = LossPoolManager()
        calculator = TaxCalculator(ledger, loss_pools)
        
        security_id = uuid4()
        
        # Create short-term gain
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        ledger.dispose(security_id, date(2020, 6, 1), Decimal('100'), Decimal('150'))
        
        # Calculate tax
        result = calculator.calculate_tax_for_period(
            start_date=date(2020, 1, 1),
            end_date=date(2020, 12, 31),
            assessment_year=2021
        )
        
        # Gain = (150 - 100) * 100 = 5000
        # Tax = 5000 * 20% = 1000
        # Cess = 1000 * 4% = 40
        # Total = 1040
        assert result.stcg_taxable == Decimal('5000')
        assert result.stcg_tax == Decimal('1000')
        assert result.cess == Decimal('40')
        assert result.total_tax == Decimal('1040')
    
    def test_ltcg_with_threshold(self):
        """Test long-term capital gains with threshold exemption."""
        ledger = TaxLotLedger()
        loss_pools = LossPoolManager()
        calculator = TaxCalculator(ledger, loss_pools)
        
        security_id = uuid4()
        
        # Create long-term gain below threshold
        ledger.acquire(security_id, date(2019, 1, 1), Decimal('100'), Decimal('1000'))
        ledger.dispose(security_id, date(2020, 6, 1), Decimal('1000'), Decimal('200'))
        
        result = calculator.calculate_tax_for_period(
            start_date=date(2020, 1, 1),
            end_date=date(2020, 12, 31),
            assessment_year=2021
        )
        
        # Gain = (200 - 100) * 1000 = 100000
        # Below threshold of 125000, so no tax
        assert result.ltcg_before_setoff == Decimal('100000')
        assert result.ltcg_taxable == Decimal('0')
        assert result.ltcg_tax == Decimal('0')
    
    def test_ltcg_above_threshold(self):
        """Test long-term capital gains above threshold."""
        ledger = TaxLotLedger()
        loss_pools = LossPoolManager()
        calculator = TaxCalculator(ledger, loss_pools)
        
        security_id = uuid4()
        
        # Create long-term gain above threshold
        ledger.acquire(security_id, date(2019, 1, 1), Decimal('100'), Decimal('2000'))
        ledger.dispose(security_id, date(2020, 6, 1), Decimal('2000'), Decimal('200'))
        
        result = calculator.calculate_tax_for_period(
            start_date=date(2020, 1, 1),
            end_date=date(2020, 12, 31),
            assessment_year=2021
        )
        
        # Gain = (200 - 100) * 2000 = 200000
        # Taxable = 200000 - 125000 = 75000
        # Tax = 75000 * 12.5% = 9375
        assert result.ltcg_before_setoff == Decimal('200000')
        assert result.ltcg_after_threshold == Decimal('75000')
        assert result.ltcg_tax == Decimal('9375')
    
    def test_loss_setoff(self):
        """Test loss setoff against gains."""
        ledger = TaxLotLedger()
        loss_pools = LossPoolManager()
        calculator = TaxCalculator(ledger, loss_pools)
        
        security_id = uuid4()
        
        # Create STCG
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        ledger.dispose(security_id, date(2020, 6, 1), Decimal('100'), Decimal('150'))
        
        # Create STCL
        ledger.acquire(security_id, date(2020, 2, 1), Decimal('100'), Decimal('100'))
        ledger.dispose(security_id, date(2020, 7, 1), Decimal('100'), Decimal('80'))
        
        result = calculator.calculate_tax_for_period(
            start_date=date(2020, 1, 1),
            end_date=date(2020, 12, 31),
            assessment_year=2021
        )
        
        # STCG = 5000, STCL = 2000
        # Net STCG = 3000
        # Tax = 3000 * 20% = 600
        assert result.stcg_before_setoff == Decimal('5000')
        assert result.stcl_utilized == Decimal('2000')
        assert result.stcg_taxable == Decimal('3000')
        assert result.stcg_tax == Decimal('600')
    
    def test_scenario_tax_calculation(self):
        """Test scenario-based tax calculation."""
        ledger = TaxLotLedger()
        loss_pools = LossPoolManager()
        calculator = TaxCalculator(ledger, loss_pools)
        
        # Create mock disposals for scenario
        from quant_next.accounting.tax_lots import Disposal
        
        disposals = [
            Disposal(
                disposal_id=uuid4(),
                lot_id=uuid4(),
                disposal_date=date(2020, 6, 1),
                quantity=Decimal('100'),
                proceeds_per_unit=Decimal('150'),
                disposal_costs=Decimal('0'),
                realized_gain_loss=Decimal('5000'),
                holding_period=HoldingPeriod.SHORT_TERM
            )
        ]
        
        result = calculator.calculate_scenario_tax(
            scenario_disposals=disposals,
            assessment_year=2021
        )
        
        assert result.stcg_taxable == Decimal('5000')
        assert result.stcg_tax == Decimal('1000')
    
    def test_estimate_tax_impact(self):
        """Test tax impact estimation for potential disposal."""
        ledger = TaxLotLedger()
        loss_pools = LossPoolManager()
        calculator = TaxCalculator(ledger, loss_pools)
        
        security_id = uuid4()
        
        # Create position
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        
        # Estimate tax impact
        estimate = calculator.estimate_tax_impact_of_disposal(
            security_id=security_id,
            quantity=Decimal('50'),
            proceeds_per_unit=Decimal('150'),
            disposal_date=date(2020, 6, 1),
            assessment_year=2021
        )
        
        assert 'estimated_stcg' in estimate
        assert 'estimated_total_tax' in estimate
        assert estimate['estimated_stcg'] == Decimal('2500')  # (150-100)*50
