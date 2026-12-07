"""Synthetic test fixtures for disclosure flow family.

These fixtures enable testing WITHOUT real market data.
Real data integration is tested separately in integration tests.

CRITICAL: These are for unit testing only. Never use synthetic
data to claim empirical performance.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4, UUID
from typing import Dict, List, Tuple
import numpy as np
import pandas as pd

from quant_next.discovery.disclosure_flow import (
    DisclosureFlowFamily, EarningsSurprise, OrderWin
)
from quant_next.discovery.base import DiscoverySignal


def create_synthetic_universe(num_securities: int = 20,
                              num_days: int = 500,
                              start_date: date = date(2020, 1, 1),
                              seed: int = 42
                              ) -> Tuple[List[UUID], Dict[UUID, pd.Series]]:
    """Create synthetic price universe for testing.
    
    Returns:
        (security_ids, price_data) where price_data maps
        security_id -> pd.Series of daily close prices
    """
    rng = np.random.default_rng(seed)
    
    security_ids = [uuid4() for _ in range(num_securities)]
    price_data = {}
    
    # Generate trading dates (skip weekends)
    dates = []
    current = start_date
    while len(dates) < num_days:
        if current.weekday() < 5:
            dates.append(current)
        current += timedelta(days=1)
    
    for sec_id in security_ids:
        # Random walk with drift
        daily_returns = rng.normal(0.0003, 0.02, num_days)
        prices = 100 * np.cumprod(1 + daily_returns)
        price_data[sec_id] = pd.Series(prices, index=pd.DatetimeIndex(dates))
    
    return security_ids, price_data


def create_synthetic_earnings(security_ids: List[UUID],
                              num_events: int = 30,
                              positive_ratio: float = 0.6,
                              seed: int = 42
                              ) -> List[EarningsSurprise]:
    """Create synthetic earnings surprises."""
    rng = np.random.default_rng(seed)
    events = []
    
    for i in range(num_events):
        sec_id = security_ids[i % len(security_ids)]
        is_positive = rng.random() < positive_ratio
        
        surprise_pct = rng.uniform(5, 40) if is_positive else rng.uniform(-30, -5)
        margin_change = rng.randint(50, 400) if is_positive else rng.randint(-200, 0)
        ocf_ratio = rng.uniform(0.4, 1.0) if is_positive else rng.uniform(0.1, 0.6)
        
        event_date = datetime(2020, 3, 1) + timedelta(days=i * 15)
        
        events.append(EarningsSurprise(
            security_id=sec_id,
            filing_date=event_date,
            report_period=f"Q{(i % 4) + 1}FY{21 + i // 4}",
            revenue_actual=Decimal(str(rng.uniform(500, 2000))),
            revenue_expected=Decimal(str(rng.uniform(500, 2000))),
            revenue_surprise_pct=surprise_pct * 0.7,
            pat_actual=Decimal(str(rng.uniform(50, 300))),
            pat_expected=Decimal(str(rng.uniform(50, 300))),
            pat_surprise_pct=surprise_pct,
            ebitda_margin_actual=rng.uniform(10, 25),
            ebitda_margin_prior=rng.uniform(10, 25),
            margin_change_bps=margin_change,
            ocf_to_ebitda=ocf_ratio,
            is_positive_surprise=is_positive,
            has_quality_flag=ocf_ratio >= 0.5,
            raw_filing_ref=f"SYNTH-EARN-{i:04d}"
        ))
    
    return events


def create_synthetic_orders(security_ids: List[UUID],
                           num_events: int = 15,
                           binding_ratio: float = 0.8,
                           seed: int = 42
                           ) -> List[OrderWin]:
    """Create synthetic order wins."""
    rng = np.random.default_rng(seed)
    events = []
    
    counterparties = ["Government", "Private Corp", "Export Client", "PSU", "MNC"]
    
    for i in range(num_events):
        sec_id = security_ids[i % len(security_ids)]
        is_binding = rng.random() < binding_ratio
        
        order_value = Decimal(str(rng.uniform(50, 500) * 10000000))  # ₹50-500 Cr
        ttm_revenue = Decimal(str(rng.uniform(200, 2000) * 10000000))
        
        event_date = datetime(2020, 2, 1) + timedelta(days=i * 20)
        
        events.append(OrderWin(
            security_id=sec_id,
            filing_date=event_date,
            order_value=order_value,
            ttm_revenue=ttm_revenue,
            order_to_revenue_ratio=float(order_value / ttm_revenue),
            is_binding=is_binding,
            counterparty=rng.choice(counterparties),
            description=f"Synthetic order #{i}",
            raw_filing_ref=f"SYNTH-ORDER-{i:04d}"
        ))
    
    return events


def create_test_market_data(security_ids: List[UUID],
                           price_data: Dict[UUID, pd.Series],
                           circuit_securities: List[UUID] = None
                           ) -> Dict:
    """Package price data into market_data format expected by scan()."""
    circuits = {}
    if circuit_securities:
        for sec_id in circuit_securities:
            circuits[sec_id] = True
    
    return {
        'prices': {
            sec_id: {d.date(): float(p) for d, p in series.items()}
            for sec_id, series in price_data.items()
        },
        'volumes': {},
        'circuits': circuits
    }


def create_test_fundamental_data(earnings: List[EarningsSurprise],
                                orders: List[OrderWin]) -> Dict:
    """Package events into fundamental_data format expected by scan()."""
    return {
        'earnings': earnings,
        'orders': orders
    }
