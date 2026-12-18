"""Tests for point-in-time joint moving-block bootstrap scenarios."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quant_next.portfolio.scenario_generation import (
    HistoricalReturnObservation,
    MovingBlockBootstrapScenarioGenerator,
    PITHistoricalReturnPanel,
    ScenarioGenerationRejected,
)
from quant_next.portfolio.scenario_optimizer import (
    JointReturnScenario,
    JointScenarioSet,
)


UTC = timezone.utc
A = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
B = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
CUTOFF = datetime(2024, 1, 20, 15, 30, tzinfo=UTC)


def make_panel(*, n=12, include_b=True, snapshot_id=None):
    rows = []
    for index in range(n):
        session = date(2024, 1, 1) + timedelta(days=index)
        common = Decimal("0.01") if index % 2 == 0 else Decimal("-0.005")
        returns = {A: common}
        if include_b:
            returns[B] = common
        rows.append(HistoricalReturnObservation(
            session_date=session,
            cash_return=Decimal("0.0001"),
            instrument_returns=returns,
        ))
    return PITHistoricalReturnPanel(
        snapshot_id=snapshot_id or uuid4(),
        cutoff_at=CUTOFF,
        provenance_ref="fixture:pit-daily-returns-v1",
        instrument_ids=(A, B) if include_b else (A,),
        observations=tuple(rows),
    )


def test_scenario_generator_is_reproducible_and_probabilities_sum_exactly():
    panel = make_panel()
    first = MovingBlockBootstrapScenarioGenerator(
        scenario_count=7,
        block_length=3,
        minimum_history_sessions=10,
        seed=42,
    ).generate(panel, horizon_sessions=5)
    second = MovingBlockBootstrapScenarioGenerator(
        scenario_count=7,
        block_length=3,
        minimum_history_sessions=10,
        seed=42,
    ).generate(panel, horizon_sessions=5)

    assert first.scenario_set_id == second.scenario_set_id
    assert first.scenarios == second.scenarios
    assert sum((item.probability for item in first.scenarios), Decimal("0")) == Decimal("1")
    assert first.horizon_sessions == 5
    assert first.cutoff_at == CUTOFF
    assert first.generator_version == "moving-block-bootstrap-v1"


def test_joint_blocks_preserve_cross_sectional_dependence_and_daily_paths():
    panel = make_panel()
    scenarios = MovingBlockBootstrapScenarioGenerator(
        scenario_count=4,
        block_length=2,
        minimum_history_sessions=10,
        seed=5,
    ).generate(panel, horizon_sessions=6)

    for scenario in scenarios.scenarios:
        assert len(scenario.path_cash_returns) == 6
        assert len(scenario.path_instrument_returns) == 6
        assert scenario.cash_return > Decimal("-1")
        for row in scenario.path_instrument_returns:
            assert row[A] == row[B]
        for instrument_id in (A, B):
            assert abs(scenario.instrument_returns[instrument_id] - (
                _compound(row[instrument_id] for row in scenario.path_instrument_returns)
            )) <= Decimal("0.0000000001")


def _compound(values):
    growth = Decimal("1")
    for value in values:
        growth *= Decimal("1") + value
    return growth - Decimal("1")


def test_panel_rejects_future_observations():
    row = HistoricalReturnObservation(
        session_date=CUTOFF.date() + timedelta(days=1),
        cash_return=Decimal("0"),
        instrument_returns={A: Decimal("0.01")},
    )
    with pytest.raises(ScenarioGenerationRejected, match="future return observation"):
        PITHistoricalReturnPanel(
            snapshot_id=uuid4(),
            cutoff_at=CUTOFF,
            provenance_ref="fixture:future",
            instrument_ids=(A,),
            observations=(row,),
        )


def test_panel_rejects_missing_asset_returns_instead_of_filling_zero():
    rows = []
    for index in range(10):
        rows.append(HistoricalReturnObservation(
            session_date=date(2024, 1, 1) + timedelta(days=index),
            cash_return=Decimal("0"),
            instrument_returns={A: Decimal("0.01")} if index < 9 else {
                A: Decimal("0.01"), B: Decimal("0.02")
            },
        ))
    with pytest.raises(ScenarioGenerationRejected, match="coverage mismatch"):
        PITHistoricalReturnPanel(
            snapshot_id=uuid4(),
            cutoff_at=CUTOFF,
            provenance_ref="fixture:missing",
            instrument_ids=(A, B),
            observations=tuple(rows),
        )


def test_panel_rejects_duplicate_or_out_of_order_sessions():
    row_a = HistoricalReturnObservation(
        session_date=date(2024, 1, 2),
        cash_return=Decimal("0"),
        instrument_returns={A: Decimal("0.01")},
    )
    row_b = HistoricalReturnObservation(
        session_date=date(2024, 1, 1),
        cash_return=Decimal("0"),
        instrument_returns={A: Decimal("0.01")},
    )
    with pytest.raises(ScenarioGenerationRejected, match="strictly increasing"):
        PITHistoricalReturnPanel(
            snapshot_id=uuid4(),
            cutoff_at=CUTOFF,
            provenance_ref="fixture:order",
            instrument_ids=(A,),
            observations=(row_a, row_b),
        )


def test_generator_requires_minimum_history_and_valid_configuration():
    panel = make_panel(n=8)
    generator = MovingBlockBootstrapScenarioGenerator(
        scenario_count=2,
        block_length=3,
        minimum_history_sessions=9,
        seed=0,
    )
    with pytest.raises(ScenarioGenerationRejected, match="history has 8 sessions"):
        generator.generate(panel, horizon_sessions=4)

    with pytest.raises(ValueError, match="minimum_history_sessions"):
        MovingBlockBootstrapScenarioGenerator(
            scenario_count=2,
            block_length=4,
            minimum_history_sessions=3,
        )


def test_panel_requires_timezone_aware_cutoff():
    with pytest.raises(ValueError, match="timezone-aware"):
        PITHistoricalReturnPanel(
            snapshot_id=uuid4(),
            cutoff_at=datetime(2024, 1, 20, 15, 30),
            provenance_ref="fixture:naive-cutoff",
            instrument_ids=(A,),
            observations=(
                HistoricalReturnObservation(
                    session_date=date(2024, 1, 1),
                    cash_return=Decimal("0"),
                    instrument_returns={A: Decimal("0.01")},
                ),
            ),
        )


def test_seed_and_panel_snapshot_are_part_of_scenario_identity():
    panel_a = make_panel(snapshot_id=UUID(int=100))
    panel_b = make_panel(snapshot_id=UUID(int=101))
    generator = MovingBlockBootstrapScenarioGenerator(
        scenario_count=4,
        block_length=2,
        minimum_history_sessions=10,
        seed=12,
    )

    set_a = generator.generate(panel_a, horizon_sessions=4)
    set_b = generator.generate(panel_b, horizon_sessions=4)
    other_seed = MovingBlockBootstrapScenarioGenerator(
        scenario_count=4,
        block_length=2,
        minimum_history_sessions=10,
        seed=13,
    ).generate(panel_a, horizon_sessions=4)

    assert set_a.scenario_set_id != set_b.scenario_set_id
    assert set_a.scenario_set_id != other_seed.scenario_set_id


def test_joint_scenario_set_rejects_inconsistent_instrument_coverage():
    with pytest.raises(ValueError, match="same instrument set"):
        JointScenarioSet(
            scenario_set_id=uuid4(),
            cutoff_at=CUTOFF,
            horizon_sessions=2,
            generator_version="test-v1",
            provenance_ref="fixture:coverage",
            scenarios=(
                JointReturnScenario(
                    scenario_id="one",
                    probability=Decimal("0.5"),
                    cash_return=Decimal("0"),
                    instrument_returns={A: Decimal("0.01")},
                ),
                JointReturnScenario(
                    scenario_id="two",
                    probability=Decimal("0.5"),
                    cash_return=Decimal("0"),
                    instrument_returns={},
                ),
            ),
        )


def test_joint_scenario_set_rejects_path_length_not_equal_to_horizon():
    with pytest.raises(ValueError, match="path length must equal horizon"):
        JointScenarioSet(
            scenario_set_id=uuid4(),
            cutoff_at=CUTOFF,
            horizon_sessions=2,
            generator_version="test-v1",
            provenance_ref="fixture:path-length",
            scenarios=(
                JointReturnScenario(
                    scenario_id="one",
                    probability=Decimal("1"),
                    cash_return=Decimal("0.01"),
                    instrument_returns={A: Decimal("0.02")},
                    path_cash_returns=(Decimal("0.01"),),
                    path_instrument_returns=({A: Decimal("0.02")},),
                ),
            ),
        )


def test_historical_return_observation_requires_a_mapping_not_pair_iterable():
    with pytest.raises(TypeError, match="instrument_returns must be a mapping"):
        HistoricalReturnObservation(
            session_date=date(2024, 1, 1),
            cash_return=Decimal("0"),
            instrument_returns=((A, Decimal("0.01")),),
        )


def test_pit_panel_requires_immutable_typed_sequences_and_nonempty_provenance():
    row = HistoricalReturnObservation(
        session_date=date(2024, 1, 1),
        cash_return=Decimal("0"),
        instrument_returns={A: Decimal("0.01")},
    )
    base = dict(
        snapshot_id=uuid4(),
        cutoff_at=CUTOFF,
        provenance_ref="fixture:typed-panel",
        instrument_ids=(A,),
        observations=(row,),
    )
    with pytest.raises(TypeError, match="instrument_ids must be a tuple"):
        PITHistoricalReturnPanel(**{**base, "instrument_ids": [A]})
    with pytest.raises(TypeError, match="observations must be a tuple"):
        PITHistoricalReturnPanel(**{**base, "observations": [row]})
    with pytest.raises(ValueError, match="provenance_ref is required"):
        PITHistoricalReturnPanel(**{**base, "provenance_ref": None})

def test_same_session_returns_require_explicit_availability_at_or_before_cutoff():
    base = make_panel()
    same_session = dict(
        session_date=CUTOFF.date(),
        cash_return=Decimal("0"),
        instrument_returns={A: Decimal("0.01"), B: Decimal("0.02")},
    )

    with pytest.raises(ScenarioGenerationRejected, match="explicit available_at"):
        PITHistoricalReturnPanel(
            snapshot_id=uuid4(),
            cutoff_at=CUTOFF,
            provenance_ref="fixture:same-session-without-availability",
            instrument_ids=(A, B),
            observations=base.observations + (
                HistoricalReturnObservation(**same_session),
            ),
        )

    after_cutoff = HistoricalReturnObservation(
        **same_session,
        available_at=CUTOFF + timedelta(seconds=1),
    )
    with pytest.raises(ScenarioGenerationRejected, match="not available by PIT cutoff"):
        PITHistoricalReturnPanel(
            snapshot_id=uuid4(),
            cutoff_at=CUTOFF,
            provenance_ref="fixture:same-session-after-cutoff",
            instrument_ids=(A, B),
            observations=base.observations + (after_cutoff,),
        )

    available = HistoricalReturnObservation(
        **same_session,
        available_at=CUTOFF - timedelta(seconds=1),
    )
    accepted = PITHistoricalReturnPanel(
        snapshot_id=uuid4(),
        cutoff_at=CUTOFF,
        provenance_ref="fixture:same-session-available-before-cutoff",
        instrument_ids=(A, B),
        observations=base.observations + (available,),
    )
    assert accepted.observations[-1].available_at == CUTOFF - timedelta(seconds=1)

def test_return_availability_calendar_date_uses_exchange_cutoff_timezone():
    ist = timezone(timedelta(hours=5, minutes=30))
    cutoff = datetime(2024, 1, 20, 15, 30, tzinfo=ist)
    base = make_panel()
    row = HistoricalReturnObservation(
        session_date=date(2024, 1, 20),
        cash_return=Decimal("0"),
        instrument_returns={A: Decimal("0.01"), B: Decimal("0.02")},
        # This is 03:30 on 20 January in IST, despite the prior UTC date.
        available_at=datetime(2024, 1, 19, 22, 0, tzinfo=UTC),
    )
    panel = PITHistoricalReturnPanel(
        snapshot_id=uuid4(),
        cutoff_at=cutoff,
        provenance_ref="fixture:utc-availability-exchange-session-date",
        instrument_ids=(A, B),
        observations=base.observations + (row,),
    )
    assert panel.observations[-1].available_at == row.available_at
