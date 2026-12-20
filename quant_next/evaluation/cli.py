"""Command-line training for the governed PIT distributional forecaster.

Consumes the immutable output of `quant-m2-data build-pit-training-dataset`.
It never approves the resulting calibration report or marks forecasts allocation-eligible.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import UUID

from quant_next.evaluation.pit_distributional_forecaster import (
    PITDistributionalConfig,
    PITDistributionalForecaster,
)
from quant_next.evaluation.pit_linear_baseline import (
    PITLinearRidgeConfig,
    PITTrainingExample,
)


def _day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must use YYYY-MM-DD") from exc


def _decimal(value: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("value must be a decimal number") from exc
    if not number.is_finite():
        raise argparse.ArgumentTypeError("value must be finite")
    return number


def _canonical_sha(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-evaluate",
        description="Train and chronologically evaluate QUANT-M2's PIT distributional forecaster.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    train = commands.add_parser(
        "train-pit-forecaster",
        help="fit a distributional forecaster on a frozen PIT training-dataset bundle",
    )
    train.add_argument("--dataset", type=Path, required=True)
    train.add_argument("--training-cutoff", type=_day, required=True)
    train.add_argument("--evaluation-start", type=_day, required=True)
    train.add_argument("--evaluation-cutoff", type=_day, required=True)
    train.add_argument("--minimum-training-samples", type=int, default=30)
    train.add_argument("--minimum-residual-samples", type=int, default=100)
    train.add_argument("--minimum-evaluation-samples", type=int, default=100)
    train.add_argument("--ridge-alpha", type=_decimal, default=Decimal("0.01"))
    train.add_argument("--nominal-interval-coverage", type=_decimal, default=Decimal("0.90"))
    train.add_argument("--model-output", type=Path, required=True)
    train.add_argument("--report-output", type=Path)
    return parser


def _write_report(path: Path | None, payload: dict[str, Any]) -> None:
    rendered = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if path is None:
        print(rendered, end="")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(rendered, encoding="utf-8")
    temporary.replace(path)


def _train(args: argparse.Namespace) -> int:
    if not args.dataset.exists() or not args.dataset.is_file():
        raise ValueError(f"dataset bundle does not exist: {args.dataset}")
    raw = args.dataset.read_bytes()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("dataset bundle must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise ValueError("unsupported PIT dataset bundle schema")
    bundle_sha = payload.get("dataset_bundle_sha256")
    if not isinstance(bundle_sha, str) or len(bundle_sha) != 64:
        raise ValueError("dataset bundle SHA-256 is missing or malformed")
    unsigned_payload = {key: value for key, value in payload.items() if key != "dataset_bundle_sha256"}
    if _canonical_sha(unsigned_payload) != bundle_sha:
        raise ValueError("dataset bundle SHA-256 does not match its contents")

    dataset_cutoff = _day(payload["dataset_cutoff"])
    if args.evaluation_cutoff > dataset_cutoff:
        raise ValueError("evaluation cutoff must not exceed the PIT dataset cutoff")
    if not args.training_cutoff < args.evaluation_start < args.evaluation_cutoff:
        raise ValueError("split order must be training cutoff < evaluation start < evaluation cutoff")
    if args.minimum_training_samples < 3:
        raise ValueError("--minimum-training-samples must be at least 3")
    if args.minimum_residual_samples < 5 or args.minimum_evaluation_samples < 5:
        raise ValueError("residual/evaluation minimum sample counts must be at least 5")
    if args.ridge_alpha <= 0:
        raise ValueError("--ridge-alpha must be positive")
    if not Decimal("0") < args.nominal_interval_coverage < Decimal("1"):
        raise ValueError("--nominal-interval-coverage must be in (0, 1)")

    rows = payload.get("examples")
    if not isinstance(rows, list) or not rows:
        raise ValueError("dataset bundle has no training examples")
    examples = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"dataset example {index} must be an object")
        label_snapshot_id = row.get("label_snapshot_id")
        if not isinstance(label_snapshot_id, str) or len(label_snapshot_id) != 64:
            raise ValueError(
                f"dataset example {index} lacks a complete label source snapshot hash"
            )
        try:
            examples.append(PITTrainingExample(
                instrument_id=UUID(row["instrument_id"]),
                feature_as_of=_day(row["feature_as_of"]),
                target_start=_day(row["target_start"]),
                target_end=_day(row["target_end"]),
                target_horizon_sessions=int(row["target_horizon_sessions"]),
                feature_snapshot_id=row["feature_snapshot_id"],
                feature_version=row["feature_version"],
                features={key: Decimal(value) for key, value in row["features"].items()},
                target_return=Decimal(row["target_return"]),
                label_snapshot_id=label_snapshot_id,
            ))
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise ValueError(f"invalid dataset example {index}: {exc}") from exc

    config = PITDistributionalConfig(
        ridge=PITLinearRidgeConfig(
            ridge_alpha=args.ridge_alpha,
            minimum_samples=args.minimum_training_samples,
        ),
        minimum_residual_samples=args.minimum_residual_samples,
        minimum_evaluation_samples=args.minimum_evaluation_samples,
        nominal_interval_coverage=args.nominal_interval_coverage,
    )
    model = PITDistributionalForecaster.fit(
        examples,
        training_cutoff=args.training_cutoff,
        evaluation_start=args.evaluation_start,
        evaluation_cutoff=args.evaluation_cutoff,
        config=config,
    )
    model_sha = model.save(args.model_output)
    report = model.training_report
    metrics = report.calibration.metrics
    output = {
        "schema_version": 1,
        "operation": "pit_distributional_forecaster_training",
        "dataset_bundle_sha256": bundle_sha,
        "dataset_file_sha256": hashlib.sha256(raw).hexdigest(),
        "model_id": model.model_id,
        "model_version": model.model_version,
        "model_artifact_sha256": model_sha,
        "model_artifact_path": str(args.model_output),
        "horizon_sessions": report.horizon_sessions,
        "training_cutoff": report.training_cutoff.isoformat(),
        "training_start": model.point_model.training_start.isoformat(),
        "training_label_end": model.point_model.training_label_end.isoformat(),
        "residual_pool_end": report.residual_pool_end.isoformat(),
        "evaluation_end": report.evaluation_end.isoformat(),
        "training_sample_count": report.training_sample_count,
        "residual_sample_count": report.residual_sample_count,
        "evaluation_sample_count": report.evaluation_sample_count,
        "residual_pool_sha256": report.residual_pool_sha256,
        "evaluation_report_sha256": report.evaluation_report_sha256,
        "calibration_metrics": {
            "calibrated": metrics.calibrated,
            "method": metrics.method,
            "sample_count": metrics.sample_count,
            "evaluation_start": metrics.evaluation_start.isoformat(),
            "evaluation_end": metrics.evaluation_end.isoformat(),
            "brier_score": str(metrics.brier_score),
            "conformal_interval_coverage": str(metrics.conformal_interval_coverage),
            "nominal_interval_coverage": str(metrics.nominal_interval_coverage),
            "mean_absolute_calibration_error": str(metrics.mean_absolute_calibration_error),
            "mean_pinball_loss": str(report.calibration.mean_pinball_loss),
            "expected_return_mae": str(report.calibration.expected_return_mae),
        },
        "calibration_approved": False,
        "allocation_eligible": False,
        "human_review_required": True,
    }
    _write_report(args.report_output, output)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "train-pit-forecaster":
            return _train(args)
        raise ValueError(f"unsupported command {args.command!r}")
    except Exception as exc:
        print(f"quant-m2-evaluate: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
