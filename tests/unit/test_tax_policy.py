"""Tests for bitemporal tax policy selection and provenance gates."""
from datetime import date, datetime, timezone
from decimal import Decimal
from dataclasses import replace

import pytest

from quant_next.accounting.tax_policy import (
    TaxPolicy,
    TaxPolicyAmbiguous,
    TaxPolicyGrade,
    TaxPolicyRegistry,
    TaxPolicySource,
    TaxPolicySourceKind,
    TaxPolicyUnavailable,
)


UTC = timezone.utc
REQUIRED = (
    "stcg_rate",
    "ltcg_rate",
    "ltcg_annual_exemption",
    "surcharge_cap_rate",
    "cess_rate",
)


def source(field):
    return TaxPolicySource(
        field_name=field,
        source_id=f"primary:{field}",
        locator=f"https://official.example/{field}",
        kind=TaxPolicySourceKind.PRIMARY_LEGISLATION,
        publication_date=date(2024, 1, 10),
        content_sha256="a" * 64,
    )


def policy(
    policy_id="policy-r1",
    revision=1,
    *,
    effective_from=date(2024, 2, 1),
    effective_to=None,
    public_at=datetime(2024, 1, 10, tzinfo=UTC),
    ingested_at=datetime(2024, 1, 12, tzinfo=UTC),
    grade=TaxPolicyGrade.SOURCE_VERIFIED,
    rate=Decimal("0.15"),
    include_sources=True,
):
    populated = {
        "stcg_rate": rate,
        "ltcg_rate": Decimal("0.10"),
        "ltcg_annual_exemption": Decimal("100000"),
        "surcharge_cap_rate": Decimal("0.15"),
        "cess_rate": Decimal("0.04"),
        "long_term_holding_months": 12,
        "loss_carry_forward_years": 8,
        "stcl_offsets_stcg": True,
        "stcl_offsets_ltcg": True,
        "ltcl_offsets_ltcg": True,
        "ltcl_offsets_stcg": False,
    }
    refs = tuple(source(field) for field in populated) if include_sources else ()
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
        sources=refs,
        **populated,
        professional_review_ref=(
            "tax-counsel-review-2024" if grade is TaxPolicyGrade.PROFESSIONAL_REVIEWED else None
        ),
    )


def test_resolve_requires_effective_and_known_as_of_both_clocks():
    registry = TaxPolicyRegistry([policy()])
    before_public = datetime(2024, 1, 9, 23, 59, tzinfo=UTC)
    before_ingestion = datetime(2024, 1, 11, tzinfo=UTC)
    after_ingestion = datetime(2024, 1, 13, tzinfo=UTC)

    for cutoff in (before_public, before_ingestion):
        with pytest.raises(TaxPolicyUnavailable):
            registry.resolve(
                "IN", "listed_equity", "capital_gains",
                date(2024, 3, 1), cutoff, REQUIRED,
            )

    result = registry.resolve(
        "IN", "listed_equity", "capital_gains",
        date(2024, 3, 1), after_ingestion, REQUIRED,
    )
    assert result.policy_id == "policy-r1"
    assert result.stcg_rate == Decimal("0.15")


def test_effective_to_is_exclusive_and_future_policy_does_not_leak():
    registry = TaxPolicyRegistry([
        policy(
            "policy-r1", 1,
            effective_from=date(2024, 2, 1),
            effective_to=date(2024, 4, 1),
        ),
        policy(
            "policy-r2", 2,
            effective_from=date(2024, 4, 1),
            rate=Decimal("0.20"),
        ),
    ])
    cutoff = datetime(2024, 5, 1, tzinfo=UTC)
    before = registry.resolve(
        "IN", "listed_equity", "capital_gains",
        date(2024, 3, 31), cutoff, REQUIRED,
    )
    on_boundary = registry.resolve(
        "IN", "listed_equity", "capital_gains",
        date(2024, 4, 1), cutoff, REQUIRED,
    )
    assert before.policy_id == "policy-r1"
    assert on_boundary.policy_id == "policy-r2"
    assert on_boundary.stcg_rate == Decimal("0.20")


