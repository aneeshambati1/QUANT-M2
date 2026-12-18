"""NSE bhavcopy adapter (legacy CSV + UDiFF formats).

Does NOT auto-download. Operator supplies files via load_from_path/load_from_bytes.
Licence: NSE Market Data Sharing & Usage Policy applies.

Batch 1A correctness contract (defect D17):
- ALL series retained as raw observations; eligibility applied DOWNSTREAM.
- Missing/invalid REQUIRED numerics -> structured ParseErrorRecord, row excluded;
  NEVER coerced to 0. Optional fields -> None.
- ISIN validated structurally + ISO 6166 checksum. FinInstrmId is never an ISIN.
  Missing/invalid ISIN -> identity UNRESOLVED (isin=None), raw row retained.
- available_at tz-aware (IST UTC+05:30). EOD publication time is a CONSERVATIVE,
  DOCUMENTED APPROXIMATION (default 19:00 IST), configurable, flagged by engine.
- Internal trade date (TIMESTAMP / TradDt) labels observations when present; engine
  quarantines files whose internal date differs from the requested date.
"""
from datetime import date, datetime, time, timezone, timedelta
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Tuple
from pathlib import Path
import csv, io, logging
from quant_next.truth.providers.base import (
    MarketDataProvider, RawObservation, ProviderMetadata,
    DataProvenance, ExchangeCode, ParseErrorRecord, ParseResult,
)
from quant_next.truth.identity_resolver import normalize_isin
from quant_next.truth.providers.validation import validate_cash_equity_ohlcv
logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30), name="IST")
_NULL_MARKERS = {"", "-", "--", "N/A", "NA", "NULL", "NONE"}

class NSEBhavcopyFormat:
    LEGACY_CSV = "legacy_csv"
    UDIFF = "udiff"

def _clean(val):
    if val is None: return None
    v = val.strip().replace(",", "")
    if v.upper() in _NULL_MARKERS: return None
    return v

def _req_decimal(val, field):
    v = _clean(val)
    if v is None: raise ValueError(f"missing required field {field}")
    try: return Decimal(v)
    except InvalidOperation: raise ValueError(f"invalid numeric {field}={val!r}")

def _req_int(val, field):
    v = _clean(val)
    if v is None: raise ValueError(f"missing required field {field}")
    try:
        parsed = Decimal(v)
        if not parsed.is_finite() or parsed != parsed.to_integral_value():
            raise ValueError
        return int(parsed)
    except (InvalidOperation, ValueError):
        raise ValueError(f"invalid integer {field}={val!r}")

def _opt_decimal(val):
    v = _clean(val)
    if v is None: return None
    try: return Decimal(v)
    except InvalidOperation: return None

def _opt_int(val):
    v = _clean(val)
    if v is None: return None
    try:
        parsed = Decimal(v)
        if not parsed.is_finite() or parsed != parsed.to_integral_value():
            return None
        return int(parsed)
    except (InvalidOperation, ValueError):
        return None

def _valid_isin(value):
    """Backward-compatible structural+checksum validation (delegates to canonical)."""
    return normalize_isin(value)

def _isin_status(raw):
    if raw is None or not raw.strip(): return None, "missing"
    norm = normalize_isin(raw)
    if norm is None: return None, "invalid"
    return norm, "ok"

def _parse_internal_date(val):
    v = _clean(val)
    if v is None: return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try: return datetime.strptime(v, fmt).date()
        except ValueError: continue
    return None

