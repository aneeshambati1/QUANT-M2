"""Unit tests for security master."""

import pytest
from datetime import date
from uuid import uuid4

from quant_next.core.types import Security
from quant_next.core.enums import SecurityType, Exchange
from quant_next.truth.security_master import SecurityMaster
from quant_next.core.exceptions import SecurityNotFoundError


class TestSecurityMaster:
    """Test suite for SecurityMaster."""
    
    def test_register_and_retrieve_security(self):
        """Test registering and retrieving a security."""
        master = SecurityMaster()
        
        security = Security(
            id=uuid4(),
            symbol="RELIANCE",
            isin="INE002A01018",
            exchange=Exchange.NSE.value,
            security_type=SecurityType.EQUITY.value,
            listing_date=date(1996, 1, 1)
        )
        
        master.register_security(security, date(1996, 1, 1))
        
        # Retrieve by ISIN
        retrieved = master.get_security_by_isin("INE002A01018", date(2020, 1, 1))
        assert retrieved is not None
        assert retrieved.symbol == "RELIANCE"
        
        # Retrieve by symbol
        retrieved = master.get_security_by_symbol("RELIANCE", date(2020, 1, 1))
        assert retrieved is not None
        assert retrieved.isin == "INE002A01018"
    
    def test_point_in_time_query(self):
        """Test point-in-time queries."""
        master = SecurityMaster()
        
        security = Security(
            id=uuid4(),
            symbol="TEST",
            isin="INE999Z01018",
            exchange=Exchange.NSE.value,
            security_type=SecurityType.EQUITY.value,
            listing_date=date(2020, 1, 1)
        )
        
        master.register_security(security, date(2020, 1, 1))
        
        # Query before listing
        result = master.get_security_by_isin("INE999Z01018", date(2019, 12, 31))
        assert result is None
        
        # Query after listing
        result = master.get_security_by_isin("INE999Z01018", date(2020, 1, 2))
        assert result is not None
    
    def test_symbol_change(self):
        """Test symbol change handling."""
        master = SecurityMaster()
        
        security = Security(
            id=uuid4(),
            symbol="OLDNAME",
            isin="INE888Z01018",
            exchange=Exchange.NSE.value,
            security_type=SecurityType.EQUITY.value,
            listing_date=date(2020, 1, 1)
        )
        
        master.register_security(security, date(2020, 1, 1))
        
        # Record symbol change
        master.record_symbol_change("INE888Z01018", "NEWNAME", date(2020, 6, 1))
        
        # Old symbol should work before change
        result = master.get_security_by_symbol("OLDNAME", date(2020, 5, 31))
        assert result is not None
        assert result.symbol == "OLDNAME"
        
        # New symbol should work after change
        result = master.get_security_by_symbol("NEWNAME", date(2020, 6, 2))
        assert result is not None
        assert result.symbol == "NEWNAME"
        
        # Old symbol should not work after change
        result = master.get_security_by_symbol("OLDNAME", date(2020, 6, 2))
        assert result is None
    
    def test_delisting(self):
        """Test delisting handling."""
        master = SecurityMaster()
        
        security = Security(
            id=uuid4(),
            symbol="DELISTED",
            isin="INE777Z01018",
            exchange=Exchange.NSE.value,
            security_type=SecurityType.EQUITY.value,
            listing_date=date(2020, 1, 1)
        )
        
        master.register_security(security, date(2020, 1, 1))
        master.record_delisting("INE777Z01018", date(2020, 12, 31))
        
        # Should be active before delisting
        result = master.get_security_by_isin("INE777Z01018", date(2020, 12, 30))
        assert result is not None
        assert result.is_active_on(date(2020, 12, 30))
        
        # Should be inactive after delisting
        result = master.get_security_by_isin("INE777Z01018", date(2021, 1, 1))
        assert result is not None
        assert not result.is_active_on(date(2021, 1, 1))
    
    def test_get_active_securities(self):
        """Test getting active securities."""
        master = SecurityMaster()
        
        # Register multiple securities
        for i in range(3):
            security = Security(
                id=uuid4(),
                symbol=f"SEC{i}",
                isin=f"INE{i:03d}Z01018",
                exchange=Exchange.NSE.value,
                security_type=SecurityType.EQUITY.value,
                listing_date=date(2020, 1, 1)
            )
            master.register_security(security, date(2020, 1, 1))
        
        # Delist one
        master.record_delisting("INE001Z01018", date(2020, 6, 1))
        
        # Get active securities
        active = master.get_active_securities(date(2020, 7, 1))
        assert len(active) == 2
        
        # Filter by exchange
        active = master.get_active_securities(date(2020, 7, 1), exchange=Exchange.NSE.value)
        assert len(active) == 2
