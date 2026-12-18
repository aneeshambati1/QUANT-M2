# QUANT-M2 Remaining-Work Register

**Reviewed:** 19 December 2026  
**Baseline architecture:** `build/historical-simulation-readiness` at `d06738f36ad1f713a08b5269bca6d15a7d917242`  
**This work branch:** `build/quant-m2-ci-compat-dependabot-2026-12-18` (PR #7)  
**Execution boundary:** research and paper trading only; no live order route is authorized.

This register separates code that exists from evidence that has actually been collected and reviewed. A passing synthetic test suite is not a real-data validation result.

## Status key

- **Implemented:** code exists and its stated unit/integration coverage is present.
- **Partial:** code exists, but the full data path, production integration, or acceptance evidence is missing.
- **Open:** material work remains.
- **External gate:** requires exchange/vendor permission, a dataset or account action, or qualified independent approval.

## Current verified baseline

PR #1's current head `1305cf178bc7103df646532b3fc463efa1b9ab2d` adds the first-step private-repository guard to the initial paper workflow and passed [GitHub Actions run 50383082834](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50383082834): **1,686 passed, 1 skipped**, with **87 critical risk/execution tests passed**.

PR #6's subsequent documentation-refresh head `246aad4d611530ffa766b6b7afc3692f1d8e917e` also passed [run 50381822836](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50381822836): **2,104 full-suite tests** and **95 critical tests**. The run includes the paper workflow private-repository gate, BSE UDiFF header/date-integrity handling, and official NSE UDiFF missing/mixed-date quarantine regressions.

PR #6's current code/test head `8d85d54ba5279de96c65ad3652f8c84d9c5ee5db` passed [run 50381396424](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50381396424): **2,104 full-suite tests** and **95 critical risk/execution tests** on Python 3.11. Its documentation-refresh head `246aad4d611530ffa766b6b7afc3692f1d8e917e` also passed the same counts in [run 50381822836](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50381822836).

PR #7's synchronized head `aeb9752952f2ec567e66d7f9908fe65632d45769` passed [run 50382680684](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50382680684): **2,112 full-suite tests on each of Python 3.10, 3.11, 3.12 and 3.13**, plus **95 critical tests**. PR #8's synchronized head `c397eba2b281361cdb97eafc3f9ad94decd78e6f` passed [pull-request run 50382760107](https://github.com/aneeshambati1/QUANT-M2/actions/runs/50382760107): the same **2,112 tests on each Python version** and **95 critical tests**. All five jobs succeeded in each run.

The added `tests/unit/test_github_workflow_contracts.py` covers the private-repository paper-state guard, workflow token permissions, artifact retention, stacked-PR CI triggers, the supported Python matrix and Action majors. PR #7 upgrades Actions to Node 24-compatible major versions: checkout v7, setup-python v7, github-script v9, download-artifact v8 and upload-artifact v7.

The paper workflow exits before checkout unless the repository is private because it stores a SQLite execution journal, runtime manifest and reports as Actions artifacts. The repository is still **public**; the operator must change visibility before paper execution. No paper-account run or state artifact has been created.

## Repository state at this review

- PRs #1–#8 remain open and draft; none has been merged.
- The intended stack is linear: #1 → #2 → #3 → #4 → #5 → #6 → #7 → #8.
- PR #6 targets `build/historical-simulation-readiness`; PR #7 targets PR #6's completion-engineering branch; PR #8 targets PR #7's CI/Dependabot branch.
- The default branch `main` is unchanged.
- The repository remains **public**. The paper workflow fails closed before checkout while it is public.
- Weekly Dependabot updates are configured for Python dependencies and GitHub Actions. Updates are proposals, not automatic approval or deployment.
- Keep the stack in dependency order and require a fresh integrated test run after synchronization. Do not merge a child PR directly into `main` out of order.

## Workstream register
| ID | Workstream | Status | Remaining acceptance evidence |
|---|---|---|---|
| W0 | Repository consolidation | Partial | Reconcile the stacked draft PRs, one canonical run path, retire/quarantine superseded paths, test the integrated branch, update the implementation snapshot. |
| W1 | Source permissions and data acquisition | Open / external gate | The acquisition catalogue now includes NSE EOD/corporate/indices, BSE Self Data Feed, SEBI source directory and the academic request route. No vendor enquiry, application, KYC, contract or subscription has been submitted. Obtain written rights for the exact internal research/backtest/paper use and separate commercial/client-use rights if contemplated; collect dated samples, coverage, schemas, retention and correction terms. |
| W2 | NSE/BSE raw EOD and security universe | Partial | BSE legacy and UDiFF parsers/downloader are implemented. Permission-gated PIT security-master CSV ingestion and as-of-date universe export are now available; security-master imports commit atomically. Still obtain complete licensed historical archives and effective-dated exchange files, then reconcile suspensions, delistings, dual listings and symbol/ISIN lineage against primary evidence. |
| W3 | Corporate actions and adjusted history | Partial | Verify splits, bonuses, rights, dividends, mergers/demergers and adjustment conventions against primary-source cases; publish adjusted-price coverage. |
| W4 | Quotes, liquidity and restrictions | Partial / external gate | `ingest-historical-quotes` now stores timestamped best bid/ask, last price, volume, volatility, tick size and optional bid/ask displayed sizes as PIT revisions. Optional ADV requires a separate `derived_volume_adv` source permission. `ingest-market-restrictions` stores instrument/session buy/sell flags, status and price bands; `enrich-pit-market-input` attaches the latest source-authorized quote and restriction known by the decision cutoff. Still obtain licensed multi-year quote/depth/size archives, prior-only ADV coverage, complete dated circuits/surveillance and evidence that execution fields are complete for every instrument/session. |
| W5 | PIT fundamentals, filings and sectors | Partial | Permission-gated `ingest-sector-classifications` now persists effective-dated issuer-sector revisions and `enrich-pit-market-input` resolves them through PIT issuer identity at each session cutoff. Still acquire/ingest complete licensed historical financial statements, analyst estimate revisions, filing/publication clocks, corporate announcements and issuer/entity resolution evidence. |
| W6 | Forecast service | Partial | A matured-label training-dataset builder, PIT distributional forecaster, per-session forecast builder and single-horizon walk-forward fitter exist. A new multi-horizon OOS runner now executes separate fold manifests and hash-inventories results for 21/63/126/189/252/378-session models without pooling residuals. Remaining: run it on complete licensed PIT datasets, assess each horizon's calibration/stability and maturity/embargo evidence, build the model registry lifecycle, and complete automatic paper-session invocation. |
| W7 | Joint scenarios and portfolio optimiser | Partial | Marginal/joint tail calibration, pathwise stress scenarios, solver convergence and small exact-case checks, lot-level tax/cost reconciliation, portfolio sensitivity and stability evidence. |
| W8 | Independent risk and execution/accounting | Partial | Gross/sector/pending-order/cash checks have an independent authorization-boundary implementation and regressions; pending limit prices are recovered from immutable order events and tested across SQLite journal restart. PIT execution restrictions now carry source references, public/vendor clocks, price bands and buy/sell permissions through the input contract. Still reconcile effective-dated fees/taxes, corporate actions, settlement, marks, depth/participation consumption and full recovery drills. |
| W9 | Canonical raw-data-to-backtest assembler | Partial | The manual intake chain now includes permission-gated PIT security master/universe, historical quote snapshots, market restrictions, issuer sectors, aligned asset/cash return panel, and separate NIFTY 500 TRI/investable-universe benchmark imports. `enrich-pit-market-input` attaches source-authorized decision-time quote, restriction, sector, return-panel and benchmark evidence to a new market-input file with PIT revision IDs, source hashes and licence revision IDs. The intake auditor requires exact source data types, hashes, backtest permissions and effective licence windows. Remaining: acquire real licensed 31-year files for every source family; define/review total-return and cash/yield conversion methodology, fully cover delisted names; add reviewed fees, taxes and corporate actions; generate OOF forecasts and complete prepared sessions; run real-data coverage audits and canonical backtests. |
| W10 | Strategy research and promotion | Partial | Family-by-family pre-registered experiments, baselines/ablations/placebos, net returns, capacity, DSR/PBO/SPA, sealed holdout and independent review. |
| W11 | Operational reliability | Partial | `quant-m2-state-backup create/verify/restore` provides SHA-256 inventory, SQLite-consistent backup, archive verification and restore to a new directory only. It is not encryption or broker reconciliation. Still requires encrypted off-host storage, scheduled backups, a tested restore/reconciliation drill, feed monitoring, incident runbooks and prospective paper evidence. |
| W12 | Bounded AI research | Partial | Filing/news archive with clocks and source spans, issuer/entity resolution, conflict handling, prompt/model provenance and verified advisory-only influence. |
| W13 | Repository CI and paper artifact privacy | Implemented / operator gate | PR #1 guard passed 1,686 tests (1 skipped) and 87 critical tests in run 50383082834. Synchronized PR #7/#8 heads passed 2,112 tests on each of Python 3.10–3.13 and 95 critical tests in runs 50382680684 and 50382760107. Weekly Dependabot is configured. Node 24-compatible Actions are pinned by major version. Paper workflow refuses public repositories before checkout. Operator must change repository visibility to private before paper execution; no visibility change or paper dispatch was performed here. |

The security-master intake path now includes a permission-checked local CSV importer, full-batch transactional persistence and an as-of-date PIT universe export. These commands enforce structural/source-registry gates but do not make an operator-supplied file complete, legally usable, or independently verified. See `docs/operations/eod-data-ingestion.md` for schema and command examples.\n\nThe PIT market-input chain now also has permission-gated imports for timestamped historical quotes (including optional bid/ask sizes and separately permitted ADV), instrument/session execution restrictions, effective-dated issuer-sector history, a complete aligned asset-return/cash-return panel with a `VERIFIED_OFFICIAL` exchange calendar, and separate NIFTY 500 TRI/investable-universe benchmark return series. `enrich-pit-market-input` joins the applicable PIT quote, restriction, issuer-sector and benchmark revisions at the exact decision cutoff and optionally attaches the return panel. All outputs preserve source/permission/revision provenance and reject incomplete session coverage rather than fabricating missing observations. These are ingestion contracts only: no vendor files, licences or completeness certifications have yet been supplied.

The forecast service now includes `quant-m2-validate-horizons`, an independent per-horizon walk-forward orchestrator. Each horizon uses its own immutable matured-label dataset and split manifest; the summary inventories input/model/report hashes and explicitly grants no calibration approval, allocation eligibility, blending or promotion. See `docs/operations/multi-horizon-validation.md`.

## Work that is already present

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
- Repository visibility approval: the operator must decide whether to make the currently public repository private before using the paper workflow; the workflow guard now enforces this.

## Definition of done

A workstream is complete only when its code is integrated, contracts and failure behavior are documented, relevant unit/integration/adversarial tests pass on the exact commit, the required source/data evidence exists, limitations are explicit, and replaced paths have a migration/retirement decision.

**No green software test, synthetic backtest, or architecture document alone may be described as proof of profitability or live readiness.**
