"""Assemble strict historical backtest bundles from per-session sourced inputs.

This command joins caller-prepared market/benchmark/tax inputs with the
forecast-pit-session output. It performs schema and temporal checks but does
not acquire or attest source data, derive quotes from EOD prices, or fabricate
missing assumptions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from quant_next.bot.input_bundle import PaperBundleError, parse_paper_cycle_bundle
from quant_next.evaluation.backtest_cli import (
    HistoricalBacktestBundleError,
    load_historical_backtest_bundle,
)


class BacktestAssemblyError(ValueError):
    """A source document cannot be safely assembled into a historical bundle."""


def _object(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise BacktestAssemblyError(f"{label} must be a JSON object")
    return value


def _read_json(path: Path, label: str) -> tuple[dict, bytes]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except OSError as exc:
        raise BacktestAssemblyError(f"cannot read {label} {path}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BacktestAssemblyError(f"{label} must be valid UTF-8 JSON: {path}") from exc
    return _object(value, label), raw


def _source_path(root: Path, raw_path: Any, label: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise BacktestAssemblyError(f"{label} must be a non-empty relative path")
    candidate = Path(raw_path)
    if candidate.is_absolute():
        raise BacktestAssemblyError(f"{label} must be relative to the assembly manifest directory")
    resolved_root = root.resolve()
    resolved = (root / candidate).resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise BacktestAssemblyError(f"{label} escapes the assembly manifest directory")
    return resolved


def _sha256(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise BacktestAssemblyError(f"{label} must be a SHA-256 hex digest")
    lowered = value.lower()
    if any(character not in "0123456789abcdef" for character in lowered):
        raise BacktestAssemblyError(f"{label} must be a SHA-256 hex digest")
    return lowered


def _assemble_session(root: Path, raw: Any, index: int) -> dict:
    label = f"sessions[{index}]"
    entry = _object(raw, label)
    market_path = _source_path(root, entry.get("market_input"), f"{label}.market_input")
    forecast_path = _source_path(root, entry.get("forecast_result"), f"{label}.forecast_result")
    market, market_bytes = _read_json(market_path, f"{label}.market_input")
    forecast_doc, forecast_bytes = _read_json(forecast_path, f"{label}.forecast_result")

    if market.get("schema_version") != 1 or market.get("operation") != "paper_session_market_inputs":
        raise BacktestAssemblyError(
            f"{label}.market_input must use schema_version 1 and operation paper_session_market_inputs"
        )
    if forecast_doc.get("schema_version") != 1 or forecast_doc.get("operation") != "pit_forecast_session":
        raise BacktestAssemblyError(
            f"{label}.forecast_result must be the schema_version 1 pit_forecast_session output"
        )
    if forecast_doc.get("approval_required") is not True:
        raise BacktestAssemblyError(f"{label} forecast output must declare approval_required=true")
    if forecast_doc.get("approval_supplied") is not True:
        raise BacktestAssemblyError(f"{label} forecast output has no independent reviewer approval")
    _sha256(forecast_doc.get("model_artifact_sha256"), f"{label}.forecast_result.model_artifact_sha256")
    _sha256(forecast_doc.get("request_sha256"), f"{label}.forecast_result.request_sha256")
    for field in ("model_id", "model_version"):
        if not isinstance(forecast_doc.get(field), str) or not forecast_doc[field].strip():
            raise BacktestAssemblyError(f"{label}.forecast_result.{field} is required")
    paper_cycle = _object(market.get("paper_cycle"), f"{label}.market_input.paper_cycle")
    metadata = _object(market.get("backtest_metadata"), f"{label}.market_input.backtest_metadata")
    raw_as_of = paper_cycle.get("as_of")
    if not isinstance(raw_as_of, str):
        raise BacktestAssemblyError(f"{label}.market_input.paper_cycle.as_of is required")
    from datetime import datetime
    try:
        market_as_of = datetime.fromisoformat(raw_as_of.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BacktestAssemblyError(f"{label}.market_input.paper_cycle.as_of must be ISO-8601") from exc
    if market_as_of.tzinfo is None or market_as_of.utcoffset() is None:
        raise BacktestAssemblyError(f"{label}.market_input.paper_cycle.as_of must include a timezone")

    session_date = market_as_of.date()
    if forecast_doc.get("feature_as_of") != session_date.isoformat():
        raise BacktestAssemblyError(
            f"{label} forecast feature_as_of does not match market-input decision session"
        )
    forecast_cutoff = forecast_doc.get("cutoff_at")
    if not isinstance(forecast_cutoff, str):
        raise BacktestAssemblyError(f"{label}.forecast_result.cutoff_at is required")
    try:
        from datetime import datetime
        parsed_cutoff = datetime.fromisoformat(forecast_cutoff.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BacktestAssemblyError(f"{label}.forecast_result.cutoff_at must be ISO-8601") from exc
    if parsed_cutoff.tzinfo is None or parsed_cutoff.utcoffset() is None:
        raise BacktestAssemblyError(f"{label}.forecast_result.cutoff_at must include a timezone")
    if parsed_cutoff > market_cycle.as_of:
        raise BacktestAssemblyError(f"{label} forecast cutoff is later than the decision timestamp")

    forecast_rows = forecast_doc.get("forecasts")
    if not isinstance(forecast_rows, list) or not forecast_rows:
        raise BacktestAssemblyError(f"{label}.forecast_result.forecasts must be a non-empty array")
    forecasts = []
    provenance = []
    seen_ids = set()
    for forecast_index, item in enumerate(forecast_rows):
        item = _object(item, f"{label}.forecast_result.forecasts[{forecast_index}]")
        forecast = _object(item.get("forecast"), f"{label}.forecast_result.forecasts[{forecast_index}].forecast")
        evidence = _object(item.get("provenance"), f"{label}.forecast_result.forecasts[{forecast_index}].provenance")
        if evidence.get("allocation_eligible") is not True:
            reason = evidence.get("allocation_eligibility_reason", "no eligibility evidence supplied")
            raise BacktestAssemblyError(
                f"{label} forecast is not allocation eligible: {reason}"
            )
        input_id = _sha256(evidence.get("input_snapshot_id"), "forecast provenance input_snapshot_id")
        revision_ids = evidence.get("feature_revision_ids")
        source_ids = evidence.get("source_ids")
        source_hashes = evidence.get("source_hashes")
        if not isinstance(revision_ids, list) or not revision_ids or any(
            not isinstance(value, str) or not value.strip() for value in revision_ids
        ):
            raise BacktestAssemblyError(f"{label} forecast must include feature revision provenance")
        if not isinstance(source_ids, list) or not source_ids or any(
            not isinstance(value, str) or not value.strip() for value in source_ids
        ):
            raise BacktestAssemblyError(f"{label} forecast must include source IDs")
        if not isinstance(source_hashes, list) or not source_hashes:
            raise BacktestAssemblyError(f"{label} forecast must include source hashes")
        for source_index, value in enumerate(source_hashes):
            _sha256(value, f"{label} forecast source_hashes[{source_index}]")
        if forecast.get("cutoff_at") != forecast_cutoff:
            raise BacktestAssemblyError(f"{label} forecast row cutoff does not match result cutoff")
        if forecast.get("model_version") != forecast_doc["model_version"]:
            raise BacktestAssemblyError(f"{label} forecast row model_version does not match result model_version")
        if forecast.get("data_grade") != "verified_pit":
            raise BacktestAssemblyError(f"{label} forecast must carry verified_pit data grade for allocation")
        if forecast.get("instrument_id") in seen_ids:
            raise BacktestAssemblyError(f"{label} contains duplicate forecasts for an instrument")
        seen_ids.add(forecast.get("instrument_id"))
        forecasts.append(forecast)
        provenance.append({
            "instrument_id": forecast.get("instrument_id"),
            "input_snapshot_id": input_id,
            "feature_revision_ids": sorted(revision_ids),
            "source_ids": sorted(source_ids),
            "source_hashes": sorted(source_hashes),
        })

    quote_ids = {quote.security_id for quote in market_cycle.quotes}
    forecast_ids = set()
    from uuid import UUID
    for raw_id in seen_ids:
        try:
            forecast_ids.add(UUID(raw_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise BacktestAssemblyError(f"{label} forecast instrument_id must be a UUID") from exc
    if forecast_ids != quote_ids:
        missing = sorted(str(item) for item in quote_ids - forecast_ids)
        extra = sorted(str(item) for item in forecast_ids - quote_ids)
        raise BacktestAssemblyError(
            f"{label} quote/forecast coverage mismatch; missing={missing[:10]}, extra={extra[:10]}"
        )

    combined = dict(paper_cycle)
    combined["forecasts"] = forecasts
    try:
        validated_cycle = parse_paper_cycle_bundle(combined)
    except PaperBundleError as exc:
        raise BacktestAssemblyError(f"{label} assembled paper cycle is invalid: {exc}") from exc

    return {
        "paper_cycle": combined,
        "backtest_metadata": metadata,
        "assembly_provenance": {
            "market_input_sha256": hashlib.sha256(market_bytes).hexdigest(),
            "forecast_result_sha256": hashlib.sha256(forecast_bytes).hexdigest(),
            "forecast_model_id": forecast_doc.get("model_id"),
            "forecast_model_version": forecast_doc.get("model_version"),
            "forecast_model_artifact_sha256": forecast_doc.get("model_artifact_sha256"),
            "forecast_request_sha256": forecast_doc.get("request_sha256"),
            "feature_as_of": session_date.isoformat(),
            "cutoff_at": forecast_cutoff,
            "forecasts": provenance,
        },
    }


def assemble_prepared_backtest_bundle(manifest_path: str | Path, output_path: str | Path) -> dict:
    """Assemble and re-validate the canonical backtest bundle atomically."""
    source = Path(manifest_path)
    manifest, manifest_bytes = _read_json(source, "assembly manifest")
    if manifest.get("schema_version") != 1 or manifest.get("operation") != "historical_backtest_assembly":
        raise BacktestAssemblyError(
            "manifest must use schema_version 1 and operation historical_backtest_assembly"
        )
    entries = manifest.get("sessions")
    if not isinstance(entries, list) or len(entries) < 2:
        raise BacktestAssemblyError("manifest.sessions must contain at least two source-backed sessions")
    root = source.parent
    sessions = [_assemble_session(root, raw, index) for index, raw in enumerate(entries)]

    # Keep the canonical bundle schema unchanged; assembly evidence is added
    # to manifest parameters so the experiment hash covers every source file.
    experiment = _object(manifest.get("experiment"), "manifest.experiment")
    parameters = _object(experiment.get("parameters", {}), "manifest.experiment.parameters")
    experiment["parameters"] = {
        **parameters,
        "assembly_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "session_source_hashes": [
            {
                "market_input_sha256": session["assembly_provenance"]["market_input_sha256"],
                "forecast_result_sha256": session["assembly_provenance"]["forecast_result_sha256"],
            }
            for session in sessions
        ],
    }
    output = {
        "schema_version": 1,
        "experiment": experiment,
        "pre_registration": _object(manifest.get("pre_registration"), "manifest.pre_registration"),
        "exchange_calendar": _object(manifest.get("exchange_calendar"), "manifest.exchange_calendar"),
        "aum_levels": manifest.get("aum_levels"),
        "cost_multipliers": manifest.get("cost_multipliers"),
        "sessions": [
            {
                "paper_cycle": session["paper_cycle"],
                "backtest_metadata": session["backtest_metadata"],
                "assembly_provenance": session["assembly_provenance"],
            }
            for session in sessions
        ],
    }

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(output, handle, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        load_historical_backtest_bundle(temporary)
        os.replace(temporary, destination)
    except (HistoricalBacktestBundleError, OSError, TypeError, ValueError) as exc:
        raise BacktestAssemblyError(f"assembled historical bundle failed canonical validation: {exc}") from exc
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return {
        "status": "assembled",
        "session_count": len(sessions),
        "forecast_count": sum(len(session["assembly_provenance"]["forecasts"]) for session in sessions),
        "output": str(destination),
        "output_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "source_hashes": [session["assembly_provenance"] for session in sessions],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-assemble-backtest",
        description="Join sourced market inputs and PIT forecasts into a validated historical backtest bundle.",
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = assemble_prepared_backtest_bundle(args.manifest, args.output)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (BacktestAssemblyError, OSError, TypeError, ValueError) as exc:
        print(f"quant-m2-assemble-backtest: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
