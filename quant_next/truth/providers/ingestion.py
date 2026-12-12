"""Ingestion pipeline: dedup, provenance stamping, store integration."""

from datetime import datetime, timezone
from typing import List, Set, Tuple
from uuid import UUID, uuid5, NAMESPACE_URL
import logging

from quant_next.truth.providers.base import (
    RawObservation, CorporateActionEvent, DataProvenance,
)
from quant_next.truth.bi_temporal import BiTemporalStore, BiTemporalRecord
from quant_next.core.types import MarketDataPoint, PITTimestamp

logger = logging.getLogger(__name__)

def _naive_utc(dt):
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt



class IngestionPipeline:
    """Idempotent ingestion into BiTemporalStore with provenance."""

    RECORD_TYPE_DAILY = "market_data_daily"
    RECORD_TYPE_CA = "corporate_action"
    RECORD_TYPE_LISTING = "listing_event"

    def __init__(self, store: BiTemporalStore):
        self._store = store
        self._seen_hashes: Set[str] = set()

    @staticmethod
    def observation_record_id(obs: RawObservation) -> UUID:
        key = f"{obs.exchange.value}|{obs.symbol}|{obs.trade_date.isoformat()}"
        return uuid5(NAMESPACE_URL, key)

    @staticmethod
    def ca_record_id(ca: CorporateActionEvent) -> UUID:
        key = (f"{ca.exchange.value}|{ca.symbol}|{ca.action_type}|"
               f"{ca.ex_date.isoformat()}|{ca.ratio_numerator}:{ca.ratio_denominator}")
        return uuid5(NAMESPACE_URL, key)

    def ingest_observations(self, observations: List[RawObservation],
                            source: str) -> Tuple[int, int]:
        """Returns (ingested, skipped_duplicate)."""
        ingested = 0
        skipped = 0
        for obs in observations:
            rid = self.observation_record_id(obs)
            h = str(rid)
            if h in self._seen_hashes:
                skipped += 1
                continue
            
            # Construct PIT timestamp from observation metadata
            event_time = datetime.combine(obs.trade_date, datetime.min.time().replace(hour=15, minute=30))
            pub_time = _naive_utc(obs.provenance.available_at) if obs.provenance else None
            ing_time = _naive_utc(obs.provenance.ingested_at) if obs.provenance else datetime.utcnow()
            
            ts = PITTimestamp(
                event_time=event_time,
                publication_time=pub_time,
                ingestion_time=ing_time,
            )
            
            # FIX: Pass 'source' explicitly to MarketDataPoint
            mdp = MarketDataPoint(
                security_id=rid,  # placeholder; resolved by SecurityMaster downstream
                timestamp=ts,
                open=float(obs.open),
                high=float(obs.high),
                low=float(obs.low),
                close=float(obs.close),
                volume=obs.volume,
                turnover=float(obs.turnover),
                source=source,  # <-- REQUIRED ARGUMENT ADDED HERE
            )
            
            rec = BiTemporalRecord(
                record_id=rid,
                entity_id=f"{obs.exchange.value}:{obs.symbol}",
                record_type=self.RECORD_TYPE_DAILY,
                valid_from=ts.event_time,
                valid_to=None,
                observed_at=_naive_utc(ts.ingestion_time) or datetime.utcnow(),
                data=mdp,
                source=source,
                revision=1,
            )
            self._store.add_record(rec)
            self._seen_hashes.add(h)
            ingested += 1
            
        logger.info("Ingested %d observations (%d dupes skipped) from %s",
                     ingested, skipped, source)
        return ingested, skipped

    def ingest_corporate_actions(self, cas: List[CorporateActionEvent],
                                  source: str) -> Tuple[int, int]:
        ingested = 0
        skipped = 0
        for ca in cas:
            rid = self.ca_record_id(ca)
            h = str(rid)
            if h in self._seen_hashes:
                skipped += 1
                continue
                
            rec = BiTemporalRecord(
                record_id=rid,
                entity_id=f"{ca.exchange.value}:{ca.symbol}",
                record_type=self.RECORD_TYPE_CA,
                valid_from=datetime.combine(ca.ex_date, datetime.min.time()),
                valid_to=None,
                observed_at=_naive_utc(ca.provenance.ingested_at) if ca.provenance else datetime.utcnow(),
                data=ca,
                source=source,
                revision=1,
            )
            self._store.add_record(rec)
            self._seen_hashes.add(h)
            ingested += 1
        return ingested, skipped
