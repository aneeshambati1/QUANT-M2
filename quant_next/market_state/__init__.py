"""Hierarchical market-state intelligence.

Three levels:
  1. AggregateMarketState — breadth, volatility, dispersion, trend
  2. CrossSectionalState — opportunity concentration, sector rotation signals
  3. InstrumentState — per-security regime (trending/reverting/volatile/calm)

All states are computed from PIT-correct data only. No look-ahead.
States are descriptive, not prescriptive — they inform strategy selection
but do NOT override the independent Risk Kernel.
"""

from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.market_state.cross_sectional import CrossSectionalState
from quant_next.market_state.instrument import InstrumentState, InstrumentRegime
from quant_next.market_state.axes import AxisEstimate, MarketStateAxes, compute_market_state_axes
from quant_next.market_state.policy import (
    MarketStatePolicyAdjustment,
    compute_market_state_policy_adjustment,
)

__all__ = [
    "AggregateMarketState",
    "MarketRegime",
    "CrossSectionalState",
    "InstrumentState",
    "InstrumentRegime",
    "AxisEstimate",
    "MarketStateAxes",
    "compute_market_state_axes",
    "MarketStatePolicyAdjustment",
    "compute_market_state_policy_adjustment",
]
