# Indian-Market Data Source Catalogue for QUANT-M2

**Checked:** 18 December 2026  
**Purpose:** Identify source-backed NSE/BSE data routes, formats, product scope and gaps for a licensed, point-in-time historical research dataset.

This is an acquisition catalogue, not a licence grant. A public website URL, downloadable file, browser-accessible API or provider capability does not establish permission for automated collection, virtual trading, simulation, commercial use, redistribution or long-term storage. Before acquisition at scale, obtain written terms that explicitly cover QUANT-M2's intended research/backtest/paper use.

## 1. Official NSE sources

### 1.1 All Reports and historical reports

Official page: [NSE All Reports](https://www.nseindia.in/all-reports)

The page provides current and historical report selectors for equities and indices. The current report page inspected on 18 December 2026 displayed, among other files:

- CM-UDiFF Common Bhavcopy Final (ZIP).
- Full Bhavcopy and Security Deliverable data (CSV).
- Security-wise Delivery Positions.
- Daily Volatility.
- Price-band changes from the next trade date.
- Surveillance indicators and security master files on the dated report page.
- Security listings, auction and short-selling-related reports.

Observed current UDiFF archive example:

`https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261218_F_0000.csv.zip`

The page states that the older CM Bhavcopy CSV/common CSV formats were discontinued from **8 July 2024** and directs users to the UDiFF common bhavcopy. The parser should retain separate, versioned pre-transition and UDiFF adapters; do not assume that one CSV schema works across the transition.

Other dated report examples observed on the official page:

- Delivery positions: `MTO_18122026.DAT`
- Daily volatility: `CMVOLT_18122026.CSV`
- Price-band changes: `eq_band_changes_18122026.csv`

A single day's report does not prove complete historical availability, delisted-security coverage, publication time or permitted systematic use. For each requested year and report type, confirm archive availability and the applicable terms.

### 1.2 NSE Data & Analytics subscription

Official product page: [NSE Data and Info Vending](https://www.nse.in/static/nse-data-and-analytics/data-information-vending)

The page identifies NSE Data & Analytics products for Capital Market, F&O, currencies, debt, commodities and corporate data. It links EOD/historical-data subscriptions, corporate-data subscriptions, data subscription fees and an order form.

The page says the pricing schedule is effective **1 April 2026** and was updated **24 April 2026**. Download the current domestic and international tariff directly from the page before budgeting; do not reuse old third-party quotations or historical tariff copies.

Official links:

- [EOD/historical data subscription](https://www.nse.in/market-data/eod-historical-data-subscription)
- [Data subscription fees](https://www.nse.in/market-data/data-subscription-fees)
- [Customer order form template](https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Customer%20Order%20Form%20Template.xlsx)

Questions to ask NSE Data & Analytics in writing:

1. Which exact years, exchanges/segments and securities are included?
2. Are delisted, suspended and non-survivor securities included?
3. Are historical security masters and series/status changes included with effective dates?
4. Are corporate actions and historical adjustment factors included?
5. Are historical order-book snapshots, quote depth and trade files included in the quoted product, at what frequency/depth?
6. Are special sessions, price-band changes, surveillance flags and delivery files included?
7. Do the terms explicitly permit non-commercial academic research, automated ingestion, historical simulation/backtesting and storage of derived features?
8. What is the correction/revision policy and what publication/availability timestamps accompany each file?

Do not assume that a technical product specification is automatically included in a different student/researcher tariff line. Obtain an itemized written quote and scope.

### 1.3 NSE corporate data and EOD corporate announcements

Official page: [NSE Paid Corporate Data](https://www.nseindia.in/static/market-data/corporate-data-subscription)

The page inspected on 18 December 2026 (updated 11 June 2026) lists a Corporate Data product covering company fundamentals, corporate announcements and shareholding pattern, with published fees of INR 10,60,000 domestic / USD 17,500 international. It separately lists an EOD Corporate Announcement product delivered by SFTP after 8:00 PM IST, with published annual fees of INR 5,00,000 domestic / USD 8,000 international.

Treat these as distinct products. Ask for the exact retrospective date range, correction policy, filing-publication timestamp semantics, delisted issuer coverage, machine-readable formats, storage/retention rights and permitted internal research/backtest/paper use. Do not infer that the EOD product contains the full historic financial statement panel or filing clocks required for PIT fundamental features.

### 1.3 NSE Indices / benchmark TRI

Official page: [NSE Indices historical data](https://www.niftyindices.com/reports/historical-data)

QUANT-M2 needs a total-return benchmark series such as NIFTY 500 TRI, with source and licence evidence. Do not substitute a price-index close for a total-return series and do not manufacture a TRI from price-only index data without a verified dividend/constituent methodology.

Confirm separately the exact index variant, date coverage, correction policy and licence/use rights.

## 2. Official BSE sources

### 2.1 BSE Bhav Copy

Official page: [BSE Bhav Copy](https://www.bseindia.com/markets/marketinfo/bhavcopy)

The page exposes latest and historical bhavcopy selection. The current page inspected on 18 December 2026 displayed an Equity UDiFF file, for example:

`https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_20261218_F_0000.CSV`

Format guide:

[ BSE UDiFF Bhav Copy format](https://www.bseindia.com/downloads1/UDiFF_BhavCopy_format.xlsx)

BSE's page also states that the prior standardized equity bhavcopy filenames were discontinued from **8 July 2024**. Retain separate parser versions for the legacy and UDiFF eras.

### 2.2 BSE historical-data product scope

Official BSE product page: [BSE Market Data Products](https://beta.bseindia.com/market_data_products.html?flag=real)

The product description states:

- Historical end-of-day trading price/volume data is available since **1990**.
- Daily order-book and trade-book data is available since **2003**.
- Historical corporate results, shareholding pattern and corporate actions are available since **2006**.
- Daily EOD reference files include segmentwise masters.
- EOD sectorwise classification is listed as a product offering.

These are product-level statements, not a guarantee that every file, security, venue state or field is complete in every year. Request a sample delivery and a coverage matrix before purchase.

The BSE page links the data-seeking request form for research/analysis and the tariff document:

- [BSE research/analysis data-seeking form](https://beta.bseindia.com/downloads1/Data_seeking_Purpose_Research.pdf)
- [BSE information products tariff (February 2025 copy)](https://beta.bseindia.com/downloads1/Information_Products_Pricing_Sheet.pdf)

The tariff link inspected is dated **February 2025**. Treat it as an older reference only and request the current price and product scope in writing. Do not quote its prices as current.

BSE lists business-enquiry contact `datafeed.sales@bseindia.com` and technical/operations contact `datafeed@bseindia.com` on the official product page. Confirm current contact details before sending a request.

### 2.3 BSE Self Data Feed portal

Official portal: [BSE Self Data Feed](https://marketdata.bseindia.com/)

The portal currently describes a direct API/data-delivery route for equity, equity derivatives, corporate data, index OHLC and delayed data. Its stated onboarding sequence is registration, KYC, plan selection, pricing/agreement and payment. Selected feeds advertise limited free-trial access.

This is a registered data subscription channel, not an unrestricted public endpoint. Request test credentials, schema/manuals, complete sample files, historical backfill coverage, correction and revision semantics, rate limits, price-band/surveillance fields, corporate action and issuer filing coverage, and explicit backtest/paper-use rights. No account has been registered and no trial has been activated by this repository work. The February 2025 BSE tariff linked elsewhere in this catalogue is not a current quote.

## 3. Structured NSE/BSE web APIs discovered through Firecrawl

The connected Firecrawl Alexandria catalogue exposes provider capabilities against the exchanges' own public websites.

| Provider capability | Useful fields | Declared limits / caveats |
|---|---|---|
| NSE `equities/historical_prices` | One symbol/series daily OHLCV | Known symbol; maximum 366-day window per call; newest-first. Not a complete all-stock archive. |
| NSE `equities/corporate_actions` | Dividends, bonuses, splits, rights, demergers and event dates | One known symbol per lookup; full history published by the source for that symbol. |
| NSE `equities/quote` | Current quote, ISIN, listing date, active series, status, volume, delivery, order-book totals, sector | Current/live or edge-cached information; not a historical PIT master. |
| NSE `equities/announcements` | Company filings/announcements | Known symbol and bounded date window; source publication and ingestion timing must be preserved. |
| BSE `securities/get_price_history` | OHLC, WAP, volume, turnover, trades and delivery | Known six-digit scrip code; daily/monthly/yearly and paginated. Verify per-call and page limits from live contract. |
| BSE `securities/get_corporate_actions` | Dividend/action history, upcoming board meetings and annual report links | Known scrip code; source publication timing must be recorded. |
| BSE `securities/get_quote` | ISIN, group, industry, current quote, delivery, price band and ratios | Current quote/security details, not a historical universe reconstruction. |

These capabilities are useful for symbol resolution, targeted corroboration, recent company context and limited data experiments. They do not replace a bulk licensed exchange archive. Per-security API queries also need careful rate/volume management and terms review before automated collection.

### 3.1 Live provider pilot (18 December 2026)

The connected structured-data provider was exercised against both exchanges for Reliance Industries (NSE symbol `RELIANCE`; BSE scrip `500325`) over the requested 18 December 2025–18 December 2026 window:

| Test | Observed result | Engineering implication |
|---|---|---|
| NSE historical prices | HTTP 200; 70 daily rows returned for the requested one-year window | The 366-day per-call limit is not the same as guaranteed full trading-session coverage. Reconcile expected exchange sessions and page/window completeness. |
| NSE corporate actions | 28 actions returned; includes dividend, bonus and demerger events, with ISIN and event dates | Useful for a targeted action cross-check, but event publication/availability timestamps still need separate evidence. |
| BSE daily history | HTTP 200; 31 rows in the returned page, with pagination indicated; includes WAP, turnover, trade count, delivery quantity and delivery percentage | Pagination must be followed to completion and coverage reconciled. BSE delivery fields are useful but cannot be inferred for NSE where not returned. |
| BSE corporate actions | Action records plus annual-report links, with records reaching back decades | Useful for primary-document discovery and targeted checks; report availability and action coverage still need validation. |

The same date's NSE and BSE OHLC values were not identical (for example, the returned close was 1,246.00 on the NSE response and 1,245.75 on the BSE response). Do not silently average or overwrite exchange-specific observations. Preserve exchange, source, timestamp, file/response hash and the source's own field semantics; reconcile only under a documented cross-venue rule.

This was a one-security provider smoke test, not a full data acquisition. No broad universe download or historical bulk import was performed. The connected provider returned the data through the Firecrawl/Alexandria integration; this does not establish that QUANT-M2's source licence registry has authorized persistent storage, automated collection, backtesting, or redistribution. Do not insert these records into the PIT store until those rights and the required archival/provenance contract have been reviewed.

### 3.2 Provider not selected: EODHD

The connected catalogue's live `eodhd/exchanges/list` call returned 70 exchanges but did not include India, NSE or BSE. Although its generic documentation describes global EOD, corporate-action and delisted-ticker capabilities, this observed exchange list is insufficient evidence of Indian cash-equity coverage. EODHD is therefore **not selected** for the initial NSE/BSE dataset unless it later supplies explicit exchange codes, sample ISIN/symbol coverage and written licence terms for the intended use.


## 3.3 Commercial and specialist vendor shortlist

Checked against public provider pages on 18 December 2026. These are **leads for a sample-and-licence review**, not approved sources. Public headline claims and consumer subscription pricing do not prove complete PIT history, server-side ingestion rights, or permitted use in a client-portfolio analytics service.

| Candidate | Publicly documented capability | Public price/term observed | QUANT-M2 assessment |
|---|---|---|---|
| [NSE Data & Analytics](https://www.nse.in/static/nse-data-and-analytics/data-information-vending) | Official NSE EOD/historical data, corporate data, and subscription products | Current fee schedule is linked on the NSE page; it must be downloaded and interpreted for the exact product and customer class | Primary source to quote for NSE EOD, dated security master, CA, surveillance and benchmark series. Ask for a delisted-inclusive archive and exact research/backtest/paper permissions. |
| [BSE Market Data Products](https://www.bseindia.com/marketdata-products) | Official BSE EOD and reference files; historical EOD trading data stated since 1990; daily order-book/trade-book history since 2003; historical corporate results/shareholding/actions since 2006 | Current domestic tariff and research/analysis request form are linked from the official page; request an itemized current quote | Primary BSE source candidate. Need actual coverage matrix, delivery samples, effective-dated security master and written rights. |
| [EODData NSE](https://www.eoddata.com/products/historicaldata.aspx) | Advertises up to 30 years of EOD history; public description says EOD history is cleaned for spikes/anomalies and adjusted for splits. Intraday history is stated unadjusted, with split history available separately | Public tariff lists NSE: 5 years US$25; 10 years US$50; 15 years US$75; 20 years US$100; 25 years US$125; 30 years US$150. The same site also exposes per-symbol history purchase links, so confirm exactly what each tariff tier contains before relying on the exchange-level price | Strong low-cost sample candidate for NSE close/EOD. Do not assume delisted coverage, dividend-adjusted returns, corporate-action completeness, stable ISIN mapping, historical restrictions or bulk/server licence. |
| [Accelpix Pix Connect](https://accelpix.com/pricing/) | Public page states adjusted EOD backfill; Pix APIs for custom applications; up to 15 years EOD on higher tiers; historical adjustment claims across data resolutions | Listed per segment/month incl. GST: Smart ₹1,599 (10 symbols, 5y EOD); Elite ₹2,099 (60 symbols, 12y); Pro ₹2,499 (200 symbols, 15y); Ultimate ₹3,499 (300 symbols, 15y); Pix One ₹9,999 (500 symbols on one segment, up to 2,000 across four) | Best specialist API/sample conversation for adjusted EOD and later tick/one-minute feeds. The public retail plans' symbol concurrency is not an all-universe bulk archive. Ask for an institutional bulk history package, API/backend rights, all EQ securities and inactive/delisted symbols. |
| [TrueData Market Data API](https://www.truedata.in/products/marketdataapi) | Public documentation lists NSE Cash EQ, NSE indices, NSE F&O, BSE equity and MCX; real-time streaming, REST chart data including EOD, bid/ask and depth where available; separate corporate announcements/data APIs | Public Velocity plans show segment-level subscription pricing, but this is not a verified price for a full historical bulk API/data licence | Useful candidate for current feed, quote/depth, corporate disclosures and a possible live/paper source. Its public compliance page says data is licensed for individual/institutional internal use and redistribution/resale/public sharing requires prior written approval. Historical depth and automated archive rights are not established by the pages reviewed. |
| [Accord Fintech / ACE Datafeed](https://www.accordfintech.com/market-data-feed) | Says it is an authorized BSE/NSE/MCX/NCDEX feed vendor; lists intraday/EOD prices, BSE EOD corporate action, company financials (latest 5 years and 8 quarterly results) and corporate disclosures | Quote/enquiry required; no comparable public bulk-historical price was found | Useful supplemental market/corporate/fundamental feed. Ask for the exact NSE/BSE data history, delisted archive, timestamps, API/bulk export and licensing. |
| [Global Datafeeds](https://globaldatafeeds.in/) | Public page describes it as an authorized real-time vendor for NSE/BSE/MCX segments and fundamentals | Quote required | Candidate for an authorized live feed only until historical depth, corporate actions, delisted history and server use are proven. |

Use the [historical-data vendor RFQ](historical-data-vendor-rfq.md) when requesting provider samples and quotes. It states QUANT-M2's actual data families and future internal/client-portfolio analytics questions so the vendor can answer against one consistent specification.

**Important provider distinction:** EODData (eoddata.com) and EODHD (eodhd.com) are different vendors. EODData's public NSE page lists NSE tickers including RELIANCE, TCS and INFY, and advertises 30-year exchange history. EODHD's live exchange catalogue call in this review did not return an India/NSE/BSE exchange code, so EODHD is not shortlisted for the initial Indian cash-equity archive.

### Vendor sample acceptance gate

Before any purchase or bulk collection, request the following in writing and obtain a machine-readable sample:

1. A random sample of at least 20 active NSE EQ instruments and 20 active BSE equity instruments, plus at least 10 suspended/delisted/renamed cases. Include RELIANCE, TCS and INFY as ordinary liquid symbols, not just index constituents.
2. At least 15 years of daily EOD per symbol (or the provider's full available history), with raw OHLCV, turnover, trades and any delivery fields. Include BSE/NSE exchange and series codes, ISIN, currency and source identifiers.
3. Separate historical active and inactive symbol/security masters with effective listing, suspension, series-change and delisting dates; demonstrate symbol rename and ISIN continuity without silently merging different securities.
4. Corporate-action sample containing split, bonus, dividend, rights, demerger and merger. Provide the unadjusted EOD prices, adjustment factors, action types, announcement/publication time, ex-date, record date and the convention used for adjusted prices. Show whether dividend-adjusted and split-adjusted close are distinct fields.
5. A sample of dated surveillance/restriction/price-band/buy-sell permission fields and effective/availability timestamps.
6. If the provider claims execution-quality data, a historical bid/ask + sizes + timestamps sample, or historical order-book/trade data. OHLC and VWAP are not substitutes for quote depth.
7. NIFTY 500 TRI or equivalent benchmark coverage and historical sector/classification revisions. If not supplied, state this explicitly.
8. File/API schemas, pagination and rate limits, bulk delivery options, publication and correction SLA, revision policy, missing-value rules, archive hash support, and one full sample day before/after a corporate action.

No provider is admitted into SourceRegistry as approved historical research/backtest input until the sample is reconciled against primary exchange evidence and the exact licence use is reviewed.

## 4. Required QUANT-M2 dataset matrix

| Data family | Required fields/evidence | Preferred acquisition route |
|---|---|---|
| Exchange calendar | Official session dates, special sessions, closures, timezone and source hash | Exchange calendar/archive with permission |
| Historical security universe | Stable ISIN/economic-security identity, exchange listing, ticker, series, board/status, listing/delisting effective dates | Licensed NSE/BSE master/archive |
| Raw EOD | OHLC, last/previous close, volume, turnover, trade count, delivery quantity/percent, currency, file date/hash | NSE/BSE UDiFF/legacy archives under permitted terms |
| Corporate actions | Action type, announcement/publication time, ex/record/effective dates, ratio/amount, source and share-basis convention | Exchange corporate-action history and primary issuer filings |
| Historical quotes | Bid/ask prices and sizes at a defined decision time, timestamp, venue and quote source | Licensed order-book/quote archive or approved substitute specification |
| Liquidity | Prior-session ADV/turnover, volume, free-float/market cap if available, calculation window and source revisions | Derive from PIT raw history, supplemented with licensed reference data |
| Restrictions | Surveillance status, suspension, price bands, buy/sell permission, auction-only status and effective/availability clocks | Dated official exchange reports/circulars |
| Sector/industry | Classification, effective-from/to and source availability | Dated exchange/reference/issuer source |
| Fundamentals/events | Quarterly/annual statements, actuals, consensus estimates, filings and timestamps | Licensed PIT vendor/exchange/issuer archives |
| Benchmark | NIFTY 500 TRI and investable-universe benchmark, including methodology and licence | NSE Indices subscription/approved data source; construct investable benchmark from admitted PIT universe |
| Costs/taxes | Effective dates, charge codes/rates, exchange/broker source, policy version and review record | Broker contract notes and primary legal/exchange schedules |

A historical feature is eligible only when its effective time, public-availability time and system-ingestion time satisfy the decision cutoff. Uncertain availability must be conservatively lagged or marked ineligible.

## 5. Acquisition sequence

1. Freeze the initial exchange, date range, universe and intended research use.
2. Send NSE/BSE data-seeking/subscription requests with a field-by-field specification.
3. Obtain written permission covering automated ingestion, historical research/backtesting, retention and paper simulation.
4. Request sample archives for pre- and post-UDiFF transition dates, plus a sample of delisted/suspended securities and corporate actions.
5. Compare sample coverage, schema, timestamps, corrections, universe completeness, and costs across providers.
6. Choose one primary source per data family and a second source only where it adds necessary corroboration.
7. Register permissions in QUANT-M2's SourceRegistry before importing data for backtesting.
8. Preserve original files, hashes, request references, receipt times and parser versions.
9. Run row-level parse checks and session/instrument coverage audit.
10. Do not set the intake manifest's readiness gates to true until the source rights, evidence and completeness have been independently reviewed.

## 6. What the current QUANT-M2 repository can and cannot do with the data

Already present on the latest development branch:

- Versioned NSE/BSE local-file parsing and ingestion entry points, plus explicit-session NSE and BSE UDiFF public-report downloader commands guarded by source-registry and operator-attestation checks.
- Raw archive/provenance and parser error/quarantine records.
- PIT security identity, source registry and effective/public/ingestion clocks.
- PIT universe builder and historical coverage auditor.
- Corporate-action data structures and a separate adjustment/research boundary.
- Historical discovery handoff and canonical prepared-session backtester.

The follow-on engineering branch now supports both legacy BSE cash bhavcopy columns and the current BSE UDiFF equity schema in `BSEBhavcopyProvider`. The adapter maps `TradDt`, `ISIN`, `TckrSymb`, `SctySrs`, OHLC, volume, turnover and trade-count fields separately; `FinInstrmId` is retained as an exchange instrument identifier and is never treated as an ISIN. Unit tests cover the current sample layout and canonical PIT ingestion. This parser support does not establish source permission or full historical coverage.

Still required:

- Operate the available public-report downloaders only after the exact source permissions and exchange calendars are registered; add connectors only for products not covered by those public-report routes.
- Complete delisted-inclusive security master and session universe.
- Independently validated corporate-action adjustment factors.
- Complete benchmark and historical quote/restriction/fee/tax archives.
- A reproducible assembler from raw PIT facts to full canonical backtest sessions.
- A reviewed historical dataset intake report before any strategy-performance conclusion.

## 7. Non-negotiable safeguards

- Do not equate accessible downloads with licensed use.
- Do not use a live quote or current security master to backfill historical facts.
- Do not turn OHLC/open/close/VWAP into bid/ask prices or book depth.
- Do not project today's surveillance, sector, liquidity or constituent data backwards.
- Do not silently fill missing sessions, returns, prices or corporate-action factors.
- Do not claim survivorship-free coverage without a delisted-inclusive historical universe and coverage evidence.
- Keep raw files immutable; corrections create new revisions.
- Keep the source's public availability and the system's ingestion timestamp separate.
- Keep all data and forecast gaps visible in the final report.
