"""Unit tests for corporate action processing."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.truth.corporate_actions import CorporateAction, CorporateActionProcessor
from quant_next.core.enums import CorporateActionType
from quant_next.core.exceptions import CorporateActionError


class TestCorporateAction:
    """Test suite for CorporateAction."""
    
    def test_split_adjustment(self):
        """Test stock split adjustment calculations."""
        action = CorporateAction(
            action_id=uuid4(),
            security_id=uuid4(),
            action_type=CorporateActionType.SPLIT,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 5, 28),
            announcement_date=date(2020, 5, 15),
            ratio_numerator=2,
            ratio_denominator=1
        )
        
        # Adjustment factor should be 2.0
        assert action.adjustment_factor == Decimal('2')
        
        # Quantity should double
        original_qty = Decimal('100')
        adjusted_qty = action.adjust_quantity(original_qty)
        assert adjusted_qty == Decimal('200')
        
        # Price should halve
        original_price = Decimal('1000')
        adjusted_price = action.adjust_price(original_price)
        assert adjusted_price == Decimal('500')
    
    def test_bonus_adjustment(self):
        """A 1:1 bonus doubles shares and halves the historical price."""
        action = CorporateAction(
            action_id=uuid4(),
            security_id=uuid4(),
            action_type=CorporateActionType.BONUS,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 6, 2),
            announcement_date=date(2020, 5, 15),
            ratio_numerator=1,
            ratio_denominator=1,
        )
        assert action.adjustment_factor == Decimal("2")
        assert action.adjust_quantity(Decimal("100")) == Decimal("200")
        assert action.adjust_price(Decimal("1000")) == Decimal("500")

    def test_bonus_adjustment(self):
        action = CorporateAction(
            action_id=uuid4(),
            security_id=uuid4(),
            action_type=CorporateActionType.BONUS,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 6, 2),
            announcement_date=date(2020, 5, 15),
            ratio_numerator=1,
            ratio_denominator=1,
        )
        assert action.adjustment_factor == Decimal("2")
        assert action.adjust_quantity(Decimal("100")) == Decimal("200")
        assert action.adjust_price(Decimal("100")) == Decimal("50")

    def test_dividend_adjustment(self):
        """Test dividend adjustment calculations."""
        action = CorporateAction(
            action_id=uuid4(),
            security_id=uuid4(),
            action_type=CorporateActionType.DIVIDEND,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 5, 28),
            announcement_date=date(2020, 5, 15),
            cash_amount=Decimal('10')
        )
        
        # Price should drop by dividend amount
        original_price = Decimal('1000')
        adjusted_price = action.adjust_price(original_price)
        assert adjusted_price == Decimal('990')


class TestCorporateActionProcessor:
    """Test suite for CorporateActionProcessor."""
    
    def test_record_and_retrieve_actions(self):
        """Test recording and retrieving corporate actions."""
        processor = CorporateActionProcessor()
        security_id = uuid4()
        
        action = CorporateAction(
            action_id=uuid4(),
            security_id=security_id,
            action_type=CorporateActionType.SPLIT,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 5, 28),
            announcement_date=date(2020, 5, 15),
            ratio_numerator=2,
            ratio_denominator=1
        )
        
        processor.record_action(action)
        
        # Retrieve actions
        actions = processor.get_actions_for_security(security_id, date(2020, 7, 1))
        assert len(actions) == 1
        assert actions[0].action_type == CorporateActionType.SPLIT
    
    def test_cumulative_adjustment_factor(self):
        """Test cumulative adjustment factor calculation."""
        processor = CorporateActionProcessor()
        security_id = uuid4()
        
        # Record two splits
        action1 = CorporateAction(
            action_id=uuid4(),
            security_id=security_id,
            action_type=CorporateActionType.SPLIT,
            ex_date=date(2020, 3, 1),
            record_date=date(2020, 2, 28),
            announcement_date=date(2020, 2, 15),
            ratio_numerator=2,
            ratio_denominator=1
        )
        
        action2 = CorporateAction(
            action_id=uuid4(),
            security_id=security_id,
            action_type=CorporateActionType.SPLIT,
            ex_date=date(2020, 9, 1),
            record_date=date(2020, 8, 28),
            announcement_date=date(2020, 8, 15),
            ratio_numerator=3,
            ratio_denominator=1
        )
        
        processor.record_action(action1)
        processor.record_action(action2)
        
        # Cumulative factor from Jan to Dec should be 6 (2 * 3)
        factor = processor.get_adjustment_factor(
            security_id, date(2020, 1, 1), date(2020, 12, 31)
        )
        assert factor == Decimal('6')
        
        # Factor from Jan to June should be 2 (only first split)
        factor = processor.get_adjustment_factor(
            security_id, date(2020, 1, 1), date(2020, 6, 30)
        )
        assert factor == Decimal('2')
    
    def test_adjust_historical_prices_divides_by_split_share_multiplier(self):
        processor = CorporateActionProcessor()
        security_id = uuid4()
        processor.record_action(CorporateAction(
            action_id=uuid4(),
            security_id=security_id,
            action_type=CorporateActionType.SPLIT,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 5, 28),
            announcement_date=date(2020, 5, 15),
            ratio_numerator=2,
            ratio_denominator=1,
        ))

        adjusted = processor.adjust_historical_prices(
            security_id,
            [{"date": date(2020, 5, 29), "close": "100"}],
            as_of=date(2020, 6, 2),
        )
        assert adjusted[0]["adjusted_close"] == 50.0
        assert adjusted[0]["adjustment_factor"] == 2.0

    def test_validate_action_sequence(self):
        """Test action sequence validation."""
        processor = CorporateActionProcessor()
        security_id = uuid4()
        
        # Record valid action
        action = CorporateAction(
            action_id=uuid4(),
            security_id=security_id,
            action_type=CorporateActionType.SPLIT,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 6, 2),  # On/after ex-date
            announcement_date=date(2020, 5, 15)
        )
        
        processor.record_action(action)
        
        # Should validate successfully
        errors = processor.validate_action_sequence(security_id)
        assert len(errors) == 0
        
        # Record invalid action (record date after ex-date)
        invalid_action = CorporateAction(
            action_id=uuid4(),
            security_id=security_id,
            action_type=CorporateActionType.DIVIDEND,
            ex_date=date(2020, 9, 1),
            record_date=date(2020, 8, 30),  # Before ex-date - invalid!
            announcement_date=date(2020, 8, 15)
        )
        
        processor.record_action(invalid_action)
        
        # Should detect error
        errors = processor.validate_action_sequence(security_id)
        assert len(errors) > 0
        assert any("Record date" in e for e in errors)

def test_legacy_corporate_action_rejects_invalid_ratios_and_cash_values():
    with pytest.raises(ValueError, match="positive integers"):
        CorporateAction(
            action_id=uuid4(),
            security_id=uuid4(),
            action_type=CorporateActionType.SPLIT,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 6, 2),
            announcement_date=date(2020, 5, 15),
            ratio_numerator=2,
            ratio_denominator=0,
        )
    with pytest.raises(ValueError, match="cash_amount"):
        CorporateAction(
            action_id=uuid4(),
            security_id=uuid4(),
            action_type=CorporateActionType.DIVIDEND,
            ex_date=date(2020, 6, 1),
            record_date=date(2020, 6, 2),
            announcement_date=date(2020, 5, 15),
            cash_amount=Decimal("NaN"),
        )


def test_legacy_corporate_action_adjustments_reject_non_finite_and_non_positive_results():
    dividend = CorporateAction(
        action_id=uuid4(),
        security_id=uuid4(),
        action_type=CorporateActionType.DIVIDEND,
        ex_date=date(2020, 6, 1),
        record_date=date(2020, 6, 2),
        announcement_date=date(2020, 5, 15),
        cash_amount=Decimal("10"),
    )
    with pytest.raises(ValueError, match="dividend must be less"):
        dividend.adjust_price(Decimal("10"))
    with pytest.raises(ValueError, match="original_qty"):
        dividend.adjust_quantity(Decimal("NaN"))

def test_legacy_adjusted_price_pipeline_rejects_future_and_non_finite_rows():
    processor = CorporateActionProcessor()
    security_id = uuid4()
    with pytest.raises(CorporateActionError, match="future price row"):
        processor.adjust_historical_prices(
            security_id,
            [{"date": date(2020, 6, 3), "close": "100"}],
            as_of=date(2020, 6, 2),
        )
    with pytest.raises(CorporateActionError, match="positive finite"):
        processor.adjust_historical_prices(
            security_id,
            [{"date": date(2020, 6, 1), "close": "NaN"}],
            as_of=date(2020, 6, 2),
        )
