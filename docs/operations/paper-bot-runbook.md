# QUANT-M2 Paper Bot Operations

This runbook is for the **paper-only** operational runner. The data/forecast
producer must prepare one JSON input bundle per exchange session. The runner
validates it, constructs the joint scenario set, sizes the portfolio, submits
risk-authorised paper orders, and writes a session report.

## API-backed GitHub Actions workflow

Add `QUANT_MARKET_DATA_API_KEY` as a GitHub repository Actions secret. Add
`QUANT_MARKET_DATA_BUNDLE_URL` and `QUANT_EXCHANGE_HOLIDAY_CSV_URL` as
repository variables. Optional authentication variables are
`QUANT_MARKET_DATA_AUTH_HEADER` and `QUANT_MARKET_DATA_AUTH_SCHEME`
(defaults: `Authorization`, `Bearer`).

The market-data endpoint must return the exact QUANT-M2 `schema_version: 1`
JSON bundle described above. Vendor-specific raw JSON needs a provider
normalizer. The key is sent in a header over HTTPS; redirects, query-string
credentials and non-JSON responses are rejected.

The manual workflow restores the prior SQLite journal/manifest from the
previous Actions artifact and uploads state after each run. If previous state
is missing or expired, the workflow stops instead of silently creating a
fresh account. Artifacts expire after 90 days and are a bounded paper-trial
persistence mechanism, not long-term production storage.

`QUANT_MARKET_DATA_API_KEY` is a market-data credential only. It is not a
broker credential and never enables real-money routing.

## 1. Install and inspect

~~~bash
python -m pip install -e ".[dev]"
python -m quant_next.bot --help
~~~

Copy and review `configs/paper_bot.yaml`. The sample settings are bounded by
the independent RiskAuthority; the bot does not edit the hard risk limits.

At the first paper session, the exact configuration file bytes are SHA-256
pinned in `runtime-manifest.json` and repeated in the session report. Every
later run must use the same file path and content hash. Changing the optimiser,
forecast eligibility, risk aversion or participation settings silently in the
middle of one paper-account history is blocked. A changed configuration
requires a separately reviewed new paper-account track, not an in-place edit.

## 2. Prepare a session bundle

Create a JSON file with this top-level shape:

~~~json
{
  "schema_version": 1,
  "exchange": "NSE",
  "as_of": "2026-12-16T15:30:00+05:30",
  "quotes": [],
  "forecasts": [],
  "return_panel": {
    "snapshot_id": "UUID",
    "cutoff_at": "2026-12-16T15:00:00+05:30",
    "provenance_ref": "licensed-provider:snapshot-reference",
    "instrument_ids": [],
    "observations": []
  },
  "sectors": {},
  "tax_cost_rate_on_sales": {}
}
~~~

Each quote entry must include `security_id`, `symbol`, `exchange`,
timezone-aware `timestamp`, `last_price`, `bid`, `ask`, integer
`volume`, decimal `volatility`, and the instrument-specific `tick_size` from the PIT security master or trusted quote source. The tick size is mandatory; the runtime does not guess a universal tick value.

The operational sample profile also sets `require_market_restrictions: true`.
Every quote must therefore include a `market_restrictions` object containing
`trade_date`, `market_status`, `buy_allowed`, `sell_allowed`, `source_ref`,
`source_sha256`, `public_available_at`, and `system_ingested_at`. Both timestamps
must be timezone-aware and no later than the decision cutoff. Optional fields are `lower_price_band`,
`upper_price_band`, `auction_only`, and `surveillance_code`.

The restriction snapshot must be normalised from the applicable exchange
market-status, price-band and surveillance sources for that instrument and
session. Do not infer permissions from a code label or fill an unknown flag
with `true`. CLOSED, SUSPENDED and UNKNOWN status, side-specific restrictions,
auction-only instruments without auction inputs, and reference or modeled
fill prices outside the supplied bands are rejected. The original source
reference and SHA-256 are carried into fill event metadata. Both source publication
and system-ingestion timestamps are carried into the fill metadata and must be
at or before the decision cutoff, preventing future or late-ingested restrictions
from being used retrospectively. Vendor-specific
source mapping and official coverage still require implementation and
verification; a syntactically valid snapshot is not proof of licence or
source completeness.

