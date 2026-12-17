"""Strict point-in-time earnings surprise / PEAD discovery.

The family reads source CSV bytes from the canonical raw archive. It does not
accept independently supplied parsed rows, which could diverge from the
archived evidence. The signal uses the median of the latest per-analyst EPS
forecasts issued and ingested before the earnings announcement, a split-basis
matched close exactly five exchange sessions before the event, and a price-
scaled surprise:

    price_scaled_surprise = (actual_eps - median_consensus_eps) / price_t_minus_5

This is a price-scaled SUE proxy, not a forecast-error z-score. A true
time-series-standardized SUE requires a sufficiently long, fully point-in-time
history of prior forecast errors; this implementation does not pretend that
history is present when it is not.

Only positive surprises are emitted (long-only discovery semantics). The
module never assigns an expected edge, probability of profit, or allocation.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from statistics import median
from typing import Any, Mapping, Optional, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

from quant_next.discovery.base import (
    DiscoveryFamily,
    DiscoverySignal,
    SignalStrength,
    deterministic_signal_id,
)
from quant_next.research.causal_dedup import CausalSourceType
from quant_next.research.mechanism_spec import (
    DataRequirement,
    FailureCondition,
    MechanismHorizon,
    MechanismSpec,
    MechanismStatus,
)
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.source_registry import SourceRegistry, SourceUse


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UTC = timezone.utc
_IST = ZoneInfo("Asia/Kolkata")
_ZERO = Decimal("0")
_ONE = Decimal("1")


class PITEarningsInputRejected(RuntimeError):
    """Raised when archived earnings inputs cannot satisfy the PIT contract."""


class EarningsEvidenceGrade(str, Enum):
    VERIFIED_ISSUER = "verified_issuer"
    VERIFIED_VENDOR = "verified_vendor"
    VERIFIED_EXCHANGE = "verified_exchange"
    RECONSTRUCTED = "reconstructed"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class PITEarningsSourceFile:
    """Reference to one exact raw-archived CSV and its public release time."""

    source_id: str
    file_sha256: str
    public_available_at: datetime
    grade: EarningsEvidenceGrade

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ValueError("source_id must be non-empty")
        if not isinstance(self.file_sha256, str) or not _SHA256.fullmatch(self.file_sha256):
            raise ValueError("file_sha256 must be a lowercase SHA-256 digest")
        _aware("public_available_at", self.public_available_at)
        try:
            object.__setattr__(self, "grade", EarningsEvidenceGrade(self.grade))
        except (TypeError, ValueError) as exc:
            raise ValueError("source grade is not supported") from exc


@dataclass(frozen=True)
class PITEarningsInputFiles:
    """The four exact archived files required to construct one SUE observation."""

    calendar: PITEarningsSourceFile
    actuals: PITEarningsSourceFile
    estimates: PITEarningsSourceFile
    prices: PITEarningsSourceFile

    def __post_init__(self) -> None:
        for name in ("calendar", "actuals", "estimates", "prices"):
            if not isinstance(getattr(self, name), PITEarningsSourceFile):
                raise TypeError(f"{name} must be a PITEarningsSourceFile")
        source_ids = (
            self.calendar.source_id,
            self.actuals.source_id,
            self.estimates.source_id,
            self.prices.source_id,
        )
        hashes = (
            self.calendar.file_sha256,
            self.actuals.file_sha256,
            self.estimates.file_sha256,
            self.prices.file_sha256,
        )
        # Reusing a physical source file is possible, but ambiguous metadata
        # for the same source/hash is not.
        for index, source_id in enumerate(source_ids):
            for other in range(index + 1, len(source_ids)):
                if source_id == source_ids[other] and hashes[index] != hashes[other]:
                    raise ValueError(
                        "one source_id cannot refer to different file hashes in a single scan bundle"
                    )


@dataclass(frozen=True)
class PITEarningsScanReport:
    decision_at: datetime
    source_hashes: tuple[tuple[str, str], ...]
    actual_rows_seen: int
    eligible_periods: int
    signals_emitted: int
    rejected_events: int
    rejection_counts: tuple[tuple[str, int], ...]
    methodology: str = "price_scaled_consensus_surprise_v1"
    allocation_eligible: bool = False
    profitability_validated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "decision_at": self.decision_at.isoformat(),
            "source_hashes": [
                {"source_id": source, "sha256": digest}
                for source, digest in self.source_hashes
            ],
            "actual_rows_seen": self.actual_rows_seen,
            "eligible_periods": self.eligible_periods,
            "signals_emitted": self.signals_emitted,
            "rejected_events": self.rejected_events,
            "rejection_counts": dict(self.rejection_counts),
            "methodology": self.methodology,
            "allocation_eligible": False,
            "profitability_validated": False,
        }


@dataclass(frozen=True)
class PITEarningsScanResult:
    signals: tuple[DiscoverySignal, ...]
    report: PITEarningsScanReport


@dataclass(frozen=True)
class _Actual:
    instrument_id: UUID
    fiscal_period: str
    revision_id: str
    eps_actual: Decimal
    announcement_at: datetime
    share_basis_id: str


@dataclass(frozen=True)
class _Estimate:
    instrument_id: UUID
    fiscal_period: str
    analyst_id: str
    eps_estimate: Decimal
    issued_at: datetime
    public_available_at: datetime
    share_basis_id: str


@dataclass(frozen=True)
class _Price:
    instrument_id: UUID
    session_date: date
    close_price: Decimal
    public_available_at: datetime
    share_basis_id: str
    split_adjusted: bool


def _aware(name: str, value: datetime) -> None:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _decimal(value: str, label: str) -> Decimal:
    try:
        result = Decimal(value.strip())
    except Exception as exc:
        raise PITEarningsInputRejected(f"{label} is not a valid decimal") from exc
    if not result.is_finite():
        raise PITEarningsInputRejected(f"{label} must be finite")
    return result


def _timestamp(value: str, label: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise PITEarningsInputRejected(f"{label} is not ISO-8601") from exc
    _aware(label, result)
    return result.astimezone(_UTC)


def _required(row: Mapping[str, str], column: str, label: str) -> str:
    value = row.get(column)
    if not isinstance(value, str) or not value.strip():
        raise PITEarningsInputRejected(f"{label} is blank")
    return value.strip()


def _read_csv(raw: bytes, required_columns: set[str], label: str) -> list[dict[str, str]]:
    try:
        handle = io.StringIO(raw.decode("utf-8-sig"), newline="")
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("CSV has no header")
        normalized = {name.strip().lower(): name for name in reader.fieldnames}
        missing = required_columns - set(normalized)
        if missing:
            raise ValueError("missing columns: " + ", ".join(sorted(missing)))
        return [
            {key: (row.get(original) or "").strip() for key, original in normalized.items()}
            for row in reader
        ]
    except (UnicodeDecodeError, csv.Error, ValueError) as exc:
        raise PITEarningsInputRejected(f"{label} CSV is malformed: {exc}") from exc


class PITEarningsSurpriseFamily(DiscoveryFamily):
    """Source-verified, long-only price-scaled earnings surprise discovery."""

    MIN_ANALYSTS = 3
    FORECAST_LOOKBACK_DAYS = 90
    MAX_EVENT_AGE_DAYS = 5
    MIN_POSITIVE_SUE = Decimal("0.005")
    MODERATE_SUE = Decimal("0.020")
    STRONG_SUE = Decimal("0.050")

    def __init__(
        self,
        pit_store: PersistentPITStore,
        source_registry: SourceRegistry,
        *,
        minimum_analysts: int = MIN_ANALYSTS,
        forecast_lookback_days: int = FORECAST_LOOKBACK_DAYS,
        maximum_event_age_days: int = MAX_EVENT_AGE_DAYS,
        minimum_positive_sue: Decimal = MIN_POSITIVE_SUE,
    ) -> None:
        if not isinstance(pit_store, PersistentPITStore):
            raise TypeError("pit_store must be a PersistentPITStore")
        if not isinstance(source_registry, SourceRegistry):
            raise TypeError("source_registry must be a SourceRegistry")
        if getattr(source_registry, "_store", None) is not pit_store:
            raise ValueError("source_registry and pit_store must share the same PIT store")
        for name, value in (
            ("minimum_analysts", minimum_analysts),
            ("forecast_lookback_days", forecast_lookback_days),
            ("maximum_event_age_days", maximum_event_age_days),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if not isinstance(minimum_positive_sue, Decimal) or not minimum_positive_sue.is_finite() or minimum_positive_sue <= 0:
            raise ValueError("minimum_positive_sue must be a positive finite Decimal")
        self.store = pit_store
        self.source_registry = source_registry
        self.minimum_analysts = minimum_analysts
        self.forecast_lookback_days = forecast_lookback_days
        self.maximum_event_age_days = maximum_event_age_days
        self.minimum_positive_sue = minimum_positive_sue

    @property
    def family_name(self) -> str:
        return "earnings_post_announcement_drift_sue"

    def get_required_data_types(self) -> list[str]:
        return [
            "quarterly_eps_actuals",
            "analyst_eps_estimates",
            "adjusted_prices",
            "exchange_calendar",
            "security_master",
        ]

    def get_mechanism_spec(self) -> MechanismSpec:
        return MechanismSpec(
            name="Point-in-Time Earnings Surprise / PEAD",
            family="earnings_post_announcement_drift",
            status=MechanismStatus.PROPOSED,
            hypothesis=(
                "After a positive earnings surprise, prices may continue to drift "
                "in the announcement direction as investors incorporate the "
                "information gradually."
            ),
            counterparty=(
                "Investors reacting slowly to earnings information, offset by "
                "fast arbitrage, crowding and announcement-time price discovery."
            ),
            horizon=MechanismHorizon.MEDIUM_TERM,
            data_requirements=[
                DataRequirement(
                    "quarterly_eps_actuals", "event_driven", 730, True, "eod",
                    "Issuer release or reviewed earnings vendor",
                ),
                DataRequirement(
                    "analyst_eps_estimates", "event_driven", 730, True, "eod",
                    "Licensed point-in-time analyst estimate history",
                ),
                DataRequirement(
                    "adjusted_prices", "daily", 252, True, "eod",
                    "Split-adjusted exchange/vendor observations",
                ),
                DataRequirement(
                    "exchange_calendar", "daily", 730, True, "eod",
                    "Official exchange session calendar",
                ),
            ],
            failure_conditions=[
                FailureCondition(
                    "fc_pead_001",
                    "Consensus estimates were stale, sparse or not known before the release.",
                    "Require at least three analysts; latest analyst estimate must be published and ingested before the announcement.",
                    "fatal",
                    False,
                ),
                FailureCondition(
                    "fc_pead_002",
                    "EPS and price are not expressed on the same corporate-action share basis.",
                    "Require the same split-basis identifier and a split-adjusted pre-event close.",
                    "fatal",
                    False,
                ),
                FailureCondition(
                    "fc_pead_003",
                    "The apparent drift is announcement-day reaction or pre-event leakage.",
                    "Measure post-event returns from the first tradable close and separately report pre-event run-up.",
                    "degradation",
                    True,
                ),
                FailureCondition(
                    "fc_pead_004",
                    "The discovery is not robust after costs, delistings or multiple-testing correction.",
                    "Require the canonical cost-aware replay, complete trial ledger, DSR/PBO/SPA and sealed holdout.",
                    "fatal",
                    False,
                ),
            ],
            entry_logic_description=(
                "Research-only candidate after a source-available positive price-scaled "
                "consensus EPS surprise. Execution timing must be determined separately "
                "from the actual publication timestamp and exchange session."
            ),
            exit_logic_description=(
                "Evaluate pre-registered 21/63-session PEAD horizons, with thesis "
                "invalidation on a subsequent adverse earnings revision or a "
                "pre-registered maximum holding period."
            ),
            sizing_approach=(
                "No sizing is emitted by this family. A separately approved forecast, "
                "liquidity, volatility and portfolio-risk process must determine size."
            ),
            execution_requirements=(
                "Next tradable session only; no same-close fill from an after-close "
                "announcement. Respect participation, spread, circuit and surveillance gates."
            ),
            expected_decay="Unknown until a fully point-in-time post-event study is completed.",
            validation_plan=(
                "Pre-register horizons and minimum SUE before viewing outcomes; use "
                "purged chronological evaluation, identical net costs, a sealed single-use "
                "holdout, DSR/PBO/SPA, and prospective shadow/paper observations."
            ),
            baseline_comparison=(
                "Equal-weight eligible-universe buy-and-hold, sector-matched benchmark, "
                "and a simple price-momentum baseline over identical event dates."
            ),
            metadata={
                "sue_definition": "EPS surprise divided by split-basis matched close five exchange sessions before event",
                "sue_note": "price-scaled SUE proxy; not a time-series forecast-error z-score",
                "analyst_consensus": "median of latest eligible estimate per analyst",
                "forecast_lookback_days": self.forecast_lookback_days,
                "minimum_analysts": self.minimum_analysts,
                "minimum_positive_sue": str(self.minimum_positive_sue),
            },
        )

    def scan(
        self,
        scan_date: date,
        universe: list[UUID],
        market_data: dict[str, Any],
        fundamental_data: dict[str, Any],
        filing_data: dict[str, Any],
    ) -> list[DiscoverySignal]:
        return list(
            self.scan_with_diagnostics(
                scan_date, universe, market_data, fundamental_data, filing_data
            ).signals
        )

    def scan_with_diagnostics(
        self,
        scan_date: date,
        universe: Sequence[UUID],
        market_data: Mapping[str, Any],
        fundamental_data: Mapping[str, Any],
        filing_data: Mapping[str, Any],
    ) -> PITEarningsScanResult:
        """Read exact archived inputs and report fail-closed event rejections."""
        del filing_data  # Earnings event and source truth are in the archived CSVs.
        if type(scan_date) is not date:
            raise TypeError("scan_date must be a datetime.date")
        if not isinstance(market_data, Mapping) or not isinstance(fundamental_data, Mapping):
            raise TypeError("market_data and fundamental_data must be mappings")
        decision_at = market_data.get("decision_at")
        _aware("decision_at", decision_at)
        if decision_at.astimezone(_IST).date() != scan_date:
            raise ValueError("decision_at exchange-local date must equal scan_date")
        decision_at = decision_at.astimezone(_UTC)
        if not isinstance(universe, Sequence) or any(not isinstance(item, UUID) for item in universe):
            raise TypeError("universe must be a sequence of canonical instrument UUIDs")
        if len(set(universe)) != len(universe):
            raise ValueError("universe cannot contain duplicate instrument IDs")
        files = fundamental_data.get("pit_earnings_files")
        if not isinstance(files, PITEarningsInputFiles):
            raise TypeError("fundamental_data['pit_earnings_files'] must be PITEarningsInputFiles")

        rejection_counts: dict[str, int] = {}

        def reject(reason: str) -> None:
            rejection_counts[reason] = rejection_counts.get(reason, 0) + 1

        source_hashes = tuple(sorted((
            (item.source_id, item.file_sha256)
            for item in (files.calendar, files.actuals, files.estimates, files.prices)
        )))
        try:
            calendar_raw = self._load_source_file(
                files.calendar, "exchange_calendar", decision_at,
                allowed_grades={EarningsEvidenceGrade.VERIFIED_EXCHANGE},
            )
            actuals_raw = self._load_source_file(
                files.actuals, "quarterly_eps_actuals", decision_at,
                allowed_grades={
                    EarningsEvidenceGrade.VERIFIED_ISSUER,
                    EarningsEvidenceGrade.VERIFIED_VENDOR,
                },
            )
            estimates_raw = self._load_source_file(
                files.estimates, "analyst_eps_estimates", decision_at,
                allowed_grades={EarningsEvidenceGrade.VERIFIED_VENDOR},
            )
            prices_raw = self._load_source_file(
                files.prices, "adjusted_prices", decision_at,
                allowed_grades={EarningsEvidenceGrade.VERIFIED_EXCHANGE},
            )
            calendar_rows = self._parse_calendar(calendar_raw)
            sessions = tuple(item[0] for item in calendar_rows)
            session_close_times = tuple(item[1] for item in calendar_rows)
            actual_rows = self._parse_actuals(actuals_raw)
            estimate_rows = self._parse_estimates(estimates_raw)
            price_rows = self._parse_prices(prices_raw)
        except (PITEarningsInputRejected, ValueError, TypeError) as exc:
            reject(f"input_unverifiable:{type(exc).__name__}")
            report = PITEarningsScanReport(
                decision_at=decision_at,
                source_hashes=source_hashes,
                actual_rows_seen=0,
                eligible_periods=0,
                signals_emitted=0,
                rejected_events=sum(rejection_counts.values()),
                rejection_counts=tuple(sorted(rejection_counts.items())),
            )
            return PITEarningsScanResult((), report)

        actuals_by_key: dict[tuple[UUID, str], list[_Actual]] = {}
        for row in actual_rows:
            if row.instrument_id not in universe or row.announcement_at > decision_at:
                continue
            actuals_by_key.setdefault((row.instrument_id, row.fiscal_period), []).append(row)

        signals: list[DiscoverySignal] = []
        eligible_periods = 0
        for (instrument_id, fiscal_period), revisions in sorted(
            actuals_by_key.items(),
            key=lambda item: (item[0][0].hex, item[0][1]),
        ):
            revisions.sort(key=lambda item: (item.announcement_at, item.revision_id))
            latest_at = revisions[-1].announcement_at
            latest = [item for item in revisions if item.announcement_at == latest_at]
            if len({item.eps_actual for item in latest}) > 1:
                reject("ambiguous_actual_revision")
                continue
            actual = latest[-1]
            event_age = decision_at - actual.announcement_at
            if event_age < timedelta(0) or event_age > timedelta(days=self.maximum_event_age_days):
                reject("event_outside_freshness_window")
                continue
            if files.actuals.public_available_at > actual.announcement_at:
                reject("actual_source_file_was_not_public_by_announcement")
                continue
            try:
                self._authorize(files.actuals, "quarterly_eps_actuals", actual.announcement_at, decision_at)
                if files.actuals.public_available_at > decision_at:
                    raise PITEarningsInputRejected("actual source file was not publicly available by decision")
                if self._archive_ingested_at(files.actuals) > decision_at:
                    raise PITEarningsInputRejected("actual source file was not system-ingested by decision")
                # Find the first exchange session whose close is strictly
                # after the announcement. An after-close announcement therefore
                # maps to the next tradable session, including Friday/weekend cases.
                announcement_index = next(
                    (
                        index for index, close_at in enumerate(session_close_times)
                        if close_at > actual.announcement_at
                    ),
                    len(session_close_times),
                )
                if announcement_index >= len(sessions):
                    raise PITEarningsInputRejected(
                        "calendar does not contain the first tradable session after the announcement"
                    )
                if announcement_index < 5:
                    raise PITEarningsInputRejected(
                        "calendar lacks the five pre-announcement sessions"
                    )
                announcement_session_date = sessions[announcement_index]
                target_price_date = sessions[announcement_index - 5]

                self._require_event_available(files.calendar, "exchange_calendar", actual.announcement_at, decision_at)
                self._require_event_available(files.estimates, "analyst_eps_estimates", actual.announcement_at, decision_at)
                self._require_event_available(files.prices, "adjusted_prices", actual.announcement_at, decision_at)

                candidates = [
                    item for item in estimate_rows
                    if item.instrument_id == instrument_id
                    and item.fiscal_period == fiscal_period
                    and actual.announcement_at - timedelta(days=self.forecast_lookback_days)
                    <= item.issued_at <= actual.announcement_at
                    and item.public_available_at <= actual.announcement_at
                    and item.share_basis_id == actual.share_basis_id
                ]
                latest_by_analyst: dict[str, list[_Estimate]] = {}
                for item in candidates:
                    latest_by_analyst.setdefault(item.analyst_id, []).append(item)
                selected_estimates: list[_Estimate] = []
                for analyst_id, analyst_rows in latest_by_analyst.items():
                    latest_issue = max(item.issued_at for item in analyst_rows)
                    latest_rows = [item for item in analyst_rows if item.issued_at == latest_issue]
                    if len({item.eps_estimate for item in latest_rows}) > 1:
                        raise PITEarningsInputRejected(
                            f"conflicting latest consensus estimates for analyst {analyst_id}"
                        )
                    selected_estimates.append(latest_rows[-1])
                if len(selected_estimates) < self.minimum_analysts:
                    raise PITEarningsInputRejected("insufficient eligible analyst estimates")

                matching_prices = [
                    item for item in price_rows
                    if item.instrument_id == instrument_id
                    and item.session_date == target_price_date
                    and item.share_basis_id == actual.share_basis_id
                    and item.public_available_at <= actual.announcement_at
                    and item.split_adjusted
                ]
                if not matching_prices:
                    raise PITEarningsInputRejected("missing split-adjusted close exactly five sessions before event")
                close_prices = {item.close_price for item in matching_prices}
                if len(close_prices) != 1:
                    raise PITEarningsInputRejected("ambiguous pre-announcement close")
                price = matching_prices[-1]
                if price.close_price <= 0:
                    raise PITEarningsInputRejected("pre-announcement price must be positive")

                consensus = _median_decimal(item.eps_estimate for item in selected_estimates)
                price_scaled_surprise = (actual.eps_actual - consensus) / price.close_price
                if price_scaled_surprise < self.minimum_positive_sue:
                    reject("below_positive_surprise_threshold")
                    continue

                self._authorize(files.calendar, "exchange_calendar", actual.announcement_at, decision_at)
                self._authorize(files.estimates, "analyst_eps_estimates", actual.announcement_at, decision_at)
                self._authorize(files.prices, "adjusted_prices", actual.announcement_at, decision_at)
                eligible_periods += 1
                strength = (
                    SignalStrength.STRONG
                    if price_scaled_surprise >= self.STRONG_SUE
                    else SignalStrength.MODERATE
                    if price_scaled_surprise >= self.MODERATE_SUE
                    else SignalStrength.WEAK
                )
                signal = DiscoverySignal(
                    signal_id=deterministic_signal_id(
                        self.family_name,
                        instrument_id,
                        announcement_session_date,
                        f"pead:{fiscal_period}:{actual.revision_id}",
                    ),
                    security_id=instrument_id,
                    family_name=self.family_name,
                    signal_date=scan_date,
                    signal_strength=strength,
                    thesis=(
                        f"Positive PIT earnings surprise for {fiscal_period}; "
                        f"price-scaled EPS surprise {price_scaled_surprise:.3%}."
                    ),
                    supporting_evidence=[
                        f"actual EPS={actual.eps_actual}",
                        f"median consensus EPS={consensus}",
                        f"eligible analysts={len(selected_estimates)}",
                        f"close five sessions before announcement={price.close_price}",
                    ],
                    contradicting_evidence=[],
                    bear_case=(
                        "PEAD may be absent, crowded or already priced in; a single "
                        "positive surprise does not establish earnings quality or expected return."
                    ),
                    estimated_edge=None,
                    confidence_score=None,
                    expected_horizon=MechanismHorizon.MEDIUM_TERM,
                    causal_source_type=CausalSourceType.EARNINGS_RELEASE,
                    causal_entity_id=(
                        f"{instrument_id}:{fiscal_period}:{actual.revision_id}"
                    ),
                    causal_event_date=actual.announcement_at,
                    raw_features={
                        "fiscal_period": fiscal_period,
                        "announcement_at": actual.announcement_at.isoformat(),
                        "announcement_session_date": announcement_session_date.isoformat(),
                        "actual_eps": format(actual.eps_actual, "f"),
                        "consensus_median_eps": format(consensus, "f"),
                        "analyst_count": len(selected_estimates),
                        "preannouncement_close": format(price.close_price, "f"),
                        "preannouncement_price_date": price.session_date.isoformat(),
                        "price_scaled_sue": format(price_scaled_surprise, "f"),
                        "share_basis_id": actual.share_basis_id,
                        "actual_source_id": files.actuals.source_id,
                        "actual_source_sha256": files.actuals.file_sha256,
                        "estimate_source_id": files.estimates.source_id,
                        "estimate_source_sha256": files.estimates.file_sha256,
                        "price_source_id": files.prices.source_id,
                        "price_source_sha256": files.prices.file_sha256,
                        "calendar_source_id": files.calendar.source_id,
                        "calendar_source_sha256": files.calendar.file_sha256,
                        "research_only": True,
                    },
                )
                signals.append(signal)
            except (PITEarningsInputRejected, ValueError, KeyError) as exc:
                reject(str(exc) or type(exc).__name__)

        report = PITEarningsScanReport(
            decision_at=decision_at,
            source_hashes=source_hashes,
            actual_rows_seen=len(actual_rows),
            eligible_periods=eligible_periods,
            signals_emitted=len(signals),
            rejected_events=sum(rejection_counts.values()),
            rejection_counts=tuple(sorted(rejection_counts.items())),
        )
        return PITEarningsScanResult(tuple(signals), report)

    def _load_source_file(
        self,
        source: PITEarningsSourceFile,
        data_type: str,
        decision_at: datetime,
        *,
        allowed_grades: set[EarningsEvidenceGrade],
    ) -> bytes:
        if source.grade not in allowed_grades:
            raise PITEarningsInputRejected(
                f"{data_type} source grade {source.grade.value} is not accepted"
            )
        if source.public_available_at > decision_at:
            raise PITEarningsInputRejected(f"{data_type} source file is future-dated")
        row = self.store.con.execute(
            "SELECT source_id, byte_length, ingested_at "
            "FROM fact_source_files WHERE file_hash=? AND source_id=?",
            [source.file_sha256, source.source_id],
        ).fetchone()
        if row is None:
            raise PITEarningsInputRejected(f"{data_type} raw source file is not archived")
        try:
            raw = self.store.read_raw_file(source.file_sha256)
        except (KeyError, OSError, ValueError) as exc:
            raise PITEarningsInputRejected(f"{data_type} raw source file cannot be read") from exc
        if len(raw) != int(row[1]) or hashlib.sha256(raw).hexdigest() != source.file_sha256:
            raise PITEarningsInputRejected(f"{data_type} raw source file failed SHA-256/length verification")
        return raw

    def _archive_ingested_at(self, source: PITEarningsSourceFile) -> datetime:
        row = self.store.con.execute(
            "SELECT ingested_at FROM fact_source_files WHERE file_hash=? AND source_id=?",
            [source.file_sha256, source.source_id],
        ).fetchone()
        if row is None or row[0] is None:
            raise PITEarningsInputRejected("source archive lacks an ingestion timestamp")
        value = row[0]
        if value.tzinfo is None or value.utcoffset() is None:
            value = value.replace(tzinfo=_UTC)
        return value.astimezone(_UTC)

    def _authorize(
        self,
        source: PITEarningsSourceFile,
        data_type: str,
        effective_at: datetime,
        decision_at: datetime,
    ) -> None:
        self.source_registry.require(
            source.source_id,
            data_type,
            SourceUse.BACKTEST,
            knowledge_cutoff=decision_at,
            effective_at=effective_at,
            mode=TemporalMode.SYSTEM_REPLAY,
        )

    def _require_event_available(
        self,
        source: PITEarningsSourceFile,
        data_type: str,
        event_at: datetime,
        decision_at: datetime,
    ) -> None:
        if source.public_available_at > event_at:
            raise PITEarningsInputRejected(f"{data_type} source file was not public by the announcement")
        if self._archive_ingested_at(source) > event_at:
            raise PITEarningsInputRejected(f"{data_type} source file was not ingested by the announcement")
        self._authorize(source, data_type, event_at, decision_at)

    @staticmethod
    def _parse_calendar(raw: bytes) -> tuple[tuple[date, datetime], ...]:
        rows = _read_csv(
            raw,
            {"session_date", "session_close_at"},
            "exchange calendar",
        )
        parsed: list[tuple[date, datetime]] = []
        try:
            for row in rows:
                session_date = date.fromisoformat(
                    _required(row, "session_date", "session_date")
                )
                close_at = _timestamp(
                    _required(row, "session_close_at", "session_close_at"),
                    "session_close_at",
                )
                if close_at.astimezone(_IST).date() != session_date:
                    raise ValueError(
                        "session_close_at must fall on the declared Asia/Kolkata session date"
                    )
                parsed.append((session_date, close_at))
        except ValueError as exc:
            raise PITEarningsInputRejected(
                f"exchange calendar has an invalid session: {exc}"
            ) from exc
        if (
            not parsed
            or tuple(sorted(parsed, key=lambda item: item[0])) != tuple(parsed)
            or len({item[0] for item in parsed}) != len(parsed)
        ):
            raise PITEarningsInputRejected(
                "exchange calendar must contain unique, sorted sessions"
            )
        close_times = tuple(item[1] for item in parsed)
        if tuple(sorted(close_times)) != close_times or len(set(close_times)) != len(close_times):
            raise PITEarningsInputRejected(
                "exchange session close timestamps must be strictly increasing"
            )
        return tuple(parsed)

    @staticmethod
    def _parse_actuals(raw: bytes) -> tuple[_Actual, ...]:
        rows = _read_csv(
            raw,
            {"instrument_id", "fiscal_period", "revision_id", "eps_actual", "announcement_at", "share_basis_id"},
            "earnings actuals",
        )
        results = []
        for row in rows:
            try:
                results.append(_Actual(
                    instrument_id=UUID(_required(row, "instrument_id", "instrument_id")),
                    fiscal_period=_required(row, "fiscal_period", "fiscal_period"),
                    revision_id=_required(row, "revision_id", "revision_id"),
                    eps_actual=_decimal(_required(row, "eps_actual", "eps_actual"), "eps_actual"),
                    announcement_at=_timestamp(_required(row, "announcement_at", "announcement_at"), "announcement_at"),
                    share_basis_id=_required(row, "share_basis_id", "share_basis_id"),
                ))
            except (ValueError, TypeError) as exc:
                raise PITEarningsInputRejected(f"earnings actual row is invalid: {exc}") from exc
        return tuple(results)

    @staticmethod
    def _parse_estimates(raw: bytes) -> tuple[_Estimate, ...]:
        rows = _read_csv(
            raw,
            {"instrument_id", "fiscal_period", "analyst_id", "eps_estimate", "issued_at", "public_available_at", "share_basis_id"},
            "analyst estimates",
        )
        results = []
        for row in rows:
            try:
                issued_at = _timestamp(_required(row, "issued_at", "issued_at"), "issued_at")
                public_available_at = _timestamp(
                    _required(row, "public_available_at", "public_available_at"),
                    "estimate public_available_at",
                )
                if public_available_at < issued_at:
                    raise ValueError("estimate public_available_at cannot precede issued_at")
                results.append(_Estimate(
                    instrument_id=UUID(_required(row, "instrument_id", "instrument_id")),
                    fiscal_period=_required(row, "fiscal_period", "fiscal_period"),
                    analyst_id=_required(row, "analyst_id", "analyst_id"),
                    eps_estimate=_decimal(_required(row, "eps_estimate", "eps_estimate"), "eps_estimate"),
                    issued_at=issued_at,
                    public_available_at=public_available_at,
                    share_basis_id=_required(row, "share_basis_id", "share_basis_id"),
                ))
            except (ValueError, TypeError) as exc:
                raise PITEarningsInputRejected(f"analyst estimate row is invalid: {exc}") from exc
        return tuple(results)

    @staticmethod
    def _parse_prices(raw: bytes) -> tuple[_Price, ...]:
        rows = _read_csv(
            raw,
            {"instrument_id", "session_date", "close_price", "public_available_at", "share_basis_id", "split_adjusted"},
            "adjusted prices",
        )
        results = []
        for row in rows:
            try:
                adjusted_value = _required(row, "split_adjusted", "split_adjusted").lower()
                if adjusted_value not in {"true", "false"}:
                    raise ValueError("split_adjusted must be true or false")
                results.append(_Price(
                    instrument_id=UUID(_required(row, "instrument_id", "instrument_id")),
                    session_date=date.fromisoformat(_required(row, "session_date", "session_date")),
                    close_price=_decimal(_required(row, "close_price", "close_price"), "close_price"),
                    public_available_at=_timestamp(
                        _required(row, "public_available_at", "public_available_at"),
                        "price public_available_at",
                    ),
                    share_basis_id=_required(row, "share_basis_id", "share_basis_id"),
                    split_adjusted=adjusted_value == "true",
                ))
            except (ValueError, TypeError) as exc:
                raise PITEarningsInputRejected(f"adjusted price row is invalid: {exc}") from exc
        return tuple(results)


def _median_decimal(values: Sequence[Decimal]) -> Decimal:
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    if count % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal("2")


__all__ = [
    "EarningsEvidenceGrade",
    "PITEarningsInputFiles",
    "PITEarningsSourceFile",
    "PITEarningsScanReport",
    "PITEarningsScanResult",
    "PITEarningsInputRejected",
    "PITEarningsSurpriseFamily",
]
