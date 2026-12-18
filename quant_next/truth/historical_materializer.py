"""Build point-in-time adjusted bars and feature snapshots from canonical EOD records.

This module intentionally materializes one decision session at a time. It does
not download market data or infer missing corporate actions. Historical-public
runs require verified publication timestamps; system replay uses actual local
ingestion timestamps.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Optional, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.corporate_actions_v2 import ExtendedCAType
from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar
from quant_next.truth.feature_engineering import (
    InsufficientPITHistory,
    PITAdjustedBar,
    PITFeatureEngineeringConfig,
    PITFeatureEngineeringPipeline,
)
from quant_next.truth.pit_feature_store import PITFeatureSnapshot, PITFeatureStore
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.source_registry import SourceUse


IST = ZoneInfo("Asia/Kolkata")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class HistoricalMaterializationError(ValueError):
    """Raised when historical inputs cannot be safely materialized."""


@dataclass(frozen=True)
class MaterializedPITSession:
    instrument_id: UUID
    as_of_date: date
    decision_cutoff: datetime
    mode: TemporalMode
    raw_bar_count: int
    adjusted_bars: tuple[PITAdjustedBar, ...]
    feature_snapshots: tuple[PITFeatureSnapshot, ...]
    adjustment_basis_id: str
    corporate_action_revisions: tuple[str, ...]
    source_ids: tuple[str, ...]
    source_hashes: tuple[str, ...]
    calendar_grade: str


class CanonicalHistoricalFeatureMaterializer:
    """Turn canonical PIT EOD and CA revisions into one-session PIT features."""

    def __init__(
        self,
        pipeline: CanonicalHistoricalPipeline,
        calendar: ExchangeCalendar,
        *,
        feature_config: Optional[PITFeatureEngineeringConfig] = None,
        feature_store: Optional[PITFeatureStore] = None,
        currency: str = "INR",
        require_complete_sessions: bool = True,
    ) -> None:
        if not callable(getattr(pipeline, "raw_eod_history", None)) or not callable(
            getattr(pipeline, "load_corporate_action_timeline", None)
        ) or not hasattr(pipeline, "store"):
            raise TypeError("pipeline must expose canonical EOD history, CA timeline and PIT store")
        if not isinstance(calendar, ExchangeCalendar):
            raise TypeError("calendar must be an ExchangeCalendar")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("currency must be a three-letter uppercase ISO code")
        if feature_store is not None and not isinstance(feature_store, PITFeatureStore):
            raise TypeError("feature_store must be a PITFeatureStore or None")
        if feature_store is not None and feature_store._store is not pipeline.store:
            raise ValueError("feature_store and canonical pipeline must share one PIT store")
        if not isinstance(require_complete_sessions, bool):
            raise TypeError("require_complete_sessions must be a boolean")
        self.pipeline = pipeline
        self.calendar = calendar
        self.require_complete_sessions = require_complete_sessions
        self.feature_pipeline = PITFeatureEngineeringPipeline(feature_config)
        self.feature_store = feature_store
        self.currency = currency

    @staticmethod
    def _session_close(day: date) -> datetime:
        return datetime.combine(day, time(15, 30), IST)

    @staticmethod
    def _adjustment_basis_id(actions, mode: TemporalMode) -> str:
        """Fingerprint the selected adjustment events, not the decision date.

        Equal action sets imply equal price bases across sessions. Including
        as_of_date here would manufacture a basis change on every day and cause
        the purge-aware dataset builder to reject otherwise consistent labels.
        """
        payload = {
            "mode": mode.value,
            "actions": [
                {
                    "action_id": item.action_id,
                    "revision_number": item.revision_number,
                    "revision_id": item.revision_id,
                    "action_type": item.action_type.value,
                    "ex_date": item.ex_date.isoformat() if item.ex_date else None,
                    "source_id": item.source_id,
                    "source_hash": item.source_hash,
                }
                for item in actions
            ],
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def build_adjusted_bars(
        self,
        instrument_id: UUID,
        start_date: date,
        as_of_date: date,
        decision_cutoff: datetime,
        *,
        permission_cutoff: datetime,
        use: SourceUse = SourceUse.BACKTEST,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
        series: Sequence[str] = ("EQ",),
    ) -> tuple[tuple[PITAdjustedBar, ...], str, tuple[str, ...]]:
        if not isinstance(instrument_id, UUID):
            raise TypeError("instrument_id must be a canonical UUID")
        if type(start_date) is not date or type(as_of_date) is not date or start_date > as_of_date:
            raise ValueError("start_date/as_of_date must be valid ordered dates")
        for name, value in (("decision_cutoff", decision_cutoff), ("permission_cutoff", permission_cutoff)):
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
        if decision_cutoff.astimezone(IST).date() < as_of_date:
            raise ValueError("decision_cutoff must fall on or after the requested as-of session in IST")
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be an explicit TemporalMode")
        if not isinstance(use, SourceUse):
            raise TypeError("use must be a SourceUse")

        raw = self.pipeline.raw_eod_history(
            instrument_id,
            start_date,
            as_of_date,
            decision_cutoff,
            series=series,
            permission_cutoff=permission_cutoff,
            use=use,
            mode=mode,
        )
        if not raw:
            raise HistoricalMaterializationError(
                f"no eligible EOD rows for {instrument_id} through {as_of_date}"
            )
        if self.require_complete_sessions and not self.calendar.has_explicit_sessions:
            raise HistoricalMaterializationError(
                "strict feature materialization requires an explicit session_date calendar; "
                "a weekday/holiday approximation omits special exchange sessions"
            )
        if self.require_complete_sessions and self.calendar.grade is not CalendarGrade.VERIFIED_OFFICIAL:
            raise HistoricalMaterializationError(
                "a VERIFIED_OFFICIAL exchange-session calendar is required for strict feature materialization"
            )
        if any(not row.identity_resolved for row in raw):
            raise HistoricalMaterializationError(
                "unresolved instrument identity is not eligible for feature materialization"
            )
        by_date = {}
        for row in raw:
            if mode is TemporalMode.HISTORICAL_PUBLIC and (
                row.public_available_at is None
                or row.availability_uncertain
                or not _SHA256.fullmatch(row.availability_evidence_hash or "")
            ):
                raise HistoricalMaterializationError(
                    f"public availability is missing or uncertain for {instrument_id} on {row.trade_date}"
                )
            if row.close is None or row.volume is None:
                raise HistoricalMaterializationError(
                    f"missing close or volume for {instrument_id} on {row.trade_date}"
                )
            if row.trade_date in by_date:
                raise HistoricalMaterializationError(
                    f"multiple rows for {instrument_id} on {row.trade_date}; select one explicit series"
                )
            if not _SHA256.fullmatch(row.source_file_hash or ""):
                raise HistoricalMaterializationError(
                    f"invalid EOD source hash for {instrument_id} on {row.trade_date}"
                )
            by_date[row.trade_date] = row

        if self.require_complete_sessions:
            expected_sessions = tuple(self.calendar.trading_days(start_date, as_of_date))
            observed_sessions = tuple(sorted(by_date))
            if observed_sessions != expected_sessions:
                missing = sorted(set(expected_sessions) - set(observed_sessions))
                unexpected = sorted(set(observed_sessions) - set(expected_sessions))
                raise HistoricalMaterializationError(
                    "EOD bars must cover every verified exchange session in the requested "
                    f"window; missing={missing[:5]}, unexpected={unexpected[:5]}"
                )

        timeline = self.pipeline.load_corporate_action_timeline(
            instrument_id,
            permission_cutoff=permission_cutoff,
            use=use,
        )
        known_actions = tuple(timeline.get_historical_adjusting_actions(
            instrument_id.hex, start_date, as_of_date, decision_cutoff, mode=mode,
        ))
        previous_closes: dict[date, Decimal] = {}
        for action in known_actions:
            if action.action_type in (ExtendedCAType.DIVIDEND, ExtendedCAType.RIGHTS):
                prior_session = self.calendar.shift_trading_days(action.ex_date, -1)
                prior = by_date.get(prior_session)
                if prior is None or prior.close is None:
                    raise HistoricalMaterializationError(
                        f"missing prior exchange-session close for {action.action_type.value} "
                        f"{action.action_id} on {prior_session}"
                    )
                previous_closes[action.ex_date] = prior.close

        basis_id = self._adjustment_basis_id(known_actions, mode)
        bars = []
        for day in sorted(by_date):
            row = by_date[day]
            factor = timeline.historical_price_factor(
                instrument_id.hex,
                day,
                as_of_date,
                decision_cutoff,
                previous_close_by_ex_date=previous_closes,
                mode=mode,
            )
            adjusted_close = row.close * factor
            if not adjusted_close.is_finite() or adjusted_close <= 0:
                raise HistoricalMaterializationError(
                    f"non-positive adjusted close for {instrument_id} on {day}"
                )
            bars.append(PITAdjustedBar(
                instrument_id=instrument_id,
                session_date=self._session_close(day),
                adjusted_close=adjusted_close,
                traded_price=row.close,
                volume=row.volume,
                currency=self.currency,
                turnover=row.turnover,
                effective_at=self._session_close(day),
                public_available_at=row.public_available_at,
                system_ingested_at=row.system_ingested_at,
                source_id=row.source_id,
                source_hash=row.source_file_hash,
                adjustment_basis_id=basis_id,
                vendor_available_at=None,
                availability_uncertain=row.availability_uncertain,
            ))
        return (
            tuple(bars),
            basis_id,
            tuple(sorted({action.revision_id for action in known_actions})),
        )

    def materialize_session(
        self,
        instrument_id: UUID,
        start_date: date,
        as_of_date: date,
        decision_cutoff: datetime,
        *,
        permission_cutoff: datetime,
        use: SourceUse = SourceUse.BACKTEST,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
        series: Sequence[str] = ("EQ",),
        persist: bool = True,
    ) -> MaterializedPITSession:
        bars, basis_id, ca_revisions = self.build_adjusted_bars(
            instrument_id, start_date, as_of_date, decision_cutoff,
            permission_cutoff=permission_cutoff, use=use, mode=mode, series=series,
        )
        try:
            snapshots = self.feature_pipeline.compute(
                bars,
                knowledge_cutoff=decision_cutoff,
                effective_cutoff=decision_cutoff,
                mode=mode,
            )
        except InsufficientPITHistory:
            raise
        if persist and self.feature_store is not None:
            self.feature_pipeline.persist(self.feature_store, snapshots)
        return MaterializedPITSession(
            instrument_id=instrument_id,
            as_of_date=as_of_date,
            decision_cutoff=decision_cutoff,
            mode=mode,
            raw_bar_count=len(bars),
            adjusted_bars=bars,
            feature_snapshots=tuple(snapshots),
            adjustment_basis_id=basis_id,
            corporate_action_revisions=ca_revisions,
            source_ids=tuple(sorted({bar.source_id for bar in bars})),
            source_hashes=tuple(sorted({bar.source_hash for bar in bars})),
            calendar_grade=self.calendar.grade.value,
        )
