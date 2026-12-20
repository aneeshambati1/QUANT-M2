# QUANT-M2 target architecture

**Reviewed:** 16 December 2026  
**Mandate:** Indian listed equities across NSE and BSE.  
**Status:** target-state design, not an implementation or profitability claim.

## 1. System identity and objective

QUANT-M2 is an adaptive, multi-stock, multi-horizon Indian-equities intelligence and portfolio-management system. It discovers opportunities across an eligible universe, estimates distributions of possible outcomes, and repeatedly allocates one shared pool of capital among existing holdings, new candidates, pending orders, and cash.

The security is the unit of analysis. The complete portfolio is the unit of optimisation.

The governing objective is to pursue long-term compounded portfolio wealth while remaining within independently enforced risk, liquidity, execution, accounting, legal, data-quality, and research-evidence constraints.

The system is not a single-stock predictor, fixed indicator ranker, fixed-sleeve allocator, forced-full-investment strategy, or unrestricted LLM trading agent. An ambitious return aspiration such as approximately 200% growth is not a guaranteed result, a per-stock hurdle, or a valid substitute for empirical evidence.

## 2. Governing principles

1. Portfolio wealth matters more than isolated stock returns.
2. Existing holdings, new opportunities, pending orders, and cash compete for shared capital.
3. Short-, medium-, and longer-duration opportunities can coexist; there are no permanent horizon capital buckets.
4. Existing positions receive no sunk-cost or incumbent preference. They are reforecast and compared with alternatives from the present decision point.
5. Cash is an active alternative. The system need not trade when no feasible candidate improves the portfolio.
6. Forecasts describe distributions, uncertainty, tails, duration, and reliability. Raw scores are not expected returns.
7. Market state is hierarchical and multidimensional, not one master bull/bear label.
8. Every historical decision uses only facts eligible at its decision cutoff.
9. Independent risk authority approves exact proposed quantities. No model or LLM may bypass it.
10. Accounting is part of decision-making: cash, unsettled obligations, lots, charges, corporate actions, and NAV must reconcile.
11. Complexity earns promotion through predeclared evidence.
12. Adaptation is versioned and governed; online updates do not silently change production permissions or risk limits.
13. Unknown, stale, ambiguous, unlicensed, or low-grade information remains unknown.
14. Research and paper precede any separate live-system design and authorization.

## 3. End-to-end system flow

    Permitted NSE/BSE and issuer sources
                    |
                    v
    Immutable raw archive and source registry
                    |
                    v
    Point-in-time truth, identity graph, eligible universe
                    |
          +---------+---------+
          |                   |
          v                   v
    Hierarchical market   Company/event/filing
    and sector state      intelligence
          |                   |
          +---------+---------+
                    |
                    v
    Opportunity discovery and mechanism registry
                    |
                    v
    PIT feature store and distributional forecasts
                    |
                    v
    Joint scenarios across holdings, candidates, and cash
                    |
                    v
    Shared-capital portfolio optimiser
                    |
                    v
    Independent Risk Authority
                    |
                    v
    Order management and venue-aware execution
                    |
                    v
    Durable event history and canonical accounting
                    |
                    v
    NAV, reconciliation, attribution, monitoring
                    |
                    v
    Research evidence and controlled model updates

The AI research assistant contributes source-grounded information to company,
event, and opportunity research. It does not sit above the optimiser and has
no allocation, order, or risk authority.

## 4. Data truth, identity, and universe

### 4.1 Source permissions and raw preservation

Maintain a source register containing source ownership, licence/terms, permitted
uses, update cadence, historical depth, known gaps, and operational owner.
Preserve raw exchange and issuer material before parsing or eligibility filters.
Record source ID, content hash, receipt time, parser/schema version, requested
date, embedded file date, rejected rows, duplicates, and quarantine reasons.
Parser corrections create new interpretations; they do not overwrite source
evidence.

### 4.2 Three clocks

Every decision-relevant fact distinguishes:
- Effective time: when the fact applies.
- Public/market availability: when market participants could know it.
- System ingestion: when QUANT-M2 actually received and stored it.

Historical eligibility requires the applicable effective-time rule and both
availability and ingestion no later than the decision cutoff. Where public
availability is uncertain, use a documented conservative lag or mark the
fact ineligible. A later correction cannot alter the historical information
set. Queries should support historical-public and system-known-at-the-time
views.

### 4.3 Identity graph

