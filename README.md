# QUANT-M2 — Indian Equities Trading Bot

QUANT-M2 is an adaptive Indian-equities portfolio trading system with a
risk-controlled **paper-trading runtime**. It accepts point-in-time forecasts,
allocates one shared capital pool across holdings and cash, submits
risk-authorised paper orders, and reconciles fills and accounting.

> **Execution mode: PAPER ONLY.** There is no live broker adapter or real-money
> order route in this repository.

## What the bot does

A paper decision cycle validates fresh two-sided quotes, calibrated forecasts
and an aligned PIT return panel; generates joint scenarios; optimizes the
whole target portfolio; converts target weights into whole-share limit
orders; and submits those orders through the independent RiskAuthority and
paper broker. Earlier-session orders are filled only on a later supplied
exchange session.

The bot stops on stale or incomplete inputs, uncalibrated/out-of-distribution
forecasts, missing incumbent tax-on-sale estimates, duplicate sessions or
accounting reconciliation failures. Active orders are not duplicated.

The paper cycle now conditions historical joint scenario ranks on supplied
calibrated forecast quantiles and expected-shortfall tails. This is a
rank-copula approximation: it preserves empirical ordering/dependence but is
not a fitted multivariate model, and currently produces terminal scenarios
rather than pathwise risk scenarios. Optional PIT market-state axes can add a
bounded conservative cash/risk-aversion adjustment; independent RiskAuthority
limits remain the only hard exposure boundaries.

A callable PITDistributionalForecaster provides a research baseline with
separate matured training, residual-calibration and later evaluation windows.
It produces distributional forecasts and saves/reloads a versioned JSON model
artifact with an integrity checksum (not a digital signature). Forecasts
remain allocation-ineligible until a reviewer attests to the exact frozen
evaluation report. It is not an automatic vendor-data training service and is
not yet invoked by the paper CLI.

## Install

~~~bash
python -m pip install -e ".[dev]"
python -m quant_next.bot --help
quant-m2-data --help
quant-m2-backtest --help
quant-m2-factor-diagnostics --help
~~~

## Run it as an operator

Prepare a JSON bundle from your licensed market-data provider and calibrated
forecast service, plus the official exchange holiday CSV:

~~~bash
python -m quant_next.bot run \
  --bundle data/paper-cycle.json \
  --calendar-csv data/nse-holidays.csv \
  --calendar-date-column date \
  --attest-official-calendar \
  --config configs/paper_bot.yaml \
  --initial-cash 1000000 \
  --state-dir state/paper \
  --report-dir reports/paper
~~~

The explicit calendar flag is an operator attestation: use it only after verifying that the CSV is the complete official NSE/BSE holiday list for the entire supplied history and decision date. The runner records the file hash and the attestation; it cannot independently authenticate a local CSV. The runner validates exchange sessions and input provenance, writes an
append-only SQLite execution journal, recovers pending orders and accounting
after restart, and creates a structured report at
`reports/paper/paper-session-YYYY-MM-DD.json`.

Inspect the account with:

~~~bash
python -m quant_next.bot status --state-dir state/paper --initial-cash 1000000
~~~

The input contract, data preparation requirements and operator workflow are
documented in [the paper-bot runbook](docs/operations/paper-bot-runbook.md).

## GitHub Actions API-backed paper runs

The repository includes a manual-only workflow at `.github/workflows/paper-trading.yml`.
Configure these GitHub repository settings:

- **Secret:** `QUANT_MARKET_DATA_API_KEY` — market-data key, sent only in an HTTP header.
- **Variable:** `QUANT_MARKET_DATA_BUNDLE_URL` — HTTPS GET endpoint returning the QUANT-M2 `schema_version: 1` JSON bundle.
- **Variable:** `QUANT_EXCHANGE_HOLIDAY_CSV_URL` — HTTPS URL for the complete official exchange holiday CSV.
- Optional variables: `QUANT_MARKET_DATA_AUTH_HEADER` (default `Authorization`) and `QUANT_MARKET_DATA_AUTH_SCHEME` (default `Bearer`).

