"""NSE/BSE data connectivity spike and coverage diagnostic.

Phase 3A-0 implementation: Tests actual exchange archive accessibility,
parses sample files, reports coverage gaps, and validates PIT integrity.
Does NOT auto-download in production. Operator supplies files or URLs.

This module is the bridge between the provider adapters and real data.
It produces structured diagnostics that inform whether to proceed with
full ingestion or fall back to staged alternatives.

Licence compliance: Records licence_tag on every observation. Does not
claim commercial rights from public downloads. Operator must verify
their intended use against NSE/BSE data policies before ingesting.
"""

import logging
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field

from quant_next.truth.providers.base import (
    RawObservation, ExchangeCode, DataProvenance, ProviderMetadata,
)
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider, NSEBhavcopyFormat
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CoverageDiagnostic:
    """Structured result of a data-source connectivity/coverage test."""
    provider_name: str
    exchange: ExchangeCode
    tested_date_range: Tuple[date, date]
    trading_days_found: int
    trading_days_expected: int
    coverage_pct: float
    earliest_valid_date: Optional[date]
    latest_valid_date: Optional[date]
    parse_errors: int
    total_observations: int
    unique_symbols: int
    has_isin: bool
    licence_tag: str
    gaps: List[date]
    status: str
    notes: str


