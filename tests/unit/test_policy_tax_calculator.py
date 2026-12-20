"""Tests for strict bitemporal policy-driven tax calculation."""
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.accounting.loss_pools import LossPoolManager
from quant_next.accounting.policy_tax_calculator import PolicyDrivenTaxCalculator
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.tax_policy import (
    TaxPolicy,
    TaxPolicyGrade,
    TaxPolicyRegistry,
    TaxPolicySource,
    TaxPolicySourceKind,
    TaxPolicyUnavailable,
)
from quant_next.core.enums import HoldingPeriod


UTC = timezone.utc
CUTOFF = datetime(2026, 12, 16, tzinfo=UTC)


def make_policy(
    policy_id="tax-r1",
    revision=1,
    *,
    effective_from=date(2021, 4, 1),
    effective_to=None,
    grade=TaxPolicyGrade.SOURCE_VERIFIED,
    stcg_rate=Decimal("0.17"),
    ltcg_rate=Decimal("0.10"),
    threshold=Decimal("1000"),
    carry_years=8,
    stcl_offsets_stcg=True,
    stcl_offsets_ltcg=True,
    ltcl_offsets_ltcg=True,
    ltcl_offsets_stcg=False,
    public_at=datetime(2021, 3, 15, tzinfo=UTC),
    ingested_at=datetime(2021, 3, 16, tzinfo=UTC),
    include_sources=True,
):
    fields = {
        "stcg_rate": stcg_rate,
        "ltcg_rate": ltcg_rate,
        "ltcg_annual_exemption": threshold,
        "surcharge_cap_rate": Decimal("0.15"),
        "cess_rate": Decimal("0.04"),
        "long_term_holding_months": 12,
        "loss_carry_forward_years": carry_years,
        "stcl_offsets_stcg": stcl_offsets_stcg,
        "stcl_offsets_ltcg": stcl_offsets_ltcg,
        "ltcl_offsets_ltcg": ltcl_offsets_ltcg,
        "ltcl_offsets_stcg": ltcl_offsets_stcg,
    }
    sources = tuple(
        TaxPolicySource(
            field_name=name,
            source_id=f"primary:{policy_id}:{name}",
            locator=f"https://official.example/{policy_id}/{name}",
            kind=TaxPolicySourceKind.PRIMARY_LEGISLATION,
            publication_date=date(2021, 3, 15),
            content_sha256="a" * 64,
        )
        for name in fields
    ) if include_sources else ()
    return TaxPolicy(
        policy_id=policy_id,
        family_id="IN-listed-equity-capital-gains",
        revision_number=revision,
        jurisdiction="IN",
        asset_class="listed_equity",
        policy_scope="capital_gains",
        effective_from=effective_from,
        effective_to=effective_to,
        public_available_at=public_at,
        system_ingested_at=ingested_at,
        grade=grade,
        sources=sources,
        professional_review_ref=(
            "test-review" if grade is TaxPolicyGrade.PROFESSIONAL_REVIEWED else None
        ),
        **fields,
    )


def make_calculator(ledger, pools, policies, *, cutoff=CUTOFF,
                    grade=TaxPolicyGrade.SOURCE_VERIFIED):
    return PolicyDrivenTaxCalculator(
        ledger,
        pools,
        TaxPolicyRegistry(policies),
        knowledge_cutoff=cutoff,
        minimum_policy_grade=grade,
    )


def add_position_and_dispose(
    ledger,
    *,
    acquisition_date=date(2021, 4, 1),
    disposal_date=date(2021, 8, 1),
    acquisition_price=Decimal("100"),
    sale_price=Decimal("150"),
    quantity=Decimal("100"),
    stt_paid=True,
):
    security_id = uuid4()
    ledger.acquire(
        security_id,
        acquisition_date,
        acquisition_price,
        quantity,
        stt_paid=stt_paid,
    )
    ledger.dispose(security_id, disposal_date, quantity, sale_price)
    return security_id


def calculate(calculator):
    return calculator.calculate_tax_for_period(
        date(2021, 4, 1), date(2022, 3, 31), assessment_year=2022
    )


def test_policy_driven_stcg_uses_policy_rates_and_cess():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger)
    calculator = make_calculator(ledger, pools, [make_policy()])

    result = calculate(calculator)

    assert result.stcg_before_setoff == Decimal("5000")
    assert result.stcg_tax == Decimal("850.00")
    assert result.cess == Decimal("34.0000")
    assert result.total_tax == Decimal("884.0000")


def test_policy_driven_ltcg_uses_policy_threshold_and_rate():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(
        ledger,
        acquisition_date=date(2019, 1, 1),
        disposal_date=date(2021, 8, 1),
    )
    calculator = make_calculator(ledger, pools, [make_policy()])

    result = calculate(calculator)

    assert result.ltcg_before_setoff == Decimal("5000")
    assert result.ltcg_taxable == Decimal("4000")
    assert result.ltcg_tax == Decimal("400.00")
    assert result.cess == Decimal("16.0000")
    assert result.total_tax == Decimal("416.0000")


def test_current_year_stcl_offsets_stcg_then_ltcg_as_policy_allows():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger, sale_price=Decimal("150"))
    add_position_and_dispose(
        ledger,
        acquisition_price=Decimal("100"),
        sale_price=Decimal("80"),
    )
    calculator = make_calculator(ledger, pools, [make_policy()])

    result = calculate(calculator)

    assert result.stcg_before_setoff == Decimal("5000")
    assert result.stcl_utilized == Decimal("2000")
    assert result.stcg_taxable == Decimal("3000")
    assert result.stcg_tax == Decimal("510.00")


