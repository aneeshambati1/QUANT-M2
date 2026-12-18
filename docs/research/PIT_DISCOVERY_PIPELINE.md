# Point-in-Time Discovery Pipeline

`PITDiscoveryPipeline` bridges source-attributed `PITAdjustedBar` records to the existing price-based discovery families:
- `MomentumFamily`
- `ReversalFamily`
- `VolatilityTimingFamily`

It is an input-preparation and reproducibility layer. It is not a new signal model, forecast model, broker integration, or evidence that a family has an investable edge.

## Required inputs

A scan requires all of the following:

- Source-attributed `PITAdjustedBar` rows with effective, public-availability and system-ingestion timestamps.
- An explicit `TemporalMode`: `HISTORICAL_PUBLIC` uses public availability; `SYSTEM_REPLAY` uses system-ingestion time.
- A point-in-time universe of canonical instrument UUIDs and a one-to-one symbol map for that exact universe.
- A verified exchange-session calendar ending on the decision date.
- A timezone-aware knowledge cutoff on the exact decision session in Asia/Kolkata.

The caller remains responsible for ensuring that the universe, symbol mapping, session calendar, source IDs, and source data are licensed, historically correct, and point-in-time. The adapter does not fetch data or independently authenticate source permissions.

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
- `report.input_sha256`: digest of the decision-eligible input snapshot, session calendar, PIT universe mapping, and family identities.
- `report.signals_sha256`: digest of the generated signal payloads.
- `source_ref`: stable `pit-discovery-scan://sha256/...` identifier.
- `canonical_session_inputs()`: the three fields to pass into `CanonicalBacktestSession`.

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

## Research boundaries

- Discovery ranks and signal-strength buckets are not calibrated probabilities or expected returns.
- The adapter does not convert `estimated_edge`, rank, confidence, or raw features into a forecast distribution.
- The canonical backtester still requires separately supplied, calibrated `DistributionalForecast` inputs and a complete PIT quote/return-panel universe.
- This scan does not prove survivorship-bias-free universe membership, data licensing, vendor adjustment methodology, or strategy profitability.
- Existing regime routing remains unchanged: uptrend routes to momentum, mean-reverting conditions route to reversal, volatility timing is observe-only, and unmapped/unsafe states fail closed.
