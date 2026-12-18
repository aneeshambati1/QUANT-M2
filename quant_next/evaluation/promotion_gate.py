"""Evidence gate for research promotion; never promotes models automatically."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Sequence


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _probability(name: str, value: Decimal) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or not Decimal("0") <= value <= Decimal("1"):
        raise ValueError(f"{name} must be a finite Decimal in [0, 1]")


def _hash(name: str, value: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


@dataclass(frozen=True)
class TopKAttribution:
    k: int
    observation_count: int
    net_return_after_costs_and_taxes: Decimal

    def __post_init__(self) -> None:
        if isinstance(self.k, bool) or not isinstance(self.k, int) or self.k not in (1, 5, 10):
            raise ValueError("top-k attribution must be for k=1, 5 or 10")
        if (
            isinstance(self.observation_count, bool)
            or not isinstance(self.observation_count, int)
            or self.observation_count < 1
        ):
            raise ValueError("top-k observation_count must be a positive integer")
        if (
            not isinstance(self.net_return_after_costs_and_taxes, Decimal)
            or not self.net_return_after_costs_and_taxes.is_finite()
        ):
            raise ValueError("top-k net return must be a finite Decimal")


@dataclass(frozen=True)
class PromotionPolicy:
    """Pre-registered statistical/operational thresholds for a review gate."""

    policy_version: str = "promotion-review-v1"
    minimum_observations: int = 252
    minimum_walk_forward_folds: int = 5
    minimum_dsr_probability: Decimal = Decimal("0.95")
    maximum_pbo: Decimal = Decimal("0.10")
    maximum_spa_p_value: Decimal = Decimal("0.05")
    minimum_prospective_paper_sessions: int = 60
    maximum_unresolved_incidents: int = 0
    require_verified_pit_source: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.policy_version, str) or not self.policy_version.strip():
            raise ValueError("policy_version must be non-empty")
        for name, value in (
            ("minimum_observations", self.minimum_observations),
            ("minimum_walk_forward_folds", self.minimum_walk_forward_folds),
            ("minimum_prospective_paper_sessions", self.minimum_prospective_paper_sessions),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            isinstance(self.maximum_unresolved_incidents, bool)
            or not isinstance(self.maximum_unresolved_incidents, int)
            or self.maximum_unresolved_incidents < 0
        ):
            raise ValueError("maximum_unresolved_incidents must be a non-negative integer")
        _probability("minimum_dsr_probability", self.minimum_dsr_probability)
        _probability("maximum_pbo", self.maximum_pbo)
        _probability("maximum_spa_p_value", self.maximum_spa_p_value)
        if not isinstance(self.require_verified_pit_source, bool):
            raise TypeError("require_verified_pit_source must be a boolean")


@dataclass(frozen=True)
class PromotionEvidence:
    """Frozen references and metrics for one strategy/model review candidate."""

    manifest_sha256: str
    code_sha: str
    data_snapshot_sha256: str
    scenario_snapshot_sha256: str
    trial_ledger_sha256: str
    results_sha256: str
    trial_count_considered: int
    observation_count: int
    walk_forward_fold_count: int
    data_grade: str
    costs_included: bool
    taxes_included: bool
    dsr_probability: Decimal
    pbo: Decimal
    spa_p_value: Decimal
    net_annualized_return_after_costs_and_taxes: Decimal
    maximum_drawdown: Decimal
    top_k_attribution: tuple[TopKAttribution, ...]
    sealed_holdout_id: str
    sealed_holdout_sha256: str
    holdout_frozen_at: datetime
    holdout_evaluated_at: datetime
    holdout_reused: bool
    prospective_paper_sessions: int
    reconciled_paper_sessions: int
    unresolved_operational_incidents: int

    def __post_init__(self) -> None:
        for name in (
            "manifest_sha256", "data_snapshot_sha256", "scenario_snapshot_sha256",
            "trial_ledger_sha256", "results_sha256", "sealed_holdout_sha256",
        ):
            _hash(name, getattr(self, name))
        if not isinstance(self.code_sha, str) or not self.code_sha.strip():
            raise ValueError("code_sha is required")
        if not isinstance(self.sealed_holdout_id, str) or not self.sealed_holdout_id.strip():
            raise ValueError("sealed_holdout_id is required")
        if not isinstance(self.data_grade, str) or not self.data_grade.strip():
            raise ValueError("data_grade is required")
        if not isinstance(self.costs_included, bool) or not isinstance(self.taxes_included, bool):
            raise TypeError("costs_included and taxes_included must be booleans")
        if not isinstance(self.holdout_reused, bool):
            raise TypeError("holdout_reused must be a boolean")
        for name, value in (
            ("trial_count_considered", self.trial_count_considered),
            ("observation_count", self.observation_count),
            ("walk_forward_fold_count", self.walk_forward_fold_count),
            ("prospective_paper_sessions", self.prospective_paper_sessions),
            ("reconciled_paper_sessions", self.reconciled_paper_sessions),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (
            isinstance(self.unresolved_operational_incidents, bool)
            or not isinstance(self.unresolved_operational_incidents, int)
            or self.unresolved_operational_incidents < 0
        ):
            raise ValueError("unresolved_operational_incidents must be non-negative")
        for name, value in (
            ("dsr_probability", self.dsr_probability),
            ("pbo", self.pbo),
            ("spa_p_value", self.spa_p_value),
            ("maximum_drawdown", self.maximum_drawdown),
        ):
            _probability(name, value)
        if (
            not isinstance(self.net_annualized_return_after_costs_and_taxes, Decimal)
            or not self.net_annualized_return_after_costs_and_taxes.is_finite()
        ):
            raise ValueError("net annualized return must be a finite Decimal")
        for name, value in (
            ("holdout_frozen_at", self.holdout_frozen_at),
            ("holdout_evaluated_at", self.holdout_evaluated_at),
        ):
            if (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise ValueError(f"{name} must be timezone-aware")
        if self.holdout_frozen_at >= self.holdout_evaluated_at:
            raise ValueError("sealed holdout must be frozen before its evaluation")
        if not isinstance(self.top_k_attribution, tuple):
            raise TypeError("top_k_attribution must be a tuple")
        if any(not isinstance(item, TopKAttribution) for item in self.top_k_attribution):
            raise TypeError("top_k_attribution must contain TopKAttribution values")
        if len({item.k for item in self.top_k_attribution}) != len(self.top_k_attribution):
            raise ValueError("duplicate top-k attribution entries are not allowed")


@dataclass(frozen=True)
class PromotionAssessment:
    status: str
    policy_version: str
    trial_count_in_ledger: int
    evidence_sha256: str
    blocking_reasons: tuple[str, ...]
    passed_checks: tuple[str, ...]
    automatic_promotion: bool = field(default=False, init=False)
    independent_review_required: bool = field(default=True, init=False)

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "policy_version": self.policy_version,
            "trial_count_in_ledger": self.trial_count_in_ledger,
            "evidence_sha256": self.evidence_sha256,
            "blocking_reasons": list(self.blocking_reasons),
            "passed_checks": list(self.passed_checks),
            "automatic_promotion": False,
            "independent_review_required": True,
        }


def assess_promotion_evidence(
    evidence: PromotionEvidence,
    *,
    ledger_total_trials: int,
    policy: PromotionPolicy | None = None,
) -> PromotionAssessment:
    """Assess whether a candidate is eligible for independent human review.

    The supplied ledger count must include all started, completed and failed
    trials. A successful assessment is not a promotion decision or a claim of
    future profitability; it only means the evidence package is reviewable.
    """
    if not isinstance(evidence, PromotionEvidence):
        raise TypeError("evidence must be PromotionEvidence")
    settings = policy or PromotionPolicy()
    if isinstance(ledger_total_trials, bool) or not isinstance(ledger_total_trials, int) or ledger_total_trials < 0:
        raise ValueError("ledger_total_trials must be a non-negative integer")

    reasons: list[str] = []
    passed: list[str] = []
    if evidence.trial_count_considered != ledger_total_trials:
        reasons.append(
            "multiple-testing count does not match the append-only trial ledger "
            f"({evidence.trial_count_considered} != {ledger_total_trials})"
        )
    else:
        passed.append("complete trial count reconciled to ledger")

    if evidence.observation_count < settings.minimum_observations:
        reasons.append("chronological evaluation observations are below policy minimum")
    else:
        passed.append("minimum evaluation observations met")

    if evidence.walk_forward_fold_count < settings.minimum_walk_forward_folds:
        reasons.append("walk-forward fold count is below policy minimum")
    else:
        passed.append("walk-forward fold count met")

    if settings.require_verified_pit_source and evidence.data_grade != "verified_pit":
        reasons.append("data source grade is not verified_pit")
    else:
        passed.append("PIT source grade accepted")

    if not evidence.costs_included:
        reasons.append("transaction costs, fees and execution impact are not included")
    else:
        passed.append("costs and execution assumptions included")
    if not evidence.taxes_included:
        reasons.append("tax and statutory charges are not included")
    else:
        passed.append("tax and statutory charges included")

    if evidence.dsr_probability < settings.minimum_dsr_probability:
        reasons.append("Deflated Sharpe probability is below policy threshold")
    else:
        passed.append("Deflated Sharpe probability passed")
    if evidence.pbo > settings.maximum_pbo:
        reasons.append("PBO (Probability of Backtest Overfitting) exceeds policy threshold")
    else:
        passed.append("PBO passed")
    if evidence.spa_p_value > settings.maximum_spa_p_value:
        reasons.append("Hansen SPA p-value exceeds policy threshold")
    else:
        passed.append("Hansen SPA passed")

    if evidence.net_annualized_return_after_costs_and_taxes <= 0:
        reasons.append("net annualized return after costs and taxes is not positive")
    else:
        passed.append("net return after costs and taxes is positive")

    top_k = {row.k for row in evidence.top_k_attribution}
    if top_k != {1, 5, 10}:
        reasons.append("Ex-Top-1/5/10 attribution is incomplete")
    elif any(
        row.observation_count != evidence.observation_count
        for row in evidence.top_k_attribution
    ):
        reasons.append(
            "Ex-Top-1/5/10 attribution observation counts do not match "
            "the evaluation sample"
        )
    else:
        passed.append("Ex-Top-1/5/10 attribution supplied for the full evaluation sample")

    if evidence.holdout_reused:
        reasons.append("sealed holdout has been reused")
    else:
        passed.append("sealed holdout use is declared single-use")
    if evidence.prospective_paper_sessions < settings.minimum_prospective_paper_sessions:
        reasons.append("prospective paper session count is below policy minimum")
    else:
        passed.append("minimum prospective paper sessions met")
    if evidence.reconciled_paper_sessions < evidence.prospective_paper_sessions:
        reasons.append("not all prospective paper sessions are reconciled")
    else:
        passed.append("prospective paper sessions reconciled")
    if evidence.unresolved_operational_incidents > settings.maximum_unresolved_incidents:
        reasons.append("unresolved operational incidents exceed policy allowance")
    else:
        passed.append("operational incidents within policy allowance")

    # Commit the digest to every supplied evidence field and every effective
    # policy threshold. Hashing only snapshot IDs would let a caller alter
    # reported metrics, timestamps, or thresholds without changing the
    # assessment fingerprint.
    encoded = json.dumps(
        {
            "evidence": {
                "manifest_sha256": evidence.manifest_sha256,
                "code_sha": evidence.code_sha,
                "data_snapshot_sha256": evidence.data_snapshot_sha256,
                "scenario_snapshot_sha256": evidence.scenario_snapshot_sha256,
                "trial_ledger_sha256": evidence.trial_ledger_sha256,
                "results_sha256": evidence.results_sha256,
                "trial_count_considered": evidence.trial_count_considered,
                "observation_count": evidence.observation_count,
                "walk_forward_fold_count": evidence.walk_forward_fold_count,
                "data_grade": evidence.data_grade,
                "costs_included": evidence.costs_included,
                "taxes_included": evidence.taxes_included,
                "dsr_probability": str(evidence.dsr_probability),
                "pbo": str(evidence.pbo),
                "spa_p_value": str(evidence.spa_p_value),
                "net_annualized_return_after_costs_and_taxes": str(
                    evidence.net_annualized_return_after_costs_and_taxes
                ),
                "maximum_drawdown": str(evidence.maximum_drawdown),
                "top_k_attribution": [
                    {
                        "k": row.k,
                        "observation_count": row.observation_count,
                        "net_return_after_costs_and_taxes": str(
                            row.net_return_after_costs_and_taxes
                        ),
                    }
                    for row in evidence.top_k_attribution
                ],
                "sealed_holdout_id": evidence.sealed_holdout_id,
                "sealed_holdout_sha256": evidence.sealed_holdout_sha256,
                "holdout_frozen_at": evidence.holdout_frozen_at.isoformat(),
                "holdout_evaluated_at": evidence.holdout_evaluated_at.isoformat(),
                "holdout_reused": evidence.holdout_reused,
                "prospective_paper_sessions": evidence.prospective_paper_sessions,
                "reconciled_paper_sessions": evidence.reconciled_paper_sessions,
                "unresolved_operational_incidents": evidence.unresolved_operational_incidents,
            },
            "policy": {
                "policy_version": settings.policy_version,
                "minimum_observations": settings.minimum_observations,
                "minimum_walk_forward_folds": settings.minimum_walk_forward_folds,
                "minimum_dsr_probability": str(settings.minimum_dsr_probability),
                "maximum_pbo": str(settings.maximum_pbo),
                "maximum_spa_p_value": str(settings.maximum_spa_p_value),
                "minimum_prospective_paper_sessions": settings.minimum_prospective_paper_sessions,
                "maximum_unresolved_incidents": settings.maximum_unresolved_incidents,
                "require_verified_pit_source": settings.require_verified_pit_source,
            },
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    evidence_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return PromotionAssessment(
        status="ELIGIBLE_FOR_INDEPENDENT_REVIEW" if not reasons else "BLOCKED",
        policy_version=settings.policy_version,
        trial_count_in_ledger=ledger_total_trials,
        evidence_sha256=evidence_hash,
        blocking_reasons=tuple(reasons),
        passed_checks=tuple(passed),
    )

def assess_promotion_evidence_against_ledger(
    evidence: PromotionEvidence,
    ledger,
    *,
    policy: PromotionPolicy | None = None,
) -> PromotionAssessment:
    """Reconcile evidence against the actual verified append-only trial ledger.

    The ledger's get_events() path verifies event content hashes and legal
    STARTED -> COMPLETED/FAILED transitions before content_fingerprint()
    returns. All started, completed and failed trials contribute to the count.
    A caller-supplied fingerprint or count cannot override the actual ledger.
    """
    from quant_next.evaluation.trial_ledger import SQLiteTrialLedger

    if not isinstance(ledger, SQLiteTrialLedger):
        raise TypeError("ledger must be a SQLiteTrialLedger")
    ledger_count = ledger.total_trials()
    ledger_fingerprint = ledger.content_fingerprint()
    assessment = assess_promotion_evidence(
        evidence,
        ledger_total_trials=ledger_count,
        policy=policy,
    )
    if evidence.trial_ledger_sha256 == ledger_fingerprint:
        return assessment

    reason = "trial ledger content fingerprint does not match the submitted evidence"
    reasons = assessment.blocking_reasons + (reason,)
    chained = hashlib.sha256(
        (assessment.evidence_sha256 + ledger_fingerprint).encode("utf-8")
    ).hexdigest()
    return PromotionAssessment(
        status="BLOCKED",
        policy_version=assessment.policy_version,
        trial_count_in_ledger=ledger_count,
        evidence_sha256=chained,
        blocking_reasons=reasons,
        passed_checks=assessment.passed_checks,
    )


def assess_promotion_evidence_against_registries(
    evidence: PromotionEvidence,
    trial_ledger,
    holdout_registry,
    *,
    policy: PromotionPolicy | None = None,
) -> PromotionAssessment:
    """Verify promotion evidence against both append-only research registries.

    The holdout registry binds the frozen dataset and manifest to one recorded
    evaluation. The submitted result digest and timestamps must match that
    record; a caller-provided holdout_reused flag is never accepted alone.
    """
    from datetime import timezone
    from quant_next.evaluation.trial_ledger import SQLiteTrialLedger
    from quant_next.evaluation.sealed_holdout import SealedHoldoutRegistry

    if not isinstance(trial_ledger, SQLiteTrialLedger):
        raise TypeError("trial_ledger must be a SQLiteTrialLedger")
    if not isinstance(holdout_registry, SealedHoldoutRegistry):
        raise TypeError("holdout_registry must be a SealedHoldoutRegistry")

    assessment = assess_promotion_evidence_against_ledger(
        evidence, trial_ledger, policy=policy
    )
    reasons = list(assessment.blocking_reasons)
    passed = list(assessment.passed_checks)
    try:
        holdout = holdout_registry.get_holdout(evidence.sealed_holdout_id)
    except KeyError:
        reasons.append("sealed holdout is not present in the append-only registry")
    else:
        frozen_at = datetime.fromisoformat(holdout["frozen_at"])
        evaluated_at = (
            datetime.fromisoformat(holdout["evaluated_at"])
            if holdout["evaluated_at"] else None
        )
        if holdout["snapshot_sha256"] != evidence.sealed_holdout_sha256:
            reasons.append("sealed holdout snapshot digest does not match the registry")
        if holdout["manifest_sha256"] != evidence.manifest_sha256:
            reasons.append("sealed holdout manifest digest does not match the evidence")
        if frozen_at != evidence.holdout_frozen_at.astimezone(timezone.utc):
            reasons.append("sealed holdout freeze timestamp does not match the registry")
        if evaluated_at != evidence.holdout_evaluated_at.astimezone(timezone.utc):
            reasons.append("sealed holdout evaluation timestamp does not match the registry")
        if holdout["evaluation_sha256"] != evidence.results_sha256:
            reasons.append("sealed holdout result digest does not match the registry")
        if holdout["evaluation_count"] != 1:
            reasons.append("sealed holdout does not have exactly one recorded evaluation")
        if evidence.holdout_reused:
            reasons.append("sealed holdout has been declared reused")
        if not any(
            reason.startswith("sealed holdout") for reason in reasons
        ):
            passed.append("single-use sealed holdout reconciled to append-only registry")

    registry_digest = holdout_registry.content_fingerprint()
    combined = hashlib.sha256(
        (assessment.evidence_sha256 + registry_digest).encode("utf-8")
    ).hexdigest()
    return PromotionAssessment(
        status="ELIGIBLE_FOR_INDEPENDENT_REVIEW" if not reasons else "BLOCKED",
        policy_version=assessment.policy_version,
        trial_count_in_ledger=assessment.trial_count_in_ledger,
        evidence_sha256=combined,
        blocking_reasons=tuple(reasons),
        passed_checks=tuple(passed),
    )