Keep separate linked concepts:
- Issuer or legal entity.
- Economic security/share class, normally anchored to a verified ISIN.
- Exchange listing: venue, symbol, series, board, status, and valid dates.
- Aliases, identifier revisions, and predecessor/successor lineage.

The same economic security listed on NSE and BSE must not accidentally become
two unrelated portfolio exposures or tax-lot identities, while execution
still routes through the selected venue listing. Unresolved identities remain
unresolved; do not invent mappings. Preserve symbol and ISIN history.

### 4.4 Preservation versus eligibility

The data layer preserves raw observations. Downstream policies separately
decide eligibility for historical-universe membership, a mechanism, portfolio
ownership, an account mandate, or a particular venue/order type. Non-trading
series can remain useful for historical integrity or identity analysis.
Listing age, liquidity, surveillance, suspension, series, price bands, and
venue restrictions require dated evidence.

### 4.5 Historical universe and coverage

Reconstruct the universe for each decision date, including later-delisted or
failed securities, ticker changes, suspensions, and restrictions. Avoid
today's-survivors-only backtests. Use actual exchange sessions and
source-backed calendars for liquidity windows and seasoning. Publish
coverage, freshness, source grade, unresolved identity, duplicate, revision,
and quarantine diagnostics.

## 5. Hierarchical market-state intelligence

Represent market state at market/exchange, sector/industry, cross-sectional,
instrument, and event levels. At each applicable level, preserve multiple
continuous dimensions:
- Trend and breadth.
- Volatility and stress.
- Dispersion.
- Correlation, crowding, and co-movement.
- Sector leadership and rotation.
- Cross-sectional opportunity density.
- Liquidity and tradability.
- Surveillance and restrictions.
- Event and macro context.
- Transition, novelty, and out-of-distribution evidence.

Each estimate includes a value or explicit missing value, definition/units,
effective and knowledge cutoff, snapshot/version, sample count, coverage,
source quality, uncertainty, and quality flags. Missing information must not
be converted to a neutral score or a healthy market condition. Normalisation
must be causal and use only prior eligible observations.

State conditions forecast reliability, mechanism suitability, scenarios,
liquidity assumptions, and risk stress. It does not directly force buys,
sells, cash percentages, or strategy switches.

BOCPD is a research candidate, not a mandatory answer. Compare it with simpler
causal change detectors using detection delay, false alarms, missed changes,
stability, and economic usefulness. No fixed 20/24-case taxonomy is required;
named regimes may be descriptive, but continuous state and uncertainty remain
canonical.

## 6. Opportunity discovery and mechanism governance

Discovery proposes a security-specific thesis and why it deserves evaluation.
It does not decide portfolio weights or final position size. A candidate record
contains canonical identity, mechanism/version, decision cutoff, snapshot,
hypothesis, counterparty, supporting and contradicting evidence, bear case,
invalidation triggers, data grade, horizon, and execution notes.

Candidate families to investigate, not presumed profitable:
1. Residual or sector-adjusted momentum.
2. Compression/breakout with participation or delivery evidence.
3. Earnings, disclosures, events, and post-event drift (including PEAD where
   genuinely point-in-time fundamentals exist).
4. Overreaction, reversal, and mean reversion.
5. Sector and industry rotation.
6. Quality, value, and growth inflection.

Families can overlap on the same security. A shared thesis/causal-source layer
must prevent several correlated signals from masquerading as independent
opportunities. Raw indicator values, ranks, and heuristic edge scores are
features or diagnostics, not return forecasts.

Every mechanism needs a versioned hypothesis, economic rationale, counterparty,
required PIT data, horizon, costs, capacity, entry/continuation/invalidation
rules, bear case, and falsification plan. Its lifecycle is proposed, testing,
paper, validated, suspended, rejected, or retired, with durable evidence.
Start with a small number of promoted mechanisms (roughly two to four is a
useful initial complexity budget), while allowing wider research. This is not
a permanent cap on the number of hypotheses.

## 7. Distributional predictive intelligence

Produce an immutable PIT forecast per economic instrument and decision cutoff.
It should contain expected and median return, ordered quantiles, downside and
upside-tail measures, probability of positive/negative outcomes, expected
shortfall, expected duration and duration uncertainty, OOD score, invalidation
triggers, calibration evidence, data grade, and model/feature/training/snapshot
versions. Narrative confidence is not a calibrated probability.

