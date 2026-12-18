"""Point-in-time purged/embargoed chronological validation splits.

The splitter consumes the realized label end and dependence end for each
sample. It does not use a fixed purge length or guess a label horizon.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Sequence, Tuple


class WalkForwardSplitRejected(ValueError):
    """Raised when a chronological split cannot be made without leakage."""


@dataclass(frozen=True)
class PITLabelWindow:
    """Actual temporal footprint of one supervised sample."""

    sample_id: str
    decision_session: date
    label_end_session: date
    dependence_end_session: date

    def __post_init__(self) -> None:
        if not isinstance(self.sample_id, str) or not self.sample_id.strip():
            raise ValueError("sample_id must be non-empty")
        for name, value in (
            ("decision_session", self.decision_session),
            ("label_end_session", self.label_end_session),
            ("dependence_end_session", self.dependence_end_session),
        ):
            if type(value) is not date:
                raise TypeError(f"{name} must be datetime.date")
        if self.label_end_session < self.decision_session:
            raise ValueError("label_end_session cannot precede decision_session")
        if self.dependence_end_session < self.label_end_session:
            raise ValueError("dependence_end_session cannot precede label_end_session")


@dataclass(frozen=True)
class PurgedWalkForwardFold:
    validation_start: date
    validation_end: date
    training_sample_ids: Tuple[str, ...]
    validation_sample_ids: Tuple[str, ...]
    purged_sample_ids: Tuple[str, ...]
    embargo_end_session: date


def build_purged_walk_forward_folds(
    samples: Sequence[PITLabelWindow],
    validation_windows: Sequence[Tuple[date, date]],
) -> Tuple[PurgedWalkForwardFold, ...]:
    """Create expanding-window folds using each sample's actual label/dependence span.

    Training data is strictly earlier than the validation window. A historical
    training sample is purged whenever its label or dependence footprint reaches
    the validation start. The fold's embargo end is the latest dependence end
    among validation samples; later folds may only reuse those observations once
    that date has passed.

    This is a split utility for upstream model fitting/calibration. The canonical
    paper-engine replay consumes forecasts already created under these splits.
    """
    rows = tuple(samples)
    windows = tuple(validation_windows)
    if not rows:
        raise ValueError("PIT label windows are required")
    if not windows:
        raise ValueError("validation windows are required")
    if any(not isinstance(row, PITLabelWindow) for row in rows):
        raise TypeError("samples must contain PITLabelWindow values")
    ids = [row.sample_id for row in rows]
    if len(set(ids)) != len(ids):
        raise ValueError("sample IDs must be unique")
    ordered_rows = tuple(sorted(rows, key=lambda row: (row.decision_session, row.sample_id)))
    if any(
        right.decision_session < left.decision_session
        for left, right in zip(ordered_rows, ordered_rows[1:])
    ):
        raise WalkForwardSplitRejected("samples must be chronologically ordered")

    normalized_windows = []
    previous_end = None
    for start, end in windows:
        if type(start) is not date or type(end) is not date:
            raise TypeError("validation window boundaries must be datetime.date")
        if end < start:
            raise ValueError("validation window end cannot precede its start")
        if previous_end is not None and start <= previous_end:
            raise ValueError("validation windows must be strictly ordered and non-overlapping")
        normalized_windows.append((start, end))
        previous_end = end

    folds = []
    for start, end in normalized_windows:
        validation = tuple(
            row for row in ordered_rows
            if start <= row.decision_session <= end
        )
        if not validation:
            raise WalkForwardSplitRejected(
                f"validation window {start}..{end} has no samples"
            )
        historical = tuple(row for row in ordered_rows if row.decision_session < start)
        training = tuple(
            row for row in historical
            if row.label_end_session < start
            and row.dependence_end_session < start
        )
        purged = tuple(
            row for row in historical
            if row.label_end_session >= start
            or row.dependence_end_session >= start
        )
        if not training:
            raise WalkForwardSplitRejected(
                f"validation window {start}..{end} has no leakage-safe training samples"
            )
        embargo_end = max(row.dependence_end_session for row in validation)
        folds.append(PurgedWalkForwardFold(
            validation_start=start,
            validation_end=end,
            training_sample_ids=tuple(row.sample_id for row in training),
            validation_sample_ids=tuple(row.sample_id for row in validation),
            purged_sample_ids=tuple(row.sample_id for row in purged),
            embargo_end_session=embargo_end,
        ))
    return tuple(folds)


__all__ = [
    "PITLabelWindow",
    "PurgedWalkForwardFold",
    "WalkForwardSplitRejected",
    "build_purged_walk_forward_folds",
]
