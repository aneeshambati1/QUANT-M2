# QUANT-M2 Remaining-Work Register

**Reviewed:** 18 December 2026  
**Baseline architecture:** `build/historical-simulation-readiness` at `d06738f36ad1f713a08b5269bca6d15a7d917242`  
**This work branch:** `build/quant-m2-completion-engineering-2026-12-18`  
**Execution boundary:** research and paper trading only; no live order route is authorized.

This register separates code that exists from evidence that has actually been collected and reviewed. A passing synthetic test suite is not a real-data validation result.

## Status key

- **Implemented:** code exists and its stated unit/integration coverage is present.
- **Partial:** code exists, but the full data path, production integration, or acceptance evidence is missing.
- **Open:** material work remains.
- **External gate:** requires exchange/vendor permission, a dataset or account action, or qualified independent approval.

## Current verified baseline

The latest development branch at `d06738f` had a green exact-head GitHub Actions run: 2,019 full-suite tests and 88 critical risk/execution tests. Run: [GitHub Actions 50292527795](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50292527795).

The development work is a stack of draft PRs #1–#5 and is not merged into `main`. The default branch remains at `fc4cb1f`. Do not treat the latest development branch as already integrated into the default branch.

The follow-on branch `build/quant-m2-completion-engineering-2026-12-18` contains additional risk-boundary hardening. It independently recomputes gross and sector exposure from holdings, pending buys and the proposed order; checks post-commitment cash and buying power; reserves outstanding buy-limit cash at the greater of the current mark and limit price recovered from the immutable order-creation event (including SQLite journal recovery); and passes the session PIT sector map through submission and pre-fill revalidation. Unclassified holdings are conservatively included in the candidate sector rather than silently omitted. The proposed security's decision price can mark same-security pending orders when a broader mark map is not supplied; an active pending buy in another security without a mark is an unconditional authorization veto, even when no optional cash-reserve limit is configured.

The latest code-tested commit `b7f95fa3e5998354e7a0a99556ff3b3f742e5531` passed exact-head GitHub Actions run [50307489085](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50307489085): **2,051 full-suite tests and 95 critical risk/execution tests passed**. This includes independent gross/sector checks; cash and buying-power commitments; same-security mark fallback; unconditional rejection when another active pending buy has no mark; and pending-limit-price recovery from immutable order events across SQLite journal restart. The branch remains a child of the unmerged development stack and does not change the default branch.

## Workstream register

| ID | Workstream | Status | Remaining acceptance evidence |
|---|---|---|---|
| W0 | Repository consolidation | Partial | Reconcile the stacked draft PRs, one canonical run path, retire/quarantine superseded paths, test the integrated branch, update the implementation snapshot. |
| W1 | Source permissions and data acquisition | Open / external gate | Written permission for each dataset/use, verified source documents, date coverage, delivery format and licence scope. |
| W2 | NSE/BSE raw EOD and security universe | Partial | BSE legacy and UDiFF parsers/downloader are implemented. Permission-gated PIT security-master CSV ingestion and as-of-date universe export are now available; security-master imports commit atomically. Still obtain complete licensed historical archives and effective-dated exchange files, then reconcile suspensions, delistings, dual listings and symbol/ISIN lineage against primary evidence. |
| W3 | Corporate actions and adjusted history | Partial | Verify splits, bonuses, rights, dividends, mergers/demergers and adjustment conventions against primary-source cases; publish adjusted-price coverage. |
| W4 | Quotes, liquidity and restrictions | Open / external gate | Source-backed historical bid/ask and size or an explicitly approved alternative execution specification; prior-only ADV; dated circuits, price bands, surveillance and side permissions. |
| W5 | PIT fundamentals, filings and sectors | Partial | Complete source-attributed, point-in-time financial statements, estimate history, event timestamps, sector revisions and coverage for the selected research universe. |
| W6 | Forecast service | Partial | A matured-label training-dataset builder, PIT distributional forecaster, per-session forecast builder and walk-forward CLI already exist. Remaining: validate multi-horizon OOF calibration, horizon-specific sample maturity/embargo, model registry lifecycle, and full automatic paper-session invocation using complete licensed inputs. |
| W7 | Joint scenarios and portfolio optimiser | Partial | Marginal/joint tail calibration, pathwise stress scenarios, solver convergence and small exact-case checks, lot-level tax/cost reconciliation, portfolio sensitivity and stability evidence. |
| W8 | Independent risk and execution/accounting | Partial | Gross/sector/pending-order/cash checks now have an independent authorization-boundary implementation and regressions; pending limit prices are recovered from immutable order events and tested across SQLite journal restart. Still reconcile effective-dated fees/taxes, corporate actions, settlement, marks and full recovery drills. |
| W9 | Canonical raw-data-to-backtest assembler | Partial | Per-instrument canonical PIT feature materialization, PIT training dataset builder, forecast-per-session command, walk-forward forecaster and `quant-m2-assemble-backtest` prepared-session assembler already exist. Remaining: automate range/universe orchestration and populate the required quote/forecast/return-panel/sector/benchmark/tax/restriction inputs from source-approved archives with provenance and coverage reports. |
| W10 | Strategy research and promotion | Partial | Family-by-family pre-registered experiments, baselines/ablations/placebos, net returns, capacity, DSR/PBO/SPA, sealed holdout and independent review. |
| W11 | Operational reliability | Partial | A checksummed paper-state archive/verify/new-directory restore CLI is implemented. Still requires separately encrypted durable storage, an operator restore-and-reconciliation drill, feed/market-data monitoring, incident runbooks and prospective paper evidence. |
| W12 | Bounded AI research | Partial | Filing/news archive with clocks and source spans, issuer/entity resolution, conflict handling, prompt/model provenance and verified advisory-only influence. |