The endpoint must already normalize licensed quotes, calibrated forecasts, PIT return history, sectors and incumbent tax-on-sale estimates into the QUANT-M2 v1 contract. Vendor-specific response formats need a provider normalizer; the API key alone cannot infer the provider schema.

Run **Actions → QUANT-M2 Paper Trading → Run workflow**. Initialize the account only on the first run and attest to the holiday file on every run. The workflow restores and persists the SQLite journal and manifest as a private GitHub Actions artifact. Artifacts expire after 90 days; the workflow fails closed if prior state is missing rather than silently resetting the account.

The input contract, data preparation requirements and operator workflow are
documented in [the paper-bot runbook](docs/operations/paper-bot-runbook.md).
For importing locally supplied NSE/BSE EOD CSVs into the canonical PIT store,
see [the local EOD ingestion runbook](docs/operations/eod-data-ingestion.md).
This import tool does not download data or promote source grades. Sample
risk/operating parameters are in `configs/paper_bot.yaml`.

See the [remaining-work register](docs/REMAINING_WORK_REGISTER.md) for the
implemented/partial/open workstreams and acceptance gates. The
[Indian-market data source catalogue](docs/operations/indian-market-data-source-catalogue.md)
records official NSE/BSE archive products, format transitions, structured API
limits, provider candidates, required data families and acquisition/permission
questions. The [historical-data vendor RFQ](docs/operations/historical-data-vendor-rfq.md)
contains a field-level sample request, licensing questions and vendor response
matrix. A public download or API endpoint is not a licence for systematic
collection, simulation or redistribution; source rights must be reviewed
before data is admitted to historical experiments.


## Canonical historical simulations

Historical evaluation uses the quant-m2-backtest command, which reuses the paper bot's scenario, optimizer, independent risk, paper broker and accounting stack across prepared point-in-time sessions. Each AUM/cost trial is stored in an append-only SQLite ledger and a JSON result report is generated. Prepared sessions may also supply a source-attributed categorical market state and same-session discovery signals: the routed family gates new entries while the complete PIT forecast/scenario universe and incumbent positions remain available to risk optimization. See [the route input contract](docs/operations/historical-simulation.md#optional-regime-to-strategy-entry-routing).

~~~bash
quant-m2-backtest \
  --bundle data/historical-sessions.json \
  --bot-config configs/paper_bot.yaml \
  --trial-ledger artifacts/historical/trials.sqlite \
  --journal-dir artifacts/historical/execution_journals \
  --output reports/historical-backtest.json
~~~

This is a prepared-session runner, not a raw bhavcopy-to-backtest pipeline. The local EOD importer does not yet create adjusted PIT bars, historical forecasts, return panels, benchmarks, tax estimates or complete simulation sessions. Those upstream data-preparation stages still need to be completed and source-reviewed. See docs/operations/historical-simulation.md for the precise contract and limitations. Historical runs are manual by design; no cron selects datasets or launches unreviewed trials.

## Historical data acquisition

The required exchange/vendor permissions, data coverage matrix, current NSE/BSE product routes and licence boundaries are documented in the [real-data acquisition plan](docs/operations/real-data-acquisition.md), [Indian-market source catalogue](docs/operations/indian-market-data-source-catalogue.md) and [vendor RFQ](docs/operations/historical-data-vendor-rfq.md). The [NSE research request pack](docs/operations/nse-data-for-research-request.md) is only for research that is genuinely academic and non-commercial; future commercial/client use needs separate written licence coverage.

## PIT data preparation workflow

The operator data path is deliberately staged: import a reviewed, source-authorized
effective-dated security master, export an as-of-date PIT universe, then batch
materialize PIT features. These tools preserve source hashes and permission
revision IDs; they do not fill missing quotes, restrictions, benchmarks, taxes
or inactive securities. See the [historical simulation runbook](docs/operations/historical-simulation.md)
and [remaining-work register](docs/REMAINING_WORK_REGISTER.md). Independent per-horizon OOS validation across separately frozen 21/63/126/189/252/378-session datasets is available through `quant-m2-validate-horizons`; see the [multi-horizon validation runbook](docs/operations/multi-horizon-validation.md).

