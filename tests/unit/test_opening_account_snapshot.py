"""Checksummed opening-account snapshot round trip and replay ordering."""
from copy import deepcopy
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest

from quant_next.accounting.cash_ledger import CashLedger, CashTransaction, CashTransactionType
from quant_next.accounting.loss_pools import LossPoolManager
from quant_next.accounting.opening_account_snapshot import (
    OpeningAccountSnapshot,
    OpeningAccountSnapshotError,
    create_opening_account_snapshot,
)
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.paper.trading_engine import PaperTradingEngine


AS_OF = date(2026, 12, 17)


def _source_hash():
    return sha256(b"reconciled broker and bank statement bundle").hexdigest()


def _ledgers():
    cash = CashLedger(initial_balance=Decimal("10000"))
    cash.set_as_of(AS_OF)
    cash.set_restricted_cash(Decimal("2500"), AS_OF, reference_id="margin-block-1")

    tax_lots = TaxLotLedger()
    security = uuid4()
    tax_lots.acquire(
        security,
        date(2026, 12, 1),
        Decimal("100"),
        Decimal("20"),
        acquisition_costs=Decimal("2"),
        reference_id="opening-buy-1",
    )
    disposals = tax_lots.dispose(
        security,
        date(2026, 12, 10),
        Decimal("5"),
        Decimal("90"),
        disposal_costs=Decimal("1"),
        reference_id="opening-sell-1",
    )
    loss_pools = LossPoolManager()
    loss_pools.add_loss(disposals[0], assessment_year=2027)
    return cash, tax_lots, loss_pools, security



def _resign_snapshot(payload):
    payload = deepcopy(payload)
    payload["snapshot_sha256"] = sha256(
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    return OpeningAccountSnapshot(payload)


def _snapshot():
    cash, tax_lots, loss_pools, security = _ledgers()
    payload = create_opening_account_snapshot(
        account_id="BROKER-ACCOUNT-TEST-1",
        as_of=AS_OF,
        source_id="broker-and-bank:reconciled-export",
        source_sha256=_source_hash(),
        source_grade="BROKER_RECONCILED",
        reconciliation_reference="reconciliation:fixture-001",
        reconciled_by="reviewer:finance",
        reconciled_at=datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc),
        cash_ledger=cash,
        tax_lot_ledger=tax_lots,
        loss_pool_manager=loss_pools,
        marks={security: Decimal("95")},
    )
    return OpeningAccountSnapshot(payload), cash, tax_lots, loss_pools, security


def test_opening_snapshot_round_trips_cash_lots_disposals_loss_pools_and_marks():
    snapshot, cash, tax_lots, loss_pools, security = _snapshot()
    restored_cash = CashLedger(initial_balance=Decimal("0"))
    restored_lots = TaxLotLedger()
    restored_pools = LossPoolManager()

    snapshot.restore(
        cash_ledger=restored_cash,
        tax_lot_ledger=restored_lots,
        loss_pool_manager=restored_pools,
    )

    assert restored_cash.get_position(AS_OF).settled_cash == cash.get_position(AS_OF).settled_cash
    assert restored_cash.get_position(AS_OF).restricted_cash == Decimal("2500")
    assert restored_cash.get_transactions() == cash.get_transactions()
    assert restored_cash.get_restriction_events() == cash.get_restriction_events()
    assert sum((lot.remaining_quantity for lot in restored_lots.get_lots_for_security(security)), Decimal("0")) == Decimal("15")
    assert restored_lots.get_lots_for_security(security) == tax_lots.get_lots_for_security(security)
    assert restored_lots.get_disposals() == tax_lots.get_disposals()
    assert restored_pools._pools == loss_pools._pools
    assert snapshot.opening_nav == Decimal("11425")
    assert snapshot.marks[security] == Decimal("95")
    assert restored_lots.validate_fifo_integrity() == []
    assert restored_pools.validate_integrity() == []


def test_snapshot_restores_acquisition_and_disposal_idempotency_references():
    snapshot, _, original_lots, _, security = _snapshot()
    restored_lots = TaxLotLedger()
    snapshot.restore(
        cash_ledger=CashLedger(initial_balance=Decimal("0")),
        tax_lot_ledger=restored_lots,
        loss_pool_manager=LossPoolManager(),
    )

    original_lot = original_lots.get_lots_for_security(security)[0]
    retry_lot = restored_lots.acquire(
        security,
        date(2026, 12, 1),
        Decimal("100"),
        Decimal("20"),
        acquisition_costs=Decimal("2"),
        reference_id="opening-buy-1",
    )
    assert retry_lot.lot_id == original_lot.lot_id
    retry_disposals = restored_lots.dispose(
        security,
        date(2026, 12, 10),
        Decimal("5"),
        Decimal("90"),
        disposal_costs=Decimal("1"),
        reference_id="opening-sell-1",
    )
    assert retry_disposals == original_lots.get_disposals()
    assert sum((lot.remaining_quantity for lot in restored_lots.get_lots_for_security(security)), Decimal("0")) == Decimal("15")


