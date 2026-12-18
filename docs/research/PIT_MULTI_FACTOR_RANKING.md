# PIT multi-factor research ranking

## Purpose and boundary

QUANT-M2 now has a research-only cross-sectional factor ranker that combines
source-backed point-in-time features into a deterministic ranking. It is not a
forecast model, expected-return estimate, probability of profit, allocation
instruction, or strategy-promotion decision. The output is explicitly marked
allocation_eligible=false and profitability_validated=false.

The ranker uses explicit PIT feature revisions from the canonical feature
store. It checks both the effective clock and selected knowledge clock:
HISTORICAL_PUBLIC requires a public-availability timestamp at or before the
decision cutoff; SYSTEM_REPLAY requires system ingestion by the system cutoff.
Availability-uncertain records are rejected. All features for one instrument
must share a feature version and input snapshot. Sector neutralization also
requires an effective-dated, source-hashed sector classification with its own
public/system availability clock; current sector labels are not accepted as
historical truth. The cross-sectional input
digest includes the cutoff, source hashes, revision IDs, sector assignment,
feature values, and timestamps.

## Starting factor families

| Family | Starting features | Orientation | Research interpretation |
|---|---|---|---|
| Momentum | momentum_12_1, momentum_6_2, momentum_12_7, price_vs_sma_50 | Higher is stronger | Compare standard 12–1 with intermediate windows |
| Short-term reversal (separate sleeve) | short_term_reversal_1m | Higher is stronger | Short-horizon bounce candidate; require liquidity and persistence tests |
| Quality | return_on_equity, return_on_invested_capital, accruals_ratio | Higher ROE/ROIC, lower accruals | Profitability and accounting quality; requires dated fundamental inputs |
| Value | earnings_yield, book_to_price | Higher is cheaper | Valuation; requires PIT fundamentals and market capitalization |
| Low volatility | realized_volatility_63, realized_volatility_252 | Lower is stronger | Compare intermediate and one-year risk windows |

The default core blend is momentum, quality, value, and low volatility.
Short-term reversal remains a separately configured research sleeve rather
than a default core weight: Indian evidence links reversal concentration to
illiquid stocks and does not find persistent reversal in those illiquid
portfolios. This makes turnover, spread, capacity, and reversal persistence
explicit test dimensions rather than assumptions.

Only features with adequate cross-sectional coverage are active. Missing value
or quality inputs are not filled with zeros, current-period data, or proxy
values. For a group to be active, its configured minimum feature count and
cross-sectional coverage must be met. For a security to be scored, it must
have enough active group scores. Liquidity is an execution/capacity constraint
and a research interaction to test, not an automatic alpha bonus.

## Method

Each active feature is standardized using the median and median absolute
deviation within the chosen comparison cohort. Feature scores are clipped to
a configurable bound. When MAD is zero, a bounded mid-rank fallback handles
ties without division by zero. In sector mode, each sector must independently
meet the minimum cohort size; small sectors are excluded from that feature
rather than silently receiving a global score. Global mode is retained as an
explicit comparator, not an automatic fallback.

Group scores are weighted averages of available standardized features. The
composite is a weighted average of available active groups. Weights are
transparent configuration inputs, not optimized on the same evaluation
sample. Every result reports active groups, excluded feature reasons, exact
contributing source revision IDs, and an input-snapshot digest. The ranker can
persist composite and per-group scores back into the canonical PIT feature
store. Persisted snapshots carry the full cross-sectional digest, exact
contributing input revisions, and conservative effective/public/system
timestamps. They remain research features, not approved trading forecasts.

## Strategy-development experiments to run

This module makes rankings reproducible; it does not make them profitable.
The next research stage is to generate non-overlapping, chronological
out-of-sample return observations for each fixed portfolio variant and run
these comparisons through the existing canonical paper/backtest path:

1. Equal-weight eligible universe and cash benchmarks.
2. Momentum-only, reversal-only, low-volatility-only, quality-only, and
   value-only where real PIT data is available.
