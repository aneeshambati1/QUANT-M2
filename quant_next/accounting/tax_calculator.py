"""Pathwise tax calculator for scenario-based evaluation."""

from datetime import date
from decimal import Decimal
from typing import List, Dict, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass
import logging

from quant_next.core.exceptions import ExecutionError

from quant_next.core.enums import HoldingPeriod
from quant_next.accounting.tax_lots import TaxLotLedger, Disposal
from quant_next.accounting.loss_pools import LossPoolManager

logger = logging.getLogger(__name__)

# Date-conditioned Indian listed-equity capital-gains regime.
# Sources:
# - Income Tax Department, "Sale of Shares" guidance (incometaxindia.gov.in,
#   updated 30-Apr-2026): s.111A 15% before 23-07-2024 / 20% on-or-after;
#   s.112A 10% above Rs 1,00,000 before 23-07-2024 / 12.5% above Rs 1,25,000
#   on-or-after; Rs 1.25L aggregate threshold applies for FY 2024-25 onward.
# - Finance (No. 2) Act 2024 (indiabudget.gov.in Finance Bill text).
# - CBDT FAQs via PIB, 24-Jul-2024 (PRID 2036604).
# - Surcharge on s.111A/s.112A gains is CAPPED at 15% (Finance Act proviso);
#   surcharge is levied on the income-tax amount, never on the gain itself.
# - s.112A(6) grandfathering: cost of acquisition for shares acquired before
#   31-Jan-2018 is the HIGHER of actual cost and the LOWER of the 31-Jan-2018
#   FMV and the full value of consideration.
# SCOPE: date-conditioned rate/threshold engine with correct set-off ordering,
# STT gating, pure valuation paths, capped surcharge on tax, and opt-in
# statutory cost overrides for grandfathering. Holding-period classification
# uses the calendar-month rule implemented in tax_lots.py (Batch 2A-1).
# DEFERRED: automatic FMV derivation (split-adjusted 31-Jan-2018 price history
# is not tracked) and income-slab surcharge selection. Callers supply the
# applicable surcharge rate and any verified statutory cost explicitly.
RATE_CHANGE_DATE = date(2024, 7, 23)


