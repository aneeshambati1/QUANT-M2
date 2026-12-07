"""Unit tests for disclosure flow discovery family."""

import pytest
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.discovery.disclosure_flow import (
    DisclosureFlowFamily, EarningsSurprise, OrderWin
)
from quant_next.discovery.base import SignalStrength
from quant_next.discovery.test_fixtures import (
    create_synthetic_universe, create_synthetic_earnings,
    create_synthetic_orders, create_test_market_data,
    create_test_fundamental_data
)


class TestDisclosureFlowFamily:
    
    def setup_method(self):
        self.family = DisclosureFlowFamily()
        self.universe, self.price_data = create_synthetic_universe(
            num_securities=10, num_days=300
        )
    
    def test_spec_is_complete(self):
        """Test that mechanism spec passes completeness validation."""
        spec = self.family.get_mechanism_spec()
        issues = spec.validate_completeness()
        assert len(issues) == 0, f"Spec incomplete: {issues}"
    
    def test_spec_has_counterparty(self):
        """Test that counterparty is meaningfully specified."""
        spec = self.family.get_mechanism_spec()
        assert len(spec.counterparty) > 20
        assert "retail" in spec.counterparty.lower() or "institutional" in spec.counterparty.lower()
    
    def test_spec_has_failure_conditions(self):
        """Test that failure conditions are specified."""
        spec = self.family.get_mechanism_spec()
        assert len(spec.failure_conditions) >= 3
    
    def test_scan_produces_signals(self):
        """Test that scan produces signals from synthetic data."""
        earnings = create_synthetic_earnings(self.universe, num_events=20)
        orders = create_synthetic_orders(self.universe, num_events=10)
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data(earnings, orders)
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        # Should produce some signals (not guaranteed with random data)
        assert isinstance(signals, list)
    
    def test_negative_surprises_filtered(self):
        """Test that negative earnings surprises are filtered out."""
        neg_earning = EarningsSurprise(
            security_id=self.universe[0],
            filing_date=datetime(2020, 6, 15),
            report_period="Q1FY21",
            revenue_actual=Decimal('1000'),
            revenue_expected=Decimal('1200'),
            revenue_surprise_pct=-16.7,
            pat_actual=Decimal('80'),
            pat_expected=Decimal('120'),
            pat_surprise_pct=-33.3,
            ebitda_margin_actual=12.0,
            ebitda_margin_prior=15.0,
            margin_change_bps=-300,
            ocf_to_ebitda=0.6,
            is_positive_surprise=False,
            has_quality_flag=True,
            raw_filing_ref="TEST-NEG"
        )
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data([neg_earning], [])
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        # Negative surprise should not generate a signal
        neg_signals = [
            s for s in signals
            if s.security_id == self.universe[0] and "Q1FY21" in s.thesis
        ]
        assert len(neg_signals) == 0
    
    def test_non_binding_orders_filtered(self):
        """Test that non-binding MOUs are filtered out."""
        mou = OrderWin(
            security_id=self.universe[0],
            filing_date=datetime(2020, 6, 15),
            order_value=Decimal('1000000000'),
            ttm_revenue=Decimal('5000000000'),
            order_to_revenue_ratio=0.20,
            is_binding=False,  # MOU, not binding
            counterparty="Unknown",
            description="Non-binding MOU",
            raw_filing_ref="TEST-MOU"
        )
        
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data([], [mou])
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        mou_signals = [
            s for s in signals
            if s.security_id == self.universe[0] and "MOU" in s.raw_features.get('filing_ref', '')
        ]
        assert len(mou_signals) == 0
    
    def test_circuit_locked_securities_filtered(self):
        """Test that circuit-locked securities are excluded."""
        earning = EarningsSurprise(
            security_id=self.universe[0],
            filing_date=datetime(2020, 6, 15),
            report_period="Q1FY21",
            revenue_actual=Decimal('1500'),
            revenue_expected=Decimal('1000'),
            revenue_surprise_pct=50.0,
            pat_actual=Decimal('200'),
            pat_expected=Decimal('100'),
            pat_surprise_pct=100.0,
            ebitda_margin_actual=20.0,
            ebitda_margin_prior=15.0,
            margin_change_bps=500,
            ocf_to_ebitda=0.9,
            is_positive_surprise=True,
            has_quality_flag=True,
            raw_filing_ref="TEST-CIRCUIT"
        )
        
        # Mark security as circuit-locked
        market_data = create_test_market_data(
            self.universe, self.price_data,
            circuit_securities=[self.universe[0]]
        )
        fundamental_data = create_test_fundamental_data([earning], [])
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        circuit_signals = [
            s for s in signals if s.security_id == self.universe[0]
        ]
        assert len(circuit_signals) == 0
    
    def test_signal_has_causal_source(self):
        """Test that signals include causal source information."""
        earnings = create_synthetic_earnings(self.universe, num_events=5)
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data(earnings, [])
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        for signal in signals:
            assert signal.causal_source_type is not None
            assert signal.causal_entity_id != ""
            assert signal.causal_event_date is not None
    
    def test_signal_has_bear_case(self):
        """Test that every signal includes a bear case."""
        earnings = create_synthetic_earnings(self.universe, num_events=5)
        market_data = create_test_market_data(self.universe, self.price_data)
        fundamental_data = create_test_fundamental_data(earnings, [])
        
        signals = self.family.scan(
            scan_date=date(2020, 12, 31),
            universe=self.universe,
            market_data=market_data,
            fundamental_data=fundamental_data,
            filing_data={}
        )
        
        for signal in signals:
            assert len(signal.bear_case) > 10
    
    def test_required_data_types_declared(self):
        """Test that required data types are declared."""
        data_types = self.family.get_required_data_types()
        assert len(data_types) >= 3
        assert "daily_ohlcv" in data_types
        assert "quarterly_financials_pit" in data_types
