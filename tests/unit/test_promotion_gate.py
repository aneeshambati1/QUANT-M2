"""Tests for the non-automatic research promotion review gate."""
from datetime import datetime, timezone
from decimal import Decimal
from dataclasses import replace

import pytest

from quant_next.evaluation.promotion_gate import (
    PromotionEvidence,
    PromotionPolicy,
    TopKAttribution,
    assess_promotion_evidence,
    assess_promotion_evidence_against_ledger,
    assess_promotion_evidence_against_registries,
)
from quant_next.evaluation.experiment_manifest import ManifestBuilder
from quant_next.evaluation.trial_ledger import SQLiteTrialLedger


UTC = timezone.utc
HASH = "a" * 64


def _evidence(**overrides):
    values = dict(
        manifest_sha256="a" * 64,
        code_sha="release-candidate-123",
        data_snapshot_sha256="b" * 64,
        scenario_snapshot_sha256="c" * 64,
        trial_ledger_sha256="d" * 64,
        results_sha256="e" * 64,
        trial_count_considered=12,
        observation_count=800,
        walk_forward_fold_count=8,
        data_grade="verified_pit",
        costs_included=True,
        taxes_included=True,
        dsr_probability=Decimal("0.98"),
        pbo=Decimal("0.04"),
        spa_p_value=Decimal("0.02"),
        net_annualized_return_after_costs_and_taxes=Decimal("0.12"),
        maximum_drawdown=Decimal("0.18"),
        top_k_attribution=(
            TopKAttribution(1, 800, Decimal("0.03")),
            TopKAttribution(5, 800, Decimal("0.08")),
            TopKAttribution(10, 800, Decimal("0.10")),
        ),
        sealed_holdout_id="holdout-2027-frozen",
        sealed_holdout_sha256="f" * 64,
        holdout_frozen_at=datetime(2026, 12, 1, tzinfo=UTC),
        holdout_evaluated_at=datetime(2027, 1, 1, tzinfo=UTC),
        holdout_reused=False,
        prospective_paper_sessions=90,
        reconciled_paper_sessions=90,
        unresolved_operational_incidents=0,
    )
    values.update(overrides)
    return PromotionEvidence(**values)


def test_complete_evidence_is_eligible_only_for_independent_review():
    assessment = assess_promotion_evidence(
        _evidence(),
        ledger_total_trials=12,
    )

    assert assessment.status == "ELIGIBLE_FOR_INDEPENDENT_REVIEW"
    assert assessment.blocking_reasons == ()
    assert assessment.automatic_promotion is False
    assert assessment.independent_review_required is True
    assert assessment.as_dict()["automatic_promotion"] is False
    assert len(assessment.evidence_sha256) == 64


def test_evidence_fingerprint_commits_to_metrics_and_effective_policy():
    evidence = _evidence()
    baseline = assess_promotion_evidence(evidence, ledger_total_trials=12)

    changed_metric = assess_promotion_evidence(
        replace(evidence, dsr_probability=Decimal("0.97")),
        ledger_total_trials=12,
    )
    changed_code = assess_promotion_evidence(
        replace(evidence, code_sha="different-code-version"),
        ledger_total_trials=12,
    )
    changed_policy = assess_promotion_evidence(
        evidence,
        ledger_total_trials=12,
        policy=PromotionPolicy(minimum_observations=251),
    )

    assert changed_metric.evidence_sha256 != baseline.evidence_sha256
    assert changed_code.evidence_sha256 != baseline.evidence_sha256
    assert changed_policy.evidence_sha256 != baseline.evidence_sha256


def test_promotion_assessment_flags_cannot_be_overridden_by_constructor():
    assessment = assess_promotion_evidence(_evidence(), ledger_total_trials=12)
    assert assessment.automatic_promotion is False
    assert assessment.independent_review_required is True
    with pytest.raises(TypeError):
        type(assessment)(
            status=assessment.status,
            policy_version=assessment.policy_version,
            trial_count_in_ledger=assessment.trial_count_in_ledger,
            evidence_sha256=assessment.evidence_sha256,
            blocking_reasons=assessment.blocking_reasons,
            passed_checks=assessment.passed_checks,
            automatic_promotion=True,
        )

