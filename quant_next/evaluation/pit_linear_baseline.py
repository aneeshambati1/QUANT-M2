"""Research-only ridge baseline trained on matured point-in-time labels.

The model is intentionally not a DistributionalForecast and cannot be passed
to the paper allocator. It provides a reproducible first-stage point-forecast
benchmark. Production use requires purged chronological OOF evaluation,
distributional forecasts, independent calibration approval and a governed
model registry.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Mapping, Sequence, Optional
from types import MappingProxyType
from uuid import UUID

import numpy as np



_FEATURE_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
# Kept aligned with the DistributionalForecast horizon contract.
_SUPPORTED_HORIZONS = (21, 63, 126, 189, 252, 378)


@dataclass(frozen=True)
class PITTrainingExample:
    """One instrument/date feature snapshot and its fully matured forward label.

    target_start must follow the feature date. target_end is the final session
    needed to know the label. The trainer uses only labels whose target_end is
    strictly earlier than its training cutoff.
    """

    instrument_id: UUID
    feature_as_of: date
    target_start: date
    target_end: date
    target_horizon_sessions: int
    feature_snapshot_id: str
    feature_version: str
    features: Mapping[str, Decimal]
    target_return: Decimal
    label_snapshot_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        for name, value in (
            ("feature_as_of", self.feature_as_of),
            ("target_start", self.target_start),
            ("target_end", self.target_end),
        ):
            if type(value) is not date:
                raise TypeError(f"{name} must be a datetime.date")
        if not self.feature_as_of < self.target_start <= self.target_end:
            raise ValueError("label window must begin after the feature date and be ordered")
        if (
            isinstance(self.target_horizon_sessions, bool)
            or not isinstance(self.target_horizon_sessions, int)
            or self.target_horizon_sessions not in _SUPPORTED_HORIZONS
        ):
            raise ValueError(f"target_horizon_sessions must be one of {_SUPPORTED_HORIZONS}")
        if not isinstance(self.feature_snapshot_id, str) or not _SHA256.fullmatch(
            self.feature_snapshot_id
        ):
            raise ValueError("feature_snapshot_id must be a lowercase SHA-256 digest")
        if not isinstance(self.feature_version, str) or not self.feature_version.strip():
            raise ValueError("feature_version must be non-empty")
        if not isinstance(self.features, Mapping) or not self.features:
            raise ValueError("features must be a non-empty mapping")
        copied: dict[str, Decimal] = {}
        for name, value in self.features.items():
            if not isinstance(name, str) or not _FEATURE_NAME.fullmatch(name):
                raise ValueError(f"invalid feature name: {name!r}")
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"feature {name!r} must be a finite Decimal")
            copied[name] = value
        object.__setattr__(self, "features", MappingProxyType(copied))
        if not isinstance(self.target_return, Decimal) or not self.target_return.is_finite():
            raise ValueError("target_return must be a finite Decimal")
        if self.target_return <= Decimal("-1"):
            raise ValueError("simple target return must be greater than -100%")
        if self.label_snapshot_id is not None and not _SHA256.fullmatch(self.label_snapshot_id):
            raise ValueError("label_snapshot_id must be a lowercase SHA-256 digest or None")


@dataclass(frozen=True)
class PITLinearBaselinePrediction:
    """Research-only point prediction; intentionally has no allocation approval."""

    instrument_id: UUID
    feature_as_of: date
    training_cutoff: date
    horizon_sessions: int
    expected_return: Decimal
    model_id: str
    feature_version: str
    training_sample_count: int
    allocation_eligible: bool = field(default=False, init=False)


@dataclass(frozen=True)
class PITLinearRidgeConfig:
    ridge_alpha: Decimal = Decimal("1.0")
    minimum_samples: int = 30

    def __post_init__(self) -> None:
        if (
            not isinstance(self.ridge_alpha, Decimal)
            or not self.ridge_alpha.is_finite()
            or self.ridge_alpha <= 0
        ):
            raise ValueError("ridge_alpha must be a positive finite Decimal")
        if (
            isinstance(self.minimum_samples, bool)
            or not isinstance(self.minimum_samples, int)
            or self.minimum_samples < 3
        ):
            raise ValueError("minimum_samples must be an integer of at least 3")


@dataclass(frozen=True)
class PITLinearRidgeBaseline:
    """Deterministic standardised ridge model fitted only on matured PIT labels."""

    training_cutoff: date
    horizon_sessions: int
    feature_version: str
    feature_names: tuple[str, ...]
    feature_means: tuple[Decimal, ...]
    feature_scales: tuple[Decimal, ...]
    coefficients: tuple[Decimal, ...]
    intercept: Decimal
    ridge_alpha: Decimal
    training_sample_count: int
    training_start: date
    training_label_end: date
    model_id: str
    allocation_eligible: bool = field(default=False, init=False)

    @classmethod
    def fit(
        cls,
        examples: Sequence[PITTrainingExample],
        *,
        training_cutoff: date,
        config: PITLinearRidgeConfig | None = None,
    ) -> "PITLinearRidgeBaseline":
        """Fit one horizon using labels fully matured before the training cutoff.

        Rows with target_end on or after the cutoff are excluded. The model
        rejects overlapping target windows for the same instrument; callers
        must purge/embargo their training set rather than treating overlapping
        forward returns as independent observations.
        """
        if type(training_cutoff) is not date:
            raise TypeError("training_cutoff must be a datetime.date")
        settings = config or PITLinearRidgeConfig()
        rows = tuple(examples)
        if not rows:
            raise ValueError("at least one training example is required")
        if any(not isinstance(row, PITTrainingExample) for row in rows):
            raise TypeError("examples must contain PITTrainingExample values")

        matured = tuple(
            row for row in rows
            if row.feature_as_of < training_cutoff and row.target_end < training_cutoff
        )
        if len(matured) < settings.minimum_samples:
            raise ValueError(
                f"only {len(matured)} labels matured before the training cutoff; "
                f"{settings.minimum_samples} required"
            )

        horizons = {row.target_horizon_sessions for row in matured}
        versions = {row.feature_version for row in matured}
        schemas = {tuple(sorted(row.features)) for row in matured}
        if len(horizons) != 1:
            raise ValueError("training examples must contain exactly one forecast horizon")
        if len(versions) != 1:
            raise ValueError("training examples must use one feature version")
        if len(schemas) != 1:
            raise ValueError("training examples must use an identical feature schema")

        horizon = next(iter(horizons))
        feature_version = next(iter(versions))
        feature_names = next(iter(schemas))
        if len(matured) <= len(feature_names) + 1:
            raise ValueError("training sample count must exceed feature count plus intercept")

        seen_snapshots: set[tuple[UUID, date, str]] = set()
        per_instrument: dict[UUID, list[PITTrainingExample]] = {}
        for row in matured:
            identity = (row.instrument_id, row.feature_as_of, row.feature_snapshot_id)
            if identity in seen_snapshots:
                raise ValueError("duplicate instrument/date feature snapshot in training data")
            seen_snapshots.add(identity)
            per_instrument.setdefault(row.instrument_id, []).append(row)

        for instrument_id, instrument_rows in per_instrument.items():
            ordered = sorted(instrument_rows, key=lambda row: (row.target_start, row.target_end))
            previous_end: date | None = None
            for row in ordered:
                if previous_end is not None and row.target_start <= previous_end:
                    raise ValueError(
                        f"overlapping forward-label windows for instrument {instrument_id}; "
                        "purge/embargo the training rows"
                    )
                previous_end = row.target_end

        matured = tuple(sorted(
            matured,
            key=lambda row: (
                row.feature_as_of,
                row.instrument_id.hex,
                row.feature_snapshot_id,
            ),
        ))
        x = np.asarray(
            [[float(row.features[name]) for name in feature_names] for row in matured],
            dtype=np.float64,
        )
        y = np.asarray([float(row.target_return) for row in matured], dtype=np.float64)
        if not np.isfinite(x).all() or not np.isfinite(y).all():
            raise ValueError("training matrix contains non-finite values")

        means = x.mean(axis=0)
        scales = x.std(axis=0, ddof=0)
        scales = np.where(scales > 1e-12, scales, 1.0)
        standardized = (x - means) / scales
        design = np.column_stack((np.ones(len(matured), dtype=np.float64), standardized))
        penalty = np.eye(design.shape[1], dtype=np.float64) * float(settings.ridge_alpha)
        penalty[0, 0] = 0.0
        gram = design.T @ design + penalty
        try:
            beta = np.linalg.solve(gram, design.T @ y)
        except np.linalg.LinAlgError as exc:
            raise ValueError("ridge training matrix is numerically singular") from exc
        if not np.isfinite(beta).all():
            raise ValueError("ridge fit produced non-finite coefficients")

        training_payload = {
            "training_cutoff": training_cutoff.isoformat(),
            "horizon_sessions": horizon,
            "feature_version": feature_version,
            "feature_names": feature_names,
            "ridge_alpha": str(settings.ridge_alpha),
            "examples": [
                {
                    "instrument_id": str(row.instrument_id),
                    "feature_as_of": row.feature_as_of.isoformat(),
                    "target_start": row.target_start.isoformat(),
                    "target_end": row.target_end.isoformat(),
                    "target_return": str(row.target_return),
                    "feature_snapshot_id": row.feature_snapshot_id,
                    "label_snapshot_id": row.label_snapshot_id,
                    "features": {name: str(row.features[name]) for name in feature_names},
                }
                for row in matured
            ],
        }
        canonical = json.dumps(
            training_payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        model_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        return cls(
            training_cutoff=training_cutoff,
            horizon_sessions=horizon,
            feature_version=feature_version,
            feature_names=feature_names,
            feature_means=tuple(Decimal(str(value)) for value in means),
            feature_scales=tuple(Decimal(str(value)) for value in scales),
            coefficients=tuple(Decimal(str(value)) for value in beta[1:]),
            intercept=Decimal(str(beta[0])),
            ridge_alpha=settings.ridge_alpha,
            training_sample_count=len(matured),
            training_start=min(row.feature_as_of for row in matured),
            training_label_end=max(row.target_end for row in matured),
            model_id=model_id,
        )

    def predict(
        self,
        instrument_id: UUID,
        features: Mapping[str, Decimal],
        *,
        feature_as_of: date,
        feature_version: str,
    ) -> PITLinearBaselinePrediction:
        """Predict a future observation without producing allocation approval."""
        if not isinstance(instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        if type(feature_as_of) is not date or feature_as_of <= self.training_cutoff:
            raise ValueError("prediction features must be dated strictly after the training cutoff")
        if feature_version != self.feature_version:
            raise ValueError("prediction feature version does not match the trained model")
        if not isinstance(features, Mapping) or set(features) != set(self.feature_names):
            raise ValueError("prediction feature names must exactly match the trained schema")

        standardized: list[float] = []
        for index, name in enumerate(self.feature_names):
            value = features[name]
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"prediction feature {name!r} must be a finite Decimal")
            standardized.append(
                (float(value) - float(self.feature_means[index]))
                / float(self.feature_scales[index])
            )
        estimate = float(self.intercept) + sum(
            float(coefficient) * value
            for coefficient, value in zip(self.coefficients, standardized)
        )
        if not np.isfinite(estimate):
            raise ValueError("prediction is not finite")
        return PITLinearBaselinePrediction(
            instrument_id=instrument_id,
            feature_as_of=feature_as_of,
            training_cutoff=self.training_cutoff,
            horizon_sessions=self.horizon_sessions,
            expected_return=Decimal(str(estimate)),
            model_id=self.model_id,
            feature_version=self.feature_version,
            training_sample_count=self.training_sample_count,
        )
