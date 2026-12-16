# QUANT-M2 institutional build roadmap

This roadmap is a delivery plan, not a claim that the listed capabilities already exist. Every stage has a code deliverable, an integration deliverable, and an acceptance gate. Complexity is added only after earlier correctness gates pass.

## Operating rules

1. **Research first, paper next, live last.** No live broker adapter or real-money execution is enabled by this plan. Paper evidence must be prospective and operationally monitored before any live integration is considered.
2. **Risk authorizes; execution enforces.** Alpha proposes, portfolio allocates, risk grants or rejects permission, execution accepts only the exact authorized quantity, and accounting records fills.
3. **Accounting owns wealth.** Lots, cash, settlement, charges, tax, and NAV must reconcile from a single event history.
4. **Point-in-time truth is mandatory.** Every decision is reproducible from data actually available at its decision cutoff. Unknown is not zero.
5. **AI is bounded.** AI may extract source-grounded thesis features and governance flags. It cannot set weights, approve orders, select size, or bypass risk.
6. **No performance claims without evidence.** Synthetic simulations are structural tests, not profitability evidence.

## Delivery sequence

### Stage 0 — Branch safety and baseline
- Keep `main` unchanged while implementing and reviewing changes on `build/institutional-readiness`.
- Add CI for critical safety regressions and the full test suite.
- Repair the reported indentation defect in `tests/integration/test_batch1a_ingest_pit.py`.
- Record the exact head SHA, full-suite results, known baseline failures, and evidence status for every release.
- Do not merge while critical safety CI is red.

**Gate:** fresh checkout can install and collect tests; safety CI passes; remaining full-suite failures are itemized and attributable.

### Stage 1B — Complete identity, security master, and calendar foundation
The handoff says this work was written in a Colab cell, but the files were absent from the verified `main` tree. The original cell was not available in this repository session. Recreate/recover the implementation as source-controlled Python rather than treating uncommitted notebook state as delivered.

- `truth/exchange_calendar.py`: exchange-specific trading days, explicit holiday source/grade, injected closures, and no unverified holiday claims.
- `truth/pit_security_master.py`: issuer/security separation; point-in-time symbol, ISIN, exchange, listing/delisting, and lineage history.
- `truth/universe_instrument.py`: instrument-keyed eligible universe and trading-session windows with availability cutoffs.
- `pit_store.py`: ingestion-run registry and schema/version tracking, with persistent DuckDB tests.
- Tests for rename, ISIN change, delisting, predecessor/successor lineage, holidays, weekends, availability cutoffs, and future-revision invariance.

**Gate:** PIT identity and universe queries remain unchanged when later or corrupted information is appended; real issuer/security lineage fixtures pass.

### Stage 1C — Canonical data pipeline
- Rewire `historical_pipeline.py` to `NSEIngestionEngine`, `PersistentPITStore`, `PITSecurityMaster`, and the canonical instrument universe.
- Make adjusted prices consume raw EOD facts plus point-in-time corporate actions.
- Align BSE parsing to the NSE parser contract and verify against actual samples.
- Add a verified holiday-file loader and coverage/quality report by table, date range, and source grade.
- Wire surveillance, delivery, corporate-actions, filing, and constituent history feeders only when sources and permitted usage are documented.
- Consolidate raw archives; retire duplicate/symbol-keyed ingestion paths after callers migrate.
- Replace remaining process-random `hash(symbol)` IDs with canonical instrument identity.
- Add missing package exports, current architecture documentation, one source of configuration truth, evidence register, and CI.

**Gate:** real NSE legacy/UDiFF and BSE sample files are ingested with provenance; dates, series, corrections, identity, and quarantine behavior are verified; full-pipeline historical decision hash is invariant to future data.