def test_multiple_testing_count_must_match_complete_append_only_ledger():
    assessment = assess_promotion_evidence(
        _evidence(trial_count_considered=11),
        ledger_total_trials=12,
    )

    assert assessment.status == "BLOCKED"
    assert any("does not match" in reason for reason in assessment.blocking_reasons)


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({"data_grade": "reconstructed"}, "data source grade"),
        ({"costs_included": False}, "transaction costs"),
        ({"taxes_included": False}, "tax and statutory"),
        ({"dsr_probability": Decimal("0.80")}, "Deflated Sharpe"),
        ({"pbo": Decimal("0.20")}, "PBO"),
        ({"spa_p_value": Decimal("0.20")}, "Hansen SPA"),
        ({"net_annualized_return_after_costs_and_taxes": Decimal("-0.01")}, "net annualized"),
        ({"holdout_reused": True}, "holdout has been reused"),
        ({"prospective_paper_sessions": 20}, "prospective paper session"),
        ({"reconciled_paper_sessions": 80}, "not all prospective"),
        ({"unresolved_operational_incidents": 1}, "unresolved operational incidents"),
    ],
)
def test_any_missing_or_failed_promotion_gate_blocks_review(override, expected):
    assessment = assess_promotion_evidence(
        _evidence(**override),
        ledger_total_trials=12,
    )

    assert assessment.status == "BLOCKED"
    assert any(expected in reason for reason in assessment.blocking_reasons)
    assert assessment.automatic_promotion is False


def test_ex_top_k_attribution_must_cover_one_five_and_ten():
    evidence = _evidence(top_k_attribution=(
        TopKAttribution(1, 800, Decimal("0.02")),
        TopKAttribution(5, 800, Decimal("0.04")),
    ))
    assessment = assess_promotion_evidence(evidence, ledger_total_trials=12)

    assert any("Ex-Top-1/5/10" in reason for reason in assessment.blocking_reasons)

def test_ex_top_k_attribution_must_cover_the_full_evaluation_sample():
    evidence = _evidence(top_k_attribution=(
        TopKAttribution(1, 800, Decimal("0.02")),
        TopKAttribution(5, 799, Decimal("0.04")),
        TopKAttribution(10, 800, Decimal("0.06")),
    ))
    assessment = assess_promotion_evidence(evidence, ledger_total_trials=12)

    assert assessment.status == "BLOCKED"
    assert any(
        "observation counts do not match" in reason
        for reason in assessment.blocking_reasons
    )


def test_policy_rejects_boolean_integer_thresholds_and_nonboolean_source_gate():
    with pytest.raises(ValueError, match="minimum_observations"):
        PromotionPolicy(minimum_observations=True)
    with pytest.raises(ValueError, match="maximum_unresolved_incidents"):
        PromotionPolicy(maximum_unresolved_incidents=True)
    with pytest.raises(TypeError, match="require_verified_pit_source"):
        PromotionPolicy(require_verified_pit_source="yes")


def test_top_k_requires_integer_k_and_drawdown_is_bounded():
    with pytest.raises(ValueError, match="k=1, 5 or 10"):
        TopKAttribution(Decimal("1"), 100, Decimal("0.01"))
    with pytest.raises(ValueError, match="maximum_drawdown"):
        _evidence(maximum_drawdown=Decimal("1.2"))


