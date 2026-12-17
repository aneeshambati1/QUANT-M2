"""Batch 2A regression tests (D1-D8).

Every test here encodes a defect reproduction verified during the
Batch 2A red-team audit at baseline df6f4879.
"""

import pytest
import threading
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.tax_lots import TaxLotLedger, Disposal
from quant_next.accounting.loss_pools import LossPoolManager
from quant_next.accounting.nav import NAVCalculator, IncompleteValuationError
from quant_next.accounting.tax_calculator import TaxCalculator
from quant_next.core.enums import HoldingPeriod
from quant_next.core.exceptions import ExecutionError, InsufficientFundsError
from quant_next.execution.event_store import EventStore, DeliveryState
from quant_next.execution.order_manager import OrderManager
from quant_next.execution.fill_processor import FillProcessor
from quant_next.execution.accounting_guard import (
    CashAccountingGuard, AccountingReferenceConflictError
)
from quant_next.execution.events import OrderSide, OrderType, EventType
from quant_next.paper.portfolio import PaperPortfolio
from quant_next.evaluation.daily_mtm import DailyMTMCalculator


class TestD1HistoricalNAV:
    """D1: cash-side NAV must respect as_of; NO future transaction leakage."""

    def setup_method(self):
        self.cash = CashLedger(initial_balance=Decimal('100000'))
        self.tax = TaxLotLedger()
        self.sec = uuid4()
        self.nav = NAVCalculator(self.cash, self.tax)
        self.cash.record_purchase(Decimal('5000'), date(2020, 1, 1), date(2020, 1, 3))
        self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'), Decimal('100'))
        self.cash.record_sale_proceeds(Decimal('8000'), date(2020, 1, 10), date(2020, 1, 13))
        self.tax.dispose(self.sec, date(2020, 1, 10), Decimal('100'), Decimal('80'))

    def test_future_sale_not_leaked_into_historical_cash(self):
        snap = self.nav.calculate_nav(date(2020, 1, 2), {}, allow_incomplete=True, position_quantities={self.sec: Decimal("100")})
        assert snap.settled_cash == Decimal('100000')
        assert snap.unsettled_payables == Decimal('5000')
        assert snap.unsettled_receivables == Decimal('0')

    def test_sale_visible_as_receivable_only_from_its_trade_date(self):
        snap = self.nav.calculate_nav(date(2020, 1, 10), {}, allow_incomplete=True, position_quantities={})
        assert snap.unsettled_receivables == Decimal('8000')
        assert snap.settled_cash == Decimal('95000')
        later = self.nav.calculate_nav(date(2020, 1, 13), {}, allow_incomplete=True, position_quantities={})
        assert later.settled_cash == Decimal('103000')
        assert later.unsettled_receivables == Decimal('0')

    def test_settlement_boundary(self):
        snap = self.nav.calculate_nav(date(2020, 1, 3), {}, allow_incomplete=True, position_quantities={self.sec: Decimal("100")})
        assert snap.settled_cash == Decimal('95000')
        assert snap.unsettled_payables == Decimal('0')
        assert snap.unsettled_receivables == Decimal('0')

    def test_per_call_date_does_not_mutate_ledger_clock(self):
        self.nav.calculate_nav(date(2020, 1, 2), {}, allow_incomplete=True, position_quantities={self.sec: Decimal("100")})
        assert self.cash._as_of is None