The horizon intent is:
- Short-term: primary M2 opportunity-capture focus.
- Mid-term: approximately five to seven months.
- Long-term: approximately one year, with approximately eighteen months as
  the intended upper range.

The current forecast contract uses 21, 63, 126, 189, 252, and 378 sessions.
That ladder needs rationalisation before production training: 126 sessions is
roughly six months, 252 roughly one year, 378 roughly eighteen months, while
189 is closer to nine months rather than five to seven. Short-term boundaries
and any explicit 105–147-session middle range remain design decisions.
Horizons are forecast windows, not capital buckets or mandatory sale dates.

Use chronological out-of-fold predictions. Record training cutoff, evaluation
window, sample count, probability calibration, quantile/interval coverage,
and method per horizon. Test calibration drift, tail coverage, OOD behaviour,
and performance across states, sectors, and instruments. Conformal intervals
are candidates, not an automatic guarantee under regime change. Begin with
interpretable baselines; add complexity only when it improves net outcomes
under chronological evaluation. Forecast eligibility fails closed when data,
calibration, maturity, or OOD conditions are inadequate.

Fixed-Share, Dynamic Model Averaging, empirical-Bayes weighting, large
predictor banks, and online learners are candidates to compare, not
requirements. Model updates must be label-maturity checked, versioned,
replayable, and explicitly promoted.

## 8. Joint scenario generation

Individual forecast marginals are insufficient for portfolio decisions.
Create aligned joint return scenarios across all incumbents, challengers,
cash, and relevant risk factors over a common horizon. Preserve sector/factor
dependence, correlation shifts, tail co-movement, volatility clusters, event
shocks, idiosyncratic shocks, cash return, and model uncertainty. Include
path information where sequencing and drawdown matter.

Candidate methods include historical/block bootstrap, factor-conditioned
simulation, residual/bootstrap approaches, and dependence models. Compare
and validate them rather than choosing by fashion. Every scenario set carries
an immutable ID, cutoff, horizon, generator version, input snapshot, seed,
probabilities, and provenance. Missing returns are rejected or handled by a
documented conservative rule, never silently filled with zero.

## 9. Shared-capital portfolio optimiser

The optimiser jointly considers existing positions, new candidates, pending
orders, available cash, and capital released by trims/exits. Its possible
actions are buy, add, hold, trim, exit, replace/reallocate, and retain cash.
A separate exit engine must not contradict the complete target portfolio.

The conceptual objective is maximum expected compounded wealth over a common
planning horizon, for example expected log terminal wealth across joint
scenarios, after trading, impact, financing, settlement, and lot-specific tax
costs. Downside/shortfall measures such as CVaR express the mandate's risk
tolerance. Legal, operational, liquidity, and risk limits are hard constraints,
not penalties the optimiser may pay to bypass.

Include correlation and tail dependence, uncertainty, opportunity cost,
capital occupation, turnover, taxes, spread, impact, liquidity, and cash.
Charge each cost exactly once. Allow cash to win when deployment does not
improve the feasible portfolio. Do not favour incumbents, but use explicit
no-trade regions or robust turnover handling to avoid churn from tiny noisy
differences.

There are no permanent equal weights, horizon sleeves, forced investment,
fixed target stock counts, or arbitrary universal position/sector caps.
However, real hard risk policies are mandatory: they are versioned and approved
outside the optimiser, and the optimiser cannot relax them. Defaults in a
research prototype are placeholders until formally approved.

The existing scenario optimiser is a bounded research prototype, not a proven
global solver. Compare solver outputs with exact/near-exact small cases,
multiple starts, perturbed inputs, cash-only cases, paired entries, turnover,
tax, concentration, and infeasibility tests. Return targets, actions, rationale,
objective decomposition, binding constraints, alternatives, and stability
diagnostics. Never submit orders or authorize risk.

## 10. Independent Risk Authority

Risk independently validates exact proposed quantity and resulting reachable
exposure before submission. It considers marked NAV completeness, holdings,
pending orders, unsettled obligations, issuer/sector/correlated concentration,
downside and stress scenarios, liquidity/impact, surveillance, suspensions,
price bands, venue rules, cash, settlement, and mandate constraints.

Risk limits are versioned policy. Some can depend on liquidity or state only
through reviewed rules. If a clipped order is recreated, the actual replacement
quantity is re-authorized. A changed state that invalidates approval requires
revalidation. Halts block new risk but retain permitted risk-reducing exits.
Authorizations and vetoes are durable and attributable.

