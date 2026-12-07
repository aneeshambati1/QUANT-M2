# QUANT-NEXT

Point-in-time aware, tax-accurate, event-sourced quantitative trading research framework for Indian equity markets.

## Overview

QUANT-NEXT is a research-first framework designed for rigorous backtesting and validation of trading strategies with:

- **Point-in-time integrity**: No look-ahead bias, ever
- **Pathwise tax evaluation**: Lot-level tracking with FIFO for dematerialized securities
- **Event-sourced execution**: Idempotent order and fill processing
- **Independent risk authority**: Cannot be bypassed by any component
- **Shared capital allocation**: No fixed strategy sleeves

## Architecture

### Stage 0: Truth Plane
- Bi-temporal data store (event_time, known_time, ingestion_time)
- Security master with point-in-time validity
- Corporate actions and adjustments
- Dated rule and cost calendars

### Stage 1: Accounting & Execution
- Tax-lot ledger with FIFO enforcement
- Loss-pool ledger with character preservation
- Cash and settlement ledger
- Execution simulator with realistic constraints
- Independent risk authority

### Stage 2: Evaluation Harness
- Walk-forward validation framework
- Daily portfolio mark-to-market
- Selection-bias testing (DSR, PBO)
- Evidence registry

## Installation

```bash
cd QUANT-NEXT
pip install -e .
```

## Usage

```python
from quant_next.core import QuantSystem

# Initialize system
system = QuantSystem(
    config_path='configs/default.yaml'
)

# Load data
system.truth.load_universe(as_of='2020-01-01')

# Run evaluation
results = system.evaluation.walk_forward(
    train_days=252,
    test_days=63,
    step_days=21
)
```

## Testing

```bash
pytest tests/ -v
```

## License

MIT