class TestD2NAVIdentity:
    """D2: restricted cash counted once as asset; conservation; accruals."""

    def setup_method(self):
        self.cash = CashLedger(initial_balance=Decimal('100000'))
        self.tax = TaxLotLedger()
        self.nav = NAVCalculator(self.cash, self.tax)

    def test_restricted_cash_counted_once_as_asset(self):
        self.cash.set_restricted_cash(Decimal("20000"), date(2026, 1, 1), "test-margin-restriction")
        snap = self.nav.calculate_nav(date(2026, 1, 1), {}, position_quantities={})
        assert snap.nav == Decimal('100000')
        assert snap.available_cash == Decimal('80000')
        assert self.nav.validate_nav_components(snap) == []

    def test_full_identity_numerical_example(self):
        self.cash.set_restricted_cash(Decimal("20000"), date(2026, 1, 1), "test-margin-restriction")
        self.cash.record_sale_proceeds(Decimal('45000'), date(2026, 1, 1), date(2026, 1, 5))
        self.cash.record_purchase(Decimal('40000'), date(2026, 1, 1), date(2026, 1, 5))
        sec = uuid4()
        self.tax.acquire(sec, date(2026, 1, 1), Decimal('55'), Decimal('1000'))
        self.nav.update_accruals(Decimal('500'), Decimal('1500'), effective_date=date(2026, 1, 1))
        snap = self.nav.calculate_nav(date(2026, 1, 2), {sec: Decimal('55')}, position_quantities={sec: Decimal("1000")})
        assert snap.nav == Decimal('158000')
        assert self.nav.validate_nav_components(snap) == []

    def test_buy_side_settlement_conservation(self):
        sec = uuid4()
        self.cash.record_purchase(Decimal('5000'), date(2020, 1, 1), date(2020, 1, 3))
        self.cash.record_fees(Decimal('5'), date(2020, 1, 1))
        self.tax.acquire(sec, date(2020, 1, 1), Decimal('50'), Decimal('100'),
                         acquisition_costs=Decimal('5'))
        expected = {date(2020, 1, 1): Decimal('99995'),
                    date(2020, 1, 2): Decimal('100495'),
                    date(2020, 1, 3): Decimal('100995')}
        prices = {date(2020, 1, 1): Decimal('50'),
                  date(2020, 1, 2): Decimal('55'),
                  date(2020, 1, 3): Decimal('60')}
        for d, exp in expected.items():
            snap = self.nav.calculate_nav(d, {sec: prices[d]}, position_quantities={sec: Decimal("100")})
            assert snap.nav == exp
        s2 = self.nav.calculate_nav(date(2020, 1, 2), {sec: Decimal('60')}, position_quantities={sec: Decimal("100")})
        s3 = self.nav.calculate_nav(date(2020, 1, 3), {sec: Decimal('60')}, position_quantities={sec: Decimal("100")})
        assert s2.nav == s3.nav

    def test_sell_side_settlement_conservation(self):
        sec = uuid4()
        self.tax.acquire(sec, date(2020, 1, 1), Decimal('50'), Decimal('100'))
        self.cash.record_sale_proceeds(Decimal('6000'), date(2020, 1, 10), date(2020, 1, 13))
        self.cash.record_fees(Decimal('6'), date(2020, 1, 10))
        self.tax.dispose(sec, date(2020, 1, 10), Decimal('100'), Decimal('60'),
                         disposal_costs=Decimal('6'))
        s_trade = self.nav.calculate_nav(date(2020, 1, 10), {}, position_quantities={})
        s_settle = self.nav.calculate_nav(date(2020, 1, 13), {}, position_quantities={})
        assert s_trade.nav == s_settle.nav == Decimal('105994')

    def test_accrual_creation_and_payment_no_double_count(self):
        self.nav.update_accruals(Decimal('0'), Decimal('1000'), effective_date=date(2026, 1, 1))
        s1 = self.nav.calculate_nav(date(2026, 1, 1), {}, position_quantities={})
        assert s1.nav == Decimal('99000')
        self.cash.record_tax_payment(Decimal('1000'), date(2026, 1, 2))
        self.nav.update_accruals(Decimal('0'), Decimal('0'), effective_date=date(2026, 1, 2))
        s2 = self.nav.calculate_nav(date(2026, 1, 2), {}, position_quantities={})
        assert s2.nav == Decimal('99000')

    def test_missing_price_raises_by_default(self):
        sec = uuid4()
        self.tax.acquire(sec, date(2026, 1, 1), Decimal('50'), Decimal('10'))
        with pytest.raises(IncompleteValuationError) as ei:
            self.nav.calculate_nav(
                date(2026, 1, 1), {}, position_quantities={sec: Decimal("10")}
            )
        assert sec in ei.value.missing_securities

    def test_optional_incomplete_flagged(self):
        sec = uuid4()
        self.tax.acquire(sec, date(2026, 1, 1), Decimal('50'), Decimal('10'))
        snap = self.nav.calculate_nav(date(2026, 1, 1), {}, allow_incomplete=True, position_quantities={sec: Decimal("10")})
        assert snap.valuation_complete is False
        assert sec in snap.missing_price_securities
        errors = self.nav.validate_nav_components(snap)
        assert any("incomplete" in e.lower() for e in errors)