def test_holdout_must_be_frozen_before_evaluation_and_hashes_are_valid():
    with pytest.raises(ValueError, match="frozen before"):
        _evidence(
            holdout_frozen_at=datetime(2027, 1, 2, tzinfo=UTC),
            holdout_evaluated_at=datetime(2027, 1, 1, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="SHA-256"):
        _evidence(results_sha256="not-a-hash")


def test_assessment_rejects_negative_or_boolean_ledger_count():
    with pytest.raises(ValueError, match="ledger_total_trials"):
        assess_promotion_evidence(_evidence(), ledger_total_trials=True)
    with pytest.raises(ValueError, match="ledger_total_trials"):
        assess_promotion_evidence(_evidence(), ledger_total_trials=-1)

def _make_trial_ledger(path, count=12):
    ledger = SQLiteTrialLedger(path)
    for index in range(count):
        manifest = (
            ManifestBuilder(f"trial-{index}")
            .with_code_version("code-sha-fixture")
            .with_data_snapshot(f"snapshot-{index}")
            .with_parameters({"trial": index})
            .build()
        )
        trial_id = ledger.start_trial(manifest, metadata={"family": "baseline"})
        ledger.fail_trial(
            trial_id,
            error_type="FixtureOnly",
            message="Failed fixture remains part of multiple-testing count",
        )
    return ledger


def test_promotion_assessment_reconciles_count_and_fingerprint_to_real_trial_ledger(tmp_path):
    ledger = _make_trial_ledger(tmp_path / "promotion.sqlite", count=12)
    evidence = replace(
        _evidence(),
        trial_ledger_sha256=ledger.content_fingerprint(),
    )
    assessment = assess_promotion_evidence_against_ledger(evidence, ledger)

    assert ledger.total_trials() == 12
    assert assessment.status == "ELIGIBLE_FOR_INDEPENDENT_REVIEW"
    assert "complete trial count reconciled to ledger" in assessment.passed_checks
    assert assessment.automatic_promotion is False
    ledger.close()


def test_promotion_assessment_blocks_forged_or_stale_ledger_fingerprint(tmp_path):
    ledger = _make_trial_ledger(tmp_path / "promotion-mismatch.sqlite", count=12)
    evidence = _evidence()
    assessment = assess_promotion_evidence_against_ledger(evidence, ledger)

    assert assessment.status == "BLOCKED"
    assert any("fingerprint does not match" in reason for reason in assessment.blocking_reasons)
    assert assessment.trial_count_in_ledger == 12
    ledger.close()


def test_trial_ledger_fingerprint_changes_when_failed_trial_is_added(tmp_path):
    ledger = _make_trial_ledger(tmp_path / "promotion-growth.sqlite", count=1)
    first = ledger.content_fingerprint()
    manifest = (
        ManifestBuilder("later-failed-trial")
        .with_code_version("code-sha-fixture")
        .with_data_snapshot("snapshot-later")
        .build()
    )
    trial_id = ledger.start_trial(manifest)
    ledger.fail_trial(trial_id, error_type="Expected", message="included in full trial count")
    second = ledger.content_fingerprint()

    assert first != second
    assert ledger.total_trials() == 2
    ledger.close()




def test_promotion_gate_reconciles_single_use_sealed_holdout_registry(tmp_path):
    from quant_next.evaluation.sealed_holdout import SealedHoldoutRegistry

    evidence = _evidence()
    ledger = _make_trial_ledger(tmp_path / "registry-trials.sqlite", count=12)
    holdouts = SealedHoldoutRegistry(tmp_path / "sealed-holdouts.sqlite")
    holdouts.freeze_holdout(
        evidence.sealed_holdout_id,
        snapshot_sha256=evidence.sealed_holdout_sha256,
        manifest_sha256=evidence.manifest_sha256,
        frozen_at=evidence.holdout_frozen_at,
    )
    holdouts.record_evaluation(
        evidence.sealed_holdout_id,
        evaluation_sha256=evidence.results_sha256,
        evaluated_at=evidence.holdout_evaluated_at,
    )

    evidence = replace(
        evidence,
        trial_ledger_sha256=ledger.content_fingerprint(),
    )
    assessment = assess_promotion_evidence_against_registries(
        evidence, ledger, holdouts
    )

    assert assessment.status == "ELIGIBLE_FOR_INDEPENDENT_REVIEW"
    assert "single-use sealed holdout reconciled to append-only registry" in assessment.passed_checks
    assert assessment.automatic_promotion is False
    ledger.close()
    holdouts.close()


def test_promotion_gate_blocks_unregistered_or_mismatched_holdout(tmp_path):
    from quant_next.evaluation.sealed_holdout import SealedHoldoutRegistry

    evidence = _evidence()
    ledger = _make_trial_ledger(tmp_path / "unregistered-trials.sqlite", count=12)
    holdouts = SealedHoldoutRegistry(tmp_path / "unregistered-holdouts.sqlite")
    evidence = replace(
        evidence,
        trial_ledger_sha256=ledger.content_fingerprint(),
    )

    assessment = assess_promotion_evidence_against_registries(
        evidence, ledger, holdouts
    )

    assert assessment.status == "BLOCKED"
    assert any("not present in the append-only registry" in reason for reason in assessment.blocking_reasons)
    ledger.close()
    holdouts.close()
