"""Indian equity tax computation engine.

Implements post-April-2018 Indian tax rules for listed equities:

- STCG (< 12 months): 15% flat + applicable surcharge + 4% cess
- LTCG (>= 12 months): 10% on gains exceeding ₹1,00,000 FY threshold
  (s.112A grandfathering for shares acquired before 31-Jan-2018)
- Surcharge: 10% if total income > ₹50L, 15% if > ₹1Cr, 25% if > ₹2Cr,
  37% if > ₹5Cr (applied to tax before cess)
- Health & Education Cess: 4% on (tax + surcharge)

This engine computes TAX LIABILITY ONLY. It does not file returns or
make payments. All computations are deterministic and auditable.

Grandfathering: For shares acquired before 31-Jan-2018, the cost of
acquisition for LTCG is max(actual_cost, FMV_on_31Jan2018). The FMV
must be supplied externally; this engine does not fetch it.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
from enum import Enum
import logging

logger = logging.getLogger(__name__)

# Thresholds and rates (post April 2018, Finance Act 2018+)
STCG_RATE = Decimal("0.15")
LTCG_RATE = Decimal("0.10")
LTCG_EXEMPTION_THRESHOLD = Decimal("100000")  # ₹1 lakh per FY
CESS_RATE = Decimal("0.04")
GRANDFATHERING_CUTOFF = date(2018, 1, 31)
HOLDING_PERIOD_LTCG_DAYS = 365

SURCHARGE_SLABS = [
    (Decimal("5000000"), Decimal("0.10")),   # > ₹50L
    (Decimal("10000000"), Decimal("0.15")),  # > ₹1Cr
    (Decimal("20000000"), Decimal("0.25")),  # > ₹2Cr
    (Decimal("50000000"), Decimal("0.37")),  # > ₹5Cr
]


class GainType(Enum):
    STCG = "stcg"
    LTCG = "ltcg"


@dataclass(frozen=True)
class TaxLot:
    """One acquisition lot for tax tracking."""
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
        """For LTCG with grandfathering: max(actual_cost, FMV on 31-Jan-2018)."""
        if self.acquisition_date < GRANDFATHERING_CUTOFF and self.fmv_on_grandfathering_date:
            fmv_total = self.fmv_on_grandfathering_date * self.quantity
            return max(self.total_cost, fmv_total)
        return self.total_cost


@dataclass(frozen=True)
class TaxComputation:
    """Result of one tax computation."""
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
    """Compute Indian equity capital gains tax liability."""

    def __init__(self, total_income_excluding_cg: Decimal = Decimal("0")):
        """
        Args:
            total_income_excluding_cg: Taxpayer's other income for surcharge slab determination.
        """
        self._other_income = total_income_excluding_cg

    def compute_stcg(self, sale_proceeds: Decimal, cost_of_acquisition: Decimal,
                     ) -> TaxComputation:
        """Compute STCG tax (holding period < 365 days)."""
        gross_gain = sale_proceeds - cost_of_acquisition
        if gross_gain <= 0:
            return self._zero_computation(GainType.STCG, gross_gain)

        tax_before_surcharge = (gross_gain * STCG_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        surcharge = self._compute_surcharge(tax_before_surcharge, gross_gain)
        cess = ((tax_before_surcharge + surcharge) * CESS_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        total_tax = tax_before_surcharge + surcharge + cess
        net_gain = gross_gain - total_tax
        eff_rate = (total_tax / gross_gain).quantize(Decimal("0.0001"), ROUND_HALF_UP) if gross_gain > 0 else Decimal("0")

        return TaxComputation(
            gain_type=GainType.STCG, gross_gain=gross_gain,
            taxable_gain=gross_gain, tax_before_surcharge=tax_before_surcharge,
            surcharge=surcharge, cess=cess, total_tax=total_tax,
            net_gain_after_tax=net_gain, effective_tax_rate=eff_rate,
        )

    def compute_ltcg(self, sale_proceeds: Decimal, lot: TaxLot,
                     fy_ltcg_gains_so_far: Decimal = Decimal("0"),
                     ) -> TaxComputation:
        """Compute LTCG tax with s.112A exemption threshold and grandfathering."""
        effective_cost = lot.effective_cost_for_ltcg
        gross_gain = sale_proceeds - effective_cost
        if gross_gain <= 0:
            return self._zero_computation(GainType.LTCG, gross_gain)

        # Apply ₹1L FY exemption threshold
        cumulative_gains = fy_ltcg_gains_so_far + gross_gain
        if cumulative_gains <= LTCG_EXEMPTION_THRESHOLD:
            taxable_gain = Decimal("0")
        elif fy_ltcg_gains_so_far >= LTCG_EXEMPTION_THRESHOLD:
            taxable_gain = gross_gain
        else:
            taxable_gain = cumulative_gains - LTCG_EXEMPTION_THRESHOLD

        tax_before_surcharge = (taxable_gain * LTCG_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        surcharge = self._compute_surcharge(tax_before_surcharge, taxable_gain)
        cess = ((tax_before_surcharge + surcharge) * CESS_RATE).quantize(Decimal("0.01"), ROUND_HALF_UP)
        total_tax = tax_before_surcharge + surcharge + cess
        net_gain = gross_gain - total_tax
        eff_rate = (total_tax / gross_gain).quantize(Decimal("0.0001"), ROUND_HALF_UP) if gross_gain > 0 else Decimal("0")

        return TaxComputation(
            gain_type=GainType.LTCG, gross_gain=gross_gain,
            taxable_gain=taxable_gain, tax_before_surcharge=tax_before_surcharge,
            surcharge=surcharge, cess=cess, total_tax=total_tax,
            net_gain_after_tax=net_gain, effective_tax_rate=eff_rate,
        )

    def classify_gain(self, acquisition_date: date, sale_date: date) -> GainType:
        holding_days = (sale_date - acquisition_date).days
        return GainType.LTCG if holding_days >= HOLDING_PERIOD_LTCG_DAYS else GainType.STCG

    def _compute_surcharge(self, tax: Decimal, gain: Decimal) -> Decimal:
        total_income = self._other_income + gain
        rate = Decimal("0")
        for threshold, slab_rate in SURCHARGE_SLABS:
            if total_income > threshold:
                rate = slab_rate
        return (tax * rate).quantize(Decimal("0.01"), ROUND_HALF_UP)

    @staticmethod
    def _zero_computation(gain_type, gross_gain):
        return TaxComputation(
            gain_type=gain_type, gross_gain=gross_gain,
            taxable_gain=Decimal("0"), tax_before_surcharge=Decimal("0"),
            surcharge=Decimal("0"), cess=Decimal("0"), total_tax=Decimal("0"),
            net_gain_after_tax=gross_gain, effective_tax_rate=Decimal("0"),
        )
