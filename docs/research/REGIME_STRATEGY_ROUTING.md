# Regime-to-strategy routing

**Status:** preregistered research policy; not a validated investment strategy  
**Router version:** `regime-strategy-router-v1`  
**Implementation:** `quant_next/portfolio/strategy_regime_router.py`

## Objective

A market-state label selects at most one discovery family for the legacy
`RegimeAwareAllocator`. The allocator filters all other families before
candidate scoring. This is different from merely multiplying every family's
score: a family that is not selected cannot win the allocation because its
score happens to be larger.

The routing policy is deliberately conservative. A route with
`allow_new_entries=false` means the family is selected for observation and
diagnostics only; no new position is opened from its signals. Missing,
sparse, stale, unmapped or insufficient market state fails closed.

## Default routing policy

| Aggregate market state | Selected family | New entries | Rationale |
| --- | --- | --- | --- |
| Trending up | `momentum_cross_sectional` | Enabled | The existing long-only 12–1 momentum family is the directional trend candidate. |
| Mean reverting | `reversal_cross_sectional` | Enabled | The short-horizon reversal family is the candidate for a genuinely mean-reverting cross-section. |
| High volatility | `volatility_timing` | Disabled | Track compression/expansion, but volatility alone does not establish direction. |
| Low volatility | `volatility_timing` | Disabled | Track compression, but require independent directional confirmation before entry. |
| Trending down | None | Disabled | The active book is long-only; there is no validated short or defensive directional family. |
| Transitional | None | Disabled | Avoid forcing a strategy while aggregate conditions are mixed. |
| Insufficient data | None | Disabled | A weak or incomplete state is not a tradable regime. |

`sector_rotation` remains an unassigned candidate. Its signal construction
already requires positive absolute and market-relative returns, but it does
not yet have a dedicated regime-specific walk-forward result that justifies
making it the sole active family in a particular regime.

The policy uses one selected family only for entry generation. Existing
positions remain subject to explicit exit logic, the portfolio optimizer and
the independent RiskAuthority; a hold-only route is not an instruction to
ignore risk exits or to bypass mandatory portfolio controls.

## Allocation controls applied after routing

The routed research allocator now applies the inherited per-name and sector
weight limits (5% and 25% by default), including already-marked incumbent
sector exposure. It rejects missing/invalid incumbent marks instead of
pretending their exposure is zero. New notional is bounded by both actual
available cash after the regime reserve and remaining portfolio capacity;
estimated transaction costs are included in the affordability check. A
proposed exit does not release spendable cash until settlement is confirmed.
Regime-specific maximum-position settings are local to each optimization call
and cannot leak into later calls.

These are proposal controls in the research allocator. The operational paper
bot still derives its constraints from independent hard RiskAuthority limits,
which remain the final order veto.

## Fail-closed and point-in-time guarantees

- The market-state date must equal the optimizer's decision date.
- A state whose `data_quality_flag` is not `ok` cannot activate entries.
- At least 20 securities must contribute to the aggregate cross-section, even
  when an upstream object has been incorrectly labelled `ok`.
- `INSUFFICIENT_DATA`, a missing state and an unmapped regime all return the
  same hold-only fallback.
- The router does not infer a market state from future data or treat missing
  inputs as a healthy regime.
- The selected family, route action, route version, reason and before/after
  signal counts are included in optimizer diagnostics.
- A caller may supply a partial, explicit route map for controlled research;
  missing routes still hold new entries.

## Integration boundary — important

This change integrates strategy-family routing into
`RegimeAwareAllocator`, which consumes `DiscoverySignal` objects and
categorical `AggregateMarketState` snapshots.

The canonical historical simulation runner currently uses a different,
newer path: it consumes prepared `DistributionalForecast` objects and
continuous, PIT-aware `MarketStateAxes` through `PaperTradingBot` and
`ScenarioPortfolioOptimizer`. It does **not** currently receive
`DiscoveryFamily` signals or categorical `AggregateMarketState` records.
Therefore this router is not yet an end-to-end strategy selector for
`quant-m2-backtest`.

The next integration step is a reviewed, PIT-safe discovery-family-to-forecast
adapter that preserves each model's actual forecast, calibration,
availability clocks and provenance. It must not convert a rank bucket or
`estimated_edge=None` into a fabricated expected return or confidence score.
Only after that adapter exists should the same preregistered regime policy be
carried into the canonical backtest and compared using walk-forward,
non-overlapping evaluation, realistic costs, liquidity/capacity constraints
and regime-transition stress tests.

## Evidence and promotion status

The routing defaults are transparent hypotheses based on the semantics of the
existing family implementations. The volatility-timing family explicitly
requires directional confirmation from momentum or rotation; the current
router therefore observes it without treating a volatility ratio as a return
forecast. The long-only system does not open new positions in a downtrend just
to fill a regime slot.

No regime-specific profitability, alpha, optimality or strategy promotion is
claimed. The policy remains paper/research-only until licensed point-in-time
market data, reviewed forecasts, costed canonical backtests and sealed
walk-forward evidence are available.