def test_new_revision_is_not_visible_until_public_and_system_clocks_pass():
    first = policy("policy-r1", 1, rate=Decimal("0.15"))
    correction = policy(
        "policy-r2", 2,
        rate=Decimal("0.18"),
        public_at=datetime(2024, 5, 1, tzinfo=UTC),
        ingested_at=datetime(2024, 5, 3, tzinfo=UTC),
    )
    registry = TaxPolicyRegistry([first, correction])
    old_cutoff = datetime(2024, 5, 2, tzinfo=UTC)
    new_cutoff = datetime(2024, 5, 4, tzinfo=UTC)

    old_view = registry.resolve(
        "IN", "listed_equity", "capital_gains",
        date(2024, 3, 1), old_cutoff, REQUIRED,
    )
    new_view = registry.resolve(
        "IN", "listed_equity", "capital_gains",
        date(2024, 3, 1), new_cutoff, REQUIRED,
    )
    assert old_view.policy_id == "policy-r1"
    assert new_view.policy_id == "policy-r2"
    assert new_view.stcg_rate == Decimal("0.18")


def test_resolver_rejects_multiple_policy_families_for_same_tax_scope():
    first = policy("policy-family-a", 1)
    second = replace(
        policy("policy-family-b", 1),
        family_id="IN-listed-equity-special-regime",
    )
    registry = TaxPolicyRegistry([first, second])
    with pytest.raises(TaxPolicyAmbiguous, match="multiple tax policy families"):
        registry.resolve(
            "IN",
            "listed_equity",
            "capital_gains",
            date(2024, 3, 1),
            datetime(2024, 1, 13, tzinfo=UTC),
            REQUIRED,
        )


def test_unverified_policy_is_not_eligible_for_source_verified_calculation():
    registry = TaxPolicyRegistry([
        policy(grade=TaxPolicyGrade.UNVERIFIED, include_sources=False)
    ])
    with pytest.raises(TaxPolicyUnavailable, match="below required"):
        registry.resolve(
            "IN", "listed_equity", "capital_gains",
            date(2024, 3, 1), datetime(2024, 1, 13, tzinfo=UTC), REQUIRED,
        )


def test_policy_with_missing_required_field_fails_closed():
    incomplete = TaxPolicy(
        policy_id="incomplete",
        family_id="test-family",
        revision_number=1,
        jurisdiction="IN",
        asset_class="listed_equity",
        policy_scope="capital_gains",
        effective_from=date(2024, 1, 1),
        effective_to=None,
        public_available_at=datetime(2024, 1, 1, tzinfo=UTC),
        system_ingested_at=datetime(2024, 1, 2, tzinfo=UTC),
        grade=TaxPolicyGrade.UNVERIFIED,
        sources=(),
        stcg_rate=Decimal("0.15"),
    )
    with pytest.raises(TaxPolicyUnavailable, match="missing required fields"):
        incomplete.require_complete(("stcg_rate", "ltcg_rate"), TaxPolicyGrade.UNVERIFIED)


def test_source_verified_policy_requires_a_primary_reference_for_each_field():
    with pytest.raises(ValueError, match="source-verified policy fields"):
        policy(include_sources=False)

    populated = {
        "stcg_rate": Decimal("0.15"),
        "ltcg_rate": Decimal("0.10"),
    }
    with pytest.raises(ValueError, match="primary legislation or tax-authority"):
        TaxPolicy(
            policy_id="secondary-only",
            family_id="secondary-family",
            revision_number=1,
            jurisdiction="IN",
            asset_class="listed_equity",
            policy_scope="capital_gains",
            effective_from=date(2024, 1, 1),
            effective_to=None,
            public_available_at=datetime(2024, 1, 1, tzinfo=UTC),
            system_ingested_at=datetime(2024, 1, 2, tzinfo=UTC),
            grade=TaxPolicyGrade.SOURCE_VERIFIED,
            sources=(
                TaxPolicySource(
                    field_name="stcg_rate",
                    source_id="blog",
                    locator="https://secondary.example",
                    kind=TaxPolicySourceKind.SECONDARY_REFERENCE,
                    content_sha256="b" * 64,
                ),
                source("ltcg_rate"),
            ),
            **populated,
        )


