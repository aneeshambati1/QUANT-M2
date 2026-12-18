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

## Integration into the canonical historical backtester

The route is now consumed by `CanonicalBacktestSession` and
`CanonicalEngineBacktester`, not just the legacy `RegimeAwareAllocator`.
A prepared session may include an `AggregateMarketState`, the exact session's
`DiscoverySignal` rows and source-attributed state provenance. The canonical
session validates the state date, timezone-aware knowledge cutoff, source
digest, signal dates, duplicate identities and instrument membership in the
complete PIT quote/forecast/return-panel universe.

The canonical runner derives the selected family using
`route_for_market_state` and passes that family's instrument IDs as the
paper bot's explicit new-entry eligibility set. The paper bot continues to
validate and scenario-condition the full forecast universe and full PIT return
panel. It retains every incumbent in the optimizer so exits and risk reductions
remain possible; an incumbent outside the selected family has a per-session
maximum target equal to its current weight, so the selected family cannot add
to it. Unheld, non-selected instruments are not candidates for new positions.
An explicit empty entry set means hold/observe-only, while sessions with no
`strategy_routing` object retain the legacy unfiltered path.

The prepared bundle CLI reads the optional `backtest_metadata.strategy_routing`
object. Its full state, signal rows, route result and source provenance enter
the canonical decision hash and per-trial experiment manifest. The input
contract and JSON shape are documented in
[the historical simulation runbook](../operations/historical-simulation.md).

This is deliberately **not** a discovery-rank-to-forecast adapter. Discovery
families select the eligible instruments; the separate, calibrated
`DistributionalForecast` remains the only source of expected returns,
quantiles and scenario conditioning. The current PIT distributional forecaster
is a pooled model, not a separately trained model for each discovery family.
No family-specific calibration or forecast skill is inferred from signal
strength or `estimated_edge`, and no rank/edge is converted to a fabricated
distribution or probability.

The raw price/fundamental ingestion and discovery-family scans are still
prepared upstream. The canonical CLI validates routing inputs and their
provenance fields, but does not itself run each `DiscoveryFamily.scan` or
independently authenticate source licences. The next research requirement is
to produce source-backed routed sessions and evaluate each policy using
pre-registered walk-forward, non-overlapping labels, realistic costs,
liquidity/capacity constraints and regime-transition stress tests.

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
