# QUANT-M2 institutional build roadmap

This roadmap is a delivery plan, not a claim that the listed capabilities already exist. Every stage has a code deliverable, an integration deliverable, and an acceptance gate. Complexity is added only after earlier correctness gates pass.

## Operating rules

1. **Research first, paper next, live last.** No live broker adapter or real-money execution is enabled by this plan. Paper evidence must be prospective and operationally monitored before any live integration is considered.
2. **Risk authorizes; execution enforces.** Alpha proposes, portfolio allocates, risk grants or rejects permission, execution accepts only the exact authorized quantity, and accounting records fills.
3. **Accounting owns wealth.** Lots, cash, settlement, charges, tax, and NAV must reconcile from a single event history.
4. **Point-in-time truth is mandatory.** Every decision is reproducible from data actually available at its decision cutoff. Unknown is not zero.
5. **AI is bounded.** AI may extract source-grounded thesis features and governance flags. It cannot set weights, approve orders, select size, or bypass risk.
6. **No performance claims without evidence.** Synthetic simulations are structural tests, not profitability evidence.

## Architecture references

- Canonical target design: [docs/architecture/target_architecture.md](architecture/target_architecture.md).
- Proposed phased completion plan: [docs/implementation_plan.md](implementation_plan.md).
- These are target-state documents, not implementation claims. The evidence register remains authoritative for tested repository capabilities.

## Delivery status at 2026-12-17

Latest code-tested head: `954cc1ff4f42decf9f98ab410ca70556a0d36a4a`. GitHub Actions push run [`50101179968`](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50101179968) and pull-request run [`50101198574`](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50101198574): **1,654 passed, 1 skipped**; critical risk/execution job **87 passed**. This head includes bitemporal PIT feature-store integration, source-attributed adjusted-bar feature engineering with future-session cutoff protection, chronological forecast-calibration diagnostics, immutable market-mark persistence/restart NAV reconstruction, guarded failed-session recovery, repaired opening-account snapshot validation, and a research-only matured-label ridge point baseline that is forcibly allocation-ineligible. `main` remains protected at `fc4cb1fda7f7c025378dd2406484d53d583cd5dd`. Additional verified fixes include point-in-time cash transaction visibility, economically correct split/bonus price and quantity factors across all corporate-action models, announcement-date-gated historical price adjustment, future-window rejection, and promotion-evidence digest coverage of metrics and policy, append-only single-use sealed-holdout reconciliation against the trial ledger, full-sample Ex-Top-K attribution checks, walk-forward fail-closed split/calendar validation, strict forecast contracts that require verified PIT data for allocation eligibility, horizon/model-matched chronological calibration provenance, 30-observation minimum reference histories for market-state percentiles, and historical NAV fail-closed quantity evidence with explicit current-session position maps for paper/risk/MTM consumers. Paper NAV no longer falls back to cash-only value after valuation failure; daily MTM dates are strictly increasing/unique, and paper valuation marks cannot move backward.

