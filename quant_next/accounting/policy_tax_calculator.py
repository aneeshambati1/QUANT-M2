"""Strict, bitemporal policy-driven tax calculations.

This calculator is opt-in and separate from the legacy compatibility path.
It refuses to calculate unless every required rule is resolved from the tax
policy registry using both transaction-date and knowledge-time cutoffs.

The annual LTCG exemption is applied once, so period calculations require a
complete Indian financial year. If tax-policy revisions change within that
year, this first implementation fails closed rather than guessing how the
annual threshold or loss set-off should be split.
"""
from __future__ import annotations

import calendar
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID

from quant_next.accounting.loss_pools import LossPoolEntry, LossPoolManager
from quant_next.accounting.tax_calculator import (
    SURCHARGE_RATE,
    TaxCalculationResult,
    TaxCalculator,
)
from quant_next.accounting.tax_lots import Disposal, TaxLotLedger
from quant_next.accounting.tax_policy import (
    TaxPolicy,
    TaxPolicyGrade,
    TaxPolicyRegistry,
    TaxPolicyUnavailable,
)
from quant_next.core.enums import HoldingPeriod
from quant_next.core.exceptions import ExecutionError


_REQUIRED_POLICY_FIELDS = (
    "stcg_rate",
    "ltcg_rate",
    "ltcg_annual_exemption",
    "surcharge_cap_rate",
    "cess_rate",
    "long_term_holding_months",
    "loss_carry_forward_years",
    "stcl_offsets_stcg",
    "stcl_offsets_ltcg",
    "ltcl_offsets_ltcg",
    "ltcl_offsets_stcg",
)


def _add_calendar_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _financial_year_start(day: date) -> int:
    return day.year if day.month >= 4 else day.year - 1


def _financial_year_bounds(year: int) -> Tuple[date, date]:
    return date(year, 4, 1), date(year + 1, 3, 31)


def _empty_result() -> TaxCalculationResult:
    zero = Decimal("0")
    return TaxCalculationResult(
        stcg_before_setoff=zero,
        stcl_utilized=zero,
        stcg_taxable=zero,
        stcg_tax=zero,
        ltcg_before_setoff=zero,
        ltcl_utilized=zero,
        ltcg_after_threshold=zero,
        ltcg_taxable=zero,
        ltcg_tax=zero,
        surcharge=zero,
        cess=zero,
        total_tax=zero,
        effective_rate=zero,
    )


def _apply_character_loss(
    loss: Decimal,
    stcg: Decimal,
    ltcg: Decimal,
    offsets_stcg: bool,
    offsets_ltcg: bool,
) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
    """Apply one loss balance in deterministic STCG-then-LTCG order."""
    original = loss
    if offsets_stcg and loss > 0:
        used = min(loss, stcg)
        loss -= used
        stcg -= used
    if offsets_ltcg and loss > 0:
        used = min(loss, ltcg)
        loss -= used
        ltcg -= used
    return loss, stcg, ltcg, original - loss