def test_opening_snapshot_requires_reconciliation_attestation(tmp_path):
    cash, tax_lots, loss_pools, security = _ledgers()
    base = dict(
        account_id="A",
        as_of=AS_OF,
        source_id="fixture",
        source_sha256=_source_hash(),
        source_grade="BROKER_RECONCILED",
        reconciliation_reference="reconciliation:fixture",
        reconciled_by="reviewer:finance",
        reconciled_at=datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc),
        cash_ledger=cash,
        tax_lot_ledger=tax_lots,
        loss_pool_manager=loss_pools,
        marks={security: Decimal("95")},
    )
    with pytest.raises(OpeningAccountSnapshotError, match="reconciliation_reference"):
        create_opening_account_snapshot(**{**base, "reconciliation_reference": ""})
    with pytest.raises(OpeningAccountSnapshotError, match="reconciled_by"):
        create_opening_account_snapshot(**{**base, "reconciled_by": ""})
    with pytest.raises(OpeningAccountSnapshotError, match="timezone-aware"):
        create_opening_account_snapshot(
            **{**base, "reconciled_at": datetime(2026, 12, 17, 16, 0)}
        )
    with pytest.raises(OpeningAccountSnapshotError, match="cannot precede"):
        create_opening_account_snapshot(
            **{**base, "reconciled_at": datetime(2026, 12, 16, 16, 0, tzinfo=timezone.utc)}
        )


def test_snapshot_checksum_detects_any_post_export_mutation():
    snapshot, *_ = _snapshot()
    payload = deepcopy(snapshot.payload)
    payload["marks"][0]["price"] = "999"
    with pytest.raises(OpeningAccountSnapshotError, match="checksum mismatch"):
        OpeningAccountSnapshot({**payload, "snapshot_sha256": snapshot.snapshot_sha256})


def test_snapshot_rejects_unreconciled_source_grade_and_missing_position_marks():
    cash, tax_lots, loss_pools, security = _ledgers()
    with pytest.raises(OpeningAccountSnapshotError, match="BROKER_RECONCILED"):
        create_opening_account_snapshot(
            account_id="A", as_of=AS_OF, source_id="fixture",
            source_sha256=_source_hash(), source_grade="OPERATOR_ATTESTED",
            reconciliation_reference="reconciliation:fixture",
            reconciled_by="reviewer:finance",
            reconciled_at=datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc),
            cash_ledger=cash, tax_lot_ledger=tax_lots,
            loss_pool_manager=loss_pools, marks={security: Decimal("95")},
        )
    with pytest.raises(OpeningAccountSnapshotError, match="missing marks"):
        create_opening_account_snapshot(
            account_id="A", as_of=AS_OF, source_id="fixture",
            source_sha256=_source_hash(), source_grade="BROKER_RECONCILED",
            reconciliation_reference="reconciliation:fixture",
            reconciled_by="reviewer:finance",
            reconciled_at=datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc),
            cash_ledger=cash, tax_lot_ledger=tax_lots,
            loss_pool_manager=loss_pools, marks={},
        )


def test_snapshot_restore_requires_fresh_ledgers_and_rejects_future_transactions():
    snapshot, *_ = _snapshot()
    nonempty_cash = CashLedger(initial_balance=Decimal("1"))
    with pytest.raises(OpeningAccountSnapshotError, match="empty ledgers"):
        snapshot.restore(
            cash_ledger=nonempty_cash,
            tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(),
        )

    future_cash = CashLedger(initial_balance=Decimal("10000"))
    future_cash.set_as_of(AS_OF)
    future_cash._record_transaction(
        CashTransaction(
            transaction_id=uuid4(),
            transaction_type=CashTransactionType.DEPOSIT,
            amount=Decimal("1"),
            transaction_date=date(2026, 12, 18),
            settlement_date=date(2026, 12, 18),
            description="future fixture",
            reference_id="future-fixture",
            running_balance=Decimal("10000"),
        )
    )
    with pytest.raises(OpeningAccountSnapshotError, match="after the snapshot cutoff"):
        create_opening_account_snapshot(
            account_id="A", as_of=AS_OF, source_id="fixture",
            source_sha256=_source_hash(), source_grade="BROKER_RECONCILED",
            reconciliation_reference="reconciliation:fixture",
            reconciled_by="reviewer:finance",
            reconciled_at=datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc),
            cash_ledger=future_cash, tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(), marks={},
        )


