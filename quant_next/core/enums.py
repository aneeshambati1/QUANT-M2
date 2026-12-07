"""Enumerations for QUANT-NEXT."""

from enum import Enum, auto

class SecurityType(Enum):
    """Types of securities."""
    EQUITY = "equity"
    ETF = "etf"
    FUTURES = "futures"
    OPTIONS = "options"
    BOND = "bond"
    MUTUAL_FUND = "mutual_fund"

class Exchange(Enum):
    """Indian stock exchanges."""
    NSE = "NSE"
    BSE = "BSE"

class OrderSide(Enum):
    """Order direction."""
    BUY = "buy"
    SELL = "sell"

class OrderType(Enum):
    """Order types."""
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"

class OrderStatus(Enum):
    """Order lifecycle states."""
    PENDING = "pending"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"

class FillStatus(Enum):
    """Fill processing states."""
    PENDING = "pending"
    CONFIRMED = "confirmed"
    SETTLED = "settled"
    FAILED = "failed"

class CorporateActionType(Enum):
    """Types of corporate actions."""
    SPLIT = "split"
    BONUS = "bonus"
    DIVIDEND = "dividend"
    RIGHTS = "rights"
    MERGER = "merger"
    DEMERGER = "demerger"
    BUYBACK = "buyback"
    DELISTING = "delisting"

class TaxLotMethod(Enum):
    """Tax lot identification methods."""
    FIFO = "first_in_first_out"
    SPECIFIC = "specific_identification"

class HoldingPeriod(Enum):
    """Holding period classifications for tax purposes."""
    SHORT_TERM = "short_term"  # ≤ 12 months
    LONG_TERM = "long_term"    # > 12 months

class RiskLevel(Enum):
    """Risk assessment levels."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

class DataQualityStatus(Enum):
    """Data quality assessment."""
    VALID = "valid"
    SUSPECT = "suspect"
    INVALID = "invalid"
    MISSING = "missing"
    STALE = "stale"

class ResearchStatus(Enum):
    """Research hypothesis status."""
    PROPOSED = "proposed"
    TESTING = "testing"
    VALIDATED = "validated"
    REJECTED = "rejected"
    DEPRECATED = "deprecated"

class MechanismEligibility(Enum):
    """Mechanism eligibility status."""
    UNPROVEN = "unproven"
    CANDIDATE = "candidate"
    APPROVED = "approved"
    SUSPENDED = "suspended"
    RETIRED = "retired"
