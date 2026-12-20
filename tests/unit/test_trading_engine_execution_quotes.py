"""Paper engine uses last prices for NAV and bid/ask touch for fills."""
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.execution.events import OrderSide, OrderType
from quant_next.paper.trading_engine import PaperTradingEngine


def _engine_with_active_order(side):
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
    security = uuid4()
    previous_day = date(2026, 12, 15)
    current_day = date(2026, 12, 16)
    engine.update_market_data(
        previous_day,
        {security: Decimal("100")},
        {security: 100_000},
        {security: Decimal("0.02")},
        {security: "NSE"},
        {security: Decimal("0.05")},
    )
    order_id = engine.portfolio.order_manager.create_order(
        security_id=security,
        side=side,
        order_type=OrderType.LIMIT,
        quantity=Decimal("10"),
        price=Decimal("101") if side is OrderSide.BUY else Decimal("99"),
    )
    engine.portfolio.order_manager.submit_order(order_id)
    engine._order_submission_dates[order_id] = previous_day
    return engine, security, current_day


@pytest.mark.parametrize(
    ("side", "expected_reference"),
    [
        (OrderSide.BUY, Decimal("100.10")),
        (OrderSide.SELL, Decimal("99.90")),
    ],
)
def test_engine_uses_ask_for_buys_and_bid_for_sells(monkeypatch, side, expected_reference):
    engine, security, current_day = _engine_with_active_order(side)
    captured = {}

    def fake_simulate_fill(**kwargs):
        captured.update(kwargs)
        return {"filled": False, "reason": "fixture: no fill"}

    monkeypatch.setattr(engine.broker, "simulate_fill", fake_simulate_fill)
    engine.update_market_data(
        current_day,
        {security: Decimal("100")},
        {security: 100_000},
        {security: Decimal("0.02")},
        {security: "NSE"},
        {security: Decimal("0.05")},
        bids={security: Decimal("99.90")},
        asks={security: Decimal("100.10")},
    )
    engine.process_day()

    assert captured["reference_price"] == expected_reference
    assert captured["reference_price_is_executable_quote"] is True
    assert captured["daily_volume"] == 100_000
    assert engine._security_prices[security] == Decimal("100")
    assert engine._security_bids[security] == Decimal("99.90")
    assert engine._security_asks[security] == Decimal("100.10")
    engine.close()


def test_engine_rejects_crossed_or_mismatched_two_sided_quotes():
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
    security = uuid4()
    day = date(2026, 12, 16)
    base = (
        day,
        {security: Decimal("100")},
        {security: 100_000},
        {security: Decimal("0.02")},
        {security: "NSE"},
        {security: Decimal("0.05")},
    )
    with pytest.raises(ValueError, match="crossed quote"):
        engine.update_market_data(
            *base,
            bids={security: Decimal("101")},
            asks={security: Decimal("100")},
        )
    with pytest.raises(ValueError, match="identical instrument coverage"):
        engine.update_market_data(
            *base,
            bids={security: Decimal("99")},
            asks={},
        )
    engine.close()


def test_engine_keeps_legacy_last_price_reference_when_no_bid_ask_supplied(monkeypatch):
    engine, security, current_day = _engine_with_active_order(OrderSide.BUY)
    captured = {}

    def fake_simulate_fill(**kwargs):
        captured.update(kwargs)
        return {"filled": False, "reason": "fixture: no fill"}

    monkeypatch.setattr(engine.broker, "simulate_fill", fake_simulate_fill)
    engine.update_market_data(
        current_day,
        {security: Decimal("100")},
        {security: 100_000},
        {security: Decimal("0.02")},
        {security: "NSE"},
        {security: Decimal("0.05")},
    )
    engine.process_day()
    assert captured["reference_price"] == Decimal("100")
    engine.close()

def test_invalid_bid_ask_update_does_not_mutate_engine_or_portfolio():
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
    security = uuid4()
    with pytest.raises(ValueError, match="crossed quote"):
        engine.update_market_data(
            date(2026, 12, 16),
            {security: Decimal("100")},
            bids={security: Decimal("101")},
            asks={security: Decimal("100")},
        )
    assert engine._current_date is None
    assert engine._security_prices == {}
    assert engine.portfolio.current_nav == Decimal("1000000")
    engine.close()

