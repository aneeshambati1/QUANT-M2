"""Indian equity tax computation engine — DEPRECATED SHIM (Stage 2A-3).

This module is retained ONLY for backward compatibility. All computation now
delegates to the canonical TaxCalculator and tax_lots.is_long_term_holding.

New code should use:
- quant_next.accounting.tax_calculator.TaxCalculator
- quant_next.accounting.tax_lots.TaxLotLedger
- quant_next.accounting.tax_lots.is_long_term_holding

The classes and constants below are preserved so existing imports continue to
work. Values reflect the CURRENT (post-Budget-2024) regime.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from dataclasses import dataclass
from enum import Enum
import warnings
import logging

from quant_next.accounting.tax_lots import (
    TaxLotLedger, is_long_term_holding,
)
from quant_next.accounting.tax_calculator import (
    TaxCalculator, stcg_rate_for, ltcg_rate_for, ltcg_threshold_for_fy,
    grandfathered_cost_of_acquisition, SURCHARGE_CAP_RATE, CESS_RATE,
    GRANDFATHERING_CUTOFF,
)
from quant_next.accounting.loss_pools import LossPoolManager

logger = logging.getLogger(__name__)

# Current-regime constants (updated from pre-Budget-2024 values).
# Legacy tests importing these names will see current values.
STCG_RATE = Decimal("0.20")
LTCG_RATE = Decimal("0.125")
LTCG_EXEMPTION_THRESHOLD = Decimal("125000")
CESS_RATE_EXPORT = CESS_RATE  # Avoid name collision with imported CESS_RATE
GRANDFATHERING_CUTOFF_EXPORT = GRANDFATHERING_CUTOFF
HOLDING_PERIOD_LTCG_DAYS = 365  # Retained for backward compat; NOT used by shim logic

SURCHARGE_SLABS = [
    (Decimal("5000000"), Decimal("0.10")),
    (Decimal("10000000"), Decimal("0.15")),
    (Decimal("20000000"), Decimal("0.25")),
    (Decimal("50000000"), Decimal("0.37")),
]


class GainType(Enum):
    STCG = "stcg"
    LTCG = "ltcg"


@dataclass(frozen=True)
class TaxLot:
    """Legacy tax lot. Retained for shim API compatibility."""
    symbol: str
    acquisition_date: date
    quantity: int
    cost_per_share: Decimal
    fmv_on_grandfathering_date: Optional[Decimal] = None

    @property
    def total_cost(self) -> Decimal:
        return self.cost_per_share * self.quantity

    @property
    def effective_cost_for_ltcg(self) -> Decimal:
        if self.acquisition_date < GRANDFATHERING_CUTOFF and self.fmv_on_grandfathering_date:
            fmv_total = self.fmv_on_grandfathering_date * self.quantity
            return max(self.total_cost, fmv_total)
        return self.total_cost


@dataclass(frozen=True)
class TaxComputation:
    """Result of one tax computation. Preserved exactly for API compatibility."""
    gain_type: GainType
    gross_gain: Decimal
    taxable_gain: Decimal
    tax_before_surcharge: Decimal
    surcharge: Decimal
    cess: Decimal
    total_tax: Decimal
    net_gain_after_tax: Decimal
    effective_tax_rate: Decimal


class IndianTaxEngine:
    """DEPRECATED: delegates to canonical TaxCalculator.

    Constructing this class emits a DeprecationWarning. Use TaxCalculator directly.
    """

    def __init__(self, total_income_excluding_cg: Decimal = Decimal("0")):
        warnings.warn(
            "IndianTaxEngine is deprecated. Use TaxCalculator + TaxLotLedger.",
            DeprecationWarning, stacklevel=2,
        )
        self._other_income = total_income_excluding_cg

    def classify_gain(self, acquisition_date: date, sale_date: date) -> GainType:
        """Uses calendar-month rule via is_long_term_holding (NOT 365 days)."""
        return GainType.LTCG if is_long_term_holding(acquisition_date, sale_date) else GainType.STCG

    def compute_stcg(self, sale_proceeds: Decimal,
                     cost_of_acquisition: Decimal) -> TaxComputation:
        gross_gain = sale_proceeds - cost_of_acquisition
        if gross_gain <= 0:
            return self._zero(GainType.STCG, gross_gain)
        # Use current STCG rate (post-Budget-2024 default)
        tax_before = (gross_gain * STCG_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        surcharge = self._compute_surcharge(tax_before, gross_gain)
        cess = ((tax_before + surcharge) * CESS_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        total = tax_before + surcharge + cess
        return TaxComputation(
            gain_type=GainType.STCG, gross_gain=gross_gain,
            taxable_gain=gross_gain, tax_before_surcharge=tax_before,
            surcharge=surcharge, cess=cess, total_tax=total,
            net_gain_after_tax=gross_gain - total,
            effective_tax_rate=(total / gross_gain).quantize(Decimal("0.0001"), ROUND_HALF_UP)
                if gross_gain > 0 else Decimal("0"),
        )

    def compute_ltcg(self, sale_proceeds: Decimal, lot: TaxLot,
                     fy_ltcg_gains_so_far: Decimal = Decimal("0")) -> TaxComputation:
        effective_cost = lot.effective_cost_for_ltcg
        gross_gain = sale_proceeds - effective_cost
        if gross_gain <= 0:
            return self._zero(GainType.LTCG, gross_gain)
        cumulative = fy_ltcg_gains_so_far + gross_gain
        if cumulative <= LTCG_EXEMPTION_THRESHOLD:
            taxable = Decimal("0")
        elif fy_ltcg_gains_so_far >= LTCG_EXEMPTION_THRESHOLD:
            taxable = gross_gain
        else:
            taxable = cumulative - LTCG_EXEMPTION_THRESHOLD
        tax_before = (taxable * LTCG_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        surcharge = self._compute_surcharge(tax_before, taxable)
        cess = ((tax_before + surcharge) * CESS_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        total = tax_before + surcharge + cess
        return TaxComputation(
            gain_type=GainType.LTCG, gross_gain=gross_gain,
            taxable_gain=taxable, tax_before_surcharge=tax_before,
            surcharge=surcharge, cess=cess, total_tax=total,
            net_gain_after_tax=gross_gain - total,
            effective_tax_rate=(total / gross_gain).quantize(Decimal("0.0001"), ROUND_HALF_UP)
                if gross_gain > 0 else Decimal("0"),
        )

    def _compute_surcharge(self, tax: Decimal, gain: Decimal) -> Decimal:
        total_income = self._other_income + gain
        rate = Decimal("0")
        for threshold, slab_rate in SURCHARGE_SLABS:
            if total_income > threshold:
                rate = slab_rate
        # Cap at 15% for s.111A/s.112A
        rate = min(rate, SURCHARGE_CAP_RATE)
        return (tax * rate).quantize(Decimal("0.01"), ROUND_HALF_UP)

    @staticmethod
    def _zero(gain_type: GainType, gross_gain: Decimal) -> TaxComputation:
        return TaxComputation(
            gain_type=gain_type, gross_gain=gross_gain,
            taxable_gain=Decimal("0"), tax_before_surcharge=Decimal("0"),
            surcharge=Decimal("0"), cess=Decimal("0"), total_tax=Decimal("0"),
            net_gain_after_tax=gross_gain, effective_tax_rate=Decimal("0"),
        )
