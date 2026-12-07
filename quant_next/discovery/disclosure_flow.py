"""Disclosure/Earnings Flow discovery family.

Economic hypothesis: Prices underreact to material corporate disclosures
(earnings surprises, large order wins, capacity commissioning) in
mid/small-cap Indian equities due to:
1. Limited sell-side analyst coverage
2. Slow institutional investment committee cycles (3-15 days)
3. Unstructured PDF filing friction delaying machine consumption

Counterparty: Retail anchoring on prior prices + constrained institutional
mandates that cannot react within hours.

Expected decay: Half-life ~10-20 trading days post-disclosure.

Failure conditions:
- Pre-announcement leakage (insider trading / rumor)
- Non-binding MOUs disguised as order wins
- Earnings quality issues (receivables bloating, one-off items)
- Liquidity traps (circuit locks preventing entry)
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import List, Dict, Optional, Any, Tuple
from uuid import UUID, uuid4
from dataclasses import dataclass
import numpy as np
import logging

from quant_next.discovery.base import (
    DiscoveryFamily, DiscoverySignal, SignalStrength
)
from quant_next.research.mechanism_spec import (
    MechanismSpec, MechanismStatus, MechanismHorizon,
    DataRequirement, FailureCondition
)
from quant_next.research.causal_dedup import CausalSourceType

logger = logging.getLogger(__name__)


@dataclass
class EarningsSurprise:
    """Parsed earnings surprise from a filing."""
    security_id: UUID
    filing_date: datetime
    report_period: str          # e.g., "Q3FY24"
    revenue_actual: Decimal
    revenue_expected: Optional[Decimal]
    revenue_surprise_pct: Optional[float]
    pat_actual: Decimal
    pat_expected: Optional[Decimal]
    pat_surprise_pct: Optional[float]
    ebitda_margin_actual: float
    ebitda_margin_prior: float
    margin_change_bps: int      # Basis points change
    ocf_to_ebitda: Optional[float]
    is_positive_surprise: bool
    has_quality_flag: bool      # True if cash flow confirms earnings
    raw_filing_ref: str         # Source reference


@dataclass
class OrderWin:
    """Parsed material order win from a Reg-30 filing."""
    security_id: UUID
    filing_date: datetime
    order_value: Decimal
    ttm_revenue: Decimal
    order_to_revenue_ratio: float
    is_binding: bool            # Binding contract vs MOU
    counterparty: str
    description: str
    raw_filing_ref: str


class DisclosureFlowFamily(DiscoveryFamily):
    """Medium-term disclosure/earnings flow discovery family.
    
    Scans for:
    1. Earnings surprises with cash-flow confirmation
    2. Material order wins (>10% of TTM revenue, binding)
    3. Capacity commissioning announcements
    
    Filters out:
    - Pre-leaked events (significant pre-event run-up)
    - Low-quality earnings (receivables/inventory bloat)
    - Non-binding MOUs
    - Circuit-locked securities
    """
    
    # Configuration parameters (pre-registered, not optimized post-hoc)
    MIN_EARNINGS_SURPRISE_PCT = 10.0      # Minimum PAT surprise %
    MIN_ORDER_REVENUE_RATIO = 0.10        # Minimum order/revenue ratio
    MAX_PRE_EVENT_RUNUP_PCT = 15.0        # Max 10-day pre-event run-up %
    MIN_OCF_EBITDA_RATIO = 0.50           # Minimum OCF/EBITDA quality gate
    LOOKBACK_DAYS = 252                   # For baseline calculations
    PRE_EVENT_WINDOW_DAYS = 10            # Leakage detection window
    
    @property
    def family_name(self) -> str:
        return "disclosure_flow_medium_term"
    
    def get_required_data_types(self) -> List[str]:
        return [
            "daily_ohlcv",
            "quarterly_financials_pit",
            "reg30_filings_pit",
            "consensus_estimates",   # Optional — fallback to seasonal naive
            "security_master",
            "surveillance_status"
        ]
    
    def get_mechanism_spec(self) -> MechanismSpec:
        """Return complete mechanism specification."""
        return MechanismSpec(
            name="Disclosure Flow Medium-Term",
            family=self.family_name,
            status=MechanismStatus.PROPOSED,
            hypothesis=(
                "Prices of mid/small-cap Indian equities underreact to "
                "material positive disclosures (earnings beats, binding order "
                "wins >10% of revenue) due to limited analyst coverage and "
                "slow institutional mandate digestion. Drift persists 10-40 "
                "trading days post-disclosure."
            ),
            counterparty=(
                "Retail investors anchoring on pre-disclosure prices; "
                "institutional investment committees requiring 3-15 day "
                "approval cycles; unstructured PDF filing friction delaying "
                "machine-readable consumption."
            ),
            horizon=MechanismHorizon.MEDIUM_TERM,
            data_requirements=[
                DataRequirement(
                    data_type="daily_ohlcv",
                    frequency="daily",
                    min_history_days=252,
                    pit_required=True,
                    latency_tolerance="eod"
                ),
                DataRequirement(
                    data_type="quarterly_financials_pit",
                    frequency="quarterly",
                    min_history_days=730,
                    pit_required=True,
                    latency_tolerance="eod"
                ),
                DataRequirement(
                    data_type="reg30_filings_pit",
                    frequency="event_driven",
                    min_history_days=365,
                    pit_required=True,
                    latency_tolerance="realtime"
                ),
            ],
            failure_conditions=[
                FailureCondition(
                    condition_id="fc_pre_leakage",
                    description="Pre-announcement price run-up indicates leakage",
                    detection_method=(
                        "Regress post-disclosure drift on pre-event 10-day return. "
                        "If coefficient insignificant or negative, leakage dominates."
                    ),
                    severity="fatal",
                    recovery_possible=False
                ),
                FailureCondition(
                    condition_id="fc_earnings_quality",
                    description="Earnings beat driven by receivables or one-offs",
                    detection_method=(
                        "Check OCF/EBITDA < 0.5 or receivables growth > revenue growth. "
                        "Flag as low quality and exclude."
                    ),
                    severity="fatal",
                    recovery_possible=False
                ),
                FailureCondition(
                    condition_id="fc_mou_disguise",
                    description="Non-binding MOU presented as order win",
                    detection_method=(
                        "Parse filing for 'MOU', 'non-binding', 'subject to'. "
                        "Exclude unless binding contract confirmed."
                    ),
                    severity="fatal",
                    recovery_possible=False
                ),
                FailureCondition(
                    condition_id="fc_crowding",
                    description="Edge decays as more participants automate extraction",
                    detection_method=(
                        "Monitor post-disclosure drift half-life over rolling 2-year "
                        "windows. If half-life drops below 5 days, edge is crowded."
                    ),
                    severity="degradation",
                    recovery_possible=True
                ),
            ],
            entry_logic_description=(
                "Buy on next-tradable open/VWAP after PIT-verified positive "
                "disclosure, subject to: (a) surprise > threshold, (b) cash-flow "
                "quality gate passed, (c) pre-event run-up < leakage threshold, "
                "(d) security not circuit-locked or in ESM/T2T."
            ),
            exit_logic_description=(
                "Hold for 20 trading days OR until: (a) next quarterly filing "
                "contradicts thesis, (b) trailing stop at 2× ATR(20) breached, "
                "(c) surveillance status changes to restrictive, (d) promoter "
                "pledge increase detected."
            ),
            sizing_approach=(
                "Volatility-scaled: target 1% portfolio contribution per position. "
                "Cap at 5% NAV and 2% of 20-day ADV. Reduce by 50% if in "
                "narrow-leadership market state."
            ),
            execution_requirements=(
                "Limit-at-touch or VWAP slice over first 60 minutes post-open. "
                "Max participation 2% of trailing 20-day ADV. No market orders "
                "in securities with spread > 50bps."
            ),
            capacity_estimate=Decimal('5000000'),
            expected_decay="Half-life approximately 10-20 trading days post-disclosure",
            validation_plan=(
                "Purged walk-forward (252d train, 63d test, 21d step, 20d purge). "
                "Must beat equal-weight Nifty Midcap 150 buy-and-hold after all "
                "costs and taxes. DSR > 0.95 with full trial ledger. Block-bootstrap "
                "max-statistic test for selection bias. Drop-one-quarter-out stability."
            ),
            baseline_comparison=(
                "Equal-weight Nifty Midcap 150 buy-and-hold, net of identical "
                "cost model. Also compared against simple 20-day momentum on "
                "same universe."
            ),
            created_by="QUANT-NEXT system"
        )
    
    def scan(self, scan_date: date,
            universe: List[UUID],
            market_data: Dict[str, Any],
            fundamental_data: Dict[str, Any],
            filing_data: Dict[str, Any]
            ) -> List[DiscoverySignal]:
        """Scan for disclosure-flow opportunities.
        
        Args:
            scan_date: PIT cutoff date
            universe: Securities to scan
            market_data: Dict with 'prices' (security_id -> DataFrame), 
                        'volumes', 'circuits' (security_id -> bool)
            fundamental_data: Dict with 'earnings' (list of EarningsSurprise),
                            'orders' (list of OrderWin)
            filing_data: Dict with 'filings' (list of parsed filings)
            
        Returns:
            List of DiscoverySignal objects
        """
        signals = []
        
        # Process earnings surprises
        earnings_signals = self._scan_earnings(
            scan_date, universe, market_data, fundamental_data
        )
        signals.extend(earnings_signals)
        
        # Process order wins
        order_signals = self._scan_orders(
            scan_date, universe, market_data, fundamental_data
        )
        signals.extend(order_signals)
        
        logger.info(
            f"DisclosureFlow scan {scan_date}: {len(signals)} signals "
            f"({len(earnings_signals)} earnings, {len(order_signals)} orders)"
        )
        
        return signals
    
    def _scan_earnings(self, scan_date: date, universe: List[UUID],
                      market_data: Dict, fundamental_data: Dict
                      ) -> List[DiscoverySignal]:
        """Scan for earnings surprise opportunities."""
        signals = []
        earnings_list: List[EarningsSurprise] = fundamental_data.get('earnings', [])
        prices = market_data.get('prices', {})
        circuits = market_data.get('circuits', {})
        
        for es in earnings_list:
            # PIT filter: only consider filings available on or before scan_date
            if es.filing_date.date() > scan_date:
                continue
            
            # Universe filter
            if es.security_id not in universe:
                continue
            
            # Positive surprise filter
            if not es.is_positive_surprise:
                continue
            
            # Surprise magnitude filter
            if es.pat_surprise_pct is not None:
                if es.pat_surprise_pct < self.MIN_EARNINGS_SURPRISE_PCT:
                    continue
            
            # Quality gate: OCF/EBITDA
            if es.ocf_to_ebitda is not None:
                if es.ocf_to_ebitda < self.MIN_OCF_EBITDA_RATIO:
                    logger.debug(
                        f"Skipping {es.security_id}: low OCF/EBITDA "
                        f"{es.ocf_to_ebitda:.2f}"
                    )
                    continue
            
            # Margin expansion check
            if es.margin_change_bps <= 0:
                continue  # No margin improvement
            
            # Circuit lock check
            if circuits.get(es.security_id, False):
                logger.debug(f"Skipping {es.security_id}: circuit locked")
                continue
            
            # Pre-event leakage check
            pre_runup = self._calculate_pre_event_runup(
                es.security_id, es.filing_date, prices
            )
            if pre_runup is not None and pre_runup > self.MAX_PRE_EVENT_RUNUP_PCT:
                logger.debug(
                    f"Skipping {es.security_id}: pre-event run-up "
                    f"{pre_runup:.1f}% exceeds {self.MAX_PRE_EVENT_RUNUP_PCT}%"
                )
                continue
            
            # Determine signal strength
            strength = self._classify_earnings_strength(es)
            
            # Build evidence lists
            supporting = []
            if es.pat_surprise_pct:
                supporting.append(f"PAT surprise: {es.pat_surprise_pct:+.1f}%")
            if es.margin_change_bps > 0:
                supporting.append(f"EBITDA margin: {es.margin_change_bps:+d}bps")
            if es.ocf_to_ebitda and es.ocf_to_ebitda >= 0.7:
                supporting.append(f"Strong cash conversion: OCF/EBITDA={es.ocf_to_ebitda:.2f}")
            
            contradicting = []
            if pre_runup and pre_runup > 5.0:
                contradicting.append(f"Moderate pre-event run-up: {pre_runup:.1f}%")
            if es.ocf_to_ebitda and es.ocf_to_ebitda < 0.7:
                contradicting.append(f"Weak cash conversion: OCF/EBITDA={es.ocf_to_ebitda:.2f}")
            
            signal = DiscoverySignal(
                signal_id=uuid4(),
                security_id=es.security_id,
                family_name=self.family_name,
                signal_date=es.filing_date.date(),
                signal_strength=strength,
                thesis=(
                    f"Earnings surprise ({es.report_period}): "
                    f"PAT {es.pat_surprise_pct:+.1f}%, "
                    f"margin {es.margin_change_bps:+d}bps"
                    if es.pat_surprise_pct else
                    f"Earnings surprise ({es.report_period}): "
                    f"margin {es.margin_change_bps:+d}bps"
                ),
                supporting_evidence=supporting,
                contradicting_evidence=contradicting,
                bear_case=(
                    "Pre-event leakage may have priced in the surprise. "
                    "Next quarter could revert if this was a one-off. "
                    "Institutional digestion may already be complete."
                ),
                estimated_edge=Decimal(str(es.pat_surprise_pct / 100 * 0.3))
                    if es.pat_surprise_pct else None,
                confidence_score=min(1.0, (
                    (abs(es.pat_surprise_pct or 0) / 50.0) * 0.4 +
                    (min(es.margin_change_bps, 500) / 500.0) * 0.3 +
                    (min((es.ocf_to_ebitda or 0.5), 1.0)) * 0.3
                )) if es.pat_surprise_pct else 0.3,
                expected_horizon=MechanismHorizon.MEDIUM_TERM,
                executability_notes="Enter next-tradable open via limit-at-touch or VWAP",
                circuit_risk=circuits.get(es.security_id, False),
                liquidity_assessment="Check ADV before entry",
                causal_source_type=CausalSourceType.EARNINGS_RELEASE,
                causal_entity_id=str(es.security_id),
                causal_event_date=es.filing_date,
                raw_features={
                    'pat_surprise_pct': es.pat_surprise_pct,
                    'margin_change_bps': es.margin_change_bps,
                    'ocf_to_ebitda': es.ocf_to_ebitda,
                    'pre_event_runup_pct': pre_runup,
                    'report_period': es.report_period,
                    'filing_ref': es.raw_filing_ref
                }
            )
            
            signals.append(signal)
        
        return signals
    
    def _scan_orders(self, scan_date: date, universe: List[UUID],
                    market_data: Dict, fundamental_data: Dict
                    ) -> List[DiscoverySignal]:
        """Scan for material order win opportunities."""
        signals = []
        order_list: List[OrderWin] = fundamental_data.get('orders', [])
        circuits = market_data.get('circuits', {})
        prices = market_data.get('prices', {})
        
        for ow in order_list:
            # PIT filter
            if ow.filing_date.date() > scan_date:
                continue
            
            # Universe filter
            if ow.security_id not in universe:
                continue
            
            # Binding contract filter
            if not ow.is_binding:
                logger.debug(f"Skipping {ow.security_id}: non-binding MOU")
                continue
            
            # Materiality filter
            if ow.order_to_revenue_ratio < self.MIN_ORDER_REVENUE_RATIO:
                continue
            
            # Circuit lock check
            if circuits.get(ow.security_id, False):
                continue
            
            # Pre-event leakage check
            pre_runup = self._calculate_pre_event_runup(
                ow.security_id, ow.filing_date, prices
            )
            if pre_runup is not None and pre_runup > self.MAX_PRE_EVENT_RUNUP_PCT:
                continue
            
            # Signal strength based on order size relative to revenue
            if ow.order_to_revenue_ratio >= 0.50:
                strength = SignalStrength.STRONG
            elif ow.order_to_revenue_ratio >= 0.25:
                strength = SignalStrength.MODERATE
            else:
                strength = SignalStrength.WEAK
            
            signal = DiscoverySignal(
                signal_id=uuid4(),
                security_id=ow.security_id,
                family_name=self.family_name,
                signal_date=ow.filing_date.date(),
                signal_strength=strength,
                thesis=(
                    f"Material order win: ₹{ow.order_value/Decimal('10000000'):.1f}Cr "
                    f"({ow.order_to_revenue_ratio:.0%} of TTM revenue) from {ow.counterparty}"
                ),
                supporting_evidence=[
                    f"Order value: ₹{ow.order_value/Decimal('10000000'):.1f} Cr",
                    f"Revenue ratio: {ow.order_to_revenue_ratio:.1%}",
                    f"Binding contract: Yes",
                    f"Counterparty: {ow.counterparty}"
                ],
                contradicting_evidence=(
                    [f"Pre-event run-up: {pre_runup:.1f}%"]
                    if pre_runup and pre_runup > 5.0 else []
                ),
                bear_case=(
                    "Order execution risk (delays, cancellations). "
                    "Margin profile unknown — could be low-margin EPC. "
                    "Revenue recognition may span multiple quarters."
                ),
                estimated_edge=Decimal(str(min(ow.order_to_revenue_ratio * 0.2, 0.15))),
                confidence_score=min(1.0, ow.order_to_revenue_ratio * 2),
                expected_horizon=MechanismHorizon.MEDIUM_TERM,
                executability_notes="Enter next-tradable open; avoid if gap > 5%",
                circuit_risk=False,
                liquidity_assessment="Check ADV; order wins often attract volume",
                causal_source_type=CausalSourceType.CORPORATE_FILING,
                causal_entity_id=str(ow.security_id),
                causal_event_date=ow.filing_date,
                raw_features={
                    'order_value_cr': float(ow.order_value / Decimal('10000000')),
                    'order_to_revenue': ow.order_to_revenue_ratio,
                    'is_binding': ow.is_binding,
                    'counterparty': ow.counterparty,
                    'pre_event_runup_pct': pre_runup,
                    'filing_ref': ow.raw_filing_ref
                }
            )
            
            signals.append(signal)
        
        return signals
    
    def _calculate_pre_event_runup(self, security_id: UUID,
                                   event_date: datetime,
                                   prices: Dict) -> Optional[float]:
        """Calculate pre-event price run-up for leakage detection.
        
        Returns percentage return over the pre-event window,
        or None if insufficient data.
        """
        sec_prices = prices.get(security_id)
        if sec_prices is None or len(sec_prices) < self.PRE_EVENT_WINDOW_DAYS + 1:
            return None
        
        # Get prices in the pre-event window
        event_dt = event_date
        window_start = event_dt - timedelta(days=self.PRE_EVENT_WINDOW_DAYS * 2)  # Extra buffer for weekends
        
        # Filter to relevant dates (this assumes prices is a dict of date->price)
        # In production, this would use proper time-series indexing
        window_prices = []
        for d, p in sorted(sec_prices.items()):
            if isinstance(d, datetime):
                d_date = d.date()
            else:
                d_date = d
            
            if window_start.date() <= d_date < event_dt.date():
                window_prices.append(p)
        
        if len(window_prices) < 2:
            return None
        
        start_price = float(window_prices[0])
        end_price = float(window_prices[-1])
        
        if start_price <= 0:
            return None
        
        return ((end_price - start_price) / start_price) * 100.0
    
    def _classify_earnings_strength(self, es: EarningsSurprise) -> SignalStrength:
        """Classify earnings signal strength."""
        score = 0
        
        if es.pat_surprise_pct:
            if es.pat_surprise_pct >= 30:
                score += 3
            elif es.pat_surprise_pct >= 15:
                score += 2
            else:
                score += 1
        
        if es.margin_change_bps >= 300:
            score += 2
        elif es.margin_change_bps >= 100:
            score += 1
        
        if es.ocf_to_ebitda and es.ocf_to_ebitda >= 0.8:
            score += 1
        
        if score >= 4:
            return SignalStrength.STRONG
        elif score >= 2:
            return SignalStrength.MODERATE
        return SignalStrength.WEAK
