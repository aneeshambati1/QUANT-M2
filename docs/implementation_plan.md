# QUANT-M2 completion plan

**Status:** approved for phased implementation on 16 December 2026; each phase remains gated by its acceptance criteria.  
**Repository review:** 19 December 2026.  
**Latest PR #6 code-tested head:** `8d85d54ba5279de96c65ad3652f8c84d9c5ee5db` — 2,104 full-suite / 95 critical tests passed in [run 50381396424](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50381396424). The subsequent documentation refresh at `246aad4d611530ffa766b6b7afc3692f1d8e917e` also passed 2,104 / 95 in [run 50381822836](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50381822836).  
**Follow-on engineering PR:** [#6](https://github.com/aneeshambati1/QUANT-M2/pull/6), current branch `build/quant-m2-completion-engineering-2026-12-18`, based on `build/historical-simulation-readiness`.  
**PR #6 latest code CI:** [50381822836](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50381822836), commit `246aad4d611530ffa766b6b7afc3692f1d8e917e` — **2,104 full-suite tests and 95 critical risk/execution tests passed**. PR #6 remains an unmerged draft child branch.  
**Main observed:** `fc4cb1fda7f7c025378dd2406484d53d583cd5dd`.

This plan turns the target architecture into an ordered programme. It separates
data, execution/accounting, forecasting, optimisation, research, AI, and
operations. It does not assume every existing module should be expanded;
some legacy paths should be retired after migration. The system remains
research/paper-only throughout this plan.


## 0.2 Follow-on engineering — PR #6 (18–19 December 2026)

PR #6 remains an open draft child of `build/historical-simulation-readiness`,
not a merge into `main`. Its current code/test head `8d85d54ba5279de96c65ad3652f8c84d9c5ee5db`
passed 2,104 full-suite tests and 95 critical risk/execution tests; the subsequent
documentation-only head also passed the same counts.

This follow-on adds:
- Independent gross/sector exposure and pending-buy/cash/buying-power checks
  at the risk authorization boundary, including fail-closed missing-mark handling.
- Pending buy-limit price recovery from immutable execution events, covered by
  SQLite journal restart tests.
- Current BSE UDiFF parsing and permission-gated explicit-session download.
- Permission-gated transactional PIT security-master CSV import, canonical
  exchange+ISIN identity enforcement, dated PIT universe export and batched PIT
  feature materialization.
- A SHA-256-inventoried state archive utility with SQLite-consistent backup,
  archive verification and restore into a new directory only.
- An Indian-market source catalogue, vendor shortlist and field-level RFQ.

These are code and workflow improvements, not a claim that licensed historical
market data has been acquired. The source coverage, quote/restriction archives,
benchmark TRI, reviewed tax/fee inputs, forecast calibration and strategy
profitability gates remain open. State archives are not encrypted by this tool
and are not broker-reconciled; restored paper state requires manual review.

## 0.3 CI compatibility and dependency-maintenance follow-up — 18–19 December 2026

A child engineering branch, `build/quant-m2-ci-compat-dependabot-2026-12-18`, is based on PR #6's inspected head. It adds:
- Full-suite CI coverage across Python 3.10, 3.11, 3.12 and 3.13, matching the package's declared `requires-python = ">=3.10"` range.
- A repository-wide `compileall` check before pytest on each compatibility-matrix leg, so syntax errors in modules not imported by tests are also caught.
- Pull-request CI triggers for development branches (`build/**`) as well as `main`, so stacked child PRs receive a PR-event check in addition to push-triggered CI.
- Weekly Dependabot updates for Python dependencies and GitHub Actions, with minor/patch Python updates grouped.

The synchronized PR #7 head `aeb9752952f2ec567e66d7f9908fe65632d45769` passed 2,112 tests on each of Python 3.10–3.13 plus 95 critical tests in [run 50382680684](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50382680684). The synchronized PR #8 documentation head `c397eba2b281361cdb97eafc3f9ad94decd78e6f` passed the same counts in [run 50382760107](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50382760107). PR #1's new early paper-workflow privacy guard passed 1,686 tests (1 skipped) and 87 critical tests in [run 50383082834](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50383082834). A Python-version failure must be fixed or the declared support range narrowed based on an explicit compatibility decision; it must not be hidden by silently excluding a failing version.

## 0.1 Current implementation snapshot — 19 December 2026

This is the current verified state, not a declaration that the target programme
is complete. The latest application-code head has a green full suite and
critical-safety suite. The green run is software regression evidence; it is
not evidence of real-data coverage, forecast calibration on a licensed
historical sample, strategy profitability or live readiness. Historical NAV now fails closed whenever its valuation
date differs from the ledger clock without explicit point-in-time position
quantities; paper, risk and daily-MTM paths pass current-session quantities.
Paper NAV never substitutes cash-only NAV after a valuation exception. Daily MTM rejects duplicate/backdated session valuations, and paper valuation marks cannot move backwards. Forecast
calibration is bound to a single model version and horizon, and market-state
percentile axes require at least 30 prior reference observations. Pending-sell reservation, fail-closed historical NAV quantities, effective-dated accruals, exchange-local fill-date conversion, strict order creation and broker-fill validation, EventStore-enforced submitted-state and chronological lifecycle transitions, strict paper-order/risk-boundary validation, orphan fill-override rejection, opening-snapshot date/history validation, unsettled-payable NAV reconciliation, read-only point-in-time cash projections, same-session return availability cutoffs (including exchange-timezone conversion and bundle parsing), validated market-state axis contracts, optimizer input validation, and first-paper-account preflight are included in this evidence. CI evidence applies to the exact code-tested commit
listed above. The current head also repairs opening-account snapshot validation
and rejects future exchange-session bars even when their fact effective clock is
incorrectly backdated.

| Workstream | Delivered in repository | Still required before promotion |
|---|---|---|
| Operator/runtime | Paper-only `quant-m2-paper` run/status/init/recovery CLI; strict versioned bundle and optional HTTPS provider-normalized endpoint; local order/fill journal and manifest; interrupted-session no-replay gate; explicit active-order cancellation on operator recovery; session reports; `quant-m2-state-backup` SHA-256 archive/verify/new-directory restore utility | Complete opening-account/broker reconciliation, separately encrypted off-host backup retention, scheduled backups, restore drills, durable storage beyond bounded Actions artifacts and production monitoring |
| EOD truth | Local `quant-m2-data` importer for operator-supplied NSE/BSE files; raw archive, stable identity resolution, date quarantine, coverage/run diagnostics; follow-on PR adds current BSE UDiFF parser/downloader, transactional permission-gated `ingest-security-master`, dated `export-pit-universe`, and `materialize-features-batch` | Licensed source rights, official complete session files, delisted/constituent coverage, corporate-action-adjusted history and verified public/ingestion timing |
| Market feeds | Provider boundary and strict freshness/order/heartbeat/reconnect guard; RSS adapter marked research-only | Licensed quote-grade NSE/BSE market-data provider, exchange timestamps, live feed integration, delivery/surveillance/corporate-action feeds |
| Accounting/risk | Independent hard RiskAuthority; follow-on PR independently rechecks gross/sector exposure and pending commitments, recovers pending limit prices from immutable events and rejects unmarked pending buys; paper order/fill revalidation; optional local event journal; historical position replay can feed NAV through verified PositionHistory; immutable per-session market marks are journaled and restart NAV reconstruction is tested | Complete opening-account/cash/position/action snapshots, durable corporate-action replay, professional tax/fee policy and broker reconciliation, hosted production persistence, encrypted backup retention, restore/reconciliation validation |
| State/discovery | Four continuous market-state axes and mechanism/opportunity provenance contracts; legacy execution loop quarantined; deterministic point-in-time adjusted-bar features now materialise into the bitemporal PIT feature store | State-to-forecast integration, verified production PIT adjusted-price source and coverage, durable trial/opportunity registry and measured mechanism promotion |
| Forecasts | Versioned distributional forecast contract, calibration/OOD gates, chronological diagnostics, source-attributed PIT feature store/feature-engineering pipeline, and a research-only ridge point baseline trained only on matured labels | The ridge baseline is not a DistributionalForecast, has no quantile/expected-shortfall outputs or approved OOF calibration, is forcibly allocation-ineligible and is not connected to paper. Need licensed verified feature/label feed, maturity-aware label builder, chronological OOF distributional models/calibration, horizon-specific evidence and a versioned forecast registry. |
| Scenarios/optimiser | PIT moving-block bootstrap foundation and shared-capital expected-log-wealth/CVaR prototype; paper runtime uses its targets; paper caps derive only from active hard RiskAuthority limits; no fixed target stock count | Validate dependence/tails on holdouts, stronger solver/convergence/stability tests, production-calibrated forecasts/scenarios, full pending-order/settlement/lot-tax integration |
| Research/governance | Walk-forward/purging; local append-only SQLite trial ledger; PSR/DSR; CSCV PBO; Hansen SPA stationary-bootstrap diagnostic | Full nested-selection and frozen trial-promotion integration, sealed holdout, Ex-Top-k attribution, dependence-robust empirical validation and prospective paper record |
| AI | Provider credentials protected from URL leakage; bounded retry/circuit breaker/cache/response size; sentiment range validation; advisory-only | Prompt/model/training provenance, source/quote verification, cost budgets, strict QUANT_ONLY fallback and auditable downstream influence |

**Hard boundary:** no real-money order path exists or is enabled. Explicit-session
NSE/BSE public-report downloaders exist, but there is no complete automatic
all-universe data-acquisition service or licensed trained forecast service. Local-file
ingestion and a paper CLI do not turn unverified data into production-grade
evidence. Missing evidence must remain ineligible, not be filled with synthetic
prices, default forecasts or optimistic provenance.

## 1. Dependency order

The central dependency chain is:

    Architecture and contracts
        -> PIT data and security identity
        -> canonical position/accounting/execution state
        -> market state and opportunity definitions
        -> calibrated multi-horizon forecasts
        -> joint scenario generator
        -> shared-capital optimiser
        -> orchestrator + risk + execution integration
        -> canonical portfolio backtest and research promotion
        -> prospective shadow/paper
        -> separate live-readiness decision

Licensing/source selection, accounting policy research, research protocol,
and bounded AI hardening can proceed in parallel when they do not make
unverified assumptions about other workstreams.

## 2. Workstreams

| Workstream | Responsibility | Dependencies / parallelism |
|---|---|---|
| A. Data and truth | Source permissions, raw archive, PIT facts, identity, universe, calendar, coverage | Starts immediately; later features require this |
| B. Accounting/risk/execution | Event history, cash/lots, settlement, corporate actions, NAV, risk, paper fills | Design in parallel with A; integration needs canonical IDs |
| C. State and discovery | Hierarchical state, mechanism definitions, opportunity research | Begins with data contracts; real validation needs A |
| D. Forecasting/scenarios | PIT features, horizon models, calibration, joint scenarios | Requires usable A and C contracts |
| E. Portfolio optimisation | Shared-capital decisions and stability | Requires D |
| F. Research governance | Backtests, trial registry, statistical validation, attribution | Cross-cutting from Phase 0; promotion gates mature in Phase 9 |
| G. AI intelligence | Filing/news extraction and source verification | Can harden in parallel; quantitative use requires A |
| H. Operations | Monitoring, recovery, security, incident response, paper process | Starts with observability; full gate is late |

## 3. Phased implementation plan

### Phase 0 — Architecture, source reconciliation, scope freeze

Purpose: define one authority before adding more code.

Deliver:
- Approve the target architecture in docs/architecture/target_architecture.md.
- Approve this plan, non-goals, and definitions of research, backtest, shadow,
  paper, and live.
- Inventory every relevant module as canonical, experimental, legacy/quarantined,
  or retire-after-migration.
- Define canonical identities for issuer, economic security, exchange listing,
  order, fill, tax lot, corporate action, forecast, scenario set, portfolio
  decision, and experiment.
- Define event/data time semantics, units, decimal conventions, timezone,
  sessions, and immutable version identifiers.
- Publish interface contracts between truth, feature store, state, discovery,
  forecast, scenarios, optimiser, risk, execution, accounting, and research.
- Establish a single versioned policy/configuration source.
- Convert return aspirations into research questions, not hard-coded targets.

Acceptance:
- Every component has one role and owner.
- No two modules claim final allocation, risk, execution, or tax authority.
- Every interface defines identity, cutoff, version, missingness, provenance,
  and failure behaviour.
- Uncalibrated heuristic scores cannot enter normal new-BUY allocation.
- Architecture and plan are explicitly approved before implementation resumes.

### Phase 1 — Data permissions, source registry, canonical PIT truth

Purpose: ensure every model sees correct historical information and a valid
universe.

Deliver:
- Source register: owner, licence/terms, permitted use, update cadence,
  historical depth, known gaps, and operational owner.
- Immutable raw archives and parser/schema versioning for NSE/BSE files.
- Canonical records with effective, public-availability, and system-ingestion
  clocks.
- Full identity model: issuer, economic security/share class, ISIN, venue
  listing, symbol/series, and time-valid lineage.
- Exchange-specific calendars, sessions, suspensions, holidays, tick/lot
  metadata, and historical settlement/market rules.
- PIT security-master and universe queries covering delisted/failed securities.
- Canonical instrument/listing APIs; no ticker-derived or process-random IDs.
- Coverage and data-quality reports by source, table, instrument, and session.
- Raw preservation before strategy eligibility; migrate/quarantine
  symbol-keyed historical paths.

Acceptance:
- Historical queries are invariant to later facts and revisions.
- Effective/public/ingestion clocks are separately tested.
- Renames, ISIN changes, dual listings, delistings, restrictions, and successor
  lineage have fixtures.
- Missing prices are not invented as zeros; unresolved identities stay unresolved.
- Real permitted sample files parse and persist with provenance.
- Survivorship, universe coverage, and unresolved identity diagnostics are visible.

### Phase 2 — Canonical event, accounting, risk, and execution foundation

Purpose: establish trustworthy cash, holdings, orders, and fills before
optimising capital.

Deliver:
- Event schema/journal for orders, authorisations, broker acknowledgements,
  fills, cancels, settlements, and corrections.
- Durable handler-delivery/recovery state; at-least-once processing with
  idempotent ledger projections and explicit failures.
- Choose and validate persistence deployment, locking, backup, restore, and
  writer model. Current optional SQLite is local research infrastructure.
- Deterministically rebuild order/accounting projections from immutable history.
- Persist risk authorizations, vetoes, exact quantities, versions, and expiry.
- Consolidate cash, tax lots, disposals, fees, settlement, P&L, and NAV.
- Connect corporate actions to share quantities, lot basis, and price conventions.
- Verify position-history and NAV coverage rather than relying on unchecked
  operator attestation.
- Add primary-source fee schedules and broker contract-note reconciliation.
- Replace weekend-only settlement approximations with historically correct
  venue/segment/instrument rules and calendars.
- Improve paper execution for next-session/explicit timestamps, participation,
  spread, impact, partial fills, bands, circuits, and surveillance.
- Keep all real-money adapters absent or disabled.

Acceptance:
- Restart/replay produces identical order state, cash, quantities, lots,
  disposals, and NAV.
- Duplicate delivery creates no duplicate economic effect; conflicting
  payloads fail closed.
- Critical handler failures block unsafe continuation and recover by replay.
- Every fill reconciles to prices, quantities, fees, cash, and lot movements.
- Corporate-action examples reconcile to primary-source cases.
- Historical NAV fails closed on incomplete price/position/action coverage.
- Tax reference cases pass independent legal/accounting review.

### Phase 3 — Hierarchical market state and change detection

Purpose: create causal context without a one-label allocation controller.

Deliver:
- State snapshots for market, sector/industry, cross-section, instrument,
  and event.
- Continuous axes for trend/breadth, volatility/stress, dispersion,
  correlation/crowding, leadership, opportunity density, liquidity,
  surveillance, event context, and novelty.
- Causal rolling normalisation and historical reference distributions.
- Missingness, source grade, quality, coverage, and uncertainty.
- Correct placeholder/neutral values and incomplete cross-sectional calculations.
- PIT sector/industry mapping.
- BOCPD as one candidate benchmarked against simpler causal detectors.
- Explicit interfaces to forecast conditioning, scenarios, and risk stress.

Acceptance:
- Future facts cannot change historical state.
- Missing feeds never become neutral/healthy defaults.
- Change detectors have measured false alarms and detection delay.
- State remains descriptive/contextual, not a forced buy/sell/cash controller.

### Phase 4 — Opportunity and mechanism research system

Purpose: generate strong, testable theses for forecast evaluation.

Deliver:
- Make mechanism and evidence registries durable and versioned, including
  rejected and failed trials.
- Standard mechanism specification: hypothesis, counterparty, PIT data,
  horizon, costs, capacity, entry/continuation/invalidation, bear case,
  and falsification plan.
- Causal-source deduplication so related signals do not count as independent.
- Audit existing momentum, reversal, rotation, volatility-timing, and
  disclosure-flow modules.
- Research candidate families: residual momentum; compression/breakout with
  participation evidence; earnings/events/PEAD; reversal/overreaction;
  sector rotation; quality/value/growth inflection.
- Promote only a small evidence-approved active set initially; keep additional
  ideas in research.
- Separate discovery scores from forecasted return and allocation utility.

Acceptance:
- Every candidate has stable identity, timestamp, source, mechanism version,
  and data snapshot.
- Required inputs are PIT and at the required source grade.
- Overlapping theses are linked and not double-counted.
- Mechanisms can be rejected, suspended, or retired with a reason.
- No mechanism is labelled profitable from in-sample or synthetic evidence.

### Phase 5 — PIT feature store and calibrated distributional forecasts

Purpose: replace heuristic ranking with calibrated per-security distributions.

Deliver:
- PIT feature definitions and materialisation with source, availability,
  feature version, and snapshot lineage.
- Chronological labels with maturity, purging, and embargo.
- Versioned forecast service conforming to DistributionalForecast.
- Start with interpretable regularised baselines. Add quantile, probability,
  duration/survival, and volatility models only when justified.
- Rationalise horizon grid against short-primary, five-to-seven-month middle,
  one-year long, and eighteen-month maximum intent. Current 21/63/126/189/252/378
  ladder is a proposal; 189 sessions is approximately nine months.
- OOF calibration, quantile coverage, expected-shortfall tests, OOD monitoring,
  conformal interval evaluation, and invalidation triggers.
- Forecast registry with model/training/data/calibration snapshots.
- Controlled model update and release process.

Acceptance:
- No forecast uses later-published or later-ingested facts.
- Labels are not used before the outcome window fully matures.
- Every production horizon has actual OOF evidence and calibration diagnostics.
- Under-calibrated or OOD forecasts fail closed.
- Forecasts reproduce from their model/feature snapshots.
- Incremental value is compared with naïve and mechanism baselines.

### Phase 6 — Joint scenario generator

Purpose: turn individual forecast distributions into coherent portfolio outcomes.

Deliver:
- Versioned scenario API with cutoff, horizon, provenance, probability weights,
  deterministic seed, and input snapshot.
- Aligned scenarios for every incumbent, challenger, cash, and relevant factor.
- Preserve correlation, factor/sector exposures, tail co-movement, volatility
  clusters, idiosyncratic events, and uncertainty.
- Condition scenarios on state without leaking post-cutoff facts.
- Compare block bootstrap, factor/residual-conditioned, and dependence models.
- Calibrate both marginal and joint behaviour and include stress scenarios.

Acceptance:
- Probability and units reconcile.
- Missing candidate returns are not silently set to zero.
- Marginal and dependence properties are tested on chronological holdouts.
- Tail events and regime/correlation shifts are stressed.
- Generator is reproducible and independent of optimiser tuning.

### Phase 7 — Production-grade shared-capital optimiser

Purpose: convert forecast/scenario evidence into a complete target portfolio.

Deliver:
- Replace greedy marginal ranking as canonical allocator; keep it as a baseline.
- Use scenario optimizer prototype only as a research starting point.
- Jointly evaluate incumbents, challengers, pending orders, cash, buys, adds,
  holds, trims, exits, and replacements.
- Reforecast incumbents and eliminate sunk-cost preferences.
- Optimise expected compounded wealth across common planning windows, with
  explicit downside/shortfall constraints.
- Include lot-specific tax, transaction costs, spread, impact, settlement,
  liquidity, and capital occupation exactly once.
- Add uncertainty-aware trade/no-trade regions to avoid unstable churn.
- Make breadth dynamic, subject to external approved hard risk policies.
- Return target portfolio, proposed deltas, reasons, objective decomposition,
  binding constraints, alternatives, and stability diagnostics.
- Never submit orders or authorize risk.

Acceptance:
- Existing positions, candidates, and cash compete in one solve.
- Cash-only, all-incumbent, entry, replacement, trim, and infeasible cases pass.
- Costs are not omitted or double-counted.
- Diversification-dependent joint entries are discoverable.
- Stability is tested across starts, perturbations, and small exact cases.
- No fixed horizon sleeves, target stock counts, or forced deployment.
- Risk limits remain external and cannot be relaxed by optimiser.

### Phase 8 — Canonical orchestration and end-to-end backtest

Purpose: make validated components behave as one system.

Deliver:
- Orchestrator consumes PIT universe, state, mechanism outputs, calibrated
  forecasts, joint scenarios, and shared-capital targets.
- Remove heuristic scores and legacy greedy decisions from normal allocation.
- Merge separate adaptive exits into the portfolio-wide target decision.
- Convert target deltas to orders only after exact risk authorization.
- Link decision, event, accounting, tax, NAV, and outcome records.
- Retire fixed-bucket legacy paths after caller migration and proof.
- Build one canonical backtester with the same economic interfaces as paper.

Acceptance:
- Replay from source snapshot to forecast, scenarios, target, risk decision,
  order, fill, ledger, NAV, and attribution is reproducible.
- No component bypasses the authority chain.
- Partial fills, failed handlers, and restarts reconcile.
- Historical and paper differences are explicit and versioned.

### Phase 9 — Research laboratory and promotion

Purpose: test whether the system adds durable economic value.

Deliver:
- Durable hypothesis/trial registry including failures and abandoned trials.
- Nested chronological selection and label-aware purge/embargo.
- Baselines, ablations, placebo/null tests, parameter perturbation.
- DSR, PBO, SPA/MCS, block bootstrap, e-values where assumptions fit.
- Ex-Top-1/5/10 and mechanism/horizon/state/sector/stock/execution/tax attribution.
- Capacity, liquidity, spread, impact, turnover, fee, and tax stress.
- Freeze selection before creating a genuinely sealed holdout.
- Mark 2024–2026 as development-exposed if it influenced design.
- Formal promotion, suspension, rollback, and retirement gates.

Acceptance:
- Every claim links to code/data/config/model/scenario hashes and trial count.
- Net results include costs, fees, and tax assumptions.
- No random time-series split or post-cutoff facts.
- Robustness across subperiods, instruments, sectors, states, and capacity.
- Sealed holdout used under documented controls.
- Statistical tests support claims but never guarantee future return.

### Phase 10 — Bounded AI research assistant

Purpose: use unstructured information without weakening quantitative authority.

Deliver:
- Secure provider boundary, header-based credentials, redaction, timeouts,
  retries, circuit breakers, cache, rate/cost limits.
- Filing/news/transcript archive with publication and ingestion times.
- Typed extraction with source spans, entity resolution, provenance, and conflict
  handling.
- Forward-only event/governance extraction.
- Quantitative verification before claims affect forecast/scenario context.
- QUANT_ONLY mode when providers are unavailable.

Acceptance:
- No secret leakage in URLs, logs, prompts, or stored output.
- Every material claim maps to an eligible source span.
- Contradictory/unverified claims are quarantined.
- AI cannot set weights, quantities, or risk permission.

### Phase 11 — Prospective shadow and paper

Purpose: collect genuine forward evidence for the integrated chain.

Deliver:
- Operate on licensed real feeds with recorded availability times.
- Shadow decisions first; compare targets and hypothetical fills with no orders.
- Start prospective paper after event, accounting, fee, and data gates pass.
- Monitor stale/missing feeds, universe, restrictions, orders, fills, costs,
  taxes, NAV, risk, uptime, and latency.
- Run restart/replay, failed-delivery, outage, circuit, partial-fill, and
  kill-switch drills.
- Reconcile broker notes where available.

Acceptance:
- Pre-registered duration and coverage are complete.
- No unexplained cash, position, tax-lot, fee, or NAV discrepancy.
- Recovery/incident drills pass.
- Forward forecast/scenario calibration remains acceptable.
- Source licences and operational ownership are documented.
- No live capital is used.

### Phase 12 — Independent readiness review

This is a review, not automatic deployment.

Require complete PIT/licensing coverage; reviewed tax/accounting; reconciled
contract notes; production-appropriate durable persistence and restore;
validated forecasts, scenarios, and optimizer; sealed/forward evidence;
independent risk approval; cybersecurity, broker, venue, compliance, and
operational signoff; and prospective paper history.

Only an explicit separate authorization may start a live broker integration
design. Passing tests or completing this plan does not authorize live trading.

## 4. Cross-phase definition of done

Every feature needs a written requirement/hypothesis, named module boundary,
stable IDs/timestamps/units/versions/provenance, explicit missing/failure
behaviour, relevant unit/integration/replay/adversarial tests, CI evidence for
the exact commit, honest evidence limitations, and a migration/retirement
plan for replaced paths.

Every empirical claim needs a preregistered metric/window, baseline and
falsification rule, PIT chronological evaluation, costs/taxes/liquidity/
capacity assumptions, complete trial history, and an uncertainty statement.

## 5. Decisions to settle before the relevant phase

1. Horizon mapping: short-term boundary, exact five-to-seven-month mapping,
   and whether to retain 189-session intermediate forecasts.
2. Identity: canonical ISIN/economic-security and venue-listing model for dual
   NSE/BSE listings and their shared risk/tax identity.
3. Data sources: licence, historical depth, correction availability, and
   coverage required for each data family.
4. Initial promoted mechanisms: which few pass audit and baseline evidence.
5. Risk policy: mandate hard limits, concentration, liquidity, stress budgets,
   and approval process.
6. Scenario method: common horizons, dependence representation, tail treatment,
   generator candidates, and calibration requirements.
7. Portfolio objective: planning window, cash benchmark, downside constraints,
   tax treatment, and turnover deadband.
8. Persistence: local research journal versus production storage, writer model,
   backup/restore and disaster recovery.
9. Holdout: identify genuinely unused data after design freeze.
10. AI scope: sources, providers, cost/security controls, and necessity for
    initial viable quantitative system (AI is not a prerequisite for allocation).

## 6. Recommended execution order

1. Approve architecture and Phase-0 contracts.
2. Run Data/Identity and Accounting/Risk/Execution streams in parallel after
   agreeing stable identifiers and event contracts.
3. Finish usable PIT data and canonical accounting/risk state before training.
4. Connect hierarchical state and a small evidence-approved opportunity set.
5. Train/calibrate forecasts before capital allocation.
6. Build/validate joint scenarios before promoting an optimiser.
7. Integrate optimizer through risk, execution, and accounting in one backtester.
8. Complete research promotion gates before forward paper.
9. Build AI as an advisory subsystem, not an allocation dependency.
10. Run shadow, then prospective paper, then stop for independent review.

Architecture and plan are approved for phased implementation. Approval does
not waive per-phase acceptance criteria, independent evidence review, or the
separate prohibition on live execution without a later explicit authorization.
