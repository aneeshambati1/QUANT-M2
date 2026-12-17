"""Point-in-time joint return scenario generation (research-only).

This module implements a seeded moving-block bootstrap over aligned
cross-sectional return observations. A sampled row is kept intact across all
instruments and cash, preserving the observed cross-sectional co-movement;
contiguous blocks preserve short sequences of serial dependence.

It is a transparent research baseline, not a calibrated production risk model.
It does not invent missing returns, infer an absent cash series, or submit
orders. Regime conditioning, tail-model comparison and prospective calibration
remain separate validation tasks.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping, Optional, Tuple
from uuid import UUID, uuid5

from quant_next.portfolio.scenario_optimizer import (
    JointReturnScenario,
    JointScenarioSet,
    _compound_returns,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_SCENARIO_NAMESPACE = UUID("c7a4a9d2-4b4b-5a24-9b11-a6e77c319f10")


class ScenarioGenerationRejected(ValueError):
    """Raised when PIT history is incomplete or unsuitable for bootstrapping."""


@dataclass(frozen=True)
class HistoricalReturnObservation:
    """One exchange-session row with aligned simple returns for all assets."""

    session_date: date
    cash_return: Decimal
    instrument_returns: Mapping[UUID, Decimal]
    available_at: Optional[datetime] = None

    def __post_init__(self) -> None:
        if type(self.session_date) is not date:
            raise TypeError("session_date must be datetime.date")
        if not isinstance(self.instrument_returns, Mapping):
            raise TypeError("instrument_returns must be a mapping keyed by UUID")
        if self.available_at is not None:
            if (
                not isinstance(self.available_at, datetime)
                or self.available_at.tzinfo is None
                or self.available_at.utcoffset() is None
            ):
                raise ValueError("available_at must be a timezone-aware datetime or None")
        if (
            not isinstance(self.cash_return, Decimal)
            or not self.cash_return.is_finite()
            or self.cash_return <= Decimal("-1")
        ):
            raise ValueError("cash_return must be a finite Decimal greater than -100%")
        returns = dict(self.instrument_returns)
        for instrument_id, value in returns.items():
            if not isinstance(instrument_id, UUID):
                raise TypeError("instrument return keys must be UUIDs")
            if (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or value <= Decimal("-1")
            ):
                raise ValueError(
                    "instrument returns must be finite Decimals greater than -100%"
                )
        object.__setattr__(self, "instrument_returns", MappingProxyType(returns))


@dataclass(frozen=True)
class PITHistoricalReturnPanel:
    """Aligned return history whose observations were eligible by cutoff.

    cutoff_at must use the exchange/session timezone represented by
    session_date. Each row must contain exactly the declared instrument set
    and a cash return. This avoids treating absent data as zero return.
    """

    snapshot_id: UUID
    cutoff_at: datetime
    provenance_ref: str
    instrument_ids: Tuple[UUID, ...]
    observations: Tuple[HistoricalReturnObservation, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_id, UUID):
            raise TypeError("snapshot_id must be a UUID")
        if (
            not isinstance(self.cutoff_at, datetime)
            or self.cutoff_at.tzinfo is None
            or self.cutoff_at.utcoffset() is None
        ):
            raise ValueError("cutoff_at must be a timezone-aware datetime")
        if not isinstance(self.provenance_ref, str) or not self.provenance_ref.strip():
            raise ValueError("provenance_ref is required")
        if not isinstance(self.instrument_ids, tuple):
            raise TypeError("instrument_ids must be a tuple of UUID values")
        if not isinstance(self.observations, tuple):
            raise TypeError("observations must be a tuple of historical return rows")
        instrument_ids = tuple(self.instrument_ids)
        if not instrument_ids:
            raise ValueError("at least one instrument is required")
        if any(not isinstance(item, UUID) for item in instrument_ids):
            raise TypeError("instrument_ids must contain UUID values")
        if len(set(instrument_ids)) != len(instrument_ids):
            raise ValueError("duplicate instrument IDs are not allowed")
        instrument_ids = tuple(sorted(instrument_ids, key=lambda item: item.hex))
        object.__setattr__(self, "instrument_ids", instrument_ids)

        observations = tuple(self.observations)
        if not observations:
            raise ValueError("historical return observations are required")
        previous_date = None
        expected = set(instrument_ids)
        for row in observations:
            if not isinstance(row, HistoricalReturnObservation):
                raise TypeError("observations must be HistoricalReturnObservation rows")
            if row.session_date > self.cutoff_at.date():
                raise ScenarioGenerationRejected(
                    f"future return observation {row.session_date} exceeds PIT cutoff"
                )
            if row.available_at is not None:
                if row.available_at.astimezone(self.cutoff_at.tzinfo).date() < row.session_date:
                    raise ScenarioGenerationRejected(
                        f"return observation {row.session_date} availability precedes its exchange session"
                    )
                if row.available_at > self.cutoff_at:
                    raise ScenarioGenerationRejected(
                        f"return observation {row.session_date} was not available by PIT cutoff"
                    )
            if (
                row.session_date == self.cutoff_at.date()
                and row.available_at is None
            ):
                raise ScenarioGenerationRejected(
                    "same-session return observations require an explicit available_at timestamp"
                )
            if previous_date is not None and row.session_date <= previous_date:
                raise ScenarioGenerationRejected(
                    "historical return sessions must be strictly increasing and unique"
                )
            if set(row.instrument_returns) != expected:
                missing = expected - set(row.instrument_returns)
                extra = set(row.instrument_returns) - expected
                raise ScenarioGenerationRejected(
                    f"instrument return coverage mismatch; missing={sorted(x.hex for x in missing)}, "
                    f"extra={sorted(x.hex for x in extra)}"
                )
            previous_date = row.session_date
        object.__setattr__(self, "observations", observations)

    def content_fingerprint(self) -> str:
        """Return a deterministic digest of the exact PIT return panel."""
        payload = {
            "snapshot_id": str(self.snapshot_id),
            "cutoff_at": self.cutoff_at.isoformat(),
            "provenance_ref": self.provenance_ref,
            "instrument_ids": [str(item) for item in self.instrument_ids],
            "observations": [
                {
                    "session_date": row.session_date.isoformat(),
                    "available_at": row.available_at.isoformat() if row.available_at else None,
                    "cash_return": format(row.cash_return, "f"),
                    "instrument_returns": [
                        [str(instrument_id), format(row.instrument_returns[instrument_id], "f")]
                        for instrument_id in self.instrument_ids
                    ],
                }
                for row in self.observations
            ],
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class MovingBlockBootstrapScenarioGenerator:
    """Generate reproducible aligned joint scenarios from a PIT return panel.

    The block bootstrap samples contiguous session blocks with replacement.
    All instruments and cash use the same sampled row sequence in each
    scenario, preserving their contemporaneous cross-sectional dependence.
    The terminal simple return is computed by compounding the sampled daily
    returns; the daily path is retained on each JointReturnScenario.
    """

    VERSION = "moving-block-bootstrap-v1"

    def __init__(
        self,
        *,
        scenario_count: int = 256,
        block_length: int = 5,
        minimum_history_sessions: int = 252,
        seed: int = 0,
    ) -> None:
        for name, value in (
            ("scenario_count", scenario_count),
            ("block_length", block_length),
            ("minimum_history_sessions", minimum_history_sessions),
            ("seed", seed),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
        if scenario_count < 1:
            raise ValueError("scenario_count must be positive")
        if block_length < 1:
            raise ValueError("block_length must be positive")
        if minimum_history_sessions < block_length:
            raise ValueError("minimum_history_sessions must be at least block_length")
        if seed < 0:
            raise ValueError("seed must be non-negative")
        self.scenario_count = scenario_count
        self.block_length = block_length
        self.minimum_history_sessions = minimum_history_sessions
        self.seed = seed

    def generate(
        self,
        panel: PITHistoricalReturnPanel,
        *,
        horizon_sessions: int,
    ) -> JointScenarioSet:
        if not isinstance(panel, PITHistoricalReturnPanel):
            raise TypeError("panel must be a PITHistoricalReturnPanel")
        if isinstance(horizon_sessions, bool) or not isinstance(horizon_sessions, int):
            raise TypeError("horizon_sessions must be an integer")
        if horizon_sessions < 1:
            raise ValueError("horizon_sessions must be positive")

        rows = panel.observations
        if len(rows) < self.minimum_history_sessions:
            raise ScenarioGenerationRejected(
                f"history has {len(rows)} sessions; "
                f"{self.minimum_history_sessions} required"
            )
        if self.block_length > len(rows):
            raise ScenarioGenerationRejected(
                "block_length exceeds available historical observations"
            )

        fingerprint = panel.content_fingerprint()
        scenario_identity = {
            "version": self.VERSION,
            "panel_fingerprint": fingerprint,
            "horizon_sessions": horizon_sessions,
            "scenario_count": self.scenario_count,
            "block_length": self.block_length,
            "minimum_history_sessions": self.minimum_history_sessions,
            "seed": self.seed,
        }
        identity_text = json.dumps(
            scenario_identity, sort_keys=True, separators=(",", ":")
        )
        scenario_set_id = uuid5(
            _SCENARIO_NAMESPACE,
            hashlib.sha256(identity_text.encode("utf-8")).hexdigest(),
        )

        rng = random.Random(self.seed)
        max_start = len(rows) - self.block_length
        base_probability = _ONE / Decimal(self.scenario_count)
        scenarios = []

        for scenario_index in range(self.scenario_count):
            sampled_rows = []
            while len(sampled_rows) < horizon_sessions:
                start = rng.randrange(max_start + 1)
                block = rows[start : start + self.block_length]
                remaining = horizon_sessions - len(sampled_rows)
                sampled_rows.extend(block[:remaining])

            cash_path = tuple(row.cash_return for row in sampled_rows)
            instrument_path = tuple(
                {
                    instrument_id: row.instrument_returns[instrument_id]
                    for instrument_id in panel.instrument_ids
                }
                for row in sampled_rows
            )
            terminal_cash = _compound_returns(cash_path)
            terminal_instruments = {
                instrument_id: _compound_returns(
                    tuple(row[instrument_id] for row in instrument_path)
                )
                for instrument_id in panel.instrument_ids
            }
            probability = (
                base_probability
                if scenario_index < self.scenario_count - 1
                else _ONE - base_probability * Decimal(self.scenario_count - 1)
            )
            scenarios.append(
                JointReturnScenario(
                    scenario_id=f"{self.VERSION}:{self.seed}:{scenario_index:06d}",
                    probability=probability,
                    cash_return=terminal_cash,
                    instrument_returns=terminal_instruments,
                    path_cash_returns=cash_path,
                    path_instrument_returns=instrument_path,
                )
            )

        return JointScenarioSet(
            scenario_set_id=scenario_set_id,
            cutoff_at=panel.cutoff_at,
            horizon_sessions=horizon_sessions,
            generator_version=self.VERSION,
            provenance_ref=(
                f"{panel.provenance_ref}#snapshot={panel.snapshot_id}"
                f"#sha256={fingerprint}"
            ),
            scenarios=tuple(scenarios),
        )


__all__ = [
    "HistoricalReturnObservation",
    "PITHistoricalReturnPanel",
    "MovingBlockBootstrapScenarioGenerator",
    "ScenarioGenerationRejected",
]
