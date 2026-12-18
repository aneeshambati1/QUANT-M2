"""Command-line tests for frozen PIT forecaster training."""
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from quant_next.evaluation.cli import main
from quant_next.evaluation.pit_distributional_forecaster import PITDistributionalForecaster


def _dataset_bundle():
    examples = []
    base = date(2020, 1, 1)
    for sample in range(60):
        feature_day = base + timedelta(days=sample * 30)
        momentum = Decimal(sample % 13 - 6) / Decimal("100")
        for security in range(5):
            instrument_id = UUID(int=security + 1)
            volatility = Decimal((sample * 3 + security) % 11 + 1) / Decimal("100")
            trend = Decimal((sample * 7 + security * 2) % 17 - 8) / Decimal("100")
            noise = Decimal((sample * 5 + security * 3) % 9 - 4) / Decimal("10000")
            target = (
                Decimal("0.08") * momentum
                - Decimal("0.05") * volatility
                + Decimal("0.03") * trend
                + noise
            )
            examples.append({
                "instrument_id": str(instrument_id),
                "feature_as_of": feature_day.isoformat(),
                "target_start": (feature_day + timedelta(days=1)).isoformat(),
                "target_end": (feature_day + timedelta(days=30)).isoformat(),
                "target_horizon_sessions": 21,
                "feature_snapshot_id": hashlib.sha256(
                    f"feature:{security}:{sample}".encode()
                ).hexdigest(),
                "label_snapshot_id": hashlib.sha256(
                    f"label:{security}:{sample}".encode()
                ).hexdigest(),
                "feature_version": "pit-feature-v1",
                "features": {
                    "momentum_12_1": str(momentum),
                    "realized_volatility_63": str(volatility),
                    "price_vs_sma_50": str(trend),
                },
                "target_return": str(target),
            })
    payload = {
        "schema_version": 1,
        "operation": "pit_training_dataset",
        "dataset_cutoff": "2024-12-31",
        "training_knowledge_cutoff": "2024-12-31T23:59:00+05:30",
        "temporal_mode": "historical_public",
        "horizon_sessions": 21,
        "examples": examples,
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    )
    payload["dataset_bundle_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return payload


def test_train_pit_forecaster_cli_validates_dataset_and_never_auto_approves(tmp_path):
    dataset = tmp_path / "dataset.json"
    dataset.write_text(json.dumps(_dataset_bundle()), encoding="utf-8")
    model_path = tmp_path / "model.json"
    report_path = tmp_path / "report.json"

    rc = main([
        "train-pit-forecaster",
        "--dataset", str(dataset),
        "--training-cutoff", "2021-01-01",
        "--evaluation-start", "2022-01-01",
        "--evaluation-cutoff", "2024-01-01",
        "--minimum-training-samples", "10",
        "--minimum-residual-samples", "10",
        "--minimum-evaluation-samples", "10",
        "--model-output", str(model_path),
        "--report-output", str(report_path),
    ])
    assert rc == 0
    assert model_path.exists()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    model = PITDistributionalForecaster.load(model_path)
    assert report["model_id"] == model.model_id
    assert report["model_artifact_sha256"]
    assert report["training_sample_count"] >= 10
    assert report["residual_sample_count"] >= 10
    assert report["evaluation_sample_count"] >= 10
    assert report["calibration_approved"] is False
    assert report["allocation_eligible"] is False
    assert report["human_review_required"] is True
    assert report["calibration_metrics"]["calibrated"] is False


def test_train_pit_forecaster_cli_rejects_dataset_checksum_tampering(tmp_path, capsys):
    payload = _dataset_bundle()
    payload["examples"][0]["target_return"] = "0.99"
    dataset = tmp_path / "tampered.json"
    dataset.write_text(json.dumps(payload), encoding="utf-8")
    rc = main([
        "train-pit-forecaster",
        "--dataset", str(dataset),
        "--training-cutoff", "2021-01-01",
        "--evaluation-start", "2022-01-01",
        "--evaluation-cutoff", "2024-01-01",
        "--model-output", str(tmp_path / "must-not-exist.json"),
    ])
    assert rc == 2
    assert "dataset bundle SHA-256 does not match" in capsys.readouterr().err
