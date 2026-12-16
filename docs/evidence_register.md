# QUANT-M2 evidence register

Last reviewed: 2026-12-16  
Repository: [aneeshambati1/QUANT-M2](https://github.com/aneeshambati1/QUANT-M2)  
Base snapshot: `main` at `fc4cb1fda7f7c025378dd2406484d53d583cd5dd`  
Working branch: `build/institutional-readiness`

## Evidence rules

- A code path is not considered verified because it exists or has a docstring.
- A test is evidence only after it is executed against the exact commit being discussed.
- Synthetic simulations prove structural behavior only; they do not prove profitability, live execution quality, or future returns.
- Missing, stale, or incomplete data must fail closed rather than be replaced with plausible defaults.
- No real-money execution is authorized by this repository review.

## Implemented on the working branch (not yet merged)

| Area | Change | Verification status |
|---|---|---|
| Risk sizing | Exact whole-share quantity ceilings for per-security and pending-buy exposure limits | Code committed; CI pending |
| Pending orders | Pending buy aggregation now excludes the order currently being checked, avoiding self double-counting | Code committed; CI pending |
| NAV for risk | Risk valuation uses a supplied per-security price map; missing marks return invalid NAV instead of applying one quote to every holding or falling back to cash | Code committed; CI pending |
| Order lifecycle | Risk authorization occurs before the order is submitted; clipped requests are cancelled and recreated at the approved quantity, then re-authorized | Code committed; CI pending |
| Fill boundary | Paper fills require a risk-authorized, submitted order and cannot exceed its approved original quantity | Code committed; CI pending |
| Paper timing | Paper orders are eligible for fills only on a later supplied trading date; missing volume or volatility prevents a simulated fill | Code committed; CI pending |
| Paper order terms | The paper engine now forwards the submitted limit price to the fill simulator | Code committed; CI pending |
| Reproducibility | Paper broker random seed defaults to a deterministic value | Code committed; CI pending |
| CI | Added separate critical-safety regression and full-suite GitHub Actions jobs | Workflow added; run result pending |

## Not yet verified in this environment

The repository could not be cloned in the current execution environment because outbound DNS/network access to GitHub was unavailable. GitHub API writes succeeded, but Python tests have not been run locally. The newly added workflow must execute against this branch before these changes are called tested.

The project-owner-supplied prior test report states that Batch 1B targeted tests passed and that six legacy failures remain on pristine `main`. Those figures are recorded as externally reported evidence, not independently reproduced here.

## Known remaining blockers

- Batch 1B files described in the build handoff are absent from the verified `main` tree. The original Colab cell/source was not attached to this repository session, so those files have not been recreated or committed here.
- Historical positions-as-of and historical NAV reconstruction remain incomplete.
- The paper broker still uses simplified fee assumptions; it is not a statutory contract-note simulator.
- Next-session paper fills currently use supplied bar/reference prices, not a guaranteed exchange opening-auction or broker VWAP execution.
- Corporate-action v2, surveillance, delivery, filings, and calendar feeders still need production wiring and real-file verification.
- Forecast calibration, the joint incumbent/challenger/cash optimizer, nested validation, sealed holdout, and prospective paper evidence remain unbuilt.
- AI provider hardening and QUANT_ONLY fallback remain outstanding.
- This branch does not add or enable any live broker connection.

## Release gates

A paper-to-live progression requires passing the risk, accounting, execution, PIT, calibration, portfolio, robustness, holdout, licensing, and operational gates documented in the project build plan. Until then, the system remains research/paper-only.
