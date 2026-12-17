"""Cash and settlement ledger."""

from datetime import date, datetime
from decimal import Decimal
from typing import List, Dict, Optional, Tuple
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import logging

from quant_next.core.exceptions import InsufficientFundsError, SettlementError

logger = logging.getLogger(__name__)


class CashTransactionType(Enum):
    """Types of cash transactions."""
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    PURCHASE = "purchase"
    SALE_PROCEEDS = "sale_proceeds"
    DIVIDEND = "dividend"
    FEES = "fees"
    TAX_PAYMENT = "tax_payment"
    ADVANCE_TAX = "advance_tax"
    CORPORATE_ACTION = "corporate_action"
    SETTLEMENT = "settlement"


@dataclass(frozen=True)
class CashTransaction:
    """Immutable cash transaction record.
    
    Attributes:
        transaction_id: Unique identifier
        transaction_type: Type of transaction
        amount: Transaction amount (positive = inflow, negative = outflow)
        transaction_date: Date of transaction
        settlement_date: Date when funds settle
        description: Human-readable description
        reference_id: Reference to related entity (order, fill, etc.)
        running_balance: Balance after this transaction
    """
    transaction_id: UUID
    transaction_type: CashTransactionType
    amount: Decimal
    transaction_date: date
    settlement_date: date
    description: str
    reference_id: Optional[str] = None
    running_balance: Decimal = Decimal('0')

    def __post_init__(self) -> None:
        if not isinstance(self.transaction_id, UUID):
            raise TypeError("transaction_id must be a UUID")
        if not isinstance(self.transaction_type, CashTransactionType):
            raise TypeError("transaction_type must be a CashTransactionType")
        if not isinstance(self.amount, Decimal) or not self.amount.is_finite() or self.amount == 0:
            raise ValueError("cash transaction amount must be a finite non-zero Decimal")
        if type(self.transaction_date) is not date or type(self.settlement_date) is not date:
            raise TypeError("cash transaction dates must be datetime.date values")
        if self.settlement_date < self.transaction_date:
            raise ValueError("settlement_date cannot precede transaction_date")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("cash transaction description must be non-empty")
        if self.reference_id is not None and (
            not isinstance(self.reference_id, str) or not self.reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")
        if not isinstance(self.running_balance, Decimal) or not self.running_balance.is_finite():
            raise ValueError("running_balance must be a finite Decimal")


@dataclass(frozen=True)
class CashRestrictionEvent:
    """Point-in-time change to cash that is unavailable for trading.

    Restrictions affect buying power, not NAV: restricted own cash remains an
    asset. Events are effective-dated so historical NAV cannot inherit today's
    margin/collateral restriction.
    """
    effective_date: date
    restricted_cash: Decimal
    reference_id: Optional[str] = None

    def __post_init__(self) -> None:
        if type(self.effective_date) is not date:
            raise TypeError("effective_date must be a datetime.date")
        if not isinstance(self.restricted_cash, Decimal) or not self.restricted_cash.is_finite() or self.restricted_cash < 0:
            raise ValueError("restricted_cash must be a finite non-negative Decimal")
        if self.reference_id is not None and (
            not isinstance(self.reference_id, str) or not self.reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")


@dataclass(frozen=True)
class CashPosition:
    """Current cash position snapshot.
    
    Attributes:
        settled_cash: Cash available for immediate use
        unsettled_receivables: Cash incoming but not yet settled
        unsettled_payables: Cash outgoing but not yet settled
        restricted_cash: Cash restricted (margin, collateral)
        last_updated: Timestamp of last update
    """
    settled_cash: Decimal = Decimal('0')
    unsettled_receivables: Decimal = Decimal('0')
    unsettled_payables: Decimal = Decimal('0')
    restricted_cash: Decimal = Decimal('0')
    last_updated: datetime = field(default_factory=datetime.utcnow)

    def __post_init__(self) -> None:
        for name, value in (
            ("settled_cash", self.settled_cash),
            ("unsettled_receivables", self.unsettled_receivables),
            ("unsettled_payables", self.unsettled_payables),
            ("restricted_cash", self.restricted_cash),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if self.unsettled_receivables < 0:
            raise ValueError("unsettled_receivables cannot be negative")
        if self.unsettled_payables < 0:
            raise ValueError("unsettled_payables cannot be negative")
        if self.restricted_cash < 0:
            raise ValueError("restricted_cash cannot be negative")
        if not isinstance(self.last_updated, datetime):
            raise TypeError("last_updated must be a datetime")

    @property
    def total_cash(self) -> Decimal:
        """Total cash including unsettled amounts."""
        return self.settled_cash + self.unsettled_receivables
    
    @property
    def available_cash(self) -> Decimal:
        """Cash available for new purchases."""
        return self.settled_cash - self.restricted_cash
    
    @property
    def net_cash(self) -> Decimal:
        """Net cash position (settled + receivables - payables - restricted)."""
        return (
            self.settled_cash + 
            self.unsettled_receivables - 
            self.unsettled_payables - 
            self.restricted_cash
        )


class CashLedger:
    """Cash and settlement ledger with complete audit trail.
    
    Tracks all cash movements with settlement dates and maintains
    accurate buying power calculations.
    
    Key invariants:
    - All transactions are immutable once recorded
    - Running balance is maintained for audit
    - Settlement dates are respected for buying power
    - Restricted cash is tracked separately
    - Negative settled cash is not allowed (except during settlement)
    """
    
    def __init__(self, initial_balance: Decimal = Decimal('0'),
                 as_of: Optional[date] = None):
        if not isinstance(initial_balance, Decimal) or not initial_balance.is_finite() or initial_balance < 0:
            raise ValueError("initial_balance must be a finite non-negative Decimal")
        if as_of is not None and type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date or None")
        self._transactions: List[CashTransaction] = []
        self._restriction_events: List[CashRestrictionEvent] = []
        self._position = CashPosition()
        self._pending_settlements: Dict[date, Tuple[Decimal, Decimal]] = {}  # date -> (receivable, payable)
        self._as_of: Optional[date] = as_of
        
        # Record opening capital as an auditable transaction so it survives
        # position reconstruction and is included in reconciliation exactly once.
        if initial_balance != 0:
            opening = CashTransaction(
                transaction_id=uuid4(),
                transaction_type=CashTransactionType.DEPOSIT,
                amount=initial_balance,
                transaction_date=date.min,
                settlement_date=date.min,
                description="Opening balance"
            )
            self._record_transaction(opening)
    
    @property
    def as_of(self) -> Optional[date]:
        """Configured valuation date used to identify historical NAV requests."""
        return self._as_of

    def set_as_of(self, as_of: date) -> None:
        """Set the persistent valuation date used for settlement calculations.
        
        Args:
            as_of: Date to treat as 'today' when no per-call date is supplied
        """
        if type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date")
        self._as_of = as_of
    
    def set_restricted_cash(
        self,
        amount: Decimal,
        effective_date: date,
        reference_id: Optional[str] = None,
    ) -> CashRestrictionEvent:
        """Record the total restricted-cash balance effective on a date.

        The amount is a balance, not a delta. Updates must be chronological;
        repeated updates on one date are allowed and the last one wins.
        """
        if type(effective_date) is not date:
            raise TypeError("effective_date must be a datetime.date")
        if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
            raise ValueError("restricted cash must be a finite non-negative Decimal")
        if reference_id is not None and (
            not isinstance(reference_id, str) or not reference_id.strip()
        ):
            raise ValueError("reference_id must be a non-empty string or None")
        if self._restriction_events and effective_date < self._restriction_events[-1].effective_date:
            raise ValueError("cash restriction events must be recorded chronologically")

        settled_as_of = sum(
            (txn.amount for txn in self._transactions
             if txn.transaction_date <= effective_date
             and txn.settlement_date <= effective_date),
            Decimal("0"),
        )
        if amount > settled_as_of:
            raise ValueError(
                f"restricted cash {amount} exceeds settled cash {settled_as_of} "
                f"as of {effective_date}"
            )

        event = CashRestrictionEvent(
            effective_date=effective_date,
            restricted_cash=amount,
            reference_id=reference_id,
        )
        self._restriction_events.append(event)
        self._update_position()
        return event

    def get_restriction_events(self) -> List[CashRestrictionEvent]:
        """Return an immutable-history copy of recorded restriction changes."""
        return list(self._restriction_events)

    def _restricted_cash_as_of(self, as_of: date) -> Decimal:
        eligible = [
            event for event in self._restriction_events
            if event.effective_date <= as_of
        ]
        return eligible[-1].restricted_cash if eligible else Decimal("0")

    @staticmethod
    def _validate_positive_amount_and_dates(
        amount: Decimal,
        transaction_date: date,
        settlement_date: date,
        label: str,
    ) -> None:
        if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0:
            raise ValueError(f"{label} amount must be a positive finite Decimal")
        if type(transaction_date) is not date or type(settlement_date) is not date:
            raise TypeError("transaction and settlement dates must be datetime.date values")
        if settlement_date < transaction_date:
            raise ValueError("settlement_date cannot precede transaction_date")

    def deposit(self, amount: Decimal, transaction_date: date,
               settlement_date: date, description: str = "Deposit",
               reference_id: Optional[str] = None) -> CashTransaction:
        """Record a cash deposit.
        
        Args:
            amount: Deposit amount (must be positive)
            transaction_date: Date of transaction
            settlement_date: Date when funds become available
            description: Transaction description
            reference_id: Optional reference identifier
            
        Returns:
            Created transaction record
        """
        self._validate_positive_amount_and_dates(amount, transaction_date, settlement_date, "Deposit")
        
        transaction = CashTransaction(
            transaction_id=uuid4(),
            transaction_type=CashTransactionType.DEPOSIT,
            amount=amount,
            transaction_date=transaction_date,
            settlement_date=settlement_date,
            description=description,
            reference_id=reference_id
        )
        
        return self._record_transaction(transaction)
    
    def withdraw(self, amount: Decimal, transaction_date: date,
                settlement_date: date, description: str = "Withdrawal",
                reference_id: Optional[str] = None) -> CashTransaction:
        """Record a cash withdrawal.
        
        Args:
            amount: Withdrawal amount (must be positive)
            transaction_date: Date of transaction
            settlement_date: Date when funds are withdrawn
            description: Transaction description
            reference_id: Optional reference identifier
            
        Returns:
            Created transaction record
            
        Raises:
            InsufficientFundsError: If insufficient settled cash
        """
        self._validate_positive_amount_and_dates(amount, transaction_date, settlement_date, "Withdrawal")

        # Refresh against the persistent valuation clock immediately before
        # checking buying power; the cached position may be from a prior day.
        self._update_position()
        if amount > self._position.available_cash:
            raise InsufficientFundsError(
                f"Insufficient cash for withdrawal: requested {amount}, "
                f"available {self._position.available_cash}"
            )
        
        transaction = CashTransaction(
            transaction_id=uuid4(),
            transaction_type=CashTransactionType.WITHDRAWAL,
            amount=-amount,
            transaction_date=transaction_date,
            settlement_date=settlement_date,
            description=description,
            reference_id=reference_id
        )
        
        return self._record_transaction(transaction)
    
    def record_purchase(self, amount: Decimal, transaction_date: date,
                       settlement_date: date, description: str = "Purchase",
                       reference_id: Optional[str] = None) -> CashTransaction:
        """Record a purchase (cash outflow).
        
        Args:
            amount: Purchase amount (must be positive)
            transaction_date: Date of transaction
            settlement_date: Settlement date
            description: Transaction description
            reference_id: Optional reference (order/fill ID)
            
        Returns:
            Created transaction record
        """
        self._validate_positive_amount_and_dates(amount, transaction_date, settlement_date, "Purchase")
        
        transaction = CashTransaction(
            transaction_id=uuid4(),
            transaction_type=CashTransactionType.PURCHASE,
            amount=-amount,
            transaction_date=transaction_date,
            settlement_date=settlement_date,
            description=description,
            reference_id=reference_id
        )
        
        return self._record_transaction(transaction)
    
    def record_sale_proceeds(self, amount: Decimal, transaction_date: date,
                            settlement_date: date, description: str = "Sale Proceeds",
                            reference_id: Optional[str] = None) -> CashTransaction:
        """Record sale proceeds (cash inflow).
        
        Args:
            amount: Sale proceeds (must be positive)
            transaction_date: Date of transaction
            settlement_date: Settlement date
            description: Transaction description
            reference_id: Optional reference (order/fill ID)
            
        Returns:
            Created transaction record
        """
        self._validate_positive_amount_and_dates(amount, transaction_date, settlement_date, "Sale proceeds")
        
        transaction = CashTransaction(
            transaction_id=uuid4(),
            transaction_type=CashTransactionType.SALE_PROCEEDS,
            amount=amount,
            transaction_date=transaction_date,
            settlement_date=settlement_date,
            description=description,
            reference_id=reference_id
        )
        
        return self._record_transaction(transaction)
    
    def record_fees(self, amount: Decimal, transaction_date: date,
                   description: str = "Fees",
                   reference_id: Optional[str] = None) -> CashTransaction:
        """Record fees/charges (immediate cash outflow).
        
        Args:
            amount: Fee amount (must be positive)
            transaction_date: Date of charge
            description: Fee description
            reference_id: Optional reference
            
        Returns:
            Created transaction record
        """
        self._validate_positive_amount_and_dates(amount, transaction_date, transaction_date, "Fee")
        
        transaction = CashTransaction(
            transaction_id=uuid4(),
            transaction_type=CashTransactionType.FEES,
            amount=-amount,
            transaction_date=transaction_date,
            settlement_date=transaction_date,  # Fees settle immediately
            description=description,
            reference_id=reference_id
        )
        
        return self._record_transaction(transaction)
    
    def record_tax_payment(self, amount: Decimal, payment_date: date,
                          description: str = "Tax Payment",
                          reference_id: Optional[str] = None) -> CashTransaction:
        """Record tax payment.
        
        Args:
            amount: Tax amount (must be positive)
            payment_date: Date of payment
            description: Payment description
            reference_id: Optional reference
            
        Returns:
            Created transaction record
        """
        self._validate_positive_amount_and_dates(amount, payment_date, payment_date, "Tax payment")
        
        transaction = CashTransaction(
            transaction_id=uuid4(),
            transaction_type=CashTransactionType.TAX_PAYMENT,
            amount=-amount,
            transaction_date=payment_date,
            settlement_date=payment_date,
            description=description,
            reference_id=reference_id
        )
        
        return self._record_transaction(transaction)
    
    def _record_transaction(self, transaction: CashTransaction) -> CashTransaction:
        """Record a transaction, update position, and return the immutable
        transaction actually appended to history (with running balance)."""
        if not isinstance(transaction.amount, Decimal) or not transaction.amount.is_finite():
            raise ValueError("cash transaction amount must be a finite Decimal")
        if transaction.amount == 0:
            raise ValueError("cash transaction amount cannot be zero")
        if type(transaction.transaction_date) is not date or type(transaction.settlement_date) is not date:
            raise TypeError("cash transaction and settlement dates must be datetime.date values")
        if transaction.settlement_date < transaction.transaction_date:
            raise ValueError("settlement_date cannot precede transaction_date")
        # Calculate running balance
        if self._transactions:
            prev_balance = self._transactions[-1].running_balance
        else:
            prev_balance = Decimal('0')
        
        # Create transaction with running balance
        transaction_with_balance = CashTransaction(
            transaction_id=transaction.transaction_id,
            transaction_type=transaction.transaction_type,
            amount=transaction.amount,
            transaction_date=transaction.transaction_date,
            settlement_date=transaction.settlement_date,
            description=transaction.description,
            reference_id=transaction.reference_id,
            running_balance=prev_balance + transaction.amount
        )
        
        self._transactions.append(transaction_with_balance)
        
        # Update pending settlements
        if transaction.settlement_date not in self._pending_settlements:
            self._pending_settlements[transaction.settlement_date] = (Decimal('0'), Decimal('0'))
        
        receivable, payable = self._pending_settlements[transaction.settlement_date]
        if transaction.amount > 0:
            receivable += transaction.amount
        else:
            payable += abs(transaction.amount)
        
        self._pending_settlements[transaction.settlement_date] = (receivable, payable)
        
        # Update position
        self._update_position()
        
        logger.debug(
            f"Recorded {transaction.transaction_type.value}: {transaction.amount} "
            f"(balance: {transaction_with_balance.running_balance})"
        )
        
        return transaction_with_balance
    
    def _position_for_date(self, as_of: Optional[date] = None) -> CashPosition:
        """Build a cash position for a date without mutating the current cache."""
        if as_of is not None and type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date or None")
        valuation_date = (
            as_of if as_of is not None
            else self._as_of if self._as_of is not None
            else date.today()
        )
        settled = Decimal("0")
        receivables = Decimal("0")
        payables = Decimal("0")
        for txn in self._transactions:
            # A transaction is invisible before its transaction date even if
            # its settlement metadata is already present in the ledger.
            if txn.transaction_date > valuation_date:
                continue
            if txn.settlement_date <= valuation_date:
                settled += txn.amount
            elif txn.amount > 0:
                receivables += txn.amount
            else:
                payables += abs(txn.amount)
        return CashPosition(
            settled_cash=settled,
            unsettled_receivables=receivables,
            unsettled_payables=payables,
            restricted_cash=self._restricted_cash_as_of(valuation_date),
            last_updated=datetime.utcnow(),
        )

    def _update_position(self, as_of: Optional[date] = None) -> None:
        """Refresh the cached position using the persistent/current clock."""
        self._position = self._position_for_date(as_of)

    def get_position(self, as_of: Optional[date] = None) -> CashPosition:
        """Get current cash or a historical/future point-in-time cash position.

        A per-call date is a read-only projection and never overwrites the
        cached current position used by transaction authorization methods.
        """
        if as_of is None:
            self._update_position()
            return self._position
        return self._position_for_date(as_of)

    def get_buying_power(self, reserve_pct: Decimal = Decimal('0.01')) -> Decimal:
        """Calculate available buying power.
        
        Args:
            reserve_pct: Percentage to reserve (default 1%)
            
        Returns:
            Available buying power
        """
        if (
            not isinstance(reserve_pct, Decimal)
            or not reserve_pct.is_finite()
            or not Decimal("0") <= reserve_pct <= Decimal("1")
        ):
            raise ValueError("reserve_pct must be a finite Decimal in [0, 1]")
        position = self.get_position()
        available = position.available_cash
        
        # Apply reserve
        reserve = available * reserve_pct
        return max(Decimal('0'), available - reserve)
    
    def get_transactions(self, start_date: Optional[date] = None,
                        end_date: Optional[date] = None,
                        transaction_type: Optional[CashTransactionType] = None) -> List[CashTransaction]:
        """Get filtered transaction history.
        
        Args:
            start_date: Filter start date (inclusive)
            end_date: Filter end date (inclusive)
            transaction_type: Filter by type
            
        Returns:
            List of matching transactions
        """
        if start_date is not None and type(start_date) is not date:
            raise TypeError("start_date must be a datetime.date or None")
        if end_date is not None and type(end_date) is not date:
            raise TypeError("end_date must be a datetime.date or None")
        if start_date is not None and end_date is not None and end_date < start_date:
            raise ValueError("end_date cannot precede start_date")
        if transaction_type is not None and not isinstance(transaction_type, CashTransactionType):
            raise TypeError("transaction_type must be a CashTransactionType or None")
        result = []

        for txn in self._transactions:
            if start_date and txn.transaction_date < start_date:
                continue
            if end_date and txn.transaction_date > end_date:
                continue
            if transaction_type and txn.transaction_type != transaction_type:
                continue
            result.append(txn)
        
        return result
    
    def reconcile(self, expected_balance: Decimal, as_of: date) -> bool:
        """Reconcile ledger against expected balance.
        
        Args:
            expected_balance: Expected settled cash balance
            as_of: Reconciliation date
            
        Returns:
            True if reconciled, False otherwise
        """
        if not isinstance(expected_balance, Decimal) or not expected_balance.is_finite():
            raise ValueError("expected_balance must be a finite Decimal")
        if type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date")

        # Calculate settled balance as of date
        settled = Decimal('0')
        for txn in self._transactions:
            if txn.settlement_date <= as_of:
                settled += txn.amount
        
        diff = abs(settled - expected_balance)
        
        if diff > Decimal('0.01'):  # Allow small rounding differences
            logger.error(
                f"Reconciliation failed: expected {expected_balance}, "
                f"got {settled} (diff: {diff})"
            )
            return False
        
        logger.info(f"Reconciliation successful as of {as_of}")
        return True
    
    def validate_invariants(self) -> List[str]:
        """Validate ledger invariants.
        
        Returns:
            List of validation errors (empty if valid)
        """
        errors = []
        
        # Check running balance consistency
        running = Decimal('0')
        for i, txn in enumerate(self._transactions):
            running += txn.amount
            if abs(running - txn.running_balance) > Decimal('0.0001'):
                errors.append(
                    f"Transaction {i}: Running balance mismatch. "
                    f"Expected {running}, recorded {txn.running_balance}"
                )
        
        # Check for negative settled cash (excluding normal settlement flows)
        position = self.get_position()
        if position.settled_cash < -Decimal('0.01'):
            errors.append(
                f"Negative settled cash: {position.settled_cash}"
            )
        
        return errors
