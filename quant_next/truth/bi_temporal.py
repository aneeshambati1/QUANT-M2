"""Bi-temporal data storage for point-in-time queries.

COMPATIBILITY NOTE (Stage 1): this legacy in-memory facade queries by economic
validity (valid_from/valid_to). Existing callers (security_master, ingestion) set
observed_at=registration-now and query historical validity, so enforcing
observed_at<=query_time here would break them. The CANONICAL knowledge-time /
public-availability enforcement (Golden Query Invariant, append-only revisions,
two query modes) lives in quant_next.truth.pit_store.PersistentPITStore.
Production/historical data must route through that store; this facade is retained
for legacy callers and isolated tests during migration.
"""

from datetime import datetime
from typing import List, Optional, Dict, Any, TypeVar, Generic
from uuid import UUID, uuid4
from dataclasses import dataclass, field
import json
import logging

from quant_next.core.types import PITTimestamp
from quant_next.core.exceptions import PointInTimeError, LookAheadError

logger = logging.getLogger(__name__)

T = TypeVar('T')

@dataclass
class BiTemporalRecord(Generic[T]):
    """A record with bi-temporal validity.

    Attributes:
        record_id: Unique identifier for this record version
        entity_id: Identifier for the entity this record describes
        record_type: Type of record (e.g., 'price', 'corporate_action')
        valid_from: When this record became valid
        valid_to: When this record was superseded (None if current)
        observed_at: When we ingested this record
        data: The actual data payload
        source: Data source identifier
        revision: Version number (incremented on supersession)
    """
    record_id: UUID
    entity_id: str
    record_type: str
    valid_from: datetime
    valid_to: Optional[datetime]
    observed_at: datetime
    data: T
    source: str
    revision: int = 1

    def is_current_at(self, query_time: datetime) -> bool:
        """Check if this record is the current version at query_time."""
        if self.valid_from > query_time:
            return False
        if self.valid_to is not None and self.valid_to <= query_time:
            return False
        return True

    def overlaps_range(self, start: datetime, end: datetime) -> bool:
        """Check if this record's validity overlaps a closed range [start, end].

        ``valid_to`` is EXCLUSIVE (the instant of supersession), consistent with
        :meth:`is_current_at`.  A record ending exactly at ``start`` therefore
        does not overlap a range beginning at ``start``.
        """
        if self.valid_from > end:
            return False
        if self.valid_to is not None and self.valid_to <= start:
            return False
        return True


class BiTemporalStore:
    """Bi-temporal data store enforcing point-in-time integrity.

    This store maintains complete history of all records with their
    validity intervals. Queries are always point-in-time safe.

    Key invariants:
    - Records are never deleted, only superseded
    - valid_to is set when a record is superseded
    - Multiple revisions can coexist with non-overlapping validity
    - All queries respect temporal boundaries
    """

    def __init__(self):
        # entity_id:record_type -> list of records sorted by valid_from
        self._records: Dict[str, List[BiTemporalRecord]] = {}
        self._ingestion_log: List[Dict[str, Any]] = []

    def add_record(self, record: BiTemporalRecord) -> None:
        """Add a new record, automatically superseding overlapping records.

        Args:
            record: The record to add

        Raises:
            PointInTimeError: If record has invalid temporal structure
        """
        if record.valid_from > record.observed_at:
            raise PointInTimeError(
                f"Record valid_from ({record.valid_from}) cannot be after "
                f"observed_at ({record.observed_at})"
            )

        entity_key = f"{record.entity_id}:{record.record_type}"

        if entity_key not in self._records:
            self._records[entity_key] = []

        # Find and supersede any records that overlap with this one
        for existing in self._records[entity_key]:
            if existing.is_current_at(record.valid_from):
                # This new record supersedes the existing one
                existing.valid_to = record.valid_from
                existing.revision += 1
                logger.debug(
                    f"Superseded record {existing.record_id} at {record.valid_from}"
                )

        # Add the new record
        self._records[entity_key].append(record)

        # Maintain sort order by valid_from
        self._records[entity_key].sort(key=lambda r: r.valid_from)

        # Log ingestion
        self._ingestion_log.append({
            'timestamp': datetime.utcnow(),
            'record_id': str(record.record_id),
            'entity_key': entity_key,
            'action': 'add'
        })

        logger.info(f"Added record {record.record_id} for {entity_key}")

    def query_at(self, entity_id: str, record_type: str,
                 query_time: datetime) -> Optional[BiTemporalRecord]:
        """Query the current record at a specific point in time.

        Args:
            entity_id: Entity identifier
            record_type: Type of record
            query_time: Point in time to query

        Returns:
            The record valid at query_time, or None if no record exists

        Note:
            This legacy facade selects by economic validity (valid_from <= query_time
            and valid_to is None or valid_to > query_time). For strict public-knowledge
            / system-availability PIT semantics use PersistentPITStore.query_at.
        """
        entity_key = f"{entity_id}:{record_type}"

        if entity_key not in self._records:
            return None

        # Search backwards from most recent to find valid record
        for record in reversed(self._records[entity_key]):
            if record.is_current_at(query_time):
                return record

        return None

    def query_range(self, entity_id: str, record_type: str,
                    start_time: datetime, end_time: datetime) -> List[BiTemporalRecord]:
        """Query all records overlapping a time range.

        Args:
            entity_id: Entity identifier
            record_type: Type of record
            start_time: Range start (inclusive)
            end_time: Range end (inclusive)

        Returns:
            List of records with validity overlapping [start_time, end_time]
        """
        entity_key = f"{entity_id}:{record_type}"

        if entity_key not in self._records:
            return []

        result = []
        for record in self._records[entity_key]:
            if record.overlaps_range(start_time, end_time):
                result.append(record)

        return result

    def get_history(self, entity_id: str, record_type: str) -> List[BiTemporalRecord]:
        """Get complete history of an entity's records.

        Args:
            entity_id: Entity identifier
            record_type: Type of record

        Returns:
            All records for this entity, sorted by valid_from
        """
        entity_key = f"{entity_id}:{record_type}"
        return self._records.get(entity_key, [])

    def get_all_entities(self, record_type: str) -> List[str]:
        """Get all entity IDs that have records of a given type.

        Args:
            record_type: Type of record

        Returns:
            List of entity IDs
        """
        entities = []
        suffix = f":{record_type}"
        for key in self._records.keys():
            if key.endswith(suffix):
                entity_id = key[:-len(suffix)]
                entities.append(entity_id)
        return entities

    def verify_no_lookahead(self, query_time: datetime) -> bool:
        """Verify that no records with future publication times exist.

        This is a diagnostic check to ensure data integrity.

        Args:
            query_time: Current query time

        Returns:
            True if no look-ahead violations found
        """
        violations = []

        for entity_key, records in self._records.items():
            for record in records:
                if hasattr(record.data, 'publication_time'):
                    pub_time = record.data.publication_time
                    if pub_time and pub_time > query_time:
                        violations.append({
                            'entity': entity_key,
                            'record_id': record.record_id,
                            'publication_time': pub_time,
                            'query_time': query_time
                        })

        if violations:
            logger.warning(f"Found {len(violations)} look-ahead violations")
            for v in violations[:5]:  # Log first 5
                logger.warning(f"  {v['entity']}: published {v['publication_time']} > query {v['query_time']}")
            return False

        return True