class TestD3Tax:
    """D3: rates by date, set-off ordering, purity, finalization."""

    def _mk(self):
        tl = TaxLotLedger(); lp = LossPoolManager()
        return tl, lp, TaxCalculator(tl, lp)

    def test_fy2023_ltcg_with_current_ltcl(self):
        tl, lp, tc = self._mk()
        sec = uuid4()
        tl.acquire(sec, date(2020, 1, 1), Decimal('100'), Decimal('4000'))
        tl.dispose(sec, date(2023, 5, 10), Decimal('3000'), Decimal('200'))
        tl.dispose(sec, date(2023, 6, 10), Decimal('1000'), Decimal('0'))
        r = tc.calculate_tax_for_period(date(2023, 4, 1), date(2024, 3, 31), 2024)
        assert r.ltcg_after_threshold == Decimal('100000')
        assert r.total_tax == Decimal('100000') * Decimal('0.10') * Decimal('1.04')

    def test_fy2023_ltcg_with_current_stcl(self):
        tl, lp, tc = self._mk()
        sec = uuid4()
        tl.acquire(sec, date(2020, 1, 1), Decimal('100'), Decimal('3000'))
        tl.acquire(sec, date(2023, 5, 1), Decimal('100'), Decimal('1000'))
        tl.dispose(sec, date(2023, 5, 10), Decimal('3000'), Decimal('200'))
        tl.dispose(sec, date(2023, 6, 10), Decimal('1000'), Decimal('0'))
        r = tc.calculate_tax_for_period(date(2023, 4, 1), date(2024, 3, 31), 2024)
        assert r.ltcg_after_threshold == Decimal('100000')
        assert r.total_tax == Decimal('10400.00')

    def test_old_stcg_rate(self):
        tl, lp, tc = self._mk()
        sec = uuid4()
        tl.acquire(sec, date(2023, 1, 1), Decimal('100'), Decimal('1000'))
        tl.dispose(sec, date(2023, 6, 1), Decimal('1000'), Decimal('150'))
        r = tc.calculate_tax_for_period(date(2023, 4, 1), date(2024, 3, 31), 2024)
        assert r.total_tax == Decimal('50000') * Decimal('0.15') * Decimal('1.04')

    def test_straddle_fy2024_25(self):
        tl, lp, tc = self._mk()
        sec = uuid4()
        tl.acquire(sec, date(2024, 1, 1), Decimal('100'), Decimal('2000'))
        tl.dispose(sec, date(2024, 7, 1), Decimal('1000'), Decimal('150'))
        tl.dispose(sec, date(2024, 8, 1), Decimal('1000'), Decimal('150'))
        r = tc.calculate_tax_for_period(date(2024, 4, 1), date(2025, 3, 31), 2025)
        expected = (Decimal('50000') * Decimal('0.15')
                    + Decimal('50000') * Decimal('0.20')) * Decimal('1.04')
        assert r.total_tax == expected

    def test_new_regime_threshold(self):
        tl, lp, tc = self._mk()
        sec = uuid4()
        tl.acquire(sec, date(2020, 1, 1), Decimal('100'), Decimal('3000'))
        tl.dispose(sec, date(2025, 1, 10), Decimal('3000'), Decimal('200'))
        r = tc.calculate_tax_for_period(date(2024, 4, 1), date(2025, 3, 31), 2025)
        assert r.ltcg_after_threshold == Decimal('175000')
        assert r.total_tax == Decimal('175000') * Decimal('0.125') * Decimal('1.04')

    def test_stt_ineligible_excluded(self):
        tl, lp, tc = self._mk()
        sec = uuid4()
        tl.acquire(sec, date(2023, 1, 1), Decimal('100'), Decimal('1000'), stt_paid=False)
        tl.dispose(sec, date(2023, 6, 1), Decimal('1000'), Decimal('150'))
        r = tc.calculate_tax_for_period(date(2023, 4, 1), date(2024, 3, 31), 2024)
        assert r.stcg_before_setoff == Decimal('0')
        assert r.total_tax == Decimal('0')

    def _bf_setup(self):
        tl, lp, tc = self._mk()
        loss = Disposal(disposal_id=uuid4(), lot_id=uuid4(),
                        disposal_date=date(2021, 6, 1), quantity=Decimal('1'),
                        proceeds_per_unit=Decimal('50000'), disposal_costs=Decimal('0'),
                        realized_gain_loss=Decimal('-50000'),
                        holding_period=HoldingPeriod.LONG_TERM)
        lp.add_loss(loss, 2022)
        sec = uuid4()
        tl.acquire(sec, date(2020, 1, 1), Decimal('100'), Decimal('2000'))
        tl.dispose(sec, date(2023, 5, 10), Decimal('2000'), Decimal('200'))
        return tl, lp, tc

    def test_period_calculation_is_pure_and_idempotent(self):
        tl, lp, tc = self._bf_setup()
        before = lp.get_pool_summary(2024)
        r1 = tc.calculate_tax_for_period(date(2023, 4, 1), date(2024, 3, 31), 2024)
        r2 = tc.calculate_tax_for_period(date(2023, 4, 1), date(2024, 3, 31), 2024)
        assert r1.total_tax == r2.total_tax
        assert lp.get_pool_summary(2024) == before

    def test_scenario_does_not_mutate_pools(self):
        tl, lp, tc = self._bf_setup()
        before = lp.get_pool_summary(2024)
        scen = [Disposal(disposal_id=uuid4(), lot_id=uuid4(),
                         disposal_date=date(2023, 6, 1), quantity=Decimal('1'),
                         proceeds_per_unit=Decimal('200000'), disposal_costs=Decimal('0'),
                         realized_gain_loss=Decimal('200000'),
                         holding_period=HoldingPeriod.LONG_TERM)]
        tc.calculate_scenario_tax(scen, 2024, existing_loss_pools=lp)
        assert lp.get_pool_summary(2024) == before

    def test_finalize_commits_once(self):
        tl, lp, tc = self._bf_setup()
        r = tc.finalize_tax_year(date(2023, 4, 1), date(2024, 3, 31), 2024)
        summary = lp.get_pool_summary(2024)
        assert summary['ltcl_utilized'] == Decimal('50000')
        with pytest.raises(ExecutionError):
            tc.finalize_tax_year(date(2023, 4, 1), date(2024, 3, 31), 2024)

    def test_ltcl_never_offsets_stcg(self):
        tl, lp, tc = self._mk()
        sec_a = uuid4()
        sec_b = uuid4()
        tl.acquire(sec_a, date(2020, 1, 1), Decimal('100'), Decimal('1000'))
        tl.dispose(sec_a, date(2023, 5, 10), Decimal('1000'), Decimal('50'))
        tl.acquire(sec_b, date(2023, 4, 1), Decimal('100'), Decimal('1000'))
        tl.dispose(sec_b, date(2023, 6, 10), Decimal('1000'), Decimal('150'))
        r = tc.calculate_tax_for_period(date(2023, 4, 1), date(2024, 3, 31), 2024)
        assert r.stcg_taxable == Decimal('50000')
        assert r.ltcl_utilized == Decimal('0')


