"""Tests for immutable, restart-safe research trial counting."""
import sqlite3
from pathlib import Path

import pytest

from quant_next.evaluation.experiment_manifest import ManifestBuilder
from quant_next.evaluation.trial_ledger import (
    SQLiteTrialLedger,
    TrialLedgerError,
    TrialState,
)


def manifest(name="momentum-ablation"):
    return (
        ManifestBuilder(name)
        .with_code_version("abc123")
        .with_data_snapshot("pit-snapshot-2026-12-01")
        .with_parameters({"lookback": 252, "threshold": "0.02"})
        .with_random_seed("bootstrap", 7)
        .build()
    )


def test_trial_ledger_persists_started_completed_and_failed_trials(tmp_path):
    path = tmp_path / "research.sqlite"
    ledger = SQLiteTrialLedger(path)
    first = ledger.start_trial(manifest(), metadata={"family": "momentum"})
    ledger.complete_trial(
        first,
        results_summary={"oos_sharpe": "0.8", "max_drawdown": "-0.12"},
        conclusion="Did not beat the volatility-matched baseline.",
        passed_promotion_gate=False,
        promotion_reason="Insufficient OOS evidence",
    )
    second = ledger.start_trial(manifest("reversal"))
    ledger.fail_trial(second, error_type="DataGap", message="Missing PIT observations")
    assert ledger.total_trials() == 2
    ledger.close()

    recovered = SQLiteTrialLedger(path)
    trials = recovered.list_trials()
    assert len(trials) == 2
    assert {item["state"] for item in trials} == {
        TrialState.COMPLETED, TrialState.FAILED
    }
    assert recovered.get_trial(first)["terminal"]["payload"]["passed_promotion_gate"] is False
    assert recovered.statistics() == {
        "total_trials": 2,
        "started": 0,
        "completed": 1,
        "failed": 1,
    }
    recovered.close()


def test_started_trials_count_even_before_they_finish(tmp_path):
    ledger = SQLiteTrialLedger(tmp_path / "trials.sqlite")
    trial_id = ledger.start_trial(manifest())
    assert ledger.total_trials() == 1
    assert ledger.get_trial(trial_id)["state"] == TrialState.STARTED
    ledger.close()


def test_trial_requires_complete_verified_manifest(tmp_path):
    ledger = SQLiteTrialLedger(tmp_path / "trials.sqlite")
    incomplete = ManifestBuilder("incomplete").build()
    with pytest.raises(TrialLedgerError, match="code_version"):
        ledger.start_trial(incomplete)
    ledger.close()


def test_trial_cannot_be_completed_or_failed_twice(tmp_path):
    ledger = SQLiteTrialLedger(tmp_path / "trials.sqlite")
    trial_id = ledger.start_trial(manifest())
    ledger.complete_trial(
        trial_id,
        results_summary={"return": "0.1"},
        conclusion="Completed",
        passed_promotion_gate=False,
    )
    with pytest.raises(TrialLedgerError, match="terminal trial"):
        ledger.complete_trial(
            trial_id,
            results_summary={},
            conclusion="duplicate",
            passed_promotion_gate=False,
        )
    ledger.close()


def test_nan_and_infinity_in_results_are_rejected(tmp_path):
    ledger = SQLiteTrialLedger(tmp_path / "trials.sqlite")
    trial_id = ledger.start_trial(manifest())
    with pytest.raises(ValueError, match="finite JSON data"):
        ledger.complete_trial(
            trial_id,
            results_summary={"sharpe": float("nan")},
            conclusion="Invalid",
            passed_promotion_gate=False,
        )
    # Invalid data did not close the trial; a valid failure can still be recorded.
    ledger.fail_trial(trial_id, error_type="InvalidMetric", message="Non-finite Sharpe")
    ledger.close()


def test_trial_event_rows_are_append_only(tmp_path):
    path = tmp_path / "trials.sqlite"
    ledger = SQLiteTrialLedger(path)
    ledger.start_trial(manifest())
    ledger.close()
    connection = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM trial_events")
    connection.close()


def test_terminal_event_must_use_original_manifest_hash(tmp_path):
    ledger = SQLiteTrialLedger(tmp_path / "trials.sqlite")
    trial_id = ledger.start_trial(manifest())
    start = ledger.get_trial(trial_id)["start"]
    from uuid import uuid4
    with pytest.raises(TrialLedgerError, match="manifest does not match"):
        ledger._append_event(
            trial_id, TrialState.COMPLETED, uuid4(), start["manifest_hash"],
            {"results_summary": {}},
        )
    ledger.close()
