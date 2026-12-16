# QUANT-M2 — Indian Equities Trading Bot

QUANT-M2 is an adaptive Indian-equities portfolio trading system with a
risk-controlled **paper-trading runtime**. It scans an instrument universe,
accepts point-in-time forecasts, allocates one shared capital pool across
positions and cash, submits risk-authorised orders, and reconciles fills and
portfolio accounting.

> **Execution mode: PAPER ONLY.** This repository does not contain a live
> broker adapter. No code path in the paper bot can route real-money orders.

## What the bot does

A normal paper decision cycle follows this operational sequence:

1. Validate fresh NSE/BSE two-sided quotes, exchange identifiers, volume and
   volatility inputs.
2. Require calibrated point-in-time forecasts for every candidate and every
   incumbent holding.
3. Generate aligned joint return scenarios from a complete PIT return panel.
4. Optimize one target portfolio across existing positions, new candidates and
   cash, subject to cash, position, sector and downside-risk limits.
5. Convert target weights into whole-share buy/sell limit orders using the
   current ask for buys and bid for sells.
6. Pass every order through the independent RiskAuthority. Risk-clipped orders
   are replaced and re-authorized by the underlying paper engine.
7. Settle prior-session orders, simulate fills only on a later supplied
   exchange session, and update NAV, cash, positions and tax lots.

The bot refuses stale quotes, incomplete universe coverage, uncalibrated or
out-of-distribution forecasts, missing incumbent tax-cost estimates, and
duplicate same-session cycles. A security with an outstanding order is not
re-ordered.

## Install

~~~bash
python -m pip install -e ".[dev]"
~~~

## Run one paper decision cycle

The application/data-provider layer supplies the licensed market data and
model outputs. The bot owns target-portfolio construction and order execution:

~~~python
from datetime import datetime
from decimal import Decimal

from quant_next.bot import PaperMarketQuote, PaperTradingBot, PaperBotConfig
from quant_next.discovery.forecast import DistributionalForecast
from quant_next.paper import PaperTradingEngine
from quant_next.portfolio.scenario_generation import PITHistoricalReturnPanel

engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
bot = PaperTradingBot(
    engine,
    PaperBotConfig(
        horizon_sessions=63,
        max_position_weight=Decimal("0.10"),
        max_sector_weight=Decimal("0.30"),
    ),
)

# Populate these from the configured exchange/data and forecast providers.
quotes: tuple[PaperMarketQuote, ...] = ...
forecasts: tuple[DistributionalForecast, ...] = ...
return_panel: PITHistoricalReturnPanel = ...

result = bot.run_cycle(
    as_of=datetime.now().astimezone(),
    quotes=quotes,
    forecasts=forecasts,
    return_panel=return_panel,
    sector_by_security={...},
    tax_cost_rate_on_sales={...},  # required for every current holding
)

for order in result.orders:
    print(order.action, order.symbol, order.quantity, order.status)

print("NAV:", result.nav, "cash weight:", result.cash_weight)
~~~

The PaperTradingBot does not train models or fabricate forecasts. Forecasts
must carry chronological out-of-fold calibration evidence and pass the
configured calibration and data-quality gates. The return panel must be
complete and aligned across the same stable instrument IDs. The market-data
provider must supply valid bid/ask, volume, volatility, timestamps, exchange
and PIT instrument identity. Use a broker/data vendor whose feed and usage
terms permit your intended use.

## System boundaries

- quant_next/bot: operational paper-trading cycle and order decisions.
- quant_next/market_data: feed interfaces and feed reliability wrappers.
- quant_next/truth: point-in-time security identity, prices, corporate
  actions and historical data contracts.
- quant_next/discovery and quant_next/portfolio: forecast contracts,
  joint scenarios and target portfolio optimization.
- quant_next/risk: independent order authorization and kill/halt controls.
- quant_next/execution and quant_next/paper: order lifecycle, paper fills,
  event journal and accounting delivery.
- quant_next/accounting: cash, NAV, tax lots, fees and policy-aware tax.

The legacy heuristic loops remain quarantined from new-risk execution. The
scenario-based paper bot is the integrated decision path; it is not a claim
that a forecast model has already been trained, calibrated or proven profitable.

## Tests

~~~bash
python -m pytest -q
~~~

## Live deployment status

**Not approved for live trading.** Before connecting a live broker, the
project still needs a licensed and operational market-data source, a production
forecast provider with independently reviewed calibration, broker order and
fill reconciliation, professionally verified statutory charges and tax
policies, corporate-action reconciliation, production monitoring and a
prospective paper/shadow record. Live routing must be introduced as a separate
adapter with its own operational and risk approval; it must not be enabled by
changing the paper-bot mode.