def test_source_verified_policy_requires_a_sha256_document_fingerprint():
    with pytest.raises(ValueError, match="SHA-256 content hash"):
        TaxPolicy(
            policy_id="missing-hash",
            family_id="hash-family",
            revision_number=1,
            jurisdiction="IN",
            asset_class="listed_equity",
            policy_scope="capital_gains",
            effective_from=date(2024, 1, 1),
            effective_to=None,
            public_available_at=datetime(2024, 1, 1, tzinfo=UTC),
            system_ingested_at=datetime(2024, 1, 2, tzinfo=UTC),
            grade=TaxPolicyGrade.SOURCE_VERIFIED,
            sources=(
                TaxPolicySource(
                    field_name="stcg_rate",
                    source_id="primary-law",
                    locator="https://official.example/section",
                    kind=TaxPolicySourceKind.PRIMARY_LEGISLATION,
                ),
            ),
            stcg_rate=Decimal("0.15"),
        )


def test_professional_review_requires_an_explicit_review_reference():
    with pytest.raises(ValueError, match="professional_review_ref"):
        TaxPolicy(
            policy_id="review-missing",
            family_id="review-family",
            revision_number=1,
            jurisdiction="IN",
            asset_class="listed_equity",
            policy_scope="capital_gains",
            effective_from=date(2024, 1, 1),
            effective_to=None,
            public_available_at=datetime(2024, 1, 1, tzinfo=UTC),
            system_ingested_at=datetime(2024, 1, 2, tzinfo=UTC),
            grade=TaxPolicyGrade.PROFESSIONAL_REVIEWED,
            sources=(),
        )


def test_registry_rejects_duplicate_ids_and_non_monotonic_revisions():
    first = policy("policy-r1", 1)
    registry = TaxPolicyRegistry([first])
    with pytest.raises(ValueError, match="duplicate tax policy ID"):
        registry.register(first)
    with pytest.raises(ValueError, match="revision_number must increase"):
        registry.register(policy("policy-r0", 1))


def test_naive_cutoff_and_invalid_effective_ranges_are_rejected():
    registry = TaxPolicyRegistry([policy()])
    with pytest.raises(ValueError, match="timezone-aware"):
        registry.resolve(
            "IN", "listed_equity", "capital_gains",
            date(2024, 3, 1), datetime(2024, 1, 13), REQUIRED,
        )
    with pytest.raises(ValueError, match="later than"):
        policy(
            "bad-range", 1,
            effective_from=date(2024, 3, 1),
            effective_to=date(2024, 3, 1),
        )


def test_tax_policy_rejects_non_finite_rates_and_amounts():
    valid = policy()
    with pytest.raises(ValueError, match="stcg_rate must be a finite Decimal"):
        replace(valid, stcg_rate=Decimal("NaN"))
    with pytest.raises(ValueError, match="ltcg_annual_exemption must be a finite non-negative Decimal"):
        replace(valid, ltcg_annual_exemption=Decimal("Infinity"))


def test_tax_policy_rejects_wrongly_typed_policy_controls_and_dates():
    valid = policy()
    with pytest.raises(ValueError, match="revision_number must be a positive integer"):
        replace(valid, revision_number=True)
    with pytest.raises(ValueError, match="long_term_holding_months must be a positive integer"):
        replace(valid, long_term_holding_months=True)
    with pytest.raises(TypeError, match="stcl_offsets_stcg must be a boolean"):
        replace(valid, stcl_offsets_stcg="false")
    with pytest.raises(TypeError, match="effective_from"):
        replace(valid, effective_from="2024-02-01")


