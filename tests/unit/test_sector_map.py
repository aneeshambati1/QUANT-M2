"""Unit tests for SectorMap bootstrap."""
import pytest
from quant_next.research.sector_map import SectorMap

class TestSectorMapBasics:
    def test_known_symbol_returns_sector(self):
        sm = SectorMap()
        assert sm.get_sector("RELIANCE") == "Energy"
        assert sm.get_sector("TCS") == "Information Technology"
        assert sm.get_sector("HDFCBANK") == "Financial Services"

    def test_unknown_symbol_returns_unclassified(self):
        sm = SectorMap()
        assert sm.get_sector("NONEXISTENT") == "UNCLASSIFIED"

    def test_get_full_map(self):
        sm = SectorMap()
        m = sm.get_full_map()
        assert isinstance(m, dict)
        assert len(m) > 30
        assert m["INFY"] == "Information Technology"

    def test_add_assignment(self):
        sm = SectorMap()
        sm.add_assignment("NEWSTOCK", "Test Sector", "Test Sub")
        assert sm.get_sector("NEWSTOCK") == "Test Sector"
        assert sm.get_sub_sector("NEWSTOCK") == "Test Sub"

    def test_statistics(self):
        sm = SectorMap()
        stats = sm.statistics()
        assert stats["total_symbols"] > 30
        assert stats["total_sectors"] >= 8
        assert "Financial Services" in stats["by_sector"]

    def test_n_symbols_property(self):
        sm = SectorMap()
        assert sm.n_symbols > 30
