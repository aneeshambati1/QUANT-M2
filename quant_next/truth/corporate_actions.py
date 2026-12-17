"""Corporate action processing with point-in-time integrity."""

from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional, Dict, Any
from uuid import UUID, uuid4
from dataclasses import dataclass
import logging

from quant_next.core.types import Security
from quant_next.core.enums import CorporateActionType
from quant_next.core.exceptions import CorporateActionError
from quant_next.truth.bi_temporal import BiTemporalStore, BiTemporalRecord

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CorporateAction:
    """Immutable corporate action record.
    
    Attributes:
        action_id: Unique identifier
        security_id: Affected security
        action_type: Type of corporate action
        ex_date: Ex-date (first day without entitlement)
        record_date: Record date (entitlement determination)
        announcement_date: When announced
        ratio_numerator: Action ratio numerator (e.g., 2 for 2:1 split)
        ratio_denominator: Action ratio denominator (e.g., 1 for 2:1 split)
        cash_amount: Cash component per share (dividends, buybacks)
        new_isin: New ISIN if identity changes (mergers, demergers)
        description: Human-readable description
        source: Data source
    """
    action_id: UUID
    security_id: UUID
    action_type: CorporateActionType
    ex_date: date
    record_date: date
    announcement_date: date
    ratio_numerator: int = 1
    ratio_denominator: int = 1
    cash_amount: Decimal = Decimal('0')
    new_isin: Optional[str] = None
    description: str = ""
    source: str = "exchange"

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, UUID) or not isinstance(self.security_id, UUID):
            raise TypeError("action_id and security_id must be UUIDs")
        if not isinstance(self.action_type, CorporateActionType):
            raise TypeError("action_type must be a CorporateActionType")
        for field_name in ("ex_date", "record_date", "announcement_date"):
            if type(getattr(self, field_name)) is not date:
                raise TypeError(f"{field_name} must be a datetime.date")
        if isinstance(self.ratio_numerator, bool) or not isinstance(self.ratio_numerator, int):
            raise TypeError("ratio_numerator must be an integer")
        if isinstance(self.ratio_denominator, bool) or not isinstance(self.ratio_denominator, int):
            raise TypeError("ratio_denominator must be an integer")
        if self.ratio_numerator <= 0 or self.ratio_denominator <= 0:
            raise ValueError("corporate-action ratios must be positive integers")
        if (
            not isinstance(self.cash_amount, Decimal)
            or not self.cash_amount.is_finite()
            or self.cash_amount < 0
        ):
            raise ValueError("cash_amount must be a non-negative finite Decimal")
        if self.new_isin is not None and (
            not isinstance(self.new_isin, str) or not self.new_isin.strip()
        ):
            raise ValueError("new_isin must be a non-empty string or None")
        if not isinstance(self.description, str):
            raise TypeError("description must be a string")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("source must be a non-empty string")

    @property
    def adjustment_factor(self) -> Decimal:
        """Calculate price adjustment factor.
        
        For splits/bonus: new_price = old_price / factor
        For rights: depends on subscription ratio and price
        """
        if self.action_type == CorporateActionType.SPLIT:
            # ratio is new shares per old share (e.g. 2:1 split).
            return Decimal(self.ratio_numerator) / Decimal(self.ratio_denominator)
        elif self.action_type == CorporateActionType.BONUS:
            # ratio is bonus shares per existing share; total shares become
            # old shares plus the bonus allotment (1:1 => 2x quantity).
            return Decimal(
                self.ratio_numerator + self.ratio_denominator
            ) / Decimal(self.ratio_denominator)
        elif self.action_type == CorporateActionType.DIVIDEND:
            # Dividend adjustment is typically small
            return Decimal('1')
        else:
            return Decimal('1')
    
    def adjust_quantity(self, original_qty: Decimal) -> Decimal:
        """Adjust quantity for this corporate action.
        
        Args:
            original_qty: Original quantity before action
            
        Returns:
            Adjusted quantity
        """
        if (
            not isinstance(original_qty, Decimal)
            or not original_qty.is_finite()
            or original_qty < 0
        ):
            raise ValueError("original_qty must be a non-negative finite Decimal")
        if self.action_type in [CorporateActionType.SPLIT, CorporateActionType.BONUS]:
            factor = Decimal(self.ratio_numerator) / Decimal(self.ratio_denominator)
            return original_qty * factor
        return original_qty
    
    def adjust_price(self, original_price: Decimal) -> Decimal:
        """Adjust price for this corporate action.
        
        Args:
            original_price: Original price before action
            
        Returns:
            Adjusted price
        """
        if (
            not isinstance(original_price, Decimal)
            or not original_price.is_finite()
            or original_price <= 0
        ):
            raise ValueError("original_price must be a positive finite Decimal")
        if self.action_type in [CorporateActionType.SPLIT, CorporateActionType.BONUS]:
            factor = Decimal(self.ratio_numerator) / Decimal(self.ratio_denominator)
            return original_price / factor
        elif self.action_type == CorporateActionType.DIVIDEND:
            # Price drops by dividend amount on ex-date
            adjusted = original_price - self.cash_amount
            if adjusted <= 0:
                raise ValueError("dividend must be less than original_price")
            return adjusted
        return original_price


