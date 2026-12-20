"""Point-in-time feature engineering from source-attributed adjusted bars.

This module computes transparent, deterministic historical features. It does
not download data, infer corporate actions, train a forecast model, or turn
synthetic fixtures into research evidence.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Iterable, Optional
from uuid import UUID

from quant_next.truth.pit_feature_store import PITFeatureSnapshot, PITFeatureStore
from quant_next.truth.pit_model import TemporalMode


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _aware(name: str, value: datetime) -> None:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True)
class PITAdjustedBar:
    instrument_id: UUID
    session_date: datetime
    adjusted_close: Decimal
    traded_price: Decimal
    volume: int
    currency: str
    effective_at: datetime
    public_available_at: Optional[datetime]
    system_ingested_at: datetime
    source_id: str
    source_hash: str
    adjustment_basis_id: str
    vendor_available_at: Optional[datetime] = None
    availability_uncertain: bool = False
    # Source-reported traded value for this exchange session, in the bar currency.
    # None means the source did not provide a usable turnover field.
    turnover: Optional[Decimal] = None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        _aware("session_date", self.session_date)
        _aware("effective_at", self.effective_at)
        _aware("system_ingested_at", self.system_ingested_at)
        if self.public_available_at is not None:
            _aware("public_available_at", self.public_available_at)
        if self.vendor_available_at is not None:
            _aware("vendor_available_at", self.vendor_available_at)
        if (
            not isinstance(self.adjusted_close, Decimal)
            or not self.adjusted_close.is_finite()
            or self.adjusted_close <= 0
        ):
            raise ValueError("adjusted_close must be a positive finite Decimal")
        if (
            not isinstance(self.traded_price, Decimal)
            or not self.traded_price.is_finite()
            or self.traded_price <= 0
        ):
            raise ValueError("traded_price must be a positive finite Decimal")
        if not isinstance(self.currency, str) or not re.fullmatch(r"[A-Z]{3}", self.currency):
            raise ValueError("currency must be a three-letter uppercase ISO currency code")
        if isinstance(self.volume, bool) or not isinstance(self.volume, int) or self.volume < 0:
            raise ValueError("volume must be a non-negative integer")
        for name, value in (
            ("source_id", self.source_id),
            ("adjustment_basis_id", self.adjustment_basis_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if not isinstance(self.source_hash, str) or not _SHA256.fullmatch(self.source_hash):
            raise ValueError("source_hash must be a lowercase SHA-256 hex digest")
        if not isinstance(self.availability_uncertain, bool):
            raise TypeError("availability_uncertain must be a boolean")
        if self.turnover is not None and (
            not isinstance(self.turnover, Decimal)
            or not self.turnover.is_finite()
            or self.turnover < 0
        ):
            raise ValueError("turnover must be None or a non-negative finite Decimal")


@dataclass(frozen=True)
class PITFeatureEngineeringConfig:
    momentum_lookback_sessions: int = 252
    momentum_skip_sessions: int = 21
    momentum_6_2_lookback_sessions: int = 126
    momentum_6_2_skip_sessions: int = 42
    momentum_12_7_lookback_sessions: int = 252
    momentum_12_7_skip_sessions: int = 147
    reversal_lookback_sessions: int = 21
    volatility_lookback_sessions: int = 63
    long_volatility_lookback_sessions: int = 252
    turnover_lookback_sessions: int = 20
    trend_lookback_sessions: int = 50
    feature_version: str = "pit-feature-engineering-v3"

    def __post_init__(self) -> None:
        for name in (
            "momentum_lookback_sessions",
            "momentum_6_2_lookback_sessions",
            "momentum_12_7_lookback_sessions",
            "reversal_lookback_sessions",
            "volatility_lookback_sessions",
            "long_volatility_lookback_sessions",
            "turnover_lookback_sessions",
            "trend_lookback_sessions",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 2:
                raise ValueError(f"{name} must be an integer of at least 2")
        for name, skip, lookback in (
            ("momentum_skip_sessions", self.momentum_skip_sessions, self.momentum_lookback_sessions),
            ("momentum_6_2_skip_sessions", self.momentum_6_2_skip_sessions, self.momentum_6_2_lookback_sessions),
            ("momentum_12_7_skip_sessions", self.momentum_12_7_skip_sessions, self.momentum_12_7_lookback_sessions),
        ):
            if isinstance(skip, bool) or not isinstance(skip, int) or not 1 <= skip < lookback:
                raise ValueError(f"{name} must be positive and less than its momentum lookback")
        if not isinstance(self.feature_version, str) or not self.feature_version.strip():
            raise ValueError("feature_version must be non-empty")

    @property
    def required_bars(self) -> int:
        return max(
            self.momentum_lookback_sessions + 1,
            self.momentum_6_2_lookback_sessions + 1,
            self.momentum_12_7_lookback_sessions + 1,
            self.reversal_lookback_sessions + 1,
            self.volatility_lookback_sessions + 1,
            self.long_volatility_lookback_sessions + 1,
            self.turnover_lookback_sessions,
            self.trend_lookback_sessions,
        )


class InsufficientPITHistory(ValueError):
    """Raised when a security lacks sufficient eligible historical bars."""


class PITFeatureEngineeringPipeline:
    """Compute a minimal, audited feature vector from point-in-time adjusted bars."""

    def __init__(self, config: PITFeatureEngineeringConfig | None = None) -> None:
        self.config = config or PITFeatureEngineeringConfig()

    @staticmethod
    def _eligible(bar: PITAdjustedBar, cutoff: datetime, mode: TemporalMode) -> bool:
        if mode is TemporalMode.HISTORICAL_PUBLIC:
            return bar.public_available_at is not None and bar.public_available_at <= cutoff
        if mode is TemporalMode.SYSTEM_REPLAY:
            return bar.system_ingested_at <= cutoff
        raise TypeError("mode must explicitly be a TemporalMode")

    @staticmethod
    def _input_snapshot_id(
        bars: list[PITAdjustedBar],
        mode: TemporalMode,
    ) -> str:
        payload = [
            {
                "instrument_id": str(bar.instrument_id),
                "session_date": bar.session_date.isoformat(),
                "effective_at": bar.effective_at.isoformat(),
                "adjusted_close": str(bar.adjusted_close),
                "traded_price": str(bar.traded_price),
                "volume": bar.volume,
                "turnover": str(bar.turnover) if bar.turnover is not None else None,
                "currency": bar.currency,
                # Hash only the availability clock that made the row eligible.
                # Later internal ingestion metadata must not rewrite a historical-
                # public feature snapshot's identity.
                "availability_clock": (
                    bar.public_available_at.isoformat()
                    if mode is TemporalMode.HISTORICAL_PUBLIC and bar.public_available_at
                    else bar.system_ingested_at.isoformat()
                ),
                "source_id": bar.source_id,
                "source_hash": bar.source_hash,
                "adjustment_basis_id": bar.adjustment_basis_id,
                "availability_uncertain": bar.availability_uncertain,
            }
            for bar in bars
        ]
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def compute(
        self,
        bars: Iterable[PITAdjustedBar],
        *,
        knowledge_cutoff: datetime,
        effective_cutoff: datetime,
        mode: TemporalMode,
    ) -> tuple[PITFeatureSnapshot, ...]:
        _aware("knowledge_cutoff", knowledge_cutoff)
        _aware("effective_cutoff", effective_cutoff)
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must explicitly be a TemporalMode")
        rows = tuple(bars)
        if not rows:
            raise ValueError("at least one adjusted PIT bar is required")
        if any(not isinstance(row, PITAdjustedBar) for row in rows):
            raise TypeError("bars must contain PITAdjustedBar values")

        all_keys: set[tuple[UUID, datetime]] = set()
        for row in rows:
            key = (row.instrument_id, row.session_date)
            if key in all_keys:
                raise ValueError(f"duplicate PIT bar for {row.instrument_id} at {row.session_date}")
            all_keys.add(key)

        grouped: dict[UUID, list[PITAdjustedBar]] = {}
        for row in rows:
            # A stale/incorrect effective_at must never make a future exchange
            # session eligible. Enforce both the session clock and fact clock.
            if (
                row.session_date <= effective_cutoff
                and row.effective_at <= effective_cutoff
                and self._eligible(row, knowledge_cutoff, mode)
            ):
                grouped.setdefault(row.instrument_id, []).append(row)

        output: list[PITFeatureSnapshot] = []
        insufficient: list[str] = []
        for instrument_id, security_bars in sorted(grouped.items(), key=lambda item: item[0].hex):
            ordered = sorted(security_bars, key=lambda row: row.session_date)
            if len({row.adjustment_basis_id for row in ordered}) != 1:
                raise ValueError(
                    f"adjustment basis changes within feature window for instrument {instrument_id}"
                )
            required = ordered[-self.config.required_bars:]
            if len(required) < self.config.required_bars:
                insufficient.append(str(instrument_id))
                continue
            closes = [bar.adjusted_close for bar in required]
            with localcontext() as context:
                context.prec = 34
                momentum = (
                    closes[-self.config.momentum_skip_sessions - 1]
                    / closes[-self.config.momentum_lookback_sessions - 1]
                    - Decimal("1")
                )
                momentum_6_2 = (
                    closes[-self.config.momentum_6_2_skip_sessions - 1]
                    / closes[-self.config.momentum_6_2_lookback_sessions - 1]
                    - Decimal("1")
                )
                momentum_12_7 = (
                    closes[-self.config.momentum_12_7_skip_sessions - 1]
                    / closes[-self.config.momentum_12_7_lookback_sessions - 1]
                    - Decimal("1")
                )
                reversal = (
                    closes[-self.config.reversal_lookback_sessions - 1]
                    / closes[-1]
                    - Decimal("1")
                )
                last_prices = closes[-self.config.volatility_lookback_sessions - 1:]
                log_returns = [
                    math.log(float(right / left))
                    for left, right in zip(last_prices, last_prices[1:])
                ]
                if len(log_returns) < 2:
                    raise InsufficientPITHistory(
                        f"volatility requires at least two returns for {instrument_id}"
                    )
                average = sum(log_returns) / len(log_returns)
                sample_variance = sum((value - average) ** 2 for value in log_returns) / (
                    len(log_returns) - 1
                )
                realized_vol = Decimal(str(math.sqrt(sample_variance * 252.0)))
                long_prices = closes[-self.config.long_volatility_lookback_sessions - 1:]
                long_log_returns = [
                    math.log(float(right / left))
                    for left, right in zip(long_prices, long_prices[1:])
                ]
                long_average = sum(long_log_returns) / len(long_log_returns)
                long_variance = sum((value - long_average) ** 2 for value in long_log_returns) / (len(long_log_returns) - 1)
                long_realized_vol = Decimal(str(math.sqrt(long_variance * 252.0)))
                turnover_bars = required[-self.config.turnover_lookback_sessions:]
                currencies = {bar.currency for bar in turnover_bars}
                if len(currencies) != 1:
                    raise ValueError("turnover feature requires a single consistent currency")
                if any(bar.turnover is None for bar in turnover_bars):
                    raise ValueError(
                        "source-reported turnover is required for the average_daily_turnover_20 feature"
                    )
                average_turnover = sum(
                    (bar.turnover for bar in turnover_bars),
                    Decimal("0"),
                ) / Decimal(len(turnover_bars))
                trend_bars = required[-self.config.trend_lookback_sessions:]
                sma = sum((bar.adjusted_close for bar in trend_bars), Decimal("0")) / Decimal(
                    len(trend_bars)
                )
                price_vs_sma = closes[-1] / sma - Decimal("1")

            input_id = self._input_snapshot_id(required, mode)
            latest = required[-1]
            public_times = [bar.public_available_at for bar in required]
            vendor_times = [bar.vendor_available_at for bar in required]
            public_at = (
                max(item for item in public_times if item is not None)
                if all(item is not None for item in public_times) else None
            )
            vendor_at = (
                max(item for item in vendor_times if item is not None)
                if all(item is not None for item in vendor_times) else None
            )
            ingested_at = max(bar.system_ingested_at for bar in required)
            source_ids = sorted({bar.source_id for bar in required})
            source_id = f"pit-feature-pipeline:{self.config.feature_version}:" + ",".join(source_ids)
            uncertain = any(bar.availability_uncertain for bar in required)

            values = (
                ("momentum_12_1", momentum, "decimal_return"),
                ("momentum_6_2", momentum_6_2, "decimal_return"),
                ("momentum_12_7", momentum_12_7, "decimal_return"),
                ("short_term_reversal_1m", reversal, "decimal_return"),
                ("realized_volatility_63", realized_vol, "annualized_decimal_volatility"),
                ("realized_volatility_252", long_realized_vol, "annualized_decimal_volatility"),
                ("average_daily_turnover_20", average_turnover, f"{turnover_bars[-1].currency}_per_session"),
                ("price_vs_sma_50", price_vs_sma, "decimal_return"),
            )
            for name, value, unit in values:
                output.append(PITFeatureSnapshot(
                    instrument_id=instrument_id,
                    feature_name=name,
                    value=value,
                    unit=unit,
                    feature_version=self.config.feature_version,
                    input_snapshot_id=input_id,
                    effective_at=latest.effective_at,
                    public_available_at=public_at,
                    system_ingested_at=ingested_at,
                    source_id=source_id,
                    vendor_available_at=vendor_at,
                    availability_uncertain=uncertain,
                ))

        if insufficient:
            raise InsufficientPITHistory(
                "insufficient eligible adjusted bars for instruments: "
                + ", ".join(sorted(insufficient))
            )
        if not output:
            raise ValueError("no instrument has eligible point-in-time feature history")
        return tuple(output)

    def persist(
        self,
        feature_store: PITFeatureStore,
        snapshots: Iterable[PITFeatureSnapshot],
    ) -> tuple[str, ...]:
        if not isinstance(feature_store, PITFeatureStore):
            raise TypeError("feature_store must be a PITFeatureStore")
        rows = tuple(snapshots)
        if not rows:
            raise ValueError("at least one feature snapshot is required")
        return tuple(feature_store.append(row) for row in rows)