Each forecast entry must include the instrument UUID, timezone-aware cutoff,
model/feature versions, snapshot UUID, data grade, out-of-distribution score,
round-trip cost and one or more horizon forecasts. Every horizon needs the
five ordered quantiles (5/25/50/75/95), expected shortfall, probability positive,
duration distribution and chronological calibration record. The sample
configuration trades on a 63-session horizon; the forecast must contain that
horizon, at least the configured calibration sample count, and reported
conformal vs nominal coverage.

The return panel must include the exact same stable instrument UUIDs as the
quotes and forecasts. Each observation contains a unique ascending exchange
session date, cash return and a return for every instrument. Missing data must
not be filled with zero. All return values are simple decimal returns:
`0.01` means 1%.

`sectors` must map every instrument UUID in the quote/forecast/return
universe to its source-backed sector label. Partial coverage, `UNKNOWN`
fallbacks and extra IDs are rejected.

The `tax_cost_rate_on_sales` map is required for every incumbent and every
security with a pending buy order that may settle in this session. Values are
fractions of market value sold. Do not omit these inputs for held or pending-buy
positions.

Use strings for decimal fields and ISO-8601 timestamps with timezone offsets.
The runner rejects stale quotes, future timestamps, incomplete coverage,
invalid calibration, out-of-order return rows and non-session dates.


## 3. Import an externally held opening account (optional)

