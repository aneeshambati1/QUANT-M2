"""Restart-recovery tests for the operational paper trading engine."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.paper.broker import PaperBrokerConfig
from quant_next.paper.trading_engine import PaperTradingEngine

IST = timezone(timedelta(hours=5, minutes=30))


def _broker_config():
    return PaperBrokerConfig(
        base_spread_bps=Decimal("0"),
        spread_vol_multiplier=Decimal("0"),
        base_slippage_bps=Decimal("0"),
        slippage_uncertainty_bps=Decimal("0"),
        impact_coefficient=Decimal("0"),
        limit_fill_probability=Decimal("1"),
        market_fill_probability=Decimal("1"),
        partial_fill_probability=Decimal("0"),
        circuit_lock_probability=Decimal("0"),
        brokerage_rate=Decimal("0"),
        min_brokerage=Decimal("0"),
        random_seed=7,
    )


def test_submitted_order_runtime_is_restored_and_fills_after_restart(tmp_path, request):
    journal_path = str(tmp_path / "paper-execution.sqlite")
    security_id = uuid4()
    signal_session = date(2025, 1, 3)
    fill_session = date(2025, 1, 6)
    initial_cash = Decimal("1000000")

    first = PaperTradingEngine(
        initial_cash=initial_cash,
        broker_config=_broker_config(),
        execution_journal_path=journal_path,
    )
    request.addfinalizer(first.close)
    first.update_market_data(
        signal_session,
        {security_id: Decimal("100")},
        {security_id: 100000},
        {security_id: Decimal("0.02")},
        {security_id: "NSE"},
    )
    order_id = first.submit_order(
        security_id=security_id,
        side="buy",
        quantity=Decimal("1"),
        price=Decimal("100.05"),
        order_type="limit",
    )
    assert order_id is not None

    submitted_events = [
        event for event in first.portfolio.event_store.get_all_events()
        if event.event_type.value == "order_submitted"
    ]
    assert len(submitted_events) == 1
    assert submitted_events[0].timestamp.date() == signal_session
    assert submitted_events[0].timestamp.utcoffset() == timedelta(hours=5, minutes=30)

    # New process: the event journal rebuilds accounting state; the engine
    # must also restore order fill eligibility, risk authorization and limit.
    resumed = PaperTradingEngine(
        initial_cash=initial_cash,
        broker_config=_broker_config(),
        execution_journal_path=journal_path,
    )
    request.addfinalizer(resumed.close)
    active = resumed.portfolio.order_manager.get_active_orders()
    assert len(active) == 1
    assert active[0].order_id == order_id
    assert resumed._order_submission_dates[order_id] == signal_session
    assert resumed.portfolio._authorized_order_quantities[order_id] == Decimal("1")
    assert resumed.portfolio.get_order_limit_price(order_id) == Decimal("100.05")
    assert resumed._total_orders == 1
    assert resumed._current_date == signal_session

    resumed.update_market_data(
        fill_session,
        {security_id: Decimal("100")},
        {security_id: 100000},
        {security_id: Decimal("0.02")},
        {security_id: "NSE"},
    )
    daily_result = resumed.process_day()

    assert daily_result.orders_filled == 1
    assert resumed.portfolio.order_manager.get_order(order_id).status.value == "filled"
    assert resumed.portfolio.get_positions()[security_id]["quantity"] == Decimal("1")

    # A second restart must replay the accepted fill exactly once into cash
    # and tax lots, and must not resurrect a terminal order.
    recovered_again = PaperTradingEngine(
        initial_cash=initial_cash,
        broker_config=_broker_config(),
        execution_journal_path=journal_path,
    )
    request.addfinalizer(recovered_again.close)
    assert recovered_again.portfolio.tax_lots.get_total_position(security_id) == Decimal("1")
    assert recovered_again._total_orders == 1
    assert recovered_again._total_fills == 1
    assert recovered_again.portfolio.order_manager.get_active_orders() == []
    assert recovered_again.portfolio.reconcile_accounting() == []


def test_save_state_writes_atomic_checksummed_status_not_restorable_account_snapshot(tmp_path):
    import hashlib
    import json

    engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
    target = tmp_path / "nested" / "paper-status.json"
    engine.save_state(str(target))

    record = json.loads(target.read_text(encoding="utf-8"))
    payload = record["payload"]
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=str,
    )
    assert record["sha256"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert payload["artifact_type"] == "operator_status_report"
    assert payload["restorable_account_state"] is False
    assert any("not a complete account backup" in item for item in payload["limitations"])


def test_engine_close_checkpoints_and_reopens_execution_journal(tmp_path):
    from quant_next.core.exceptions import ExecutionError

    journal = str(tmp_path / "paper-close.sqlite")
    sid = uuid4()
    engine = PaperTradingEngine(
        initial_cash=Decimal("1000000"), execution_journal_path=journal
    )
    engine.update_market_data(
        date(2025, 1, 3), {sid: Decimal("100")},
        {sid: 100000}, {sid: Decimal("0.02")}, {sid: "NSE"},
    )
    order_id = engine.submit_order(
        security_id=sid, side="buy", quantity=Decimal("1"), price=Decimal("100.05")
    )
    assert order_id is not None
    event = engine.portfolio.event_store.get_all_events()[0]
    engine.close()
    assert engine.portfolio.event_store._closed
    with pytest.raises(ExecutionError, match="closed"):
        engine.portfolio.event_store.append(event)

    resumed = PaperTradingEngine(
        initial_cash=Decimal("1000000"), execution_journal_path=journal
    )
    assert resumed.portfolio.order_manager.get_order(order_id) is not None
    assert resumed._current_date == date(2025, 1, 3)
    resumed.close()


def test_save_state_rejects_empty_path():
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
    with pytest.raises(ValueError, match="filepath must be a non-empty string"):
        engine.save_state("")


def test_market_snapshot_is_immutable_checksummed_and_survives_restart(tmp_path):
    from uuid import uuid4

    journal = str(tmp_path / "market-marks.sqlite")
    instrument = uuid4()
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"), execution_journal_path=journal)
    digest = engine.portfolio.event_store.save_market_snapshot(
        date(2025, 1, 3), "bundle-abc", "provider-snapshot-123",
        {instrument: Decimal("123.45")},
    )
    loaded = engine.portfolio.event_store.get_market_snapshot(date(2025, 1, 3))
    assert loaded["content_hash"] == digest
    assert loaded["prices"] == {instrument: Decimal("123.45")}
    with pytest.raises(ValueError, match="immutable market snapshot"):
        engine.portfolio.event_store.save_market_snapshot(
            date(2025, 1, 3), "bundle-different", "provider-snapshot-123",
            {instrument: Decimal("123.46")},
        )
    engine.close()

    resumed = PaperTradingEngine(initial_cash=Decimal("1000000"), execution_journal_path=journal)
    restored = resumed.portfolio.event_store.get_market_snapshot(date(2025, 1, 3))
    assert restored["snapshot_id"] == "bundle-abc"
    assert restored["prices"][instrument] == Decimal("123.45")
    resumed.close()


def test_market_snapshot_rejects_missing_or_invalid_marks(tmp_path):
    from uuid import uuid4
    journal = str(tmp_path / "market-invalid.sqlite")
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"), execution_journal_path=journal)
    with pytest.raises(ValueError, match="non-empty price map"):
        engine.portfolio.event_store.save_market_snapshot(date(2025, 1, 3), "bundle", "source", {})
    with pytest.raises(ValueError, match="positive finite"):
        engine.portfolio.event_store.save_market_snapshot(
            date(2025, 1, 3), "bundle", "source", {uuid4(): Decimal("NaN")}
        )
    engine.close()


def test_restarted_paper_account_reconstructs_nav_with_open_position_marks(tmp_path, capsys):
    import json
    from argparse import Namespace
    from quant_next.bot.cli import _manifest_paths, _write_json_atomic, show_status

    initial_cash = Decimal("1000000")
    journal_path = str(tmp_path / "paper-execution.sqlite")
    security_id = uuid4()
    first = PaperTradingEngine(
        initial_cash=initial_cash,
        broker_config=_broker_config(),
        execution_journal_path=journal_path,
    )
    first.update_market_data(
        date(2025, 1, 3), {security_id: Decimal("100")},
        {security_id: 100000}, {security_id: Decimal("0.02")}, {security_id: "NSE"},
    )
    order_id = first.submit_order(
        security_id=security_id, side="buy", quantity=Decimal("10"),
        price=Decimal("130"), order_type="limit",
    )
    assert order_id is not None
    first.close()

    second = PaperTradingEngine(
        initial_cash=initial_cash,
        broker_config=_broker_config(),
        execution_journal_path=journal_path,
    )
    second.update_market_data(
        date(2025, 1, 6), {security_id: Decimal("125.50")},
        {security_id: 100000}, {security_id: Decimal("0.02")}, {security_id: "NSE"},
        market_snapshot_id="normalized-paper-bundle-sha256",
        market_provenance_ref="test-fixture-source-snapshot",
    )
    result = second.process_day()
    assert result.orders_filled == 1
    assert second.portfolio.get_positions()[security_id]["quantity"] == Decimal("10")
    second.close()

    _, manifest_path = _manifest_paths(tmp_path)
    _write_json_atomic(manifest_path, {
        "schema_version": 1,
        "initial_cash": str(initial_cash),
        "last_completed_session": "2025-01-06",
        "session_attempt": {"session_date": "2025-01-06", "state": "completed"},
    })
    rc = show_status(Namespace(
        state_dir=tmp_path, initial_cash=initial_cash,
    ))
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["valuation"]["status"] == "RECONSTRUCTED"
    assert Decimal(payload["valuation"]["nav_inr"]) == Decimal("999998.12")
    assert payload["valuation"]["marked_holdings"] == 1
    assert payload["valuation"]["market_snapshot_id"] == "normalized-paper-bundle-sha256"
