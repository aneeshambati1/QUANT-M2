from datetime import date

import pytest

from quant_next.evaluation.purged_walk_forward import (
    PITLabelWindow,
    WalkForwardSplitRejected,
    build_purged_walk_forward_folds,
)


def test_purge_uses_actual_label_and_dependence_end_dates():
    samples = (
        PITLabelWindow("safe", date(2025, 1, 1), date(2025, 1, 4), date(2025, 1, 6)),
        PITLabelWindow("label-overlap", date(2025, 1, 2), date(2025, 1, 12), date(2025, 1, 13)),
        PITLabelWindow("dependence-overlap", date(2025, 1, 3), date(2025, 1, 8), date(2025, 1, 11)),
        PITLabelWindow("validation", date(2025, 1, 10), date(2025, 1, 15), date(2025, 1, 18)),
    )
    folds = build_purged_walk_forward_folds(
        samples, ((date(2025, 1, 10), date(2025, 1, 15)),)
    )
    fold = folds[0]
    assert fold.training_sample_ids == ("safe",)
    assert fold.purged_sample_ids == ("label-overlap", "dependence-overlap")
    assert fold.validation_sample_ids == ("validation",)
    assert fold.embargo_end_session == date(2025, 1, 18)


def test_later_fold_can_reuse_prior_validation_sample_after_its_dependence_end():
    samples = (
        PITLabelWindow("train", date(2025, 1, 1), date(2025, 1, 3), date(2025, 1, 4)),
        PITLabelWindow("prior-validation", date(2025, 1, 5), date(2025, 1, 6), date(2025, 1, 7)),
        PITLabelWindow("new-validation", date(2025, 1, 9), date(2025, 1, 10), date(2025, 1, 11)),
    )
    folds = build_purged_walk_forward_folds(
        samples,
        (
            (date(2025, 1, 5), date(2025, 1, 6)),
            (date(2025, 1, 9), date(2025, 1, 10)),
        ),
    )
    assert folds[0].training_sample_ids == ("train",)
    assert folds[1].training_sample_ids == ("train", "prior-validation")


def test_fold_rejects_no_leakage_safe_training_rows():
    samples = (
        PITLabelWindow("too-recent", date(2025, 1, 5), date(2025, 1, 11), date(2025, 1, 12)),
        PITLabelWindow("validation", date(2025, 1, 10), date(2025, 1, 15), date(2025, 1, 16)),
    )
    with pytest.raises(WalkForwardSplitRejected, match="no leakage-safe"):
        build_purged_walk_forward_folds(
            samples, ((date(2025, 1, 10), date(2025, 1, 15)),)
        )