A paper account that starts with existing holdings must not be initialized by
setting only its cash balance. Export an immutable opening snapshot from
reconciled broker/bank and accounting ledgers using
\`create_opening_account_snapshot\`. The export includes cash transactions and
restrictions, current and acquisition-history tax lots, disposals, loss-pool
carryforwards, corporate-action deduplication references, per-security marks,
and the source ID/hash. It requires source grade
\`BROKER_RECONCILED\`; an operator-entered balance or unverified statement is
not enough.

The snapshot builder is an accounting API, not an exchange-data downloader.
The caller must reconcile cash, lots, fees and corporate actions first and
retain the source statements that correspond to the recorded source hash.
Every held security must have a source-backed opening mark.

Write the resulting JSON to a protected local path. The writer uses an atomic
replace and owner-only file permissions. Initialize the account with the
snapshot and the exact cash balance shown in it:

~~~bash
python -m quant_next.bot init \
  --state-dir state/paper \
  --initial-cash 1000000 \
  --opening-account-snapshot data/opening-account-snapshot.json
~~~

Here, \`--initial-cash\` is a check that the cash value matches the snapshot; it
is not an additional deposit. The runtime copies the checksummed file to
\`state/paper/opening-account-snapshot.json\` and pins its hash, as-of date,
account ID and source metadata in \`runtime-manifest.json\`.

On every subsequent \`run\`, \`status\` or failed-session recovery, the runtime
verifies the manifest reference and snapshot hash, restores the accounting
ledgers before opening the execution journal, and rejects a journal that
contains any event on or before the snapshot date. This prevents historical
fills from being replayed on top of already-seeded opening lots/cash. Keep the
snapshot file with the paper-state artifact; do not replace it in place after
the account has started. A new opening snapshot requires a separately
reconciled new account state and journal.

The initial status NAV is calculated from snapshot cash and opening marks.
Later sessions use the independent checksummed market-mark history. The
opening snapshot is not a permanent replacement for session market data or
for daily account snapshots.


## 4. Run one paper session

Supply the official NSE/BSE holiday CSV for the period represented in the
return panel and the current decision session. The CSV must contain a date
column in ISO format. The operator is responsible for supplying the complete,
official file. The CLI requires `--attest-official-calendar`; this is an
operator attestation, not independent authentication by the software. The run
report records the attestation and SHA-256 digest.

~~~bash
python -m quant_next.bot run \
  --bundle data/paper-cycle.json \
  --calendar-csv data/nse-holidays.csv \
  --calendar-date-column date \
  --config configs/paper_bot.yaml \
  --initial-cash 1000000 \
  --state-dir state/paper \
  --report-dir reports/paper
~~~

The first invocation creates the paper execution journal and runtime
manifest. Subsequent sessions must use the same starting cash and the same
state directory. The runner replays accepted order/fill events from the
journal and reconstructs pending-order metadata and accepted fill projections
after restart. A missing manifest, changed starting cash, duplicate session
or broken accounting reconciliation stops the run rather than guessing.

This journal recovery covers account activity represented by journaled
execution events. It is not a complete backup of externally seeded opening
positions, opening tax lots, opening cash movements or corporate-action
deduplication state. Such an account must be restored from an independently
reconciled opening-account snapshot before running the bot. Do not assume a
summary/status JSON file can restore these records.

## 5. Inspect the paper account

~~~bash
python -m quant_next.bot status \
  --state-dir state/paper \
  --initial-cash 1000000
~~~

Each run writes `reports/paper/paper-session-YYYY-MM-DD.json` with NAV,
scenario/optimisation metrics, target holdings, submitted orders, risk status,
input provenance and calendar hash.


### Broker fee reconciliation

Vendor-normalised broker contract notes can be parsed with
`parse_normalized_contract_note_csv` and reconciled by trade and charge line
with `reconcile_fee_breakdown` or `reconcile_fee_batch`. The batch report
retains missing, unexpected and mismatched trades in its coverage calculation.
`assess_fee_schedule_for_independent_review` requires a minimum note sample
(default 100 trades) and complete reconciliation before an independent review.
It never automatically promotes a fee schedule; source rights, product coverage,
effective dates and statutory applicability still require separate review.

## Important limitations

- The operator supplies licensed exchange quotes, adjusted PIT return history,
  calibrated forecasts, sector classification and tax-on-sale estimates.
  The CLI is an execution runtime, not a market-data subscription or a model
  training service.
- The default paper broker uses a simplified, unverified fee estimate unless
  an effective-dated fee schedule is configured in code. Paper P&L is not a
  broker-reconciled performance record.
- The paper broker is a daily-bar fill proxy. It is not an exchange order
  gateway and must not be treated as evidence of live execution quality.
- This runner has no live broker credentials or live order path. Do not use it
  to trade real money.

## 5. Status reports are not account backups

The engine's `save_state(filepath)` method writes an atomic, checksummed
operator status report. The report deliberately marks
`restorable_account_state: false`. It contains counters and summary metrics;
it does not contain enough information to reconstruct positions, lots, cash
restrictions, corporate-action references, risk configuration, or input
provenance. It must never be used as a recovery source.

For a journal-backed paper account, restart from the same execution journal
and unchanged starting cash. Before operating an account with externally
seeded holdings or balances, restore and reconcile those opening records from
a separately governed account-state source. If that complete source is not
available, do not continue the account as though the missing state were zero.


## 6. Recover an interrupted session safely

A session attempt is persisted before the engine can submit orders. If a process fails after that marker is written, the next run refuses to replay the session. Inspect the manifest, journal events, active orders, cash/lot reconciliation and any session report before resolving it.

After that manual review, acknowledge the attempted session and skip replay:

~~~bash
python -m quant_next.bot resolve-session-attempt \
  --state-dir state/paper \
  --initial-cash 1000000 \
  --session-date 2025-01-03 \
  --reason "Reviewed journal and partial effects; do not replay this session" \
  --confirm-journal-reconciled
~~~

The command refuses to acknowledge unresolved accounting or event-delivery failures. If active orders remain, it also refuses unless `--cancel-active-orders` is explicitly supplied; that option records cancellations for the remaining paper orders before acknowledgement. The command advances the last-completed session marker to prevent duplicate replay. It does **not** clear a persisted risk halt. Risk-halt resolution is a separate governed action and must not be inferred from session recovery.
