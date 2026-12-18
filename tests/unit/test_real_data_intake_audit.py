"""Tests for the fail-closed real-data experiment intake auditor."""
import json
import hashlib
from pathlib import Path

from quant_next.evaluation.intake_audit import audit_experiment_intake, _sha256_path


def _valid_manifest(root: Path) -> Path:
    (root / "evidence").mkdir()
    (root / "data").mkdir()
    artifacts = {
        "calendar.csv": "session_date\n2025-01-01\n",
        "universe.csv": "instrument_id,symbol,listed_from,delisted_at\n1,AAA,2020-01-01,\n",
        "eod.csv": "trade_date,symbol,close\n2025-01-01,AAA,100\n",
        "eod.jsonl": '{"file":"data/eod.csv"}\n',
    }
    for name, value in artifacts.items():
        (root / ("evidence" if name in {"calendar.csv", "universe.csv"} else "data") / name).write_text(value)
    licence_bytes = b"approved academic research terms fixture"
    (root / "evidence" / "licence.pdf").write_bytes(licence_bytes)
    licence_sha = hashlib.sha256(licence_bytes).hexdigest()
    dataset_names = (
        "raw_eod_ohlcv", "corporate_actions", "historical_quotes", "return_panel",
        "cash_returns", "volume_adv", "market_restrictions", "sectors", "nifty_500_tri",
        "investable_universe_benchmark", "broker_fee_schedule", "tax_policy_schedule",
    )
    datasets = {}
    for name in dataset_names:
        path = "data/eod.csv" if name == "raw_eod_ohlcv" else "data"
        datasets[name] = {
            "status": "PRESENT_REVIEWED",
            "source_id": "fixture:approved",
            "path": path,
            "data_type": {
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
            }[name],
            "sha256": _sha256_path(root / path, root),
        }
    datasets["raw_eod_ohlcv"]["manifest"] = "data/eod.jsonl"
    datasets["raw_eod_ohlcv"]["manifest_sha256"] = _sha256_path(root / "data/eod.jsonl", root)
    datasets["historical_quotes"]["best_bid_offer_and_size_verified"] = True
    payload = {
        "schema_version": 1,
        "experiment": {
            "experiment_name": "fixture-study", "code_version": "a" * 40,
            "start_date": "2020-01-01", "end_date": "2025-12-31",
            "sealed_holdout_start": "2025-01-01", "purpose": "internal_research_backtest",
            "exchange": "NSE", "timezone": "Asia/Kolkata",
            "permission_evaluation_at": "2025-01-10T15:30:00+05:30",
        },
        "calendar": {
            "source_id": "fixture:approved", "sha256": hashlib.sha256((root / "evidence" / "calendar.csv").read_bytes()).hexdigest(), "path": "evidence/calendar.csv",
            "data_type": "exchange_calendar", "grade": "verified_official", "sessions_complete_and_special_sessions_checked": True,
        },
        "historical_universe": {
            "source_id": "fixture:approved", "sha256": hashlib.sha256((root / "evidence" / "universe.csv").read_bytes()).hexdigest(), "path": "evidence/universe.csv",
            "data_type": "historical_universe", "delisted_included": True, "listing_delisting_effective_dates_verified": True,
        },
        "source_permissions": [{
            "source_id": "fixture:approved", "provider": "Fixture",
            "data_types": [
                "eod_ohlcv", "corporate_actions", "historical_quotes",
                "historical_return_panel", "cash_rate", "derived_volume_adv",
                "market_restrictions", "sector_classification",
                "benchmark_tri", "universe_benchmark", "broker_fee_schedule",
                "tax_policy_schedule", "exchange_calendar", "historical_universe",
                "round_trip_cost_assumptions", "duration_model_calibration", "ood_calibration_data"
            ], "permitted_uses": ["research", "backtest"],
            "permission_status": "research_only", "terms_reference": "reviewed terms",
            "licence_document_sha256": licence_sha, "licence_document_path": "evidence/licence.pdf", "review_reference": "review-1",
            "reviewed_by": "reviewer", "reviewed_at": "2024-01-01T00:00:00Z",
            "valid_from": "2024-01-01T00:00:00Z", "valid_to": None,
        }],
        "datasets": datasets,
        "execution_assumptions": {
            "round_trip_cost_source_id": "fixture:approved", "cost_model_review_reference": "cost-review",
            "duration_distribution_source_id": "fixture:approved", "ood_calibration_source_id": "fixture:approved",
        },
        "pre_registration": {
            "benchmark": "NIFTY_500_TRI", "minimum_net_excess_return": "0",
            "maximum_drawdown": "0.2", "turnover_limit": "5", "capacity_limit": "1000000",
            "trial_budget": 10, "kill_rule": "Stop on material data or risk breach.",
        },
        "readiness_gates": {
            "licensed_data": True, "point_in_time_universe_verified": True,
            "corporate_actions_verified": True, "quotes_and_size_verified": True,
            "restrictions_verified": True, "benchmark_history_verified": True,
            "tax_and_fee_schedules_verified": True, "source_coverage_audit_passed": True,
            "sealed_holdout_reserved": True,
        },
    }
    path = root / "configs" / "intake.json"
    path.parent.mkdir()
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_complete_structural_intake_still_requires_human_review(tmp_path):
    manifest = _valid_manifest(tmp_path)
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert report["blockers"] == []
    assert report["automatic_approval"] is False
    assert report["backtest_authorized"] is False
    assert report["manifest_sha256"]
    assert len(report["artifacts"]) >= 5


