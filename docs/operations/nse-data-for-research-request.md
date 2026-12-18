# NSE Data for Research request pack

**Purpose:** prepare an application for NSE's strictly academic and non-commercial Data for Research programme. This is an application template, not approval or a licence.\n\n**Important use boundary:** this programme is not a shortcut to a commercial data licence. Do not submit this route or describe the study as exclusively non-commercial if the requested data, derived features, models or outputs are intended to support a paid service, client portfolio management, a commercial trading product or redistribution. In that case, disclose the complete intended use to NSE Data & Analytics and request a commercial agreement that explicitly covers automated ingestion, internal research/backtesting, derived-model use and any service to third parties. An academic research agreement must not be assumed to permit later commercial reuse.

## Official submission route

- Programme: [NSE Data for Research](https://www.nseindia.in/static/research/initiatives-data-for-research)
- Form: [NSE Data Seeking Request Form](https://www.nseindia.in/research/data-seeking-form)
- Submit completed form to: **nseri@nse.co.in**
- NSE says this programme is strictly for academic and non-commercial use.
- The form asks for first/last name, institution, country, email, project title, objective/relevance, data type, data justification and date period.

Use the applicant's real institution and supervisor details. Do not invent an institution, claim university affiliation that does not exist, or state that approval has already been obtained. If NSE requires an institution/supervisor, ask a teacher or school/college representative to sponsor the application.

## Suggested form entries

**Title of the research project**

Point-in-Time Historical Equity Data and Risk-Control Research for the Indian Cash Market

**Objective of the study (include relevance for the markets)**

This non-commercial academic study will evaluate the quality and point-in-time availability of historical Indian cash-equity market data and test whether transparent, pre-registered risk controls remain stable across different market conditions. The research will examine historical OHLC/volume/turnover, security availability, corporate actions and benchmark history using chronological, out-of-sample evaluation. The objective is methodological and educational: to document data coverage, avoid survivorship/look-ahead bias, and measure transaction-cost and capacity sensitivity. The work is not intended for live trading, client advice, commercial redistribution or sale of NSE data. No raw NSE data will be redistributed. We will follow all approved access, retention and publication conditions and will cite NSE as required.

**Type of data sought**

Select:
- Daily reports
- Monthly reports
- Others

Do not tick historical tick-by-tick data unless the supervisor and research question genuinely require it and NSE confirms that it is eligible. Ask NSE to classify any order-book snapshot, intraday quote, or other restricted data separately.

**Data justification**

The study needs reproducible historical records to construct point-in-time features and test for survivorship, corporate-action and market-state biases. Please indicate which first-basket datasets can be supplied for the requested non-commercial academic purpose and whether any voluminous datasets are chargeable. We specifically request the official field list, file format, calendar coverage, publication timestamp semantics, historical security-master coverage, corporate-action coverage and any limitations on retaining derived features and research results. Please confirm whether historical suspensions, price-band/surveillance status, and the official index total-return series are available under this programme or require separate approval/licensing. If order-book snapshots are not eligible for academic access, please state that clearly so the study can exclude them rather than infer quotes.

**Period of data (DD/MM/YY)**

The preferred 31-year study period is:
- From: **01/12/95**
- To: **30/11/26**

Ask NSE to state the earliest complete date available for each requested field and whether any part of the span is chargeable because of archive volume. Also request a separately priced five-year sample/pilot from 01/12/21 to 30/11/26 if the full archive cannot be supplied in one approved basket. Do not treat a recent-year sample as representative of full-history universe, corporate-action or liquidity coverage.

## Suggested email to accompany the form

To: nseri@nse.co.in

Subject: Academic non-commercial request for historical cash-market data – QUANT-M2 research

Dear NSE Economic Policy Research Team,

Please find attached the completed Data Seeking Request Form for a non-commercial academic study on point-in-time historical cash-equity data quality and risk-control evaluation.

We would appreciate confirmation of the first-basket datasets available for this purpose, their date coverage, field definitions, delivery format, any applicable cost for voluminous datasets, and the permitted use/retention conditions.

In particular, please clarify whether the approved dataset can include daily OHLC/volume/turnover, securities available for trading and historical security masters, corporate-action records, dated suspension/price-band status and historical index total-return data. Please also confirm whether order-book snapshots are restricted or require a separate request. We will not infer or substitute fields that are not provided.

The study is intended solely for academic/non-commercial research. We will not redistribute raw data, use the data for live trading, or make the dataset available as a commercial product. We will comply with the undertaking and any additional conditions required by NSE.

Thank you for considering the request.

Regards,

[Applicant's full name]
[School/college/institution]
[Faculty/teacher supervisor and official email, if applicable]
[Country]
[Applicant email]
[Contact number, if required by the form]

## What to do after NSE responds

1. Save the signed terms, undertaking, approval email and exact technical specification. Compute SHA-256 for each local evidence document.
2. Confirm which data types and uses are actually permitted. Do not treat a generic approval as permission for every product.
3. Register the source revision with `quant-m2-data register-source` using the source ID, data types, permitted uses, document hash, reviewer and effective dates.
4. Archive the original files and source manifest, then run `audit-coverage` before feature materialization.
5. Leave all intake readiness gates false until the underlying dataset and coverage audit are complete.

The official NSE initiative may provide some requested data free or at cost, but the exact response and approval are determined by NSE. No access or price is guaranteed by this template. Any future commercial/client use, even where the product exposes derived forecasts rather than raw market files, requires separate written confirmation and the appropriate commercial licence before that use begins.