## 11. Execution and market mechanics

Use explicit states for create, authorise, submit, partial fill, cancel, reject,
expire, settle, and complete. Pending quantities affect exposure and cash.

A daily close-based signal cannot assume a same-close fill without a valid
timestamped execution mechanism. The baseline is next eligible session using
a documented price basis. Progressively model venue calendars, tick/lot size,
auctions or labelled OHLC proxy, spread, slippage, impact, participation,
partial fills, queue/volume constraints, circuits, price bands, surveillance,
suspensions, effective-dated fee schedules, contract notes, and historically
accurate settlement regimes.

Design for durable event append and at-least-once processing with idempotent
ledger projections, explicit failed-delivery recovery, reconciliation, and
auditable replay. Avoid claims of magical exactly-once delivery. The current
optional SQLite journal is local single-node research infrastructure, not
a hosted multi-writer event service, full portfolio snapshot, or production
backup/restore system.

## 12. Accounting, tax, corporate actions, and NAV

Accounting is the canonical state used by optimiser and risk. Maintain cash,
receivables/payables, restricted and available cash, holdings, venue/settlement
views, FIFO tax lots, immutable disposals, acquisition/disposal costs, fees,
taxes, splits, bonuses, dividends, rights, mergers, demergers, delistings,
realised/unrealised P&L, and historical NAV.

Corporate actions must be bitemporal, source-attributed, revision-aware, and
explicit about ratio, cash consideration, effective date, and tax basis.
Price-adjustment convention/direction must be verified against primary-source
examples. Historical position reconstruction requires verified fill/action
coverage. The current coverage attestation must mature into a verifiable
coverage process, not an unchecked operator assertion.

Tax policy must be effective-dated, knowledge-time aware, source-fingerprinted,
and independently reviewed against Indian law. The strict annual policy
calculator becomes canonical only after legal/accounting review and migration
of all consumers. Per-trade estimates remain diagnostics. Tax rules are not
verified merely because tests pass. Reconcile broker contract notes to every
fill/fee/cash/lot record. Cash availability respects settlement; NAV includes
cash plus marked holdings and must fail closed on incomplete marks.

## 13. Bounded AI intelligence

LLMs may interpret announcements, filings, earnings, transcripts, news,
management commentary, catalysts, and governance information. Every extracted
claim carries source, publication/availability time, source span/locator,
entity mapping, uncertainty, typed schema, validation, model/prompt/provider,
and retrieval provenance.

Unverified, contradictory, stale, or unresolvable claims are quarantined.
AI can propose an event or thesis for quantitative evaluation. It cannot set
weights, select final quantities, authorize orders, override risk, fabricate
facts, or turn narrative confidence into return probabilities. Quantitative
operation must continue when every AI provider is unavailable. Secure keys,
timeouts, retries, rate/cost limits, caching, and provider circuit breakers.

## 14. Monitoring, feedback, and research governance

For every decision preserve its cutoff, universe, excluded candidates and
reasons, state snapshot, mechanism versions, forecast/calibration, scenario
set, optimiser targets/alternatives/objective/binding constraints, risk
approval, orders/fills/costs, accounting effects, NAV, and outcomes.

Adapt estimates through versioned review; do not silently modify production
logic or risk. Attribute returns to security selection, mechanism, horizon,
state, model, portfolio interactions, sector/factor, cash, execution, fees,
and taxes.

Research requires PIT inputs, chronological rolling/expanding validation,
label-aware purging/embargo, OOF forecasts, nested selection, complete trial
history including failures, baselines, ablations, placebo/null tests,
parameter perturbation, capacity/cost stress, and attribution. DSR, PBO,
SPA/MCS, block bootstrap, and e-values are used only where their assumptions
fit. Freeze a genuinely unused sealed holdout after design selection. Treat
2024–2026 as development-exposed if it has informed design. A desired
31-year history is an aspiration, not proof that complete licensed data exists.

## 15. Operating modes and release gates

1. Research: isolated experiments and synthetic fixtures.
2. Backtest: PIT data, versioned costs/execution/accounting.
3. Shadow: live data and hypothetical orders only.
4. Prospective paper: complete forward chain with reconciliation and monitoring.
5. Live: a separate future system and authorization decision.

Current scope is research and paper infrastructure. Passing CI, a strong
backtest, or completion of this plan does not authorize live trading.

