"""Run identical expanding-window OOS validation independently for each forecast horizon.

This is an orchestration/audit layer over the existing PIT walk-forward fitter.
It does not pool residuals across horizons, approve calibration, combine
forecasts, promote strategies, or authorize trading.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from quant_next.truth.cli import _walk_forward_pit_forecaster


_ALLOWED_HORIZONS = (21, 63, 126, 189, 252, 378)


class MultiHorizonValidationError(ValueError):
    """Raised when a multi-horizon validation manifest or output is unsafe."""


def _canonical_sha(payload: dict[str, Any]) -> str:
    try:
        rendered = json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise MultiHorizonValidationError(f"dataset bundle contains non-canonical JSON: {exc}") from exc
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _read_json(path: Path, label: str) -> tuple[dict[str, Any], bytes]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except OSError as exc:
        raise MultiHorizonValidationError(f"cannot read {label} {path}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MultiHorizonValidationError(f"{label} must be valid UTF-8 JSON: {path}") from exc
    if not isinstance(value, dict):
        raise MultiHorizonValidationError(f"{label} must be a JSON object")
    return value, raw


def _relative_input(root: Path, raw_path: Any, label: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise MultiHorizonValidationError(f"{label} must be a non-empty relative path")
    candidate = Path(raw_path)
    if candidate.is_absolute():
        raise MultiHorizonValidationError(f"{label} must be relative to the manifest directory")
    unresolved = root / candidate
    if unresolved.is_symlink():
        raise MultiHorizonValidationError(f"{label} must not be a symlink")
    resolved_root = root.resolve()
    resolved = unresolved.resolve()
    if resolved_root not in resolved.parents:
        raise MultiHorizonValidationError(f"{label} escapes the manifest directory")
    if not resolved.is_file():
        raise MultiHorizonValidationError(f"{label} does not exist or is not a regular file: {raw_path}")
    return resolved


def _date(value: Any, label: str) -> date:
    if not isinstance(value, str):
        raise MultiHorizonValidationError(f"{label} must be an ISO YYYY-MM-DD date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise MultiHorizonValidationError(f"{label} must be an ISO YYYY-MM-DD date") from exc
    # date.fromisoformat() accepts basic and week-date forms too. Persisted
    # manifests use one canonical representation so hashes and audit records
    # cannot vary by equivalent date spelling.
    if parsed.isoformat() != value:
        raise MultiHorizonValidationError(f"{label} must use canonical YYYY-MM-DD format")
    return parsed


def _validate_dataset(path: Path, horizon: int) -> tuple[dict[str, Any], str]:
    payload, raw = _read_json(path, f"{horizon}-session training dataset")
    if type(payload.get("schema_version")) is not int or payload.get("schema_version") != 1 or payload.get("operation") != "pit_training_dataset":
        raise MultiHorizonValidationError(
            f"{horizon}-session dataset must be schema_version 1 pit_training_dataset"
        )
    if payload.get("horizon_sessions") != horizon:
        raise MultiHorizonValidationError(
            f"dataset horizon_sessions must equal manifest horizon {horizon}"
        )
    supplied = payload.get("dataset_bundle_sha256")
    unhashed = {key: value for key, value in payload.items() if key != "dataset_bundle_sha256"}
    if not isinstance(supplied, str) or len(supplied) != 64 or _canonical_sha(unhashed) != supplied:
        raise MultiHorizonValidationError(f"{horizon}-session dataset bundle SHA-256 is invalid")
    examples = payload.get("examples")
    if not isinstance(examples, list) or not examples:
        raise MultiHorizonValidationError(f"{horizon}-session dataset contains no examples")
    for index, row in enumerate(examples):
        if not isinstance(row, dict) or row.get("target_horizon_sessions") != horizon:
            raise MultiHorizonValidationError(
                f"dataset example {index} is not labelled with the {horizon}-session horizon"
            )
    _date(payload.get("dataset_cutoff"), f"{horizon}-session dataset_cutoff")
    return payload, _sha256_bytes(raw)


def _validate_splits(path: Path, horizon: int) -> tuple[list[dict[str, date]], str]:
    try:
        raw = path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except OSError as exc:
        raise MultiHorizonValidationError(f"cannot read {horizon}-session split manifest: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MultiHorizonValidationError(f"{horizon}-session split manifest must be UTF-8 JSON") from exc
    if not isinstance(payload, list) or len(payload) < 2:
        raise MultiHorizonValidationError(
            f"{horizon}-session split manifest must contain at least two chronological OOS folds"
        )

    folds: list[dict[str, date]] = []
    previous: dict[str, date] | None = None
    for index, item in enumerate(payload, start=1):
        if not isinstance(item, dict):
            raise MultiHorizonValidationError(f"{horizon}-session fold {index} must be an object")
        training = _date(item.get("training_cutoff"), f"fold {index}.training_cutoff")
        evaluation_start = _date(item.get("evaluation_start"), f"fold {index}.evaluation_start")
        evaluation_cutoff = _date(item.get("evaluation_cutoff"), f"fold {index}.evaluation_cutoff")
        if not training < evaluation_start < evaluation_cutoff:
            raise MultiHorizonValidationError(
                f"{horizon}-session fold {index} must satisfy training_cutoff < evaluation_start < evaluation_cutoff"
            )
        if previous is not None:
            if training <= previous["training_cutoff"]:
                raise MultiHorizonValidationError("walk-forward training cutoffs must strictly increase")
            if not previous["evaluation_start"] <= training <= previous["evaluation_cutoff"]:
                raise MultiHorizonValidationError(
                    "each later training cutoff must fall inside the prior fold's OOS window"
                )
            if evaluation_start < previous["evaluation_cutoff"]:
                raise MultiHorizonValidationError("walk-forward OOS evaluation windows must not overlap")
        fold = {
            "training_cutoff": training,
            "evaluation_start": evaluation_start,
            "evaluation_cutoff": evaluation_cutoff,
        }
        folds.append(fold)
        previous = fold
    return folds, _sha256_bytes(raw)


def _validate_manifest(path: Path) -> tuple[list[dict[str, Any]], str]:
    manifest, raw = _read_json(path, "multi-horizon validation manifest")
    if type(manifest.get("schema_version")) is not int or manifest.get("schema_version") != 1 or manifest.get("operation") != "pit_multi_horizon_validation":
        raise MultiHorizonValidationError(
            "manifest must use schema_version 1 and operation pit_multi_horizon_validation"
        )
    rows = manifest.get("horizons")
    if not isinstance(rows, list) or len(rows) < 2:
        raise MultiHorizonValidationError("manifest.horizons must include at least two distinct horizons")
    root = path.parent.resolve()
    validated: list[dict[str, Any]] = []
    seen: set[int] = set()
    dataset_paths: set[Path] = set()
    split_paths: set[Path] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise MultiHorizonValidationError(f"horizons[{index}] must be an object")
        horizon = row.get("horizon_sessions")
        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon not in _ALLOWED_HORIZONS:
            raise MultiHorizonValidationError(
                f"horizons[{index}].horizon_sessions must be one of {_ALLOWED_HORIZONS}"
            )
        if horizon in seen:
            raise MultiHorizonValidationError(f"duplicate horizon: {horizon}")
        seen.add(horizon)
        dataset_path = _relative_input(root, row.get("dataset_json"), f"horizons[{index}].dataset_json")
        split_path = _relative_input(root, row.get("split_manifest_json"), f"horizons[{index}].split_manifest_json")
        if dataset_path in dataset_paths or split_path in split_paths:
            raise MultiHorizonValidationError("each horizon must have its own dataset and split manifest")
        dataset_paths.add(dataset_path)
        split_paths.add(split_path)
        dataset, dataset_sha = _validate_dataset(dataset_path, horizon)
        folds, split_sha = _validate_splits(split_path, horizon)
        validated.append({
            "horizon_sessions": horizon,
            "dataset_path": dataset_path,
            "dataset_cutoff": _date(dataset["dataset_cutoff"], f"{horizon}-session dataset_cutoff"),
            "dataset_sha256": dataset_sha,
            "dataset_bundle_sha256": dataset["dataset_bundle_sha256"],
            "split_path": split_path,
            "split_sha256": split_sha,
            "folds": folds,
        })
    return sorted(validated, key=lambda row: row["horizon_sessions"]), _sha256_bytes(raw)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-validate-horizons",
        description="Run independent expanding-window OOS validation for each forecast horizon.",
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="new output directory; existing directories are never overwritten")
    parser.add_argument("--minimum-training-samples", type=int, default=30)
    parser.add_argument("--minimum-residual-samples", type=int, default=100)
    parser.add_argument("--minimum-evaluation-samples", type=int, default=100)
    parser.add_argument("--ridge-alpha", default="1.0")
    parser.add_argument("--nominal-interval-coverage", default="0.90")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    output_dir: Path | None = None
    created_output = False
    try:
        if args.minimum_training_samples < 3:
            raise MultiHorizonValidationError("--minimum-training-samples must be at least 3")
        if args.minimum_residual_samples < 5 or args.minimum_evaluation_samples < 5:
            raise MultiHorizonValidationError("minimum residual/evaluation samples must be at least 5")
        try:
            ridge_alpha = Decimal(args.ridge_alpha)
            coverage = Decimal(args.nominal_interval_coverage)
        except InvalidOperation as exc:
            raise MultiHorizonValidationError("ridge alpha and nominal coverage must be decimals") from exc
        if not ridge_alpha.is_finite() or ridge_alpha <= 0:
            raise MultiHorizonValidationError("--ridge-alpha must be a finite positive decimal")
        if not coverage.is_finite() or not Decimal("0") < coverage < Decimal("1"):
            raise MultiHorizonValidationError("--nominal-interval-coverage must be in (0, 1)")
        if not args.manifest.is_file():
            raise MultiHorizonValidationError(f"manifest does not exist: {args.manifest}")
        validated, manifest_sha = _validate_manifest(args.manifest)

        requested = args.output_dir.expanduser()
        if not requested.name or requested.name in {".", ".."}:
            raise MultiHorizonValidationError("--output-dir must name a new directory")
        if requested.exists() or requested.is_symlink():
            raise MultiHorizonValidationError(f"output directory already exists; refusing overwrite: {requested}")
        requested.parent.mkdir(parents=True, exist_ok=True)
        output_dir = requested.parent.resolve() / requested.name
        output_dir.mkdir(mode=0o700, exist_ok=False)
        created_output = True

        results = []
        for row in validated:
            horizon = row["horizon_sessions"]
            model_dir = output_dir / f"horizon-{horizon:03d}"
            report_path = output_dir / f"horizon-{horizon:03d}-walk-forward.json"
            call_args = argparse.Namespace(
                dataset_json=row["dataset_path"],
                split_manifest_json=row["split_path"],
                model_output_dir=model_dir,
                report_output=report_path,
                minimum_training_samples=args.minimum_training_samples,
                minimum_residual_samples=args.minimum_residual_samples,
                minimum_evaluation_samples=args.minimum_evaluation_samples,
                ridge_alpha=str(ridge_alpha),
                nominal_interval_coverage=str(coverage),
            )
            result = _walk_forward_pit_forecaster(call_args)
            if result not in (None, 0):
                raise MultiHorizonValidationError(
                    f"{horizon}-session walk-forward run returned non-zero status {result}"
                )
            report, report_raw = _read_json(report_path, f"{horizon}-session walk-forward report")
            fold_reports = report.get("folds")
            if (
                report.get("operation") != "pit_distributional_walk_forward"
                or report.get("dataset_bundle_sha256") != row["dataset_bundle_sha256"]
                or report.get("split_manifest_sha256") != row["split_sha256"]
                or report.get("fold_count") != len(row["folds"])
                or not isinstance(fold_reports, list)
                or len(fold_reports) != len(row["folds"])
                or report.get("allocation_eligible") is not False
                or report.get("promotion") != "NOT_PERFORMED"
                or report.get("real_money_execution") != "NOT_PERFORMED"
            ):
                raise MultiHorizonValidationError(
                    f"{horizon}-session walk-forward report failed provenance or non-promotion checks"
                )
            model_ids: set[str] = set()
            observed_oos = 0
            for fold_index, fold_report in enumerate(fold_reports, start=1):
                if not isinstance(fold_report, dict):
                    raise MultiHorizonValidationError(
                        f"{horizon}-session fold report {fold_index} must be an object"
                    )
                model_id = fold_report.get("model_id")
                sample_count = fold_report.get("evaluation_sample_count")
                expected_fold = row["folds"][fold_index - 1]
                observed_fold_number = fold_report.get("fold")
                fold_dates_match = all(
                    fold_report.get(field) == expected_fold[field].isoformat()
                    for field in ("training_cutoff", "evaluation_start", "evaluation_cutoff")
                )
                if (
                    isinstance(observed_fold_number, bool)
                    or not isinstance(observed_fold_number, int)
                    or observed_fold_number != fold_index
                    or not fold_dates_match
                    or not isinstance(model_id, str)
                    or not model_id.strip()
                    or model_id in model_ids
                    or fold_report.get("approval_required") is not True
                    or fold_report.get("allocation_eligible") is not False
                    or not _is_sha256(fold_report.get("model_artifact_sha256"))
                    or not _is_sha256(fold_report.get("evaluation_report_sha256"))
                    or isinstance(sample_count, bool)
                    or not isinstance(sample_count, int)
                    or sample_count < 1
                ):
                    raise MultiHorizonValidationError(
                        f"{horizon}-session fold {fold_index} failed model provenance, approval or sample checks"
                    )
                model_ids.add(model_id)
                observed_oos += sample_count
            reported_oos = report.get("total_oos_observations")
            if (
                isinstance(reported_oos, bool)
                or not isinstance(reported_oos, int)
                or reported_oos < 1
                or reported_oos != observed_oos
            ):
                raise MultiHorizonValidationError(
                    f"{horizon}-session OOS observation total does not match fold reports"
                )
            artifact_inventory = []
            for artifact in sorted(path for path in model_dir.rglob("*") if path.is_file()):
                artifact_inventory.append({
                    "path": artifact.relative_to(output_dir).as_posix(),
                    "sha256": _sha256_bytes(artifact.read_bytes()),
                    "size_bytes": artifact.stat().st_size,
                })
            results.append({
                "horizon_sessions": horizon,
                "dataset_path": row["dataset_path"].relative_to(args.manifest.parent.resolve()).as_posix(),
                "dataset_file_sha256": row["dataset_sha256"],
                "dataset_bundle_sha256": row["dataset_bundle_sha256"],
                "split_manifest_path": row["split_path"].relative_to(args.manifest.parent.resolve()).as_posix(),
                "split_manifest_sha256": row["split_sha256"],
                "fold_count": report["fold_count"],
                "total_oos_observations": report["total_oos_observations"],
                "walk_forward_report": report_path.name,
                "walk_forward_report_sha256": _sha256_bytes(report_raw),
                "artifacts": artifact_inventory,
            })

        summary = {
            "schema_version": 1,
            "operation": "pit_multi_horizon_validation",
            "input_manifest_sha256": manifest_sha,
            "horizons": results,
            "horizon_count": len(results),
            "total_oos_observations": sum(item["total_oos_observations"] for item in results),
            "cross_horizon_residual_pooling": "NOT_PERFORMED",
            "cross_horizon_model_blending": "NOT_PERFORMED",
            "calibration_approval": "NOT_GRANTED",
            "allocation_eligible": False,
            "promotion": "NOT_PERFORMED",
            "real_money_execution": "NOT_PERFORMED",
        }
        summary_path = output_dir / "summary.json"
        summary_path.write_text(
            json.dumps(summary, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "status": "completed",
            "horizon_count": len(results),
            "total_oos_observations": summary["total_oos_observations"],
            "summary": str(summary_path),
            "allocation_eligible": False,
        }, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        if created_output and output_dir is not None and output_dir.exists():
            shutil.rmtree(output_dir, ignore_errors=True)
        print(f"quant-m2-validate-horizons: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