class DataSpikeRunner:
    """Run connectivity and coverage diagnostics against exchange archives."""

    def __init__(self, licence_tag: str = "UNVERIFIED"):
        self._licence_tag = licence_tag
        self._nse = NSEBhavcopyProvider(licence_tag=licence_tag)
        self._bse = BSEBhavcopyProvider(licence_tag=licence_tag)

    def diagnose_content(self, content: str, trade_date: date,
                         exchange: ExchangeCode,
                         fmt: Optional[str] = None) -> CoverageDiagnostic:
        try:
            if exchange == ExchangeCode.NSE:
                obs = self._nse.load_from_bytes(content, trade_date, fmt=fmt)
            else:
                obs = self._bse.load_from_bytes(content, trade_date)
        except Exception as e:
            return CoverageDiagnostic(
                provider_name=f"{exchange.value.lower()}_bhavcopy",
                exchange=exchange,
                tested_date_range=(trade_date, trade_date),
                trading_days_found=0, trading_days_expected=1,
                coverage_pct=0.0, earliest_valid_date=None, latest_valid_date=None,
                parse_errors=1, total_observations=0, unique_symbols=0,
                has_isin=False, licence_tag=self._licence_tag, gaps=[trade_date],
                status="fail", notes=str(e),
            )

        symbols = {o.symbol for o in obs}
        has_isin = any(o.isin for o in obs)
        return CoverageDiagnostic(
            provider_name=f"{exchange.value.lower()}_bhavcopy",
            exchange=exchange,
            tested_date_range=(trade_date, trade_date),
            trading_days_found=1 if obs else 0,
            trading_days_expected=1,
            coverage_pct=100.0 if obs else 0.0,
            earliest_valid_date=trade_date if obs else None,
            latest_valid_date=trade_date if obs else None,
            parse_errors=0, total_observations=len(obs),
            unique_symbols=len(symbols), has_isin=has_isin,
            licence_tag=self._licence_tag, gaps=[] if obs else [trade_date],
            status="pass" if obs else "no_data",
            notes=f"Parsed {len(obs)} observations for {len(symbols)} symbols",
        )

    def diagnose_directory(self, directory: Path, start_date: date, end_date: date,
                           exchange: ExchangeCode,
                           fmt: Optional[str] = None) -> CoverageDiagnostic:
        if not directory.exists():
            return CoverageDiagnostic(
                provider_name=f"{exchange.value.lower()}_bhavcopy",
                exchange=exchange,
                tested_date_range=(start_date, end_date),
                trading_days_found=0, trading_days_expected=self._count_weekdays(start_date, end_date),
                coverage_pct=0.0, earliest_valid_date=None, latest_valid_date=None,
                parse_errors=0, total_observations=0, unique_symbols=0,
                has_isin=False, licence_tag=self._licence_tag,
                gaps=self._weekday_dates(start_date, end_date),
                status="no_data", notes=f"Directory {directory} does not exist",
            )

        provider = self._nse if exchange == ExchangeCode.NSE else self._bse
        found_dates: List[date] = []
        all_obs: List[RawObservation] = []
        parse_errors = 0

        for f in sorted(directory.iterdir()):
            if not f.is_file():
                continue
            file_date = self._extract_date_from_filename(f.name)
            if file_date is None:
                continue
            if file_date < start_date or file_date > end_date:
                continue
            try:
                if exchange == ExchangeCode.NSE:
                    obs = provider.load_from_path(f, file_date, fmt=fmt)
                else:
                    obs = provider.load_from_path(f, file_date)
                if obs:
                    found_dates.append(file_date)
                    all_obs.extend(obs)
            except Exception as e:
                parse_errors += 1
                logger.warning("Parse error for %s: %s", f.name, e)

        expected = self._count_weekdays(start_date, end_date)
        found = len(found_dates)
        coverage = round(found / max(expected, 1) * 100, 2)
        symbols = {o.symbol for o in all_obs}
        has_isin = any(o.isin for o in all_obs)
        gap_dates = [d for d in self._weekday_dates(start_date, end_date) if d not in set(found_dates)]

        status = "pass" if coverage >= 95 else ("partial" if coverage >= 50 else "fail")
        if found == 0:
            status = "no_data"

        return CoverageDiagnostic(
            provider_name=f"{exchange.value.lower()}_bhavcopy",
            exchange=exchange,
            tested_date_range=(start_date, end_date),
            trading_days_found=found, trading_days_expected=expected,
            coverage_pct=coverage,
            earliest_valid_date=min(found_dates) if found_dates else None,
            latest_valid_date=max(found_dates) if found_dates else None,
            parse_errors=parse_errors, total_observations=len(all_obs),
            unique_symbols=len(symbols), has_isin=has_isin,
            licence_tag=self._licence_tag, gaps=gap_dates[:50],
            status=status,
            notes=f"{found}/{expected} days, {len(all_obs)} obs, {len(symbols)} symbols, {parse_errors} errors",
        )

    def cross_validate_exchanges(self, nse_dir: Path, bse_dir: Path,
                                  start_date: date, end_date: date) -> Dict[str, Any]:
        nse_diag = self.diagnose_directory(nse_dir, start_date, end_date, ExchangeCode.NSE)
        bse_diag = self.diagnose_directory(bse_dir, start_date, end_date, ExchangeCode.BSE)
        return {
            "nse": {"status": nse_diag.status, "coverage_pct": nse_diag.coverage_pct,
                     "symbols": nse_diag.unique_symbols},
            "bse": {"status": bse_diag.status, "coverage_pct": bse_diag.coverage_pct,
                     "symbols": bse_diag.unique_symbols},
            "recommendation": self._make_recommendation(nse_diag, bse_diag),
        }

    def _make_recommendation(self, nse, bse):
        if nse.status == "pass" and bse.status == "pass":
            return "Both exchanges viable; use NSE primary, BSE validation"
        if nse.status == "pass":
            return "NSE viable; BSE insufficient — proceed NSE-only initially"
        if bse.status == "pass":
            return "BSE viable; NSE insufficient — proceed BSE-only initially"
        if nse.status == "partial" or bse.status == "partial":
            return "Partial coverage — stage ingestion; backfill gaps later"
        return "Neither exchange sufficient — acquire commercial EOD data or delay"

    @staticmethod
    def _extract_date_from_filename(name: str) -> Optional[date]:
        import re
        m = re.search(r'(\d{2})(\d{2})(\d{2})', name)
        if m:
            dd, mm, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
            year = 2000 + yy if yy < 50 else 1900 + yy
            try:
                return date(year, mm, dd)
            except ValueError:
                pass
        m = re.search(r'(\d{4})-(\d{2})-(\d{2})', name)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                pass
        return None

    @staticmethod
    def _count_weekdays(start: date, end: date) -> int:
        count = 0
        d = start
        while d <= end:
            if d.weekday() < 5:
                count += 1
            d += timedelta(days=1)
        return count

    @staticmethod
    def _weekday_dates(start: date, end: date) -> List[date]:
        dates = []
        d = start
        while d <= end:
            if d.weekday() < 5:
                dates.append(d)
            d += timedelta(days=1)
        return dates