| Stage | Current delivery state |
|---|---|
| 0 — branch safety and CI | **Implemented and CI-verified.** Separate working branch; safety and full-suite CI; original test indentation artifact fixed. |
| 1B — identity/calendar | **Implemented and CI-verified structurally.** PIT security master, issuer/instrument separation, exchange calendar, session windows, listing seasoning, ingestion-run registry. Real issuer/holiday data not yet loaded. |
| 1C — canonical data | **Partial.** Canonical raw EOD query, coverage report, local BSE archive/parse/quarantine/store path, source attribution, NSE directory ingest, bitemporal feature store and adjusted-bar feature materialisation. Legacy historical pipeline remains compatibility-only; licensed real NSE/BSE samples, verified adjusted-price/corporate-action conventions, verified listing events and production feeders are still missing. |
| 2 — accounting/risk/execution | **Partial, with additional tax-lot corporate-action controls delivered.** Includes exact order authorization/fill checks, strict OrderManager order/fill input validation, PIT security master, position-history/NAV quantity foundations, bitemporal policy tax with residual-only loss carry-forward, immutable market-mark snapshots and tested restart NAV reconstruction. Corporate-action timeline selects the latest known revision across public and ingestion clocks; demerger tax-lot basis allocation still requires source-attributed official terms and is not wired into every history/NAV consumer. The local SQLite journal is not a complete opening-account or corporate-action backup. No statutory tax schedule is loaded or professionally reviewed. Verified STT/fee schedules, broker-note reconciliation and exchange-accurate fill simulation remain open. |
| 3 — market state | **Contract/foundation delivered.** Four continuous axes, uncertainty/missingness, smoothing, diagnostic hysteresis and novelty tests. Not wired to the canonical orchestrator or validated on real exchange feeds. |
| 4 — forecasts | **Foundation partial.** `DistributionalForecast`, fail-closed calibration/data/OOD contract, chronological calibration diagnostics, bitemporal PIT feature store, deterministic adjusted-bar feature materialisation and a research-only ridge point baseline trained strictly on matured labels are implemented and tested. The ridge model is not a distributional forecast, has no calibrated quantiles/expected shortfall, is forcibly allocation-ineligible and is not wired to paper. No trained production per-stock model, verified label feed, OOF distributional forecast registry or approved calibration evidence exists. |
| 5 — joint optimizer | **Paper-connected research prototype; not production-validated.** `PaperTradingBot` consumes supplied forecasts and aligned joint scenarios and sends targets through independent risk-authorized paper orders. The optimizer jointly scores incumbents, challengers and cash using Decimal expected log wealth, CVaR, turnover costs, tax-on-sale estimates and capital-occupation drag, with bounded paired-entry search. No verified production scenario generator or trained forecast feed exists; the solver is not proven globally optimal, and the legacy discovery orchestrator remains separate from this paper path. |
| 6 — lab | **Partial / not canonical.** Walk-forward/purging, local trial ledger and PSR/DSR, CSCV PBO and Hansen SPA diagnostics exist and are structurally tested. Canonical nested selection, complete frozen trial universe, sealed holdout, Ex-Top-k attribution and promotion-gate integration remain open. |
| 7 — AI | **Transport hardening delivered; governance partial.** Gemini credentials use the `x-goog-api-key` header; bounded retries, circuit breakers and response/sentiment validation are tested. Source/quote verification, model/prompt provenance, usage/cost budgets and explicit QUANT_ONLY fallback remain open. |
| 8 — prospective paper/shadow | **Not delivered.** CI simulations are not prospective paper trading; no live broker adapter. |

**Current default trading behavior:** the orchestrator does not submit new BUY orders from uncalibrated `estimated_edge` scores. The legacy bucket loop is quarantined by default. This is intentional until Stage 4 forecasts and Stage 5 shared-capital allocation are implemented and tested.

