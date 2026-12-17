"""Unit tests for paper broker."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.paper.broker import PaperBroker, PaperBrokerConfig
from quant_next.execution.events import OrderSide, OrderType
from quant_next.accounting.fee_schedule import (
    FeeBasis, FeeRate, FeeSchedule, FeeScheduleGrade, FeeSide,
)


class TestPaperBroker:
    """Test suite for PaperBroker."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.broker = PaperBroker()
        self.security_id = uuid4()

    def test_instrument_tick_rounds_buy_up_sell_down(self):
        config = PaperBrokerConfig(
            base_spread_bps=Decimal("0"), base_slippage_bps=Decimal("0"),
            slippage_uncertainty_bps=Decimal("0"), impact_coefficient=Decimal("0"),
            random_seed=1,
        )
        broker = PaperBroker(config)
        buy = broker._calculate_fill_price(
            OrderSide.BUY, OrderType.MARKET, None, Decimal("100.03"),
            Decimal("1"), 1000, Decimal("0"), tick_size=Decimal("0.05"),
        )
        sell = broker._calculate_fill_price(
            OrderSide.SELL, OrderType.MARKET, None, Decimal("100.03"),
            Decimal("1"), 1000, Decimal("0"), tick_size=Decimal("0.05"),
        )
        fine_tick = broker._calculate_fill_price(
            OrderSide.BUY, OrderType.MARKET, None, Decimal("100.03"),
            Decimal("1"), 1000, Decimal("0"), tick_size=Decimal("0.01"),
        )
        assert buy == Decimal("100.05")
        assert sell == Decimal("100.00")
        assert fine_tick == Decimal("100.03")

    
    def test_market_order_fills(self):
        """Test that market orders fill at high probability."""
        config = PaperBrokerConfig(market_fill_probability=Decimal('1.0'))
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['filled'] is True
        assert result['fill_quantity'] == Decimal('100')
        assert result['fill_price'] > 0
    
    def test_fill_price_differs_from_reference(self):
        """Test that fill price includes spread/impact/slippage."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('0'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['filled'] is True
        assert result['fill_price'] != Decimal('100')
    
    def test_fees_calculated(self):
        """Test that fees are calculated correctly."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('0'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['fees'] > 0
        notional = result['fill_quantity'] * result['fill_price']
        expected_min = notional * Decimal('0.001')
        assert result['fees'] >= expected_min
    
    def test_partial_fills_possible(self):
        """Test that partial fills can occur."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('1.0'),
            min_partial_fill_ratio=Decimal('0.5'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        assert result['filled'] is True
        assert result['is_partial'] is True
        assert result['fill_quantity'] < Decimal('100')
        assert result['fill_quantity'] >= Decimal('50')
    
    def test_configured_fee_schedule_is_itemized_and_effective_dated(self):
        schedule = FeeSchedule(
            schedule_id="test-broker-reconciled",
            exchange="NSE",
            product_type="cash_delivery",
            grade=FeeScheduleGrade.BROKER_RECONCILED,
            rates=(
                FeeRate("brokerage", FeeSide.BOTH, date(2020, 1, 1),
                        Decimal("0.0003"), FeeBasis.NOTIONAL_PERCENT,
                        "broker-contract-note-v3", maximum=Decimal("20")),
                FeeRate("stt", FeeSide.BOTH, date(2020, 1, 1),
                        Decimal("0.001"), FeeBasis.NOTIONAL_PERCENT,
                        "test-tax-source"),
            ),
            required_codes_buy=("brokerage", "stt"),
            required_codes_sell=("brokerage", "stt"),
        )
        config = PaperBrokerConfig(
            market_fill_probability=Decimal("1"),
            partial_fill_probability=Decimal("0"),
            random_seed=9,
            fee_schedule=schedule,
            require_reconciled_fee_schedule=True,
            minimum_fee_schedule_grade=FeeScheduleGrade.SOURCE_VERIFIED,
        )
        broker = PaperBroker(config=config)
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("100"),
            limit_price=None,
            reference_price=Decimal("100"),
            daily_volume=1000000,
            volatility=Decimal("0.02"),
            trade_date=date(2024, 6, 1),
            exchange="NSE",
        )
        assert result["filled"] is True
        assert result["fee_model"] == "effective_dated_schedule"
        assert result["fee_breakdown"]["schedule_id"] == "test-broker-reconciled"
        assert result["fee_breakdown"]["schedule_grade"] == "broker_reconciled"
        assert sum(
            Decimal(line["amount"]) for line in result["fee_breakdown"]["lines"]
        ) == result["fees"]

    def test_required_reconciled_schedule_fails_closed_when_missing(self):
        config = PaperBrokerConfig(
            market_fill_probability=Decimal("1"),
            partial_fill_probability=Decimal("0"),
            require_reconciled_fee_schedule=True,
            random_seed=9,
        )
        broker = PaperBroker(config=config)
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("100"),
            limit_price=None,
            reference_price=Decimal("100"),
            daily_volume=1000000,
            volatility=Decimal("0.02"),
            trade_date=date(2024, 6, 1),
        )
        assert result["filled"] is False
        assert "fee schedule is required" in result["reason"].lower()

    def test_fee_schedule_exchange_mismatch_fails_closed(self):
        schedule = FeeSchedule(
            schedule_id="nse-only",
            exchange="NSE",
            product_type="cash_delivery",
            grade=FeeScheduleGrade.BROKER_RECONCILED,
            rates=(
                FeeRate("brokerage", FeeSide.BOTH, date(2020, 1, 1),
                        Decimal("0.001"), FeeBasis.NOTIONAL_PERCENT, "broker"),
            ),
            required_codes_buy=("brokerage",),
            required_codes_sell=("brokerage",),
        )
        broker = PaperBroker(config=PaperBrokerConfig(
            market_fill_probability=Decimal("1"),
            partial_fill_probability=Decimal("0"),
            fee_schedule=schedule,
            require_reconciled_fee_schedule=True,
        ))
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1"),
            limit_price=None,
            reference_price=Decimal("100"),
            daily_volume=100000,
            volatility=Decimal("0.02"),
            trade_date=date(2024, 6, 1),
            exchange="BSE",
        )
        assert result["filled"] is False
        assert "does not match instrument exchange" in result["reason"]

    def test_required_reconciled_schedule_rejects_unverified_schedule(self):
        schedule = FeeSchedule(
            schedule_id="unverified",
            exchange="NSE",
            product_type="cash_delivery",
            grade=FeeScheduleGrade.UNVERIFIED,
            rates=(
                FeeRate("brokerage", FeeSide.BOTH, date(2020, 1, 1),
                        Decimal("0.001"), FeeBasis.NOTIONAL_PERCENT, "unverified"),
            ),
            required_codes_buy=("brokerage",),
            required_codes_sell=("brokerage",),
        )
        broker = PaperBroker(config=PaperBrokerConfig(
            market_fill_probability=Decimal("1"),
            partial_fill_probability=Decimal("0"),
            fee_schedule=schedule,
            require_reconciled_fee_schedule=True,
        ))
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("100"),
            limit_price=None,
            reference_price=Decimal("100"),
            daily_volume=1000000,
            volatility=Decimal("0.02"),
            trade_date=date(2024, 6, 1),
            exchange="NSE",
        )
        assert result["filled"] is False
        assert "not broker-reconciled" in result["reason"]

    def test_fill_statistics(self):
        """Test fill statistics tracking."""
        config = PaperBrokerConfig(
            market_fill_probability=Decimal('1.0'),
            partial_fill_probability=Decimal('0'),
            random_seed=42
        )
        broker = PaperBroker(config=config)
        
        for _ in range(5):
            broker.simulate_fill(
                security_id=self.security_id,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Decimal('100'),
                limit_price=None,
                reference_price=Decimal('100'),
                daily_volume=1000000,
                volatility=Decimal('0.02')
            )
        
        stats = broker.get_fill_statistics()
        assert stats['total_attempts'] == 5
        assert stats['total_fills'] == 5
        assert stats['fill_rate'] == 1.0
    
    def test_reproducibility_with_seed(self):
        """Test that same seed produces same results."""
        config1 = PaperBrokerConfig(random_seed=123)
        config2 = PaperBrokerConfig(random_seed=123)
        
        broker1 = PaperBroker(config=config1)
        broker2 = PaperBroker(config=config2)
        
        kwargs = dict(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100'),
            limit_price=None,
            reference_price=Decimal('100'),
            daily_volume=1000000,
            volatility=Decimal('0.02')
        )
        
        result1 = broker1.simulate_fill(**kwargs)
        result2 = broker2.simulate_fill(**kwargs)
        
        assert result1['filled'] == result2['filled']
        if result1['filled']:
            assert result1['fill_price'] == result2['fill_price']
            assert result1['fill_quantity'] == result2['fill_quantity']
            assert result1['fees'] == result2['fees']


    def test_limit_buy_never_fills_above_limit(self):
        config = PaperBrokerConfig(
            limit_fill_probability=Decimal('1'),
            partial_fill_probability=Decimal('0'),
            base_spread_bps=Decimal('0'),
            base_slippage_bps=Decimal('0'),
            slippage_uncertainty_bps=Decimal('0'),
            impact_coefficient=Decimal('0'),
            random_seed=7
        )
        broker = PaperBroker(config=config)
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            limit_price=Decimal('99'),
            reference_price=Decimal('100'),
            daily_volume=100000,
            volatility=Decimal('0')
        )
        assert result['filled'] is False

    def test_limit_sell_never_fills_below_limit(self):
        config = PaperBrokerConfig(
            limit_fill_probability=Decimal('1'),
            partial_fill_probability=Decimal('0'),
            base_spread_bps=Decimal('0'),
            base_slippage_bps=Decimal('0'),
            slippage_uncertainty_bps=Decimal('0'),
            impact_coefficient=Decimal('0'),
            random_seed=7
        )
        broker = PaperBroker(config=config)
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            limit_price=Decimal('101'),
            reference_price=Decimal('100'),
            daily_volume=100000,
            volatility=Decimal('0')
        )
        assert result['filled'] is False

    def test_marketable_limit_order_respects_price_cap(self):
        config = PaperBrokerConfig(
            limit_fill_probability=Decimal('1'),
            partial_fill_probability=Decimal('0'),
            base_spread_bps=Decimal('0'),
            base_slippage_bps=Decimal('0'),
            slippage_uncertainty_bps=Decimal('0'),
            impact_coefficient=Decimal('0'),
            random_seed=7
        )
        broker = PaperBroker(config=config)
        buy = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            limit_price=Decimal('101'),
            reference_price=Decimal('100'),
            daily_volume=100000,
            volatility=Decimal('0')
        )
        sell = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            limit_price=Decimal('99'),
            reference_price=Decimal('100'),
            daily_volume=100000,
            volatility=Decimal('0')
        )
        assert buy['filled'] is True
        assert buy['fill_price'] <= Decimal('101')
        assert sell['filled'] is True
        assert sell['fill_price'] >= Decimal('99')


    def test_invalid_market_inputs_fail_without_consuming_a_fill(self):
        broker = PaperBroker(PaperBrokerConfig(market_fill_probability=Decimal("1")))
        base = dict(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("10"),
            limit_price=None,
            reference_price=Decimal("100"),
            daily_volume=1000,
            volatility=Decimal("0.02"),
        )
        missing_volume = broker.simulate_fill(**{**base, "daily_volume": 0})
        invalid_price = broker.simulate_fill(**{**base, "reference_price": Decimal("NaN")})
        invalid_quantity = broker.simulate_fill(**{**base, "quantity": Decimal("Infinity")})
        assert missing_volume["filled"] is False
        assert "daily volume" in missing_volume["reason"].lower()
        assert invalid_price["filled"] is False
        assert invalid_quantity["filled"] is False
        assert broker.get_fill_statistics() == {"total_fills": 0}


    def test_explicit_participation_limit_caps_daily_filled_quantity(self):
        broker = PaperBroker(PaperBrokerConfig(
            market_fill_probability=Decimal("1"),
            partial_fill_probability=Decimal("0"),
            max_participation_rate=Decimal("0.10"),
            require_participation_limit=True,
            random_seed=3,
        ))
        result = broker.simulate_fill(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("500"),
            limit_price=None,
            reference_price=Decimal("100"),
            daily_volume=1000,
            volatility=Decimal("0.02"),
        )
        assert result["filled"] is True
        assert result["fill_quantity"] == Decimal("100")
        assert result["is_partial"] is True


    def test_required_participation_limit_cannot_be_left_unconfigured(self):
        with pytest.raises(ValueError, match="must be explicitly configured"):
            PaperBrokerConfig(require_participation_limit=True)


    def test_paper_broker_rejects_invalid_probability_and_cost_configuration(self):
        with pytest.raises(ValueError, match="market_fill_probability"):
            PaperBrokerConfig(market_fill_probability=Decimal("1.1"))
        with pytest.raises(ValueError, match="base_spread_bps"):
            PaperBrokerConfig(base_spread_bps=Decimal("NaN"))


def test_executable_quote_reference_does_not_add_the_spread_twice():
    from quant_next.paper.broker import PaperBroker, PaperBrokerConfig

    config = PaperBrokerConfig(
        market_fill_probability=Decimal("1"),
        partial_fill_probability=Decimal("0"),
        base_spread_bps=Decimal("200"),
        base_slippage_bps=Decimal("0"),
        slippage_uncertainty_bps=Decimal("0"),
        impact_coefficient=Decimal("0"),
        random_seed=5,
    )
    quote_broker = PaperBroker(config)
    last_price_broker = PaperBroker(config)

    common = dict(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("10"),
        limit_price=None,
        reference_price=Decimal("100.10"),
        daily_volume=100_000,
        volatility=Decimal("0"),
        trade_date=date(2026, 12, 17),
        exchange="NSE",
        tick_size=Decimal("0.01"),
    )
    quote_result = quote_broker.simulate_fill(
        **common,
        reference_price_is_executable_quote=True,
    )
    last_result = last_price_broker.simulate_fill(
        **common,
        reference_price_is_executable_quote=False,
    )

    assert quote_result["filled"] is True
    assert last_result["filled"] is True
    assert quote_result["fill_price"] == Decimal("100.10")
    assert last_result["fill_price"] == Decimal("101.11")
    assert quote_result["reference_price_is_executable_quote"] is True

