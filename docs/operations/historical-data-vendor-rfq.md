# QUANT-M2 — Indian Equity Historical Data Vendor RFQ

**Document date:** 18 December 2026  
**Requester:** QUANT-M2 research project  
**Market:** India — NSE and BSE cash equities  
**Decision:** Request samples and a written quote only; no vendor is selected or authorized by this document.

## 1. Project description and intended data use

QUANT-M2 is a research and paper-trading system for Indian listed equities. It requires point-in-time historical data for reproducible portfolio research, historical simulation, model training and paper/shadow operation.

The initial use case is internal quantitative research and paper simulation. A future version may operate analytics or portfolio decisions on client portfolios. Raw exchange data is not intended to be resold or publicly displayed. The vendor must nevertheless state whether the contemplated internal research, server-side ingestion, derived features, client-portfolio decision support, paper/shadow use and any eventual commercial deployment are covered by the offered licence. Do not infer permission from a consumer trading-plan subscription.

No vendor credentials or API keys should be sent by email. We can evaluate sample archives and a documented test endpoint before requesting production credentials.

## 2. Quote requested

Please quote each data family separately, with one-time, monthly and annual fees where available. State all exchange fees, vendor fees, taxes, onboarding charges, historical archive fees, API charges, per-symbol charges, concurrency limits and minimum contract periods separately.

### A. Historical daily market data

- NSE Cash Market, EQ series at minimum; state whether BE, SME and other series are available separately.
- BSE equity segments and security groups, with series/group identifiers.
- Prefer the full 31-year study period **01/12/1995–30/11/2026**, or the maximum complete history available, with a dated per-exchange/per-security coverage matrix. Also quote a five-year pilot separately if the full archive is delivered in stages.
- Raw OHLC, previous close, last/close, volume, turnover, trade count, VWAP/WAP and delivery quantity/percentage where published.
- Original exchange file/record identifiers and source revision timestamps.
- Both unadjusted and adjusted series, if available, with adjustment fields and methodology documented separately.

### B. Historical security master and universe

- Active, inactive, suspended, delisted and renamed instruments.
- ISIN, exchange symbol/scrip code, series/group, instrument type, listing date and delisting/suspension dates.
- Effective-from/effective-to and source-publication/availability timestamps.
- Symbol changes, ISIN changes, mergers, demergers and relistings.
- Confirmation whether the archive preserves securities that no longer trade today (not only the current universe).

### C. Corporate actions

- Dividends, splits, bonuses, rights, buybacks, mergers, demergers, consolidations and other capital changes.
- Announcement timestamp, exchange filing timestamp, ex-date, record date, payment date, ratio/amount, face value and source link/ID.
- Raw and adjusted price conventions, adjustment factor history, and whether cash dividends are included in total-return adjustment.
- Correction/revision history for actions entered late or revised.

### D. PIT fundamentals, disclosures and classifications

Please quote separately for:
- Quarterly and annual financial statements, standalone and consolidated.
- Shareholding patterns, pledge data, insider/promoter disclosures and company announcements.
- Sector/industry classifications and their effective dates/revisions.
- Earnings dates, actuals and consensus estimates, including publication timestamps if available.

### E. Restrictions and execution evidence

Please state whether the package includes:
- Dated price bands, surveillance/GSM/ESM/T2T status, suspension and auction-only flags, trading-side permission and effective timestamps.
- Historical bid/ask prices and sizes at defined timestamps.
- Historical order-book snapshots and trades, including depth/frequency.
- If no historical quotes or order books are supplied, please state that explicitly and quote any alternative execution/impact product.

### F. Benchmark and reference data

- NIFTY 500 TRI and any other total-return benchmark series.
- Historical index constituents and effective-from/effective-to dates.
- Free-float and full market-cap history, if available.
- Exchange calendar, special sessions and holiday revisions.

## 3. Mandatory sample delivery

Please provide a sample before a final order or long-term commitment:

1. A full day's NSE and BSE cash-market files for a representative session.
2. At least 20 common active stocks across each venue.
3. At least 10 inactive/delisted/suspended/renamed cases.
4. One pre- and post-split/bonus example, one dividend example and one merger/demerger example.
5. A historical security-master snapshot with effective dates.
6. A sample quote/depth file if such coverage is being offered.
7. A small benchmark/constituent sample.
8. Schemas, data dictionary, timezone, numeric precision, null rules, checksums and correction policy.

Please include a coverage matrix by year, exchange, security status, data family and field. A one-symbol demo or a current quote is not sufficient to establish bulk-history completeness.

## 4. Licence and permitted-use questions — answer each separately

Please confirm whether the proposed contract permits:

