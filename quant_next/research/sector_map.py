"""Sector map bootstrap from NSE industry classification.

Provides a static sector mapping for Indian equities. In production,
this would be loaded from NSE's official industry classification file
or a maintained CSV. This module provides the interface and a small
built-in seed map for testing.

The map is PIT-safe: it records the effective date of each assignment.
Symbols not in the map are assigned to "UNCLASSIFIED".
"""

from datetime import date
from typing import Dict, Optional
from dataclasses import dataclass
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SectorAssignment:
    symbol: str
    sector: str
    sub_sector: str
    effective_date: date


class SectorMap:
    """PIT-aware sector classification for Indian equities."""

    def __init__(self):
        self._assignments: Dict[str, SectorAssignment] = {}
        self._load_seed_map()

    def _load_seed_map(self):
        seed = {
            "HDFCBANK": ("Financial Services", "Banks"),
            "ICICIBANK": ("Financial Services", "Banks"),
            "SBIN": ("Financial Services", "PSU Banks"),
            "KOTAKBANK": ("Financial Services", "Banks"),
            "AXISBANK": ("Financial Services", "Banks"),
            "BAJFINANCE": ("Financial Services", "NBFC"),
            "HDFCLIFE": ("Financial Services", "Insurance"),
            "SBILIFE": ("Financial Services", "Insurance"),
            "TCS": ("Information Technology", "IT Services"),
            "INFY": ("Information Technology", "IT Services"),
            "WIPRO": ("Information Technology", "IT Services"),
            "HCLTECH": ("Information Technology", "IT Services"),
            "TECHM": ("Information Technology", "IT Services"),
            "RELIANCE": ("Energy", "Oil & Gas"),
            "ONGC": ("Energy", "Oil & Gas"),
            "BPCL": ("Energy", "Oil & Gas"),
            "IOC": ("Energy", "Oil & Gas"),
            "NTPC": ("Utilities", "Power"),
            "POWERGRID": ("Utilities", "Power Transmission"),
            "HINDUNILVR": ("Consumer Goods", "FMCG"),
            "ITC": ("Consumer Goods", "FMCG"),
            "NESTLEIND": ("Consumer Goods", "FMCG"),
            "BRITANNIA": ("Consumer Goods", "FMCG"),
            "TATACONSUM": ("Consumer Goods", "FMCG"),
            "MARUTI": ("Automobile", "Passenger Vehicles"),
            "TATAMOTORS": ("Automobile", "Commercial Vehicles"),
            "M&M": ("Automobile", "SUVs"),
            "BAJAJ-AUTO": ("Automobile", "Two Wheelers"),
            "TATASTEEL": ("Metals", "Steel"),
            "JSWSTEEL": ("Metals", "Steel"),
            "HINDALCO": ("Metals", "Aluminium"),
            "VEDL": ("Metals", "Diversified Metals"),
            "SUNPHARMA": ("Healthcare", "Pharma"),
            "TITAN": ("Consumer Durables", "Jewellery"),
            "ADANIENT": ("Infrastructure", "Trading"),
            "ASIANPAINT": ("Consumer Durables", "Paints"),
            "ULTRACEMCO": ("Construction", "Cement"),
            "LT": ("Infrastructure", "Engineering"),
        }
        ref_date = date(2024, 1, 1)
        for sym, (sector, sub) in seed.items():
            self._assignments[sym] = SectorAssignment(
                symbol=sym, sector=sector, sub_sector=sub, effective_date=ref_date)
        logger.info("Sector map loaded: %d symbols", len(self._assignments))

    def get_sector(self, symbol: str) -> str:
        assignment = self._assignments.get(symbol)
        return assignment.sector if assignment else "UNCLASSIFIED"

    def get_sub_sector(self, symbol: str) -> str:
        assignment = self._assignments.get(symbol)
        return assignment.sub_sector if assignment else "UNCLASSIFIED"

    def get_full_map(self) -> Dict[str, str]:
        return {sym: a.sector for sym, a in self._assignments.items()}

    def add_assignment(self, symbol: str, sector: str, sub_sector: str = "",
                       effective_date: Optional[date] = None):
        self._assignments[symbol] = SectorAssignment(
            symbol=symbol, sector=sector, sub_sector=sub_sector,
            effective_date=effective_date or date.today())

    def load_from_csv(self, filepath: str, symbol_col: str = "SYMBOL",
                      sector_col: str = "SECTOR", sub_col: str = "SUB_SECTOR"):
        import csv
        count = 0
        with open(filepath, "r") as f:
            reader = csv.DictReader(f)
            for row in reader:
                sym = row.get(symbol_col, "").strip()
                sec = row.get(sector_col, "").strip()
                sub = row.get(sub_col, "").strip()
                if sym and sec:
                    self.add_assignment(sym, sec, sub)
                    count += 1
        logger.info("Loaded %d sector assignments from %s", count, filepath)

    @property
    def n_symbols(self) -> int:
        return len(self._assignments)

    def statistics(self) -> Dict[str, int]:
        sectors: Dict[str, int] = {}
        for a in self._assignments.values():
            sectors[a.sector] = sectors.get(a.sector, 0) + 1
        return {"total_symbols": len(self._assignments),
                "total_sectors": len(sectors),
                "by_sector": sectors}