The security-master intake path now includes a permission-checked local CSV importer, full-batch transactional persistence and an as-of-date PIT universe export. These commands enforce structural/source-registry gates but do not make an operator-supplied file complete, legally usable, or independently verified. See `docs/operations/eod-data-ingestion.md` for schema and command examples.\n\n## Work that is already present

The development branch contains substantial implementations that should be completed or validated, not casually replaced:

- Bitemporal PIT records, persistent PIT store, instrument identity/security master and universe builder.
- NSE/BSE local EOD ingestion, raw-file hashing/archival and parser/quarantine paths; optional permission-gated NSE and BSE UDiFF public-report downloaders.
- Source permission registry and historical coverage audit contracts; optional BSE downloader requires separate EOD and exchange-calendar permissions plus an explicit operator-use attestation.
- PIT feature store and price-based discovery handoff.
- Momentum, reversal and volatility-timing discovery families; PIT earnings-surprise/PEAD research.
- Four continuous market-state axes and regime-to-strategy entry routing.
- Versioned distributional forecast contract, chronological calibration diagnostics and a Ridge/residual research baseline.
- Moving-block bootstrap scenarios and forecast-conditioned rank-copula scenarios.
- Shared-capital expected-log-wealth/CVaR optimizer.
- Paper broker, order lifecycle/event store, independent RiskAuthority, cash/tax-lot/NAV accounting and SQLite execution journal.
- Canonical prepared-session backtester, experiment manifest/trial ledger and statistical diagnostics.
- Paper CLI, strict bundle contract, operator runbooks and manual GitHub Actions workflow.

## Vendor due-diligence artefacts

- `docs/operations/historical-data-vendor-rfq.md` contains a field-level RFQ, sample-archive acceptance checklist, explicit licence questions and vendor response matrix.
- `docs/operations/indian-market-data-source-catalogue.md` now distinguishes NSE/BSE primary products from EODData, Accelpix, TrueData, Accord Fintech/ACE Datafeed and Global Datafeeds. Public claims are not treated as coverage/rights verification.
- No vendor enquiry has been sent and no source has been approved for persistent backtest ingestion. Sample files, complete delisted coverage and written licence scope remain external gates.



The existing canonical data-preparation and forecast commands are more complete than a single “assembler missing” label suggests. They include per-instrument PIT materialization, matured-label training dataset creation, distributional model fitting, per-session forecast generation, chronological walk-forward fitting and a strict prepared-session bundle assembler. None of those steps invent the absent quote/depth, PIT restrictions, benchmark, tax or delisted-universe data.

## Critical gaps that prevent a real-data profitability claim

