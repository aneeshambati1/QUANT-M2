# QUANT-M2

Point-in-time aware, tax-accurate, event-sourced quantitative research
framework for Indian equity markets (NSE/BSE).

> **Project name:** QUANT-M2  
> **Python package:** `quant_next` (intentionally distinct from the project name)

## Overview

QUANT-M2 is a research-first framework designed for rigorous backtesting
and validation of trading strategies with:

- **Point-in-time integrity** — no look-ahead bias, ever
- **Pathwise tax evaluation** — lot-level FIFO tracking for dematerialised securities
- **Event-sourced execution** — idempotent order and fill processing
- **Independent risk authority** — cannot be bypassed by any component
- **Shared capital allocation** — no fixed strategy sleeves

## Installation

```bash
cd QUANT-M2
pip install -e .
```

For development (includes pytest and python-dotenv):

```bash
pip install -e ".[dev]"
```

## Usage

```python
from quant_next.core import Security, PITTimestamp, QuantNextConfig
from quant_next.truth import BiTemporalStore, SecurityMaster
from quant_next.accounting import TaxLotLedger, CashLedger
from quant_next.execution import EventStore, OrderManager
from quant_next.risk import RiskAuthority
from quant_next.evaluation import WalkForwardValidator, PerformanceMetrics
from quant_next.paper import PaperTradingEngine
from quant_next.research import MechanismRegistry
from quant_next.discovery import DisclosureFlowFamily

# Load configuration (reads .env only when python-dotenv is installed)
config = QuantNextConfig.from_env()

# Initialise core components
store = BiTemporalStore()
master = SecurityMaster(store)
ledger = TaxLotLedger()
cash = CashLedger(initial_balance=Decimal('1000000'))
```

## Testing

```bash
pytest
```

Run with verbose output:

```bash
pytest -v
```

## Architecture

See [the target architecture](docs/architecture/target_architecture.md) and [the completion plan](docs/implementation_plan.md). Current tested implementation status is tracked in [the evidence register](docs/evidence_register.md) and [the institutional roadmap](docs/institutional_build_roadmap.md).

## License

Proprietary. See LICENSE (when added).