def test_unverified_policy_fails_closed():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger)
    policy = make_policy(grade=TaxPolicyGrade.UNVERIFIED, include_sources=False)
    calculator = make_calculator(
        ledger, pools, [policy], grade=TaxPolicyGrade.SOURCE_VERIFIED
    )

    with pytest.raises(TaxPolicyUnavailable, match="below required"):
        calculate(calculator)


def test_policy_resolution_obeys_both_knowledge_clocks():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger)
    policy = make_policy()
    calculator = make_calculator(
        ledger,
        pools,
        [policy],
        cutoff=datetime(2021, 3, 15, 12, 0, tzinfo=UTC),
    )

    with pytest.raises(TaxPolicyUnavailable, match="no tax policy"):
        calculate(calculator)


def test_mixed_policy_revisions_within_one_fy_fail_closed():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(
        ledger, disposal_date=date(2021, 6, 1), sale_price=Decimal("150")
    )
    add_position_and_dispose(
        ledger, disposal_date=date(2021, 8, 1), sale_price=Decimal("160")
    )
    first = make_policy(
        policy_id="tax-r1",
        revision=1,
        effective_to=date(2021, 7, 23),
    )
    second = make_policy(
        policy_id="tax-r2",
        revision=2,
        effective_from=date(2021, 7, 23),
        stcg_rate=Decimal("0.20"),
    )
    calculator = make_calculator(ledger, pools, [first, second])

    with pytest.raises(TaxPolicyUnavailable, match="multiple effective"):
        calculate(calculator)


def test_stt_ineligible_disposal_is_not_silently_ignored():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger, stt_paid=False)
    calculator = make_calculator(ledger, pools, [make_policy()])

    with pytest.raises(TaxPolicyUnavailable, match="not eligible"):
        calculate(calculator)


def test_policy_holding_period_must_match_source_lot_dates():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger)
    ledger._disposals[0] = replace(
        ledger._disposals[0],
        holding_period=HoldingPeriod.LONG_TERM,
    )
    calculator = make_calculator(ledger, pools, [make_policy()])

    with pytest.raises(TaxPolicyUnavailable, match="holding-period classification"):
        calculate(calculator)


def test_annual_exemption_cannot_be_applied_to_a_partial_period():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    calculator = make_calculator(ledger, pools, [make_policy()])

    with pytest.raises(TaxPolicyUnavailable, match="complete Indian financial year"):
        calculator.calculate_tax_for_period(
            date(2021, 4, 1), date(2021, 12, 31), assessment_year=2022
        )


def test_finalization_uses_policy_carry_forward_years():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger, sale_price=Decimal("80"))
    calculator = make_calculator(
        ledger, pools, [make_policy(carry_years=5)]
    )

    calculator.finalize_tax_year(
        date(2021, 4, 1), date(2022, 3, 31), assessment_year=2022
    )

    entries = list(pools._pools.values())
    assert len(entries) == 1
    assert entries[0].expiry_year == 2027


def test_default_grade_requires_professional_review():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger)
    calculator = PolicyDrivenTaxCalculator(
        ledger,
        pools,
        TaxPolicyRegistry([make_policy()]),
        knowledge_cutoff=CUTOFF,
    )

    with pytest.raises(TaxPolicyUnavailable, match="below required professional_reviewed"):
        calculate(calculator)


def test_single_disposal_estimator_is_disabled_to_protect_annual_tax_math():
    calculator = make_calculator(
        TaxLotLedger(), LossPoolManager(), [make_policy()]
    )
    with pytest.raises(TaxPolicyUnavailable, match="complete FY disposal set"):
        calculator.estimate_tax_impact_of_disposal(
            uuid4(), Decimal("1"), Decimal("100"), date(2021, 8, 1), 2022
        )


def test_finalization_carries_only_the_unabsorbed_current_year_loss():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger, sale_price=Decimal("120"))
    add_position_and_dispose(ledger, sale_price=Decimal("50"))
    calculator = make_calculator(ledger, pools, [make_policy(carry_years=5)])

    calculator.finalize_tax_year(
        date(2021, 4, 1), date(2022, 3, 31), assessment_year=2022
    )

    entries = list(pools._pools.values())
    assert len(entries) == 1
    assert entries[0].loss_character == HoldingPeriod.SHORT_TERM
    assert entries[0].original_amount == Decimal("3000")
    assert entries[0].expiry_year == 2027
    assert len(entries[0].source_disposal_ids) == 1


def test_finalization_does_not_carry_a_loss_fully_absorbed_in_the_same_year():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    add_position_and_dispose(ledger, sale_price=Decimal("150"))
    add_position_and_dispose(ledger, sale_price=Decimal("80"))
    calculator = make_calculator(ledger, pools, [make_policy()])

    calculator.finalize_tax_year(
        date(2021, 4, 1), date(2022, 3, 31), assessment_year=2022
    )

    assert pools._pools == {}


def test_policy_tax_calculator_rejects_non_finite_surcharge_and_invalid_scope():
    ledger, pools = TaxLotLedger(), LossPoolManager()
    registry = TaxPolicyRegistry([make_policy()])
    with pytest.raises(ValueError, match="surcharge_rate must be a finite Decimal"):
        PolicyDrivenTaxCalculator(
            ledger, pools, registry, knowledge_cutoff=CUTOFF,
            surcharge_rate=Decimal("NaN"),
        )
    with pytest.raises(ValueError, match="asset_class must be a non-empty string"):
        PolicyDrivenTaxCalculator(
            ledger, pools, registry, knowledge_cutoff=CUTOFF,
            asset_class=None,
        )
