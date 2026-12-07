"""Unit tests for cash ledger."""

import pytest
from datetime import date
from decimal import Decimal

from quant_next.accounting.cash_ledger import CashLedger, CashTransactionType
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