def test_tax_policy_source_rejects_invalid_source_types_and_dates():
    with pytest.raises(ValueError, match="source field_name is required"):
        TaxPolicySource(
            field_name=None,
            source_id="primary:test",
            locator="https://official.example",
            kind=TaxPolicySourceKind.PRIMARY_LEGISLATION,
        )
    with pytest.raises(TypeError, match="publication_date"):
        TaxPolicySource(
            field_name="stcg_rate",
            source_id="primary:test",
            locator="https://official.example",
            kind=TaxPolicySourceKind.PRIMARY_LEGISLATION,
            publication_date="2024-01-01",
        )
    with pytest.raises(ValueError, match="source kind is invalid"):
        TaxPolicySource(
            field_name="stcg_rate",
            source_id="primary:test",
            locator="https://official.example",
            kind="untrusted_kind",
        )


def test_tax_policy_source_must_map_to_a_populated_known_policy_field():
    valid = policy()
    with pytest.raises(ValueError, match="unknown tax policy field"):
        replace(
            valid,
            sources=valid.sources + (
                TaxPolicySource(
                    field_name="unknown_field",
                    source_id="primary:unknown",
                    locator="https://official.example/unknown",
                    kind=TaxPolicySourceKind.PRIMARY_LEGISLATION,
                    content_sha256="b" * 64,
                ),
            ),
        )


def test_tax_policy_registry_rejects_malformed_resolution_arguments():
    registry = TaxPolicyRegistry([policy()])
    with pytest.raises(TypeError, match="transfer_date"):
        registry.resolve(
            "IN", "listed_equity", "capital_gains",
            "2024-03-01", datetime(2024, 1, 13, tzinfo=UTC), REQUIRED,
        )
    with pytest.raises(ValueError, match="required_fields must be a non-empty sequence"):
        registry.resolve(
            "IN", "listed_equity", "capital_gains",
            date(2024, 3, 1), datetime(2024, 1, 13, tzinfo=UTC), (),
        )
    with pytest.raises(ValueError, match="asset_class must be a non-empty string"):
        registry.resolve(
            "IN", None, "capital_gains",
            date(2024, 3, 1), datetime(2024, 1, 13, tzinfo=UTC), REQUIRED,
        )


def test_tax_policy_payload_roundtrip_revalidates_without_type_coercion():
    valid = policy()
    restored = TaxPolicy.from_payload(valid.to_payload())
    assert restored == valid

    bad_revision = valid.to_payload()
    bad_revision["revision_number"] = True
    with pytest.raises(ValueError, match="revision_number must be an integer"):
        TaxPolicy.from_payload(bad_revision)

    bad_flag = valid.to_payload()
    bad_flag["stcl_offsets_stcg"] = "false"
    with pytest.raises(ValueError, match="stcl_offsets_stcg must be a boolean"):
        TaxPolicy.from_payload(bad_flag)

    bad_number = valid.to_payload()
    bad_number["stcg_rate"] = 0.15
    with pytest.raises(ValueError, match="stcg_rate must be a decimal string"):
        TaxPolicy.from_payload(bad_number)


def test_tax_policy_payload_rejects_malformed_source_dates_and_source_shapes():
    payload = policy().to_payload()
    payload["sources"][0]["publication_date"] = 20240301
    with pytest.raises(ValueError, match="publication_date must be an ISO date string"):
        TaxPolicy.from_payload(payload)

    payload = policy().to_payload()
    payload["sources"] = {"field_name": "stcg_rate"}
    with pytest.raises(TypeError, match="sources must be a list or tuple"):
        TaxPolicy.from_payload(payload)