## 16. What is fixed and what is not

Fixed: portfolio-level wealth objective; shared capital; new and existing
positions competing with cash; multi-horizon distributional forecasts;
hierarchical multidimensional state; PIT data and stable identity; independent
risk; canonical accounting; realistic execution; evidence-led promotion;
bounded AI.

Not fixed: any guaranteed annual return; permanent number of holdings;
fixed weights/sleeves/horizon buckets; exactly 212 predictors or 24 states;
exactly six live strategy families; mandatory BOCPD, Fixed-Share, DMA, HMM,
deep learning, or a particular solver; universal position/sector percentages;
or a vendor selected before licence/coverage review.

A small initial promoted mechanism set (roughly two to four) is a complexity
discipline, not a permanent research limit. Candidate families are not
validated profitable strategies.

## 17. Repository reality: current foundations and target gaps

| Area | Verified foundation on the branch | Remaining target gap |
|---|---|---|
| PIT data/identity | Bitemporal store, security-master revisions, instrument universe, raw EOD/provider structures, BSE local ingestion and coverage | Licensed real exchange samples, complete issuer/listing lineage, verified source availability, full canonical pipeline and caller migration |
| Market state | Four continuous axes for trend/breadth, volatility, dispersion/correlation, liquidity/surveillance with missingness/uncertainty | Hierarchical market/sector/instrument/event integration, causal cross-sectional normalization, live feeders, placeholder fixes, orchestrator integration |
| Discovery | Mechanism registry/specs, opportunity registry/dedup, momentum/reversal/rotation/volatility-timing/disclosure prototypes | Full family research, PIT events/fundamentals, durable trial evidence, source dedup, promotion proof |
| Forecast | DistributionalForecast contract with quantiles, duration, calibration/OOD/data-grade gates | No production PIT feature store or trained/calibrated forecasts feeding allocation; separate online predictor uses 1/5/20 sessions rather than contract grid |
| Optimisation | Existing orchestrator uses JointPortfolioOptimizer; separate scenario optimizer consumes calibrated forecasts and externally generated aligned scenarios | Active allocator is still greedy marginal scoring; scenario optimizer is research-only bounded coordinate/paired search; no production scenario generator or orchestrator wiring |
| Risk | Risk authority, exact quantity checks, pending-buy aggregation, mark-map and halt controls | Durable authorizations, full scenario/liquidity policy, venue constraints, production monitoring/recovery |
| Execution | Paper broker, next-session daily-bar proxy, fill processor, idempotent references, optional local SQLite event replay | Venue/session/settlement accuracy, calibrated impact/fees, production persistence and snapshots, external broker integration |
| Accounting/tax | Cash/FIFO lots, position-history and NAV foundations, bitemporal tax registry/calculator, demerger allocator, accepted-fill P&L projection | Real corporate-action source coverage, automated lot/position/NAV integration, reviewed tax law, canonical consumer migration, contract-note reconciliation |
| Research | Walk-forward/purging utilities, manifests, metrics, evidence and mechanism registries | Durable complete trial ledger, canonical end-to-end backtester, nested selection, multiple-testing evidence, sealed holdout and robust capacity/attribution |
| AI | News/LLM and filing/disclosure modules exist | Credential/provider hardening, source-span verification, schemas/provenance, forward-only capture, QUANT_ONLY proof and advisory boundary |
| Operations | CI and critical safety regressions; paper engine | Licensed real-feed monitoring, observability, recovery drills, incident response, prospective shadow/paper, security and licence sign-off |

Important integration truth: the active orchestrator uses the older greedy JointPortfolioOptimizer and does not feed calibrated DistributionalForecast objects into the scenario optimizer. Four continuous axes exist but are not the canonical hierarchical state used by orchestration. The forecast contract is not a forecasting service. The scenario optimizer is a separate prototype. These components do not make the end-to-end target architecture operational.

Legacy bucket/intelligence paths remain in the tree. They are quarantined by default in the normal path but should be migrated, clearly labelled, and retired only after callers and tests prove they are no longer needed.

## 18. Authority rule

When an old module, notebook, report, or experimental proposal conflicts with
this target design, target principles govern future design. A path is not
considered replaced until migration, compatibility boundaries, tests, and
evidence establish which implementation is authoritative.

This is the target architecture reference. The implementation plan and
evidence register state what exists, what remains, and what has been tested.
