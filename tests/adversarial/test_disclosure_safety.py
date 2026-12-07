"""Adversarial safety tests for disclosure flow family."""

import pytest
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from quant_next.discovery.disclosure_flow import (
    DisclosureFlowFamily, EarningsSurprise
)
from quant_next.discovery.test_fixtures import (
    create_synthetic_universe, create_test_market_data
)


class TestDisclosureFlowSafety:
    """Adversarial tests ensuring disclosure flow safety."""
    
    def setup_method(self):
        self.family = DisclosureFlowFamily()
        self.universe, self.price_data = create_synthetic_universe(
            num_securities=5, num_days=300
        )
    
    def test_no_lookahead_in_scan(self):
        """CRITICAL: Scan must not use future data."""
        # Create an earnings event dated AFTER the scan date
        future_earning = EarningsSurprise(
            security_id=self.universe[0],
            filing_date=datetime(2021, 6, 15),  # Future
            report_period="Q1FY22",
            revenue_actual=Decimal('2000'),
            revenue_expected=Decimal('1000'),
            revenue_surprise_pct=100.0,
            pat_actual=Decimal('300'),
            pat_expected=Decimal('100'),
            pat_surprise_pct=200.0,
            ebitda_margin_actual=25.0,
            ebitda_margin_prior=15.0,
            margin_change_bps=1000,
            ocf_to_ebitda=0.95,
            is_positive_surprise=True,
            has_quality_flag=True,
            raw_filing_ref="FUTURE-EVENT"
        )
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = {'earnings': [future_earning], 'orders': []}
        
        # Scan at a date BEFORE the filing
        signals = self.family.scan(
            scan_date=date(2021, 1, 1),  # Before filing
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        # Future event should NOT appear in signals
        future_signals = [
            s for s in signals
            if s.raw_features.get('filing_ref') == 'FUTURE-EVENT'
        ]
        assert len(future_signals) == 0, "LOOK-AHEAD BIAS DETECTED!"
    
    def test_low_quality_earnings_filtered(self):
        """Test that low cash-flow quality earnings are filtered."""
        low_quality = EarningsSurprise(
            security_id=self.universe[0],
            filing_date=datetime(2020, 6, 15),
            report_period="Q1FY21",
            revenue_actual=Decimal('1500'),
            revenue_expected=Decimal('1000'),
            revenue_surprise_pct=50.0,
            pat_actual=Decimal('200'),
            pat_expected=Decimal('100'),
            pat_surprise_pct=100.0,  # Big beat
            ebitda_margin_actual=20.0,
            ebitda_margin_prior=15.0,
            margin_change_bps=500,
            ocf_to_ebitda=0.3,  # LOW quality!
            is_positive_surprise=True,
            has_quality_flag=False,
            raw_filing_ref="LOW-QUALITY"
        )
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = {'earnings': [low_quality], 'orders': []}
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        lq_signals = [
            s for s in signals
            if s.raw_features.get('filing_ref') == 'LOW-QUALITY'
        ]
        assert len(lq_signals) == 0, "Low-quality earnings should be filtered"
    
    def test_small_surprise_filtered(self):
        """Test that small surprises below threshold are filtered."""
        small_surprise = EarningsSurprise(
            security_id=self.universe[0],
            filing_date=datetime(2020, 6, 15),
            report_period="Q1FY21",
            revenue_actual=Decimal('1050'),
            revenue_expected=Decimal('1000'),
            revenue_surprise_pct=5.0,
            pat_actual=Decimal('105'),
            pat_expected=Decimal('100'),
            pat_surprise_pct=5.0,  # Below 10% threshold
            ebitda_margin_actual=15.0,
            ebitda_margin_prior=14.0,
            margin_change_bps=100,
            ocf_to_ebitda=0.8,
            is_positive_surprise=True,
            has_quality_flag=True,
            raw_filing_ref="SMALL-SURPRISE"
        )
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = {'earnings': [small_surprise], 'orders': []}
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        ss_signals = [
            s for s in signals
            if s.raw_features.get('filing_ref') == 'SMALL-SURPRISE'
        ]
        assert len(ss_signals) == 0, "Small surprise should be filtered"
    
    def test_all_signals_have_required_fields(self):
        """Test that every signal has all required fields populated."""
        from quant_next.discovery.test_fixtures import create_synthetic_earnings
        
        earnings = create_synthetic_earnings(self.universe, num_events=10)
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = {'earnings': earnings, 'orders': []}
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        for signal in signals:
            assert signal.security_id is not None
            assert signal.family_name == self.family.family_name
            assert len(signal.thesis) > 0
            assert len(signal.bear_case) > 0
            assert signal.expected_horizon is not None
            assert signal.causal_source_type is not None
            assert signal.causal_event_date is not None
    
    def test_spec_failure_conditions_are_testable(self):
        """Verify each failure condition has a concrete detection method."""
        spec = self.family.get_mechanism_spec()
        
        for fc in spec.failure_conditions:
            assert len(fc.detection_method) > 10, \
                f"Failure condition '{fc.condition_id}' has no detection method"
            assert fc.severity in {"fatal", "degradation", "warning"}, \
                f"Invalid severity for '{fc.condition_id}'"