def test_default_template_style_missing_inputs_is_blocked(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["readiness_gates"]["licensed_data"] = False
    payload["datasets"]["historical_quotes"]["status"] = "NOT_PROVIDED"
    payload["historical_universe"]["delisted_included"] = False
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("licensed_data" in item for item in report["blockers"])
    assert any("historical_quotes.status" in item for item in report["blockers"])
    assert any("delisted_included" in item for item in report["blockers"])


def test_dataset_hash_mismatch_is_a_blocker(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["calendar"]["sha256"] = "0" * 64
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("SHA-256 does not match" in item for item in report["blockers"])


def test_path_traversal_is_rejected(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["calendar"]["path"] = "../outside.csv"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("escapes --repo-root" in item for item in report["blockers"])


def test_unreviewed_or_non_backtest_permission_is_rejected(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["source_permissions"][0]["permission_status"] = "unverified"
    payload["source_permissions"][0]["permitted_uses"] = ["research"]
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("does not grant reviewed" in item for item in report["blockers"])
    assert any("include backtest" in item for item in report["blockers"])


def test_manifest_must_live_inside_repo_root(tmp_path):
    manifest = _valid_manifest(tmp_path)
    outside = tmp_path.parent / "outside-intake.json"
    outside.write_text(manifest.read_text())
    try:
        audit_experiment_intake(outside, tmp_path)
    except ValueError as exc:
        assert "inside --repo-root" in str(exc)
    else:
        raise AssertionError("expected manifest path traversal rejection")



def test_dataset_source_must_match_a_reviewed_permission_record(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["datasets"]["raw_eod_ohlcv"]["source_id"] = "unreviewed:source"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("no reviewed backtest permission" in item for item in report["blockers"])


def test_boolean_schema_version_is_rejected(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["schema_version"] = True
    manifest.write_text(json.dumps(payload))
    try:
        audit_experiment_intake(manifest, tmp_path)
    except ValueError as exc:
        assert "schema_version" in str(exc)
    else:
        raise AssertionError("boolean schema_version must not be accepted as integer 1")


def test_licence_document_hash_must_match_evidence_file(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["source_permissions"][0]["licence_document_sha256"] = "0" * 64
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("licence_document SHA-256 does not match" in item for item in report["blockers"])


def test_symlinked_artifact_path_is_rejected_even_when_target_is_inside_repo(tmp_path):
    manifest = _valid_manifest(tmp_path)
    link = tmp_path / "evidence" / "calendar-link.csv"
    link.symlink_to(tmp_path / "evidence" / "calendar.csv")
    payload = json.loads(manifest.read_text())
    payload["calendar"]["path"] = "evidence/calendar-link.csv"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("calendar path contains a symlink" in item for item in report["blockers"])


def test_nested_symlink_inside_dataset_directory_is_rejected(tmp_path):
    manifest = _valid_manifest(tmp_path)
    (tmp_path / "data" / "linked-eod.csv").symlink_to(tmp_path / "data" / "eod.csv")
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("contains a symlink" in item for item in report["blockers"])


def test_symlinked_manifest_is_rejected_before_path_resolution(tmp_path):
    manifest = _valid_manifest(tmp_path)
    link = tmp_path / "configs" / "intake-link.json"
    link.symlink_to(manifest)
    try:
        audit_experiment_intake(link, tmp_path)
    except ValueError as exc:
        assert "manifest path contains a symlink" in str(exc)
    else:
        raise AssertionError("symlinked intake manifest must be rejected")


def test_permission_for_eod_does_not_implicitly_authorize_quotes(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["source_permissions"][0]["data_types"].remove("historical_quotes")
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any(
        "datasets.historical_quotes.source_id permission does not cover data type" in item
        for item in report["blockers"]
    )


def test_required_dataset_hash_and_type_are_mandatory(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["datasets"]["corporate_actions"].pop("sha256")
    payload["datasets"]["corporate_actions"]["data_type"] = "eod_ohlcv"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("datasets.corporate_actions.sha256" in item for item in report["blockers"])
    assert any("datasets.corporate_actions.data_type" in item for item in report["blockers"])


def test_execution_assumption_source_must_be_reviewed_for_its_data_type(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["execution_assumptions"]["ood_calibration_source_id"] = "unreviewed:ood"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any(
        "execution_assumptions.ood_calibration_source_id has no reviewed backtest permission" in item
        for item in report["blockers"]
    )


def test_permission_expired_before_planned_data_use_is_rejected(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["source_permissions"][0]["valid_to"] = "2025-01-09T23:59:59Z"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("valid_to precedes experiment.permission_evaluation_at" in item for item in report["blockers"])


def test_permission_not_yet_effective_on_planned_data_use_is_rejected(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["source_permissions"][0]["valid_from"] = "2025-02-01T00:00:00Z"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("valid_from is after experiment.permission_evaluation_at" in item for item in report["blockers"])


def test_permission_review_cannot_postdate_planned_data_use(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["source_permissions"][0]["reviewed_at"] = "2025-02-01T00:00:00Z"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("reviewed_at is after experiment.permission_evaluation_at" in item for item in report["blockers"])


def test_permission_evaluation_timestamp_is_required(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["experiment"].pop("permission_evaluation_at")
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("permission_evaluation_at" in item for item in report["blockers"])


def test_historical_universe_sha256_is_mandatory(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["historical_universe"].pop("sha256")
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("historical_universe.sha256" in item for item in report["blockers"])


def test_permission_valid_to_must_not_precede_valid_from(tmp_path):
    manifest = _valid_manifest(tmp_path)
    payload = json.loads(manifest.read_text())
    payload["source_permissions"][0]["valid_from"] = "2025-02-01T00:00:00Z"
    payload["source_permissions"][0]["valid_to"] = "2025-01-01T00:00:00Z"
    payload["experiment"]["permission_evaluation_at"] = "2024-12-15T00:00:00Z"
    manifest.write_text(json.dumps(payload))
    report = audit_experiment_intake(manifest, tmp_path)
    assert report["status"] == "BLOCKED"
    assert any("valid_from is after" in item for item in report["blockers"])
    assert any("valid_to must not precede valid_from" in item for item in report["blockers"])
