"""Unit tests for configuration management."""

import pytest
from decimal import Decimal
from pathlib import Path
import tempfile
import yaml

from quant_next.core.config import QuantNextConfig, get_config

def test_default_config():
    """Test default configuration values."""
    config = QuantNextConfig()
    
    assert config.database.url == "sqlite:///quant_next.db"
    assert config.risk.max_position_pct == Decimal('0.05')
    assert config.tax.stcg_rate == Decimal('0.20')
    assert config.debug is False

def test_config_from_yaml():
    """Test loading configuration from YAML file."""
    config_data = {
        'database': {
            'url': 'postgresql://user:pass@localhost/quant',
            'echo': True
        },
        'risk': {
            'max_position_pct': '0.03',
            'max_sector_pct': '0.20'
        },
        'tax': {
            'stcg_rate': '0.20',
            'ltcg_rate': '0.125'
        }
    }
    
    with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as f:
        yaml.dump(config_data, f)
        config_path = Path(f.name)
    
    try:
        config = QuantNextConfig.from_yaml(config_path)
        assert config.database.url == 'postgresql://user:pass@localhost/quant'
        assert config.database.echo is True
        assert config.risk.max_position_pct == Decimal('0.03')
        assert config.risk.max_sector_pct == Decimal('0.20')
    finally:
        config_path.unlink()

def test_config_serialization():
    """Test configuration serialization."""
    config = QuantNextConfig()
    config_dict = config.to_dict()
    
    assert 'database' in config_dict
    assert 'risk' in config_dict
    assert 'tax' in config_dict
    assert config_dict['risk']['max_position_pct'] == '0.05'
