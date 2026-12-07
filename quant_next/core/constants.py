"""System-wide constants for QUANT-NEXT."""

from decimal import Decimal

# Time constants
TRADING_DAYS_PER_YEAR = 252
MINUTES_PER_TRADING_DAY = 375  # 6 hours 15 minutes
SECONDS_PER_TRADING_DAY = MINUTES_PER_TRADING_DAY * 60

# Market constants
DEFAULT_TICK_SIZE = Decimal('0.05')  # ₹0.05
DEFAULT_LOT_SIZE = 1

# Tax constants (verify against current law before use)
STCG_HOLDING_PERIOD_MONTHS = 12  # Short-term capital gains threshold
LTCG_EXEMPTION_THRESHOLD = Decimal('125000')  # ₹1.25 lakh

# Risk constants
MIN_CASH_RESERVE = Decimal('0.01')  # 1% minimum cash reserve
MAX_LEVERAGE = Decimal('1.0')  # No leverage in paper trading

# Data quality constants
MAX_DATA_STALENESS_HOURS = 24  # Data older than 24 hours is stale
MIN_DATA_POINTS_FOR_VALIDITY = 10  # Minimum data points for validity

# Evaluation constants
MIN_TRAINING_SAMPLES = 100  # Minimum samples for training
MIN_TEST_SAMPLES = 20  # Minimum samples for testing
MAX_CORRELATION_THRESHOLD = Decimal('0.8')  # Maximum correlation threshold

# Execution constants
MAX_SLIPPAGE_PERCENT = Decimal('0.02')  # 2% maximum slippage
MIN_ORDER_SIZE = Decimal('1')  # Minimum order size
MAX_PARTICIPATION_RATE = Decimal('0.05')  # 5% maximum participation rate

# System constants
VERSION = "0.1.0"
SYSTEM_NAME = "QUANT-NEXT"
DEFAULT_TIMEZONE = "Asia/Kolkata"
