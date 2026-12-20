"""PIT factor diagnostics for point-in-time cross-sectional research candidates.

This is a descriptive research screen, not a backtester or promotion gate. It
measures rank association and bucket outcomes on realized, non-overlapping
labels while preserving the source revisions and PIT snapshot digest that
produced each factor score. It does not infer profitability or allocation
eligibility.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Sequence
from uuid import UUID

from quant_next.discovery.forecast import SUPPORTED_HORIZONS


_ZERO = Decimal("0")
_ONE = Decimal("1")
_PIT_REVISION_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _finite(name: str, value: Decimal) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")


def _sample_std(values: Sequence[Decimal]) -> Decimal | None:
    if len(values) < 2:
        return None
    mean = sum(values, _ZERO) / Decimal(len(values))
    variance = sum(((value - mean) ** 2 for value in values), _ZERO) / Decimal(len(values) - 1)
    if variance <= 0:
        return None
    return Decimal(str(math.sqrt(float(variance))))


def _average_ranks(values: Sequence[Decimal]) -> tuple[Decimal, ...]:
    """Return one-based average ranks; tied values receive the same rank."""
    ordered = sorted((value, index) for index, value in enumerate(values))
    ranks = [_ZERO for _ in values]
    cursor = 0
    while cursor < len(ordered):
        end = cursor + 1
        while end < len(ordered) and ordered[end][0] == ordered[cursor][0]:
            end += 1
        average_rank = Decimal(cursor + end + 1) / Decimal("2")
        for _, original_index in ordered[cursor:end]:
            ranks[original_index] = average_rank
        cursor = end
    return tuple(ranks)


def _pearson(left: Sequence[Decimal], right: Sequence[Decimal]) -> Decimal | None:
    if len(left) != len(right) or len(left) < 3:
        return None
    left_std = _sample_std(left)
    right_std = _sample_std(right)
    if left_std is None or right_std is None:
        return None
    left_mean = sum(left, _ZERO) / Decimal(len(left))
    right_mean = sum(right, _ZERO) / Decimal(len(right))
    covariance = sum(
        ((a - left_mean) * (b - right_mean) for a, b in zip(left, right)),
        _ZERO,
    ) / Decimal(len(left) - 1)
    correlation = covariance / (left_std * right_std)
    # Floating-point square roots can leave a perfectly monotonic sample a
    # few ulps below +/-1. Snap only within a narrow numerical tolerance;
    # retain every materially different correlation unchanged.
    endpoint_tolerance = Decimal("1e-12")
    if _ONE - abs(correlation) <= endpoint_tolerance:
        return _ONE if correlation > _ZERO else -_ONE
    return max(-_ONE, min(_ONE, correlation))


def _spearman(left: Sequence[Decimal], right: Sequence[Decimal]) -> Decimal | None:
    if len(left) != len(right) or len(left) < 3:
        return None
    return _pearson(_average_ranks(left), _average_ranks(right))


def _sha256(payload: object) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PITFactorEvaluationSample:
    instrument_id: UUID
    decision_session: date
    label_start_session: date
    label_end_session: date
    horizon_sessions: int
    factor_score: Decimal
    realized_return: Decimal
    benchmark_return: Decimal
    sector: str
    input_snapshot_sha256: str
    source_revision_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        for name, value in (
            ("decision_session", self.decision_session),
            ("label_start_session", self.label_start_session),
            ("label_end_session", self.label_end_session),
        ):
            if type(value) is not date:
                raise TypeError(f"{name} must be datetime.date")
        if not self.decision_session < self.label_start_session <= self.label_end_session:
            raise ValueError("realized label window must begin after the decision session")
        if isinstance(self.horizon_sessions, bool) or not isinstance(self.horizon_sessions, int) or self.horizon_sessions not in SUPPORTED_HORIZONS:
            raise ValueError(f"horizon_sessions must be one of {SUPPORTED_HORIZONS}")
        for name, value in (
            ("factor_score", self.factor_score),
            ("realized_return", self.realized_return),
            ("benchmark_return", self.benchmark_return),
        ):
            _finite(name, value)
        if self.realized_return <= Decimal("-1") or self.benchmark_return <= Decimal("-1"):
            raise ValueError("simple realized and benchmark returns must exceed -100%")
        if not isinstance(self.sector, str) or not self.sector.strip():
            raise ValueError("sector must be non-empty; use UNCLASSIFIED explicitly")
        if not isinstance(self.input_snapshot_sha256, str) or not _SHA256_RE.fullmatch(self.input_snapshot_sha256):
            raise ValueError("input_snapshot_sha256 must be lowercase SHA-256")
        if not isinstance(self.source_revision_ids, tuple) or not self.source_revision_ids:
            raise ValueError("source_revision_ids must be a non-empty tuple")
        if any(not isinstance(item, str) or not _PIT_REVISION_RE.fullmatch(item) for item in self.source_revision_ids):
            raise ValueError("source_revision_ids must contain lowercase 32-character PIT revision IDs")


@dataclass(frozen=True)
class PITFactorDiagnosticsConfig:
    top_bucket_fraction: Decimal = Decimal("0.20")
    minimum_cross_section: int = 20
    minimum_sector_members: int = 5
    minimum_sessions: int = 5

    def __post_init__(self) -> None:
        if not isinstance(self.top_bucket_fraction, Decimal) or not self.top_bucket_fraction.is_finite() or not _ZERO < self.top_bucket_fraction < Decimal("0.50"):
            raise ValueError("top_bucket_fraction must be a finite Decimal in (0, 0.5)")
        for name, value in (
            ("minimum_cross_section", self.minimum_cross_section),
            ("minimum_sector_members", self.minimum_sector_members),
            ("minimum_sessions", self.minimum_sessions),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 3:
                raise ValueError(f"{name} must be an integer of at least 3")


@dataclass(frozen=True)
class PITFactorSessionDiagnostic:
    decision_session: date
    cross_section_count: int
    rank_ic: Decimal | None
    sector_neutral_rank_ic: Decimal | None
    top_bucket_count: int
    bottom_bucket_count: int
    top_bucket_return: Decimal
    bottom_bucket_return: Decimal
    top_bucket_active_return: Decimal
    bottom_bucket_active_return: Decimal
    long_short_spread: Decimal
    top_bucket_jaccard_churn: Decimal | None


@dataclass(frozen=True)
class PITFactorDiagnosticsReport:
    evaluation_start: date
    evaluation_end: date
    horizon_sessions: int
    sample_count: int
    sessions_seen: int
    sessions_used: int
    sessions_excluded_small_cross_section: int
    mean_rank_ic: Decimal | None
    median_rank_ic: Decimal | None
    positive_rank_ic_fraction: Decimal | None
    mean_sector_neutral_rank_ic: Decimal | None
    mean_top_bucket_return: Decimal
    mean_bottom_bucket_return: Decimal
    mean_top_bucket_active_return: Decimal
    mean_bottom_bucket_active_return: Decimal
    mean_long_short_spread: Decimal
    mean_top_bucket_jaccard_churn: Decimal | None
    evaluation_samples_sha256: str
    source_revision_ids: tuple[str, ...]
    allocation_eligible: bool = field(default=False, init=False)
    profitability_validated: bool = field(default=False, init=False)


@dataclass(frozen=True)
class PITFactorDiagnosticsResult:
    sessions: tuple[PITFactorSessionDiagnostic, ...]
    report: PITFactorDiagnosticsReport


class PITFactorDiagnosticsRejected(ValueError):
    """Factor diagnostics cannot be calculated from the supplied PIT samples."""


class PITFactorDiagnosticsEvaluator:
    """Calculate date-grouped descriptive factor diagnostics on non-overlapping labels."""

    def __init__(self, config: PITFactorDiagnosticsConfig | None = None) -> None:
        self.config = config or PITFactorDiagnosticsConfig()

    def evaluate(
        self,
        samples: Sequence[PITFactorEvaluationSample],
    ) -> PITFactorDiagnosticsResult:
        rows = tuple(samples)
        if not rows:
            raise PITFactorDiagnosticsRejected("at least one factor evaluation sample is required")
        if any(not isinstance(row, PITFactorEvaluationSample) for row in rows):
            raise TypeError("samples must contain PITFactorEvaluationSample values")
        keys = [(row.decision_session, row.instrument_id) for row in rows]
        if len(keys) != len(set(keys)):
            raise PITFactorDiagnosticsRejected("duplicate instrument/decision-session samples are not allowed")
        horizons = {row.horizon_sessions for row in rows}
        if len(horizons) != 1:
            raise PITFactorDiagnosticsRejected("one factor diagnostics run must contain a single forward-return horizon")
        self._validate_non_overlapping_labels(rows)

        by_session: dict[date, list[PITFactorEvaluationSample]] = {}
        for row in rows:
            by_session.setdefault(row.decision_session, []).append(row)

        diagnostics: list[PITFactorSessionDiagnostic] = []
        excluded = 0
        previous_top: set[UUID] | None = None
        for decision_session in sorted(by_session):
            cross_section = sorted(
                by_session[decision_session],
                key=lambda row: row.instrument_id.hex,
            )
            if len({row.input_snapshot_sha256 for row in cross_section}) != 1:
                raise PITFactorDiagnosticsRejected(
                    f"decision session {decision_session} mixes PIT cross-sectional input snapshots"
                )
            if len(cross_section) < self.config.minimum_cross_section:
                excluded += 1
                continue

            scores = [row.factor_score for row in cross_section]
            returns = [row.realized_return for row in cross_section]
            rank_ic = _spearman(scores, returns)

            weighted_sector_ics: list[tuple[Decimal, int]] = []
            sectors: dict[str, list[PITFactorEvaluationSample]] = {}
            for row in cross_section:
                sectors.setdefault(row.sector, []).append(row)
            for members in sectors.values():
                if len(members) < self.config.minimum_sector_members:
                    continue
                sector_ic = _spearman(
                    [row.factor_score for row in members],
                    [row.realized_return for row in members],
                )
                if sector_ic is not None:
                    weighted_sector_ics.append((sector_ic, len(members) - 1))
            sector_neutral_ic = (
                sum((value * Decimal(weight) for value, weight in weighted_sector_ics), _ZERO)
                / Decimal(sum(weight for _, weight in weighted_sector_ics))
                if weighted_sector_ics else None
            )

            bucket_size = max(
                1,
                int((Decimal(len(cross_section)) * self.config.top_bucket_fraction).to_integral_value(rounding=ROUND_CEILING)),
            )
            ordered = sorted(cross_section, key=lambda row: (-row.factor_score, row.instrument_id.hex))
            top_cutoff = ordered[bucket_size - 1].factor_score
            bottom_cutoff = ordered[-bucket_size].factor_score
            top = [row for row in cross_section if row.factor_score >= top_cutoff]
            bottom = [row for row in cross_section if row.factor_score <= bottom_cutoff]
            top_ids = {row.instrument_id for row in top}
            turnover = (
                Decimal("1") - Decimal(len(top_ids & previous_top)) / Decimal(len(top_ids | previous_top))
                if previous_top is not None and (top_ids | previous_top)
                else None
            )
            previous_top = top_ids

            average = lambda values: sum(values, _ZERO) / Decimal(len(values))
            top_return = average([row.realized_return for row in top])
            bottom_return = average([row.realized_return for row in bottom])
            top_active = average([row.realized_return - row.benchmark_return for row in top])
            bottom_active = average([row.realized_return - row.benchmark_return for row in bottom])

            diagnostics.append(PITFactorSessionDiagnostic(
                decision_session=decision_session,
                cross_section_count=len(cross_section),
                rank_ic=rank_ic,
                sector_neutral_rank_ic=sector_neutral_ic,
                top_bucket_count=len(top),
                bottom_bucket_count=len(bottom),
                top_bucket_return=top_return,
                bottom_bucket_return=bottom_return,
                top_bucket_active_return=top_active,
                bottom_bucket_active_return=bottom_active,
                long_short_spread=top_return - bottom_return,
                top_bucket_jaccard_churn=turnover,
            ))

        if len(diagnostics) < self.config.minimum_sessions:
            raise PITFactorDiagnosticsRejected(
                f"only {len(diagnostics)} usable decision sessions; "
                f"requires {self.config.minimum_sessions}"
            )

        def mean_metric(name: str) -> Decimal | None:
            values = [getattr(item, name) for item in diagnostics]
            valid = [value for value in values if value is not None]
            return sum(valid, _ZERO) / Decimal(len(valid)) if valid else None

        ic_values = [item.rank_ic for item in diagnostics if item.rank_ic is not None]
        sector_ic_values = [
            item.sector_neutral_rank_ic for item in diagnostics
            if item.sector_neutral_rank_ic is not None
        ]
        positive_ic_fraction = (
            Decimal(sum(value > 0 for value in ic_values)) / Decimal(len(ic_values))
            if ic_values else None
        )
        median_ic = None
        if ic_values:
            ordered_ic = sorted(ic_values)
            middle = len(ordered_ic) // 2
            median_ic = ordered_ic[middle] if len(ordered_ic) % 2 else (
                ordered_ic[middle - 1] + ordered_ic[middle]
            ) / Decimal("2")

        input_payload = [
            {
                "instrument_id": str(row.instrument_id),
                "decision_session": row.decision_session.isoformat(),
                "label_start_session": row.label_start_session.isoformat(),
                "label_end_session": row.label_end_session.isoformat(),
                "horizon_sessions": row.horizon_sessions,
                "factor_score": str(row.factor_score),
                "realized_return": str(row.realized_return),
                "benchmark_return": str(row.benchmark_return),
                "sector": row.sector,
                "input_snapshot_sha256": row.input_snapshot_sha256,
                "source_revision_ids": list(row.source_revision_ids),
            }
            for row in sorted(rows, key=lambda row: (
                row.decision_session, row.instrument_id.hex
            ))
        ]
        report = PITFactorDiagnosticsReport(
            evaluation_start=min(row.decision_session for row in rows),
            evaluation_end=max(row.decision_session for row in rows),
            horizon_sessions=next(iter(horizons)),
            sample_count=len(rows),
            sessions_seen=len(by_session),
            sessions_used=len(diagnostics),
            sessions_excluded_small_cross_section=excluded,
            mean_rank_ic=mean_metric("rank_ic"),
            median_rank_ic=median_ic,
            positive_rank_ic_fraction=positive_ic_fraction,
            mean_sector_neutral_rank_ic=(
                sum(sector_ic_values, _ZERO) / Decimal(len(sector_ic_values))
                if sector_ic_values else None
            ),
            mean_top_bucket_return=mean_metric("top_bucket_return") or _ZERO,
            mean_bottom_bucket_return=mean_metric("bottom_bucket_return") or _ZERO,
            mean_top_bucket_active_return=mean_metric("top_bucket_active_return") or _ZERO,
            mean_bottom_bucket_active_return=mean_metric("bottom_bucket_active_return") or _ZERO,
            mean_long_short_spread=mean_metric("long_short_spread") or _ZERO,
            mean_top_bucket_jaccard_churn=mean_metric("top_bucket_jaccard_churn"),
            evaluation_samples_sha256=_sha256(input_payload),
            source_revision_ids=tuple(sorted({
                revision for row in rows for revision in row.source_revision_ids
            })),
        )
        return PITFactorDiagnosticsResult(tuple(diagnostics), report)



    @staticmethod
    def _validate_non_overlapping_labels(
        rows: tuple[PITFactorEvaluationSample, ...],
    ) -> None:
        by_instrument: dict[UUID, list[PITFactorEvaluationSample]] = {}
        for row in rows:
            by_instrument.setdefault(row.instrument_id, []).append(row)
        for instrument_id, observations in by_instrument.items():
            ordered = sorted(observations, key=lambda row: row.label_start_session)
            for previous, current in zip(ordered, ordered[1:]):
                if previous.label_end_session >= current.label_start_session:
                    raise PITFactorDiagnosticsRejected(
                        f"overlapping realized label windows for instrument {instrument_id}"
                    )


def _json_decimal(value: object, label: str) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be encoded as a decimal string")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a valid decimal string") from exc
    if not parsed.is_finite():
        raise ValueError(f"{label} must be finite")
    return parsed


def _parse_sample(raw: object, index: int) -> PITFactorEvaluationSample:
    if not isinstance(raw, dict):
        raise ValueError(f"samples[{index}] must be a JSON object")
    required = {
        "instrument_id", "decision_session", "label_start_session",
        "label_end_session", "horizon_sessions", "factor_score",
        "realized_return", "benchmark_return", "sector",
        "input_snapshot_sha256", "source_revision_ids",
    }
    missing = sorted(required - set(raw))
    extra = sorted(set(raw) - required)
    if missing or extra:
        raise ValueError(
            f"samples[{index}] keys mismatch; missing={missing}, extra={extra}"
        )
    revisions = raw["source_revision_ids"]
    if not isinstance(revisions, list):
        raise ValueError(f"samples[{index}].source_revision_ids must be an array")
    try:
        return PITFactorEvaluationSample(
            instrument_id=UUID(raw["instrument_id"]),
            decision_session=date.fromisoformat(raw["decision_session"]),
            label_start_session=date.fromisoformat(raw["label_start_session"]),
            label_end_session=date.fromisoformat(raw["label_end_session"]),
            horizon_sessions=raw["horizon_sessions"],
            factor_score=_json_decimal(raw["factor_score"], f"samples[{index}].factor_score"),
            realized_return=_json_decimal(raw["realized_return"], f"samples[{index}].realized_return"),
            benchmark_return=_json_decimal(raw["benchmark_return"], f"samples[{index}].benchmark_return"),
            sector=raw["sector"],
            input_snapshot_sha256=raw["input_snapshot_sha256"],
            source_revision_ids=tuple(revisions),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"samples[{index}] is invalid: {exc}") from exc


def _result_payload(result: PITFactorDiagnosticsResult) -> dict:
    report = result.report
    return {
        "schema_version": 1,
        "report": {
            "evaluation_start": report.evaluation_start.isoformat(),
            "evaluation_end": report.evaluation_end.isoformat(),
            "horizon_sessions": report.horizon_sessions,
            "sample_count": report.sample_count,
            "sessions_seen": report.sessions_seen,
            "sessions_used": report.sessions_used,
            "sessions_excluded_small_cross_section": report.sessions_excluded_small_cross_section,
            "mean_rank_ic": str(report.mean_rank_ic) if report.mean_rank_ic is not None else None,
            "median_rank_ic": str(report.median_rank_ic) if report.median_rank_ic is not None else None,
            "positive_rank_ic_fraction": str(report.positive_rank_ic_fraction) if report.positive_rank_ic_fraction is not None else None,
            "mean_sector_neutral_rank_ic": str(report.mean_sector_neutral_rank_ic) if report.mean_sector_neutral_rank_ic is not None else None,
            "mean_top_bucket_return": str(report.mean_top_bucket_return),
            "mean_bottom_bucket_return": str(report.mean_bottom_bucket_return),
            "mean_top_bucket_active_return": str(report.mean_top_bucket_active_return),
            "mean_bottom_bucket_active_return": str(report.mean_bottom_bucket_active_return),
            "mean_long_short_spread": str(report.mean_long_short_spread),
            "mean_top_bucket_jaccard_churn": str(report.mean_top_bucket_jaccard_churn) if report.mean_top_bucket_jaccard_churn is not None else None,
            "evaluation_samples_sha256": report.evaluation_samples_sha256,
            "source_revision_ids": list(report.source_revision_ids),
            "allocation_eligible": report.allocation_eligible,
            "profitability_validated": report.profitability_validated,
        },
        "sessions": [
            {
                "decision_session": item.decision_session.isoformat(),
                "cross_section_count": item.cross_section_count,
                "rank_ic": str(item.rank_ic) if item.rank_ic is not None else None,
                "sector_neutral_rank_ic": str(item.sector_neutral_rank_ic) if item.sector_neutral_rank_ic is not None else None,
                "top_bucket_count": item.top_bucket_count,
                "bottom_bucket_count": item.bottom_bucket_count,
                "top_bucket_return": str(item.top_bucket_return),
                "bottom_bucket_return": str(item.bottom_bucket_return),
                "top_bucket_active_return": str(item.top_bucket_active_return),
                "bottom_bucket_active_return": str(item.bottom_bucket_active_return),
                "long_short_spread": str(item.long_short_spread),
                "top_bucket_jaccard_churn": str(item.top_bucket_jaccard_churn) if item.top_bucket_jaccard_churn is not None else None,
            }
            for item in result.sessions
        ],
    }


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Calculate PIT factor rank-IC, bucket and turnover diagnostics."
    )
    parser.add_argument("--input", required=True, type=Path, help="JSON file with a samples array")
    parser.add_argument("--output", required=True, type=Path, help="Atomic JSON report output path")
    parser.add_argument("--top-bucket-fraction", default="0.20")
    parser.add_argument("--minimum-cross-section", type=int, default=20)
    parser.add_argument("--minimum-sector-members", type=int, default=5)
    parser.add_argument("--minimum-sessions", type=int, default=5)
    args = parser.parse_args(argv)

    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or set(payload) != {"schema_version", "samples"}:
            raise ValueError("input must contain exactly schema_version and samples")
        if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
            raise ValueError("unsupported factor diagnostics input schema_version")
        if not isinstance(payload["samples"], list):
            raise ValueError("samples must be a JSON array")
        samples = tuple(_parse_sample(item, index) for index, item in enumerate(payload["samples"]))
        config = PITFactorDiagnosticsConfig(
            top_bucket_fraction=_json_decimal(args.top_bucket_fraction, "top_bucket_fraction"),
            minimum_cross_section=args.minimum_cross_section,
            minimum_sector_members=args.minimum_sector_members,
            minimum_sessions=args.minimum_sessions,
        )
        result = PITFactorDiagnosticsEvaluator(config).evaluate(samples)
        _write_json_atomic(args.output, _result_payload(result))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        print(f"factor diagnostics failed: {exc}", file=sys.stderr)
        return 2

    print(json.dumps({
        "status": "completed",
        "output": str(args.output),
        "sessions_used": result.report.sessions_used,
        "sample_count": result.report.sample_count,
        "allocation_eligible": False,
        "profitability_validated": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

