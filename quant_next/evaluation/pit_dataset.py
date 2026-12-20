"""Build purge-aware training rows from point-in-time features and adjusted bars.

This module creates training examples only. It does not certify data rights,
train a production model, calibrate forecasts, or approve allocation.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from quant_next.evaluation.pit_linear_baseline import PITTrainingExample
from quant_next.truth.feature_engineering import PITAdjustedBar
from quant_next.truth.pit_feature_store import PITFeatureSnapshot
from quant_next.truth.pit_model import TemporalMode


IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class PITDatasetBuildReport:
    training_cutoff: date
    training_knowledge_cutoff: datetime
    session_cutoff_schedule_sha256: str
    horizon_sessions: int
    candidate_feature_snapshots: int
    accepted_examples: int
    rejected_missing_features: int
    rejected_unavailable_features: int
    rejected_unmatured_labels: int
    rejected_missing_label_bars: int
    rejected_adjustment_basis_changes: int
    skipped_overlapping_windows: int
    dataset_sha256: str


class PITTrainingDatasetBuilder:
    """Join historical PIT feature snapshots to fully matured forward returns.

    expected_sessions must be the verified exchange-session calendar for the
    dataset range. It is not safe to infer trading sessions from weekdays.
    Feature snapshots are sampled at a deterministic stride (default: one
    label horizon) to avoid overlapping labels for the same instrument.
    """

    def build(
        self,
        feature_snapshots: Iterable[PITFeatureSnapshot],
        adjusted_bars: Iterable[PITAdjustedBar],
        *,
        expected_sessions: Sequence[date],
        session_cutoffs: Mapping[date, datetime],
        training_cutoff: date,
        training_knowledge_cutoff: datetime,
        horizon_sessions: int,
        required_features: Sequence[str],
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
        sample_stride_sessions: int | None = None,
    ) -> tuple[tuple[PITTrainingExample, ...], PITDatasetBuildReport]:
        if type(training_cutoff) is not date:
            raise TypeError("training_cutoff must be a datetime.date")
        if (
            not isinstance(training_knowledge_cutoff, datetime)
            or training_knowledge_cutoff.tzinfo is None
            or training_knowledge_cutoff.utcoffset() is None
        ):
            raise ValueError("training_knowledge_cutoff must be timezone-aware")
        if training_knowledge_cutoff.astimezone(IST).date() > training_cutoff:
            raise ValueError("training_knowledge_cutoff cannot be after training_cutoff")
        if isinstance(horizon_sessions, bool) or not isinstance(horizon_sessions, int):
            raise TypeError("horizon_sessions must be an integer")
        if horizon_sessions not in (21, 63, 126, 189, 252, 378):
            raise ValueError("horizon_sessions must be a supported DistributionalForecast horizon")
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be an explicit TemporalMode")
        if sample_stride_sessions is None:
            sample_stride_sessions = horizon_sessions
        if (
            isinstance(sample_stride_sessions, bool)
            or not isinstance(sample_stride_sessions, int)
            or sample_stride_sessions < horizon_sessions
        ):
            raise ValueError("sample_stride_sessions must be an integer at least as large as horizon_sessions")
        sessions = tuple(expected_sessions)
        if not sessions or any(type(day) is not date for day in sessions):
            raise ValueError("expected_sessions must be a non-empty sequence of datetime.date values")
        if tuple(sorted(set(sessions))) != sessions:
            raise ValueError("expected_sessions must be unique and strictly increasing")
        if not isinstance(session_cutoffs, Mapping) or set(session_cutoffs) != set(sessions):
            raise ValueError("session_cutoffs must provide exactly one decision cutoff for every expected session")
        previous_cutoff = None
        cutoff_payload = []
        for day in sessions:
            cutoff = session_cutoffs[day]
            if (
                not isinstance(cutoff, datetime)
                or cutoff.tzinfo is None
                or cutoff.utcoffset() is None
            ):
                raise ValueError(f"decision cutoff for {day} must be timezone-aware")
            if cutoff.astimezone(IST).date() != day:
                raise ValueError(f"decision cutoff for {day} must fall on that exchange session in IST")
            if previous_cutoff is not None and cutoff <= previous_cutoff:
                raise ValueError("session decision cutoffs must be strictly increasing")
            previous_cutoff = cutoff
            cutoff_payload.append([day.isoformat(), cutoff.isoformat()])
        session_cutoff_schedule_sha256 = hashlib.sha256(json.dumps(
            cutoff_payload, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")).hexdigest()
        feature_names = tuple(required_features)
        if not feature_names or len(feature_names) != len(set(feature_names)):
            raise ValueError("required_features must be a non-empty unique sequence")
        if any(not isinstance(name, str) or not name.strip() for name in feature_names):
            raise ValueError("required_features must contain non-empty names")

        features = tuple(feature_snapshots)
        bars = tuple(adjusted_bars)
        if any(not isinstance(row, PITFeatureSnapshot) for row in features):
            raise TypeError("feature_snapshots must contain PITFeatureSnapshot values")
        if any(not isinstance(row, PITAdjustedBar) for row in bars):
            raise TypeError("adjusted_bars must contain PITAdjustedBar values")

        session_index = {day: index for index, day in enumerate(sessions)}
        grouped_features: dict[tuple[object, date], list[PITFeatureSnapshot]] = {}
        for row in features:
            day = row.effective_at.astimezone(IST).date()
            grouped_features.setdefault((row.instrument_id, day), []).append(row)

        grouped_bars: dict[object, dict[date, PITAdjustedBar]] = {}
        for row in bars:
            day = row.session_date.astimezone(IST).date()
            if day not in session_index:
                continue
            instrument_bars = grouped_bars.setdefault(row.instrument_id, {})
            if day in instrument_bars:
                raise ValueError(f"duplicate adjusted bar for {row.instrument_id} on {day}")
            instrument_bars[day] = row

        eligible_features: list[tuple[object, date, date, dict[str, PITFeatureSnapshot]]] = []
        counters = {
            "missing_features": 0,
            "unavailable_features": 0,
            "unmatured_labels": 0,
            "missing_label_bars": 0,
            "basis_changes": 0,
            "overlaps": 0,
        }
        decision_keys: set[tuple[object, date]] = set()
        for (instrument_id, effective_day), rows in grouped_features.items():
            if effective_day not in session_index:
                counters["unavailable_features"] += 1
                continue
            by_name: dict[str, PITFeatureSnapshot] = {}
            for row in rows:
                if row.feature_name in by_name:
                    raise ValueError(
                        f"duplicate feature {row.feature_name} for {instrument_id} on {effective_day}"
                    )
                by_name[row.feature_name] = row
            missing = set(feature_names) - set(by_name)
            if missing:
                counters["missing_features"] += 1
                continue
            selected = {name: by_name[name] for name in feature_names}
            first = selected[feature_names[0]]
            if any(
                item.input_snapshot_id != first.input_snapshot_id
                or item.feature_version != first.feature_version
                or item.effective_at != first.effective_at
                for item in selected.values()
            ):
                raise ValueError("features in one training vector must share snapshot, version and effective time")

            if mode is TemporalMode.HISTORICAL_PUBLIC:
                availability_times = [item.public_available_at for item in selected.values()]
                if (
                    any(value is None for value in availability_times)
                    or any(item.availability_uncertain for item in selected.values())
                ):
                    counters["unavailable_features"] += 1
                    continue
                latest_available_at = max(
                    value for value in availability_times if value is not None
                )
            elif mode is TemporalMode.SYSTEM_REPLAY:
                latest_available_at = max(
                    item.system_ingested_at for item in selected.values()
                )
            else:
                raise TypeError("unsupported temporal mode")

            # Assign a feature vector to the first exchange session whose
            # explicit decision cutoff is at or after every required feature's
            # availability time. A timestamp after today's close must roll to
            # a later session; a calendar-date-only mapping would leak it.
            decision_day = next(
                (
                    candidate for candidate in sessions
                    if candidate >= effective_day
                    and session_cutoffs[candidate] >= latest_available_at
                ),
                None,
            )
            if decision_day is None or decision_day >= training_cutoff:
                counters["unavailable_features"] += 1
                continue
            decision_cutoff_at = session_cutoffs[decision_day]
            if (
                first.effective_at > decision_cutoff_at
                or first.effective_at.astimezone(IST).date() > decision_day
                or latest_available_at > decision_cutoff_at
            ):
                counters["unavailable_features"] += 1
                continue
            decision_key = (instrument_id, decision_day)
            if decision_key in decision_keys:
                raise ValueError(
                    f"multiple feature snapshots map to one instrument decision session: "
                    f"{instrument_id} on {decision_day}"
                )
            decision_keys.add(decision_key)
            eligible_features.append((instrument_id, effective_day, decision_day, selected))

        eligible_features.sort(key=lambda item: (item[2], item[0].hex, item[1]))
        examples: list[PITTrainingExample] = []
        last_target_index: dict[object, int] = {}
        last_feature_index: dict[object, int] = {}
        for instrument_id, feature_effective_day, feature_day, selected in eligible_features:
            start_index = session_index[feature_day]
            target_index = start_index + horizon_sessions
            if target_index >= len(sessions):
                counters["unmatured_labels"] += 1
                continue
            target_day = sessions[target_index]
            if target_day >= training_cutoff:
                counters["unmatured_labels"] += 1
                continue
            previous_target = last_target_index.get(instrument_id)
            previous_feature = last_feature_index.get(instrument_id)
            if (
                previous_target is not None and start_index < previous_target
            ) or (
                previous_feature is not None
                and start_index - previous_feature < sample_stride_sessions
            ):
                counters["overlaps"] += 1
                continue

            instrument_bars = grouped_bars.get(instrument_id, {})
            start_bar = instrument_bars.get(feature_day)
            target_bar = instrument_bars.get(target_day)
            if start_bar is None or target_bar is None:
                counters["missing_label_bars"] += 1
                continue
            window = [
                instrument_bars.get(sessions[index])
                for index in range(start_index, target_index + 1)
            ]
            if any(row is None for row in window):
                counters["missing_label_bars"] += 1
                continue
            typed_window = [row for row in window if row is not None]
            basis_ids = {row.adjustment_basis_id for row in typed_window}
            if len(basis_ids) != 1:
                counters["basis_changes"] += 1
                continue
            # The exchange-session timestamp is a separate clock from the
            # fact's effective/public/ingestion clocks. Reject a future or
            # backdated session even if the other timestamps appear eligible.
            if any(
                row.session_date > training_knowledge_cutoff
                or row.effective_at > training_knowledge_cutoff
                for row in typed_window
            ):
                counters["unmatured_labels"] += 1
                continue
            if mode is TemporalMode.HISTORICAL_PUBLIC:
                if any(
                    row.public_available_at is None
                    or row.public_available_at > training_knowledge_cutoff
                    or row.availability_uncertain
                    for row in typed_window
                ):
                    counters["unmatured_labels"] += 1
                    continue
            else:
                if any(
                    row.system_ingested_at > training_knowledge_cutoff
                    for row in typed_window
                ):
                    counters["unmatured_labels"] += 1
                    continue

            feature_values = {
                name: selected[name].value for name in feature_names
            }
            snapshot_payload = {
                "instrument_id": str(instrument_id),
                "feature_effective_day": feature_effective_day.isoformat(),
                "feature_as_of": feature_day.isoformat(),
                "feature_version": selected[feature_names[0]].feature_version,
                "input_snapshot_id": selected[feature_names[0]].input_snapshot_id,
                "features": {name: str(feature_values[name]) for name in feature_names},
            }
            snapshot_hash = hashlib.sha256(json.dumps(
                snapshot_payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")).hexdigest()
            label_payload = [
                {
                    "session_date": row.session_date.isoformat(),
                    "adjusted_close": str(row.adjusted_close),
                    "traded_price": str(row.traded_price),
                    "volume": row.volume,
                    "currency": row.currency,
                    "effective_at": row.effective_at.isoformat(),
                    "public_available_at": (
                        row.public_available_at.isoformat() if row.public_available_at else None
                    ),
                    "system_ingested_at": row.system_ingested_at.isoformat(),
                    "source_id": row.source_id,
                    "source_hash": row.source_hash,
                    "adjustment_basis_id": row.adjustment_basis_id,
                    "availability_uncertain": row.availability_uncertain,
                }
                for row in typed_window
            ]
            label_snapshot_id = hashlib.sha256(json.dumps(
                label_payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")).hexdigest()
            forward_return = target_bar.adjusted_close / start_bar.adjusted_close - Decimal("1")
            if not forward_return.is_finite() or forward_return <= Decimal("-1"):
                raise ValueError("computed simple return is invalid")
            examples.append(PITTrainingExample(
                instrument_id=instrument_id,
                feature_as_of=feature_day,
                target_start=sessions[start_index + 1],
                target_end=target_day,
                target_horizon_sessions=horizon_sessions,
                feature_snapshot_id=snapshot_hash,
                feature_version=selected[feature_names[0]].feature_version,
                features=feature_values,
                target_return=forward_return,
                label_snapshot_id=label_snapshot_id,
            ))
            last_target_index[instrument_id] = target_index
            last_feature_index[instrument_id] = start_index

        dataset_payload = {
            "schema_version": 2,
            "training_cutoff": training_cutoff.isoformat(),
            "training_knowledge_cutoff": training_knowledge_cutoff.isoformat(),
            "session_cutoff_schedule_sha256": session_cutoff_schedule_sha256,
            "mode": mode.value,
            "horizon_sessions": horizon_sessions,
            "examples": [
                {
                    "instrument_id": str(row.instrument_id),
                    "feature_as_of": row.feature_as_of.isoformat(),
                    "target_start": row.target_start.isoformat(),
                    "target_end": row.target_end.isoformat(),
                    "target_horizon_sessions": row.target_horizon_sessions,
                    "feature_snapshot_id": row.feature_snapshot_id,
                    "target_return": str(row.target_return),
                    "label_snapshot_id": row.label_snapshot_id,
                }
                for row in examples
            ],
        }
        dataset_sha = hashlib.sha256(json.dumps(
            dataset_payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")).hexdigest()
        report = PITDatasetBuildReport(
            training_cutoff=training_cutoff,
            training_knowledge_cutoff=training_knowledge_cutoff,
            session_cutoff_schedule_sha256=session_cutoff_schedule_sha256,
            horizon_sessions=horizon_sessions,
            candidate_feature_snapshots=len(eligible_features),
            accepted_examples=len(examples),
            rejected_missing_features=counters["missing_features"],
            rejected_unavailable_features=counters["unavailable_features"],
            rejected_unmatured_labels=counters["unmatured_labels"],
            rejected_missing_label_bars=counters["missing_label_bars"],
            rejected_adjustment_basis_changes=counters["basis_changes"],
            skipped_overlapping_windows=counters["overlaps"],
            dataset_sha256=dataset_sha,
        )
        return tuple(examples), report
