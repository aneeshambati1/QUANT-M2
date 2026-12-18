# Real historical data acquisition and experiment gate

**Status as of 2026-12-18: NOT READY FOR A REAL-DATA BACKTEST.** No exchange archive, benchmark history, historical quote set, delisted-inclusive universe, corporate-action set, or tax/fee evidence has been imported or independently cleared on this branch. The source catalogue and intake manifest below are planning controls, not permission records.

## What the experiment actually needs

| Dataset | Minimum acceptable evidence | What must not be substituted |
|---|---|---|
| Exchange sessions | Official dated session list, including special sessions | Weekday calendar plus guessed holidays |
| Historical universe | Point-in-time security/series membership, listings and delistings | Today's security file reused for all years |
| EOD price/volume | Raw exchange OHLCV/turnover and source/file hashes | Vendor-adjusted prices without adjustment provenance |
| Corporate actions | Effective/ex-date, ratio/amount, security identity, publication clock and source | Price-gap heuristics or backfilled adjustment guesses |
| Quotes for execution | Historical bid/ask and size at the decision time (or an explicitly approved execution-data specification) | Close/open/VWAP relabelled as bid/ask |
| Liquidity | ADV and volume computed from only prior available sessions; source-backed volume | Current ADV projected backward |
| Restrictions | Dated surveillance, suspension, price-band and buy/sell eligibility evidence | Current restrictions projected into the past |
| Sectors | Dated point-in-time sector membership/classification | Current sector classification applied retrospectively |
| Benchmarks | Official point-in-time NIFTY 500 TRI and an independently evidenced investable-universe benchmark | Price index substituted for total-return series |
| Tax and fees | Effective-dated tax/stamp/STT/GST/exchange/broker schedules and explicit assumptions | One constant cost rate for every historical year |

The canonical backtest bundle is intentionally strict. It will reject missing restrictions, missing tax inputs, incomplete ADV, unverified forecast eligibility and return panels with unknown availability.

Raw NSE/BSE daily parsers also apply shared cash-equity OHLCV sanity rules:
finite prices and turnover, positive OHLC values, internally consistent high/low
bounds, non-negative quantities/counts, and plausible delivery quantities and
percentages. Invalid rows are emitted as structured parse errors rather than
silently corrected. This is a row-level plausibility check only; it does not
authenticate an exchange file, establish publication time, prove historical
universe completeness, or grant any right to acquire/use the data.

## Lowest-cost academic route: NSE Data for Research

NSE's current Data for Research initiative says access is strictly for academic
and non-commercial use. Applicants complete the official Data Seeking Request
Form and send the request to `nseri@nse.co.in`. The form asks for institution,
project title, objective/relevance, data types, justification and period.
The NSE research-data list separates a first basket (free or at cost for
voluminous datasets) from restricted data. Its first-basket CM examples include
daily OHLC/turnover data, securities available for trading, Bhavcopy archives
and historical index data. This is not a blanket grant: the exact dataset,
delivery format, terms, retention and cost must be approved in writing.

**Use the request template:** [NSE Data for Research application pack](nse-data-for-research-request.md).

The initial request should seek daily reports, monthly reports and the
first-basket OHLC/turnover/security-availability history for an academic
non-commercial study. Ask NSE to confirm whether point-in-time security
masters, delisted names, corporate-action history, suspension/price-band
records and benchmark TRI can be supplied under the same approval. Ask about
order-book snapshots separately; the current research list says restricted
datasets are not public, so do not presume snapshots are eligible.

### Do not use the free NSE MCP as a backtest source

NSE's public MCP page states that the `nse-bhavcopy` service has five years of
EOD data for about 3,500+ listed equities, with daily OHLCV and up to three
months returned per history call. It also states that this feed has no
tick-by-tick or order-book data and that prices are not automatically adjusted
for splits/bonuses. More importantly, NSE describes this MCP as informational
and educational, not for commercial use, and its linked website Terms prohibit
using the content for virtual trading or simulation and prohibit systematic
automated collection. Consequently it is a learning/API-inspection route, not
a QUANT-M2 historical backtest feed, unless NSE provides separate written
permission for that intended use.

## Verified official acquisition routes

### NSE cash-market daily reports