### Stage 2 — Accounting, risk, and execution safety
- Add immutable position history and true positions-as-of corporate-action-aware reconstruction.
- Build effective-dated tax policy selection by transaction date; verify statutory rates and holding-period interpretation from primary legal sources.
- Add rights, merger, demerger, bonus, split, and successor-lot transforms with cost allocation and durable deduplication.
- Make NAV reconcile from historical cash, positions, liabilities, charges, and tax.
- Enforce authorize-before-submit and the exact approved quantity at the execution boundary.
- Aggregate all active pending buys in risk exposure.
- Use an explicit per-security mark map and fail closed when NAV marks are incomplete.
- Add emergency risk-reducing exits while halted, without opening new risk.
- Freeze and persist risk authorization/veto decisions; revalidate when order-relevant state changes.
- Rebuild paper execution around next-session tradability, supplied open/VWAP or clearly labelled OHLC proxy, participation, spreads, impact, partial fills, bands, circuits, surveillance, and deterministic replay.
- Replace placeholder fees with an effective-dated, source-verified statutory charge schedule and contract-note reconciliation.
- Consolidate tax/P&L calculation paths; quarantine or retire the legacy backtester until its rates, annual thresholds, and zero-trade behavior are corrected.
- Quarantine the legacy fixed-bucket live loop from canonical portfolio decisions.

**Gate:** clipped orders cannot fill above approved size; veto means zero fills; identical event histories produce identical lots/cash/NAV; fills reconcile with itemized charges; restart/replay is deterministic.

### Stage 3 — Continuous market state
- Implement versioned continuous axes for trend breadth, volatility stress, cross-sectional dispersion/correlation, and liquidity/surveillance.
- Add causal rolling normalization, missing-data quality, uncertainty, transitions, hysteresis, and out-of-distribution diagnostics.
- Connect cross-sectional features to the canonical orchestrator.
- Remove hard-coded state percentiles and regime-label-to-cash switches. Any taxonomy remains diagnostic, not a controller.

**Gate:** all state values are causal, reproducible, explainable, and promote only when they improve out-of-sample net outcomes or downside control.

### Stage 4 — Universe-wide alpha and distributional forecasts
- Build a PIT feature store and scheduled scanner over the full eligible NSE/BSE universe.
- Retain multiple mechanisms as features of one security thesis; deduplicate overlapping claims on capital.
- Add a versioned `DistributionalForecast` contract for 21/63/126/189/252/378 trading-session horizons.
- Start with regularized linear baselines; then only add shallow quantile models, volatility forecasts, and duration/survival models when OOF evidence supports them.
- Add chronological out-of-fold calibration, conformal intervals, uncertainty/tail shrinkage, and explicit invalidation triggers.
- Add residual momentum, sector-aware quality/QARP/governance, and PEAD only when genuinely PIT fundamental vintages exist.
- Remove raw heuristic `estimated_edge` from allocation eligibility.

**Gate:** no fabricated feature values; horizon-specific calibration and coverage reports; overlapping labels are purged/embargoed; uncalibrated forecasts cannot enter allocation.

### Stage 5 — Joint shared-capital portfolio engine
- Replace the current greedy ranker as the canonical optimizer while preserving it as a labelled benchmark.
- Jointly evaluate incumbents, adds, trims, exits, new candidates, challengers, and cash.
- Reforecast incumbents; no sunk-cost or incumbent-favoritism rules.
- Use calibrated return scenarios, shrunk covariance, factor and block-bootstrap stress, and a pre-registered expected-log-wealth objective with explicit downside/CVaR constraints.
- Put costs, spread, impact, settlement, and tax-lot switching inside the wealth path exactly once.
- Price capital occupation over common planning horizons and model reinvestment timing/uncertainty.
- Make breadth an output, not a fixed holding count; cash wins when no candidate clears the hurdle.
- Produce immutable targets/actions and proposed orders only. Independent risk authority remains the final gate.

**Gate:** synthetic fixtures prove cash can win, correlations matter, challengers can replace incumbents after true switching costs, uncertainty reduces size, and a risk veto yields zero fills.

### Stage 6 — Research laboratory and promotion evidence
- Establish one canonical portfolio backtester using PIT data and Stage-2 execution.
- Consolidate purge/embargo implementation; add nested selection and a complete trial ledger including failed experiments.
- Add DSR, PBO, SPA, block bootstrap, parameter perturbation, ablations, capacity/cost stress, and attribution including Ex-Top-1/5/10.
- Treat development-exposed history as development data; freeze selection, hash a new sealed holdout, and use prospective paper results as forward validation.
- Wire mechanism promotion/suspension/retirement to evidence, not manual preference.

**Gate:** all reported results are net of realistic costs/taxes, survivorship/PIT-safe, and robust to subperiods, capacity, and selection-bias tests.

