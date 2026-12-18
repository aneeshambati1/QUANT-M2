# Point-in-Time Discovery Pipeline

`PITDiscoveryPipeline` bridges source-attributed `PITAdjustedBar` records to the existing price-based discovery families:
- `MomentumFamily`
- `ReversalFamily`
- `RotationFamily`
- `VolatilityTimingFamily`

It is an input-preparation and reproducibility layer. It is not a new signal model, forecast model, broker integration, or evidence that a family has an investable edge.

## Required inputs

A scan requires all of the following:

- Source-attributed `PITAdjustedBar` rows with effective, public-availability and system-ingestion timestamps.
- An explicit `TemporalMode`: `HISTORICAL_PUBLIC` uses public availability; `SYSTEM_REPLAY` uses system-ingestion time.
- A point-in-time universe of canonical instrument UUIDs and a one-to-one symbol map for that exact universe.
- A verified exchange-session calendar ending on the decision date.
- A timezone-aware knowledge cutoff on the exact decision session in Asia/Kolkata.
- When `RotationFamily` is selected, effective-dated `PITSectorClassification` evidence for every eligible instrument. Missing, uncertain or not-yet-available classifications fail closed.

The low-level adapter does not fetch data or independently authenticate source permissions. The `run-pit-discovery` orchestrator described below builds the universe and adjusted bars from the canonical PIT store, checks the applicable SourceRegistry permissions and supplies the exact PIT sector revisions when rotation is requested.

## Fail-closed rules

The pipeline:

1. Drops rows outside the supplied PIT universe and rows from future sessions.
2. Excludes bars whose session/effective timestamp is later than the knowledge cutoff.
3. In historical-public mode, excludes missing, late, or uncertain public-availability timestamps.
4. In system-replay mode, excludes rows not ingested by the replay cutoff.
5. Rejects duplicate eligible bars for the same instrument/session.
6. Excludes an instrument if its eligible bars have a missing exchange session between its first supplied eligible bar and the decision session.
7. Rejects mixed adjustment bases or currencies within an instrument's included history.
8. Rejects signals whose family, decision date, or instrument does not match the scan being run.

The session-calendar check matters because the discovery families use observation-count lookbacks. Missing exchange sessions must not silently turn a 20-, 120-, or 252-session calculation into a longer calendar interval.

## Reproducibility and canonical backtests

The result provides:
- `signals`: deterministically ordered family signals.
- `report.input_sha256`: digest of the decision-eligible input snapshot, session calendar, PIT universe mapping, source-reported turnover and family identities. The orchestrator also binds the calendar source ID, file SHA-256, grade and exchange, plus every eligible security's exact security-master revision ID, source ID, listing date, symbol, series and listing seasoning. When supplied, selected PIT sector revisions and their availability clocks are included.
- `report.signals_sha256`: digest of the generated signal payloads.
- `source_ref`: stable `pit-discovery-scan://sha256/...` identifier.
- `canonical_session_inputs()`: the typed provenance fields to pass into `CanonicalBacktestSession`.
- `strategy_routing_payload()`: the JSON-compatible object accepted as `backtest_metadata.strategy_routing` by the historical backtest parser.

In `HISTORICAL_PUBLIC` mode, the input digest hashes the public-availability clock actually used for eligibility. A later internal ingestion timestamp is excluded from the historical decision digest. In `SYSTEM_REPLAY` mode, the system-ingestion clock is included.

Example integration:

~~~python
from quant_next.discovery import PITDiscoveryPipeline
from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.discovery.reversal_family import ReversalFamily
from quant_next.discovery.volatility_timing_family import VolatilityTimingFamily

pipeline = PITDiscoveryPipeline((
    MomentumFamily(),
    ReversalFamily(),
    VolatilityTimingFamily(),
))
scan = pipeline.scan(
    adjusted_bars,
    universe_ids=pit_universe_ids,
    symbol_by_security=symbol_by_security,
    expected_sessions=verified_exchange_sessions,
    as_of=decision_date,
    knowledge_cutoff=decision_cutoff,
    mode=TemporalMode.HISTORICAL_PUBLIC,
)

session = CanonicalBacktestSession(
    # The rest of the normal canonical session inputs...
    **scan.canonical_session_inputs(),
)
~~~

The scan computes the aggregate market regime from the exact same eligible adjusted-price snapshot used by the discovery families. Its canonical handoff supplies both the market-state snapshot/provenance and the discovery signals/provenance, preventing a manual mismatch between two source snapshots. The cutoff passed to the pipeline must be no later than the matching canonical return-panel cutoff. The canonical session binds the shared source reference and SHA-256 into its strategy-route manifest and decision-input hash. Prepared JSON bundles may carry the optional `discovery_source_ref` and `discovery_source_sha256` properties under `backtest_metadata.strategy_routing`. The existing `source_ref` / `source_sha256` pair in that object continues to identify the aggregate market-state source.

