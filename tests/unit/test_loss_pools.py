"""Unit tests for loss pool manager."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.loss_pools import LossPoolManager, LossPoolEntry
from quant_next.accounting.tax_lots import Disposal
from quant_next.core.enums import HoldingPeriod


class TestLossPoolManager:
    """Test suite for LossPoolManager."""
    
    def _create_loss_disposal(self, gain_loss: Decimal, 
                             holding_period: HoldingPeriod) -> Disposal:
        """Helper to create a loss disposal."""
        return Disposal(
            disposal_id=uuid4(),
            lot_id=uuid4(),
            disposal_date=date(2020, 6, 1),
            quantity=Decimal('100'),
            proceeds_per_unit=Decimal('100'),
            disposal_costs=Decimal('0'),
            realized_gain_loss=gain_loss,
            holding_period=holding_period
        )
    
    def test_add_short_term_loss(self):
        """Test adding short-term capital loss."""
        manager = LossPoolManager()
        
        disposal = self._create_loss_disposal(
            Decimal('-10000'), HoldingPeriod.SHORT_TERM
        )
        
        entry_id = manager.add_loss(disposal, assessment_year=2021)
        
        assert entry_id is not None
        
        summary = manager.get_pool_summary(current_assessment_year=2021)
        assert summary['stcl_original'] == Decimal('10000')
        assert summary['stcl_remaining'] == Decimal('10000')
    
    def test_add_long_term_loss(self):
        """Test adding long-term capital loss."""
        manager = LossPoolManager()
        
        disposal = self._create_loss_disposal(
            Decimal('-15000'), HoldingPeriod.LONG_TERM
        )
        
        entry_id = manager.add_loss(disposal, assessment_year=2021)
        
        assert entry_id is not None
        
        summary = manager.get_pool_summary(current_assessment_year=2021)
        assert summary['ltcl_original'] == Decimal('15000')
        assert summary['ltcl_remaining'] == Decimal('15000')
    
    def test_utilize_stcl_against_stcg(self):
        """Test utilizing STCL against STCG."""
        manager = LossPoolManager()
        
        # Add STCL
        disposal = self._create_loss_disposal(
            Decimal('-10000'), HoldingPeriod.SHORT_TERM
        )
        manager.add_loss(disposal, assessment_year=2021)
        
        # Utilize against STCG
        result = manager.utilize_loss(
            Decimal('8000'), HoldingPeriod.SHORT_TERM, current_assessment_year=2021
        )
        
        assert result['utilized_stcl'] == Decimal('8000')
        assert result['remaining_gain'] == Decimal('0')
        
        # Check remaining pool
        summary = manager.get_pool_summary(current_assessment_year=2021)
        assert summary['stcl_remaining'] == Decimal('2000')
    
    def test_utilize_stcl_against_ltcg(self):
        """Test utilizing STCL against LTCG."""
        manager = LossPoolManager()
        
        # Add STCL
        disposal = self._create_loss_disposal(
            Decimal('-10000'), HoldingPeriod.SHORT_TERM
        )
        manager.add_loss(disposal, assessment_year=2021)
        
        # Utilize against LTCG
        result = manager.utilize_loss(
            Decimal('5000'), HoldingPeriod.LONG_TERM, current_assessment_year=2021
        )
        
        assert result['utilized_stcl'] == Decimal('5000')
        assert result['remaining_gain'] == Decimal('0')
    
    def test_ltcl_cannot_offset_stcg(self):
        """Test that LTCL cannot offset STCG."""
        manager = LossPoolManager()
        
        # Add LTCL
        disposal = self._create_loss_disposal(
            Decimal('-10000'), HoldingPeriod.LONG_TERM
        )
        manager.add_loss(disposal, assessment_year=2021)
        
        # Try to utilize against STCG
        result = manager.utilize_loss(
            Decimal('5000'), HoldingPeriod.SHORT_TERM, current_assessment_year=2021
        )
        
        # Should not utilize any LTCL
        assert result['utilized_ltcl'] == Decimal('0')
        assert result['remaining_gain'] == Decimal('5000')
    
    def test_fifo_utilization_order(self):
        """Test that losses are utilized in FIFO order."""
        manager = LossPoolManager()
        
        # Add losses from different years
        for year in [2019, 2020, 2021]:
            disposal = self._create_loss_disposal(
                Decimal('-5000'), HoldingPeriod.SHORT_TERM
            )
            manager.add_loss(disposal, assessment_year=year)
        
        # Utilize 7000 - should take all of 2019 and part of 2020
        result = manager.utilize_loss(
            Decimal('7000'), HoldingPeriod.SHORT_TERM, current_assessment_year=2022
        )
        
        assert result['utilized_stcl'] == Decimal('7000')
        
        # Check remaining pools
        summary = manager.get_pool_summary(current_assessment_year=2022)
        # 2019 fully utilized, 2020 partially utilized, 2021 untouched
        assert summary['stcl_remaining'] == Decimal('8000')  # 3000 + 5000
    
    def test_loss_expiry(self):
        """Test loss expiry after 8 years."""
        manager = LossPoolManager()
        
        # Add loss from 2015
        disposal = self._create_loss_disposal(
            Decimal('-10000'), HoldingPeriod.SHORT_TERM
        )
        manager.add_loss(disposal, assessment_year=2015)
        
        # In 2024, the loss should be expired (2015 + 8 = 2023)
        summary = manager.get_pool_summary(current_assessment_year=2024)
        
        assert summary['expired_stcl'] == Decimal('10000')
        assert summary['stcl_remaining'] == Decimal('0')
    
    def test_non_filing_eligible_loss_rejected(self):
        """Test that losses without timely filing are rejected."""
        manager = LossPoolManager()
        
        disposal = self._create_loss_disposal(
            Decimal('-10000'), HoldingPeriod.SHORT_TERM
        )
        
        # Try to add with filing_eligible=False
        entry_id = manager.add_loss(disposal, assessment_year=2021, filing_eligible=False)
        
        assert entry_id is None
        
        summary = manager.get_pool_summary(current_assessment_year=2021)
        assert summary['stcl_original'] == Decimal('0')
    
    def test_validate_integrity(self):
        """Test loss pool integrity validation."""
        manager = LossPoolManager()
        
        # Add some losses
        for i in range(3):
            disposal = self._create_loss_disposal(
                Decimal('-5000'), HoldingPeriod.SHORT_TERM
            )
            manager.add_loss(disposal, assessment_year=2021)
        
        # Should pass validation
        errors = manager.validate_integrity()
        assert len(errors) == 0


def test_duplicate_disposal_cannot_be_registered_as_two_loss_pool_entries():
    manager = LossPoolManager()
    disposal = manager and TestLossPoolManager()._create_loss_disposal(
        Decimal("-5000"), HoldingPeriod.SHORT_TERM
    )
    manager.add_loss(disposal, assessment_year=2021)
    with pytest.raises(ValueError, match="already been registered"):
        manager.add_loss(disposal, assessment_year=2021)
    assert sum(len(items) for items in manager._by_year.values()) == 1
    assert len(manager._pools) == 1


def test_loss_pool_rejects_non_finite_loss_and_gain_values():
    manager = LossPoolManager()
    disposal = TestLossPoolManager()._create_loss_disposal(
        Decimal("-5000"), HoldingPeriod.SHORT_TERM
    )
    from dataclasses import replace
    with pytest.raises(ValueError, match="finite Decimal"):
        manager.add_loss(
            replace(disposal, realized_gain_loss=Decimal("NaN")),
            assessment_year=2021,
        )
    with pytest.raises(ValueError, match="finite non-negative Decimal"):
        manager.utilize_loss(
            Decimal("Infinity"), HoldingPeriod.SHORT_TERM, 2021
        )
    with pytest.raises(TypeError, match="gain_character"):
        manager.utilize_loss(Decimal("100"), "short_term", 2021)


def test_loss_pool_entry_source_disposal_ids_are_immutable():
    manager = LossPoolManager()
    disposal = TestLossPoolManager()._create_loss_disposal(
        Decimal("-5000"), HoldingPeriod.SHORT_TERM
    )
    entry_id = manager.add_loss(disposal, assessment_year=2021)
    entry = manager._pools[entry_id]
    assert isinstance(entry.source_disposal_ids, tuple)
    with pytest.raises(AttributeError):
        entry.source_disposal_ids.append(uuid4())
