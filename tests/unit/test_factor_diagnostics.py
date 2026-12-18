import json
from datetime import date, timedelta
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest

from quant_next.evaluation.factor_diagnostics import (
    PITFactorDiagnosticsConfig,
    PITFactorDiagnosticsEvaluator,
    PITFactorDiagnosticsRejected,
    PITFactorEvaluationSample,
    main,
)


SNAPSHOT = "a" * 64
REVISION = "b" * 32
START = date(2026, 1, 1)


def _samples(session_count=6, cross_section=20, *, ties=False, sector_offset=False):
    rows = []
    for session_index in range(session_count):
        decision = START + timedelta(days=session_index * 30)
        for instrument_index in range(cross_section):
            instrument = UUID(int=instrument_index + 1)
            sector = "BANKS" if instrument_index < cross_section // 2 else "TECH"
            score = Decimal("1") if ties else Decimal(instrument_index)
            if sector_offset:
                return_value = (
                    Decimal("0.20") if sector == "TECH" else Decimal("0.02")
                ) + Decimal(instrument_index % 10) / Decimal("100")
            else:
                return_value = Decimal(instrument_index) / Decimal("100")
            target_start = decision + timedelta(days=1)
            target_end = target_start + timedelta(days=20)
            rows.append(PITFactorEvaluationSample(
                instrument_id=instrument,
                decision_session=decision,
                label_start_session=target_start,
                label_end_session=target_end,
                horizon_sessions=21,
                factor_score=score,
                realized_return=return_value,
                benchmark_return=Decimal("0.01"),
                sector=sector,
                input_snapshot_sha256=SNAPSHOT,
                source_revision_ids=(REVISION,),
            ))
    return rows


def _config(**overrides):
    values = {
        "top_bucket_fraction": Decimal("0.20"),
        "minimum_cross_section": 10,
        "minimum_sector_members": 5,
        "minimum_sessions": 3,
    }
    values.update(overrides)
    return PITFactorDiagnosticsConfig(**values)


def test_monotonic_factor_has_positive_rank_ic_and_top_bucket_spread():
    result = PITFactorDiagnosticsEvaluator(_config()).evaluate(_samples())
    assert result.report.sessions_used == 6
    assert result.report.mean_rank_ic == Decimal("1")
    assert result.report.positive_rank_ic_fraction == Decimal("1")
    assert result.report.mean_long_short_spread > 0
    assert result.report.mean_top_bucket_active_return > 0
    assert result.report.mean_top_bucket_jaccard_churn == 0
    assert result.report.allocation_eligible is False
    assert result.report.profitability_validated is False


def test_equal_factor_scores_do_not_manufacture_rank_ic_or_bucket_spread():
    result = PITFactorDiagnosticsEvaluator(_config()).evaluate(_samples(ties=True))
    assert result.report.mean_rank_ic is None
    assert result.report.mean_long_short_spread == 0
    assert all(row.top_bucket_count == 20 and row.bottom_bucket_count == 20 for row in result.sessions)


def test_sector_neutral_rank_ic_uses_within_sector_order_not_sector_level():
    result = PITFactorDiagnosticsEvaluator(_config()).evaluate(_samples(sector_offset=True))
    assert result.report.mean_sector_neutral_rank_ic == Decimal("1")


def test_duplicate_samples_and_overlapping_label_windows_are_rejected():
    rows = _samples(session_count=3, cross_section=10)
    with pytest.raises(PITFactorDiagnosticsRejected, match="duplicate"):
        PITFactorDiagnosticsEvaluator(_config()).evaluate(rows + [rows[0]])

    overlapping = list(rows)
    # Extend the first observation's known label window so it crosses the
    # next decision's otherwise-valid label start for the same instrument.
    overlapping[0] = replace(
        overlapping[0],
        label_end_session=overlapping[0].label_end_session + timedelta(days=20),
    )
    with pytest.raises(PITFactorDiagnosticsRejected, match="overlapping"):
        PITFactorDiagnosticsEvaluator(_config()).evaluate(overlapping)


def test_label_window_must_follow_decision_and_revision_provenance_is_required():
    sample = _samples(session_count=3, cross_section=10)[0]
    with pytest.raises(ValueError, match="begin after"):
        PITFactorEvaluationSample(
            sample.instrument_id, sample.decision_session,
            sample.decision_session, sample.label_end_session, 21,
            sample.factor_score, sample.realized_return,
            sample.benchmark_return, sample.sector,
            SNAPSHOT, (REVISION,),
        )
    with pytest.raises(ValueError, match="source_revision_ids"):
        PITFactorEvaluationSample(
            sample.instrument_id, sample.decision_session,
            sample.label_start_session, sample.label_end_session, 21,
            sample.factor_score, sample.realized_return,
            sample.benchmark_return, sample.sector,
            SNAPSHOT, (),
        )


def test_multiple_forward_return_horizons_cannot_be_mixed():
    rows = _samples(session_count=3, cross_section=10)
    rows[0] = replace(rows[0], horizon_sessions=63)
    with pytest.raises(PITFactorDiagnosticsRejected, match="single forward-return horizon"):
        PITFactorDiagnosticsEvaluator(_config()).evaluate(rows)


def test_cross_section_cannot_mix_pit_input_snapshot_digests():
    rows = _samples(session_count=3, cross_section=10)
    rows[0] = replace(rows[0], input_snapshot_sha256="c" * 64)
    with pytest.raises(PITFactorDiagnosticsRejected, match="mixes PIT cross-sectional input snapshots"):
        PITFactorDiagnosticsEvaluator(_config()).evaluate(rows)


def test_factor_diagnostics_cli_writes_atomic_json_report(tmp_path, capsys):
    samples = _samples(session_count=3, cross_section=10)
    input_path = tmp_path / "samples.json"
    output_path = tmp_path / "reports" / "factor-diagnostics.json"
    payload = {
        "schema_version": 1,
        "samples": [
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
            for row in samples
        ],
    }
    input_path.write_text(json.dumps(payload), encoding="utf-8")
    rc = main([
        "--input", str(input_path), "--output", str(output_path),
        "--minimum-cross-section", "10", "--minimum-sector-members", "5",
        "--minimum-sessions", "3",
    ])
    assert rc == 0
    output = json.loads(output_path.read_text(encoding="utf-8"))
    assert output["schema_version"] == 1
    assert output["report"]["horizon_sessions"] == 21
    assert output["report"]["allocation_eligible"] is False
    assert len(output["sessions"]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "completed"


def test_factor_diagnostics_cli_rejects_unexpected_schema_keys(tmp_path):
    input_path = tmp_path / "bad.json"
    output_path = tmp_path / "out.json"
    input_path.write_text(json.dumps({"schema_version": 1, "samples": [], "guess": True}), encoding="utf-8")
    assert main(["--input", str(input_path), "--output", str(output_path)]) == 2
    assert not output_path.exists()


def test_small_or_insufficient_sessions_fail_closed():
    rows = _samples(session_count=3, cross_section=4)
    with pytest.raises(PITFactorDiagnosticsRejected, match="usable decision sessions"):
        PITFactorDiagnosticsEvaluator(_config(minimum_cross_section=10)).evaluate(rows)

    rows = _samples(session_count=2, cross_section=20)
    with pytest.raises(PITFactorDiagnosticsRejected, match="usable decision sessions"):
        PITFactorDiagnosticsEvaluator(_config()).evaluate(rows)
