"""PIT surveillance and restriction data model (Stage 1E).

Stores ASM, GSM, ESM, T2T, F&O ban, price band and suspension records
with proper temporal semantics. Surveillance inclusion is a market/execution
restriction, NOT proof of corporate wrongdoing.

Historical backfill may be incomplete; forward-only archival starts immediately.
Unknown historical status is NEVER silently converted to "NONE".
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional, List, Dict
from dataclasses import dataclass
from enum import Enum
import logging

logger = logging.getLogger(__name__)


class SurveillanceCategory(str, Enum):
    ASM = "ASM"
    ASM_LONG_TERM = "ASM_LONG_TERM"
    GSM = "GSM"
    ESM_STAGE_I = "ESM_STAGE_I"
    ESM_STAGE_II = "ESM_STAGE_II"
    TRADE_FOR_TRADE = "T2T"
    FO_BAN = "FO_BAN"
    PRICE_BAND = "PRICE_BAND"
    SUSPENSION = "SUSPENSION"
    SERIES_CHANGE = "SERIES_CHANGE"
    PERIODIC_CALL_AUCTION = "PERIODIC_CALL_AUCTION"


@dataclass(frozen=True)
class SurveillanceRecord:
    surveillance_id: str
    instrument_id: str
    exchange: str
    category: SurveillanceCategory
    stage: Optional[str]
    restrictions: Optional[str]
    announced_at: Optional[datetime]
    public_available_at: Optional[datetime]
    effective_date: date
    end_date: Optional[date]
    series: Optional[str]
    price_band: Optional[str]
    source_circular: Optional[str]
    source_file_hash: Optional[str]
    system_ingested_at: datetime
    revision_id: str
    availability_uncertain: bool = False

    def is_active_on(self, query_date: date) -> bool:
        if self.effective_date > query_date:
            return False
        if self.end_date is not None and self.end_date <= query_date:
            return False
        return True

    def was_known_by(self, cutoff: datetime) -> bool:
        if self.public_available_at is None:
            return False
        return self.public_available_at <= cutoff


class SurveillanceStore:
    """In-memory PIT surveillance store. Production path uses PersistentPITStore."""

    def __init__(self):
        self._records: Dict[str, List[SurveillanceRecord]] = {}

    def add(self, record: SurveillanceRecord) -> None:
        key = record.instrument_id
        existing = self._records.get(key, [])
        if any(r.revision_id == record.revision_id for r in existing):
            return
        self._records[key] = existing + [record]

    def query_active(self, instrument_id: str, query_date: date,
                     knowledge_cutoff: Optional[datetime] = None) -> List[SurveillanceRecord]:
        records = self._records.get(instrument_id, [])
        result = []
        for r in records:
            if not r.is_active_on(query_date):
                continue
            if knowledge_cutoff is not None and not r.was_known_by(knowledge_cutoff):
                continue
            result.append(r)
        return result

    def has_restriction(self, instrument_id: str, query_date: date,
                        category: Optional[SurveillanceCategory] = None,
                        knowledge_cutoff: Optional[datetime] = None) -> bool:
        active = self.query_active(instrument_id, query_date, knowledge_cutoff)
        if category is not None:
            return any(r.category == category for r in active)
        return len(active) > 0

    def get_all_categories(self, instrument_id: str, query_date: date,
                           knowledge_cutoff: Optional[datetime] = None) -> List[SurveillanceCategory]:
        return list({r.category for r in self.query_active(instrument_id, query_date, knowledge_cutoff)})