- Automated programmatic downloads/REST/WebSocket/FTP ingestion by a server-side research application.
- Storage of immutable raw source files and derived normalized PIT tables.
- Long-term retention, backup and disaster-recovery copies.
- Research, machine learning/model training, historical backtesting, walk-forward validation and paper/shadow simulation.
- Use of derived signals, scores and portfolio decisions in internal workflows.
- Future client-portfolio analytics/decision support, where raw exchange data is not redistributed or displayed.
- Cloud/VPS deployment and use from GitHub Actions or other CI jobs, where only derived test outputs are retained.
- Sharing of derived non-reconstructable outputs with authorized users.
- Use of the data across both NSE and BSE where a security is listed on both.
- Any prohibited uses, geography restrictions, concurrency limits, user/device restrictions, attribution obligations or mandatory audit logs.

Please identify the exact licence schedule, exchange approval reference, customer type, permitted user group and whether a separate enterprise/commercial licence is necessary for future client work. Confirm the rules for handling deleted/corrected vendor records and the data at contract termination.

## 5. Delivery and service details

Please provide:
- Bulk file formats (CSV/Parquet/ZIP), API schemas and pagination/rate limits.
- Maximum daily/monthly API calls and concurrent sessions.
- Historical archive delivery options, refresh schedule and data latency.
- SLA for missing files, correction notices and incident support.
- Sample code or an OpenAPI/SDK specification.
- A named sales and technical contact.

## 6. Vendor response matrix

Please complete the table:

| Data family | Years/coverage | NSE | BSE | Delisted/inactive | PIT timestamps | Sample attached | Licence scope |
|---|---|---|---|---|---|---|---|
| EOD prices | | | | | | | |
| Security master | | | | | | | |
| Corporate actions | | | | | | | |
| Fundamentals/filings | | | | | | | |
| Restrictions/surveillance | | | | | | | |
| Quotes/order book | | | | | | | |
| Benchmark TRI | | | | | | | |
| Sector/classification | | | | | | | |

## 7. Evaluation and selection

The vendor will be evaluated on:

1. Point-in-time completeness and publication/availability timestamps.
2. Delisted/suspended security coverage and identity continuity.
3. Corporate-action quality and adjustment reproducibility.
4. Historical quotes, restrictions, liquidity and execution evidence.
5. Data corrections, provenance, schema stability and API reliability.
6. Exact research/backtest/paper and future commercial-use rights.
7. Total cost for a usable all-universe archive, not just a small active-symbol subscription.

Lowest price or longest advertised history will not automatically win. A source is accepted only after sample reconciliation, coverage audit, documented licence approval and successful ingestion tests.

## 8. Initial provider contact routes

These are official contact paths found on provider pages; confirm them before sending.

- **NSE Data & Analytics:** [EOD/historical data subscriptions](https://www.nse.in/market-data/eod-historical-data-subscription) and [data subscription fees](https://www.nse.in/market-data/data-subscription-fees).
- **NSE corporate data:** [Corporate Data and EOD Corporate Announcement subscriptions](https://www.nseindia.in/static/market-data/corporate-data-subscription); request the exact historic filing, timestamp and backtest-use scope separately from EOD OHLCV.
- **BSE Data Services:** [market-data products](https://www.bseindia.com/marketdata-products); business enquiries `datafeed.sales@bseindia.com`; [research/analysis data-seeking form](https://www.bseindia.com/downloads1/Data_seeking_Purpose_Research.pdf).
  - Direct API/data delivery portal: [BSE Self Data Feed](https://marketdata.bseindia.com/). Registration, KYC, plan selection and a pricing/agreement step are required; selected feeds advertise limited trial access. Request the current quote and full sample/coverage matrix.
- **Accelpix:** [sales and bulk-ID enquiry](https://accelpix.com/contact/#sales), `sales@accelpix.com`; their public contact page asks bulk customers to state IDs/seats, segments, symbol count and whether use is own desk, team or onward customer use.
- **EODData:** [historical EOD products and exchange tariff](https://www.eoddata.com/products/historicaldata.aspx); request confirmation of exactly what the NSE 5–30-year package contains, since symbol pages also expose per-security purchase links.
- **TrueData:** [Market Data API](https://www.truedata.in/products/marketdataapi), `contact@truedata.in` for partnering and `support@truedata.in` for technical/billing queries.
- **Accord Fintech / ACE Datafeed:** [market data feed](https://www.accordfintech.com/market-data-feed), [enquiry form](https://www.accordfintech.com/enquiry), `info@accordfintech.com`.

No enquiry has been sent and no subscription or API credential has been purchased or configured.