The official [NSE All Reports page](https://www.nseindia.in/all-reports) lists the current `CM-UDiFF Common Bhavcopy Final (zip)`, the historical reports selector, the security file, surveillance indicators, security-wise delivery positions and related reports. The page marks the old CM Bhavcopy CSV and old Common Bhavcopy CSV as discontinued from **8 July 2024**; use the final UDiFF ZIP for the later format. The existing downloader understands the legacy pre-transition archive naming and the UDiFF `BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip` naming. Confirm the actual file and format for each date before a batch run.

The NSE also publishes an [EOD / historical data subscription page](https://www.nse.in/static/market-data/eod-historical-data-subscription). It describes EOD binary files as containing bhavcopy information plus security and trade details, and links technical specifications. Do not infer that the web-page CSV report is a licence for automated bulk extraction, research use, redistribution or production display.

### NSE data-access and indicative prices

NSE's [data and info-vending page](https://www.nse.in/static/nse-data-and-analytics/data-information-vending) lists EOD/historical data subscription and a domestic tariff effective **1 April 2026**. The published domestic tariff distinguishes:

- Capital Market EOD data: **₹1,00,000 per annum per site**, excluding applicable taxes.
- Historical Trade Data (student/researcher category): **₹22,000 per annum** for Capital Market, excluding applicable taxes.
- Historical Order & Trade Data: **₹12,50,000 per annum** for a single Capital Market site, or **₹31,30,000** for global/multiple-site usage, excluding applicable taxes.

These are distinct products. The linked [NSE Capital Market historical-data technical specification](https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Data_details_CM_1.pdf) describes six directories: Bhav Copy, Index, Masters, Snapshots, Trades and Circulars. Its Snapshots directory contains discrete complete limit-order-book snapshots at selected times; the document explains that these can support bid-ask spread and market-impact analysis. That is materially more useful than an OHLC-only file, but it is not a continuous quote stream.

Do not assume that this technical specification is the exact delivery package covered by the current ₹22,000 student/researcher tariff line. The technical specification is an older document; the current tariff and exact order must be confirmed with NSE. Ask in writing whether the student/researcher product includes all six directories, what years/security coverage are available, snapshot frequency/depth, whether deleted/delisted securities and corporate-action history are included, and whether the permitted academic use explicitly includes this historical simulation. NSE's page gives `marketdata@nse.co.in` and `+91-22-2659 8385` for subscription enquiries.

### NSE corporate data and EOD corporate announcements

NSE's separate [Corporate Data subscription page](https://www.nseindia.in/static/market-data/corporate-data-subscription) lists company fundamentals, corporate announcements and shareholding-pattern data. The page inspected on 18 December 2026 publishes a domestic Corporate Data fee of INR 10,60,000 and an international fee of USD 17,500. It separately lists an EOD Corporate Announcement product delivered over SFTP after 8:00 PM IST, with a published annual domestic fee of INR 5,00,000 and international fee of USD 8,000. The page was updated 11 June 2026.

These are distinct products and should not be conflated with the EOD price archive or the student/researcher historical-trade tariff. Confirm current availability, tax treatment, date coverage, correction/availability clocks, delivery specifications and whether a non-commercial historical backtest is within the written agreement before budgeting or ingesting any files.
NSE's [Data Sharing & Usage Policy](https://www.nseindia.in/static/market-data/nse-data-policy) describes restrictions on usage, sharing, distribution and redistribution. Its non-commercial researcher provisions call for an underlying agreement/undertaking and confidentiality declaration; research requests are routed through the exchange's Economic Policy Research Department. A public download link is not a substitute for that written permission.

### NSE Indices / benchmark series

The [NSE Indices Historical Data page](https://www.niftyindices.com/reports/historical-data) exposes historical index data and a separate Total Returns Index / Net Total Returns Index CSV interface. The [NIFTY 500 factsheet](https://www.niftyindices.com/Factsheet/ind_nifty_500.pdf) identifies NIFTY 500 TR as an index variant. NSE Indices states that index data is a paid subscription and that use of index data/name/indices requires a licence or subscription. Its [website terms](https://www.niftyindices.com/terms-of-use) prohibit systematic or automated data collection without express written consent. Do not scrape the historical page or generate a synthetic TRI from price-index closes.

### BSE

BSE's [Information Products page / tariff documents](https://www.bseindia.com/) distinguish EOD bhavcopy, historical OHLC, reference/master and redistribution products. The latest tariff document located during this check is dated **February 2025**; it lists EOD Bhavcopy at ₹35,000 per year for individual use and ₹1,50,000 for redistribution, and historical stock OHLC at ₹75,000 per year, before taxes. These values are dated, not confirmed as the current December 2026 tariff. Obtain a current written quote before planning BSE ingestion.

### BSE Self Data Feed portal

BSE's [Self Data Feed portal](https://marketdata.bseindia.com/) now presents a direct data-delivery route with registration and KYC, data-plan selection, pricing/agreement and payment steps. Its product families include equity, equity derivatives, corporate data, index OHLC and delayed data, and it advertises limited free-trial access for selected feeds.

Treat this as a commercial acquisition portal, not an unrestricted public download endpoint. Register only with the correct individual/entity details. Before purchase, request an itemized sample-and-coverage matrix for EQ and inactive/delisted securities, effective-dated masters, corporate actions, historical restrictions, sector history, correction files, historical date span, API limits and backtest/paper-use rights. No account has been registered and no trial or paid feed has been activated by this repository work.

### SEBI source directory

SEBI's [Equity Cash Market data curation page](https://www.sebi.gov.in/curation/equity_cash_market.html) lists exchange routes for daily transaction data, security-wise price/volume and deliverable position data, and monthly/yearly/high-low reports. It is a source directory, not a data licence or complete daily point-in-time universe.

## Permissions and ingestion sequence

1. Select an intended research scope and exchange. Prefer a single exchange first; do not silently blend NSE and BSE listing/series definitions.
2. Obtain the relevant current data specifications and written permitted-use terms from the exchange/data provider. Confirm specifically: historical date span; per-security coverage; field list; quote depth and timestamp semantics; use for internal quantitative research/backtesting; permitted storage/retention; whether derived outputs may be retained; and redistribution restrictions.
3. Record the signed agreement/undertaking SHA-256, source ID, exact data types and review reference in the PIT SourceRegistry using `quant-m2-data register-source`. Do not use a self-entered `license-tag` as a substitute for the actual document or review.
4. Acquire only the authorised range and formats. Archive original bytes, source URL/reference, file name, acquisition time, byte count and SHA-256. Keep failed dates explicit.
5. Create an official session CSV and a historical instrument/session status CSV from source evidence. Use stable PIT security IDs, not current ticker strings.
6. Ingest raw EOD files, then reconcile coverage. Add corporate actions and the universe before materializing adjusted bars/features.
7. Add benchmark TRI, execution inputs, restrictions, sector history, tax and fee schedules only when their source/availability/permission records exist.
8. Train forecasts on matured chronological windows, perform independent model review, assemble paper-compatible sessions and only then run the preregistered grid.

## Current acquisition decision

The first route is the **NSE Data for Research application**, not a purchase. NSE says this programme is strictly academic/non-commercial and its first-basket dataset list includes daily OHLC/turnover, securities available for trading, Bhavcopy archives and historical index data, either free or at cost for voluminous datasets. Submit the application pack and ask NSE to confirm exactly which fields are approved, whether volume charges apply, and whether use for a historical research simulation is permitted. The application has not been submitted and approval is not guaranteed.

Only if the approved research basket is insufficient should you ask for a written quote for the student/researcher Historical Trade Data or a separate EOD/order-book product. Do not purchase BSE or high-frequency/order-level data until the research question actually requires it. Do not use the free NSE MCP feed as a workaround: its use restrictions do not permit a historical simulation.

## Files to use

- Machine-readable source catalogue: `configs/data_source_catalog.json`.
- Intake manifest template: `configs/historical_experiment_intake.template.json`.
- NSE application template: [Data for Research request pack](nse-data-for-research-request.md).
- Import/runbook: [EOD data ingestion](eod-data-ingestion.md).
- Coverage gate: [historical coverage audit](historical-coverage-audit.md).
- Experiment input and execution contract: [historical simulation](historical-simulation.md).

No real-data backtest, alpha claim, profitability claim, promotion or live order is made by this document.


## Permission and evidence typing in the intake manifest

Each dataset record must declare its exact data_type, SHA-256 of the referenced file/directory, and a reviewed source ID whose permission record explicitly covers that type and backtest use. The calendar, historical universe, round-trip cost assumptions, duration calibration and OOD calibration have separate required source types. One broad source ID or an EOD-only permission record must not implicitly authorize quotes, corporate actions, benchmarks, sectors, taxes or execution assumptions. The experiment manifest must also declare permission_evaluation_at, the timezone-aware date/time the licensed data will actually be accessed or used. Each source permission's reviewed_at/valid_from must be no later than that timestamp and valid_to (when present) must not precede it.

For raw EOD, record both the archive-directory hash and the separate JSONL file-manifest hash. The auditor rejects absolute/traversal paths, symlinked manifests/artifacts and symlinks nested inside dataset directories. It remains a structural check: it cannot decide whether a licence document legally covers an intended activity or whether a vendor archive is complete.

## Structural intake audit

The repository now includes `quant-m2-audit-intake` to check a completed intake manifest before an analyst starts data preparation. It inventories each required artifact, hashes files/directories deterministically, rejects path traversal and symlinks, checks reviewed source-permission fields, and requires all readiness attestations. Example:

~~~bash
quant-m2-audit-intake \
  --manifest configs/historical_experiment_intake.json \
  --repo-root . \
  --output reports/real-data-intake-audit.json
~~~

A successful structural audit returns `REVIEW_REQUIRED`, never `READY`. It cannot authenticate a legal agreement, verify that the provider's historical universe is complete, validate adjustment methodology, or guarantee a sealed holdout. Those remain independent human/data-owner reviews. The template in `configs/historical_experiment_intake.template.json` remains fail-closed and is not populated with invented approvals.
