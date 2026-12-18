"""Tests for independent multi-horizon PIT walk-forward orchestration."""
import hashlib
import json
from pathlib import Path

from quant_next.evaluation import multi_horizon_validation as module


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _dataset(horizon: int) -> dict:
    payload = {
        "schema_version": 1,
        "operation": "pit_training_dataset",
        "dataset_cutoff": "2025-12-31",
        "horizon_sessions": horizon,
        "examples": [{"target_horizon_sessions": horizon}],
    }
    payload["dataset_bundle_sha256"] = module._canonical_sha(payload)
    return payload


def _fold_reports() -> list[dict]:
    return [
        {
            "fold": 1,
            "training_cutoff": "2020-01-31",
            "evaluation_start": "2020-02-01",
            "evaluation_cutoff": "2020-03-31",
            "model_id": "model-1",
            "model_version": "version-1",
            "model_artifact_sha256": "a" * 64,
            "evaluation_report_sha256": "b" * 64,
            "evaluation_sample_count": 6,
            "approval_required": True,
            "allocation_eligible": False,
        },
        {
            "fold": 2,
            "training_cutoff": "2020-03-31",
            "evaluation_start": "2020-04-01",
            "evaluation_cutoff": "2020-05-31",
            "model_id": "model-2",
            "model_version": "version-2",
            "model_artifact_sha256": "c" * 64,
            "evaluation_report_sha256": "d" * 64,
            "evaluation_sample_count": 6,
            "approval_required": True,
            "allocation_eligible": False,
        },
    ]


def _splits() -> list[dict]:
    return [
        {
            "training_cutoff": "2020-01-31",
            "evaluation_start": "2020-02-01",
            "evaluation_cutoff": "2020-03-31",
        },
        {
            "training_cutoff": "2020-03-31",
            "evaluation_start": "2020-04-01",
            "evaluation_cutoff": "2020-05-31",
        },
    ]


def _manifest(tmp_path: Path, horizons=(21, 63)) -> Path:
    rows = []
    for horizon in horizons:
        dataset_path = tmp_path / "datasets" / f"horizon-{horizon}.json"
        split_path = tmp_path / "splits" / f"horizon-{horizon}.json"
        _write_json(dataset_path, _dataset(horizon))
        _write_json(split_path, _splits())
        rows.append({
            "horizon_sessions": horizon,
            "dataset_json": dataset_path.relative_to(tmp_path).as_posix(),
            "split_manifest_json": split_path.relative_to(tmp_path).as_posix(),
        })
    path = tmp_path / "manifest.json"
    _write_json(path, {
        "schema_version": 1,
        "operation": "pit_multi_horizon_validation",
        "horizons": rows,
    })
    return path


