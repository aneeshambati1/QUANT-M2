"""Fail-closed structural audit for a real-data experiment intake manifest.

This tool checks that referenced evidence is present and internally well-formed.
It cannot authenticate a licence, verify source truth, or replace independent
review. A clean result is REVIEW_REQUIRED, never automatic research approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_DATASETS = (
    "raw_eod_ohlcv",
    "corporate_actions",
    "historical_quotes",
    "volume_adv",
    "market_restrictions",
    "sectors",
    "nifty_500_tri",
    "investable_universe_benchmark",
    "broker_fee_schedule",
    "tax_policy_schedule",
)
_REQUIRED_GATES = (
    "licensed_data",
    "point_in_time_universe_verified",
    "corporate_actions_verified",
    "quotes_and_size_verified",
    "restrictions_verified",
    "benchmark_history_verified",
    "tax_and_fee_schedules_verified",
    "source_coverage_audit_passed",
    "sealed_holdout_reserved",
)
_REQUIRED_DATASET_TYPES = {
    "raw_eod_ohlcv": "eod_ohlcv",
    "corporate_actions": "corporate_actions",
    "historical_quotes": "historical_quotes",
    "return_panel": "historical_return_panel",
    "cash_returns": "cash_rate",
    "volume_adv": "derived_volume_adv",
    "market_restrictions": "market_restrictions",
    "sectors": "sector_classification",
    "nifty_500_tri": "benchmark_tri",
    "investable_universe_benchmark": "universe_benchmark",
    "broker_fee_schedule": "broker_fee_schedule",
    "tax_policy_schedule": "tax_policy_schedule",
}
_REQUIRED_REFERENCE_TYPES = {
    "calendar": "exchange_calendar",
    "historical_universe": "historical_universe",
}
_REQUIRED_EXECUTION_TYPES = {
    "round_trip_cost_source_id": "round_trip_cost_assumptions",
    "duration_distribution_source_id": "duration_model_calibration",
    "ood_calibration_source_id": "ood_calibration_data",
}


def _parse_aware_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _aware_datetime(value: Any) -> bool:
    return _parse_aware_datetime(value) is not None


def _resolve_repo_path(raw_path: Any, root: Path, label: str) -> Path:
    """Resolve a manifest-relative path without accepting symlink components."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"{label} path is missing")
    relative = Path(raw_path)
    if relative.is_absolute() or any(part in {"..", "."} for part in relative.parts):
        raise ValueError(f"{label} path escapes --repo-root or is not canonical")
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"{label} path contains a symlink: {cursor}")
    resolved = cursor.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{label} path escapes --repo-root") from exc
    return resolved


