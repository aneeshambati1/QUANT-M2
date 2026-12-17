"""Unit tests for TaxAwarePnLComputer."""
import pytest
from datetime import date
from decimal import Decimal

from quant_next.accounting.tax_aware_pnl import (
    TaxAwarePnLComputer, ClosedTradePnL, PortfolioTaxSummary,
)
from quant_next.accounting.tax_engine import GainType


class TestFIFOLotMatching:
    def test_single_lot_full_close(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 100, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].gross_pnl == Decimal("20000")
        assert closed[0].gain_type == GainType.STCG

    def test_fifo_consumes_oldest_first(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2023, 1, 1), 50, Decimal("900"))
        pnl.record_buy("REL", date(2024, 6, 1), 50, Decimal("1100"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 50, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].entry_date == date(2023, 1, 1)
        assert closed[0].gain_type == GainType.LTCG

    def test_partial_lot_consumption(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 40, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].quantity == 40
        assert closed[0].gross_pnl == Decimal("8000")
        closed2 = pnl.record_sell("REL", date(2024, 8, 1), 60, Decimal("1300"))
        assert len(closed2) == 1
        assert closed2[0].quantity == 60

    def test_sell_without_lots_returns_empty(self):
        pnl = TaxAwarePnLComputer()
        closed = pnl.record_sell("NOSYMBOL", date(2024, 7, 1), 100, Decimal("1000"))
        assert closed == []


class TestTaxComputation:
    def test_stcg_trade_tax_applied(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 100, Decimal("1200"))
        assert closed[0].tax_computation.total_tax > Decimal("0")
        assert closed[0].net_pnl_after_tax < closed[0].gross_pnl

    def test_ltcg_below_threshold_no_tax(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2022, 1, 1), 10, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 1, 1), 10, Decimal("1500"))
        assert closed[0].gain_type == GainType.LTCG
        assert closed[0].gross_pnl == Decimal("5000")
        assert closed[0].tax_computation.total_tax == Decimal("0")

    def test_loss_trade_no_tax(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1200"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 100, Decimal("1000"))
        assert closed[0].gross_pnl == Decimal("-20000")
        assert closed[0].tax_computation.total_tax == Decimal("0")
        assert closed[0].net_pnl_after_tax == Decimal("-20000")


class TestPortfolioSummary:
    def test_summary_aggregates_correctly(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("A", date(2024, 1, 1), 100, Decimal("100"))
        pnl.record_buy("B", date(2022, 1, 1), 100, Decimal("100"))
        pnl.record_sell("A", date(2024, 7, 1), 100, Decimal("150"))
        pnl.record_sell("B", date(2024, 7, 1), 100, Decimal("150"))
        summary = pnl.get_portfolio_summary()
        assert isinstance(summary, PortfolioTaxSummary)
        assert summary.n_stcg_trades == 1
        assert summary.n_ltcg_trades == 1
        assert summary.total_gross_pnl == Decimal("10000")
        assert summary.total_stcg_tax > Decimal("0")

    def test_empty_portfolio_summary(self):
        pnl = TaxAwarePnLComputer()
        summary = pnl.get_portfolio_summary()
        assert summary.total_gross_pnl == Decimal("0")
        assert summary.total_tax == Decimal("0")
        assert summary.n_stcg_trades == 0

    def test_fy_reset(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("A", date(2022, 1, 1), 100, Decimal("100"))
        pnl.record_sell("A", date(2024, 1, 1), 100, Decimal("200"))
        assert pnl._fy_ltcg_gains > Decimal("0")
        pnl.reset_fy()
        assert pnl._fy_ltcg_gains == Decimal("0")


class TestClosedTradeStructure:
    def test_frozen_dataclass(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("X", date(2024, 1, 1), 10, Decimal("100"))
        closed = pnl.record_sell("X", date(2024, 7, 1), 10, Decimal("150"))
        with pytest.raises(AttributeError):
            closed[0].gross_pnl = Decimal("0")


def test_same_day_same_quantity_different_price_buys_do_not_collide():
    pnl = TaxAwarePnLComputer()
    trade_day = date(2024, 1, 2)
    pnl.record_buy("REL", trade_day, 10, Decimal("100"))
    pnl.record_buy("REL", trade_day, 10, Decimal("101"))
    assert len(pnl.ledger._lots) == 2


def test_explicit_fill_references_make_buy_and_sell_retries_idempotent():
    pnl = TaxAwarePnLComputer()
    pnl.record_buy(
        "REL", date(2024, 1, 1), 10, Decimal("100"), reference_id="buy-fill-1"
    )
    pnl.record_buy(
        "REL", date(2024, 1, 1), 10, Decimal("100"), reference_id="buy-fill-1"
    )
    assert len(pnl.ledger._lots) == 1

    first = pnl.record_sell(
        "REL", date(2024, 7, 1), 10, Decimal("120"), reference_id="sell-fill-1"
    )
    retry = pnl.record_sell(
        "REL", date(2024, 7, 1), 10, Decimal("120"), reference_id="sell-fill-1"
    )
    assert first == retry
    assert len(pnl.ledger._disposals) == 1
    assert len(pnl.get_closed_trades()) == 1


def test_trade_display_does_not_apply_the_maximum_surcharge_by_default():
    pnl = TaxAwarePnLComputer()
    pnl.record_buy("REL", date(2024, 1, 1), 10, Decimal("100"))
    closed = pnl.record_sell("REL", date(2024, 7, 1), 10, Decimal("150"))
    assert closed[0].tax_computation.surcharge == Decimal("0.00")


def test_trade_display_uses_only_explicit_surcharge_rate():
    pnl = TaxAwarePnLComputer(surcharge_rate=Decimal("0.10"))
    pnl.record_buy("REL", date(2024, 1, 1), 10, Decimal("100"))
    closed = pnl.record_sell("REL", date(2024, 7, 1), 10, Decimal("150"))
    assert closed[0].tax_computation.surcharge > Decimal("0")


def test_authoritative_fy_tax_requires_a_resolvable_policy():
    from datetime import datetime, timezone
    from quant_next.accounting.tax_policy import TaxPolicyRegistry, TaxPolicyUnavailable
    pnl = TaxAwarePnLComputer()
    pnl.record_buy("REL", date(2023, 4, 1), 10, Decimal("100"))
    pnl.record_sell("REL", date(2023, 7, 1), 10, Decimal("150"))
    with pytest.raises(TaxPolicyUnavailable, match="no tax policy"):
        pnl.get_authoritative_tax_for_period(
            date(2023, 4, 1), date(2024, 3, 31), 2024,
            TaxPolicyRegistry(), datetime(2024, 4, 1, tzinfo=timezone.utc),
        )


def test_grandfathering_fmv_is_bound_to_the_specific_same_day_fill_lot():
    pnl = TaxAwarePnLComputer()
    acquisition_day = date(2017, 1, 2)
    pnl.record_buy(
        "REL", acquisition_day, 10, Decimal("100"),
        fmv_on_grandfathering=Decimal("120"), reference_id="old-fill-1",
    )
    pnl.record_buy(
        "REL", acquisition_day, 10, Decimal("200"),
        fmv_on_grandfathering=Decimal("250"), reference_id="old-fill-2",
    )

    assert len(pnl.ledger._lots) == 2
    assert len(pnl._fmv_map) == 2
    assert set(pnl._fmv_map.values()) == {Decimal("120"), Decimal("250")}


def test_retry_cannot_change_grandfathering_fmv_for_same_fill_reference():
    pnl = TaxAwarePnLComputer()
    acquisition_day = date(2017, 1, 2)
    pnl.record_buy(
        "REL", acquisition_day, 10, Decimal("100"),
        fmv_on_grandfathering=Decimal("120"), reference_id="old-fill",
    )
    with pytest.raises(ValueError, match="FMV conflicts"):
        pnl.record_buy(
            "REL", acquisition_day, 10, Decimal("100"),
            fmv_on_grandfathering=Decimal("130"), reference_id="old-fill",
        )


def test_sale_fill_reference_cannot_be_reused_with_a_different_payload():
    pnl = TaxAwarePnLComputer()
    pnl.record_buy(
        "REL", date(2024, 1, 1), 10, Decimal("100"), reference_id="buy-1"
    )
    pnl.record_sell(
        "REL", date(2024, 7, 1), 10, Decimal("120"), reference_id="sell-1"
    )
    with pytest.raises(ValueError, match="different payload"):
        pnl.record_sell(
            "REL", date(2024, 7, 1), 10, Decimal("121"), reference_id="sell-1"
        )


def test_accepted_disposals_project_pnl_without_disposing_again():
    from uuid import uuid4
    from quant_next.accounting.tax_lots import TaxLotLedger

    ledger = TaxLotLedger()
    security_id = uuid4()
    ledger.acquire(
        security_id, date(2024, 1, 1), Decimal("100"), Decimal("10"),
        reference_id="accepted-buy",
    )
    disposals = ledger.dispose(
        security_id, date(2024, 7, 1), Decimal("10"), Decimal("120"),
        reference_id="accepted-sell",
    )
    pnl = TaxAwarePnLComputer(tax_lot_ledger=ledger)
    first = pnl.record_accepted_disposals(
        "REL", date(2024, 7, 1), Decimal("10"), Decimal("120"),
        disposals, reference_id="accepted-sell",
    )
    second = pnl.record_accepted_disposals(
        "REL", date(2024, 7, 1), Decimal("10"), Decimal("120"),
        disposals, reference_id="accepted-sell",
    )
    assert first == second
    assert ledger.get_total_position(security_id) == Decimal("0")
    assert len(ledger._disposals) == 1
    assert len(pnl.get_closed_trades()) == 1


def test_tax_pnl_rejects_non_finite_constructor_and_trade_values():
    with pytest.raises(ValueError, match="total_income_excluding_cg must be a finite Decimal"):
        TaxAwarePnLComputer(total_income_excluding_cg=Decimal("NaN"))
    with pytest.raises(ValueError, match="surcharge_rate must be a finite Decimal"):
        TaxAwarePnLComputer(surcharge_rate=Decimal("Infinity"))

    pnl = TaxAwarePnLComputer()
    with pytest.raises(ValueError, match="price_per_share must be a positive finite Decimal"):
        pnl.record_buy("REL", date(2024, 1, 1), 10, Decimal("NaN"))
    with pytest.raises(ValueError, match="quantity must be a positive integer"):
        pnl.record_buy("REL", date(2024, 1, 1), True, Decimal("100"))
    with pytest.raises(ValueError, match="fmv_on_grandfathering must be a finite non-negative Decimal"):
        pnl.record_buy(
            "REL", date(2017, 1, 2), 10, Decimal("100"),
            fmv_on_grandfathering=Decimal("Infinity"),
        )
    with pytest.raises(ValueError, match="price_per_share must be a positive finite Decimal"):
        pnl.record_sell("REL", date(2024, 7, 1), 10, Decimal("NaN"))
    assert pnl.ledger._lots == {}
    assert pnl.ledger._disposals == []


def test_accepted_disposal_projection_does_not_partially_publish_fy_state():
    from dataclasses import replace
    from uuid import uuid4
    from quant_next.accounting.tax_lots import TaxLotLedger

    ledger = TaxLotLedger()
    security_id = uuid4()
    ledger.acquire(
        security_id, date(2024, 1, 1), Decimal("100"), Decimal("20"),
        reference_id="accepted-buy-atomic",
    )
    disposals = ledger.dispose(
        security_id, date(2024, 7, 1), Decimal("20"), Decimal("120"),
        reference_id="accepted-sell-atomic",
    )
    invalid_second = replace(disposals[0], proceeds_per_unit=Decimal("121"))
    pnl = TaxAwarePnLComputer(tax_lot_ledger=ledger)

    with pytest.raises(ValueError, match="does not match fill"):
        pnl.record_accepted_disposals(
            "REL", date(2024, 7, 1), Decimal("20"), Decimal("120"),
            (disposals[0], invalid_second),
        )
    assert pnl.fy_ltcg_gains == Decimal("0")
    assert pnl.get_closed_trades() == []
