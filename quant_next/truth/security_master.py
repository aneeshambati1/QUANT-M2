"""Security master with point-in-time identity tracking.

Identity model
--------------
The authoritative entity key in the bi-temporal store is the **stable internal
security identifier** (``Security.id``).  ISIN and exchange symbol are *mappings*
onto that internal identifier, not primary keys, because both can change over a
security's life (symbol changes, ISIN re-assignment on corporate actions).

Read paths therefore resolve an ISIN or symbol to candidate internal identifiers
and then query the store by internal identifier, verifying that the resolved
record actually carries the requested ISIN/symbol **as of the query date**.
"""

from datetime import date, datetime
from typing import List, Optional, Dict
from uuid import UUID, uuid4
import logging

from quant_next.core.types import Security
from quant_next.core.enums import SecurityType, Exchange
from quant_next.core.exceptions import SecurityNotFoundError
from quant_next.truth.bi_temporal import BiTemporalStore, BiTemporalRecord

logger = logging.getLogger(__name__)


class SecurityMaster:
    """Point-in-time security master with full identity history.

    Maintains complete history of:
    - Security listings and delistings
    - Symbol changes
    - ISIN assignments
    - Corporate actions affecting identity

    All queries are point-in-time safe.
    """

    RECORD_TYPE = "security"

    def __init__(self, store: Optional[BiTemporalStore] = None):
        self.store = store or BiTemporalStore()
        # Mappings onto stable internal identifiers (never used as store keys).
        self._symbol_index: Dict[str, List[str]] = {}
        self._isin_index: Dict[str, List[str]] = {}

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _index_add(index: Dict[str, List[str]], key: str, internal_id: str) -> None:
        bucket = index.setdefault(key, [])
        if internal_id not in bucket:
            bucket.append(internal_id)

    def _resolve(self, index: Dict[str, List[str]], key: str,
                 query_dt: datetime) -> Optional[BiTemporalRecord]:
        """Resolve a mapping key to the record valid at ``query_dt``."""
        for internal_id in index.get(key, []):
            record = self.store.query_at(internal_id, self.RECORD_TYPE, query_dt)
            if record is not None:
                return record
        return None

    # ------------------------------------------------------------------
    # registration
    # ------------------------------------------------------------------
    def register_security(self, security: Security,
                          effective_date: date,
                          source: str = "manual") -> UUID:
        """Register a new security or update existing one.

        Args:
            security: Security object to register
            effective_date: Date when this registration becomes effective
            source: Source of this registration

        Returns:
            Record ID of the registration
        """
        effective_dt = datetime.combine(effective_date, datetime.min.time())
        internal_id = str(security.id)

        record = BiTemporalRecord(
            record_id=uuid4(),
            entity_id=internal_id,
            record_type=self.RECORD_TYPE,
            valid_from=effective_dt,
            valid_to=None,
            observed_at=datetime.utcnow(),
            data=security,
            source=source,
            revision=1
        )

        self.store.add_record(record)

        # Maintain mappings onto the internal identifier.
        self._index_add(self._symbol_index, security.symbol, internal_id)
        if security.isin:                      # ISIN is Optional; never index "None"
            self._index_add(self._isin_index, security.isin, internal_id)

        logger.info(f"Registered security {security.symbol} ({security.isin})")
        return record.record_id

    # ------------------------------------------------------------------
    # point-in-time reads
    # ------------------------------------------------------------------
    def get_security_by_isin(self, isin: str,
                             as_of: date) -> Optional[Security]:
        """Get security by ISIN at a specific date.

        Args:
            isin: International Securities Identification Number
            as_of: Query date

        Returns:
            Security if found and carrying that ISIN at ``as_of``, else None
        """
        query_dt = datetime.combine(as_of, datetime.max.time())
        for internal_id in self._isin_index.get(isin, []):
            record = self.store.query_at(internal_id, self.RECORD_TYPE, query_dt)
            if record is not None and record.data.isin == isin:
                return record.data
        return None

    def get_security_by_symbol(self, symbol: str,
                               as_of: date,
                               exchange: Optional[str] = None) -> Optional[Security]:
        """Get security by symbol at a specific date.

        Handles symbol changes by checking historical mappings.

        Args:
            symbol: Exchange symbol
            as_of: Query date
            exchange: Optional exchange filter

        Returns:
            Security if found, None otherwise
        """
        query_dt = datetime.combine(as_of, datetime.max.time())
        for internal_id in self._symbol_index.get(symbol, []):
            record = self.store.query_at(internal_id, self.RECORD_TYPE, query_dt)
            if record is None or record.data.symbol != symbol:
                continue
            if exchange is None or record.data.exchange == exchange:
                return record.data
        return None

    def get_active_securities(self, as_of: date,
                              exchange: Optional[str] = None,
                              security_type: Optional[str] = None) -> List[Security]:
        """Get all active securities at a specific date.

        Args:
            as_of: Query date
            exchange: Optional exchange filter
            security_type: Optional type filter

        Returns:
            List of active securities matching criteria
        """
        query_dt = datetime.combine(as_of, datetime.max.time())
        active: List[Security] = []
        seen: set = set()
        suffix = f":{self.RECORD_TYPE}"

        for entity_key in self.store._records.keys():
            if not entity_key.endswith(suffix):
                continue
            internal_id = entity_key[:-len(suffix)]
            if internal_id in seen:
                continue
            seen.add(internal_id)

            record = self.store.query_at(internal_id, self.RECORD_TYPE, query_dt)
            if record is None or not record.data.is_active_on(as_of):
                continue
            security = record.data
            if exchange and security.exchange != exchange:
                continue
            if security_type and security.security_type != security_type:
                continue
            active.append(security)

        return active

    # ------------------------------------------------------------------
    # identity events
    # ------------------------------------------------------------------
    def record_symbol_change(self, old_isin: str, new_symbol: str,
                             effective_date: date, source: str = "exchange") -> None:
        """Record a symbol change for a security.

        Args:
            old_isin: ISIN of the security
            new_symbol: New symbol
            effective_date: Date when change takes effect
            source: Source of this change
        """
        current = self.get_security_by_isin(old_isin, effective_date)
        if not current:
            raise SecurityNotFoundError(f"Security {old_isin} not found on {effective_date}")

        updated = Security(
            id=current.id,
            symbol=new_symbol,
            isin=current.isin,
            exchange=current.exchange,
            security_type=current.security_type,
            listing_date=current.listing_date,
            delisting_date=current.delisting_date,
            lot_size=current.lot_size,
            tick_size=current.tick_size
        )

        self.register_security(updated, effective_date, source)
        logger.info(f"Symbol change: {current.symbol} -> {new_symbol} for {old_isin}")

    def record_delisting(self, isin: str, delisting_date: date,
                         source: str = "exchange") -> None:
        """Record security delisting.

        Args:
            isin: ISIN of delisted security
            delisting_date: Date of delisting
            source: Source of this information
        """
        current = self.get_security_by_isin(isin, delisting_date)
        if not current:
            raise SecurityNotFoundError(f"Security {isin} not found on {delisting_date}")

        updated = Security(
            id=current.id,
            symbol=current.symbol,
            isin=current.isin,
            exchange=current.exchange,
            security_type=current.security_type,
            listing_date=current.listing_date,
            delisting_date=delisting_date,
            lot_size=current.lot_size,
            tick_size=current.tick_size
        )

        self.register_security(updated, delisting_date, source)
        logger.info(f"Delisted {current.symbol} ({isin}) on {delisting_date}")
