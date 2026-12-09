"""BSE bhavcopy adapter.

Does NOT auto-download. Operator supplies files via load_from_path/load_from_bytes.
Licence: BSE Information Products Pricing Sheet applies.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import List, Optional
from pathlib import Path
import csv
import io
import logging

from quant_next.truth.providers.base import (
    MarketDataProvider, RawObservation, ProviderMetadata,
    DataProvenance, ExchangeCode,
)
from quant_next.truth.providers.nse_bhav import _opt_decimal, _opt_int

logger = logging.getLogger(__name__)


class BSEBhavcopyProvider(MarketDataProvider):
    def __init__(self, licence_tag: str = "UNVERIFIED",
                 redistribution_allowed: bool = False):
        self._licence_tag = licence_tag
        self._redistribution_allowed = redistribution_allowed

    def metadata(self) -> ProviderMetadata:
        return ProviderMetadata(
            provider_name="bse_bhavcopy",
            exchange=ExchangeCode.BSE,
            licence_tag=self._licence_tag,
            redistribution_allowed=self._redistribution_allowed,
            supports_corporate_actions=False,
            supports_listing_events=False,
            notes="Reads local BSE bhavcopy files; does not auto-download.",
        )

    def fetch_daily_observations(self, trade_date: date) -> List[RawObservation]:
        raise NotImplementedError("Use load_from_path() or load_from_bytes().")

    def load_from_path(self, path: Path, trade_date: date,
                       source_label: str = "") -> List[RawObservation]:
        text = path.read_text(encoding="utf-8", errors="replace")
        return self.load_from_bytes(text, trade_date,
                                    source_label=source_label or str(path))

    def load_from_bytes(self, text: str, trade_date: date,
                        source_label: str = "<bytes>") -> List[RawObservation]:
        now = datetime.utcnow()
        prov = DataProvenance(
            provider_name="bse_bhavcopy",
            source_file=source_label,
            licence_tag=self._licence_tag,
            ingested_at=now,
            available_at=datetime.combine(trade_date, datetime.min.time().replace(hour=18)),
        )
        obs: List[RawObservation] = []
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            group = row.get("SC_GROUP", "").strip()
            if group not in ("A", "B", "T", "TS", "XT", "Z", "ZP"):
                continue
            try:
                obs.append(RawObservation(
                    exchange=ExchangeCode.BSE,
                    symbol=row.get("SC_NAME", "").strip(),
                    isin=row.get("ISIN_CODE", "").strip() or None,
                    trade_date=trade_date,
                    open=Decimal(row.get("OPEN", "0").strip()),
                    high=Decimal(row.get("HIGH", "0").strip()),
                    low=Decimal(row.get("LOW", "0").strip()),
                    close=Decimal(row.get("CLOSE", "0").strip()),
                    last=_opt_decimal(row.get("LAST")),
                    prev_close=_opt_decimal(row.get("PREVCLOSE")),
                    volume=int(row.get("TRD_QTY", row.get("NO_SH_SHD", "0")).strip()),
                    turnover=Decimal(row.get("NET_TRDVAL", "0").strip()),
                    trades=_opt_int(row.get("NO_TRADES")),
                    series=group,
                    provenance=prov,
                ))
            except (KeyError, InvalidOperation, ValueError) as e:
                logger.warning("Skipping BSE row: %s", e)
        return obs