def test_paper_engine_restores_opening_snapshot_before_any_journal_replay(tmp_path):
    snapshot, *_ = _snapshot()
    engine = PaperTradingEngine(
        initial_cash=Decimal("0"),
        execution_journal_path=str(tmp_path / "paper.sqlite"),
        opening_account_snapshot=snapshot,
    )
    try:
        assert engine._current_date == AS_OF
        assert engine.portfolio.current_nav == snapshot.opening_nav
        assert engine._security_prices == snapshot.marks
        assert engine.portfolio.tax_lots.validate_fifo_integrity() == []
    finally:
        engine.close()


def test_in_memory_engine_reset_restores_opening_snapshot_not_nav_as_cash():
    snapshot, *_ = _snapshot()
    engine = PaperTradingEngine(initial_cash=Decimal("0"), opening_account_snapshot=snapshot)
    try:
        security_ids = set(engine.portfolio.get_positions())
        assert len(security_ids) == 1
        assert engine.portfolio.current_nav == snapshot.opening_nav
        engine.reset()
        assert engine._current_date == AS_OF
        assert engine._security_prices == snapshot.marks
        assert engine.portfolio.current_nav == snapshot.opening_nav
        assert set(engine.portfolio.get_positions()) == security_ids
        assert engine.portfolio.cash_ledger.get_position(AS_OF).settled_cash == snapshot.opening_cash
    finally:
        engine.close()


def test_cli_initializes_and_reports_nav_from_pinned_opening_snapshot(tmp_path, capsys):
    from argparse import Namespace
    from quant_next.bot.cli import init_paper_account, show_status

    snapshot, *_ = _snapshot()
    source_path = tmp_path / "broker-reconciled-opening.json"
    snapshot.write(source_path)
    state_dir = tmp_path / "paper-state"

    result = init_paper_account(Namespace(
        state_dir=state_dir,
        initial_cash=snapshot.opening_cash,
        opening_account_snapshot=source_path,
    ))
    assert result == 0
    initialized = json.loads(capsys.readouterr().out)
    assert initialized["opening_snapshot_sha256"] == snapshot.snapshot_sha256

    manifest = json.loads((state_dir / "runtime-manifest.json").read_text())
    assert manifest["opening_snapshot_file"] == "opening-account-snapshot.json"
    assert manifest["opening_snapshot_sha256"] == snapshot.snapshot_sha256
    assert manifest["last_completed_session"] == AS_OF.isoformat()
    assert (state_dir / "opening-account-snapshot.json").exists()

    status_code = show_status(Namespace(
        state_dir=state_dir,
        initial_cash=snapshot.opening_cash,
    ))
    status = json.loads(capsys.readouterr().out)
    assert status_code == 0
    assert status["valuation"]["status"] == "RECONSTRUCTED"
    assert status["valuation"]["as_of"] == AS_OF.isoformat()
    assert status["valuation"]["nav_inr"] == str(snapshot.opening_nav)
    assert status["valuation"]["market_snapshot_sha256"] == snapshot.snapshot_sha256
    assert status["account_health"]["status"] == "HEALTHY"


def test_cli_refuses_manifest_snapshot_checksum_mismatch(tmp_path):
    from argparse import Namespace
    from quant_next.bot.cli import _load_opening_snapshot

    snapshot, *_ = _snapshot()
    state_dir = tmp_path / "paper-state"
    state_dir.mkdir()
    snapshot.write(state_dir / "opening-account-snapshot.json")
    manifest = {
        "opening_snapshot_file": "opening-account-snapshot.json",
        "opening_snapshot_sha256": "0" * 64,
        "last_completed_session": AS_OF.isoformat(),
    }
    with pytest.raises(ValueError, match="checksum"):
        _load_opening_snapshot(state_dir, manifest, snapshot.opening_cash)


def test_snapshot_file_round_trip_is_atomic_and_hash_pinned(tmp_path):
    snapshot, *_ = _snapshot()
    path = tmp_path / "opening-account.json"
    written_hash = snapshot.write(path)
    loaded = OpeningAccountSnapshot.from_file(path)

    assert written_hash == snapshot.snapshot_sha256
    assert loaded.snapshot_sha256 == snapshot.snapshot_sha256
    assert loaded.opening_nav == snapshot.opening_nav