---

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
- **Policy registry and calculation path delivered and CI-verified:** bitemporal rules are stored in DuckDB/Parquet, selected by transaction date and both knowledge clocks, and source-verified fields require primary-source SHA-256 fingerprints. The separate PolicyDrivenTaxCalculator requires complete FY records, fails closed on mixed revisions/incomplete data, and carries forward only residual losses. No statutory rules have been loaded or professionally reviewed; legacy tax paths remain compatibility-only.
- **Corporate-action timeline hardening delivered:** select the latest revision known at the decision cutoff before applying ex-date; both public availability and system ingestion must be known; invalid split/bonus ratios and missing demerger allocation fail closed; conflicting same-revision payloads are rejected.
- **Explicit demerger lot-basis API delivered:** TaxLotLedger.apply_demerger reallocates only remaining source-lot basis using a caller-supplied official child allocation percentage and source SHA-256; it preserves prior disposed basis, requires explicit eligible lot IDs and child acquisition/STT inputs, snapshots replay references, and applies remaining-basis unit cost to later partial sells. Corporate-action source-feed, durable corporate-action-state, PositionHistory and NAV integration remains open.
- Make NAV reconcile from historical cash, positions, liabilities, charges, and tax.
- Enforce authorize-before-submit and the exact approved quantity at the execution boundary.
- Aggregate all active pending buys in risk exposure.
- Use an explicit per-security mark map and fail closed when NAV marks are incomplete.
- Add emergency risk-reducing exits while halted, without opening new risk.
- Freeze and persist risk authorization/veto decisions; revalidate when order-relevant state changes.
- Rebuild paper execution around next-session tradability, supplied open/VWAP or clearly labelled OHLC proxy, participation, spreads, impact, partial fills, bands, circuits, surveillance, and deterministic replay.
- Configure an effective-dated source-attributed fee schedule from primary sources, achieve broker reconciliation, and add contract-note import/reconciliation. The generic schedule interface exists; no live statutory rates are bundled or approved.
- Consolidate tax/P&L calculation paths; quarantine or retire the legacy backtester until its rates, annual thresholds, and zero-trade behavior are corrected.
- Quarantine the legacy fixed-bucket live loop from canonical portfolio decisions.

**Gate:** clipped orders cannot fill above approved size; veto means zero fills; identical event histories produce identical lots/cash/NAV; fills reconcile with itemized charges; restart/replay is deterministic.

**Execution-event recovery delivered (opt-in):** `EventStore(journal_path=...)` stores typed order/fill events in an append-only SQLite journal before handler delivery and rebuilds order state from that history on restart. `FillProcessor` replays fills into fresh cash/tax-lot ledgers using stable fill-leg references. Optional realized P&L projection reads the exact `Disposal` records already created by the fill processor; it does not dispose a position twice. This is local SQLite persistence, not a hosted/multi-node event service or complete portfolio snapshot. Corporate-action history and other portfolio state remain outside this journal.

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