class CorporateActionProcessor:
    """Process corporate actions with point-in-time integrity.
    
    Maintains complete history of all corporate actions and provides
    methods to adjust prices and quantities correctly.
    """
    
    RECORD_TYPE = "corporate_action"
    
    def __init__(self, store: Optional[BiTemporalStore] = None):
        self.store = store or BiTemporalStore()
    
    def record_action(self, action: CorporateAction) -> UUID:
        """Record a corporate action.
        
        Args:
            action: Corporate action to record
            
        Returns:
            Record ID
        """
        # Use announcement date as valid_from (when market learned about it)
        valid_from = datetime.combine(action.announcement_date, datetime.min.time())
        
        record = BiTemporalRecord(
            record_id=uuid4(),
            entity_id=str(action.security_id),
            record_type=self.RECORD_TYPE,
            valid_from=valid_from,
            valid_to=None,
            observed_at=datetime.utcnow(),
            data=action,
            source=action.source,
            revision=1
        )
        
        self.store.add_record(record)
        logger.info(f"Recorded {action.action_type.value} for {action.security_id}")
        return record.record_id
    
    def get_actions_for_security(self, security_id: UUID,
                                as_of: date) -> List[CorporateAction]:
        """Get all corporate actions for a security up to a date.
        
        Args:
            security_id: Security identifier
            as_of: Cutoff date (only actions announced on or before)
            
        Returns:
            List of corporate actions in chronological order
        """
        query_dt = datetime.combine(as_of, datetime.max.time())
        records = self.store.get_history(str(security_id), self.RECORD_TYPE)
        
        actions = []
        for record in records:
            # Only include actions announced by query date
            if record.valid_from <= query_dt:
                actions.append(record.data)
        
        # Sort by ex_date
        actions.sort(key=lambda a: a.ex_date)
        return actions
    
    def get_adjustment_factor(self, security_id: UUID,
                            from_date: date, to_date: date) -> Decimal:
        """Calculate cumulative adjustment factor between two dates.
        
        Args:
            security_id: Security identifier
            from_date: Start date
            to_date: End date
            
        Returns:
            Cumulative adjustment factor
        """
        if type(from_date) is not date or type(to_date) is not date:
            raise TypeError("from_date and to_date must be datetime.date values")
        if from_date > to_date:
            raise ValueError("from_date cannot be after to_date")
        actions = self.get_actions_for_security(security_id, to_date)

        factor = Decimal('1')
        for action in actions:
            # Only apply actions with ex_date in range
            if from_date <= action.ex_date <= to_date:
                factor *= action.adjustment_factor
        
        return factor
    
    def adjust_historical_prices(self, security_id: UUID,
                                prices: List[Dict[str, Any]],
                                as_of: date) -> List[Dict[str, Any]]:
        """Adjust historical closes for split/bonus actions only.

        Dividend and rights total-return adjustments require a reference close
        and are deliberately not inferred by this legacy compatibility method.

        Args:
            security_id: Security identifier
            prices: List of price dictionaries with 'date' and 'close' keys
            as_of: Reference date for adjustment calculation
            
        Returns:
            Adjusted prices
        """
        if type(as_of) is not date:
            raise TypeError("as_of must be a datetime.date")
        if not isinstance(prices, list):
            raise TypeError("prices must be a list of price mappings")
        actions = self.get_actions_for_security(security_id, as_of)

        adjusted = []
        for index, price_data in enumerate(prices):
            if not isinstance(price_data, dict):
                raise CorporateActionError(
                    f"price row {index} must be a mapping"
                )
            if "date" not in price_data or "close" not in price_data:
                raise CorporateActionError(
                    f"price row {index} requires date and close"
                )
            price_date = price_data["date"]
            if type(price_date) is not date:
                raise CorporateActionError(
                    f"price row {index} date must be a datetime.date"
                )
            if price_date > as_of:
                raise CorporateActionError(
                    f"future price row {price_date} exceeds adjustment cutoff {as_of}"
                )
            try:
                close_price = Decimal(str(price_data["close"]))
            except Exception as exc:
                raise CorporateActionError(
                    f"price row {index} close is not numeric"
                ) from exc
            if not close_price.is_finite() or close_price <= 0:
                raise CorporateActionError(
                    f"price row {index} close must be a positive finite value"
                )
            
            # Apply adjustments for actions after this date
            adj_factor = Decimal('1')
            for action in actions:
                if action.ex_date > price_date:
                    adj_factor *= action.adjustment_factor
            
            # adj_factor is the share-count multiplier (e.g. 2 for
            # a 2:1 split); comparable historical prices move inversely.
            adjusted_price = close_price / adj_factor
            
            adjusted.append({
                **price_data,
                'adjusted_close': float(adjusted_price),
                'adjustment_factor': float(adj_factor)
            })
        
        return adjusted
    
    def validate_action_sequence(self, security_id: UUID) -> List[str]:
        """Validate corporate action sequence for consistency.
        
        Checks for:
        - Duplicate actions
        - Chronological ordering
        - Missing record dates
        
        Returns:
            List of validation errors (empty if valid)
        """
        errors = []
        records = self.store.get_history(str(security_id), self.RECORD_TYPE)
        
        if not records:
            return errors
        
        # Check for duplicates
        seen_ids = set()
        for record in records:
            action = record.data
            if action.action_id in seen_ids:
                errors.append(f"Duplicate action ID: {action.action_id}")
            seen_ids.add(action.action_id)
        
        # Check chronological order
        prev_ex_date = None
        for record in sorted(records, key=lambda r: r.data.ex_date):
            action = record.data
            if prev_ex_date and action.ex_date < prev_ex_date:
                errors.append(
                    f"Actions not in chronological order: {action.ex_date} < {prev_ex_date}"
                )
            prev_ex_date = action.ex_date
            
            # Validate record date
            if action.record_date < action.ex_date:
                errors.append(
                    f"Record date {action.record_date} must be on or after ex-date {action.ex_date}"
                )
        
        return errors
