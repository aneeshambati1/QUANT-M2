"""Unit tests for FillTaxWire."""
import pytest
from datetime import date
from decimal import Decimal

from quant_next.execution.tax_wiring import FillTaxWire
from quant_next.accounting.tax_aware_pnl import TaxAwarePnLComputer
from quant_next.accounting.tax_engine import GainType


class TestFillTaxWiring:
    def test_buy_then_sell_produces_closed_trade(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("REL", date(2024, 1, 1), 100, Decimal("1000"))
        closed = wire.on_sell_fill("REL", date(2024, 7, 1), 100, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].gross_pnl == Decimal("20000")
        assert wire.fill_count == 2

    def test_multiple_buys_fifo(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("REL", date(2023, 1, 1), 50, Decimal("900"))
        wire.on_buy_fill("REL", date(2024, 6, 1), 50, Decimal("1100"))
        closed = wire.on_sell_fill("REL", date(2024, 7, 1), 50, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].entry_date == date(2023, 1, 1)
        assert closed[0].gain_type == GainType.LTCG

    def test_summary_delegates_to_computer(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("A", date(2024, 1, 1), 100, Decimal("100"))
        wire.on_sell_fill("A", date(2024, 7, 1), 100, Decimal("150"))
        summary = wire.get_summary()
        assert summary.n_stcg_trades == 1
        assert summary.total_gross_pnl == Decimal("5000")

    def test_get_closed_trades_accumulates(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("A", date(2024, 1, 1), 50, Decimal("100"))
        wire.on_buy_fill("B", date(2024, 1, 1), 50, Decimal("200"))
        wire.on_sell_fill("A", date(2024, 7, 1), 50, Decimal("150"))
        wire.on_sell_fill("B", date(2024, 7, 1), 50, Decimal("250"))
        assert len(wire.get_closed_trades()) == 2

    def test_fill_count_tracks_all_fills(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("A", date(2024, 1, 1), 100, Decimal("100"))
        wire.on_buy_fill("B", date(2024, 1, 1), 100, Decimal("200"))
        wire.on_sell_fill("A", date(2024, 7, 1), 100, Decimal("150"))
        assert wire.fill_count == 3


    def test_source_fill_references_make_buy_and_sell_retries_exactly_once(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill(
            "REL", date(2024, 1, 1), 10, Decimal("100"), reference_id="buy-fill-1"
        )
        wire.on_buy_fill(
            "REL", date(2024, 1, 1), 10, Decimal("100"), reference_id="buy-fill-1"
        )
        first = wire.on_sell_fill(
            "REL", date(2024, 7, 1), 10, Decimal("120"), reference_id="sell-fill-1"
        )
        retry = wire.on_sell_fill(
            "REL", date(2024, 7, 1), 10, Decimal("120"), reference_id="sell-fill-1"
        )

        assert first == retry
        assert wire.fill_count == 2
        assert len(wire.get_closed_trades()) == 1
        assert len(computer.ledger._lots) == 1
        assert len(computer.ledger._disposals) == 1

    def test_reusing_fill_reference_with_different_payload_fails_closed(self):
        wire = FillTaxWire(TaxAwarePnLComputer())
        wire.on_buy_fill(
            "REL", date(2024, 1, 1), 10, Decimal("100"), reference_id="same-id"
        )
        with pytest.raises(ValueError, match="different payload"):
            wire.on_buy_fill(
                "REL", date(2024, 1, 1), 11, Decimal("100"), reference_id="same-id"
            )

    def test_unmatched_observed_sell_fill_raises_instead_of_incrementing_count(self):
        wire = FillTaxWire(TaxAwarePnLComputer())
        with pytest.raises(RuntimeError, match="could not be matched to open tax lots"):
            wire.on_sell_fill(
                "REL", date(2024, 7, 1), 10, Decimal("120"), reference_id="missing-lot-fill"
            )
        assert wire.fill_count == 0
        assert wire.get_closed_trades() == []
