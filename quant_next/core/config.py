"""Configuration management for QUANT-M2.

Import-time behaviour
---------------------
This module performs **no** environment mutation at import time.
``load_dotenv()`` is invoked explicitly by :meth:`QuantNextConfig.from_env`,
so importing ``quant_next.core`` never reads ``.env`` or alters
``os.environ`` as a side effect.

Optional dependency
-------------------
``python-dotenv`` is optional.  When it is unavailable, ``from_env`` still
works using the process environment; only ``.env`` file loading is skipped.
The skip is reported through :func:`dotenv_status` rather than silently.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Dict, Any
from dataclasses import dataclass, field
from decimal import Decimal

import yaml

try:  # optional: .env file support
    from dotenv import load_dotenv as _load_dotenv
    _DOTENV_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised via monkeypatch in tests
    _load_dotenv = None  # type: ignore[assignment]
    _DOTENV_AVAILABLE = False


def dotenv_status() -> bool:
    """Return True when python-dotenv is importable.

    Callers that require ``.env`` loading must check this explicitly instead
    of assuming the file was read.
    """
    return _DOTENV_AVAILABLE


@dataclass
class DatabaseConfig:
    """Database configuration."""
    url: str = "sqlite:///quant_next.db"
    echo: bool = False
    pool_size: int = 5
    max_overflow: int = 10


@dataclass
class RiskConfig:
    """Risk management configuration."""
    max_position_pct: Decimal = Decimal('0.05')  # 5% per position
    max_sector_pct: Decimal = Decimal('0.25')    # 25% per sector
    max_drawdown_pct: Decimal = Decimal('0.15')  # 15% max drawdown
    min_cash_reserve_pct: Decimal = Decimal('0.05')  # 5% cash reserve


@dataclass
class ExecutionConfig:
    """Execution configuration."""
    default_slippage_pct: Decimal = Decimal('0.001')  # 0.1% slippage
    market_impact_coefficient: Decimal = Decimal('0.1')
    max_participation_rate: Decimal = Decimal('0.02')  # 2% of volume


@dataclass
class TaxConfig:
    """Tax configuration.

    These are placeholder defaults.  Actual statutory rates must be loaded
    from the dated rule calendar (see ``quant_next.rules``) and verified
    against primary sources before use in any financial calculation.
    """
    stcg_rate: Decimal = Decimal('0.20')   # 20% short-term capital gains
    ltcg_rate: Decimal = Decimal('0.125')  # 12.5% long-term capital gains
    stt_rate: Decimal = Decimal('0.001')   # 0.1% securities transaction tax
    ltcg_threshold: Decimal = Decimal('125000')  # ₹1.25 lakh threshold


@dataclass
class EvaluationConfig:
    """Evaluation configuration."""
    walk_forward_window_days: int = 252  # 1 year training window
    test_window_days: int = 63           # 3 months test window
    step_days: int = 21                  # 1 month steps
    embargo_days: int = 5                # 5-day embargo after test period


@dataclass
class QuantNextConfig:
    """Main configuration class."""
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    tax: TaxConfig = field(default_factory=TaxConfig)
    evaluation: EvaluationConfig = field(default_factory=EvaluationConfig)

    # General settings
    debug: bool = False
    log_level: str = "INFO"
    data_directory: Path = field(default_factory=lambda: Path("data"))

    @classmethod
    def from_env(cls, dotenv_path: Optional[Path] = None) -> QuantNextConfig:
        """Create configuration from environment variables.

        Loads ``.env`` here (not at import time) when python-dotenv is
        installed.  If it is not installed, the process environment is used
        and no file is read.

        Args:
            dotenv_path: Explicit path to a ``.env`` file.  When ``None``,
                python-dotenv's default search behaviour applies.
        """
        if _DOTENV_AVAILABLE:
            if dotenv_path is not None:
                _load_dotenv(dotenv_path=dotenv_path, override=False)
            else:
                _load_dotenv(override=False)

        config = cls()

        # Database
        db_url = os.getenv('DATABASE_URL')
        if db_url:
            config.database.url = db_url

        # Risk limits
        pos_pct = os.getenv('MAX_POSITION_PCT')
        if pos_pct:
            config.risk.max_position_pct = Decimal(pos_pct)

        # Tax rates (use environment overrides carefully)
        stcg = os.getenv('STCG_RATE')
        if stcg:
            config.tax.stcg_rate = Decimal(stcg)

        # Debug mode
        config.debug = os.getenv('DEBUG', 'false').lower() == 'true'

        return config

    @classmethod
    def from_yaml(cls, path: Path) -> QuantNextConfig:
        """Load configuration from YAML file."""
        with open(path, 'r') as f:
            data = yaml.safe_load(f)

        config = cls()

        # Load database config
        if 'database' in data:
            config.database.url = data['database'].get('url', config.database.url)
            config.database.echo = data['database'].get('echo', config.database.echo)

        # Load risk config
        if 'risk' in data:
            config.risk.max_position_pct = Decimal(
                str(data['risk'].get('max_position_pct', config.risk.max_position_pct))
            )
            config.risk.max_sector_pct = Decimal(
                str(data['risk'].get('max_sector_pct', config.risk.max_sector_pct))
            )

        # Load tax config
        if 'tax' in data:
            config.tax.stcg_rate = Decimal(
                str(data['tax'].get('stcg_rate', config.tax.stcg_rate))
            )
            config.tax.ltcg_rate = Decimal(
                str(data['tax'].get('ltcg_rate', config.tax.ltcg_rate))
            )

        return config

    def to_dict(self) -> Dict[str, Any]:
        """Convert configuration to dictionary."""
        return {
            'database': {
                'url': self.database.url,
                'echo': self.database.echo,
                'pool_size': self.database.pool_size,
                'max_overflow': self.database.max_overflow,
            },
            'risk': {
                'max_position_pct': str(self.risk.max_position_pct),
                'max_sector_pct': str(self.risk.max_sector_pct),
                'max_drawdown_pct': str(self.risk.max_drawdown_pct),
                'min_cash_reserve_pct': str(self.risk.min_cash_reserve_pct),
            },
            'execution': {
                'default_slippage_pct': str(self.execution.default_slippage_pct),
                'market_impact_coefficient': str(self.execution.market_impact_coefficient),
                'max_participation_rate': str(self.execution.max_participation_rate),
            },
            'tax': {
                'stcg_rate': str(self.tax.stcg_rate),
                'ltcg_rate': str(self.tax.ltcg_rate),
                'stt_rate': str(self.tax.stt_rate),
                'ltcg_threshold': str(self.tax.ltcg_threshold),
            },
            'evaluation': {
                'walk_forward_window_days': self.evaluation.walk_forward_window_days,
                'test_window_days': self.evaluation.test_window_days,
                'step_days': self.evaluation.step_days,
                'embargo_days': self.evaluation.embargo_days,
            },
            'debug': self.debug,
            'log_level': self.log_level,
        }


def get_config() -> QuantNextConfig:
    """Get configuration instance from environment."""
    return QuantNextConfig.from_env()