class TestD7CostBasisConservation:
    """D7: exact cost-basis conservation at scale."""

    def setup_method(self):
        self.tl = TaxLotLedger()
        self.sec = uuid4()

    def test_million_share_full_disposal_exact(self):
        self.tl.acquire(self.sec, date(2020, 1, 1), Decimal('10.005'), Decimal('1000000'))
        d = self.tl.dispose(self.sec, date(2021, 1, 1), Decimal('1000000'), Decimal('20'))[0]
        true_pnl = Decimal('20000000') - Decimal('10.005') * 1000000
        assert d.realized_gain_loss == true_pnl

    def test_million_share_partial_then_rest_exact(self):
        self.tl.acquire(self.sec, date(2020, 1, 1), Decimal('10.005'), Decimal('1000000'))
        d1 = self.tl.dispose(self.sec, date(2021, 1, 1), Decimal('333333'), Decimal('20'))[0]
        d2 = self.tl.dispose(self.sec, date(2021, 2, 1), Decimal('666667'), Decimal('20'))[0]
        true_pnl = Decimal('20000000') - Decimal('10.005') * 1000000
        assert d1.realized_gain_loss + d2.realized_gain_loss == true_pnl

    def test_conservation_invariant_after_partials(self):
        lot = self.tl.acquire(self.sec, date(2020, 1, 1), Decimal('10.005'),
                              Decimal('1000000'), acquisition_costs=Decimal('7'))
        acq = lot.total_acquisition_cost
        self.tl.dispose(self.sec, date(2021, 1, 1), Decimal('400000'), Decimal('20'))
        after = self.tl.get_lots_for_security(self.sec)[0]
        assert acq == after.disposed_cost_basis + after.total_cost_basis

    def test_randomized_partial_sequences_conserve(self):
        import random
        rng = random.Random(42)
        for trial in range(10):
            tl = TaxLotLedger(); sec = uuid4()
            price = Decimal(str(rng.randint(1000, 99999))) / Decimal('1000')
            qty = Decimal(rng.randint(1000, 100000))
            costs = Decimal(str(rng.randint(0, 5000))) / Decimal('100')
            lot = tl.acquire(sec, date(2020, 1, 1), price, qty, acquisition_costs=costs)
            acq = lot.total_acquisition_cost
            remaining = qty
            total_realized = Decimal('0'); total_proceeds = Decimal('0'); total_costs = Decimal('0')
            while remaining > 0:
                q = Decimal(rng.randint(1, int(remaining)))
                px = Decimal(str(rng.randint(1000, 99999))) / Decimal('1000')
                c = Decimal(str(rng.randint(0, 1000))) / Decimal('100')
                ds = tl.dispose(sec, date(2021, 1, 1), q, px, disposal_costs=c)
                total_realized += sum(d.realized_gain_loss for d in ds)
                total_proceeds += q * px
                total_costs += c
                remaining -= q
            after = tl.get_lots_for_security(sec, include_disposed=True)[0]
            assert after.total_cost_basis == Decimal('0')
            assert after.disposed_cost_basis == acq
            assert total_realized == total_proceeds - acq - total_costs