**Gate:** the research prototype tests cash competition (including cash-only scenarios), paired joint-scenario diversification, tax-aware turnover, forecast and scenario coverage gates, and concentration constraints. Production promotion still requires a verified correlated scenario generator, calibrated forecast feed, reconciled tax-lot switching costs, robust optimizer stability/selection-bias tests, orchestration integration, and independent Risk Kernel authorization before any order.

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
| D1 clipped quantity | **Patched and CI-verified:** clipped requests are cancelled/recreated at approved size; replacement is re-authorized; paper fills are bounded by the exact authorised quantity and revalidated. |
| D2 `hash()` identifiers | **Source sweep completed:** the canonical discovery/orchestration paths require stable UUID identity. A scan of all 130 `quant_next` production Python files found no executable calls to Python's built-in `hash()` for identifier generation; textual matches were explanatory comments. Tests still use deterministic synthetic IDs where appropriate. |
| D3 historical position quantities | **Partial:** event-based quantity replay and NAV quantity override exist; TaxLotLedger now has an explicit source-backed demerger cost-basis allocation API with immutable prior disposals and post-action partial-sale coverage. Automated corporate-action/PositionHistory/NAV wiring, rights/merger transformations, source completeness and full consumer migration remain open. |
| D4 cash-only current NAV | **Partially patched:** risk and paper NAV use per-instrument marks and fail closed when incomplete; historical position-history NAV exists, and immutable paper marks support restart NAV reconstruction. Complete historical cash/position/action snapshots and full consumer migration remain open. |
| D5 legacy backtest tax rates | **Diagnostic runner improved:** transfer-date rate helpers are reused; per-trade exemption proration removed; annual tax/loss-setoff path still not canonical and legal schedule unverified. |
| D6 undeclared DuckDB dependency | Reported fixed in main. |
| D7 disconnected foundation | Partial; PIT store connected, other feeders remain. |
| D8 legacy symbol-keyed ingestion | **Compatibility-only:** marked and excluded from new canonical pipeline use; callers have not all migrated/retired. |
| D9 legacy universe look-ahead | **Patched and CI-verified in compatibility builder:** excludes future trade rows, can filter observations/listing events by both public-availability and system-ingestion clocks, and selects the latest effective listing event so relisting restarts seasoning. The legacy facade remains symbol-keyed and callers still need migration to canonical PIT universe APIs. |
| D10 same-day fills/fabricated inputs | **Partially patched:** next-supplied-session eligibility, observed volume/volatility required, and limit-price enforcement; open/VWAP/circuit/participation realism remains. |
| D11 pending-buy stub | **Patched and CI-verified:** aggregates active pending buys excluding the order under review. |
| D12 risk NAV marks | **Patched and CI-verified:** uses supplied per-security mark map; incomplete valuation fails closed. |
| D13 halted risk-reducing exits | **Patched and CI-verified:** halt blocks buys; only owned-position sells may proceed. |
| D14 greedy optimizer | **Still present as diagnostic benchmark only.** A scenario-based shared-capital optimizer now exists as a research-only bounded coordinate-search prototype; it is not a validated canonical allocator and still requires calibrated PIT forecasts plus verified correlated scenarios. |
| D15 fixed 55/30/15 buckets | **Quarantined by default:** legacy bucket loop does not submit orders unless explicitly enabled for a research fixture. |
| D16 incomplete state axes | **Partial:** continuous axes and aggregate missingness are implemented; real feeders and orchestrator integration remain. |
| D17 parser correctness | **NSE parser fixes retained; BSE adapter aligned structurally and fixture-tested.** Real exchange files remain unverified. |
| D18 ingestion persistence | **Patched and CI-verified structurally:** persistent EOD and ingestion run metadata; BSE local ingest is now wired. |
| D19 legacy bi-temporal facade | **Canonical PIT replacement exists; legacy facade/callers remain pending migration.** |
| D20 Gemini key in URL | **Fixed on this branch and CI-verified:** Gemini credentials travel in the `x-goog-api-key` header, not the URL; provider tests cover header transport and resilience. |
| D21 uncalibrated edge to optimizer | **Default new-risk path blocked:** raw `estimated_edge` remains diagnostic until calibrated forecasts feed Stage 5. |
| D22 multiple tax paths | **Partial, with explicit boundaries:** legacy per-trade P&L output is a diagnostic estimate, has no assumed surcharge by default, supports fill-reference idempotency and lot-specific grandfathering FMV, and exposes a strict full-FY API backed by PolicyDrivenTaxCalculator. Accepted execution sells can be projected into realized P&L from already-booked disposal records. Legacy compatibility callers remain; policy-driven tax is not yet integrated across all backtest/P&L consumers. |
| D23 simulator RNG/defaults/fees | **Partially patched:** deterministic default RNG and explicit liquidity inputs; fee calculation remains simplified and statutory schedule is unverified/not contract-note reconciled. |
| D24 ResourceWarnings | **Test hygiene patched** with context-managed file reads; current full suite passes. |
| D25 package/docs/config hygiene | Partial; CI and evidence register added; remaining cleanup open. |
| D26 calendar windows/ISIN checksum | **Core checksum and trading-session windows implemented;** official holiday file and real coverage remain operator-dependent. |
| D27 zero-trade legacy backtester | **Patched structurally:** zero-trade report is valid; legacy runner remains diagnostic-only, not the canonical backtester. |

## Explicitly out of scope until evidence warrants it

- Fixed strategy sleeves, forced investment, fixed breadth, or regime-label-driven cash percentages.
- One bot per regime or per mechanism.
- LLM-set weights, LLM authorization, or opaque model probabilities.
- Deep models without out-of-sample calibration evidence.
- Live execution before prospective paper and operational gates pass.
