# Free market-data and paper-trading setup

**Reviewed:** 20 December 2026  
**Scope:** personal, non-commercial QUANT-M2 research and paper trading only.  
**Cost policy:** do not activate paid data plans, premium APIs, subscriptions or live execution.

## Recommended free starting source: Upstox Analytics Token

Upstox's Analytics Token is a free, read-only API credential. It is generated from the Upstox Developer Apps page under the **Analytics** tab, is valid for one year, and can access market-data GET APIs without a static IP. It cannot place, modify or cancel orders.

Official instructions: https://upstox.com/developer/api-documentation/analytics-token/

The token requires an Upstox account. API-token use is free, but do not assume the entire brokerage account is cost-free forever: account maintenance charges may apply after the initial period depending on account classification and holdings. Upstox currently lists zero AMC for eligible BSDA accounts with holdings up to ₹4 lakh and ₹300 plus GST annually for non-BSDA accounts. Check the current account tariff before opening an account solely for the API.

Pricing reference: https://upstox.com/open-demat-account/

### Free Standard-plan history

The current Upstox Historical Candle Data V3 documentation states:

- Daily, weekly and monthly candles: available from January 2000.
- Minute/hour history: available from January 2022.
- Daily requests: up to 10 years per request.
- Minute requests for 1–15 minute intervals: up to one month per request.
- Standard API limits: 50 requests/second, 500/minute and 2,000 per 30 minutes.
- Standard plan does not include expired-instrument historical data; Upstox Plus is a paid tier and is deliberately excluded from this plan.

Official references:
- https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/
- https://upstox.com/developer/api-documentation/rate-limiting/

### Strict data-use boundary

Upstox's API usage policy permits an individual to fetch, store and retain market data for their own private analysis, historical backtests, ML research and paper trading. It does **not** permit sharing or redistributing the raw data, displaying it to other users, or using it to serve a third-party website/app—even if that product is free.

Official policy: https://upstox.com/developer/api-documentation/api-usage-policy/

Do not use an Upstox Analytics Token as a broker-order credential. It is read-only. Do not publish it, commit it to Git, paste it into an issue, or share it in chat.

## What this source does not solve

Free daily OHLCV candles are a starting price history, not a complete institutional-quality historical dataset. They do not by themselves establish:

- A point-in-time universe including delisted, suspended and historically eligible securities.
- Complete source-verified splits, bonuses, rights, mergers, demergers and dividend adjustments.
- Historical NSE/BSE surveillance and trading restrictions for every instrument/session.
- Historical quotes/order-book snapshots, displayed depth and execution capacity.
- Complete point-in-time issuer fundamentals, analyst estimates and announcement clocks.
- A complete NIFTY 500 Total Return Index history with approved backtest rights.
- A broker-reconciled, effective-dated historical fee and tax schedule.

Standard-plan expired-instrument history is unavailable. That is an important survivorship-bias limitation. QUANT-M2 must preserve these gaps as missing/unverified; it must not fill them with current tickers, synthetic history or guessed corporate actions.

Upstox's policy permits personal private backtests/paper trading, but it does not turn incomplete coverage into a survivorship-free dataset or certify investment performance.

## Additional no-cost research-data route: NSE Data for Research

NSE's Data for Research programme accepts academic/non-commercial research applications. Download the Data Seeking Request Form from the official page, explain the project and data fields/date range, and email the completed request to **nseri@nse.co.in**.

Official page: https://www.nseindia.com/static/research/research-initiatives

SEBI Circular SEBI/HO/DEPA-II/DEPA-II_SRG/P/CIR/2024/178 (20 December 2024) sets this research-data sharing policy for research/research publications undertaken by **accredited academic institutions**. Under its first-basket provision, MIIs are to provide a reasonable amount of eligible research data free of charge, up to 2 GB per researcher per year, where no extra computation is required. The circular also allows cost-basis fees for very high-volume or processed/value-added requests. This is not automatically available to an unaffiliated individual student and is not a guarantee that NSE will supply every requested file/date range. Ask NSE whether your project can apply through your junior college or another accredited academic institution, and get eligibility and permitted-use terms in writing before relying on this route.

Circular: https://www.sebi.gov.in/sebi_data/attachdocs/dec-2024/1734693561713.pdf

When applying, request only what can fit within the free research allocation and ask NSE to confirm in writing:
1. Which files and date ranges can be supplied at no cost under the researcher allocation.
2. Whether an independent student researcher can apply, since the form requests an institution.
3. Whether the approved terms explicitly allow local storage, historical backtesting and internal paper-trading simulation.
4. Whether the supplied archive includes historical listing/delisting status, corporate actions and benchmark total-return data.

If NSE offers a paid product or the requested volume is outside the free allocation, decline it for this free-only plan. Do not treat a public report download as an unrestricted licence. Do not use NSE-site content in QUANT-M2 paper simulation unless the applicable written terms expressly allow that use.

NSE website terms and exchange data notices must be followed: https://www.nseindia.com/

## Paper-trading setup: no broker account required by QUANT-M2

QUANT-M2 includes its own **PaperBroker**. It simulates orders and fills; it does not place real exchange orders. The current code has no live broker adapter. For QUANT-M2's internal paper account, no deposit, live broker API key or funded trading account is required.

For separate manual chart-based practice, TradingView's Paper Trading panel is available to users with a TradingView account and uses virtual funds:
https://www.tradingview.com/support/solutions/43000516466-paper-trading-main-functionality/

TradingView paper trading is separate from QUANT-M2. It does not feed trades or data into QUANT-M2's ledgers or validation reports.

## Important GitHub workflow requirements

The GitHub Actions paper workflow currently requires all of the following:

- The repository must be **private**. The workflow refuses to start while the repository is public because it persists paper journals and reports as downloadable Actions artifacts.
- `QUANT_MARKET_DATA_API_KEY` must be configured as an Actions secret.
- `QUANT_MARKET_DATA_BUNDLE_URL` and `QUANT_EXCHANGE_HOLIDAY_CSV_URL` must be configured as Actions variables.
- The market-data endpoint must return the QUANT-M2 `schema_version: 1` paper-cycle JSON bundle. A raw Upstox candle API response is not this bundle.

Do not add an Upstox token to GitHub yet. The repository still needs an Upstox-to-QUANT-M2 ingestion/normalization path that creates the expected data contract, records source hashes/availability, and refuses to mark incomplete inputs as verified. The calendar also needs a separately verified source. The repository is still public, so the paper workflow is intentionally blocked.

See `docs/operations/paper-bot-runbook.md` for the current workflow contract.

## Free-only decision

| Need | No-cost route | Limitation |
|---|---|---|
| Own daily historical OHLCV and current market-data API | Upstox Analytics Token / Standard API | Private use only; no expired-instrument history; not a complete PIT archive |
| Academic historical dataset | NSE Data for Research application | Approval and free data volume are limited; ask for written use permission |
| QUANT-M2 order/fill simulation | Built-in PaperBroker | Requires complete QUANT-M2 input bundles; no real broker execution |
| Manual chart-paper practice | TradingView Paper Trading | Separate from QUANT-M2 and not an automated data source |

No paid Upstox tier, paid NSE/BSE subscription, BSE Self Data Feed plan, Dhan paid Data API, vendor trial or live brokerage order route is part of this plan.