def test_multi_horizon_validation_runs_independent_walk_forward_jobs(tmp_path, monkeypatch, capsys):
    manifest = _manifest(tmp_path)
    calls = []

    def fake_walk_forward(args):
        calls.append(args)
        args.model_output_dir.mkdir(parents=True)
        (args.model_output_dir / "fold-01-model.json").write_text(
            json.dumps({"horizon": json.loads(args.dataset_json.read_text())["horizon_sessions"]}),
            encoding="utf-8",
        )
        split_raw = args.split_manifest_json.read_bytes()
        dataset = json.loads(args.dataset_json.read_text(encoding="utf-8"))
        report = {
            "schema_version": 1,
            "operation": "pit_distributional_walk_forward",
            "dataset_bundle_sha256": dataset["dataset_bundle_sha256"],
            "split_manifest_sha256": hashlib.sha256(split_raw).hexdigest(),
            "fold_count": len(json.loads(split_raw)),
            "folds": _fold_reports(),
            "total_oos_observations": 12,
            "allocation_eligible": False,
            "promotion": "NOT_PERFORMED",
            "real_money_execution": "NOT_PERFORMED",
        }
        _write_json(args.report_output, report)
        return 0

    monkeypatch.setattr(module, "_walk_forward_pit_forecaster", fake_walk_forward)
    output_dir = tmp_path / "validation-output"
    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 0
    assert len(calls) == 2
    assert [call.dataset_json.name for call in calls] == ["horizon-21.json", "horizon-63.json"]
    summary = json.loads((output_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["horizon_count"] == 2
    assert [item["horizon_sessions"] for item in summary["horizons"]] == [21, 63]
    assert summary["total_oos_observations"] == 24
    assert summary["cross_horizon_residual_pooling"] == "NOT_PERFORMED"
    assert summary["cross_horizon_model_blending"] == "NOT_PERFORMED"
    assert summary["allocation_eligible"] is False
    assert len(summary["horizons"][0]["artifacts"]) == 1
    assert "status" in json.loads(capsys.readouterr().out)


def test_invalid_dataset_digest_fails_closed_before_output_creation(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    dataset_path = tmp_path / "datasets" / "horizon-21.json"
    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    payload["examples"][0]["target_horizon_sessions"] = 63
    _write_json(dataset_path, payload)
    output_dir = tmp_path / "must-not-exist"

    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert not output_dir.exists()
    assert "SHA-256 is invalid" in capsys.readouterr().err


def test_existing_output_directory_is_never_overwritten(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    output_dir = tmp_path / "existing"
    output_dir.mkdir()
    sentinel = output_dir / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert "refusing overwrite" in capsys.readouterr().err


def test_bad_second_horizon_cleans_partial_outputs(tmp_path, monkeypatch, capsys):
    manifest = _manifest(tmp_path)
    calls = 0

    def fail_on_second(args):
        nonlocal calls
        calls += 1
        args.model_output_dir.mkdir(parents=True)
        (args.model_output_dir / "partial.txt").write_text("partial", encoding="utf-8")
        if calls == 2:
            raise ValueError("synthetic second-horizon failure")
        split_raw = args.split_manifest_json.read_bytes()
        dataset = json.loads(args.dataset_json.read_text(encoding="utf-8"))
        _write_json(args.report_output, {
            "operation": "pit_distributional_walk_forward",
            "dataset_bundle_sha256": dataset["dataset_bundle_sha256"],
            "split_manifest_sha256": hashlib.sha256(split_raw).hexdigest(),
            "fold_count": 2,
            "folds": _fold_reports(),
            "total_oos_observations": 12,
            "allocation_eligible": False,
            "promotion": "NOT_PERFORMED",
            "real_money_execution": "NOT_PERFORMED",
        })
        return 0

    monkeypatch.setattr(module, "_walk_forward_pit_forecaster", fail_on_second)
    output_dir = tmp_path / "discard-on-failure"
    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert not output_dir.exists()
    assert "synthetic second-horizon failure" in capsys.readouterr().err


def test_split_windows_must_be_chronological_and_non_overlapping(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    split_path = tmp_path / "splits" / "horizon-21.json"
    splits = _splits()
    splits[1]["training_cutoff"] = "2020-03-29"
    splits[1]["evaluation_start"] = "2020-03-30"
    _write_json(split_path, splits)
    output_dir = tmp_path / "rejected"

    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert not output_dir.exists()
    assert "OOS evaluation windows must not overlap" in capsys.readouterr().err



def test_manifest_boolean_schema_version_is_rejected(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["schema_version"] = True
    _write_json(manifest, payload)
    output_dir = tmp_path / "boolean-manifest-schema"

    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert not output_dir.exists()
    assert "schema_version 1" in capsys.readouterr().err


def test_dataset_boolean_schema_version_is_rejected_even_with_recomputed_digest(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    dataset_path = tmp_path / "datasets" / "horizon-21.json"
    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    payload["schema_version"] = True
    payload.pop("dataset_bundle_sha256")
    payload["dataset_bundle_sha256"] = module._canonical_sha(payload)
    _write_json(dataset_path, payload)
    output_dir = tmp_path / "boolean-dataset-schema"

    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert not output_dir.exists()
    assert "schema_version 1" in capsys.readouterr().err


def test_split_dates_must_use_canonical_iso_format(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    split_path = tmp_path / "splits" / "horizon-21.json"
    splits = _splits()
    # Some supported Python versions reject this form during parsing, while
    # others parse it; either way, the persisted contract requires YYYY-MM-DD.
    splits[0]["evaluation_start"] = "20200201"
    _write_json(split_path, splits)
    output_dir = tmp_path / "non-canonical-date"

    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert not output_dir.exists()
    error = capsys.readouterr().err
    assert "evaluation_start" in error
    assert "YYYY-MM-DD" in error


def test_report_fold_dates_must_match_input_split_manifest(tmp_path, monkeypatch, capsys):
    manifest = _manifest(tmp_path)

    def mismatched_walk_forward(args):
        args.model_output_dir.mkdir(parents=True)
        (args.model_output_dir / "fold-01-model.json").write_text("{}", encoding="utf-8")
        split_raw = args.split_manifest_json.read_bytes()
        dataset = json.loads(args.dataset_json.read_text(encoding="utf-8"))
        folds = _fold_reports()
        folds[1]["evaluation_start"] = "2020-04-02"
        _write_json(args.report_output, {
            "schema_version": 1,
            "operation": "pit_distributional_walk_forward",
            "dataset_bundle_sha256": dataset["dataset_bundle_sha256"],
            "split_manifest_sha256": hashlib.sha256(split_raw).hexdigest(),
            "fold_count": 2,
            "folds": folds,
            "total_oos_observations": 12,
            "allocation_eligible": False,
            "promotion": "NOT_PERFORMED",
            "real_money_execution": "NOT_PERFORMED",
        })
        return 0

    monkeypatch.setattr(module, "_walk_forward_pit_forecaster", mismatched_walk_forward)
    output_dir = tmp_path / "mismatched-fold-report"

    rc = module.main(["--manifest", str(manifest), "--output-dir", str(output_dir)])

    assert rc == 2
    assert not output_dir.exists()
    assert "model provenance, approval or sample checks" in capsys.readouterr().err