class TestD5Idempotency:
    """D5: ledger-boundary references, retry safety, handler contracts."""

    def setup_method(self):
        self.store = EventStore()
        self.mgr = OrderManager(self.store)
        self.tax = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('100000'))
        self.proc = FillProcessor(self.store, self.tax, self.cash)
        self.sec = uuid4()

    def _buy(self, qty='100', px='50', fees='5'):
        oid = self.mgr.create_order(security_id=self.sec, side=OrderSide.BUY,
                                    order_type=OrderType.LIMIT,
                                    quantity=Decimal(qty), price=Decimal(px))
        self.mgr.submit_order(oid)
        self.mgr.record_fill(oid, Decimal(qty), Decimal(px), Decimal(fees))
        return oid

    def test_cash_reference_persisted_namespaced(self):
        oid = self._buy()
        ev = [e for e in self.store.get_events_for_order(oid)
              if e.event_type == EventType.FILL_RECEIVED][0]
        refs = [t.reference_id for t in self.cash.get_transactions()]
        assert f"{ev.fill_id}:purchase" in refs
        assert f"{ev.fill_id}:fees" in refs

    def test_duplicate_acquire_returns_original(self):
        lot1 = self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'),
                                Decimal('100'), reference_id="X:acq")
        lot2 = self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'),
                                Decimal('100'), reference_id="X:acq")
        assert lot1.lot_id == lot2.lot_id
        assert len(self.tax.get_lots_for_security(self.sec)) == 1

    def test_conflicting_acquire_reference_raises(self):
        from quant_next.core.exceptions import TaxLotError
        self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'),
                         Decimal('100'), reference_id="X:acq")
        with pytest.raises(TaxLotError):
            self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('51'),
                             Decimal('100'), reference_id="X:acq")

    def test_multi_lot_disposal_one_idempotent_operation(self):
        self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'), Decimal('100'))
        self.tax.acquire(self.sec, date(2020, 6, 1), Decimal('60'), Decimal('100'))
        d1 = self.tax.dispose(self.sec, date(2021, 1, 1), Decimal('150'),
                              Decimal('70'), disposal_costs=Decimal('30'),
                              reference_id="X:disp")
        d2 = self.tax.dispose(self.sec, date(2021, 1, 1), Decimal('150'),
                              Decimal('70'), disposal_costs=Decimal('30'),
                              reference_id="X:disp")
        assert [x.disposal_id for x in d1] == [x.disposal_id for x in d2]
        assert len(d1) == 2
        assert self.tax.get_total_position(self.sec) == Decimal('50')
        assert sum(x.disposal_costs for x in d1) == Decimal('30')

    def test_conflicting_disposal_reference_raises(self):
        from quant_next.core.exceptions import TaxLotError
        self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'), Decimal('100'))
        self.tax.dispose(self.sec, date(2021, 1, 1), Decimal('50'),
                         Decimal('70'), reference_id="X:disp")
        with pytest.raises(TaxLotError):
            self.tax.dispose(self.sec, date(2021, 1, 1), Decimal('50'),
                             Decimal('71'), reference_id="X:disp")

    def test_guard_duplicate_returns_original_conflict_raises(self):
        g = CashAccountingGuard(self.cash)
        fid = uuid4()
        ref = g.leg_reference(fid, "purchase")
        t1 = g.record_purchase(Decimal('100'), date(2020, 1, 1), date(2020, 1, 2),
                               "d", ref)
        t2 = g.record_purchase(Decimal('100'), date(2020, 1, 1), date(2020, 1, 2),
                               "d", ref)
        assert t1 is t2
        with pytest.raises(AccountingReferenceConflictError):
            g.record_purchase(Decimal('101'), date(2020, 1, 1), date(2020, 1, 2),
                              "d", ref)

    def test_guard_survives_recreation(self):
        g = CashAccountingGuard(self.cash)
        fid = uuid4()
        ref = g.leg_reference(fid, "fees")
        t1 = g.record_fees(Decimal('5'), date(2020, 1, 1), "d", ref)
        g2 = CashAccountingGuard(self.cash)
        t2 = g2.record_fees(Decimal('5'), date(2020, 1, 1), "d", ref)
        assert t1.transaction_id == t2.transaction_id
        assert len([t for t in self.cash.get_transactions()
                    if t.reference_id == ref]) == 1

    def test_concurrent_guards_same_ledger_no_duplicate(self):
        fid = uuid4()
        ref = CashAccountingGuard.leg_reference(fid, "purchase")
        results = []
        errors = []
        barrier = threading.Barrier(8)
        def worker():
            g = CashAccountingGuard(self.cash)
            try:
                barrier.wait(timeout=5)
                t = g.record_purchase(Decimal('100'), date(2020, 1, 1),
                                      date(2020, 1, 2), "d", ref)
                results.append(t.transaction_id)
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads: t.start()
        for t in threads: t.join(timeout=10)
        assert not errors, errors
        assert len(set(results)) == 1
        matches = [t for t in self.cash.get_transactions() if t.reference_id == ref]
        assert len(matches) == 1

    def test_sell_without_position_no_accounting_applied(self):
        oid = self.mgr.create_order(security_id=self.sec, side=OrderSide.SELL,
                                    order_type=OrderType.LIMIT,
                                    quantity=Decimal('100'), price=Decimal('60'))
        self.mgr.submit_order(oid)
        self.mgr.record_fill(oid, Decimal('100'), Decimal('60'), Decimal('6'))
        assert self.cash.get_position(as_of=date(2030, 1, 1)).settled_cash == Decimal('100000')
        assert len(self.tax.get_disposals_for_security(self.sec)) == 0
        assert self.store.has_critical_failures()

    def test_retry_after_corrected_failure_no_duplication(self):
        oid = self.mgr.create_order(security_id=self.sec, side=OrderSide.SELL,
                                    order_type=OrderType.LIMIT,
                                    quantity=Decimal('100'), price=Decimal('60'))
        self.mgr.submit_order(oid)
        self.mgr.record_fill(oid, Decimal('100'), Decimal('60'), Decimal('6'))
        assert self.store.has_critical_failures()
        self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'), Decimal('100'))
        res = self.store.retry_failed_deliveries()
        assert res == {'retried': 1, 'succeeded': 1}
        assert not self.store.has_critical_failures()
        settled = self.cash.get_position(as_of=date(2030, 1, 1)).settled_cash
        assert settled == Decimal('100000') + Decimal('6000') - Decimal('6')
        assert len(self.tax.get_disposals_for_security(self.sec)) == 1
        assert self.proc.reconcile() == []

    def test_interrupted_between_legs_replay_completes_without_duplicates(self):
        oid = self._buy()
        ev = [e for e in self.store.get_events_for_order(oid)
              if e.event_type == EventType.FILL_RECEIVED][0]
        txns_before = len(self.cash.get_transactions())
        lots_before = self.tax.get_total_position(self.sec)
        self.proc._processed_fills.clear()
        self.proc._on_fill_received(ev)
        assert len(self.cash.get_transactions()) == txns_before
        assert self.tax.get_total_position(self.sec) == lots_before
        assert self.proc.reconcile() == []

    def test_observer_failure_recorded_not_blocking(self):
        calls = []
        def bad_observer(ev): raise RuntimeError("observer bug")
        def good_observer(ev): calls.append(ev.event_id)
        self.store.register_handler(EventType.FILL_RECEIVED, bad_observer)
        self.store.register_handler(EventType.FILL_RECEIVED, good_observer)
        oid = self._buy()
        assert len(calls) == 1
        assert not self.store.has_critical_failures()
        fails = self.store.get_failed_deliveries()
        assert len(fails) == 1 and fails[0]['critical'] is False
        assert self.proc.reconcile() == []

    def test_delivery_status_tracked_per_handler(self):
        oid = self._buy()
        ev = [e for e in self.store.get_events_for_order(oid)
              if e.event_type == EventType.FILL_RECEIVED][0]
        status = self.store.get_delivery_status(ev.event_id)
        assert status[0] == DeliveryState.DELIVERED

    def test_reconcile_detects_amount_mismatch(self):
        oid = self._buy()
        ev = [e for e in self.store.get_events_for_order(oid)
              if e.event_type == EventType.FILL_RECEIVED][0]
        assert self.proc.reconcile() == []
        self.cash.record_purchase(
            amount=Decimal('9999'),
            transaction_date=ev.timestamp.date(),
            settlement_date=ev.timestamp.date(),
            description="corrupt",
            reference_id=f"{ev.fill_id}:purchase")
        problems = self.proc.reconcile()
        assert any("purchase" in p for p in problems)


