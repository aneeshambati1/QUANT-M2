# QUANT-M2 Part 2 review checklist

## Historical coverage audit
- [ ] Calendar CSV is an exact archived source file with all regular/special exchange sessions, not a weekday-generated substitute.
- [ ] Historical universe CSV is an exact archived source file with a per-session status for every claimed instrument; current constituents were not substituted for point-in-time constituents.
- [ ] Every supplied API row is checked against the exact archived CSV content.
- [ ] Stable instrument IDs, not current ticker strings, are used in the historical universe.
- [ ] EOD source files are raw-archived, SHA-256 verified and system-ingested no later than the EOD observation's replay timestamp.
- [ ] SourceRegistry permissions cover the exact data type and BACKTEST use under SYSTEM_REPLAY at the requested cutoff.
- [ ] Calendar, universe and each EOD source are graded separately; the overall grade is their minimum.
- [ ] Missing, unexpected, duplicate, unresolved, unknown-availability, suspended, delisted and not-yet-listed observations are retained in the report.
- [ ] The report never asserts survivorship_free_claim=true.
- [ ] Delisted-history completeness is separately attested and described as an operator attestation, not independent proof.
- [ ] Partial/unverifiable coverage cannot pass require_backtest_eligible().

## Data-source and legal controls
- [ ] No live downloader or licence bypass was introduced.
- [ ] No source is registered for BACKTEST without source terms/document hash, reviewer, review reference and timestamps.
- [ ] No statutory rate was promoted from a web-page lookup to a SOURCE_VERIFIED policy object.
- [ ] Income-tax Act 1961 vs 2025 policy changes are effective-dated and no future law is applied to prior periods.
- [ ] BSE's 1 January 2027 group-specific equity charges are not applied universally.
- [ ] Legacy statutory-charge helper is clearly labelled unverified and diagnostic only.

## Validation
- [ ] Full CI suite passes on the exact Part 2 head.
- [ ] CLI audit integration test passes with synthetic fixture files and a synthetic source registry only.
- [ ] No real NSE/BSE data or licence status is claimed by synthetic tests.
- [ ] Part 1 PR and PR #1 remain unmerged and unchanged.
