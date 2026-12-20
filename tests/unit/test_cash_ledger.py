"""Unit tests for cash ledger."""

import pytest
from datetime import date
from decimal import Decimal

from quant_next.accounting.cash_ledger import (
    CashLedger, CashTransactionType, CashTransaction, CashRestrictionEvent,
)
from quant_next.core.exceptions import InsufficientFundsError


class TestCashLedger:
    """Test suite for CashLedger."""
    
    def test_initial_balance(self):
        """Test initial balance setup."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        position = ledger.get_position()
        
        assert position.settled_cash == Decimal('100000')
        assert position.available_cash == Decimal('100000')
    
    def test_deposit(self):
        """Test cash deposit."""
        ledger = CashLedger()
        
        txn = ledger.deposit(
            amount=Decimal('50000'),
            transaction_date=date(2020, 1, 1),
            settlement_date=date(2020, 1, 1),
            description="Initial deposit"
        )
        
        assert txn.amount == Decimal('50000')
        assert txn.transaction_type == CashTransactionType.DEPOSIT
        
        position = ledger.get_position()
        assert position.settled_cash == Decimal('50000')
    
    def test_withdrawal(self):
        """Test cash withdrawal."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        
        txn = ledger.withdraw(
            amount=Decimal('30000'),
            transaction_date=date(2020, 1, 1),
            settlement_date=date(2020, 1, 1)
        )
        
        assert txn.amount == Decimal('-30000')
        
        position = ledger.get_position()
        assert position.settled_cash == Decimal('70000')
    
    def test_insufficient_funds_withdrawal(self):
        """Test withdrawal with insufficient funds."""
        ledger = CashLedger(initial_balance=Decimal('10000'))
        
        with pytest.raises(InsufficientFundsError):
            ledger.withdraw(
                amount=Decimal('20000'),
                transaction_date=date(2020, 1, 1),
                settlement_date=date(2020, 1, 1)
            )
    
    def test_purchase_and_sale(self):
        """Test purchase and sale recording."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        
        # Purchase
        ledger.record_purchase(
            amount=Decimal('50000'),
            transaction_date=date(2020, 1, 1),
            settlement_date=date(2020, 1, 2)
        )
        
        # Sale
        ledger.record_sale_proceeds(
            amount=Decimal('55000'),
            transaction_date=date(2020, 1, 10),
            settlement_date=date(2020, 1, 11)
        )
        
        position = ledger.get_position()
        # After settlement: 100000 - 50000 + 55000 = 105000
        assert position.settled_cash == Decimal('105000')
    
    def test_fees_recording(self):
        """Test fee recording."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        
        ledger.record_fees(
            amount=Decimal('500'),
            transaction_date=date(2020, 1, 1),
            description="Brokerage"
        )
        
        position = ledger.get_position()
        assert position.settled_cash == Decimal('99500')
    
    def test_buying_power_with_reserve(self):
        """Test buying power calculation with reserve."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        
        # Default 1% reserve
        buying_power = ledger.get_buying_power()
        assert buying_power == Decimal('99000')
        
        # Custom reserve
        buying_power = ledger.get_buying_power(reserve_pct=Decimal('0.05'))
        assert buying_power == Decimal('95000')
    
    def test_transaction_history(self):
        """Test transaction history retrieval."""
        ledger = CashLedger()
        
        ledger.deposit(Decimal('50000'), date(2020, 1, 1), date(2020, 1, 1))
        ledger.record_purchase(Decimal('20000'), date(2020, 1, 5), date(2020, 1, 6))
        ledger.record_fees(Decimal('100'), date(2020, 1, 5))
        
        # Get all transactions
        all_txns = ledger.get_transactions()
        assert len(all_txns) == 3
        
        # Filter by date
        txns = ledger.get_transactions(start_date=date(2020, 1, 5))
        assert len(txns) == 2
        
        # Filter by type
        txns = ledger.get_transactions(transaction_type=CashTransactionType.DEPOSIT)
        assert len(txns) == 1
    
    def test_running_balance(self):
        """Test running balance maintenance."""
        ledger = CashLedger()
        
        txn1 = ledger.deposit(Decimal('10000'), date(2020, 1, 1), date(2020, 1, 1))
        txn2 = ledger.deposit(Decimal('5000'), date(2020, 1, 2), date(2020, 1, 2))
        txn3 = ledger.record_purchase(Decimal('3000'), date(2020, 1, 3), date(2020, 1, 3))
        
        assert txn1.running_balance == Decimal('10000')
        assert txn2.running_balance == Decimal('15000')
        assert txn3.running_balance == Decimal('12000')
    
    def test_reconciliation(self):
        """Test ledger reconciliation."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        
        ledger.deposit(Decimal('50000'), date(2020, 1, 1), date(2020, 1, 1))
        ledger.record_purchase(Decimal('30000'), date(2020, 1, 2), date(2020, 1, 2))
        
        # Should reconcile successfully
        assert ledger.reconcile(Decimal('120000'), date(2020, 1, 2))
        
        # Should fail with wrong amount
        assert not ledger.reconcile(Decimal('100000'), date(2020, 1, 2))
    
    def test_validate_invariants(self):
        """Test invariant validation."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        
        ledger.deposit(Decimal('50000'), date(2020, 1, 1), date(2020, 1, 1))
        
        errors = ledger.validate_invariants()
        assert len(errors) == 0


class TestCashLedgerOpeningBalance:
    """Regression tests for auditable opening capital."""

    def setup_method(self):
        """Set up test fixtures."""
        self.initial = Decimal('100000')
        self.ledger = CashLedger(initial_balance=self.initial)

    def test_opening_capital_recorded_exactly_once(self):
        """Opening balance appears as exactly one DEPOSIT transaction."""
        openings = [
            t for t in self.ledger.get_transactions()
            if t.description == "Opening balance"
        ]
        assert len(openings) == 1
        assert openings[0].transaction_type == CashTransactionType.DEPOSIT
        assert openings[0].amount == self.initial
        assert openings[0].running_balance == self.initial

    def test_opening_transaction_dates_are_date_min(self):
        """Opening transaction uses date.min for both dates."""
        opening = self.ledger.get_transactions()[0]
        assert opening.transaction_date == date.min
        assert opening.settlement_date == date.min

    def test_opening_balance_survives_position_reconstruction(self):
        """Position rebuilt purely from history retains opening capital."""
        position = self.ledger.get_position()
        assert position.settled_cash == self.initial
        assert position.available_cash == self.initial
        # Reconstruct settled cash independently from the audit trail
        reconstructed = sum(
            (t.amount for t in self.ledger.get_transactions()
             if t.settlement_date <= date.today()),
            Decimal('0')
        )
        assert reconstructed == position.settled_cash

    def test_zero_opening_balance_no_transaction(self):
        """Zero initial balance records no opening transaction."""
        ledger = CashLedger(initial_balance=Decimal('0'))
        assert ledger.get_transactions() == []
        assert ledger.get_position().settled_cash == Decimal('0')

    def test_default_constructor_no_transaction(self):
        """Default constructor records no opening transaction."""
        ledger = CashLedger()
        assert ledger.get_transactions() == []

    def test_reconciliation_includes_opening_exactly_once(self):
        """Reconciled settled balance counts opening capital once."""
        self.ledger.deposit(Decimal('50000'), date(2020, 1, 1), date(2020, 1, 1))
        self.ledger.record_purchase(Decimal('30000'), date(2020, 1, 2), date(2020, 1, 2))
        # 100000 + 50000 - 30000 = 120000 (opening counted exactly once)
        assert self.ledger.reconcile(Decimal('120000'), date(2020, 1, 2))
        # Double-counted opening would give 220000; must fail
        assert not self.ledger.reconcile(Decimal('220000'), date(2020, 1, 2))
        # Omitted opening would give 20000; must fail
        assert not self.ledger.reconcile(Decimal('20000'), date(2020, 1, 2))

    def test_opening_running_balance_chain_valid(self):
        """Running balances chain correctly from the opening transaction."""
        txn = self.ledger.deposit(Decimal('5000'), date(2020, 1, 1), date(2020, 1, 1))
        assert txn.running_balance == self.initial + Decimal('5000')
        assert self.ledger.validate_invariants() == []


class TestCashLedgerAsOf:
    """Regression tests for deterministic settlement valuation dates."""

    def setup_method(self):
        """Set up test fixtures."""
        self.ledger = CashLedger(initial_balance=Decimal('100000'))
        # Purchase settles in the (historical) future relative to 2020-01-01
        self.ledger.record_purchase(
            amount=Decimal('40000'),
            transaction_date=date(2020, 1, 1),
            settlement_date=date(2020, 1, 3)
        )
        # Sale proceeds settle later still
        self.ledger.record_sale_proceeds(
            amount=Decimal('45000'),
            transaction_date=date(2020, 1, 2),
            settlement_date=date(2020, 1, 6)
        )

    def test_historical_settlement_uses_supplied_date(self):
        """get_position(as_of=...) settles only transactions due by that date."""
        pos = self.ledger.get_position(as_of=date(2020, 1, 2))
        # Opening settled; purchase unsettled payable; sale unsettled receivable
        assert pos.settled_cash == Decimal('100000')
        assert pos.unsettled_payables == Decimal('40000')
        assert pos.unsettled_receivables == Decimal('45000')

        pos = self.ledger.get_position(as_of=date(2020, 1, 3))
        assert pos.settled_cash == Decimal('60000')
        assert pos.unsettled_payables == Decimal('0')
        assert pos.unsettled_receivables == Decimal('45000')

        pos = self.ledger.get_position(as_of=date(2020, 1, 6))
        assert pos.settled_cash == Decimal('105000')
        assert pos.unsettled_payables == Decimal('0')
        assert pos.unsettled_receivables == Decimal('0')

    def test_future_transaction_is_invisible_before_trade_date(self):
        ledger = CashLedger(initial_balance=Decimal("100000"))
        ledger.record_sale_proceeds(
            amount=Decimal("50000"),
            transaction_date=date(2020, 1, 5),
            settlement_date=date(2020, 1, 7),
        )

        before_trade = ledger.get_position(as_of=date(2020, 1, 4))
        assert before_trade.settled_cash == Decimal("100000")
        assert before_trade.unsettled_receivables == Decimal("0")
        assert before_trade.unsettled_payables == Decimal("0")

        trade_date = ledger.get_position(as_of=date(2020, 1, 5))
        assert trade_date.unsettled_receivables == Decimal("50000")

    def test_per_call_date_does_not_mutate_persistent_date(self):
        """A per-call as_of leaves the persistent clock untouched."""
        self.ledger.set_as_of(date(2020, 1, 2))
        pos = self.ledger.get_position(as_of=date(2020, 1, 6))
        assert pos.settled_cash == Decimal('105000')
        # Persistent date still 2020-01-02
        pos = self.ledger.get_position()
        assert pos.settled_cash == Decimal('100000')
        assert pos.unsettled_payables == Decimal('40000')

    def test_persistent_date_used_when_no_per_call_date(self):
        """set_as_of drives settlement when no per-call date is given."""
        self.ledger.set_as_of(date(2020, 1, 3))
        pos = self.ledger.get_position()
        assert pos.settled_cash == Decimal('60000')
        assert pos.unsettled_receivables == Decimal('45000')

    def test_constructor_as_of(self):
        """Constructor as_of configures the persistent date."""
        ledger = CashLedger(initial_balance=Decimal('100000'), as_of=date(2020, 1, 2))
        ledger.record_purchase(Decimal('40000'), date(2020, 1, 1), date(2020, 1, 3))
        pos = ledger.get_position()
        assert pos.settled_cash == Decimal('100000')
        assert pos.unsettled_payables == Decimal('40000')

    def test_today_fallback_when_nothing_configured(self):
        """date.today() is used only when neither date is supplied."""
        ledger = CashLedger(initial_balance=Decimal('100000'))
        past = date(2020, 1, 1)
        ledger.record_purchase(Decimal('40000'), past, past)
        pos = ledger.get_position()
        assert pos.settled_cash == Decimal('60000')


class TestCashLedgerReturnedTransactions:
    """All six public methods return the exact immutable recorded object."""

    def setup_method(self):
        """Set up test fixtures."""
        self.ledger = CashLedger(initial_balance=Decimal('100000'))
        self.d = date(2020, 1, 1)
        self.s = date(2020, 1, 2)

    def _assert_recorded(self, returned):
        history = self.ledger.get_transactions()
        assert history[-1] is returned
        return returned

    def test_deposit_returns_recorded_object(self):
        txn = self.ledger.deposit(Decimal('10000'), self.d, self.s)
        self._assert_recorded(txn)
        assert txn.running_balance == Decimal('110000')

    def test_withdraw_returns_recorded_object(self):
        txn = self.ledger.withdraw(Decimal('10000'), self.d, self.s)
        self._assert_recorded(txn)
        assert txn.amount == Decimal('-10000')
        assert txn.running_balance == Decimal('90000')

    def test_record_purchase_returns_recorded_object(self):
        txn = self.ledger.record_purchase(Decimal('20000'), self.d, self.s)
        self._assert_recorded(txn)
        assert txn.amount == Decimal('-20000')
        assert txn.running_balance == Decimal('80000')

    def test_record_sale_proceeds_returns_recorded_object(self):
        txn = self.ledger.record_sale_proceeds(Decimal('25000'), self.d, self.s)
        self._assert_recorded(txn)
        assert txn.running_balance == Decimal('125000')

    def test_record_fees_returns_recorded_object(self):
        txn = self.ledger.record_fees(Decimal('500'), self.d)
        self._assert_recorded(txn)
        assert txn.amount == Decimal('-500')
        assert txn.running_balance == Decimal('99500')

    def test_record_tax_payment_returns_recorded_object(self):
        txn = self.ledger.record_tax_payment(Decimal('1500'), self.d)
        self._assert_recorded(txn)
        assert txn.amount == Decimal('-1500')
        assert txn.running_balance == Decimal('98500')

    def test_sequential_running_balances_across_all_methods(self):
        """Running balances chain across all six method types."""
        expected = Decimal('100000')
        calls = [
            (self.ledger.deposit, Decimal('10000'), Decimal('10000')),
            (self.ledger.withdraw, Decimal('5000'), Decimal('-5000')),
            (self.ledger.record_purchase, Decimal('20000'), Decimal('-20000')),
            (self.ledger.record_sale_proceeds, Decimal('15000'), Decimal('15000')),
            (self.ledger.record_fees, Decimal('300'), Decimal('-300')),
            (self.ledger.record_tax_payment, Decimal('700'), Decimal('-700')),
        ]
        for method, amount, signed in calls:
            if method in (self.ledger.record_fees, self.ledger.record_tax_payment):
                txn = method(amount, self.d)
            else:
                txn = method(amount, self.d, self.s)
            expected += signed
            assert txn.amount == signed
            assert txn.running_balance == expected
            assert self.ledger.get_transactions()[-1] is txn
        assert self.ledger.validate_invariants() == []


def test_cash_ledger_rejects_non_finite_initial_and_transaction_amounts():
    with pytest.raises(ValueError, match="initial_balance must be a finite non-negative Decimal"):
        CashLedger(initial_balance=Decimal("NaN"))
    with pytest.raises(ValueError, match="initial_balance must be a finite non-negative Decimal"):
        CashLedger(initial_balance=Decimal("Infinity"))

    ledger = CashLedger()
    with pytest.raises(ValueError, match="positive finite Decimal"):
        ledger.deposit(Decimal("NaN"), date(2024, 1, 1), date(2024, 1, 1))
    with pytest.raises(ValueError, match="positive finite Decimal"):
        ledger.record_purchase(Decimal("Infinity"), date(2024, 1, 1), date(2024, 1, 2))
    assert ledger.get_transactions() == []


def test_cash_transaction_and_restriction_records_validate_types():
    with pytest.raises(ValueError, match="finite non-zero Decimal"):
        CashTransaction(
            transaction_id=__import__("uuid").uuid4(),
            transaction_type=CashTransactionType.DEPOSIT,
            amount=Decimal("NaN"),
            transaction_date=date(2024, 1, 1),
            settlement_date=date(2024, 1, 1),
            description="invalid",
        )
    with pytest.raises(TypeError, match="transaction dates"):
        CashTransaction(
            transaction_id=__import__("uuid").uuid4(),
            transaction_type=CashTransactionType.DEPOSIT,
            amount=Decimal("10"),
            transaction_date="2024-01-01",
            settlement_date=date(2024, 1, 1),
            description="invalid",
        )
    with pytest.raises(ValueError, match="restricted_cash must be a finite non-negative Decimal"):
        CashRestrictionEvent(date(2024, 1, 1), Decimal("Infinity"))


def test_cash_position_is_an_immutable_snapshot():
    ledger = CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 1, 2))
    snapshot = ledger.get_position()
    with pytest.raises(AttributeError):
        snapshot.settled_cash = Decimal("999999")
    assert ledger.get_position().settled_cash == Decimal("1000")


def test_cash_ledger_rejects_non_finite_buying_power_and_reconciliation_values():
    ledger = CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 1, 2))
    with pytest.raises(ValueError, match="reserve_pct must be a finite Decimal"):
        ledger.get_buying_power(Decimal("NaN"))
    with pytest.raises(ValueError, match="reserve_pct must be a finite Decimal"):
        ledger.get_buying_power(Decimal("Infinity"))
    with pytest.raises(ValueError, match="expected_balance must be a finite Decimal"):
        ledger.reconcile(Decimal("NaN"), date(2024, 1, 2))
    with pytest.raises(TypeError, match="as_of must be a datetime.date"):
        ledger.reconcile(Decimal("1000"), "2024-01-02")
    with pytest.raises(ValueError, match="end_date cannot precede start_date"):
        ledger.get_transactions(date(2024, 2, 1), date(2024, 1, 1))

def test_point_in_time_cash_query_does_not_inflate_current_withdrawal_capacity():
    from datetime import timedelta

    today = date(2026, 12, 17)
    ledger = CashLedger(initial_balance=Decimal("1000"), as_of=today)
    ledger.deposit(
        Decimal("1000"),
        transaction_date=today + timedelta(days=1),
        settlement_date=today + timedelta(days=1),
        reference_id="future-deposit",
    )

    assert ledger.get_position(today + timedelta(days=1)).settled_cash == Decimal("2000")
    # The future projection is read-only. It must not make tomorrow's deposit
    # spendable for a withdrawal dated today.
    with pytest.raises(InsufficientFundsError):
        ledger.withdraw(
            Decimal("1500"),
            transaction_date=today,
            settlement_date=today,
            reference_id="must-not-spend-future-cash",
        )
    assert ledger.get_position(today).settled_cash == Decimal("1000")


def test_historical_cash_query_does_not_reduce_current_withdrawal_capacity():
    today = date(2026, 12, 17)
    ledger = CashLedger(initial_balance=Decimal("1000"), as_of=today)
    ledger.deposit(
        Decimal("500"),
        transaction_date=today,
        settlement_date=today,
        reference_id="today-deposit",
    )

    historical = ledger.get_position(date(2026, 12, 16))
    assert historical.settled_cash == Decimal("1000")
    # The deposit's transaction date is after the historical cutoff, so it
    # must not leak into even the unsettled receivable projection.
    assert historical.unsettled_receivables == Decimal("0")
    ledger.withdraw(
        Decimal("1200"),
        transaction_date=today,
        settlement_date=today,
        reference_id="today-withdrawal",
    )
    assert ledger.get_position(today).settled_cash == Decimal("300")
