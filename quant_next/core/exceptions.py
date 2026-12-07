"""Custom exceptions for QUANT-NEXT."""

from typing import Optional, Dict, Any

class QuantNextError(Exception):
    """Base exception for all QUANT-NEXT errors."""
    
    def __init__(self, message: str, error_code: Optional[str] = None, 
                 details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.details = details or {}
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert exception to dictionary for logging."""
        return {
            'error_code': self.error_code,
            'message': self.message,
            'details': self.details
        }

class DataError(QuantNextError):
    """Base exception for data-related errors."""
    pass

class PointInTimeError(DataError):
    """Error related to point-in-time data integrity."""
    pass

class LookAheadError(PointInTimeError):
    """Attempted to use future information in historical context."""
    pass

class DataQualityError(DataError):
    """Data failed quality checks."""
    pass

class SecurityNotFoundError(DataError):
    """Security not found in master."""
    pass

class CorporateActionError(DataError):
    """Error processing corporate actions."""
    pass

class AccountingError(QuantNextError):
    """Base exception for accounting errors."""
    pass

class TaxLotError(AccountingError):
    """Error in tax lot management."""
    pass

class LossPoolError(AccountingError):
    """Error in loss pool management."""
    pass

class InsufficientFundsError(AccountingError):
    """Insufficient funds for transaction."""
    pass

class SettlementError(AccountingError):
    """Error in settlement processing."""
    pass

class ExecutionError(QuantNextError):
    """Base exception for execution errors."""
    pass

class OrderError(ExecutionError):
    """Error in order processing."""
    pass

class FillError(ExecutionError):
    """Error in fill processing."""
    pass

class DuplicateEventError(ExecutionError):
    """Duplicate event detected in event sourcing."""
    pass

class RiskError(QuantNextError):
    """Base exception for risk errors."""
    pass

class RiskLimitExceededError(RiskError):
    """Risk limit exceeded."""
    pass

class RiskAuthorityError(RiskError):
    """Risk authority rejected operation."""
    pass

class EvaluationError(QuantNextError):
    """Base exception for evaluation errors."""
    pass

class WalkForwardError(EvaluationError):
    """Error in walk-forward validation."""
    pass

class SelectionBiasError(EvaluationError):
    """Error in selection bias testing."""
    pass

class ConfigurationError(QuantNextError):
    """Configuration error."""
    pass

class ValidationError(QuantNextError):
    """Data validation error."""
    pass

class IntegrationError(QuantNextError):
    """Integration with external systems error."""
    pass

class PaperTradingError(QuantNextError):
    """Error in paper trading operations."""
    pass

class LiveTradingDisabledError(PaperTradingError):
    """Attempted live trading when only paper trading is enabled."""
    pass