def _sha256_path(path: Path, root: Path) -> str:
    """Hash a regular file or directory tree; reject symlinks and special files."""
    if path.is_symlink():
        raise ValueError(f"artifact contains a symlink and cannot be audited safely: {path}")
    digest = hashlib.sha256()
    if path.is_file():
        files = (path,)
    elif path.is_dir():
        entries = tuple(sorted(path.rglob("*")))
        for entry in entries:
            if entry.is_symlink():
                raise ValueError(f"artifact contains a symlink and cannot be audited safely: {entry}")
            if not (entry.is_file() or entry.is_dir()):
                raise ValueError(f"artifact contains a non-regular filesystem entry: {entry}")
        files = tuple(entry for entry in entries if entry.is_file())
    else:
        raise ValueError(f"artifact is not a regular file or directory: {path}")
    if not files:
        raise ValueError(f"artifact is empty: {path}")
    for item in files:
        if item.is_symlink():
            raise ValueError(f"artifact contains a symlink and cannot be audited safely: {item}")
        resolved_item = item.resolve()
        try:
            resolved_item.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"artifact contains a path outside --repo-root: {item}") from exc
        if path.is_dir():
            relative = item.relative_to(path).as_posix().encode("utf-8")
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
        with item.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def audit_experiment_intake(manifest_path: Path, repo_root: Path) -> dict[str, Any]:
    """Return a deterministic structural audit; never grant data permission."""
    root = repo_root.resolve()
    raw_manifest_path = Path(manifest_path).expanduser()
    if not raw_manifest_path.is_absolute():
        raw_manifest_path = root / raw_manifest_path
    lexical_manifest_path = raw_manifest_path.absolute()
    try:
        lexical_manifest_path.relative_to(root)
    except ValueError:
        raise ValueError("manifest must be located inside --repo-root")
    cursor = root
    for part in lexical_manifest_path.relative_to(root).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"manifest path contains a symlink: {cursor}")
    manifest_path = lexical_manifest_path.resolve()
    try:
        manifest_path.relative_to(root)
    except ValueError:
        raise ValueError("manifest must be located inside --repo-root")
    blockers: list[str] = []
    warnings: list[str] = []
    artifacts: list[dict[str, Any]] = []
    if not manifest_path.is_file():
        raise ValueError(f"intake manifest does not exist: {manifest_path}")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("intake manifest must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload.get("schema_version") != 1:
        raise ValueError("unsupported intake manifest schema_version; expected integer 1")

    experiment = payload.get("experiment")
    if not isinstance(experiment, dict):
        blockers.append("experiment section is missing")
        experiment = {}
    for key in ("experiment_name", "purpose", "exchange", "timezone"):
        value = experiment.get(key)
        if not isinstance(value, str) or not value.strip() or value.startswith("REPLACE_"):
            blockers.append(f"experiment.{key} is missing or still a placeholder")
    code_version = experiment.get("code_version")
    if not isinstance(code_version, str) or not re.fullmatch(r"[0-9a-f]{40}", code_version):
        blockers.append("experiment.code_version must be an exact lowercase 40-character Git SHA")
    try:
        start = date.fromisoformat(experiment["start_date"])
        end = date.fromisoformat(experiment["end_date"])
        holdout = date.fromisoformat(experiment["sealed_holdout_start"])
        if not start < holdout <= end:
            blockers.append("sealed_holdout_start must be within experiment dates and after start_date")
        if end <= start:
            blockers.append("experiment.end_date must be later than start_date")
    except (KeyError, TypeError, ValueError):
        blockers.append("experiment dates must be valid YYYY-MM-DD values")
    permission_evaluation_at = _parse_aware_datetime(experiment.get("permission_evaluation_at"))
    if permission_evaluation_at is None:
        blockers.append("experiment.permission_evaluation_at must be timezone-aware ISO-8601")

    calendar = payload.get("calendar")
    if not isinstance(calendar, dict):
        blockers.append("calendar evidence section is missing")
        calendar = {}
    for key in ("source_id", "path"):
        if not isinstance(calendar.get(key), str) or not calendar[key].strip() or calendar[key] == "REQUIRED":
            blockers.append(f"calendar.{key} is missing")
    if not isinstance(calendar.get("sha256"), str) or not _SHA256.fullmatch(calendar.get("sha256")):
        blockers.append("calendar.sha256 must be a lowercase SHA-256 digest")
    if calendar.get("grade") != "verified_official":
        blockers.append("calendar.grade must be verified_official after reviewer verification")
    if calendar.get("sessions_complete_and_special_sessions_checked") is not True:
        blockers.append("official exchange calendar completeness is not attested")
    _audit_artifact(calendar.get("path"), calendar.get("sha256"), "calendar", root, blockers, artifacts)

    universe = payload.get("historical_universe")
    if not isinstance(universe, dict):
        blockers.append("historical_universe evidence section is missing")
        universe = {}
    for key in ("source_id", "path"):
        if not isinstance(universe.get(key), str) or not universe[key].strip() or universe[key] == "REQUIRED":
            blockers.append(f"historical_universe.{key} is missing")
    if not isinstance(universe.get("sha256"), str) or not _SHA256.fullmatch(universe.get("sha256")):
        blockers.append("historical_universe.sha256 must be a lowercase SHA-256 digest")
    for key in ("delisted_included", "listing_delisting_effective_dates_verified"):
        if universe.get(key) is not True:
            blockers.append(f"historical_universe.{key} is not verified")
    _audit_artifact(universe.get("path"), universe.get("sha256"), "historical_universe", root, blockers, artifacts)

    permissions = payload.get("source_permissions")
    approved_source_ids: set[str] = set()
    approved_source_types: dict[str, set[str]] = {}
    if not isinstance(permissions, list) or not permissions:
        blockers.append("at least one reviewed source permission record is required")
        permissions = []
    for index, permission in enumerate(permissions):
        prefix = f"source_permissions[{index}]"
        if not isinstance(permission, dict):
            blockers.append(f"{prefix} must be an object")
            continue
        for key in ("source_id", "provider", "terms_reference", "review_reference", "reviewed_by"):
            value = permission.get(key)
            if not isinstance(value, str) or not value.strip() or value == "REQUIRED":
                blockers.append(f"{prefix}.{key} is missing")
        data_types = permission.get("data_types")
        uses = permission.get("permitted_uses")
        if not isinstance(data_types, list) or not data_types or any(not isinstance(x, str) or not x.strip() for x in data_types):
            blockers.append(f"{prefix}.data_types must be a non-empty list")
        if not isinstance(uses, list) or "backtest" not in uses:
            blockers.append(f"{prefix}.permitted_uses must explicitly include backtest")
        if permission.get("permission_status") not in {"research_only", "paper_allowed", "production_allowed"}:
            blockers.append(f"{prefix}.permission_status does not grant reviewed research/backtest use")
        digest = permission.get("licence_document_sha256")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            blockers.append(f"{prefix}.licence_document_sha256 must be a lowercase SHA-256 digest")
        _audit_artifact(permission.get("licence_document_path"), digest, f"{prefix}.licence_document", root, blockers, artifacts)
        for key in ("reviewed_at", "valid_from"):
            if not _aware_datetime(permission.get(key)):
                blockers.append(f"{prefix}.{key} must be timezone-aware ISO-8601")
        if permission.get("valid_to") is not None and not _aware_datetime(permission.get("valid_to")):
            blockers.append(f"{prefix}.valid_to must be null or timezone-aware ISO-8601")
        reviewed_at_dt = _parse_aware_datetime(permission.get("reviewed_at"))
        valid_from_dt = _parse_aware_datetime(permission.get("valid_from"))
        valid_to_dt = _parse_aware_datetime(permission.get("valid_to")) if permission.get("valid_to") is not None else None
        if valid_from_dt is not None and valid_to_dt is not None and valid_to_dt < valid_from_dt:
            blockers.append(f"{prefix}.valid_to must not precede valid_from")
        if permission_evaluation_at is not None:
            if valid_from_dt is not None and valid_from_dt > permission_evaluation_at:
                blockers.append(f"{prefix}.valid_from is after experiment.permission_evaluation_at")
            if valid_to_dt is not None and valid_to_dt < permission_evaluation_at:
                blockers.append(f"{prefix}.valid_to precedes experiment.permission_evaluation_at")
            if reviewed_at_dt is not None and reviewed_at_dt > permission_evaluation_at:
                blockers.append(f"{prefix}.reviewed_at is after experiment.permission_evaluation_at")
        if (
            isinstance(permission.get("source_id"), str)
            and permission.get("source_id").strip()
            and permission.get("permission_status") in {"research_only", "paper_allowed", "production_allowed"}
            and isinstance(uses, list)
            and "backtest" in uses
            and isinstance(data_types, list)
            and data_types
            and all(isinstance(item, str) and item.strip() for item in data_types)
            and isinstance(digest, str)
            and _SHA256.fullmatch(digest)
            and reviewed_at_dt is not None
            and valid_from_dt is not None
            and permission_evaluation_at is not None
            and reviewed_at_dt <= permission_evaluation_at
            and valid_from_dt <= permission_evaluation_at
            and (permission.get("valid_to") is None or (
                valid_to_dt is not None and valid_to_dt >= permission_evaluation_at
            ))
        ):
            approved_source_ids.add(permission["source_id"])
            approved_source_types.setdefault(permission["source_id"], set()).update(
                item.strip() for item in data_types
                if isinstance(item, str) and item.strip()
            )

    for section_name, required_type in _REQUIRED_REFERENCE_TYPES.items():
        section = calendar if section_name == "calendar" else universe
        source_id = section.get("source_id")
        if source_id not in approved_source_ids:
            blockers.append(f"{section_name}.source_id has no reviewed backtest permission record")
        elif required_type not in approved_source_types.get(source_id, set()):
            blockers.append(
                f"{section_name}.source_id permission does not cover data type {required_type!r}"
            )
        if section.get("data_type") != required_type:
            blockers.append(f"{section_name}.data_type must be {required_type!r}")

    datasets = payload.get("datasets")
    if not isinstance(datasets, dict):
        blockers.append("datasets section is missing")
        datasets = {}
    for name in _REQUIRED_DATASETS:
        record = datasets.get(name)
        if not isinstance(record, dict):
            blockers.append(f"datasets.{name} is missing")
            continue
        if record.get("status") not in {"VERIFIED", "PRESENT_REVIEWED"}:
            blockers.append(f"datasets.{name}.status must be VERIFIED or PRESENT_REVIEWED")
        source_id = record.get("source_id")
        required_type = _REQUIRED_DATASET_TYPES[name]
        if record.get("data_type") != required_type:
            blockers.append(f"datasets.{name}.data_type must be {required_type!r}")
        if not isinstance(source_id, str) or not source_id.strip() or source_id == "REQUIRED":
            blockers.append(f"datasets.{name}.source_id is missing")
        elif source_id not in approved_source_ids:
            blockers.append(f"datasets.{name}.source_id has no reviewed backtest permission record")
        elif required_type not in approved_source_types.get(source_id, set()):
            blockers.append(
                f"datasets.{name}.source_id permission does not cover data type {required_type!r}"
            )
        if not isinstance(record.get("sha256"), str) or not _SHA256.fullmatch(record.get("sha256")):
            blockers.append(f"datasets.{name}.sha256 must be a lowercase SHA-256 digest")
        _audit_artifact(record.get("path"), record.get("sha256"), f"datasets.{name}", root, blockers, artifacts)
        if name == "raw_eod_ohlcv":
            if not isinstance(record.get("manifest_sha256"), str) or not _SHA256.fullmatch(record.get("manifest_sha256")):
                blockers.append("datasets.raw_eod_ohlcv.manifest_sha256 must be a lowercase SHA-256 digest")
            _audit_artifact(record.get("manifest"), record.get("manifest_sha256"), "datasets.raw_eod_ohlcv.manifest", root, blockers, artifacts)
        if name == "historical_quotes" and record.get("best_bid_offer_and_size_verified") is not True:
            blockers.append("historical quote best-bid/offer and displayed size are not verified")

    assumptions = payload.get("execution_assumptions")
    if not isinstance(assumptions, dict):
        blockers.append("execution_assumptions section is missing")
        assumptions = {}
    for key in ("round_trip_cost_source_id", "cost_model_review_reference", "duration_distribution_source_id", "ood_calibration_source_id"):
        value = assumptions.get(key)
        if not isinstance(value, str) or not value.strip() or value == "REQUIRED":
            blockers.append(f"execution_assumptions.{key} is missing")
        elif key in _REQUIRED_EXECUTION_TYPES:
            required_type = _REQUIRED_EXECUTION_TYPES[key]
            if value not in approved_source_ids:
                blockers.append(f"execution_assumptions.{key} has no reviewed backtest permission record")
            elif required_type not in approved_source_types.get(value, set()):
                blockers.append(
                    f"execution_assumptions.{key} permission does not cover data type {required_type!r}"
                )

    prereg = payload.get("pre_registration")
    if not isinstance(prereg, dict):
        blockers.append("pre_registration section is missing")
        prereg = {}
    for key in ("benchmark", "minimum_net_excess_return", "maximum_drawdown", "turnover_limit", "capacity_limit", "trial_budget", "kill_rule"):
        value = prereg.get(key)
        if value is None or value == "" or value == "REQUIRED":
            blockers.append(f"pre_registration.{key} is missing or not preregistered")

    gates = payload.get("readiness_gates")
    if not isinstance(gates, dict):
        blockers.append("readiness_gates section is missing")
        gates = {}
    for gate in _REQUIRED_GATES:
        if gates.get(gate) is not True:
            blockers.append(f"readiness_gates.{gate} is not attested true")

    # A structural audit cannot independently authenticate licence terms,
    # source coverage, historical identities, adjustment methodology or holdout secrecy.
    warnings.extend((
        "A clean structural audit is REVIEW_REQUIRED, not READY or permission to run a backtest.",
        "A human reviewer must verify licence scope, source authenticity, coverage, corporate-action methodology and sealed-holdout controls.",
        "The declared code SHA must be checked against the exact reviewed commit before preregistration is accepted.",
    ))
    return {
        "schema_version": 1,
        "audit": "real_data_experiment_intake",
        "status": "BLOCKED" if blockers else "REVIEW_REQUIRED",
        "manifest_path": manifest_path.relative_to(root).as_posix(),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "blocker_count": len(blockers),
        "blockers": sorted(set(blockers)),
        "warnings": list(warnings),
        "artifacts": artifacts,
        "automatic_approval": False,
        "backtest_authorized": False,
    }


def _audit_artifact(
    raw_path: Any,
    declared_sha: Any,
    label: str,
    root: Path,
    blockers: list[str],
    artifacts: list[dict[str, Any]],
) -> None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        blockers.append(f"{label} path is missing")
        return
    try:
        candidate = _resolve_repo_path(raw_path, root, label)
    except ValueError as exc:
        blockers.append(str(exc))
        return
    if not candidate.exists():
        blockers.append(f"{label} artifact does not exist: {raw_path}")
        return
    files = (candidate,) if candidate.is_file() else tuple(p for p in candidate.rglob("*") if p.is_file())
    if not files:
        blockers.append(f"{label} artifact is empty: {raw_path}")
        return
    try:
        digest = _sha256_path(candidate, root)
    except (OSError, ValueError) as exc:
        blockers.append(f"{label} artifact failed integrity/path audit: {exc}")
        return
    if declared_sha is not None:
        if not isinstance(declared_sha, str) or not _SHA256.fullmatch(declared_sha):
            blockers.append(f"{label} declared SHA-256 is malformed")
        elif declared_sha != digest:
            blockers.append(f"{label} SHA-256 does not match its current contents")
    artifacts.append({
        "label": label,
        "path": candidate.relative_to(root).as_posix(),
        "file_count": len(files),
        "sha256": digest,
    })


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-audit-intake",
        description="Fail-closed structural audit of a real-data experiment intake manifest.",
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        report = audit_experiment_intake(args.manifest, args.repo_root)
        rendered = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        if args.output is None:
            print(rendered, end="")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            temporary = args.output.with_name(f".{args.output.name}.tmp")
            temporary.write_text(rendered, encoding="utf-8")
            temporary.replace(args.output)
        return 2 if report["status"] == "BLOCKED" else 0
    except Exception as exc:
        print(f"quant-m2-audit-intake: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