### Stage 7 — Bounded AI intelligence
- Move provider credentials to headers; redact secrets; verify model IDs and add strict schemas, timeouts, retries, circuit breakers, caching, and spend limits.
- Store model/prompt/source provenance.
- Verify extracted claims against source spans before producing typed event records.
- Add forward-only filing capture, Reg-30 classification, governance alerts, and concall comparisons.
- Prove QUANT_ONLY operation when all AI providers are unavailable.

**Gate:** no credentials leak in URLs/logs; unverified quotes are quarantined; AI never controls orders, weights, or risk permission.

### Stage 8 — Prospective paper and shadow operations
- Run on real forward data with captured availability timestamps and documented source permissions.
- Monitor missing/stale data, broker-neutral execution behavior, partial fills, circuits/surveillance, reconciliation, tax lots, uptime, and latency.
- Import broker contract notes and compare actual fills/costs with the simulator.
- Define incident response, kill switches, restart/replay drills, and operational sign-off.

**Gate:** sustained prospective evidence, clean reconciliations, source/licence clearance, and completed operational drills. Only after these gates may a separate live broker integration be designed and explicitly authorized.

## Parallel operator-dependent data track

- Verify NSE/BSE data licences and terms before automated downloads.
- Select and document delivery, corporate-action, surveillance/ASM/GSM/ESM/band, holiday, index-constituent, shareholding, macro, and fundamental sources.
- Keep adapters source-neutral until a vendor or official source is selected.
- Do not describe an unverified source or calendar as production-grade.

## Current defect register

| ID | Current state on this branch |
|---|---|
| D1 clipped quantity | **Patched:** clipped requests are cancelled/recreated at approved size; replacement is re-authorized; fills require a submitted authorized order. Safety CI passed on a recent branch run. |
| D2 `hash()` identifiers | Open in discovery families and legacy/live-loop/simulation paths. |
| D3 historical position quantities | Open. |
| D4 cash-only current NAV | **Partially patched:** current NAV uses latest explicit marks and fails closed if holdings are unmarked; historical positions-as-of NAV remains open. |
| D5 legacy backtest tax rates | Open. |
| D6 undeclared DuckDB dependency | Reported fixed in main. |
| D7 disconnected foundation | Partial; PIT store connected, other feeders remain. |
| D8 legacy symbol-keyed ingestion | Open; retire in Stage 1C. |
| D9 legacy universe look-ahead | Open; retire in Stage 1C. |
| D10 same-day fills/fabricated inputs | **Partially patched:** next-supplied-session eligibility, explicit volume/volatility, and stored limit price. Opening/VWAP execution and market constraints remain open. |
| D11 pending-buy stub | **Patched on this branch:** active pending buys are aggregated, excluding the order currently checked. |
| D12 risk NAV marks | **Patched on this branch:** supplied per-security marks; incomplete valuation fails closed. |
| D13 halted risk-reducing exits | Open. |
| D14 greedy optimizer | Open; replace in Stage 5. |
| D15 fixed 55/30/15 buckets | Open; quarantine legacy loop in Stage 2. |
| D16 incomplete state axes | Open; Stage 3. |
| D17 parser correctness | Reported fixed in main. |
| D18 ingestion persistence | Reported fixed in main. |
| D19 legacy bi-temporal facade | Canonical replacement exists; caller migration remains open. |
| D20 Gemini key in URL | Open; Stage 7. |
| D21 uncalibrated edge to optimizer | Open; Stage 4. |
| D22 multiple tax paths | Partial; consolidate in Stage 2. |
| D23 simulator RNG/defaults/fees | **Partially patched:** deterministic default RNG and no fabricated volume/volatility. Itemized statutory fees and seeded replay proof remain open. |
| D24 ResourceWarnings | Open. |
| D25 package/docs/config hygiene | Partial; CI and evidence register added; remaining cleanup open. |
| D26 calendar windows/ISIN checksum | Reported fixed in main; verified holiday/calendar coverage still outstanding. |
| D27 zero-trade legacy backtester | Open; fix or retire in Stage 2/6. |

## Explicitly out of scope until evidence warrants it

- Fixed strategy sleeves, forced investment, fixed breadth, or regime-label-driven cash percentages.
- One bot per regime or per mechanism.
- LLM-set weights, LLM authorization, or opaque model probabilities.
- Deep models without out-of-sample calibration evidence.
- Live execution before prospective paper and operational gates pass.
