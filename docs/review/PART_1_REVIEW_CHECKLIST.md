# QUANT-M2 Part 1 review checklist

## Scope and release discipline
- [ ] Keep the institutional-readiness PR draft until an independent review approves its exact head.
- [ ] Confirm no live broker adapter, credentials, or real-money route was introduced.
- [ ] Review all changes against the exact parent SHA and record the commit IDs.

## Shared execution costs and capacity
- [ ] Confirm the optimizer and paper broker read the same spread, slippage, impact, and participation parameters.
- [ ] Confirm optimizer capacity uses explicit ADV, not same-session volume silently relabeled as ADV.
- [ ] Confirm orders exceeding the configured participation ceiling are infeasible before order submission.
- [ ] Calibrate cost assumptions from contract notes before interpreting performance.

## Canonical historical runner
- [ ] Confirm every decision uses only data available by its decision cutoff.
- [ ] Confirm future files and post-cutoff corrections leave earlier PIT panel hashes unchanged.
- [ ] Confirm same-time conflicting revisions and unknown availability fail closed.
- [ ] Confirm each trial starts in the append-only ledger before simulation.
- [ ] Confirm every failed trial is retained and counted.
- [ ] Confirm the exact paper bot, optimizer, risk authority, broker, and accounting stack is reused.
- [ ] Confirm each result carries AUM, cost multiplier, data coverage grade, delisted count, benchmarks, and pending orders.

## Performance interpretation
- [ ] Use Nifty 500 TRI and an investable universe-matched benchmark with source provenance.
- [ ] Compare multiple AUM levels and at least 1x/2x/3x cost sensitivities.
- [ ] Do not claim survivorship-free results without evidenced delisted/suspended coverage.
- [ ] Do not call estimated tax-on-sale rates a completed statutory annual tax calculation.
- [ ] A backtest screen pass is not promotion or real-money approval.

## Test and review gates
- [ ] Full pytest suite passes on the exact PR head.
- [ ] Critical risk and execution regression suite passes.
- [ ] Independent reviewer examines optimizer capacity constraints and cutoff enforcement.
- [ ] Fixture relocation follows an import-usage audit; do not break test imports for packaging hygiene.