3. Sector-neutral versus global rankings.
4. Equal-weight factor blend versus pre-registered alternative weights.
5. Liquidity-conditioned momentum and a separate illiquid reversal sleeve.
6. Absolute-strength filter versus relative-only momentum.
7. Sector/industry-neutral and market-cap-neutral variants.
8. Rebalance frequencies and holding-period sensitivity.
9. AUM and transaction-cost stress at 1x, 2x, and 3x, plus capacity and
   participation-rate frontiers.
10. Ablation tests, correlation/crowding diagnostics, and stability across
    bull, bear, high-volatility, and transition regimes.

Use the existing purged walk-forward, deflated Sharpe / probability-of-backtest
overfitting / SPA diagnostics, pre-registration ledger, one-time sealed holdout,
and independent promotion gate. Do not repeatedly tune against the holdout.
A factor survives only if the net result is robust to realistic costs, data
coverage, sector composition, parameter sensitivity, and independent review.

## External research informing the hypotheses

These are priors to test, not proof that the same premium exists in this
dataset or survives QUANT-M2's fees, taxes, execution constraints, and
universe:

- Chui et al., Momentum, reversals and liquidity: Indian evidence
  (Pacific-Basin Finance Journal, 2023), studies 3,956 BSE stocks over
  2000-2021. Its abstract reports intermediate/long-term momentum, stronger
  momentum among liquid stocks, and short/intermediate reversals concentrated
  in the most illiquid portfolios, without persistent reversal evidence there:
  https://doi.org/10.1016/j.pacfin.2023.102193
- S&P Dow Jones Indices, An Index Approach to Factor Investing in India
  (June 23, 2022), discusses low volatility, momentum, quality, and value in
  an Indian large/mid-cap universe. The historical index design is a useful
  benchmark reference, but is not a substitute for QUANT-M2 PIT data:
  https://www.spglobal.com/spdji/en/research/article/an-index-approach-to-factor-investing-in-india/
- NSE Market Pulse (March 2022) reports that an intermediate-term momentum
  formulation outperformed a more recent-return formulation in the author's
  analysis, with stronger results among large caps. This motivates testing
  several momentum lookbacks instead of hard-coding one:
  https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Market_Pulse_March_2022.pdf
- Bailey and Lopez de Prado, The Deflated Sharpe Ratio: Correcting for
  Selection Bias, Backtest Overfitting and Non-Normality (2014), explains why
  the number of trials and non-normal returns matter when evaluating a
  strategy discovered through repeated search:
  https://doi.org/10.2139/ssrn.2460551

## Current limitations

The price-feature materializer now supplies eight price-derived PIT
features: momentum 12-1, 6-2, and 12-7; short-term reversal; 63-session and
252-session realized volatility; average daily turnover; and price versus the
50-session average. The quality and value names above are optional contracts
only; they become usable only when independently sourced, effective-dated,
revisioned, and availability-verified PIT fundamental snapshots are loaded.

The legacy discovery families also use ordered, as-of price observations and
exchange-session lookbacks. The long-only momentum sleeve requires positive
12-1 absolute return and reports raw return separately from its
consistency-adjusted ranking score. Reversal only considers negative
one-month returns. Sector rotation requires both positive 60-session sector
return and positive excess return versus the equal-stock cross-sectional
median, with a minimum sector constituent count. These rules constrain
candidate generation; they do not prove an edge.

The legacy lightweight signal allocator was also brought into line with
the default hard risk envelope: strong signals no longer double a 5% name
limit into a 10% proposal, new sector allocations are capped at 25%, and
deployable new capital is bounded by actual available cash as well as the
regime cash reserve. This allocator remains a research benchmark: its sector
cap applies to allocations made in the current call, not a fully marked
existing portfolio. The independent RiskAuthority must still check aggregate
holdings, correlations, liquidity, and every order.

The current PR still does not contain a reviewed delisted-inclusive universe,
complete corporate actions, historical bid/ask depth, benchmark TRI, or
reconciled broker/tax schedules. Quality/value inputs are not yet populated
from licensed, reviewed PIT financial statements. Therefore no real-data
multi-factor result can yet be produced or claimed. Keep PR #5 draft,
paper-only, and unmerged.
