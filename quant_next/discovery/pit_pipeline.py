"""Point-in-time bridge from canonical adjusted bars to discovery families.

The existing discovery families consume dated adjusted closes. This adapter
supplies only bars that were knowable at an explicit decision cutoff, validates
the exchange-session sequence, and records reproducible input/output digests.
It does not acquire data, establish source rights, or validate strategy edge.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Mapping, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

from quant_next.discovery.base import DiscoveryFamily, DiscoverySignal
from quant_next.market_state.aggregate import AggregateMarketState, compute_aggregate_state
from quant_next.research.pit_factor_model import PITSectorClassification
from quant_next.truth.feature_engineering import PITAdjustedBar
from quant_next.truth.pit_model import TemporalMode


IST = ZoneInfo("Asia/Kolkata")


class PITDiscoveryScanRejected(ValueError):
    """Raised when a PIT discovery scan cannot be built without ambiguity."""


@dataclass(frozen=True)
class PITDiscoveryScanReport:
    as_of: date
    knowledge_cutoff: datetime
    temporal_mode: str
    universe_size: int
    supplied_bar_count: int
    eligible_bar_count: int
    eligible_instrument_count: int
    excluded_outside_universe: int
    excluded_future_session: int
    excluded_after_cutoff: int
    excluded_unavailable: int
    excluded_uncertain: int
    excluded_incomplete_history: int
    family_signal_counts: tuple[tuple[str, int], ...]
    input_sha256: str
    signals_sha256: str


@dataclass(frozen=True)
class PITDiscoveryScanResult:
    signals: tuple[DiscoverySignal, ...]
    report: PITDiscoveryScanReport
    aggregate_market_state: AggregateMarketState

    @property
    def source_ref(self) -> str:
        """Stable identifier for the exact PIT discovery input snapshot."""
        return f"pit-discovery-scan://sha256/{self.report.input_sha256}"

    def canonical_session_inputs(self) -> dict[str, object]:
        """Return keyword inputs for CanonicalBacktestSession provenance fields."""
        return {
            "aggregate_market_state": self.aggregate_market_state,
            "aggregate_market_state_knowledge_cutoff": (
                self.report.knowledge_cutoff.astimezone(IST)
            ),
            "aggregate_market_state_source_ref": self.source_ref,
            "aggregate_market_state_source_sha256": self.report.input_sha256,
            "discovery_signals": self.signals,
            "discovery_source_ref": self.source_ref,
            "discovery_source_sha256": self.report.input_sha256,
        }

    def strategy_routing_payload(self) -> dict[str, object]:
        """Return the JSON-compatible strategy_routing object for quant-m2-backtest."""
        state = self.aggregate_market_state
        return {
            "schema_version": 1,
            "aggregate_market_state": {
                "as_of": state.as_of.isoformat(),
                "regime": state.regime.value,
                "advance_decline_ratio": state.advance_decline_ratio,
                "pct_above_50dma": state.pct_above_50dma,
                "pct_above_200dma": state.pct_above_200dma,
                "median_realized_vol_20d": state.median_realized_vol_20d,
                "vol_regime_percentile": state.vol_regime_percentile,
                "cross_sectional_return_std_20d": state.cross_sectional_return_std_20d,
                "universe_median_return_60d": state.universe_median_return_60d,
                "n_securities": state.n_securities,
                "data_quality_flag": state.data_quality_flag,
            },
            "discovery_signals": [_signal_payload(item) for item in self.signals],
            "knowledge_cutoff": self.report.knowledge_cutoff.astimezone(IST).isoformat(),
            "source_ref": self.source_ref,
            "source_sha256": self.report.input_sha256,
            "discovery_source_ref": self.source_ref,
            "discovery_source_sha256": self.report.input_sha256,
        }


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _signal_payload(signal: DiscoverySignal) -> dict[str, object]:
    return {
        "signal_id": str(signal.signal_id),
        "security_id": str(signal.security_id),
        "family_name": signal.family_name,
        "signal_date": signal.signal_date.isoformat(),
        "signal_strength": signal.signal_strength.value,
        "thesis": signal.thesis,
        "supporting_evidence": list(signal.supporting_evidence),
        "contradicting_evidence": list(signal.contradicting_evidence),
        "bear_case": signal.bear_case,
        "estimated_edge": (
            str(signal.estimated_edge) if signal.estimated_edge is not None else None
        ),
        "confidence_score": signal.confidence_score,
        "expected_horizon": signal.expected_horizon.value,
        "executability_notes": signal.executability_notes,
        "circuit_risk": signal.circuit_risk,
        "liquidity_assessment": signal.liquidity_assessment,
        "causal_source_type": (
            signal.causal_source_type.value
            if signal.causal_source_type is not None else None
        ),
        "causal_entity_id": signal.causal_entity_id,
        "causal_event_date": (
            signal.causal_event_date.isoformat()
            if signal.causal_event_date is not None else None
        ),
        "raw_features": signal.raw_features,
    }


class PITDiscoveryPipeline:
    """Run price-based discovery families over an explicit PIT bar snapshot.

    The caller must supply a point-in-time universe, a verified exchange
    session calendar, and source-attributed PITAdjustedBar values. A security
    with any missing session between its first supplied eligible bar and the
    decision session is excluded rather than having observation-count
    lookbacks silently stretched across calendar gaps.
    """

    def __init__(self, families: Sequence[DiscoveryFamily]) -> None:
        family_rows = tuple(families)
        if not family_rows:
            raise ValueError("at least one discovery family is required")
        if any(not isinstance(item, DiscoveryFamily) for item in family_rows):
            raise TypeError("families must contain DiscoveryFamily implementations")
        names = tuple(item.family_name for item in family_rows)
        if any(not isinstance(name, str) or not name.strip() for name in names):
            raise ValueError("every discovery family must have a non-empty family_name")
        if len(names) != len(set(names)):
            raise ValueError("discovery family names must be unique")
        self._families = family_rows

    def scan(
        self,
        bars: Iterable[PITAdjustedBar],
        *,
        universe_ids: Sequence[UUID],
        symbol_by_security: Mapping[UUID, str],
        expected_sessions: Sequence[date],
        as_of: date,
        knowledge_cutoff: datetime,
        mode: TemporalMode,
        sector_classifications: Mapping[UUID, PITSectorClassification] | None = None,
        universe_evidence: Mapping[UUID, Mapping[str, object]] | None = None,
        calendar_provenance: Mapping[str, str] | None = None,
    ) -> PITDiscoveryScanResult:
        if type(as_of) is not date:
            raise TypeError("as_of must be datetime.date")
        if (
            not isinstance(knowledge_cutoff, datetime)
            or knowledge_cutoff.tzinfo is None
            or knowledge_cutoff.utcoffset() is None
        ):
            raise ValueError("knowledge_cutoff must be timezone-aware")
        if knowledge_cutoff.astimezone(IST).date() != as_of:
            raise PITDiscoveryScanRejected(
                "knowledge_cutoff must fall on the exact as_of session in Asia/Kolkata"
            )
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be an explicit TemporalMode")
        if universe_evidence is not None:
            if not isinstance(universe_evidence, Mapping):
                raise TypeError("universe_evidence must map PIT security UUIDs to revision evidence")
            if any(not isinstance(key, UUID) for key in universe_evidence):
                raise TypeError("universe_evidence keys must be canonical security UUIDs")
            if set(universe_evidence) - set(universe_ids):
                raise PITDiscoveryScanRejected(
                    "universe_evidence contains security IDs outside the supplied PIT universe"
                )
            for security_id, evidence in universe_evidence.items():
                if not isinstance(evidence, Mapping) or any(
                    not isinstance(key, str) or not key.strip() for key in evidence
                ):
                    raise TypeError(
                        f"universe_evidence for {security_id} must be a mapping with non-empty string keys"
                    )
                if "instrument_id" in evidence:
                    raise ValueError("universe_evidence must not override instrument_id")
        if calendar_provenance is not None:
            if not isinstance(calendar_provenance, Mapping):
                raise TypeError("calendar_provenance must be a source metadata mapping")
            for key in ("source_id", "source_sha256", "grade", "exchange"):
                value = calendar_provenance.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"calendar_provenance.{key} must be non-empty")
            digest = calendar_provenance["source_sha256"]
            if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise ValueError("calendar_provenance.source_sha256 must be lowercase SHA-256")
        if sector_classifications is not None:
            if not isinstance(sector_classifications, Mapping):
                raise TypeError("sector_classifications must map PIT security UUIDs to PITSectorClassification values")
            for security_id, classification in sector_classifications.items():
                if not isinstance(security_id, UUID):
                    raise TypeError("sector classification keys must be canonical security UUIDs")
                if not isinstance(classification, PITSectorClassification):
                    raise TypeError("sector classification values must be PITSectorClassification records")

        universe = tuple(universe_ids)
        if not universe or any(not isinstance(item, UUID) for item in universe):
            raise ValueError("universe_ids must be a non-empty sequence of UUID values")
        if len(universe) != len(set(universe)):
            raise ValueError("universe_ids contains duplicates")
        if not isinstance(symbol_by_security, Mapping) or set(symbol_by_security) != set(universe):
            raise ValueError("symbol_by_security must map every and only PIT universe security")
        symbols = tuple(symbol_by_security[item] for item in universe)
        if any(not isinstance(item, str) or not item.strip() for item in symbols):
            raise ValueError("PIT universe symbols must be non-empty strings")
        if len(symbols) != len(set(symbols)):
            raise ValueError("PIT universe symbols must be unique")

        sessions = tuple(expected_sessions)
        if (
            not sessions
            or any(type(day) is not date for day in sessions)
            or tuple(sorted(set(sessions))) != sessions
            or sessions[-1] != as_of
            or any(day > as_of for day in sessions)
        ):
            raise PITDiscoveryScanRejected(
                "expected_sessions must be unique, increasing, end on as_of, and contain no future sessions"
            )
        session_set = set(sessions)
        supplied = tuple(bars)
        if not supplied:
            raise PITDiscoveryScanRejected("at least one PIT adjusted bar is required")
        if any(not isinstance(row, PITAdjustedBar) for row in supplied):
            raise TypeError("bars must contain only PITAdjustedBar values")

        counters = {
            "outside_universe": 0,
            "future_session": 0,
            "after_cutoff": 0,
            "unavailable": 0,
            "uncertain": 0,
            "incomplete_history": 0,
        }
        grouped: dict[UUID, dict[date, PITAdjustedBar]] = {
            item: {} for item in universe
        }
        for row in supplied:
            if row.instrument_id not in grouped:
                counters["outside_universe"] += 1
                continue
            session_day = row.session_date.astimezone(IST).date()
            if session_day > as_of:
                counters["future_session"] += 1
                continue
            if session_day not in session_set:
                raise PITDiscoveryScanRejected(
                    f"bar session {session_day} is absent from the supplied exchange calendar"
                )
            if row.session_date > knowledge_cutoff or row.effective_at > knowledge_cutoff:
                counters["after_cutoff"] += 1
                continue

            if mode is TemporalMode.HISTORICAL_PUBLIC:
                if row.public_available_at is None or row.public_available_at > knowledge_cutoff:
                    counters["unavailable"] += 1
                    continue
                if row.availability_uncertain:
                    counters["uncertain"] += 1
                    continue
            elif row.system_ingested_at > knowledge_cutoff:
                counters["unavailable"] += 1
                continue

            existing = grouped[row.instrument_id].get(session_day)
            if existing is not None:
                raise PITDiscoveryScanRejected(
                    f"ambiguous duplicate PIT bars for {row.instrument_id} on {session_day}"
                )
            grouped[row.instrument_id][session_day] = row

        # A single adjustment basis and currency are required for every
        # security's price history. Mixing historical adjustment vintages can
        # create artificial returns even when every timestamp is PIT-valid.
        complete_prices: dict[str, list[tuple[date, Decimal]]] = {}
        average_daily_turnover_20: dict[str, Decimal] = {}
        eligible_rows: list[PITAdjustedBar] = []
        for security_id in universe:
            per_session = grouped[security_id]
            if not per_session:
                counters["incomplete_history"] += 1
                continue
            ordered_days = sorted(per_session)
            first_day = ordered_days[0]
            expected_for_security = tuple(day for day in sessions if day >= first_day)
            if ordered_days != list(expected_for_security):
                counters["incomplete_history"] += 1
                continue
            security_bars = [per_session[day] for day in ordered_days]
            if len({row.adjustment_basis_id for row in security_bars}) != 1:
                raise PITDiscoveryScanRejected(
                    f"adjustment basis changes within PIT history for {security_id}"
                )
            if len({row.currency for row in security_bars}) != 1:
                raise PITDiscoveryScanRejected(
                    f"currency changes within PIT history for {security_id}"
                )
            symbol = symbol_by_security[security_id]
            complete_prices[symbol] = [
                (day, per_session[day].adjusted_close) for day in ordered_days
            ]

            # Liquidity is measured from provider-reported traded value,
            # not close x volume. Require all 20 latest PIT sessions and INR
            # units before applying the strategy families' rupee-denominated
            # liquidity floor. Missing values remain missing and fail closed.
            latest_turnover_bars = security_bars[-20:]
            if (
                len(latest_turnover_bars) == 20
                and security_bars[-1].currency == "INR"
                and all(row.turnover is not None for row in latest_turnover_bars)
            ):
                average_daily_turnover_20[symbol] = (
                    sum((row.turnover for row in latest_turnover_bars), Decimal("0"))
                    / Decimal("20")
                )
            eligible_rows.extend(security_bars)

        eligible_symbols = set(complete_prices)
        eligible_security_ids = {
            key for key, value in symbol_by_security.items()
            if value in eligible_symbols
        }
        if not complete_prices:
            raise PITDiscoveryScanRejected(
                "no universe instruments have a complete PIT bar sequence through as_of"
            )

        rotation_requested = any(
            family.family_name == "sector_rotation" for family in self._families
        )
        if rotation_requested and sector_classifications is None:
            raise PITDiscoveryScanRejected(
                "sector_rotation requires source-attributed, effective-dated PIT sector_classifications"
            )
        if sector_classifications is not None:
            unknown_sector_ids = set(sector_classifications) - set(universe)
            if unknown_sector_ids:
                raise PITDiscoveryScanRejected(
                    "sector classifications contain security IDs outside the supplied PIT universe"
                )

        sector_map: dict[str, str] = {}
        sector_payload: list[dict[str, str | bool]] = []
        for security_id in sorted(eligible_security_ids, key=lambda value: value.hex):
            classification = (
                sector_classifications.get(security_id)
                if sector_classifications is not None else None
            )
            if classification is None:
                if rotation_requested:
                    raise PITDiscoveryScanRejected(
                        f"sector_rotation lacks a PIT sector classification for {security_id}"
                    )
                continue
            if classification.effective_at > knowledge_cutoff:
                raise PITDiscoveryScanRejected(
                    f"sector classification for {security_id} is effective after the decision cutoff"
                )
            if classification.availability_uncertain:
                raise PITDiscoveryScanRejected(
                    f"sector classification for {security_id} has uncertain availability"
                )
            if mode is TemporalMode.HISTORICAL_PUBLIC:
                if (
                    classification.public_available_at is None
                    or classification.public_available_at > knowledge_cutoff
                ):
                    raise PITDiscoveryScanRejected(
                        f"sector classification for {security_id} was not public by the knowledge cutoff"
                    )
                availability_clock = classification.public_available_at.isoformat()
            else:
                if classification.system_ingested_at > knowledge_cutoff:
                    raise PITDiscoveryScanRejected(
                        f"sector classification for {security_id} was not ingested by the system cutoff"
                    )
                availability_clock = classification.system_ingested_at.isoformat()

            if classification.sector.strip().upper() != "UNCLASSIFIED":
                sector_map[symbol_by_security[security_id]] = classification.sector.strip()
            sector_payload.append({
                "instrument_id": str(security_id),
                "sector": classification.sector.strip(),
                "effective_at": classification.effective_at.isoformat(),
                "availability_clock": availability_clock,
                "source_id": classification.source_id,
                "source_hash": classification.source_hash,
                "revision_id": classification.revision_id,
                "availability_uncertain": classification.availability_uncertain,
            })

        try:
            aggregate_market_state = compute_aggregate_state(
                complete_prices,
                as_of,
            )
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise PITDiscoveryScanRejected(
                f"aggregate market-state computation failed: {type(exc).__name__}: {exc}"
            ) from exc

        market_data = {
            "adjusted_prices": complete_prices,
            "universe": set(complete_prices),
            "instrument_ids": {
                symbol_by_security[item]: item for item in eligible_security_ids
            },
            # Presence activates strict PIT liquidity checks. Missing symbols
            # are not treated as liquid by momentum or reversal.
            "average_daily_turnover_20": average_daily_turnover_20,
        }
        if sector_classifications is not None:
            # "UNCLASSIFIED" is explicit PIT evidence but cannot become a
            # synthetic sector cohort for the rotation family.
            market_data["sector_map"] = sector_map

        all_signals: list[DiscoverySignal] = []
        seen_signal_ids: set[UUID] = set()
        seen_family_instruments: set[tuple[str, UUID]] = set()
        family_counts: list[tuple[str, int]] = []
        for family in self._families:
            try:
                family_signals = tuple(family.scan(market_data, {}, as_of))
            except Exception as exc:
                raise PITDiscoveryScanRejected(
                    f"discovery family {family.family_name} failed: {type(exc).__name__}: {exc}"
                ) from exc
            count = 0
            for signal in family_signals:
                if not isinstance(signal, DiscoverySignal):
                    raise PITDiscoveryScanRejected(
                        f"discovery family {family.family_name} returned a non-signal value"
                    )
                if signal.family_name != family.family_name:
                    raise PITDiscoveryScanRejected(
                        f"family {family.family_name} returned signal labeled {signal.family_name}"
                    )
                if signal.signal_date != as_of:
                    raise PITDiscoveryScanRejected(
                        f"family {family.family_name} returned a signal outside the exact as_of session"
                    )
                if signal.security_id not in eligible_security_ids:
                    raise PITDiscoveryScanRejected(
                        f"family {family.family_name} returned a signal outside the complete PIT universe"
                    )
                if signal.signal_id in seen_signal_ids:
                    raise PITDiscoveryScanRejected("duplicate discovery signal IDs across families")
                key = (signal.family_name, signal.security_id)
                if key in seen_family_instruments:
                    raise PITDiscoveryScanRejected(
                        "multiple same-family signals for one security are ambiguous"
                    )
                seen_signal_ids.add(signal.signal_id)
                seen_family_instruments.add(key)
                all_signals.append(signal)
                count += 1
            family_counts.append((family.family_name, count))

        all_signals.sort(
            key=lambda item: (item.family_name, item.security_id.hex, item.signal_id.hex)
        )
        eligible_rows.sort(
            key=lambda item: (item.instrument_id.hex, item.session_date.isoformat())
        )
        universe_evidence_payload = []
        if universe_evidence is not None:
            missing_evidence = eligible_security_ids - set(universe_evidence)
            if missing_evidence:
                raise PITDiscoveryScanRejected(
                    "universe_evidence is missing eligible security-master revisions for "
                    + ", ".join(str(item) for item in sorted(missing_evidence, key=lambda value: value.hex)[:5])
                )
            universe_evidence_payload = [
                {
                    "instrument_id": str(item),
                    **dict(universe_evidence[item]),
                }
                for item in sorted(eligible_security_ids, key=lambda value: value.hex)
            ]

        input_payload = {
            "as_of": as_of.isoformat(),
            "knowledge_cutoff": knowledge_cutoff.isoformat(),
            "temporal_mode": mode.value,
            "expected_sessions": [day.isoformat() for day in sessions],
            "calendar_provenance": dict(calendar_provenance or {}),
            "universe": [
                [str(item), symbol_by_security[item]]
                for item in sorted(universe, key=lambda value: value.hex)
                if item in eligible_security_ids
            ],
            "universe_evidence": universe_evidence_payload,
            "families": [
                f"{type(item).__module__}.{type(item).__qualname__}:{item.family_name}"
                for item in self._families
            ],
            "sector_classifications": sector_payload,
            "bars": [
                {
                    "instrument_id": str(row.instrument_id),
                    "session_date": row.session_date.isoformat(),
                    "adjusted_close": str(row.adjusted_close),
                    "turnover": str(row.turnover) if row.turnover is not None else None,
                    "effective_at": row.effective_at.isoformat(),
                    # Hash the clock actually used for eligibility. In
                    # historical-public mode, a later internal ingestion
                    # timestamp is future operational metadata and must not
                    # perturb the historical decision hash.
                    "availability_clock": (
                        row.public_available_at.isoformat()
                        if mode is TemporalMode.HISTORICAL_PUBLIC
                        else row.system_ingested_at.isoformat()
                    ),
                    "source_id": row.source_id,
                    "source_hash": row.source_hash,
                    "adjustment_basis_id": row.adjustment_basis_id,
                    "currency": row.currency,
                }
                for row in eligible_rows
            ],
        }
        input_sha256 = _canonical_hash(input_payload)
        signals_sha256 = _canonical_hash(
            [_signal_payload(signal) for signal in all_signals]
        )
        report = PITDiscoveryScanReport(
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            temporal_mode=mode.value,
            universe_size=len(universe),
            supplied_bar_count=len(supplied),
            eligible_bar_count=len(eligible_rows),
            eligible_instrument_count=len(eligible_security_ids),
            excluded_outside_universe=counters["outside_universe"],
            excluded_future_session=counters["future_session"],
            excluded_after_cutoff=counters["after_cutoff"],
            excluded_unavailable=counters["unavailable"],
            excluded_uncertain=counters["uncertain"],
            excluded_incomplete_history=counters["incomplete_history"],
            family_signal_counts=tuple(family_counts),
            input_sha256=input_sha256,
            signals_sha256=signals_sha256,
        )
        return PITDiscoveryScanResult(
            signals=tuple(all_signals),
            report=report,
            aggregate_market_state=aggregate_market_state,
        )