## One-command PIT discovery and canonical backtest handoff

The operator command `quant-m2-data run-pit-discovery` connects the canonical
store to the discovery adapter for one decision session. The prepared
`paper_cycle.quotes` array is required and defines the exact discovery universe:
each quote UUID must be active in the PIT security master at the requested
cutoff, and only those quote instruments are materialized and scanned. This
keeps every generated signal inside the same quote/forecast/return-panel
universe that `CanonicalBacktestSession` validates. It:

1. Loads an explicit `VERIFIED_OFFICIAL` session-date calendar and checks its
   SourceRegistry permission for `exchange_calendar`.
2. Builds the active PIT universe from `PITSecurityMaster` at the requested
   knowledge cutoff. The universe grade remains `unverified` unless its
   upstream evidence and grade have been independently established; the
   runner does not promote it.
3. Checks the permission for each selected security-master source
   (`security_master` data type by default).
4. Materializes each eligible instrument's adjusted bars from canonical EOD
   and corporate-action revisions. EOD and corporate-action source permissions
   are rechecked by the canonical pipeline. Incomplete histories are reported
   as exclusions; no missing sessions are filled or interpolated.
5. When `sector_rotation` is selected, resolves security-to-issuer links and
   effective-dated issuer sector revisions. It checks both source permissions
   (`security_master` and `issuer_master` data types by default). Missing
   issuer/sector evidence prevents a rotation scan rather than creating a
   ticker-derived or current-sector fallback.
6. Runs the requested families and produces a deterministic scan report and
   strategy-routing payload.
7. Adds that payload to a **new** copy of the existing
   `paper_session_market_inputs` JSON under
   `backtest_metadata.strategy_routing`. When `sector_rotation` is selected,
   it also writes the exact same PIT issuer-sector revisions to
   `paper_cycle.sectors` for the quoted instruments. The runner rejects quote
   IDs outside the PIT security-master universe or without PIT sector evidence.
   The source market-input file is never overwritten.

Example (all four current families):

~~~bash
quant-m2-data run-pit-discovery \\
  --store-dir artifacts/pit \\
  --exchange NSE \\
  --start-date 2024-01-01 \\
  --as-of-date 2025-12-31 \\
  --knowledge-cutoff 2025-12-31T16:00:00+05:30 \\
  --permission-cutoff 2026-12-18T16:00:00+05:30 \\
  --calendar-sessions-csv inputs/nse-sessions.csv \\
  --calendar-source-id nse:official-calendar \\
  --calendar-grade verified_official \\
  --families all \\
  --market-input inputs/market-2025-12-31.json \\
  --output artifacts/routed-market-2025-12-31.json \\
  --report-output artifacts/pit-discovery-2025-12-31.json
~~~

The security-master and issuer-master data types can be overridden with
`--security-master-data-type` and `--issuer-master-data-type` where the
reviewed SourceRegistry entries use different type names. The `--families`
argument can select a comma-separated subset; `sector_rotation` requires
source-attributed PIT sector evidence for every eligible instrument.

The routed market-input file can be used as the `market_input` path for that
session in the existing `historical_backtest_assembly` manifest. Repeat the
discovery run per decision session, pair each routed market-input file with its
separately approved `forecast-pit-session` output, then run
`quant-m2-assemble-backtest` and `quant-m2-backtest`.

This is an integration boundary, not an all-data backtest generator. It does
not manufacture quotes, benchmark returns, PIT return panels, approved
distributional forecasts, tax estimates or source-attributed market
restrictions. The canonical assembler still validates those required inputs.
The permission check records that the reviewer-maintained registry authorized
the declared data type/use at the supplied cutoff; it is not independent legal
advice or proof of data redistribution rights. Outputs remain research/paper
only, and no strategy is promoted by this runner.

## Research boundaries

- Discovery ranks and signal-strength buckets are not calibrated probabilities or expected returns.
- The adapter does not convert `estimated_edge`, rank, confidence, or raw features into a forecast distribution.
- The canonical backtester still requires separately supplied, calibrated `DistributionalForecast` inputs and a complete PIT quote/return-panel universe.
- This scan does not prove survivorship-bias-free universe membership, data licensing, vendor adjustment methodology, or strategy profitability.
- Existing regime routing remains unchanged: uptrend routes to momentum, mean-reverting conditions route to reversal, volatility timing is observe-only, and unmapped/unsafe states fail closed.