class TestD4FillAccounting:
    """D4: trade dates, gross/costs separation, settlement eras."""

    def setup_method(self):
        self.store = EventStore()
        self.mgr = OrderManager(self.store)
        self.tax = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('100000'))
        self.proc = FillProcessor(self.store, self.tax, self.cash)
        self.sec = uuid4()

    def test_gross_proceeds_and_costs_separately_auditable(self):
        self.tax.acquire(self.sec, date(2020, 1, 1), Decimal('50'), Decimal('100'))
        oid = self.mgr.create_order(security_id=self.sec, side=OrderSide.SELL,
                                    order_type=OrderType.LIMIT,
                                    quantity=Decimal('100'), price=Decimal('60'))
        self.mgr.submit_order(oid)
        self.mgr.record_fill(oid, Decimal('100'), Decimal('60'), Decimal('6'))
        d = self.tax.get_disposals_for_security(self.sec)[0]
        assert d.proceeds_per_unit == Decimal('60')
        assert d.total_proceeds == Decimal('6000')
        assert d.disposal_costs == Decimal('6')
        assert d.realized_gain_loss == Decimal('6000') - Decimal('5000') - Decimal('6')

    def test_trade_date_used_for_lots_and_disposals(self):
        oid = self.mgr.create_order(security_id=self.sec, side=OrderSide.BUY,
                                    order_type=OrderType.LIMIT,
                                    quantity=Decimal('10'), price=Decimal('50'))
        self.mgr.submit_order(oid)
        self.mgr.record_fill(oid, Decimal('10'), Decimal('50'))
        lot = self.tax.get_lots_for_security(self.sec)[0]
        assert lot.acquisition_date == datetime.now(timezone.utc).date()

    def test_settlement_era_approximation(self):
        assert self.proc._calculate_settlement_date(datetime(2020, 1, 6, 10)) == date(2020, 1, 8)
        assert self.proc._calculate_settlement_date(datetime(2024, 1, 8, 10)) == date(2024, 1, 9)
        assert self.proc._calculate_settlement_date(datetime(2024, 1, 5, 10)) == date(2024, 1, 8)

    def test_configurable_settlement_cycle(self):
        proc = FillProcessor(EventStore(), TaxLotLedger(), CashLedger(),
                             settlement_cycle=lambda d: 3)
        assert proc._calculate_settlement_date(datetime(2024, 1, 8, 10)) == date(2024, 1, 11)


