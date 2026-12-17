"""Tests for TaxLotLedger (existing suite, updated for calendar-month HP)."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_lots import TaxLotLedger, TaxLot, Disposal
from quant_next.core.enums import HoldingPeriod, TaxLotMethod
from quant_next.core.exceptions import TaxLotError, InsufficientFundsError


class TestTaxLotLedger:
    def test_acquire_creates_lot(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        lot = ledger.acquire(security_id, date(2024, 1, 15), Decimal('100'), Decimal('50'))
        assert lot.security_id == security_id
        assert lot.acquisition_date == date(2024, 1, 15)
        assert lot.acquisition_price == Decimal('100')
        assert lot.quantity == Decimal('50')
        assert lot.remaining_quantity == Decimal('50')
        assert lot.fifo_rank == 1

    def test_fifo_ordering(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        lot1 = ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('100'))
        lot2 = ledger.acquire(security_id, date(2024, 2, 1), Decimal('110'), Decimal('50'))
        lot3 = ledger.acquire(security_id, date(2024, 3, 1), Decimal('120'), Decimal('75'))
        lots = ledger.get_lots_for_security(security_id)
        assert len(lots) == 3
        assert lots[0].lot_id == lot1.lot_id
        assert lots[1].lot_id == lot2.lot_id
        assert lots[2].lot_id == lot3.lot_id

    def test_holding_period_classification(self):
        """Calendar-month rule: 12 months exactly = STCG, 12mo+1d holding = LTCG."""
        ledger = TaxLotLedger()
        security_id = uuid4()

        # Acquired 2020-01-01, disposed 2021-01-02
        # Holding = 2020-01-01 through 2021-01-01 = exactly 12 months -> STCG
        ledger.acquire(security_id, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        disposals = ledger.dispose(security_id, date(2021, 1, 2), Decimal('50'), Decimal('130'))
        assert len(disposals) == 1
        assert disposals[0].holding_period == HoldingPeriod.SHORT_TERM

        # Acquired 2020-01-01, disposed 2021-01-03
        # Holding = 2020-01-01 through 2021-01-02 = 12mo + 1d -> LTCG
        security_id2 = uuid4()
        ledger.acquire(security_id2, date(2020, 1, 1), Decimal('100'), Decimal('100'))
        disposals2 = ledger.dispose(security_id2, date(2021, 1, 3), Decimal('50'), Decimal('130'))
        assert len(disposals2) == 1
        assert disposals2[0].holding_period == HoldingPeriod.LONG_TERM

    def test_insufficient_quantity_error(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('50'))
        with pytest.raises(InsufficientFundsError):
            ledger.dispose(security_id, date(2024, 6, 1), Decimal('100'), Decimal('120'))

    def test_cost_basis_calculation(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('10'),
                       acquisition_costs=Decimal('50'))
        cost = ledger.get_cost_basis(security_id)
        assert cost == Decimal('1050')
        avg = ledger.get_average_cost(security_id)
        assert avg == Decimal('105.00')

    def test_realized_gain_loss_calculation(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('10'))
        disposals = ledger.dispose(security_id, date(2024, 6, 1), Decimal('5'), Decimal('150'))
        assert len(disposals) == 1
        assert disposals[0].realized_gain_loss == Decimal('250.00')

    def test_get_realized_gains_losses(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('20'))
        ledger.dispose(security_id, date(2024, 6, 1), Decimal('10'), Decimal('150'))
        ledger.dispose(security_id, date(2025, 6, 1), Decimal('10'), Decimal('80'))
        gains = ledger.get_realized_gains_losses(security_id)
        assert gains['short_term_gain'] == Decimal('500.00')
        assert gains['long_term_loss'] == Decimal('200.00')

    def test_validate_fifo_integrity(self):
        ledger = TaxLotLedger()
        security_id = uuid4()
        ledger.acquire(security_id, date(2024, 1, 1), Decimal('100'), Decimal('50'))
        ledger.acquire(security_id, date(2024, 2, 1), Decimal('110'), Decimal('30'))
        errors = ledger.validate_fifo_integrity()
        assert len(errors) == 0


class TestDemergerCostBasisAllocation:
    def test_explicit_demerger_splits_remaining_basis_between_parent_and_child(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(
            parent, date(2020, 1, 1), Decimal("100"), Decimal("10"),
            acquisition_costs=Decimal("50"), reference_id="parent-lot",
        )

        children = ledger.apply_demerger(
            action_id="demerger-2024-01",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=2,
            child_cost_allocation_pct=Decimal("0.30"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=False,
            eligible_source_lot_ids=[source.lot_id],
            source_id="official-scheme-circular",
            source_sha256="a" * 64,
        )

        parent_lot = ledger._lots[source.lot_id]
        child_lot = children[0]
        assert parent_lot.remaining_quantity == Decimal("10")
        assert parent_lot.total_cost_basis == Decimal("735")
        assert child_lot.remaining_quantity == Decimal("5")
        assert child_lot.total_cost_basis == Decimal("315")
        assert ledger.get_cost_basis(parent) + ledger.get_cost_basis(child) == Decimal("1050")
        assert ledger.validate_fifo_integrity() == []

    def test_demerger_preserves_prior_disposal_basis_and_allocates_remaining_basis_only(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2020, 1, 1), Decimal("100"), Decimal("10"))
        disposals = ledger.dispose(
            parent, date(2024, 1, 2), Decimal("4"), Decimal("120")
        )
        prior_disposed_basis = disposals[0].cost_basis
        assert prior_disposed_basis == Decimal("400.00")

        children = ledger.apply_demerger(
            action_id="demerger-partial",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=1,
            child_cost_allocation_pct=Decimal("0.40"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=True,
            eligible_source_lot_ids=[source.lot_id],
            source_id="verified-circular",
            source_sha256="b" * 64,
        )

        parent_lot = ledger._lots[source.lot_id]
        child_lot = children[0]
        assert parent_lot.disposed_cost_basis == prior_disposed_basis
        assert parent_lot.total_cost_basis == Decimal("360")
        assert child_lot.total_cost_basis == Decimal("240")
        assert ledger.validate_fifo_integrity() == []

    def test_demerger_is_idempotent_and_conflicting_replay_is_rejected(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2020, 1, 1), Decimal("100"), Decimal("10"))
        kwargs = dict(
            action_id="demerger-idempotent",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=2,
            child_cost_allocation_pct=Decimal("0.25"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=False,
            eligible_source_lot_ids=[source.lot_id],
            source_id="verified-circular",
            source_sha256="c" * 64,
        )
        first = ledger.apply_demerger(**kwargs)
        retry = ledger.apply_demerger(**kwargs)
        assert [lot.lot_id for lot in retry] == [lot.lot_id for lot in first]
        assert len(ledger.get_lots_for_security(child)) == 1
        with pytest.raises(TaxLotError, match="different payload"):
            ledger.apply_demerger(
                **{**kwargs, "child_cost_allocation_pct": Decimal("0.30")}
            )

    def test_demerger_requires_explicit_source_hash_and_entitled_source_lots(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2020, 1, 1), Decimal("100"), Decimal("10"))
        kwargs = dict(
            action_id="demerger-evidence",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=1,
            child_cost_allocation_pct=Decimal("0.25"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=False,
            eligible_source_lot_ids=[source.lot_id],
            source_id="official-circular",
            source_sha256="not-a-hash",
        )
        with pytest.raises(TaxLotError, match="SHA-256"):
            ledger.apply_demerger(**kwargs)
        with pytest.raises(TaxLotError, match="explicitly supplied"):
            ledger.apply_demerger(
                **{**kwargs, "action_id":"demerger-no-lots", "source_sha256":"d"*64,
                   "eligible_source_lot_ids":[]}
            )

    def test_demerger_refuses_lots_acquired_on_or_after_effective_date(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2024, 6, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError, match="not acquired before"):
            ledger.apply_demerger(
                action_id="demerger-after-date",
                source_security_id=parent,
                successor_security_id=child,
                effective_date=date(2024, 6, 1),
                ratio_numerator=1,
                ratio_denominator=1,
                child_cost_allocation_pct=Decimal("0.25"),
                child_acquisition_date=date(2024, 6, 1),
                child_stt_paid=False,
                eligible_source_lot_ids=[source.lot_id],
                source_id="official-circular",
                source_sha256="e" * 64,
            )

    def test_demerger_reference_snapshot_restores_idempotency_after_restart(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2020, 1, 1), Decimal("100"), Decimal("10"))
        kwargs = dict(
            action_id="demerger-restore",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=2,
            child_cost_allocation_pct=Decimal("0.25"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=False,
            eligible_source_lot_ids=[source.lot_id],
            source_id="official-circular",
            source_sha256="f" * 64,
        )
        created = ledger.apply_demerger(**kwargs)
        snapshot = ledger.demerger_action_references()

        restored = TaxLotLedger()
        restored._lots = dict(ledger._lots)
        restored._fifo_counters = dict(ledger._fifo_counters)
        restored.restore_demerger_action_references(snapshot)
        retry = restored.apply_demerger(**kwargs)
        assert [lot.lot_id for lot in retry] == [lot.lot_id for lot in created]
        assert restored.has_corporate_action("demerger-restore")


    def test_partial_sales_after_demerger_use_remaining_allocated_unit_basis(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2020, 1, 1), Decimal("100"), Decimal("10"))
        ledger.dispose(parent, date(2024, 1, 2), Decimal("4"), Decimal("120"))

        child_lots = ledger.apply_demerger(
            action_id="demerger-subsequent-sale",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=1,
            child_cost_allocation_pct=Decimal("0.40"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=True,
            eligible_source_lot_ids=[source.lot_id],
            source_id="official-circular",
            source_sha256="9" * 64,
        )

        parent_sale = ledger.dispose(parent, date(2024, 7, 1), Decimal("3"), Decimal("100"))
        child_sale = ledger.dispose(child, date(2024, 7, 1), Decimal("3"), Decimal("100"))

        assert parent_sale[0].cost_basis == Decimal("180.00")
        assert child_sale[0].cost_basis == Decimal("120.00")
        assert ledger.get_cost_basis(parent) == Decimal("180")
        assert ledger.get_cost_basis(child) == Decimal("120")
        assert ledger.validate_fifo_integrity() == []


    def test_split_and_demerger_cannot_reuse_the_same_corporate_action_id(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2020, 1, 1), Decimal("100"), Decimal("10"))
        ledger.apply_demerger(
            action_id="globally-unique-action-id",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=1,
            child_cost_allocation_pct=Decimal("0.25"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=False,
            eligible_source_lot_ids=[source.lot_id],
            source_id="official-circular",
            source_sha256="1" * 64,
        )

        with pytest.raises(TaxLotError, match="already registered as a demerger"):
            ledger.adjust_for_split(parent, 2, 1, action_id="globally-unique-action-id")

    def test_split_restore_cannot_overwrite_a_demerger_action_id(self):
        ledger = TaxLotLedger()
        parent, child = uuid4(), uuid4()
        source = ledger.acquire(parent, date(2020, 1, 1), Decimal("100"), Decimal("10"))
        ledger.apply_demerger(
            action_id="restore-collision",
            source_security_id=parent,
            successor_security_id=child,
            effective_date=date(2024, 6, 1),
            ratio_numerator=1,
            ratio_denominator=1,
            child_cost_allocation_pct=Decimal("0.25"),
            child_acquisition_date=date(2024, 6, 1),
            child_stt_paid=False,
            eligible_source_lot_ids=[source.lot_id],
            source_id="official-circular",
            source_sha256="2" * 64,
        )
        with pytest.raises(TaxLotError, match="already registered as a demerger"):
            ledger.restore_applied_corporate_actions({
                "restore-collision": {
                    "security_id": str(parent),
                    "ratio_numerator": 2,
                    "ratio_denominator": 1,
                    "lots_adjusted": 1,
                }
            })


def test_tax_lot_and_disposal_records_reject_non_finite_financial_fields():
    from dataclasses import replace

    ledger = TaxLotLedger()
    security_id = uuid4()
    lot = ledger.acquire(
        security_id, date(2024, 1, 1), Decimal("100"), Decimal("10")
    )
    with pytest.raises(ValueError, match="split_factor must be a finite Decimal"):
        replace(lot, split_factor=Decimal("NaN"))
    with pytest.raises(ValueError, match="remaining_quantity cannot exceed quantity"):
        replace(lot, remaining_quantity=Decimal("11"))

    disposal = Disposal(
        disposal_id=uuid4(),
        lot_id=lot.lot_id,
        disposal_date=date(2024, 7, 1),
        quantity=Decimal("1"),
        proceeds_per_unit=Decimal("90"),
        disposal_costs=Decimal("0"),
        realized_gain_loss=Decimal("-10"),
        holding_period=HoldingPeriod.SHORT_TERM,
    )
    assert disposal.realized_gain_loss == Decimal("-10")
    with pytest.raises(ValueError, match="split_factor_at_disposal must be a finite Decimal"):
        replace(disposal, split_factor_at_disposal=Decimal("Infinity"))


def test_tax_lot_ledger_rejects_non_finite_acquisition_and_disposal_values():
    ledger = TaxLotLedger()
    security_id = uuid4()
    with pytest.raises(TaxLotError, match="price must be a finite Decimal"):
        ledger.acquire(security_id, date(2024, 1, 1), Decimal("NaN"), Decimal("10"))
    with pytest.raises(TaxLotError, match="quantity must be a finite Decimal"):
        ledger.acquire(security_id, date(2024, 1, 1), Decimal("100"), Decimal("Infinity"))
    assert ledger.get_lots_for_security(security_id) == []

    lot = ledger.acquire(
        security_id, date(2024, 1, 1), Decimal("100"), Decimal("10")
    )
    with pytest.raises(TaxLotError, match="proceeds_per_unit must be a finite Decimal"):
        ledger.dispose(security_id, date(2024, 7, 1), Decimal("1"), Decimal("NaN"))
    with pytest.raises(TaxLotError, match="disposal_costs must be a finite Decimal"):
        ledger.dispose(
            security_id, date(2024, 7, 1), Decimal("1"),
            Decimal("110"), Decimal("Infinity"),
        )
    assert ledger.get_total_position(security_id) == Decimal("10")
