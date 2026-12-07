"""Unit tests for risk checks."""

import pytest
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.risk.checks import RiskChecker, CheckResult
from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator


class TestRiskChecker:
    """Test suite for RiskChecker."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.tax_lots = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('1000000'))
        self.nav_calc = NAVCalculator(self.cash, self.tax_lots)
        self.checker = RiskChecker(self.tax_lots, self.cash, self.nav_calc)
        self.security_id = uuid4()
    
    def _make_limit(self, limit_type, threshold, severity=LimitSeverity.HARD):
        """Helper to create a limit."""
        return RiskLimit(
            limit_id=uuid4(),
            limit_type=limit_type,
            threshold=Decimal(str(threshold)),
            severity=severity,
            scope='security' if limit_type == LimitType.POSITION_SIZE else 'portfolio'
        )
    
    def test_position_size_check_pass(self):
        """Test position size check passes within limit."""
        limit = self._make_limit(LimitType.POSITION_SIZE, 0.10)  # 10%
        
        result = self.checker.check_position_size(
            security_id=self.security_id,
            proposed_quantity=Decimal('100'),
            proposed_price=Decimal('50'),
            limit=limit,
            nav=Decimal('1000000')
        )
        
        # 100 * 50 = 5000, which is 0.5% of 1M
        assert result.passed
        assert result.current_value < result.threshold
    
    def test_position_size_check_fail(self):
        """Test position size check fails when exceeding limit."""
        limit = self._make_limit(LimitType.POSITION_SIZE, 0.01)  # 1%
        
        result = self.checker.check_position_size(
            security_id=self.security_id,
            proposed_quantity=Decimal('1000'),
            proposed_price=Decimal('100'),
            limit=limit,
            nav=Decimal('1000000')
        )
        
        # 1000 * 100 = 100000, which is 10% of 1M > 1% limit
        assert not result.passed
        assert result.breach_amount > 0
    
    def test_cash_reserve_check(self):
        """Test cash reserve check."""
        limit = self._make_limit(LimitType.CASH_RESERVE, 0.05)  # 5%
        
        result = self.checker.check_cash_reserve(
            limit=limit,
            nav=Decimal('1000000')
        )
        
        # We have 1M cash, so 100% cash reserve
        assert result.passed
        assert result.current_value > result.threshold
    
    def test_buying_power_check(self):
        """Test buying power check."""
        # Should pass with sufficient cash
        result = self.checker.check_buying_power(Decimal('100000'))
        assert result.passed
        
        # Should fail with insufficient cash
        result = self.checker.check_buying_power(Decimal('2000000'))
        assert not result.passed
    
    def test_liquidity_days_check(self):
        """Test liquidity days check."""
        limit = self._make_limit(LimitType.LIQUIDITY_DAYS, 5)
        
        # Good liquidity
        result = self.checker.check_liquidity_days(
            security_id=self.security_id,
            quantity=Decimal('1000'),
            stressed_adv=Decimal('100000'),  # 100k daily volume
            max_participation=Decimal('0.10'),  # 10% participation
            limit=limit
        )
        
        # 1000 / (100000 * 0.10) = 0.1 days
        assert result.passed
        assert result.current_value < Decimal('1')
    
    def test_zero_nav_handling(self):
        """Test graceful handling of zero NAV."""
        limit = self._make_limit(LimitType.POSITION_SIZE, 0.05)
        
        result = self.checker.check_position_size(
            security_id=self.security_id,
            proposed_quantity=Decimal('100'),
            proposed_price=Decimal('50'),
            limit=limit,
            nav=Decimal('0')
        )
        
        assert not result.passed
        assert "NAV is zero" in result.message