1. No complete, independently licensed historical Indian-equity dataset has been imported and accepted on the latest development branch.
2. Raw local EOD import does not automatically create fully adjusted PIT price history, complete historical forecasts, decision-time quote/size snapshots, benchmarks, tax estimates or ready-to-run sessions.
3. The callable forecast baseline is not yet a complete vendor-data training service and is not yet invoked by the paper CLI.
4. Discovery scores are candidate selectors, not calibrated return distributions; family-specific model evidence is still needed.
5. Current forecast-conditioned scenarios are a rank-copula approximation and terminal-only, not a calibrated pathwise multivariate tail model.
6. The canonical backtester consumes prepared PIT sessions. The prepared-session assembler is implemented, but the fully automated, complete archive-to-session data preparation path remains incomplete because required source families (quotes/restrictions, return panels, sector history, benchmark TRI and reviewed taxes/costs) are not yet admitted.
7. Paper fills are simulation proxies. They do not demonstrate historical exchange fills, executable capacity or real slippage.
8. Fee and tax formulas need primary-source schedules, professional policy review and reconciliation against broker contract notes.
9. The sealed-holdout registry records controlled evaluation but does not itself secure the underlying files from developers.
10. A successful CI run proves software tests pass; it does not prove the strategy has positive net alpha or is suitable for live funds.

## Ordered completion sequence

### A. Stabilize the repository

- [ ] Review the full stacked PR dependency chain and resolve conflicts.
- [ ] Identify canonical, experimental, legacy/quarantined and retire-after-migration modules.
- [ ] Maintain one authoritative paper and backtest call chain.
- [ ] Ensure CI runs on the final integrated branch.
- [ ] Publish an implementation snapshot tied to the exact tested commit.

### B. Acquire and admit historical data

- [ ] Choose the initial experiment period and exchange universe.
- [ ] Obtain written data-use permission for each source and intended use.
- [ ] Acquire complete exchange-session calendars, historical security status/universe and raw NSE/BSE EOD archives.
- [ ] Acquire corporate-action history and adjustment conventions.
- [ ] Acquire benchmark TRI history and sector/security identity history.
- [ ] Obtain historical restrictions and an approved execution-data specification.
- [ ] Acquire historical quotes/order-book snapshots if the chosen execution study requires them.
- [ ] Obtain effective-dated fee/tax inputs and document the review status.
- [ ] Populate the intake manifest only from actual evidence; keep readiness flags false until reviewers clear them.

### C. Build the data-to-backtest chain

- [ ] Verify raw-file hashes, parser versions, source clocks and date coverage.
- [ ] Reconcile identity, series, listing/delisting and corporate-action revisions.
- [ ] Materialize adjusted PIT prices/features without future revisions.
- [ ] Produce market state and discovery from the exact decision snapshot.
- [ ] Build matured labels and OOF forecasts.
- [ ] Generate joint scenarios and complete historical decision sessions.
- [ ] Assemble reproducible prepared bundles and run the canonical backtester.
- [ ] Produce per-session provenance and coverage reports.

### D. Validate strategy and portfolio economics

- [ ] Freeze hypotheses and trial budgets before testing.
- [ ] Evaluate families separately and then compare router, no-router and simple baselines.
- [ ] Run chronological folds with actual label-maturity purging and embargo.
- [ ] Measure calibration, gross/net performance, costs, taxes, turnover, liquidity, capacity and drawdowns.
- [ ] Run AUM/cost stress, parameter perturbations, placebo tests and ablations.
- [ ] Run DSR, PBO and SPA on aligned benchmark-relative returns with assumptions stated.
- [ ] Freeze a genuinely access-controlled holdout and use it once.
- [ ] Obtain independent review before any strategy promotion.

### E. Harden and operate paper/shadow safely

- [ ] Complete independent risk tests including missing marks, pending buys/sells, aggregate exposures and pre-fill revalidation.
- [ ] Reconcile cash, lots, charges, settlement and corporate actions.
- [ ] Validate persistent state, backup/restore, recovery, outage and kill-switch drills.
- [ ] Complete feed-health monitoring, stale-data alerts and incident records.
- [ ] Run shadow decisions, then the pre-registered prospective paper period.
- [ ] Reconcile all orders, simulated fills, NAV and operational incidents.

## External gates that cannot be inferred or bypassed

These are not coding tasks. They need an authorized person or provider:

- Exchange/vendor contracts and permissions for research/backtesting/simulation and any redistribution.
- Paid historical datasets, proprietary order book/quote archives, benchmarks or corporate data.
- Broker/market-data credentials and the user's private account configuration.
- Written confirmation of tax, statutory charge and corporate-action treatment from qualified sources.
- Human review of source authenticity, dataset coverage, sealed-holdout access and model calibration.
- The user's acceptance of risk thresholds and the independent final readiness decision.

## Definition of done

A workstream is complete only when its code is integrated, contracts and failure behavior are documented, relevant unit/integration/adversarial tests pass on the exact commit, the required source/data evidence exists, limitations are explicit, and replaced paths have a migration/retirement decision.

**No green software test, synthetic backtest, or architecture document alone may be described as proof of profitability or live readiness.**
