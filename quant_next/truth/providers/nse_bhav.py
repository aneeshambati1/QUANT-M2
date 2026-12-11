"""NSE bhavcopy adapter (legacy CSV + UDiFF formats).

Does NOT auto-download. Operator supplies files via load_from_path/load_from_bytes.
Licence: NSE Market Data Sharing & Usage Policy applies.

Stage 1 (D10): UDiFF FinInstrmId is an exchange instrument code, NOT an ISIN.
It is never used as an ISIN. ISINs are structurally validated; a missing/invalid
ISIN leaves identity UNRESOLVED (isin=None) and the raw row is retained for
reconciliation rather than fabricating an identifier.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Dict, Any
from pathlib import Path
import csv
import io
import logging

from quant_next.truth.providers.base import (
    MarketDataProvider, RawObservation, ProviderMetadata,
    DataProvenance, ExchangeCode,
)

logger = logging.getLogger(__name__)


class NSEBhavcopyFormat:
    LEGACY_CSV = "legacy_csv"
    UDIFF = "udiff"


def _valid_isin(value: Optional[str]) -> Optional[str]:
    """Return a normalized ISIN only if structurally valid, else None.

    Indian equity ISINs are 12 characters: 2-letter country prefix followed by
    10 alphanumeric characters. A numeric exchange code (e.g. FinInstrmId) fails
    this check and is rejected, so it can never masquerade as an ISIN.
    """
    if not value:
        return None
    v = value.strip().upper()
    if len(v) != 12:
        return None
    if not v[:2].isalpha() or not v[2:].isalnum():
        return None
    return v


def _opt_decimal(val: Optional[str]) -> Optional[Decimal]:
    if val is None:
        return None
    val = val.strip()
    if not val or val in ("-", "--", ""):
        return None
    try:
        return Decimal(val)
    except InvalidOperation:
        return None


def _opt_int(val: Optional[str]) -> Optional[int]:
    if val is None:
        return None
    val = val.strip()
    if not val or val in ("-", "--", ""):
        return None
    try:
        return int(val)
    except ValueError:
        return None


class NSEBhavcopyProvider(MarketDataProvider):
    def __init__(self, licence_tag: str = "UNVERIFIED",
                 redistribution_allowed: bool = False,
                 default_format: str = NSEBhavcopyFormat.LEGACY_CSV):
        self._licence_tag = licence_tag
        self._redistribution_allowed = redistribution_allowed
        self._default_format = default_format

    def metadata(self) -> ProviderMetadata:
        return ProviderMetadata(
            provider_name="nse_bhavcopy",
            exchange=ExchangeCode.NSE,
            licence_tag=self._licence_tag,
            redistribution_allowed=self._redistribution_allowed,
            supports_corporate_actions=False,
            supports_listing_events=False,
            notes="Reads local bhavcopy files; does not auto-download.",
        )

    def fetch_daily_observations(self, trade_date: date) -> List[RawObservation]:
        raise NotImplementedError(
            "Use load_from_path() or load_from_bytes() instead."
        )

    def load_from_path(self, path: Path, trade_date: date,
                       fmt: Optional[str] = None,
                       source_label: str = "") -> List[RawObservation]:
        text = path.read_text(encoding="utf-8", errors="replace")
        return self.load_from_bytes(text, trade_date, fmt=fmt,
                                    source_label=source_label or str(path))

    def load_from_bytes(self, text: str, trade_date: date,
                        fmt: Optional[str] = None,
                        source_label: str = "<bytes>") -> List[RawObservation]:
        if fmt is None:
            fmt = self._detect_format(text)
        fmt = fmt or self._default_format
        now = datetime.utcnow()
        prov = DataProvenance(
            provider_name="nse_bhavcopy",
            source_file=source_label,
            licence_tag=self._licence_tag,
            ingested_at=now,
            available_at=datetime.combine(trade_date, datetime.min.time().replace(hour=18)),
        )
        if fmt == NSEBhavcopyFormat.LEGACY_CSV:
            return self._parse_legacy(text, trade_date, prov)
        elif fmt == NSEBhavcopyFormat.UDIFF:
            return self._parse_udiff(text, trade_date, prov)
        raise ValueError(f"Unknown format: {fmt}")

    @staticmethod
    def _parse_legacy(text: str, trade_date: date,
                      prov: DataProvenance) -> List[RawObservation]:
        obs: List[RawObservation] = []
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            series = row.get("SERIES", "").strip()
            if series not in ("EQ", "BE"):
                continue
            try:
                obs.append(RawObservation(
                    exchange=ExchangeCode.NSE,
                    symbol=row["SYMBOL"].strip(),
                    isin=_valid_isin(row.get("ISIN")),
                    trade_date=trade_date,
                    open=Decimal(row["OPEN"].strip()),
                    high=Decimal(row["HIGH"].strip()),
                    low=Decimal(row["LOW"].strip()),
                    close=Decimal(row["CLOSE"].strip()),
                    last=_opt_decimal(row.get("LAST")),
                    prev_close=_opt_decimal(row.get("PREVCLOSE")),
                    volume=int(row["TOTTRDQTY"].strip()),
                    turnover=Decimal(row["TOTTRDVAL"].strip()),
                    trades=_opt_int(row.get("TOTALTRADES")),
                    series=series,
                    provenance=prov,
                ))
            except (KeyError, InvalidOperation, ValueError) as e:
                logger.warning("Skipping NSE legacy row %s: %s",
                               row.get("SYMBOL", "?"), e)
        return obs

    @staticmethod
    def _detect_format(text: str) -> str:
        """Auto-detect legacy vs UDiFF from the CSV header line."""
        first_line = text.split("\n", 1)[0].upper()
        if "TCKRSYMB" in first_line or "OPNPRIC" in first_line or "FININSTRMNM" in first_line:
            return NSEBhavcopyFormat.UDIFF
        return NSEBhavcopyFormat.LEGACY_CSV

    @staticmethod
    def _parse_udiff(text: str, trade_date: date,
                     prov: DataProvenance) -> List[RawObservation]:
        obs: List[RawObservation] = []
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            seg = (row.get("SERIES", "") or row.get("SEGMENT", "")
                   or row.get("SctySrs", "") or row.get("Sgmt", "")).strip().upper()
            # UDiFF CM files are already equity-scoped; if no series column
            # exists, accept the row. Also accept FinInstrmTp=STK as equity.
            instr_type = (row.get("FinInstrmTp", "") or "").strip().upper()
            if seg and seg not in ("EQ", "BE", "CM"):
                continue
            if not seg and instr_type and instr_type not in ("STK", "EQ"):
                continue
            try:
                obs.append(RawObservation(
                    exchange=ExchangeCode.NSE,
                    symbol=(row.get("TckrSymb", "") or row.get("SYMBOL", "")
                            or row.get("SECURITY", "")).strip(),
                    isin=_valid_isin(row.get("ISIN")),
                    trade_date=trade_date,
                    open=Decimal((row.get("OpnPric") or row.get("OPEN_PRICE") or row.get("OPEN") or "0").strip()),
                    high=Decimal((row.get("HghPric") or row.get("HIGH_PRICE") or row.get("HIGH") or "0").strip()),
                    low=Decimal((row.get("LwPric") or row.get("LOW_PRICE") or row.get("LOW") or "0").strip()),
                    close=Decimal((row.get("ClsPric") or row.get("CLOSE_PRICE") or row.get("CLOSE") or "0").strip()),
                    last=_opt_decimal(row.get("LastPric") or row.get("LAST_PRICE") or row.get("LAST")),
                    prev_close=_opt_decimal(row.get("PrvsClsgPric") or row.get("PREV_CLOSE") or row.get("PREVCLOSE")),
                    volume=int((row.get("TtlTradgVol") or row.get("TOTAL_TRADED_QTY") or row.get("TOTTRDQTY") or "0").strip()),
                    turnover=Decimal((row.get("TtlTrfVal") or row.get("TOTAL_TRADED_VAL") or row.get("TOTTRDVAL") or "0").strip()),
                    trades=_opt_int(row.get("TtlNbOfTxsExctd") or row.get("TOTAL_TRADES") or row.get("NO_OF_TRADES")),
                    series=seg,
                    provenance=prov,
                ))
            except (KeyError, InvalidOperation, ValueError) as e:
                logger.warning("Skipping NSE UDiFF row: %s", e)
        return obs
