"""Point-in-time, sector-aware multi-factor cross-sectional research ranking.

Research-only: produces factor exposures and ranks from immutable PIT feature
revisions. It does not estimate expected returns, infer probabilities,
authorize allocations, or promote a strategy.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping, Sequence
from uuid import UUID

from quant_next.truth.pit_feature_store import PITFeatureSnapshot, PITFeatureStore, PITFeatureValue
from quant_next.truth.pit_model import TemporalMode

_ZERO = Decimal("0")
_ONE = Decimal("1")
_ROBUST_NORMAL_SCALE = Decimal("0.6744897501960817")
_DEFAULT_CLIP = Decimal("3")
_SHA256_LENGTH = 64
_FEATURE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PIT_REVISION_RE = re.compile(r"^[0-9a-f]{32}$")


def _aware(name: str, value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _sha256(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _median(values: Sequence[Decimal]) -> Decimal:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("median requires at least one value")
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / Decimal("2")


@dataclass(frozen=True)
class FactorFeatureSpec:
    name: str
    direction: int = 1
    weight: Decimal = Decimal("1")

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("factor feature name must be non-empty")
        if isinstance(self.direction, bool) or self.direction not in (-1, 1):
            raise ValueError("factor feature direction must be -1 or 1")
        if not isinstance(self.weight, Decimal) or not self.weight.is_finite() or self.weight <= 0:
            raise ValueError("factor feature weight must be a positive finite Decimal")


@dataclass(frozen=True)
class FactorGroupSpec:
    name: str
    weight: Decimal
    features: tuple[FactorFeatureSpec, ...]
    minimum_features: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _FEATURE_NAME_RE.fullmatch(self.name):
            raise ValueError("factor group name must be a lowercase snake_case identifier")
        if not isinstance(self.weight, Decimal) or not self.weight.is_finite() or self.weight <= 0:
            raise ValueError("factor group weight must be a positive finite Decimal")
        if not isinstance(self.features, tuple) or not self.features:
            raise ValueError("factor group features must be a non-empty tuple")
        if any(not isinstance(item, FactorFeatureSpec) for item in self.features):
            raise TypeError("factor group features must contain FactorFeatureSpec values")
        names = [item.name for item in self.features]
        if len(names) != len(set(names)):
            raise ValueError("factor feature names must be unique inside a group")
        if isinstance(self.minimum_features, bool) or not isinstance(self.minimum_features, int) or not 1 <= self.minimum_features <= len(self.features):
            raise ValueError("minimum_features must be between one and the feature count")


def default_factor_groups() -> tuple[FactorGroupSpec, ...]:
    """Transparent starting factors; weights are not optimized on returns."""
    return (
        FactorGroupSpec("momentum", Decimal("1"), (
            FactorFeatureSpec("momentum_12_1", 1, Decimal("1")),
            FactorFeatureSpec("momentum_6_2", 1, Decimal("0.75")),
            FactorFeatureSpec("momentum_12_7", 1, Decimal("0.75")),
            FactorFeatureSpec("price_vs_sma_50", 1, Decimal("0.5")),
        )),
        FactorGroupSpec("quality", Decimal("1"), (
            FactorFeatureSpec("return_on_equity", 1),
            FactorFeatureSpec("return_on_invested_capital", 1),
            FactorFeatureSpec("accruals_ratio", -1),
        ), minimum_features=2),
        FactorGroupSpec("value", Decimal("1"), (
            FactorFeatureSpec("earnings_yield", 1),
            FactorFeatureSpec("book_to_price", 1),
        )),
        FactorGroupSpec("low_volatility", Decimal("1"), (
            FactorFeatureSpec("realized_volatility_63", -1, Decimal("0.5")),
            FactorFeatureSpec("realized_volatility_252", -1, Decimal("1")),
        )),
    )


@dataclass(frozen=True)
class PITSectorClassification:
    """Effective-dated, source-attributed sector assignment for neutralization."""

    sector: str
    effective_at: datetime
    public_available_at: datetime | None
    system_ingested_at: datetime
    source_id: str
    source_hash: str
    revision_id: str
    availability_uncertain: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.sector, str) or not self.sector.strip():
            raise ValueError("sector classification must be non-empty")
        _aware("sector effective_at", self.effective_at)
        _aware("sector system_ingested_at", self.system_ingested_at)
        if self.public_available_at is not None:
            _aware("sector public_available_at", self.public_available_at)
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ValueError("sector source_id must be non-empty")
        if not isinstance(self.revision_id, str) or not _PIT_REVISION_RE.fullmatch(self.revision_id):
            raise ValueError("sector revision_id must be a lowercase 32-character PIT revision ID")
        if (not isinstance(self.source_hash, str) or len(self.source_hash) != _SHA256_LENGTH
                or any(char not in "0123456789abcdef" for char in self.source_hash)):
            raise ValueError("sector source_hash must be lowercase SHA-256")
        if not isinstance(self.availability_uncertain, bool):
            raise TypeError("sector availability_uncertain must be a boolean")


@dataclass(frozen=True)
class PITFactorObservation:
    instrument_id: UUID
    symbol: str
    sector: str
    features: Mapping[str, PITFeatureValue]
    sector_evidence: PITSectorClassification | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise ValueError("symbol must be non-empty")
        if not isinstance(self.sector, str) or not self.sector.strip():
            raise ValueError("sector must be non-empty; use UNCLASSIFIED explicitly")
        if not isinstance(self.features, Mapping) or not self.features:
            raise ValueError("features must be a non-empty mapping")
        copied: dict[str, PITFeatureValue] = {}
        for name, value in self.features.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("feature mapping keys must be non-empty strings")
            if not isinstance(value, PITFeatureValue):
                raise TypeError(f"feature {name} must be a PITFeatureValue")
            if name != value.feature_name:
                raise ValueError("feature mapping key must match PITFeatureValue.feature_name")
            if value.instrument_id != self.instrument_id:
                raise ValueError("feature instrument_id does not match its observation")
            if not value.feature_version or not value.input_snapshot_id:
                raise ValueError("PIT feature version and input snapshot are required")
            if not isinstance(value.revision_id, str) or not _PIT_REVISION_RE.fullmatch(value.revision_id):
                raise ValueError("PIT feature revision_id must be a lowercase 32-character PIT revision ID")
            if not isinstance(value.source_hash, str) or len(value.source_hash) != _SHA256_LENGTH or any(c not in "0123456789abcdef" for c in value.source_hash):
                raise ValueError("PIT feature source_hash must be lowercase SHA-256")
            copied[name] = value
        if len({v.feature_version for v in copied.values()}) != 1 or len({v.input_snapshot_id for v in copied.values()}) != 1:
            raise ValueError("all features for a security must share one version and input snapshot")
        if self.sector_evidence is not None:
            if not isinstance(self.sector_evidence, PITSectorClassification):
                raise TypeError("sector_evidence must be a PITSectorClassification or None")
            if self.sector != self.sector_evidence.sector:
                raise ValueError("sector name does not match the PIT sector evidence")
        object.__setattr__(self, "features", MappingProxyType(copied))


@dataclass(frozen=True)
class PITFactorConfig:
    groups: tuple[FactorGroupSpec, ...] = field(default_factory=default_factor_groups)
    neutralization: str = "sector"
    minimum_cross_section: int = 20
    minimum_sector_members: int = 5
    minimum_active_groups: int = 2
    minimum_feature_coverage: Decimal = Decimal("0.60")
    robust_z_clip: Decimal = _DEFAULT_CLIP

    def __post_init__(self) -> None:
        if not isinstance(self.groups, tuple) or not self.groups or any(not isinstance(g, FactorGroupSpec) for g in self.groups):
            raise TypeError("groups must be a non-empty tuple of FactorGroupSpec values")
        group_names = [g.name for g in self.groups]
        if len(group_names) != len(set(group_names)):
            raise ValueError("factor group names must be unique")
        feature_names = [f.name for g in self.groups for f in g.features]
        if len(feature_names) != len(set(feature_names)):
            raise ValueError("a PIT feature may belong to only one factor group")
        if self.neutralization not in {"sector", "global"}:
            raise ValueError("neutralization must be 'sector' or 'global'")
        for name, value in (("minimum_cross_section", self.minimum_cross_section), ("minimum_sector_members", self.minimum_sector_members), ("minimum_active_groups", self.minimum_active_groups)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 2:
                raise ValueError(f"{name} must be an integer of at least 2")
        if self.minimum_active_groups > len(self.groups):
            raise ValueError("minimum_active_groups cannot exceed the number of factor groups")
        if not isinstance(self.minimum_feature_coverage, Decimal) or not self.minimum_feature_coverage.is_finite() or not _ZERO < self.minimum_feature_coverage <= _ONE:
            raise ValueError("minimum_feature_coverage must be in (0, 1]")
        if not isinstance(self.robust_z_clip, Decimal) or not self.robust_z_clip.is_finite() or self.robust_z_clip <= 0:
            raise ValueError("robust_z_clip must be a positive finite Decimal")


@dataclass(frozen=True)
class PITFactorScore:
    instrument_id: UUID
    symbol: str
    sector: str
    rank: int
    percentile: Decimal
    composite_score: Decimal
    group_scores: tuple[tuple[str, Decimal], ...]
    active_group_count: int
    source_feature_names: tuple[str, ...]
    source_revision_ids: tuple[str, ...]
    input_snapshot_id: str
    allocation_eligible: bool = field(default=False, init=False)


@dataclass(frozen=True)
class PITFactorReport:
    effective_cutoff: datetime
    knowledge_cutoff: datetime
    temporal_mode: str
    neutralization: str
    input_observation_count: int
    scored_observation_count: int
    active_groups: tuple[str, ...]
    inactive_group_reasons: tuple[tuple[str, str], ...]
    active_features: tuple[str, ...]
    excluded_feature_reasons: tuple[tuple[str, str], ...]
    input_snapshot_sha256: str
    allocation_eligible: bool = field(default=False, init=False)
    profitability_validated: bool = field(default=False, init=False)


@dataclass(frozen=True)
class PITFactorResearchResult:
    scores: tuple[PITFactorScore, ...]
    report: PITFactorReport


class PITFactorInputRejected(ValueError):
    """PIT factor input cannot be safely used at the requested cutoff."""


class PITCrossSectionalFactorRanker:
    """Robust, sector-neutral factor ranking over immutable PIT revisions.

    The scorer uses median/MAD standardization and bounded z-scores. It never
    forward-fills, backfills, or imputes missing values. Small sector cohorts
    remain unscored rather than silently falling back to global values.
    """

    def __init__(self, config: PITFactorConfig | None = None) -> None:
        self.config = config or PITFactorConfig()

    def rank(self, observations: Sequence[PITFactorObservation], *, effective_cutoff: datetime, knowledge_cutoff: datetime, mode: TemporalMode) -> PITFactorResearchResult:
        _aware("effective_cutoff", effective_cutoff)
        _aware("knowledge_cutoff", knowledge_cutoff)
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must explicitly be a TemporalMode")
        rows = tuple(observations)
        if not rows or any(not isinstance(row, PITFactorObservation) for row in rows):
            raise PITFactorInputRejected("observations must contain PITFactorObservation values")
        if len(rows) < self.config.minimum_cross_section:
            raise PITFactorInputRejected(f"cross-section has {len(rows)} rows; requires {self.config.minimum_cross_section}")
        ids = [row.instrument_id for row in rows]
        symbols = [row.symbol.strip().upper() for row in rows]
        if len(ids) != len(set(ids)) or len(symbols) != len(set(symbols)):
            raise PITFactorInputRejected("duplicate instrument IDs or symbols are not allowed")
        self._validate_feature_clocks(rows, effective_cutoff, knowledge_cutoff, mode)
        snapshot = self._snapshot_digest(rows, effective_cutoff, knowledge_cutoff, mode, self.config)

        by_id = {row.instrument_id: row for row in rows}
        group_scores_by_id: dict[UUID, dict[str, Decimal]] = {row.instrument_id: {} for row in rows}
        active_features: list[str] = []
        excluded_reasons: list[tuple[str, str]] = []
        active_groups: list[str] = []
        inactive_groups: list[tuple[str, str]] = []

        for group in self.config.groups:
            feature_z: dict[str, dict[UUID, Decimal]] = {}
            for feature in group.features:
                values = {row.instrument_id: row.features[feature.name].value for row in rows if feature.name in row.features}
                coverage = Decimal(len(values)) / Decimal(len(rows))
                if len(values) < self.config.minimum_cross_section:
                    excluded_reasons.append((feature.name, "insufficient_cross_section"))
                    continue
                if coverage < self.config.minimum_feature_coverage:
                    excluded_reasons.append((feature.name, "coverage_below_minimum"))
                    continue
                z_scores = self._standardize(values, by_id, feature.direction)
                if len(z_scores) < self.config.minimum_cross_section:
                    excluded_reasons.append((feature.name, "insufficient_neutralization_cohort_size"))
                    continue
                feature_z[feature.name] = z_scores
                active_features.append(feature.name)

            if len(feature_z) < group.minimum_features:
                inactive_groups.append((group.name, "insufficient_active_features"))
                continue
            group_members = 0
            for row in rows:
                available = [(feature, feature_z[feature.name][row.instrument_id]) for feature in group.features if feature.name in feature_z and row.instrument_id in feature_z[feature.name]]
                if len(available) < group.minimum_features:
                    continue
                total_weight = sum((feature.weight for feature, _ in available), _ZERO)
                group_score = sum((feature.weight * score for feature, score in available), _ZERO) / total_weight
                group_scores_by_id[row.instrument_id][group.name] = group_score
                group_members += 1
            if group_members < self.config.minimum_cross_section:
                inactive_groups.append((group.name, "insufficient_neutralized_members"))
                for row in rows:
                    group_scores_by_id[row.instrument_id].pop(group.name, None)
                continue
            active_groups.append(group.name)

        if len(active_groups) < self.config.minimum_active_groups:
            raise PITFactorInputRejected(f"not enough active factor groups: {len(active_groups)} active, {self.config.minimum_active_groups} required")

        group_specs = {group.name: group for group in self.config.groups}
        scored: list[tuple[PITFactorObservation, Decimal, dict[str, Decimal]]] = []
        for row in rows:
            values = group_scores_by_id[row.instrument_id]
            if len(values) < self.config.minimum_active_groups:
                continue
            total_weight = sum((group_specs[name].weight for name in values), _ZERO)
            composite = sum((group_specs[name].weight * score for name, score in values.items()), _ZERO) / total_weight
            scored.append((row, composite, dict(values)))
        if len(scored) < self.config.minimum_cross_section:
            raise PITFactorInputRejected(f"only {len(scored)} securities have enough factor coverage; requires {self.config.minimum_cross_section}")

        ordered = sorted(scored, key=lambda item: (-item[1], item[0].instrument_id.hex))
        count = len(ordered)
        # Give equal composite scores the same mid-rank percentile. The
        # instrument ID remains a deterministic output-order tie-breaker only;
        # it must not manufacture a stronger signal for one tied security.
        percentiles: dict[UUID, Decimal] = {}
        cursor = 0
        while cursor < count:
            end = cursor + 1
            while end < count and ordered[end][1] == ordered[cursor][1]:
                end += 1
            average_zero_based_rank = Decimal(cursor + end - 1) / Decimal("2")
            percentile = (
                (_ONE * Decimal(count - 1) - average_zero_based_rank)
                / Decimal(count - 1)
                if count > 1 else Decimal("0.5")
            )
            for tied_row, _, _ in ordered[cursor:end]:
                percentiles[tied_row.instrument_id] = percentile
            cursor = end

        output: list[PITFactorScore] = []
        for index, (row, composite, group_values) in enumerate(ordered, start=1):
            percentile = percentiles[row.instrument_id]
            group_spec_by_name = {group.name: group for group in self.config.groups}
            used_feature_names = tuple(sorted({
                feature.name
                for group_name in group_values
                for feature in group_spec_by_name[group_name].features
                if feature.name in row.features
            }))
            revision_set = {
                row.features[name].revision_id for name in used_feature_names
            }
            if self.config.neutralization == "sector" and row.sector_evidence is not None:
                revision_set.add(row.sector_evidence.revision_id)
            revisions = tuple(sorted(revision_set))
            snapshot_id = next(iter(row.features.values())).input_snapshot_id
            output.append(PITFactorScore(
                instrument_id=row.instrument_id,
                symbol=row.symbol,
                sector=row.sector,
                rank=index,
                percentile=percentile,
                composite_score=composite,
                group_scores=tuple(sorted(group_values.items())),
                active_group_count=len(group_values),
                source_feature_names=used_feature_names,
                source_revision_ids=revisions,
                input_snapshot_id=snapshot_id,
            ))

        report = PITFactorReport(
            effective_cutoff=effective_cutoff,
            knowledge_cutoff=knowledge_cutoff,
            temporal_mode=mode.value,
            neutralization=self.config.neutralization,
            input_observation_count=len(rows),
            scored_observation_count=len(output),
            active_groups=tuple(active_groups),
            inactive_group_reasons=tuple(inactive_groups),
            active_features=tuple(sorted(set(active_features))),
            excluded_feature_reasons=tuple(sorted(excluded_reasons)),
            input_snapshot_sha256=snapshot,
        )
        return PITFactorResearchResult(tuple(output), report)

    def persist(
        self,
        result: PITFactorResearchResult,
        observations: Sequence[PITFactorObservation],
        feature_store: PITFeatureStore,
    ) -> tuple[str, ...]:
        """Persist composite and group scores back into the canonical PIT feature store.

        Derived scores retain the cross-sectional input digest as their
        input_snapshot_id. Their effective/public/system clocks are no earlier
        than the latest source feature or sector-classification clock used for
        that security. This makes scores available to subsequent PIT training
        datasets without converting them into executable trading signals.
        """
        if not isinstance(result, PITFactorResearchResult):
            raise TypeError("result must be a PITFactorResearchResult")
        if not isinstance(feature_store, PITFeatureStore):
            raise TypeError("feature_store must be a PITFeatureStore")
        rows = tuple(observations)
        by_id = {row.instrument_id: row for row in rows if isinstance(row, PITFactorObservation)}
        if len(by_id) != len(rows):
            raise TypeError("observations must contain unique PITFactorObservation values")
        try:
            temporal_mode = TemporalMode(result.report.temporal_mode)
        except (TypeError, ValueError) as exc:
            raise PITFactorInputRejected("factor result has an unsupported temporal mode") from exc
        # Recompute the complete ranking before persistence. This binds the
        # result to the exact observation set, PIT clocks, sector revisions,
        # and factor methodology; a caller cannot pair old scores with new
        # observations merely because the instrument IDs still match.
        verified_result = self.rank(
            rows,
            effective_cutoff=result.report.effective_cutoff,
            knowledge_cutoff=result.report.knowledge_cutoff,
            mode=temporal_mode,
        )
        if verified_result != result:
            raise PITFactorInputRejected(
                "factor result does not match the supplied PIT observations and current ranker configuration"
            )
        score_ids = {score.instrument_id for score in result.scores}
        if not score_ids or not score_ids.issubset(by_id):
            raise ValueError("every scored instrument must exist in the supplied observations")
        if not isinstance(result.report.input_snapshot_sha256, str) or len(result.report.input_snapshot_sha256) != _SHA256_LENGTH:
            raise ValueError("factor result input snapshot digest is invalid")

        revision_ids: list[str] = []
        for score in result.scores:
            observation = by_id[score.instrument_id]
            used_features = [
                observation.features[name]
                for name in score.source_feature_names
                if name in observation.features
            ]
            if not used_features:
                raise ValueError(f"{score.symbol} has no active source features to persist")
            effective_times = [value.effective_at for value in used_features]
            system_times = [value.system_ingested_at for value in used_features]
            public_times = [value.public_available_at for value in used_features]
            if observation.sector_evidence is not None:
                effective_times.append(observation.sector_evidence.effective_at)
                system_times.append(observation.sector_evidence.system_ingested_at)
                public_times.append(observation.sector_evidence.public_available_at)
            effective_at = max(effective_times)
            system_ingested_at = max(system_times)
            public_available_at = (
                max(public_times) if all(value is not None for value in public_times) else None
            )

            derived = [("pit_factor_composite_score", score.composite_score)]
            derived.extend(
                (f"pit_factor_{name}_score", value)
                for name, value in score.group_scores
            )
            for feature_name, value in derived:
                snapshot = PITFeatureSnapshot(
                    instrument_id=score.instrument_id,
                    feature_name=feature_name,
                    value=value,
                    unit="sector_neutral_robust_zscore" if result.report.neutralization == "sector" else "global_robust_zscore",
                    feature_version="pit-factor-ranker-v1",
                    input_snapshot_id=result.report.input_snapshot_sha256,
                    effective_at=effective_at,
                    public_available_at=public_available_at,
                    system_ingested_at=system_ingested_at,
                    source_id="quant_next:pit_factor_ranker:v1",
                    availability_uncertain=False,
                )
                revision_ids.append(feature_store.append(snapshot))
        return tuple(revision_ids)

    def _validate_feature_clocks(self, rows, effective_cutoff, knowledge_cutoff, mode):
        for row in rows:
            if self.config.neutralization == "sector" and row.sector_evidence is None:
                raise PITFactorInputRejected(f"{row.symbol} lacks PIT sector classification evidence")
            sector = row.sector_evidence
            if sector is not None:
                if sector.effective_at > effective_cutoff:
                    raise PITFactorInputRejected(f"{row.symbol} sector classification is effective after the decision cutoff")
                if sector.availability_uncertain:
                    raise PITFactorInputRejected(f"{row.symbol} sector classification has uncertain availability")
                if mode is TemporalMode.HISTORICAL_PUBLIC:
                    if sector.public_available_at is None or sector.public_available_at > knowledge_cutoff:
                        raise PITFactorInputRejected(f"{row.symbol} sector classification was not public by the knowledge cutoff")
                elif mode is TemporalMode.SYSTEM_REPLAY and sector.system_ingested_at > knowledge_cutoff:
                    raise PITFactorInputRejected(f"{row.symbol} sector classification was not ingested by the system cutoff")
            for name, feature in row.features.items():
                _aware(f"{row.symbol}.{name}.effective_at", feature.effective_at)
                _aware(f"{row.symbol}.{name}.system_ingested_at", feature.system_ingested_at)
                if feature.effective_at > effective_cutoff:
                    raise PITFactorInputRejected(f"{row.symbol}.{name} is effective after the decision cutoff")
                if feature.availability_uncertain:
                    raise PITFactorInputRejected(f"{row.symbol}.{name} has uncertain availability")
                if mode is TemporalMode.HISTORICAL_PUBLIC:
                    if feature.public_available_at is None:
                        raise PITFactorInputRejected(f"{row.symbol}.{name} lacks public availability evidence")
                    _aware(f"{row.symbol}.{name}.public_available_at", feature.public_available_at)
                    if feature.public_available_at > knowledge_cutoff:
                        raise PITFactorInputRejected(f"{row.symbol}.{name} was not public by the knowledge cutoff")
                elif mode is TemporalMode.SYSTEM_REPLAY:
                    if feature.system_ingested_at > knowledge_cutoff:
                        raise PITFactorInputRejected(f"{row.symbol}.{name} was not ingested by the system cutoff")
                else:
                    raise TypeError("unsupported PIT temporal mode")

    def _standardize(self, values: Mapping[UUID, Decimal], rows_by_id: Mapping[UUID, PITFactorObservation], direction: int) -> dict[UUID, Decimal]:
        cohorts: dict[str, dict[UUID, Decimal]] = {}
        for instrument_id, value in values.items():
            sector = rows_by_id[instrument_id].sector if self.config.neutralization == "sector" else "__ALL__"
            cohorts.setdefault(sector, {})[instrument_id] = value
        output: dict[UUID, Decimal] = {}
        for members in cohorts.values():
            if self.config.neutralization == "sector" and len(members) < self.config.minimum_sector_members:
                continue
            center = _median(tuple(members.values()))
            mad = _median(tuple(abs(value - center) for value in members.values()))
            if mad > _ZERO:
                scale = mad / _ROBUST_NORMAL_SCALE
                for instrument_id, value in members.items():
                    z = (value - center) / scale * Decimal(direction)
                    output[instrument_id] = max(-self.config.robust_z_clip, min(self.config.robust_z_clip, z))
                continue
            unique = sorted(set(members.values()))
            if len(unique) == 1:
                output.update({instrument_id: _ZERO for instrument_id in members})
                continue
            rank_score = {value: Decimal(i) / Decimal(len(unique) - 1) * Decimal("2") - _ONE for i, value in enumerate(unique)}
            for instrument_id, value in members.items():
                output[instrument_id] = rank_score[value] * Decimal(direction)
        return output

    @staticmethod
    def _snapshot_digest(rows, effective_cutoff, knowledge_cutoff, mode, config) -> str:
        payload = {
            "effective_cutoff": effective_cutoff.isoformat(),
            "knowledge_cutoff": knowledge_cutoff.isoformat(),
            "mode": mode.value,
            "config": {
                "neutralization": config.neutralization,
                "minimum_cross_section": config.minimum_cross_section,
                "minimum_sector_members": config.minimum_sector_members,
                "minimum_active_groups": config.minimum_active_groups,
                "minimum_feature_coverage": str(config.minimum_feature_coverage),
                "robust_z_clip": str(config.robust_z_clip),
                "groups": [
                    {"name": group.name, "weight": str(group.weight),
                     "minimum_features": group.minimum_features,
                     "features": [{"name": feature.name, "direction": feature.direction,
                                   "weight": str(feature.weight)} for feature in group.features]}
                    for group in config.groups
                ],
            },
            "observations": [
                {
                    "instrument_id": str(row.instrument_id),
                    "symbol": row.symbol,
                    "sector": row.sector,
                    "sector_evidence": (
                        {
                            "effective_at": row.sector_evidence.effective_at.isoformat(),
                            "public_available_at": row.sector_evidence.public_available_at.isoformat() if row.sector_evidence.public_available_at else None,
                            "system_ingested_at": row.sector_evidence.system_ingested_at.isoformat(),
                            "source_id": row.sector_evidence.source_id,
                            "source_hash": row.sector_evidence.source_hash,
                            "revision_id": row.sector_evidence.revision_id,
                            "availability_uncertain": row.sector_evidence.availability_uncertain,
                        } if row.sector_evidence else None
                    ),
                    "features": {
                        name: {
                            "value": str(value.value),
                            "unit": value.unit,
                            "feature_version": value.feature_version,
                            "input_snapshot_id": value.input_snapshot_id,
                            "revision_id": value.revision_id,
                            "source_hash": value.source_hash,
                            "effective_at": value.effective_at.isoformat(),
                            "public_available_at": value.public_available_at.isoformat() if value.public_available_at else None,
                            "system_ingested_at": value.system_ingested_at.isoformat(),
                            "availability_uncertain": value.availability_uncertain,
                        }
                        for name, value in sorted(row.features.items())
                    },
                }
                for row in sorted(rows, key=lambda item: item.instrument_id.hex)
            ],
        }
        return _sha256(payload)
