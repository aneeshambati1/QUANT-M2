# QUANT-M2 evidence register

Last reviewed: 2026-12-16  
Repository: [aneeshambati1/QUANT-M2](https://github.com/aneeshambati1/QUANT-M2)  
Protected base snapshot: `main` at `fc4cb1fda7f7c025378dd2406484d53d583cd5dd`  
Working branch: `build/institutional-readiness`  
Latest code-tested head: `ff458177c78b424a38d9abe97d5e5fe9269fa3b3`

## Evidence policy

- A source sweep of all 130 `quant_next` production Python files found no executable use of Python's built-in `hash()` for identifier generation; remaining textual references are comments/documentation.

- A code path is not verified because it exists or has a docstring.
- Test evidence applies only to the exact commit run by CI.
- Synthetic tests prove structural behavior, not profitability, live market impact, or prospective performance.
- Source grade, data availability, and uncertainty are carried explicitly. Unknown data is not assigned plausible defaults.
- No live broker adapter or real-money execution is enabled by this branch.

## Exact CI evidence

<badge color="success">Full suite passed</badge>

At code head `ff458177c78b424a38d9abe97d5e5fe9269fa3b3`, GitHub Actions push run [`49821837930`](https://github.com/aneeshambati1/QUANT-M2/actions/runs/49821837930) completed successfully:

- Full regression suite: **1,191 passed, 1 skipped**.
- Critical risk/execution regression job: **passed**.
- This head includes corporate-action timeline revision/knowledge-clock guards, demerger tax-lot basis controls, the optional SQLite execution journal, fill replay into cash/tax-lot accounting, and accepted-disposal realized P&L projection.

The run includes the clipped-order, pending-buy, NAV-mark, halt-exit, deterministic-paper-simulation, PIT, BSE-ingestion, universe, market-state, forecast-contract, fee-schedule, fill-metadata, accounting-reconciliation, and tax-policy registry/store tests.

Test counts describe synthetic/unit/integration validation only. They do not establish legal correctness, investment performance, or readiness for live trading.

## Implemented and CI-verified on the working branch

| Area | Implementation | Evidence / remaining boundary |
|---|---|---|
| Order-risk supremacy | Exact whole-share clip capacity; original clipped order cancelled and recreated at authorised quantity; replacement re-authorised; fill requires an authorised submitted order and cannot exceed approved quantity | Critical risk/execution CI passed. Live concurrent broker semantics are not implemented. |
| Risk revalidation | Each paper fill revalidates current mark map, exposure, pending orders, and risk limits immediately before accepting the fill | Regression test covers a post-submit limit tightening. |
| Pending-buy exposure | Active pending buys are aggregated while excluding the order under review | Unit/integration tests passed. |
| NAV for risk | Risk NAV uses an explicit per-instrument mark map; missing marks invalidate NAV rather than being replaced by cash-only NAV or the candidate's price | Risk tests passed. |
| Halt behavior | Halt blocks new buys; sell quantity is limited to owned inventory, allowing risk-reducing exits | Unit/adversarial safety tests passed. |
| Paper timing and terms | Orders can fill only on a later supplied session; supplied volume/volatility are required; stored limit price is enforced; fill events use the supplied IST session date at the daily-bar EOD proxy | Structural tests passed. This is not an exchange opening-auction/VWAP simulator. |
| Reproducibility | Paper broker uses a deterministic default random seed | Tests passed. |
| Heuristic execution quarantine | Legacy `estimated_edge` ranker is diagnostic only by default; no new BUY order is submitted unless explicit legacy/research opt-in is configured | Orchestrator test verifies zero default BUY submissions. |
| Legacy fixed-bucket loop | Legacy `LiveTradingLoop` no longer manufactures ticker hash IDs and does not submit bucket allocations by default | It remains a quarantined compatibility path, not the canonical allocator. |
| PIT security master | Issuer/instrument separation; ISIN checksum identity; PIT symbol changes, delisting, explicit predecessor/successor lineage, active-security lookup | Synthetic DuckDB integration tests passed. Real-world corporate lineage fixtures remain needed. |
| Exchange calendar | Trading-session windows, explicit grade, source-ID retention, CSV holiday loader with SHA-256 content hash | Synthetic calendar tests passed. No real official holiday file is currently installed/configured. |
| PIT universe | Instrument-keyed universe from PIT security master; explicit series policy; 20/63-session history windows; full-session listing seasoning; unknown listing date excluded | Synthetic PIT tests passed. Production source grade requires verified security master and holiday data. |
| Ingestion run registry | Persistent start/finish timestamps, row/file counts, parser version, error counts, duplicate notes | DuckDB integration tests passed. |
| BSE adapter | Retains all groups/series; structured parse errors; no fabricated missing-price zeros; invalid ISIN stays unresolved; IST-aware conservative availability estimate; deliverable quantity/percentage mapped | Parser unit tests passed. Actual BSE sample files are still needed. |
| Canonical local BSE ingestion | Raw archive before parsing, duplicate detection, internal-date mismatch quarantine, quality issues, persistent run counts, canonical instrument identity and BSE-attributed identity revisions | Local fixture integration is covered. Actual exchange sample/licence review remains open. |
| Canonical raw EOD query | Latest eligible correction per instrument/session/series; both public availability and system-ingestion clocks must be within cutoff; carries raw values and provenance | PIT correction/future-revision and BSE readback tests passed. Returns raw prices only; no unverified adjusted prices. |
| Coverage report | Per-table record counts, date bounds, source grades, explicit grade overrides | DuckDB coverage tests passed. Grades are not automatically promoted. |
| Historical positions and corporate-action basis | Immutable fill/action quantity replay with split/bonus/merger/demerger-like share transformations; TaxLotLedger also provides an explicit demerger basis allocator using source-attributed allocation %, official-source SHA-256, eligible lot IDs and caller-specified child acquisition/STT treatment. Parent prior disposal basis is retained; successor lots are idempotently referenced and later partial sells use residual basis. | Corporate-action timeline and tax-lot regression tests pass. The demerger allocator is not automatically orchestrated from the action feed or wired into every PositionHistory/NAV consumer; snapshots still require caller-owned persistence. Rights/merger basis logic and complete real-source coverage remain open. |
| Corporate-action timeline | Latest known action revision is selected before ex-date filtering; public and system-ingestion clocks must be before decision cutoff; conflicting revisions and invalid ratios fail closed; demerger cost allocation cannot default to 50/50 | Timeline revision/clock tests and explicit demerger tax-lot basis tests pass. Actual corporate-action feed samples, licensed source provenance, complete rights/merger transforms, and event-journal/position/NAV wiring remain open. |
| Historical NAV interface | NAV calculator accepts reconstructed as-of quantities and explicit as-of price marks | NAV unit test passed. Not yet wired through every NAV consumer/portfolio reporting path. |
| Forecast contract | Versioned multi-horizon forecast, ordered quantiles, ES, duration, OOD, generic costs, calibration metrics and a fail-closed allocation eligibility check | Contract tests passed. No trained/calibrated forecasting model or feature store is wired yet. Calibration evidence must end before its forecast cutoff. |
| Tax policy registry and accounting paths | Immutable DuckDB/Parquet revisions; bitemporal selection; per-field primary-source SHA-256 fingerprints; grade and ambiguity gates; opt-in annual policy-driven calculations with full-FY, STT, holding-period, revision consistency, set-off and residual-only carry-forward controls. Legacy TaxAwarePnLComputer now exposes a strict full-FY registry path; its old per-trade summary is explicitly diagnostic, default surcharge is zero unless supplied, fill refs are idempotent, and grandfathering FMV is keyed per lot, and already-accepted fill disposals can be projected to realized P&L without a second ledger write. | Registry persistence, policy calculator, accepted-disposal projection, fill-reference and FMV lot-binding tests pass. No statutory schedule is bundled or professionally reviewed; policy-driven tax is not yet wired through every consumer. |
| Durable execution journal and fill recovery | Optional SQLite append-only journal stores typed order/fill events; EventStore restores order state; FillProcessor replays fills into fresh cash/tax-lot ledgers using stable references; optional P&L projection reads existing Disposal records. | The end-to-end restart regression verifies exactly one disposal and one P&L close. Local opt-in SQLite only: no multi-node writer, hosted persistence, full portfolio snapshot, corporate-action journal, or production backup/restore validation. |
| Market state | Four continuous axes, missingness/uncertainty, aligned-date dispersion/correlation, historical liquidity inputs, diagnostic hysteresis/smoothing/novelty; categorical aggregate percentile no longer hard-coded | Synthetic tests passed. Axes are not yet a production decision input and require real PIT feeders. |
| Orchestrator discovery and market-input boundary | Discovery family exceptions now abort the decision day before optimization, exits, orders or opportunity recording; every signal is checked for family, decision date, PIT-universe identity, duplicate ID, causal-event date and finite bounded confidence/edge. Daily market input now requires strictly increasing unique session dates and positive finite Decimal prices; legacy adaptive exits are diagnostics only unless explicitly enabled for a research benchmark. | New regression tests cover partial-family failure, future-dated signals, unresolved identities, reversed/duplicate price series, invalid current price, diagnostic-only exits and explicit legacy opt-in. Latest full CI: 1,191 passed, 1 skipped; critical risk/execution job passed. |
| CI and hygiene | Separate safety and full-suite GitHub Actions jobs; repaired reported committed indentation artifact; zero-trade runner and ResourceWarning regression tests corrected | Reviewed CI green. Further package/config/legacy cleanup remains. |

## Known limitations and unproven claims

- **No profitability or forecast calibration claim.** The forecast package is a contract only; no per-stock model is yet trained, calibrated, or connected to allocations.
- **Scenario optimizer is a research prototype, not the canonical trading optimizer.** It consumes calibrated PIT forecasts and externally generated aligned joint scenarios, jointly evaluates incumbents/challengers/cash, and includes Decimal expected-log-wealth, CVaR, transaction costs, tax-on-sale and capital-occupation drag with cash/sector/position constraints. Bounded paired-entry search addresses the all-cash local optimum for diversification-dependent combinations. This remains a deterministic coordinate-search prototype, not a proven global optimizer; no verified production scenario generator or calibrated forecast feed exists; the orchestrator remains quarantined and live/paper orders do not use it.
- **No fully realistic paper execution yet.** Paper fills use supplied next-session reference/bar prices with simplified spread/impact assumptions. Opening-auction/VWAP, realistic participation/market impact, circuits/bands, ASM/GSM/ESM/T2T, and exchange suspensions remain outstanding.
- **Fee schedule interface is implemented, but no verified production schedule is configured.** Fee rates are supplied by an operator with per-line source references and effective dates. The broker can require a broker-reconciled grade and will fail closed if the schedule, trade date, exchange, or product type does not match. The legacy fallback remains explicitly labelled unverified; statutory rates and applicability still require primary-source verification and contract-note reconciliation.
- **Tax regime and holding-period interpretations still need legal evidence review.** The opt-in PolicyDrivenTaxCalculator now uses the durable bitemporal registry for complete-FY calculations, but no statutory tax-policy schedule is loaded or professionally reviewed. It defaults to PROFESSIONAL_REVIEWED, rejects missing/ambiguous/mixed-FY policy data, and carries forward only unabsorbed losses. TaxAwarePnLComputer exposes that strict path, but its compatibility per-trade summary remains diagnostic and its default surcharge is zero unless a verified rate is explicitly supplied. The legacy TaxCalculator remains in compatibility use by older callers; policy-driven tax is not enabled in the default trading workflow. Transfer-side STT evidence, non-listed instruments, partial-FY threshold allocation and full consumer migration remain open.
- **Corporate-action adjusted price convention is not promoted.** The timeline now handles latest-known revisions and bitemporal availability, and the tax-lot ledger has an explicit demerger cost allocator, but neither proves complete exchange data coverage. The canonical raw history path intentionally returns raw prices only until CA-v2 factors and ratio direction are verified against real samples; full rights/merger cost-basis, durable corporate-action replay and NAV integration remain incomplete. The separate optional SQLite journal covers execution order/fill events only.
- **Execution journal scope is deliberately limited.** The opt-in SQLite journal covers order/fill events and can reconstruct cash/lots through FillProcessor when restarted with consistent initial cash and symbol resolution. It does not persist opening positions outside fill events, price marks, daily snapshots, tax-policy revisions, corporate actions, market data or experiment artifacts; it is not validated as a hosted, multi-node or production backup/restore service.
- **Data licences and operational sources are not cleared.** NSE/BSE downloaders remain disabled; there is no official holiday feed, delivery feed, surveillance feed, filing capture, constituent history, or PIT fundamental-vintage feed in production.
- **Legacy historical data paths remain.** The old symbol-keyed/BiTemporal pipeline is marked compatibility-only, but callers are not fully migrated or retired.
- **Market-state integration is incomplete.** The continuous axes are not yet connected to forecasts/orchestration; missing inputs correctly remain unavailable.
- **Research laboratory is incomplete.** No canonical nested-selection backtester, trial ledger, DSR/PBO/SPA, sealed unseen holdout, or Ex-Top-k attribution evidence is delivered.
- **AI hardening is incomplete.** Gemini URL credential handling, prompt/model provenance, quote verification, provider breakers/cost caps, and QUANT_ONLY fallback still need work.
- **No prospective paper period has been run.** CI simulation is not paper-trading evidence.
- **No live broker adapter is present or enabled.** Real-money execution is out of scope until every release gate and operational authorization is separately satisfied.

## Release decision

**Status: engineering branch / structural research validation only. Not approved for real-money trading.**

A paper-to-live progression requires, in order, complete PIT and licensing coverage, correct accounting and tax reconciliation, realistic deterministic execution, calibrated forecasts, the joint optimizer, robust out-of-sample evidence, sealed-holdout discipline, and a monitored prospective paper period.

## Historical audit and external-report provenance

- The Stage 0 audit totals and findings reproduced in project discussions are historical findings from the audit report supplied by the project owner. They are not a fresh test run of the current working branch. Current branch claims must be tied to the exact commits and CI runs above.
- A separate Batch 1A report described 112 targeted passes and a larger regression run with failures in an isolated patched sandbox. The complete patch was not delivered in that exchange, so those sandbox counts are not credited as repository implementation or CI evidence.
- The current branch's BSE ingestion, PIT identity, and canonical persistence work is assessed independently from that external report. Synthetic/local-fixture tests do not establish complete exchange coverage, source licensing, or production readiness; actual permitted exchange samples and operational source verification remain required.
- When evidence sources disagree, prefer reproducible repository artifacts and CI tied to an exact commit. Preserve external reports as context, not as proof that code was merged, deployed, or validated here.
