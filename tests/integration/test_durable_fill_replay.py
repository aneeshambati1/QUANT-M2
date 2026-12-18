"""Durable execution-journal replay and accepted-fill tax projection."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.tax_aware_pnl import TaxAwarePnLComputer
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.execution.event_store import EventStore
from quant_next.execution.events import OrderSide, OrderType
from quant_next.execution.fill_processor import FillProcessor
from quant_next.execution.order_manager import OrderManager


def test_durable_journal_replays_cash_lots_and_tax_pnl_once(tmp_path):
    path = str(tmp_path / "execution.sqlite3")
    security_id = uuid4()
    fill_time = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    store = EventStore(journal_path=path)
    lots = TaxLotLedger()
    cash = CashLedger(initial_balance=Decimal("100000"))
    pnl = TaxAwarePnLComputer(tax_lot_ledger=lots)
    processor = FillProcessor(
        store, lots, cash, tax_aware_pnl=pnl,
        symbol_resolver=lambda sid: "REL" if sid == security_id else "",
    )
    orders = OrderManager(store)

    buy = orders.create_order(
        security_id, OrderSide.BUY, OrderType.LIMIT, Decimal("10"), Decimal("100"),
        created_at=datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc),
    )
    orders.submit_order(
        buy, submitted_at=datetime(2026, 12, 15, 9, 1, tzinfo=timezone.utc)
    )
    orders.record_fill(buy, Decimal("10"), Decimal("100"), Decimal("1"), fill_timestamp=fill_time)
    sell = orders.create_order(
        security_id, OrderSide.SELL, OrderType.LIMIT, Decimal("10"), Decimal("120"),
        created_at=datetime(2026, 12, 15, 10, 1, tzinfo=timezone.utc),
    )
    orders.submit_order(
        sell, submitted_at=datetime(2026, 12, 15, 10, 2, tzinfo=timezone.utc)
    )
    orders.record_fill(
        sell, Decimal("10"), Decimal("120"), Decimal("1"),
        fill_timestamp=datetime(2026, 12, 15, 10, 3, tzinfo=timezone.utc),
    )

    assert processor.get_processed_fill_count() == 2
    assert len(pnl.get_closed_trades()) == 1
    assert pnl.get_closed_trades()[0].gross_pnl == Decimal("198")
    store.close()

    restored = EventStore(journal_path=path)
    restored_lots = TaxLotLedger()
    restored_cash = CashLedger(initial_balance=Decimal("100000"))
    restored_pnl = TaxAwarePnLComputer(tax_lot_ledger=restored_lots)
    restored_processor = FillProcessor(
        restored, restored_lots, restored_cash, tax_aware_pnl=restored_pnl,
        symbol_resolver=lambda sid: "REL" if sid == security_id else "",
    )
    assert len(restored.get_all_events()) == 6
    assert restored.get_order_state(buy).filled_quantity == Decimal("10")
    assert restored.get_order_state(sell).filled_quantity == Decimal("10")
    assert restored_lots.get_total_position(security_id) == Decimal("0")
    assert len(restored_lots._disposals) == 1
    # Opening-cash funding plus purchase, purchase fee, sale, and sale fee.
    assert len(restored_cash.get_transactions()) == 5
    assert restored_processor.get_processed_fill_count() == 2
    assert len(restored_pnl.get_closed_trades()) == 1
    assert restored_pnl.get_closed_trades()[0].gross_pnl == Decimal("198")
    restored.close()