def _require_finite_decimal(name: str, value: Decimal, *, non_negative: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if non_negative and value < 0:
        raise ValueError(f"{name} must be non-negative")


STCG_RATE_OLD = Decimal('0.15')
STCG_RATE_NEW = Decimal('0.20')
LTCG_RATE_OLD = Decimal('0.10')
LTCG_RATE_NEW = Decimal('0.125')
LTCG_THRESHOLD_OLD = Decimal('100000')
LTCG_THRESHOLD_NEW = Decimal('125000')

# Legacy module-level names retained: current (post-23-Jul-2024) regime.
STCG_RATE = STCG_RATE_NEW
LTCG_RATE = LTCG_RATE_NEW
LTCG_THRESHOLD = LTCG_THRESHOLD_NEW
SURCHARGE_RATE = Decimal('0')    # Default: no surcharge unless caller supplies a rate
SURCHARGE_CAP_RATE = Decimal('0.15')  # Cap on s.111A/s.112A surcharge
CESS_RATE = Decimal('0.04')      # 4% health & education cess
GRANDFATHERING_CUTOFF = date(2018, 1, 31)


def grandfathered_cost_of_acquisition(actual_cost: Decimal,
                                      fmv_31jan2018: Optional[Decimal],
                                      sale_consideration: Decimal) -> Decimal:
    """s.112A(6) statutory cost of acquisition.

    For listed equity acquired before 31-Jan-2018, cost of acquisition is the
    HIGHER of:
      (a) the actual cost of acquisition, and
      (b) the LOWER of the fair market value on 31-Jan-2018 and the full value
          of consideration received on transfer.

    Returns actual_cost unchanged when FMV is not supplied. Never reduces cost
    below the actual cost, and never above the sale consideration via (b).
    """
    _require_finite_decimal("actual_cost", actual_cost, non_negative=True)
    _require_finite_decimal("sale_consideration", sale_consideration, non_negative=True)
    if fmv_31jan2018 is None:
        return actual_cost
    _require_finite_decimal("fmv_31jan2018", fmv_31jan2018, non_negative=True)
    return max(actual_cost, min(fmv_31jan2018, sale_consideration))


def stcg_rate_for(transfer_date: date) -> Decimal:
    """s.111A rate by transfer date."""
    return STCG_RATE_OLD if transfer_date < RATE_CHANGE_DATE else STCG_RATE_NEW


def ltcg_rate_for(transfer_date: date) -> Decimal:
    """s.112A rate by transfer date."""
    return LTCG_RATE_OLD if transfer_date < RATE_CHANGE_DATE else LTCG_RATE_NEW


def ltcg_threshold_for_fy(fy_start_year: int) -> Decimal:
    """Annual s.112A exemption threshold by financial year.

    FY starting 2024 (FY 2024-25) onward: Rs 1,25,000 aggregate for the
    whole year per CBDT FAQ; earlier years: Rs 1,00,000.
    """
    return LTCG_THRESHOLD_NEW if fy_start_year >= 2024 else LTCG_THRESHOLD_OLD


@dataclass
class TaxCalculationResult:
    """Result of a tax calculation.

    Attributes:
        stcg_before_setoff: Short-term gains before loss setoff
        stcl_utilized: Short-term losses utilized
        stcg_taxable: Taxable short-term gains
        stcg_tax: Tax on short-term gains
        ltcg_before_setoff: Long-term gains before loss setoff
        ltcl_utilized: Long-term losses utilized
        ltcg_after_threshold: LTCG after threshold exemption
        ltcg_taxable: Taxable long-term gains
        ltcg_tax: Tax on long-term gains
        surcharge: Surcharge amount
        cess: Cess amount
        total_tax: Total tax liability
        effective_rate: Effective tax rate on total gains
    """
    stcg_before_setoff: Decimal
    stcl_utilized: Decimal
    stcg_taxable: Decimal
    stcg_tax: Decimal
    ltcg_before_setoff: Decimal
    ltcl_utilized: Decimal
    ltcg_after_threshold: Decimal
    ltcg_taxable: Decimal
    ltcg_tax: Decimal
    surcharge: Decimal
    cess: Decimal
    total_tax: Decimal
    effective_rate: Decimal


class TaxCalculator:
    """Pathwise tax calculator supporting scenario-based evaluation.

    Computes taxes on a complete scenario basis, respecting:
    - Annual aggregation thresholds
    - Loss setoff rules
    - Holding period classifications
    - Surcharge and cess

    Important: Tax is NOT additive across mechanisms. Each scenario
    must recompute the complete tax ledger.
    """

    def __init__(self, tax_lot_ledger: TaxLotLedger,
                loss_pool_manager: LossPoolManager,
                surcharge_rate: Decimal = SURCHARGE_RATE,
                statutory_cost_overrides: Optional[Dict[UUID, Decimal]] = None):
        """
        Args:
            tax_lot_ledger: Source FIFO lot ledger (read-only here).
            loss_pool_manager: Brought-forward loss pools.
            surcharge_rate: Applicable surcharge rate on the TAX amount.
                Capped at SURCHARGE_CAP_RATE for s.111A/s.112A gains.
                Default 0 preserves prior behaviour; income-slab selection
                is the caller's responsibility.
            statutory_cost_overrides: Optional {disposal_id: statutory cost of
                acquisition} for s.112A(6) grandfathering. Applied ONLY to
                long-term disposals. The caller must supply a cost already
                verified for split/bonus basis; this module does not derive FMV.
        """
        try:
            _require_finite_decimal("surcharge_rate", surcharge_rate, non_negative=True)
        except ValueError as exc:
            raise ExecutionError(str(exc)) from exc
        if tax_lot_ledger is None or loss_pool_manager is None:
            raise ExecutionError("tax lot ledger and loss pool manager are required")
        overrides = dict(statutory_cost_overrides or {})
        for disposal_id, amount in overrides.items():
            if not isinstance(disposal_id, UUID):
                raise ExecutionError("statutory cost override keys must be disposal UUIDs")
            try:
                _require_finite_decimal(
                    "statutory cost override", amount, non_negative=True
                )
            except ValueError as exc:
                raise ExecutionError(str(exc)) from exc
        self.ledger = tax_lot_ledger
        self.loss_pools = loss_pool_manager
        self.surcharge_rate = min(surcharge_rate, SURCHARGE_CAP_RATE)
        self.statutory_cost_overrides = overrides
        self._finalized_years: set = set()

    def set_statutory_cost_override(self, disposal_id: UUID,
                                    statutory_cost: Decimal) -> None:
        """Register a verified s.112A(6) cost of acquisition for one disposal."""
        if not isinstance(disposal_id, UUID):
            raise ExecutionError("disposal_id must be a UUID")
        try:
            _require_finite_decimal(
                "statutory cost", statutory_cost, non_negative=True
            )
        except ValueError as exc:
            raise ExecutionError(str(exc)) from exc
        self.statutory_cost_overrides[disposal_id] = statutory_cost

    def _gain_for(self, d: Disposal) -> Decimal:
        """Gain for a disposal, applying any statutory cost override (LTCG only)."""
        override = self.statutory_cost_overrides.get(d.disposal_id)
        if override is None or d.holding_period != HoldingPeriod.LONG_TERM:
            return d.realized_gain_loss
        return d.total_proceeds - d.disposal_costs - override

    def _collect_disposals(self, start_date: date, end_date: date) -> List[Disposal]:
        """All disposals in the window (read-only)."""
        return [d for d in self.ledger._disposals
                if start_date <= d.disposal_date <= end_date]

    def _stt_eligible(self, disposal: Disposal) -> bool:
        """STT eligibility for concessional s.111A/s.112A rates.

        Requires STT paid on acquisition (recorded on the lot). Transfer-
        side STT is assumed paid for exchange trades in this system;
        off-market transfers are out of scope. Non-eligible disposals are
        excluded from the concessional computation rather than silently
        taxed at concessional rates.
        """
        lot = self.ledger._lots.get(disposal.lot_id)
        return bool(lot and lot.stt_paid_on_acquisition)

    @staticmethod
    def _setoff_and_tax(disposals: List[Disposal],
                        pool_entries: List,
                        assessment_year: int,
                        fy_start_year: int,
                        eligible_fn,
                        gain_fn=None,
                        surcharge_rate: Decimal = SURCHARGE_RATE
                        ) -> Tuple[TaxCalculationResult, Dict, List[UUID]]:
        """Pure computation: intra-year set-off, then brought-forward pools
        (on COPIED entry data), then threshold, then date-split rates.

        Ordering per s.70(3): STCL->STCG, STCL->LTCG, LTCL->LTCG.
        Returns (result, utilization_plan, ineligible_disposal_ids).
        Never mutates any ledger or pool.
        """
        st_gains_old = Decimal('0'); st_gains_new = Decimal('0')
        lt_gains_old = Decimal('0'); lt_gains_new = Decimal('0')
        stcl = Decimal('0'); ltcl = Decimal('0')
        ineligible: List[UUID] = []
        for d in disposals:
            if not eligible_fn(d):
                ineligible.append(d.disposal_id)
                continue
            new_era = d.disposal_date >= RATE_CHANGE_DATE
            g = d.realized_gain_loss if gain_fn is None else gain_fn(d)
            if d.holding_period == HoldingPeriod.SHORT_TERM:
                if g >= 0:
                    if new_era: st_gains_new += g
                    else: st_gains_old += g
                else:
                    stcl += -g
            else:
                if g >= 0:
                    if new_era: lt_gains_new += g
                    else: lt_gains_old += g
                else:
                    ltcl += -g

        stcg_total = st_gains_old + st_gains_new
        ltcg_total = lt_gains_old + lt_gains_new

        # 1) Intra-year: STCL against STCG first (old-era first).
        stcl_left = stcl
        use = min(stcl_left, st_gains_old); st_gains_old -= use; stcl_left -= use
        use = min(stcl_left, st_gains_new); st_gains_new -= use; stcl_left -= use
        # 2) Remaining STCL against LTCG (old-era first).
        use = min(stcl_left, lt_gains_old); lt_gains_old -= use; stcl_left -= use
        use = min(stcl_left, lt_gains_new); lt_gains_new -= use; stcl_left -= use
        stcl_used_current = stcl - stcl_left
        # 3) Current-year LTCL against LTCG only.
        ltcl_left = ltcl
        use = min(ltcl_left, lt_gains_old); lt_gains_old -= use; ltcl_left -= use
        use = min(ltcl_left, lt_gains_new); lt_gains_new -= use; ltcl_left -= use
        ltcl_used_current = ltcl - ltcl_left

        # 4) Brought-forward pools on copied data (FIFO by originating year;
        #    eligibility: filing_eligible, not expired vs assessment_year).
        plan: Dict[UUID, Decimal] = {}
        entries = sorted(
            [e for e in pool_entries
             if e.filing_eligible and e.originating_year < assessment_year
             and e.expiry_year >= assessment_year and not e.is_exhausted],
            key=lambda e: e.originating_year)
        remaining_by_entry = {e.entry_id: e.remaining_amount for e in entries}
        bf_ltcl_used = Decimal('0')
        bf_stcl_used = Decimal('0')
        for e in entries:
            avail = remaining_by_entry[e.entry_id]
            if avail <= 0:
                continue
            used_here = Decimal('0')
            if e.loss_character == HoldingPeriod.SHORT_TERM:
                use = min(avail, st_gains_old); st_gains_old -= use; avail -= use; used_here += use
                use = min(avail, st_gains_new); st_gains_new -= use; avail -= use; used_here += use
                use = min(avail, lt_gains_old); lt_gains_old -= use; avail -= use; used_here += use
                use = min(avail, lt_gains_new); lt_gains_new -= use; avail -= use; used_here += use
                bf_stcl_used += used_here
            else:
                use = min(avail, lt_gains_old); lt_gains_old -= use; avail -= use; used_here += use
                use = min(avail, lt_gains_new); lt_gains_new -= use; avail -= use; used_here += use
                bf_ltcl_used += used_here
            if used_here > 0:
                plan[e.entry_id] = used_here

        # 5) Threshold on NET LTCG after all set-offs, by FY.
        threshold = ltcg_threshold_for_fy(fy_start_year)
        exempt_left = threshold
        use = min(exempt_left, lt_gains_old); lt_gains_old -= use; exempt_left -= use
        use = min(exempt_left, lt_gains_new); lt_gains_new -= use; exempt_left -= use
        ltcg_after_threshold = lt_gains_old + lt_gains_new

        # 6) Date-split rates.
        stcg_taxable = st_gains_old + st_gains_new
        stcg_tax = st_gains_old * STCG_RATE_OLD + st_gains_new * STCG_RATE_NEW
        ltcg_tax = lt_gains_old * LTCG_RATE_OLD + lt_gains_new * LTCG_RATE_NEW
        # Surcharge is levied on the TAX amount, capped at 15% for
        # s.111A/s.112A gains. Never computed on the gain itself.
        effective_surcharge_rate = min(max(surcharge_rate, Decimal('0')),
                                       SURCHARGE_CAP_RATE)
        surcharge = (stcg_tax + ltcg_tax) * effective_surcharge_rate
        cess = (stcg_tax + ltcg_tax + surcharge) * CESS_RATE
        total_tax = stcg_tax + ltcg_tax + surcharge + cess
        gains_before = stcg_taxable + ltcg_after_threshold
        effective = total_tax / gains_before if gains_before > 0 else Decimal('0')

        result = TaxCalculationResult(
            stcg_before_setoff=stcg_total,
            stcl_utilized=stcl_used_current + bf_stcl_used,
            stcg_taxable=stcg_taxable,
            stcg_tax=stcg_tax,
            ltcg_before_setoff=ltcg_total,
            ltcl_utilized=ltcl_used_current + bf_ltcl_used,
            ltcg_after_threshold=ltcg_after_threshold,
            ltcg_taxable=ltcg_after_threshold,
            ltcg_tax=ltcg_tax,
            surcharge=surcharge,
            cess=cess,
            total_tax=total_tax,
            effective_rate=effective
        )
        utilization_plan = {
            'entry_plan': plan,
            'current_stcl_unabsorbed': stcl_left,
            'current_ltcl_unabsorbed': ltcl_left,
        }
        return result, utilization_plan, ineligible

    def calculate_tax_for_period(self, start_date: date, end_date: date,
                                assessment_year: int,
                                other_income: Decimal = Decimal('0')) -> TaxCalculationResult:
        """Calculate tax for a period. PURE: never mutates loss pools.

        Repeated calls with identical state return identical results.
        Pool utilization is only COMMITTED via finalize_tax_year().

        Args:
            start_date: Period start (FY start for correct threshold)
            end_date: Period end
            assessment_year: Assessment year for brought-forward eligibility
            other_income: Unused in this batch (basic-exemption adjustment
                deferred with surcharge).
        """
        disposals = self._collect_disposals(start_date, end_date)
        entries = list(self.loss_pools._pools.values())
        result, _, _ = self._setoff_and_tax(
            disposals, entries, assessment_year,
            fy_start_year=start_date.year,
            eligible_fn=self._stt_eligible,
            gain_fn=self._gain_for,
            surcharge_rate=self.surcharge_rate)
        return result

    def finalize_tax_year(self, start_date: date, end_date: date,
                          assessment_year: int) -> TaxCalculationResult:
        """Explicit, single-commit tax-year finalization.

        The ONLY mutating tax path: commits brought-forward pool
        utilization and registers unabsorbed current-year losses.
        Duplicate finalization for the same assessment year raises.
        """
        if assessment_year in self._finalized_years:
            raise ExecutionError(
                f"Assessment year {assessment_year} already finalized"
            )
        disposals = self._collect_disposals(start_date, end_date)
        entries = list(self.loss_pools._pools.values())
        result, plan, _ = self._setoff_and_tax(
            disposals, entries, assessment_year,
            fy_start_year=start_date.year,
            eligible_fn=self._stt_eligible,
            gain_fn=self._gain_for,
            surcharge_rate=self.surcharge_rate)
        from quant_next.accounting.loss_pools import LossPoolEntry
        for entry_id, amount in plan['entry_plan'].items():
            entry = self.loss_pools._pools[entry_id]
            self.loss_pools._pools[entry_id] = LossPoolEntry(
                entry_id=entry.entry_id,
                originating_year=entry.originating_year,
                loss_character=entry.loss_character,
                original_amount=entry.original_amount,
                utilized_amount=entry.utilized_amount + amount,
                expiry_year=entry.expiry_year,
                filing_eligible=entry.filing_eligible,
                source_disposal_ids=entry.source_disposal_ids
            )
        for d in disposals:
            if d.realized_gain_loss < 0:
                self.loss_pools.add_loss(d, assessment_year)
        self._finalized_years.add(assessment_year)
        return result

    def calculate_scenario_tax(self, scenario_disposals: List[Disposal],
                              assessment_year: int,
                              existing_loss_pools: Optional[LossPoolManager] = None) -> TaxCalculationResult:
        """Pure counterfactual tax calculation. Never mutates any pool.

        Args:
            scenario_disposals: Disposals in the scenario (should lie in
                one financial year; FY inferred from earliest disposal).
            assessment_year: Assessment year for bf eligibility.
            existing_loss_pools: Pools to consider (read-only).
        """
        pools = existing_loss_pools if existing_loss_pools is not None else self.loss_pools
        entries = list(pools._pools.values())
        fy_start = min((d.disposal_date.year if d.disposal_date.month >= 4
                        else d.disposal_date.year - 1
                        for d in scenario_disposals), default=assessment_year - 1)
        def eligible(d: Disposal) -> bool:
            lot = self.ledger._lots.get(d.lot_id)
            return True if lot is None else bool(lot.stt_paid_on_acquisition)
        result, _, _ = self._setoff_and_tax(
            scenario_disposals, entries, assessment_year,
            fy_start_year=fy_start, eligible_fn=eligible,
            gain_fn=self._gain_for,
            surcharge_rate=self.surcharge_rate)
        return result

    def estimate_tax_impact_of_disposal(self, security_id, quantity: Decimal,
                                       proceeds_per_unit: Decimal,
                                       disposal_date: date,
                                       assessment_year: int) -> Dict[str, Decimal]:
        """Estimate tax impact of a potential disposal.

        Does NOT execute the disposal - only estimates the tax consequence.
        Uses exact proportional FIFO cost (never the rounded display unit cost).
        This is a simplified single-disposal estimate: full set-off and
        brought-forward pools require calculate_tax_for_period().

        Args:
            security_id: Security to dispose
            quantity: Quantity to dispose
            proceeds_per_unit: Expected sale price
            disposal_date: Planned disposal date
            assessment_year: Assessment year

        Returns:
            Estimated tax impact dictionary
        """
        lots = self.ledger.get_lots_for_security(security_id)

        if not lots:
            return {'error': 'No lots available'}

        remaining = quantity
        estimated_stcg = Decimal('0')
        estimated_ltcg = Decimal('0')

        for lot in lots:
            if remaining <= 0:
                break

            dispose_qty = min(remaining, lot.remaining_quantity)
            # Exact proportional cost (D7): never the rounded display unit cost.
            if dispose_qty == lot.remaining_quantity:
                cost_basis = lot.total_cost_basis
            else:
                cost_basis = (lot.total_acquisition_cost / lot.quantity) * dispose_qty
            proceeds = proceeds_per_unit * dispose_qty
            gain_loss = proceeds - cost_basis

            holding_period = lot.holding_period_classification(disposal_date)

            if holding_period == HoldingPeriod.SHORT_TERM:
                estimated_stcg += gain_loss
            else:
                estimated_ltcg += gain_loss

            remaining -= dispose_qty

        net_stcg = estimated_stcg
        threshold = ltcg_threshold_for_fy(
            disposal_date.year if disposal_date.month >= 4 else disposal_date.year - 1)
        ltcg_after_threshold = max(Decimal('0'), estimated_ltcg - threshold)

        stcg_tax = max(Decimal('0'), net_stcg) * stcg_rate_for(disposal_date)
        ltcg_tax = ltcg_after_threshold * ltcg_rate_for(disposal_date)
        surcharge = (stcg_tax + ltcg_tax) * self.surcharge_rate
        cess = (stcg_tax + ltcg_tax + surcharge) * CESS_RATE
        total_tax = stcg_tax + ltcg_tax + surcharge + cess

        return {
            'estimated_stcg': estimated_stcg,
            'estimated_ltcg': estimated_ltcg,
            'estimated_stcg_tax': stcg_tax,
            'estimated_ltcg_tax': ltcg_tax,
            'estimated_surcharge': surcharge,
            'estimated_cess': cess,
            'estimated_total_tax': total_tax,
            'net_proceeds_after_tax': (proceeds_per_unit * quantity) - total_tax
        }