class TestD8PortfolioIntegration:
    """D8: end-to-end wiring, API semantics, fail-stop contract."""

    def setup_method(self):
        self.p = PaperPortfolio(initial_cash=Decimal('100000'))
        self.sec = uuid4()

    def test_available_cash_vs_buying_power(self):
        assert self.p.available_cash == Decimal('100000')
        assert self.p.get_buying_power() == Decimal('99000')

    def test_full_fill_to_ledger_path(self):
        oid = self.p.submit_order(security_id=self.sec, side='buy',
                                  quantity=Decimal('99'), price=Decimal('50'))
        assert self.p.record_fill(oid, Decimal('99'), Decimal('50'), Decimal('5')) is True
        pos = self.p.get_positions()
        assert pos[self.sec]['quantity'] == Decimal('99')
        settled = self.p.cash_ledger.get_position(as_of=date(2030, 1, 1)).settled_cash
        assert settled == Decimal('95045')
        assert self.p.reconcile_accounting() == []
        assert self.p.validate_integrity() == []

    def test_duplicate_fill_false_ledgers_unchanged(self):
        oid = self.p.submit_order(security_id=self.sec, side='buy',
                                  quantity=Decimal('10'), price=Decimal('50'))
        assert self.p.record_fill(oid, Decimal('10'), Decimal('50')) is True
        txns = self.p.cash_ledger.get_transactions()[:]
        assert self.p.record_fill(oid, Decimal('10'), Decimal('50')) is False
        assert self.p.cash_ledger.get_transactions() == txns

    def test_integrity_failure_raises_and_fail_stops(self):
        oid = self.p.submit_order(security_id=self.sec, side='sell',
                                  quantity=Decimal('10'), price=Decimal('50'))
        if oid is not None:
            with pytest.raises(ExecutionError):
                self.p.record_fill(oid, Decimal('10'), Decimal('50'))
            oid2 = self.p.submit_order(security_id=uuid4(), side='buy',
                                       quantity=Decimal('1'), price=Decimal('1'))
            if oid2 is not None:
                with pytest.raises(ExecutionError):
                    self.p.record_fill(oid2, Decimal('1'), Decimal('1'))

    def test_portfolio_retry_after_correction(self):
        oid = self.p.submit_order(security_id=self.sec, side='sell',
                                  quantity=Decimal('10'), price=Decimal('50'))
        if oid is not None:
            with pytest.raises(ExecutionError):
                self.p.record_fill(oid, Decimal('10'), Decimal('50'))
            self.p.tax_lots.acquire(self.sec, datetime.now(timezone.utc).date(),
                                    Decimal('40'), Decimal('10'))
            res = self.p.retry_failed_accounting()
            assert res['succeeded'] == 1
            assert self.p.reconcile_accounting() == []
            b = self.p.submit_order(security_id=uuid4(), side='buy',
                                    quantity=Decimal('1'), price=Decimal('1'))
            if b is not None:
                assert self.p.record_fill(b, Decimal('1'), Decimal('1')) is True

    def test_buy_sell_cycle_reconciles(self):
        b = self.p.submit_order(security_id=self.sec, side='buy',
                                quantity=Decimal('99'), price=Decimal('50'))
        self.p.record_fill(b, Decimal('99'), Decimal('50'), Decimal('5'))
        s = self.p.submit_order(security_id=self.sec, side='sell',
                                quantity=Decimal('99'), price=Decimal('60'))
        assert self.p.record_fill(s, Decimal('99'), Decimal('60'), Decimal('6')) is True
        assert self.p.get_positions() == {}
        settled = self.p.cash_ledger.get_position(as_of=date(2030, 1, 1)).settled_cash
        assert settled == Decimal('100000') - Decimal('4950') - Decimal('5') + Decimal('5940') - Decimal('6')
        assert self.p.reconcile_accounting() == []


