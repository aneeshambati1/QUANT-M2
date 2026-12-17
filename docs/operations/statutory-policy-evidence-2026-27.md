# Indian listed-equity statutory policy evidence — FY 2026–27 onward

**Evidence note date:** 17 December 2026  
**Status:** research notes; not a source-verified tax or fee schedule, not tax advice, and not loaded into the production fee/tax configuration.

## Effective legal framework

The Income-tax Act, 2025 (Act 30 of 2025), as amended by the Finance Act, 2026, comes into force on 1 April 2026, subject to its specific commencement and transitional provisions. The Income Tax Department's consolidated Act states the commencement date and contains the amended sections. The CBDT press release also confirms the commencement date.

- Official consolidated Act: https://www.incometaxindia.gov.in/documents/d/guest/income_tax_act_2025_as_amended_by_fa_act_2026-pdf
- CBDT commencement announcement, 1 April 2026: https://www.incometax.gov.in/iec/foportal/help/all-topics/e-filing-services/objective-and-scope-new-act

The 1961 Act remains relevant for periods when it was in force and transitional cases. Do not apply the 2025 Act retrospectively to all historical backtest years.

### Listed-equity capital-gains points to attest

| Subject | Current text/source indication | Engineering treatment |
|---|---|---|
| Commencement | Income-tax Act, 2025 applies from 1 April 2026, subject to exceptions/transitional provisions. | Keep policy families and rates effective-dated. Maintain the 1961 Act history for earlier transfers. |
| STCG under special listed-equity provision | Section 196 specifies 20% for qualifying STCG on equity shares/equity-oriented fund units/business-trust units where the sale transaction is chargeable to STT, subject to statutory conditions and resident basic-exemption mechanics. | Do not apply 20% to every short-term security or every taxpayer. Model applicability and taxpayer status explicitly. |
| LTCG under special listed-equity provision | Section 198 specifies 12.5% on qualifying long-term gains exceeding ₹1,25,000, subject to the statutory STT conditions. For equity shares, the text requires STT on acquisition and transfer; other covered units have their own condition. | The threshold is annual/aggregate under the taxpayer computation, not a per-stock exemption. Keep tax-year aggregation and statutory eligibility separate from a per-lot rate. |
| Holding period | Section 2(101) treats a listed security as short-term when held for not more than 12 months; special holding-period and transfer rules remain relevant. | Do not simply use “trade date + 365 days.” Review acquisition, settlement, corporate-action carry-over and transfer-date rules with tax counsel. |

Primary/official text and corroborating sources:

- Income-tax Department consolidated Act, 2025 (as amended by Finance Act 2026): official PDF linked above.
- Section 196 text, including the 20% special rate and conditions: https://indiacode.ecourtsindia.com/income-tax-act-2025/section/196/
- Section 198 text, including the ₹1,25,000 threshold and STT conditions: https://indiacode.ecourtsindia.com/income-tax-act-2025/section/198/

IndiaCode/eCourts reproductions are convenient section locators; for a formal policy object, archive and fingerprint the official consolidated Act and any relevant Gazette/Finance Act/Rules material itself.

## Securities Transaction Tax

NSE's official investor information page, updated 17 April 2026, lists delivery-settled equity-share STT at 0.100% for the purchaser on purchase and 0.100% for the seller on sale. It separately lists non-delivery sales and derivatives; those are not interchangeable with delivery-equity treatment.

Source: https://www.nseindia.in/static/invest/first-time-investor-sebi-turnover-fees-stt-other-levies

The Income-tax Act's STT condition and the exchange's collection table are related but distinct evidence. The policy registry must record the relevant source and applicability fields separately.

## BSE equity transaction-charge notice effective 1 January 2027

BSE's public intimation dated 17 December 2026 identifies Notice 20261217-21 (equity segment) as effective 1 January 2027. The reproduced notice states transaction charges of ₹300 per crore of gross turnover on each side, excluding taxes, for Group A, B, E, F, FC, G, GC, NS, NT, W and T, with no other change to equity-segment transaction charges in that notice.

Source: https://nsearchives.nseindia.in/corporate/BSE1_17122026181430_NSEIntimation.pdf

This is a group-specific BSE change, not a universal BSE rate. The notice's attachment field says “No Attachment” on the exchange filing; archive the actual notice/intimation bytes, compute their SHA-256, verify the scrip-group mapping and reconcile the next broker contract notes before loading an effective-dated fee schedule. It is not currently represented by the legacy flat BSE rate in statutory_charges.py.

## What is still required before a policy can be SOURCE_VERIFIED

The tax-policy registry validates required fields and primary-source SHA-256 fingerprints, but the existence of a policy class is not evidence that the rates are correct. For each effective-dated policy revision, retain:

1. the official Act/Finance Act/Rules/notification or exchange notice bytes;
2. SHA-256 of the exact bytes and a stable source locator;
3. the relevant section, subsection, schedule, notice number and paragraph/table;
4. publication date, effective date, jurisdiction, instrument scope, STT and acquisition/transfer conditions;
5. review reference, reviewer identity and review timestamp, recorded no later than the system-ingestion/decision cutoff;
6. a tax-professional attestation for holding-period boundary interpretation, lot-level FIFO treatment, exemptions, resident/non-resident cases, loss set-off/carry-forward, surcharge, cess, grandfathering, corporate actions and transitional years;
7. a test matrix across the effective-date boundary and annual aggregation rules.

The current repo's statutory_charges.py contains legacy estimates and is not a legal schedule. The configurable FeeSchedule and bitemporal TaxPolicyRegistry should be populated only from the archived, source-verified evidence and reconciled against actual broker contract notes. Do not silently update a rate by editing a Decimal constant.
