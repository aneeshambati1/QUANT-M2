"""BSE bhavcopy adapter aligned with the canonical NSE parse contract.

This adapter parses local BSE legacy and UDiFF cash-market files. Optional
network acquisition is handled separately by the permission-gated
BSEUDiffArchiveDownloader. The parser retains exchange series, never fabricates
zeros for missing required data, emits structured row-level errors, validates
ISIN checksums, and records a timezone-aware conservative availability estimate.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import List, Optional
import csv
import io
import logging

from quant_next.truth.identity_resolver import normalize_isin
from quant_next.truth.providers.validation import validate_cash_equity_ohlcv
from quant_next.truth.providers.base import (
    MarketDataProvider,
    RawObservation,
    ProviderMetadata,
    DataProvenance,
    ExchangeCode,
    ParseErrorRecord,
    ParseResult,
)

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def _normalise_row(row: dict) -> dict[str, str]:
    return {
        str(key).strip().upper(): (value or "").strip()
        for key, value in row.items()
        if key is not None
    }


def _first(row: dict[str, str], *names: str) -> Optional[str]:
    for name in names:
        value = row.get(name.upper())
        if value is not None and value.strip() not in {"", "-", "--", "NA", "N/A", "NULL"}:
            return value.strip()
    return None


def _required_decimal(row: dict[str, str], names: tuple[str, ...], label: str) -> Decimal:
    raw = _first(row, *names)
    if raw is None:
        raise ValueError(f"missing required field {label}")
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError(f"invalid numeric {label}={raw!r}") from exc


def _optional_decimal(row: dict[str, str], *names: str) -> Optional[Decimal]:
    raw = _first(row, *names)
    if raw is None:
        return None
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None


def _required_int(row: dict[str, str], names: tuple[str, ...], label: str) -> int:
    value = _required_decimal(row, names, label)
    if value < 0 or value != value.to_integral_value():
        raise ValueError(f"invalid integer {label}={value!r}")
    return int(value)


def _optional_int(row: dict[str, str], *names: str) -> Optional[int]:
    value = _optional_decimal(row, *names)
    if value is None or value < 0 or value != value.to_integral_value():
        return None
    return int(value)


def _parse_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            pass
    return None


class BSEBhavcopyProvider(MarketDataProvider):
    """Local-file BSE provider; no automatic download capability."""

    def __init__(
        self,
        licence_tag: str = "UNVERIFIED",
        redistribution_allowed: bool = False,
        eod_publication_time_ist: time = time(18, 0),
    ):
        self._licence_tag = licence_tag
        self._redistribution_allowed = redistribution_allowed
        self._eod_time = eod_publication_time_ist

    def metadata(self) -> ProviderMetadata:
        return ProviderMetadata(
            provider_name="bse_bhavcopy",
            exchange=ExchangeCode.BSE,
            licence_tag=self._licence_tag,
            redistribution_allowed=self._redistribution_allowed,
            supports_corporate_actions=False,
            supports_listing_events=False,
            notes=(
                "Reads operator-supplied local BSE files only. Availability "
                "uses a conservative configurable IST approximation."
            ),
        )

    def fetch_daily_observations(self, trade_date: date) -> List[RawObservation]:
        raise NotImplementedError("Use load_from_path() or load_from_bytes().")

    def load_from_path(
        self,
        path: Path,
        trade_date: date,
        source_label: str = "",
    ) -> List[RawObservation]:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        result = self.parse_with_errors(
            text, trade_date, source_label=source_label or str(path)
        )
        for error in result.parse_errors:
            logger.warning(
                "BSE parse %s row %s: %s",
                error.category, error.row_number, error.detail,
            )
        return result.observations

    def load_from_bytes(
        self,
        text: str,
        trade_date: date,
        source_label: str = "<bytes>",
    ) -> List[RawObservation]:
        result = self.parse_with_errors(text, trade_date, source_label=source_label)
        for error in result.parse_errors:
            logger.warning(
                "BSE parse %s row %s: %s",
                error.category, error.row_number, error.detail,
            )
        return result.observations

    def parse_with_errors(
        self,
        text: str,
        trade_date: date,
        source_label: str = "<bytes>",
    ) -> ParseResult:
        ingested_at = datetime.now(timezone.utc)
        available_at = datetime.combine(trade_date, self._eod_time, tzinfo=IST)
        provenance = DataProvenance(
            provider_name="bse_bhavcopy",
            source_file=source_label,
            licence_tag=self._licence_tag,
            ingested_at=ingested_at,
            available_at=available_at,
        )
        observations: List[RawObservation] = []
        errors: List[ParseErrorRecord] = []
        internal_dates: list[date] = []

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            return ParseResult(
                observations=[],
                parse_errors=[ParseErrorRecord(
                    row_number=1,
                    category="missing_header",
                    detail="BSE CSV has no header row",
                    raw_row=None,
                )],
                internal_date=None,
                format_used="bse_bhavcopy_csv",
            )

        header_names = {str(name).strip().upper() for name in reader.fieldnames}
        # BSE transitioned its current cash-market bhavcopy to UDiFF in July
        # 2024. Keep the legacy parser path, but recognize the current header
        # explicitly rather than treating UDiFF field names as missing data.
        is_udiff = {
            "TRADDT", "TCKRSYMB", "SCTYSRS", "ISIN",
            "OPNPRIC", "HGHPRIC", "LWPRIC", "CLSPRIC",
            "TTLTRADGVOL", "TTLTRFVAL",
        }.issubset(header_names)
        format_used = "bse_udiff" if is_udiff else "bse_bhavcopy_csv"

        for row_number, raw_row in enumerate(reader, start=2):
            row = _normalise_row(raw_row)
            raw_repr = repr(raw_row)
            if is_udiff:
                symbol = _first(row, "TCKRSYMB")
                series = _first(row, "SCTYSRS")
            else:
                symbol = _first(row, "SC_NAME", "SYMBOL", "SCRIP_NAME", "SECURITY_NAME")
                series = _first(row, "SC_GROUP", "SERIES", "GROUP")
            if symbol is None or series is None:
                errors.append(ParseErrorRecord(
                    row_number=row_number,
                    category="missing_identity_fields",
                    detail="missing BSE scrip name or group/series",
                    raw_row=raw_repr,
                ))
                continue

            # FinInstrmId is an exchange instrument identifier, not an
            # ISIN. Only the explicit ISIN field may establish economic identity.
            raw_isin = _first(row, "ISIN", "ISIN_CODE", "ISIN_NO")
            isin = normalize_isin(raw_isin) if raw_isin else None
            internal_value = (
                _first(row, "TRADDT")
                if is_udiff
                else _first(
                    row, "TIMESTAMP", "TRADE_DATE", "TRADEDATE", "DATE", "DATE1"
                )
            )
            parsed_internal_date = _parse_date(internal_value)
            if is_udiff and parsed_internal_date is None:
                errors.append(ParseErrorRecord(
                    row_number=row_number,
                    category="invalid_internal_date",
                    detail="BSE UDiFF row has a missing or invalid TradDt",
                    raw_row=raw_repr,
                ))
                continue
            if parsed_internal_date is not None:
                internal_dates.append(parsed_internal_date)

            try:
                open_names = ("OPNPRIC",) if is_udiff else ("OPEN", "OPEN_PRICE")
                high_names = ("HGHPRIC",) if is_udiff else ("HIGH", "HIGH_PRICE")
                low_names = ("LWPRIC",) if is_udiff else ("LOW", "LOW_PRICE")
                close_names = ("CLSPRIC",) if is_udiff else ("CLOSE", "CLOSE_PRICE")
                volume_names = (
                    ("TTLTRADGVOL",)
                    if is_udiff else
                    ("TRD_QTY", "NO_OF_SHRS", "NO_SH_SHD", "NO_OF_SHARES", "TOTTRDQTY", "TOTALTRDQTY")
                )
                turnover_names = (
                    ("TTLTRFVAL",)
                    if is_udiff else
                    ("NET_TRDVAL", "NET_TURNOV", "NET_TURNOVER", "TOTTRDVAL", "TOTALTRDVAL", "TURNOVER")
                )
                open_price = _required_decimal(row, open_names, "OPEN")
                high_price = _required_decimal(row, high_names, "HIGH")
                low_price = _required_decimal(row, low_names, "LOW")
                close_price = _required_decimal(row, close_names, "CLOSE")
                volume = _required_int(row, volume_names, "VOLUME")
                turnover = _required_decimal(row, turnover_names, "TURNOVER")
                last_price = _optional_decimal(row, "LASTPRIC", "LAST", "LAST_PRICE")
                previous_close = _optional_decimal(
                    row, "PRVSCLSGPRIC", "PREVCLOSE", "PREV_CLOSE"
                )
                trades = _optional_int(
                    row, "TTLNBOFTXSEXCTD", "NO_TRADES", "TOTAL_TRADES"
                )
                delivery_qty = _optional_int(row, "DELIV_QTY", "DELIVERY_QTY")
                delivery_pct = _optional_decimal(
                    row, "DELIV_PER", "DELIV_PCT", "DELIVERY_PCT"
                )
                validate_cash_equity_ohlcv(
                    open_price=open_price, high_price=high_price,
                    low_price=low_price, close_price=close_price,
                    volume=volume, turnover=turnover, last_price=last_price,
                    previous_close=previous_close, trades=trades,
                    delivery_qty=delivery_qty, delivery_pct=delivery_pct,
                )
                observations.append(RawObservation(
                    exchange=ExchangeCode.BSE,
                    symbol=symbol,
                    isin=isin,
                    trade_date=parsed_internal_date or trade_date,
                    open=open_price,
                    high=high_price,
                    low=low_price,
                    close=close_price,
                    last=last_price,
                    prev_close=previous_close,
                    volume=volume,
                    turnover=turnover,
                    trades=trades,
                    series=series.upper(),
                    provenance=provenance,
                    delivery_qty=delivery_qty,
                    delivery_pct=delivery_pct,
                ))
            except (ValueError, InvalidOperation) as exc:
                errors.append(ParseErrorRecord(
                    row_number=row_number,
                    category="invalid_or_missing_required_value",
                    detail=str(exc),
                    raw_row=raw_repr,
                ))

        unique_dates = set(internal_dates)
        internal_date = next(iter(unique_dates)) if len(unique_dates) == 1 else None
        if len(unique_dates) > 1:
            errors.append(ParseErrorRecord(
                row_number=0,
                category="mixed_internal_dates",
                detail=f"BSE file contains multiple internal dates: {sorted(unique_dates)}",
                raw_row=None,
            ))
        return ParseResult(
            observations=observations,
            parse_errors=errors,
            internal_date=internal_date,
            format_used=format_used,
        )