class NSEBhavcopyProvider(MarketDataProvider):
    def __init__(self, licence_tag="UNVERIFIED", redistribution_allowed=False,
                 default_format=NSEBhavcopyFormat.LEGACY_CSV, eod_publication_time_ist=time(19, 0)):
        self._licence_tag = licence_tag
        self._redistribution_allowed = redistribution_allowed
        self._default_format = default_format
        self._eod_time = eod_publication_time_ist
    def metadata(self):
        return ProviderMetadata(provider_name="nse_bhavcopy", exchange=ExchangeCode.NSE,
            licence_tag=self._licence_tag, redistribution_allowed=self._redistribution_allowed,
            supports_corporate_actions=False, supports_listing_events=False,
            notes="Reads local bhavcopy files; does not auto-download. EOD availability is a conservative approximation.")
    def fetch_daily_observations(self, trade_date):
        raise NotImplementedError("Use load_from_path() or load_from_bytes() instead.")
    def load_from_path(self, path, trade_date, fmt=None, source_label=""):
        text = path.read_text(encoding="utf-8", errors="replace")
        return self.load_from_bytes(text, trade_date, fmt=fmt, source_label=source_label or str(path))
    def load_from_bytes(self, text, trade_date, fmt=None, source_label="<bytes>"):
        result = self.parse_with_errors(text, trade_date, fmt=fmt, source_label=source_label)
        for err in result.parse_errors:
            logger.warning("NSE parse %s row %s: %s", err.category, err.row_number, err.detail)
        return result.observations
    def parse_with_errors(self, text, trade_date, fmt=None, source_label="<bytes>"):
        if fmt is None: fmt = self._detect_format(text)
        fmt = fmt or self._default_format
        now = datetime.now(timezone.utc)
        available_at = datetime.combine(trade_date, self._eod_time, tzinfo=IST)
        prov = DataProvenance(provider_name="nse_bhavcopy", source_file=source_label,
                              licence_tag=self._licence_tag, ingested_at=now, available_at=available_at)
        if fmt == NSEBhavcopyFormat.LEGACY_CSV:
            obs, errs, internal = self._parse_legacy(text, trade_date, prov)
        elif fmt == NSEBhavcopyFormat.UDIFF:
            obs, errs, internal = self._parse_udiff(text, trade_date, prov)
        else:
            raise ValueError(f"Unknown format: {fmt}")
        return ParseResult(observations=obs, parse_errors=errs, internal_date=internal, format_used=fmt)
    @staticmethod
    def _detect_format(text):
        first_line = text.split("\n", 1)[0].upper()
        if "TCKRSYMB" in first_line or "OPNPRIC" in first_line or "FININSTRMNM" in first_line:
            return NSEBhavcopyFormat.UDIFF
        return NSEBhavcopyFormat.LEGACY_CSV
    @staticmethod
    def _parse_legacy(text, trade_date, prov):
        obs, errs, internal = [], [], None
        reader = csv.DictReader(io.StringIO(text))
        for idx, row in enumerate(reader, start=2):
            raw_line = ",".join(str(v) for v in row.values() if v is not None)
            symbol = (row.get("SYMBOL") or "").strip()
            series = (row.get("SERIES") or "").strip()
            if not symbol:
                errs.append(ParseErrorRecord(idx, "missing_field", "missing SYMBOL", raw_line)); continue
            row_date = _parse_internal_date(row.get("TIMESTAMP"))
            if row_date is not None and internal is None: internal = row_date
            isin, istatus = _isin_status(row.get("ISIN"))
            if istatus == "invalid":
                errs.append(ParseErrorRecord(idx, "invalid_isin", f"invalid ISIN {row.get('ISIN')!r}", raw_line, severity="warning"))
            try:
                o=_req_decimal(row.get("OPEN"),"OPEN"); h=_req_decimal(row.get("HIGH"),"HIGH")
                l=_req_decimal(row.get("LOW"),"LOW"); c=_req_decimal(row.get("CLOSE"),"CLOSE")
                vol=_req_int(row.get("TOTTRDQTY"),"TOTTRDQTY"); to=_req_decimal(row.get("TOTTRDVAL"),"TOTTRDVAL")
            except ValueError as e:
                errs.append(ParseErrorRecord(idx, "invalid_numeric", str(e), raw_line)); continue
            last = _opt_decimal(row.get("LAST"))
            prev_close = _opt_decimal(row.get("PREVCLOSE"))
            trades = _opt_int(row.get("TOTALTRADES"))
            delivery_qty = _opt_int(row.get("DELIV_QTY"))
            delivery_pct = _opt_decimal(row.get("DELIV_PER"))
            try:
                validate_cash_equity_ohlcv(
                    open_price=o, high_price=h, low_price=l, close_price=c,
                    volume=vol, turnover=to, last_price=last,
                    previous_close=prev_close, trades=trades,
                    delivery_qty=delivery_qty, delivery_pct=delivery_pct,
                )
            except ValueError as exc:
                errs.append(ParseErrorRecord(idx, "invalid_market_data", str(exc), raw_line))
                continue
            obs.append(RawObservation(exchange=ExchangeCode.NSE, symbol=symbol, isin=isin,
                trade_date=row_date or trade_date, open=o, high=h, low=l, close=c,
                last=last, prev_close=prev_close, volume=vol, turnover=to, trades=trades,
                series=series or "EQ", provenance=prov,
                delivery_qty=delivery_qty, delivery_pct=delivery_pct))
        return obs, errs, internal
    @staticmethod
    def _parse_udiff(text, trade_date, prov):
        obs, errs = [], []
        reader = csv.DictReader(io.StringIO(text))
        header_names = {
            str(name).strip().upper()
            for name in (reader.fieldnames or [])
            if name is not None
        }
        official_udiff = bool(
            header_names.intersection({
                "TCKRSYMB", "OPNPRIC", "HGHPRIC", "LWPRIC",
                "CLSPRIC", "TTLTRADGVOL", "TTLTRFVAL",
            })
        )
        # The exchange UDiFF schema has a per-row TradDt. Do not silently
        # substitute the requested filename/session date if that source field
        # is absent or malformed. The small legacy alias fixture schema used
        # by older callers has no TradDt and remains supported separately.
        if official_udiff and "TRADDT" not in header_names:
            errs.append(ParseErrorRecord(
                row_number=1,
                category="invalid_internal_date",
                detail="NSE UDiFF file is missing the required TradDt column",
                raw_row=None,
            ))
            return [], errs, None

        observed_dates = set()
        for idx, row in enumerate(reader, start=2):
            raw_line = ",".join(str(v) for v in row.values() if v is not None)
            normalized = {
                str(key).strip().upper(): (value or "").strip()
                for key, value in row.items()
                if key is not None
            }
            symbol = (
                normalized.get("TCKRSYMB")
                or normalized.get("SYMBOL")
                or normalized.get("SECURITY")
                or ""
            )
            seg = (
                normalized.get("SCTYSRS")
                or normalized.get("SERIES")
                or normalized.get("SEGMENT")
                or normalized.get("SGMT")
                or ""
            ).upper()
            if not symbol:
                errs.append(ParseErrorRecord(idx, "missing_field", "missing symbol", raw_line))
                continue

            raw_date = normalized.get("TRADDT")
            row_date = _parse_internal_date(raw_date)
            if official_udiff and row_date is None:
                errs.append(ParseErrorRecord(
                    row_number=idx,
                    category="invalid_internal_date",
                    detail=f"NSE UDiFF row has a missing or invalid TradDt: {raw_date!r}",
                    raw_row=raw_line,
                ))
                continue
            if row_date is not None:
                observed_dates.add(row_date)

            isin, istatus = _isin_status(normalized.get("ISIN"))
            if istatus == "invalid":
                errs.append(ParseErrorRecord(idx, "invalid_isin", f"invalid ISIN {normalized.get('ISIN')!r}", raw_line, severity="warning"))
            try:
                o=_req_decimal(normalized.get("OPNPRIC") or normalized.get("OPEN_PRICE") or normalized.get("OPEN"),"OpnPric")
                h=_req_decimal(normalized.get("HGHPRIC") or normalized.get("HIGH_PRICE") or normalized.get("HIGH"),"HghPric")
                l=_req_decimal(normalized.get("LWPRIC") or normalized.get("LOW_PRICE") or normalized.get("LOW"),"LwPric")
                c=_req_decimal(normalized.get("CLSPRIC") or normalized.get("CLOSE_PRICE") or normalized.get("CLOSE"),"ClsPric")
                vol=_req_int(normalized.get("TTLTRADGVOL") or normalized.get("TOTAL_TRADED_QTY") or normalized.get("TOTTRDQTY"),"TtlTradgVol")
                to=_req_decimal(normalized.get("TTLTRFVAL") or normalized.get("TOTAL_TRADED_VAL") or normalized.get("TOTTRDVAL"),"TtlTrfVal")
            except ValueError as e:
                errs.append(ParseErrorRecord(idx, "invalid_numeric", str(e), raw_line)); continue
            last = _opt_decimal(normalized.get("LASTPRIC") or normalized.get("LAST_PRICE") or normalized.get("LAST"))
            prev_close = _opt_decimal(normalized.get("PRVSCLSGPRIC") or normalized.get("PREV_CLOSE") or normalized.get("PREVCLOSE"))
            trades = _opt_int(normalized.get("TTLNBOFTXSEXCTD") or normalized.get("TOTAL_TRADES") or normalized.get("NO_OF_TRADES"))
            delivery_qty = _opt_int(normalized.get("DLVRYQTY") or normalized.get("DELIV_QTY"))
            delivery_pct = _opt_decimal(normalized.get("DLVRYPRCNT") or normalized.get("DLVRYPRCT") or normalized.get("DELIV_PER"))
            try:
                validate_cash_equity_ohlcv(
                    open_price=o, high_price=h, low_price=l, close_price=c,
                    volume=vol, turnover=to, last_price=last,
                    previous_close=prev_close, trades=trades,
                    delivery_qty=delivery_qty, delivery_pct=delivery_pct,
                )
            except ValueError as exc:
                errs.append(ParseErrorRecord(idx, "invalid_market_data", str(exc), raw_line))
                continue
            obs.append(RawObservation(exchange=ExchangeCode.NSE, symbol=symbol, isin=isin,
                trade_date=row_date or trade_date, open=o, high=h, low=l, close=c,
                last=last, prev_close=prev_close, volume=vol, turnover=to,
                trades=trades, series=seg or "EQ", provenance=prov,
                delivery_qty=delivery_qty, delivery_pct=delivery_pct))

        internal = next(iter(observed_dates)) if len(observed_dates) == 1 else None
        if len(observed_dates) > 1:
            errs.append(ParseErrorRecord(
                row_number=0,
                category="mixed_internal_dates",
                detail=f"NSE UDiFF file contains multiple internal trade dates: {sorted(observed_dates)}",
                raw_row=None,
            ))
        return obs, errs, internal