def test_restore_rejects_future_dated_cash_restriction_and_lot_history_even_with_valid_checksum():
    snapshot, *_ = _snapshot()

    future_cash = deepcopy(snapshot.payload)
    future_cash["cash"]["transactions"][0]["transaction_date"] = "2026-12-18"
    with pytest.raises(OpeningAccountSnapshotError, match="cash transaction occurs after"):
        _resign_snapshot(future_cash).restore(
            cash_ledger=CashLedger(initial_balance=Decimal("0")),
            tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(),
        )

    future_restriction = deepcopy(snapshot.payload)
    future_restriction["cash"]["restriction_events"][0]["effective_date"] = "2026-12-18"
    with pytest.raises(OpeningAccountSnapshotError, match="restriction event occurs after"):
        _resign_snapshot(future_restriction).restore(
            cash_ledger=CashLedger(initial_balance=Decimal("0")),
            tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(),
        )

    future_lot = deepcopy(snapshot.payload)
    future_lot["tax_lots"]["acquisition_history"][0]["acquisition_date"] = "2026-12-18"
    with pytest.raises(OpeningAccountSnapshotError, match="acquisition occurs after"):
        _resign_snapshot(future_lot).restore(
            cash_ledger=CashLedger(initial_balance=Decimal("0")),
            tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(),
        )

    future_disposal = deepcopy(snapshot.payload)
    future_disposal["tax_lots"]["disposals"][0]["disposal_date"] = "2026-12-18"
    with pytest.raises(OpeningAccountSnapshotError, match="disposal occurs after"):
        _resign_snapshot(future_disposal).restore(
            cash_ledger=CashLedger(initial_balance=Decimal("0")),
            tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(),
        )

def test_opening_snapshot_round_trip_reconciles_unsettled_payables_in_nav():
    cash, tax_lots, loss_pools, security = _ledgers()
    cash.record_purchase(
        Decimal("1000"),
        AS_OF,
        date(2026, 12, 19),
        description="unsettled opening purchase",
        reference_id="opening-unsettled-purchase",
    )
    payload = create_opening_account_snapshot(
        account_id="ACCOUNT-UNSETTLED",
        as_of=AS_OF,
        source_id="broker-and-bank:reconciled-export",
        source_sha256=_source_hash(),
        source_grade="BROKER_RECONCILED",
        reconciliation_reference="reconciliation:unsettled-001",
        reconciled_by="reviewer:finance",
        reconciled_at=datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc),
        cash_ledger=cash,
        tax_lot_ledger=tax_lots,
        loss_pool_manager=loss_pools,
        marks={security: Decimal("95")},
    )
    snapshot = OpeningAccountSnapshot(payload)
    restored_cash = CashLedger(initial_balance=Decimal("0"))
    restored_lots = TaxLotLedger()
    restored_pools = LossPoolManager()

    snapshot.restore(
        cash_ledger=restored_cash,
        tax_lot_ledger=restored_lots,
        loss_pool_manager=restored_pools,
    )

    position = restored_cash.get_position(AS_OF)
    assert position.unsettled_payables == Decimal("1000")
    assert snapshot.opening_cash == (
        position.settled_cash
        + position.unsettled_receivables
        - position.unsettled_payables
    )
    assert (
        position.settled_cash
        + position.unsettled_receivables
        - position.unsettled_payables
    ) == snapshot.opening_cash
    assert (
        position.settled_cash
        + position.unsettled_receivables
        - position.unsettled_payables
        + sum(
            (lot.remaining_quantity * snapshot.marks[lot.security_id]
             for lot in restored_lots._lots.values()),
            Decimal("0"),
        )
    ) == snapshot.opening_nav

def test_restore_rejects_incomplete_or_duplicate_acquisition_history():
    snapshot, *_ = _snapshot()

    incomplete = deepcopy(snapshot.payload)
    incomplete["tax_lots"]["acquisition_history"].pop()
    with pytest.raises(OpeningAccountSnapshotError, match="cover every tax lot"):
        _resign_snapshot(incomplete).restore(
            cash_ledger=CashLedger(initial_balance=Decimal("0")),
            tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(),
        )

    duplicate = deepcopy(snapshot.payload)
    duplicate["tax_lots"]["acquisition_history"].append(
        deepcopy(duplicate["tax_lots"]["acquisition_history"][0])
    )
    with pytest.raises(OpeningAccountSnapshotError, match="duplicate acquisition-history"):
        _resign_snapshot(duplicate).restore(
            cash_ledger=CashLedger(initial_balance=Decimal("0")),
            tax_lot_ledger=TaxLotLedger(),
            loss_pool_manager=LossPoolManager(),
        )