## Paper-state backups

Install the project and use `quant-m2-state-backup` to create and verify a
checksummed archive of the full paper-state directory. Restore is deliberately
limited to a new, non-existent directory and does not authorize restarting the
paper bot. Archives are unencrypted and must be stored on encrypted, access-
controlled media. See the [paper-state backup and restore procedure](docs/operations/paper-bot-runbook.md#6a-create-and-verify-an-offline-paper-state-archive).

~~~bash
quant-m2-state-backup create --source-dir state/paper --archive /secure/offline/quant-m2-paper.zip
quant-m2-state-backup verify --archive /secure/offline/quant-m2-paper.zip
~~~

## What remains external

The runner does not fabricate data or forecasts. The operator must provide
licensed NSE/BSE quotes, a complete survivorship-safe PIT return panel,
reviewed distributional forecasts, sector classifications and tax-on-sale
estimates for incumbents. The repository contains a callable research
forecaster, but it does not ingest vendor data or produce session forecasts
automatically in this CLI. Licensed live exchange market-data connectivity is
also external.

The default paper broker uses a simplified, unverified fee estimate unless
a reconciled effective-dated fee schedule is configured. Daily-bar paper fills
are execution proxies, not exchange fills or evidence of real-world slippage.

## System boundaries

- `quant_next/bot`: operational decision cycle, JSON bundle loader and CLI.
- `quant_next/market_data`: feed interfaces and feed-reliability adapters.
- `quant_next/truth`: point-in-time security identity, prices, corporate
  actions, session calendars and historical data contracts.
- `quant_next/discovery` and `quant_next/portfolio`: forecasts, scenarios,
  target portfolio optimization and shared-capital competition.
- `quant_next/research`: PIT-aware factor construction, sector-neutral
  diagnostics and source-revision provenance.
  Regime-to-strategy routing policy is documented in
  [REGIME_STRATEGY_ROUTING.md](docs/research/REGIME_STRATEGY_ROUTING.md).
  PIT price-based discovery is wired through
  [PIT_DISCOVERY_PIPELINE.md](docs/research/PIT_DISCOVERY_PIPELINE.md).

  Independent family/router validation gates are set out in [INDEPENDENT_STRATEGY_VALIDATION_PROTOCOL.md](docs/research/INDEPENDENT_STRATEGY_VALIDATION_PROTOCOL.md).
- `quant_next/evaluation`: chronological validation, factor diagnostics,
  trial accounting, backtesting and promotion evidence.
- `quant_next/risk`: independent order authorization and halt controls.
- `quant_next/execution` and `quant_next/paper`: order lifecycle, paper
  fills, event journal and accounting delivery.
- `quant_next/accounting`: cash, NAV, tax lots, fees and policy-aware tax.

Run the full regression suite with:

~~~bash
python -m pytest -q
~~~

## Live deployment status

**Not approved for live trading.** Before live broker integration, the
project still needs an approved broker adapter, licensed live market data,
independently reviewed forecast calibration, broker order/fill reconciliation,
professionally verified statutory charges and tax policies, corporate-action
reconciliation, production monitoring and a prospective paper/shadow record.
Live routing must be a separately reviewed component, never a mode switch in
the paper bot.


## Real-data intake audit

Before a real-data experiment, copy `configs/historical_experiment_intake.template.json` to a private intake file, populate the evidence paths and reviewer attestations, then run:

~~~bash
quant-m2-audit-intake \
  --manifest configs/historical_experiment_intake.json \
  --repo-root . \
  --output reports/real-data-intake-audit.json
~~~

The auditor verifies required fields, source-permission metadata, file presence, path containment, evidence hashes, dataset status, and fail-closed readiness gates. Exit code 2 means blockers remain. Exit code 0 means only that the structural audit passed: the report status is still `REVIEW_REQUIRED`, `backtest_authorized` remains false, and a human must independently verify licence scope, authenticity, coverage and holdout controls. The auditor never changes the intake manifest or marks a dataset licensed.
