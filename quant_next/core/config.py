"""Configuration management for QUANT-NEXT."""

import os
from pathlib import Path
from typing import Optional, Dict, Any
from dataclasses import dataclass, field
from decimal import Decimal
from dotenv import load_dotenv
import yaml

# Load environment variables
load_dotenv()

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
    """Tax configuration."""
    stcg_rate: Decimal = Decimal('0.20')  # 20% short-term capital gains
    ltcg_rate: Decimal = Decimal('0.125')  # 12.5% long-term capital gains
    stt_rate: Decimal = Decimal('0.001')  # 0.1% securities transaction tax
    ltcg_threshold: Decimal = Decimal('125000')  # ₹1.25 lakh threshold

@dataclass
class EvaluationConfig:
    """Evaluation configuration."""
    walk_forward_window_days: int = 252  # 1 year training window
    test_window_days: int = 63  # 3 months test window
    step_days: int = 21  # 1 month steps
    embargo_days: int = 5  # 5-day embargo after test period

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
    data_directory: Path = Path("data")
    
    @classmethod
    def from_env(cls) -> 'QuantNextConfig':
        """Create configuration from environment variables."""
        config = cls()
        
        # Database
        if os.getenv('DATABASE_URL'):
            config.database.url = os.getenv('DATABASE_URL')
        
        # Risk limits
        if os.getenv('MAX_POSITION_PCT'):
            config.risk.max_position_pct = Decimal(os.getenv('MAX_POSITION_PCT'))
        
        # Tax rates (use environment overrides carefully)
        if os.getenv('STCG_RATE'):
            config.tax.stcg_rate = Decimal(os.getenv('STCG_RATE'))
        
        # Debug mode
        config.debug = os.getenv('DEBUG', 'false').lower() == 'true'
        
        return config
    
    @classmethod
    def from_yaml(cls, path: Path) -> 'QuantNextConfig':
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
            config.risk.max_position_pct = Decimal(str(data['risk'].get('max_position_pct', config.risk.max_position_pct)))
            config.risk.max_sector_pct = Decimal(str(data['risk'].get('max_sector_pct', config.risk.max_sector_pct)))
        
        # Load tax config
        if 'tax' in data:
            config.tax.stcg_rate = Decimal(str(data['tax'].get('stcg_rate', config.tax.stcg_rate)))
            config.tax.ltcg_rate = Decimal(str(data['tax'].get('ltcg_rate', config.tax.ltcg_rate)))
        
        return config
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert configuration to dictionary."""
        return {
            'database': {
                'url': self.database.url,
                'echo': self.database.echo,
                'pool_size': self.database.pool_size,
                'max_overflow': self.database.max_overflow
            },
            'risk': {
                'max_position_pct': str(self.risk.max_position_pct),
                'max_sector_pct': str(self.risk.max_sector_pct),
                'max_drawdown_pct': str(self.risk.max_drawdown_pct),
                'min_cash_reserve_pct': str(self.risk.min_cash_reserve_pct)
            },
            'execution': {
                'default_slippage_pct': str(self.execution.default_slippage_pct),
                'market_impact_coefficient': str(self.execution.market_impact_coefficient),
                'max_participation_rate': str(self.execution.max_participation_rate)
            },
            'tax': {
                'stcg_rate': str(self.tax.stcg_rate),
                'ltcg_rate': str(self.tax.ltcg_rate),
                'stt_rate': str(self.tax.stt_rate),
                'ltcg_threshold': str(self.tax.ltcg_threshold)
            },
            'evaluation': {
                'walk_forward_window_days': self.evaluation.walk_forward_window_days,
                'test_window_days': self.evaluation.test_window_days,
                'step_days': self.evaluation.step_days,
                'embargo_days': self.evaluation.embargo_days
            },
            'debug': self.debug,
            'log_level': self.log_level
        }

def get_config() -> QuantNextConfig:
    """Get configuration instance."""
    return QuantNextConfig.from_env()