class TestD6DailyMTM:
    """D6: None-safe formatting; consistent history."""

    def setup_method(self):
        self.cash = CashLedger(initial_balance=Decimal('100000'))
        self.tax = TaxLotLedger()
        self.mtm = DailyMTMCalculator(self.tax, self.cash,
                                      NAVCalculator(self.cash, self.tax))

    def test_first_and_second_call_succeed(self):
        r1 = self.mtm.calculate_daily_mtm(date(2020, 1, 1), {})
        assert r1.daily_return is None
        r2 = self.mtm.calculate_daily_mtm(date(2020, 1, 2), {})
        assert r2.daily_return == 0.0
        assert len(self.mtm._mtm_history) == 2

    def test_daily_mtm_rejects_duplicate_and_backdated_sessions(self):
        self.mtm.calculate_daily_mtm(date(2020, 1, 1), {})
        with pytest.raises(ValueError, match="strictly increasing and unique"):
            self.mtm.calculate_daily_mtm(date(2020, 1, 1), {})
        with pytest.raises(ValueError, match="strictly increasing and unique"):
            self.mtm.calculate_daily_mtm(date(2019, 12, 31), {})

    def test_return_arithmetic_unchanged(self):
        self.mtm.calculate_daily_mtm(date(2020, 1, 1), {})
        self.cash.deposit(Decimal('10000'), date(2020, 1, 2), date(2020, 1, 2))
        r2 = self.mtm.calculate_daily_mtm(date(2020, 1, 2), {})
        assert abs(r2.daily_return - 0.10) < 1e-9