class PolicyDrivenTaxCalculator(TaxCalculator):
    """Use a reviewed PIT tax-policy registry instead of compatibility rates.

    Defaults to PROFESSIONAL_REVIEWED policy. A caller can explicitly select
    SOURCE_VERIFIED for research, but no unverified policy is accepted by
    default. This module does not load statutory rates or make legal decisions.

    Scope is Indian listed-equity capital gains. The current version requires
    STT-paid acquisition lots and a single policy revision for a complete FY.
    Transfer-side STT evidence, non-listed instruments, partial-FY annual
    threshold allocation, and policy changes within an FY remain unsupported.
    """

    def __init__(
        self,
        tax_lot_ledger: TaxLotLedger,
        loss_pool_manager: LossPoolManager,
        tax_policy_registry: TaxPolicyRegistry,
        knowledge_cutoff: datetime,
        surcharge_rate: Decimal = SURCHARGE_RATE,
        statutory_cost_overrides: Optional[Dict[UUID, Decimal]] = None,
        minimum_policy_grade: TaxPolicyGrade = TaxPolicyGrade.PROFESSIONAL_REVIEWED,
        jurisdiction: str = "IN",
        asset_class: str = "listed_equity",
        policy_scope: str = "capital_gains",
    ) -> None:
        if not isinstance(knowledge_cutoff, datetime) or knowledge_cutoff.tzinfo is None or knowledge_cutoff.utcoffset() is None:
            raise ValueError("knowledge_cutoff must be timezone-aware")
        if tax_policy_registry is None:
            raise ValueError("tax_policy_registry is required")
        if not isinstance(surcharge_rate, Decimal) or not surcharge_rate.is_finite():
            raise ValueError("surcharge_rate must be a finite Decimal")
        requested_surcharge = surcharge_rate
        if requested_surcharge < 0:
            raise ExecutionError("surcharge_rate cannot be negative")
        for name, value in (
            ("jurisdiction", jurisdiction),
            ("asset_class", asset_class),
            ("policy_scope", policy_scope),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        super().__init__(
            tax_lot_ledger,
            loss_pool_manager,
            surcharge_rate=Decimal("0"),
            statutory_cost_overrides=statutory_cost_overrides,
        )
        self.surcharge_rate = requested_surcharge
        self.tax_policy_registry = tax_policy_registry
        self.knowledge_cutoff = knowledge_cutoff
        self.minimum_policy_grade = TaxPolicyGrade(minimum_policy_grade)
        self.jurisdiction = jurisdiction
        self.asset_class = asset_class
        self.policy_scope = policy_scope

    def resolve_policy(self, transfer_date: date) -> TaxPolicy:
        """Resolve a complete policy by legal effective date and both clocks."""
        return self.tax_policy_registry.resolve(
            self.jurisdiction,
            self.asset_class,
            self.policy_scope,
            transfer_date,
            self.knowledge_cutoff,
            _REQUIRED_POLICY_FIELDS,
            self.minimum_policy_grade,
        )

    def _validate_disposal(self, disposal: Disposal, policy: TaxPolicy) -> None:
        lot = self.ledger._lots.get(disposal.lot_id)
        if lot is None:
            raise TaxPolicyUnavailable(
                f"disposal {disposal.disposal_id} has no source tax lot"
            )
        if not lot.stt_paid_on_acquisition:
            raise TaxPolicyUnavailable(
                f"disposal {disposal.disposal_id} is not eligible for the "
                "configured listed-equity tax scope"
            )
        first_long_term_day = (
            _add_calendar_months(
                lot.acquisition_date, policy.long_term_holding_months
            )
            + timedelta(days=2)
        )
        expected = (
            HoldingPeriod.LONG_TERM
            if disposal.disposal_date >= first_long_term_day
            else HoldingPeriod.SHORT_TERM
        )
        if disposal.holding_period != expected:
            raise TaxPolicyUnavailable(
                f"disposal {disposal.disposal_id} holding-period classification "
                "does not match the resolved policy"
            )

    def _resolve_period_policy(self, disposals: List[Disposal]) -> Optional[TaxPolicy]:
        if not disposals:
            return None
        fy_starts = {_financial_year_start(item.disposal_date) for item in disposals}
        if len(fy_starts) != 1:
            raise TaxPolicyUnavailable(
                "one tax calculation cannot mix financial years"
            )
        fy_start = next(iter(fy_starts))
        policies: Dict[str, TaxPolicy] = {}
        for disposal in disposals:
            policy = self.resolve_policy(disposal.disposal_date)
            self._validate_disposal(disposal, policy)
            policies[policy.policy_id] = policy
        if len(policies) != 1:
            raise TaxPolicyUnavailable(
                f"financial year {fy_start}-{fy_start + 1} has multiple effective "
                "tax-policy revisions; annual threshold allocation is unsupported"
            )
        return next(iter(policies.values()))

    @staticmethod
    def _validate_annual_window(
        start_date: date, end_date: date, assessment_year: int
    ) -> int:
        if start_date > end_date:
            raise ValueError("start_date must not be after end_date")
        fy_start = _financial_year_start(start_date)
        expected_start, expected_end = _financial_year_bounds(fy_start)
        if start_date != expected_start or end_date != expected_end:
            raise TaxPolicyUnavailable(
                "annual tax calculation requires the complete Indian financial "
                "year (1 April through 31 March)"
            )
        if assessment_year != fy_start + 1:
            raise TaxPolicyUnavailable(
                f"assessment year {assessment_year} does not match FY "
                f"{fy_start}-{fy_start + 1}"
            )
        return fy_start

    def _setoff_and_tax(
        self,
        disposals: List[Disposal],
        pool_entries: List,
        assessment_year: int,
        fy_start_year: int,
        eligible_fn,
        gain_fn=None,
        surcharge_rate: Decimal = SURCHARGE_RATE,
    ) -> Tuple[TaxCalculationResult, Dict, List[UUID]]:
        policy = self._resolve_period_policy(disposals)
        if policy is None:
            return _empty_result(), {
                "entry_plan": {},
                "current_stcl_unabsorbed": Decimal("0"),
                "current_ltcl_unabsorbed": Decimal("0"),
                "policy": None,
            }, []

        actual_fy_start = _financial_year_start(disposals[0].disposal_date)
        if fy_start_year != actual_fy_start or assessment_year != actual_fy_start + 1:
            raise TaxPolicyUnavailable("financial-year and assessment-year inputs disagree")

        stcg = Decimal("0")
        ltcg = Decimal("0")
        stcl = Decimal("0")
        ltcl = Decimal("0")
        for disposal in disposals:
            if eligible_fn is not None and not eligible_fn(disposal):
                raise TaxPolicyUnavailable(
                    f"disposal {disposal.disposal_id} failed the configured tax-scope gate"
                )
            gain = disposal.realized_gain_loss if gain_fn is None else gain_fn(disposal)
            if disposal.holding_period == HoldingPeriod.SHORT_TERM:
                if gain >= 0:
                    stcg += gain
                else:
                    stcl += -gain
            else:
                if gain >= 0:
                    ltcg += gain
                else:
                    ltcl += -gain

        stcg_before_setoff = stcg
        ltcg_before_setoff = ltcg
        stcl_left, stcg, ltcg, current_stcl_used = _apply_character_loss(
            stcl, stcg, ltcg,
            policy.stcl_offsets_stcg,
            policy.stcl_offsets_ltcg,
        )
        ltcl_left, stcg, ltcg, current_ltcl_used = _apply_character_loss(
            ltcl, stcg, ltcg,
            policy.ltcl_offsets_stcg,
            policy.ltcl_offsets_ltcg,
        )

        entry_plan: Dict[UUID, Decimal] = {}
        bf_stcl_used = Decimal("0")
        bf_ltcl_used = Decimal("0")
        eligible_entries = sorted(
            (
                entry for entry in pool_entries
                if entry.filing_eligible
                and entry.originating_year < assessment_year
                and entry.expiry_year >= assessment_year
                and not entry.is_exhausted
            ),
            key=lambda entry: (entry.originating_year, str(entry.entry_id)),
        )
        for entry in eligible_entries:
            available = entry.remaining_amount
            if entry.loss_character == HoldingPeriod.SHORT_TERM:
                offsets_stcg = policy.stcl_offsets_stcg
                offsets_ltcg = policy.stcl_offsets_ltcg
            else:
                offsets_stcg = policy.ltcl_offsets_stcg
                offsets_ltcg = policy.ltcl_offsets_ltcg
            remaining, stcg, ltcg, used = _apply_character_loss(
                available, stcg, ltcg, offsets_stcg, offsets_ltcg
            )
            if used > 0:
                entry_plan[entry.entry_id] = used
                if entry.loss_character == HoldingPeriod.SHORT_TERM:
                    bf_stcl_used += used
                else:
                    bf_ltcl_used += used

        ltcg_taxable = max(
            Decimal("0"),
            ltcg - policy.ltcg_annual_exemption,
        )
        stcg_tax = stcg * policy.stcg_rate
        ltcg_tax = ltcg_taxable * policy.ltcg_rate
        applied_surcharge_rate = min(
            max(Decimal(surcharge_rate), Decimal("0")),
            policy.surcharge_cap_rate,
        )
        surcharge = (stcg_tax + ltcg_tax) * applied_surcharge_rate
        cess = (stcg_tax + ltcg_tax + surcharge) * policy.cess_rate
        total_tax = stcg_tax + ltcg_tax + surcharge + cess
        taxable_gains = stcg + ltcg_taxable
        effective_rate = (
            total_tax / taxable_gains if taxable_gains > 0 else Decimal("0")
        )
        result = TaxCalculationResult(
            stcg_before_setoff=stcg_before_setoff,
            stcl_utilized=current_stcl_used + bf_stcl_used,
            stcg_taxable=stcg,
            stcg_tax=stcg_tax,
            ltcg_before_setoff=ltcg_before_setoff,
            ltcl_utilized=current_ltcl_used + bf_ltcl_used,
            ltcg_after_threshold=ltcg_taxable,
            ltcg_taxable=ltcg_taxable,
            ltcg_tax=ltcg_tax,
            surcharge=surcharge,
            cess=cess,
            total_tax=total_tax,
            effective_rate=effective_rate,
        )
        return result, {
            "entry_plan": entry_plan,
            "current_stcl_unabsorbed": stcl_left,
            "current_ltcl_unabsorbed": ltcl_left,
            "policy": policy,
        }, []

    def calculate_tax_for_period(
        self,
        start_date: date,
        end_date: date,
        assessment_year: int,
        other_income: Decimal = Decimal("0"),
    ) -> TaxCalculationResult:
        """Pure full-FY tax calculation; no pool mutation occurs."""
        fy_start = self._validate_annual_window(start_date, end_date, assessment_year)
        disposals = self._collect_disposals(start_date, end_date)
        result, _, _ = self._setoff_and_tax(
            disposals,
            list(self.loss_pools._pools.values()),
            assessment_year,
            fy_start,
            self._stt_eligible,
            self._gain_for,
            self.surcharge_rate,
        )
        return result

    def _register_unabsorbed_losses(
        self,
        disposals: List[Disposal],
        holding_period: HoldingPeriod,
        unabsorbed_amount: Decimal,
        assessment_year: int,
        carry_forward_years: int,
    ) -> None:
        """Carry only residual current-year losses, preserving source lineage.

        For deterministic source attribution, earlier losses are considered
        consumed first; residual amounts are attached to later loss records.
        The aggregate carried amount must reconcile to the tax set-off result.
        """
        candidates = sorted(
            (
                disposal for disposal in disposals
                if disposal.holding_period == holding_period
                and self._gain_for(disposal) < 0
            ),
            key=lambda disposal: (disposal.disposal_date, str(disposal.disposal_id)),
        )
        total_losses = sum(
            (-self._gain_for(disposal) for disposal in candidates),
            Decimal("0"),
        )
        if unabsorbed_amount < 0 or unabsorbed_amount > total_losses:
            raise ExecutionError(
                f"unabsorbed {holding_period.value} loss does not reconcile "
                "with current-year disposals"
            )

        amount_already_absorbed = total_losses - unabsorbed_amount
        for disposal in candidates:
            loss_amount = -self._gain_for(disposal)
            absorbed_here = min(loss_amount, amount_already_absorbed)
            amount_already_absorbed -= absorbed_here
            residual = loss_amount - absorbed_here
            if residual > 0:
                self.loss_pools.add_loss(
                    replace(disposal, realized_gain_loss=-residual),
                    assessment_year,
                    carry_forward_years=carry_forward_years,
                )

        if amount_already_absorbed != 0:
            raise ExecutionError(
                "current-year loss attribution failed to reconcile after carry-forward"
            )

    def finalize_tax_year(
        self, start_date: date, end_date: date, assessment_year: int
    ) -> TaxCalculationResult:
        """Commit loss-pool utilization exactly once after a full-FY calculation."""
        if assessment_year in self._finalized_years:
            raise ExecutionError(f"Assessment year {assessment_year} already finalized")
        fy_start = self._validate_annual_window(start_date, end_date, assessment_year)
        disposals = self._collect_disposals(start_date, end_date)
        result, plan, _ = self._setoff_and_tax(
            disposals,
            list(self.loss_pools._pools.values()),
            assessment_year,
            fy_start,
            self._stt_eligible,
            self._gain_for,
            self.surcharge_rate,
        )

        for entry_id, amount in plan["entry_plan"].items():
            entry = self.loss_pools._pools[entry_id]
            self.loss_pools._pools[entry_id] = LossPoolEntry(
                entry_id=entry.entry_id,
                originating_year=entry.originating_year,
                loss_character=entry.loss_character,
                original_amount=entry.original_amount,
                utilized_amount=entry.utilized_amount + amount,
                expiry_year=entry.expiry_year,
                filing_eligible=entry.filing_eligible,
                source_disposal_ids=entry.source_disposal_ids,
            )

        policy = plan.get("policy")
        if policy is not None:
            self._register_unabsorbed_losses(
                disposals,
                HoldingPeriod.SHORT_TERM,
                plan["current_stcl_unabsorbed"],
                assessment_year,
                policy.loss_carry_forward_years,
            )
            self._register_unabsorbed_losses(
                disposals,
                HoldingPeriod.LONG_TERM,
                plan["current_ltcl_unabsorbed"],
                assessment_year,
                policy.loss_carry_forward_years,
            )
        self._finalized_years.add(assessment_year)
        return result

    def calculate_scenario_tax(
        self,
        scenario_disposals: List[Disposal],
        assessment_year: int,
        existing_loss_pools: Optional[LossPoolManager] = None,
    ) -> TaxCalculationResult:
        """Calculate a complete hypothetical FY disposal set without mutation.

        The supplied list must represent every disposal in the simulated FY;
        the annual exemption cannot be correctly allocated from a partial set.
        """
        fy_starts = {
            _financial_year_start(item.disposal_date) for item in scenario_disposals
        }
        if len(fy_starts) > 1:
            raise TaxPolicyUnavailable("scenario disposals must belong to one financial year")
        if not scenario_disposals:
            return _empty_result()
        fy_start = next(iter(fy_starts))
        if assessment_year != fy_start + 1:
            raise TaxPolicyUnavailable("scenario assessment year does not match its financial year")
        pools = existing_loss_pools or self.loss_pools
        result, _, _ = self._setoff_and_tax(
            scenario_disposals,
            list(pools._pools.values()),
            assessment_year,
            fy_start,
            lambda disposal: self._stt_eligible(disposal),
            self._gain_for,
            self.surcharge_rate,
        )
        return result

    def estimate_tax_impact_of_disposal(
        self,
        security_id: UUID,
        quantity: Decimal,
        proceeds_per_unit: Decimal,
        disposal_date: date,
        assessment_year: int,
    ) -> Dict[str, Decimal]:
        """Reject single-trade estimates that cannot see the annual tax ledger."""
        raise TaxPolicyUnavailable(
            "single-disposal estimates are disabled for policy-driven tax because "
            "annual thresholds and loss set-off require the complete FY disposal set"
        )
