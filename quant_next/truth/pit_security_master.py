"""Point-in-time issuer/security master backed by immutable PIT revisions.

Issuer identity is never inferred from an ISIN or ticker. Instrument IDs are
stable exchange+ISIN UUID5 identifiers when a checksum-valid ISIN exists;
unresolved instruments must be supplied an already-verified stable ID.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any, Optional

from quant_next.truth.identity_resolver import instrument_id_for, normalize_isin
from quant_next.truth.pit_model import (
    PITRevision,
    TemporalMode,
    make_revision_id,
    to_utc,
)


@dataclass(frozen=True)
class PITIssuer:
    issuer_id: str
    legal_name: str
    sector: Optional[str]
    source_id: str


@dataclass(frozen=True)
class PITSecurity:
    instrument_id: str
    exchange: str
    symbol: str
    isin: Optional[str]
    issuer_id: Optional[str]
    series: Optional[str]
    listing_date: Optional[date]
    delisting_date: Optional[date]
    delisting_reason: Optional[str]
    source_id: str
    revision_id: str


@dataclass(frozen=True)
class PITLineage:
    predecessor_instrument_id: str
    successor_instrument_id: str
    relationship: str
    effective_date: date
    ratio: Optional[str]
    source_id: str
    revision_id: str


def _as_datetime(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return to_utc(value)
    return datetime.combine(value, time.min, tzinfo=timezone.utc)


def _as_date(value: Any) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


class PITSecurityMaster:
    """Issuer≠instrument security master with historical public/replay reads.

    `store` is a PersistentPITStore-like object exposing append_revision,
    query_at and a DuckDB connection as `con`.
    """

    SECURITY_RECORD = "security_master"
    ISSUER_RECORD = "issuer_master"
    LINEAGE_RECORD = "security_lineage"

    def __init__(self, store: Any):
        if store is None or not hasattr(store, "append_revision") or not hasattr(store, "query_at"):
            raise TypeError("store must expose append_revision() and query_at()")
        self.store = store

    @staticmethod
    def _revision(
        entity_key: str,
        record_type: str,
        payload: dict[str, Any],
        effective_from: date | datetime,
        public_available_at: Optional[datetime],
        system_ingested_at: Optional[datetime],
        source_id: str,
        source_hash: Optional[str],
        revision_reason: str,
        availability_uncertain: bool,
    ) -> PITRevision:
        if not source_id or not source_id.strip():
            raise ValueError("source_id must be non-empty")
        ingested = to_utc(system_ingested_at or datetime.now(timezone.utc))
        effective = _as_datetime(effective_from)
        public_at = to_utc(public_available_at) if public_available_at is not None else None
        payload_digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        revision_id = make_revision_id(
            entity_key,
            record_type,
            source_hash or source_id,
            ingested,
            nonce=f"{effective.isoformat()}|{payload_digest}|{revision_reason}",
        )
        return PITRevision(
            revision_id=revision_id,
            entity_key=entity_key,
            record_type=record_type,
            payload=payload,
            effective_from=effective,
            public_available_at=public_at,
            system_ingested_at=ingested,
            revision_recorded_at=ingested,
            source_id=source_id.strip(),
            source_hash=source_hash,
            revision_reason=revision_reason or None,
            availability_uncertain=availability_uncertain,
        )

    def register_issuer(
        self,
        issuer_id: str,
        legal_name: str,
        effective_from: date | datetime,
        public_available_at: Optional[datetime],
        source_id: str,
        sector: Optional[str] = None,
        system_ingested_at: Optional[datetime] = None,
        source_hash: Optional[str] = None,
        availability_uncertain: bool = False,
    ) -> str:
        """Append an issuer record; issuer IDs must come from verified mapping."""
        if not issuer_id or not issuer_id.strip():
            raise ValueError("issuer_id must be supplied from a verified source")
        if not legal_name or not legal_name.strip():
            raise ValueError("legal_name must be non-empty")
        payload = {
            "issuer_id": issuer_id.strip(),
            "legal_name": legal_name.strip(),
            "sector": sector,
        }
        revision = self._revision(
            issuer_id.strip(), self.ISSUER_RECORD, payload, effective_from,
            public_available_at, system_ingested_at, source_id, source_hash,
            "issuer_registration", availability_uncertain,
        )
        self.store.append_revision(revision)
        return issuer_id.strip()

    def get_issuer(
        self,
        issuer_id: str,
        knowledge_cutoff: datetime,
        effective_at: Optional[date | datetime] = None,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ) -> Optional[PITIssuer]:
        revision = self.store.query_at(
            issuer_id, self.ISSUER_RECORD, knowledge_cutoff,
            _as_datetime(effective_at) if effective_at is not None else None,
            mode=mode,
        )
        if revision is None:
            return None
        p = revision.payload
        return PITIssuer(
            issuer_id=p["issuer_id"],
            legal_name=p["legal_name"],
            sector=p.get("sector"),
            source_id=revision.source_id,
        )

    def get_sector_classification(
        self,
        instrument_id: str,
        knowledge_cutoff: datetime,
        effective_at: Optional[date | datetime] = None,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ):
        """Resolve source-attributed PIT sector evidence through the issuer link.

        The returned digest binds the exact security-master revision to the
        exact issuer-sector revision. Missing upstream source hashes or either
        side of the issuer link fail closed and return None.
        """
        from quant_next.research.pit_factor_model import PITSectorClassification

        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("instrument_id must be a non-empty canonical ID")
        if (
            not isinstance(knowledge_cutoff, datetime)
            or knowledge_cutoff.tzinfo is None
            or knowledge_cutoff.utcoffset() is None
        ):
            raise ValueError("knowledge_cutoff must be timezone-aware")
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be a TemporalMode")
        effective = _as_datetime(effective_at or knowledge_cutoff)

        security_revision = self.store.query_at(
            instrument_id.strip(),
            self.SECURITY_RECORD,
            knowledge_cutoff,
            effective,
            mode=mode,
        )
        if security_revision is None:
            return None
        issuer_id = security_revision.payload.get("issuer_id")
        if not isinstance(issuer_id, str) or not issuer_id.strip():
            return None

        issuer_revision = self.store.query_at(
            issuer_id,
            self.ISSUER_RECORD,
            knowledge_cutoff,
            effective,
            mode=mode,
        )
        if issuer_revision is None:
            return None
        sector = issuer_revision.payload.get("sector")
        if not isinstance(sector, str) or not sector.strip():
            return None

        revisions = (security_revision, issuer_revision)
        source_hashes = tuple(item.source_hash for item in revisions)
        if any(
            not isinstance(value, str)
            or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
            for value in source_hashes
        ):
            return None

        public_times = tuple(item.public_available_at for item in revisions)
        public_available_at = (
            max(public_times) if all(value is not None for value in public_times) else None
        )
        system_ingested_at = max(item.system_ingested_at for item in revisions)
        effective_from = max(item.effective_from for item in revisions)
        evidence_payload = {
            "instrument_id": instrument_id.strip(),
            "issuer_id": issuer_id.strip(),
            "security_revision_id": security_revision.revision_id,
            "issuer_revision_id": issuer_revision.revision_id,
            "security_source_id": security_revision.source_id,
            "issuer_source_id": issuer_revision.source_id,
            "security_source_hash": security_revision.source_hash,
            "issuer_source_hash": issuer_revision.source_hash,
            "sector": sector.strip(),
            "effective_from": effective_from.isoformat(),
            "public_available_at": (
                public_available_at.isoformat() if public_available_at is not None else None
            ),
            "system_ingested_at": system_ingested_at.isoformat(),
        }
        canonical = json.dumps(
            evidence_payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        source_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        revision_id = hashlib.sha256(
            f"{security_revision.revision_id}|{issuer_revision.revision_id}".encode("utf-8")
        ).hexdigest()[:32]

        return PITSectorClassification(
            sector=sector.strip(),
            effective_at=effective_from,
            public_available_at=public_available_at,
            system_ingested_at=system_ingested_at,
            source_id=(
                f"pit-security-master:{security_revision.source_id}:"
                f"{issuer_revision.source_id}"
            ),
            source_hash=source_hash,
            revision_id=revision_id,
            availability_uncertain=any(
                item.availability_uncertain for item in revisions
            ),
        )

    def register_security(
        self,
        exchange: str,
        symbol: str,
        effective_from: date | datetime,
        public_available_at: Optional[datetime],
        source_id: str,
        isin: Optional[str] = None,
        instrument_id: Optional[str] = None,
        issuer_id: Optional[str] = None,
        series: Optional[str] = None,
        listing_date: Optional[date] = None,
        delisting_date: Optional[date] = None,
        delisting_reason: Optional[str] = None,
        system_ingested_at: Optional[datetime] = None,
        source_hash: Optional[str] = None,
        revision_reason: str = "security_registration",
        availability_uncertain: bool = False,
    ) -> str:
        """Append a full security snapshot without inventing an issuer.

        A checksum-valid ISIN can derive the stable instrument ID. Without an
        ISIN, the caller must provide a previously verified instrument ID.
        """
        ex = exchange.strip().upper()
        sym = symbol.strip().upper()
        if not ex or not sym:
            raise ValueError("exchange and symbol must be non-empty")
        normalized_isin = normalize_isin(isin) if isin else None
        if isin and normalized_isin is None:
            raise ValueError(f"invalid ISIN checksum: {isin}")
        expected_instrument_id = (
            instrument_id_for(ex, normalized_isin) if normalized_isin else None
        )
        if instrument_id is None and expected_instrument_id is not None:
            instrument_id = expected_instrument_id
        elif (
            instrument_id is not None
            and expected_instrument_id is not None
            and instrument_id.strip().lower() != expected_instrument_id.lower()
        ):
            raise ValueError(
                "instrument_id does not match the canonical exchange+ISIN identity"
            )
        if not instrument_id or not instrument_id.strip():
            raise ValueError("instrument_id or checksum-valid ISIN is required")
        if issuer_id is not None and not issuer_id.strip():
            raise ValueError("issuer_id cannot be blank; use None when unresolved")
        if listing_date and delisting_date and delisting_date < listing_date:
            raise ValueError("delisting_date cannot precede listing_date")

        payload = {
            "instrument_id": instrument_id.strip(),
            "issuer_id": issuer_id.strip() if issuer_id else None,
            "isin": normalized_isin,
            "exchange": ex,
            "symbol": sym,
            "series": series.strip().upper() if series else None,
            "listing_date": listing_date.isoformat() if listing_date else None,
            "delisting_date": delisting_date.isoformat() if delisting_date else None,
            "delisting_reason": delisting_reason,
        }
        revision = self._revision(
            instrument_id.strip(), self.SECURITY_RECORD, payload, effective_from,
            public_available_at, system_ingested_at, source_id, source_hash,
            revision_reason, availability_uncertain,
        )
        self.store.append_revision(revision)
        return instrument_id.strip()

    def get_security(
        self,
        instrument_id: str,
        knowledge_cutoff: datetime,
        effective_at: Optional[date | datetime] = None,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
        require_vendor: bool = False,
    ) -> Optional[PITSecurity]:
        revision = self.store.query_at(
            instrument_id,
            self.SECURITY_RECORD,
            knowledge_cutoff,
            _as_datetime(effective_at) if effective_at is not None else None,
            mode=mode,
            require_vendor=require_vendor,
        )
        if revision is None:
            return None
        p = revision.payload
        return PITSecurity(
            instrument_id=p["instrument_id"],
            exchange=p["exchange"],
            symbol=p["symbol"],
            isin=p.get("isin"),
            issuer_id=p.get("issuer_id"),
            series=p.get("series"),
            listing_date=_as_date(p.get("listing_date")),
            delisting_date=_as_date(p.get("delisting_date")),
            delisting_reason=p.get("delisting_reason"),
            source_id=revision.source_id,
            revision_id=revision.revision_id,
        )

    def _candidate_instrument_ids(self) -> list[str]:
        rows = self.store.con.execute(
            "SELECT DISTINCT entity_key FROM pit_revisions WHERE record_type=?",
            [self.SECURITY_RECORD],
        ).fetchall()
        return [str(row[0]) for row in rows]

    def list_securities(
        self,
        exchange: str,
        knowledge_cutoff: datetime,
        effective_at: date | datetime,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
        allowed_series: Optional[set[str]] = None,
    ) -> list[PITSecurity]:
        """List instruments visible at the knowledge cutoff and active at effective_at.

        Listing/delisting dates are required to determine active status. Unknown
        listing dates are retained only when allowed_series is not filtering;
        callers building a tradable universe should normally exclude them.
        """
        ex = exchange.strip().upper()
        if not ex:
            raise ValueError("exchange must be non-empty")
        effective_day = _as_date(effective_at)
        if effective_day is None:
            raise ValueError("effective_at is required")
        normalized_series = (
            {value.strip().upper() for value in allowed_series}
            if allowed_series is not None else None
        )
        result: list[PITSecurity] = []
        for instrument_id in self._candidate_instrument_ids():
            record = self.get_security(
                instrument_id,
                knowledge_cutoff=knowledge_cutoff,
                effective_at=effective_at,
                mode=mode,
            )
            if record is None or record.exchange != ex:
                continue
            if record.listing_date is not None and record.listing_date > effective_day:
                continue
            if record.delisting_date is not None and record.delisting_date <= effective_day:
                continue
            if normalized_series is not None:
                if record.series is None or record.series not in normalized_series:
                    continue
            result.append(record)
        return sorted(result, key=lambda item: item.instrument_id)

    def lookup_by_symbol(
        self,
        exchange: str,
        symbol: str,
        knowledge_cutoff: datetime,
        effective_at: Optional[date | datetime] = None,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ) -> Optional[PITSecurity]:
        ex = exchange.strip().upper()
        sym = symbol.strip().upper()
        matches = []
        for instrument_id in self._candidate_instrument_ids():
            record = self.get_security(
                instrument_id, knowledge_cutoff, effective_at, mode
            )
            if record is None or record.exchange != ex or record.symbol != sym:
                continue
            if record.listing_date and effective_at and record.listing_date > _as_date(effective_at):
                continue
            if record.delisting_date and effective_at and record.delisting_date <= _as_date(effective_at):
                continue
            matches.append(record)
        if len(matches) > 1:
            raise ValueError(f"ambiguous symbol mapping for {ex}:{sym}; use instrument_id")
        return matches[0] if matches else None

    def lookup_by_isin(
        self,
        exchange: str,
        isin: str,
        knowledge_cutoff: datetime,
        effective_at: Optional[date | datetime] = None,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ) -> Optional[PITSecurity]:
        normalized = normalize_isin(isin)
        if normalized is None:
            raise ValueError(f"invalid ISIN checksum: {isin}")
        matches = []
        for instrument_id in self._candidate_instrument_ids():
            record = self.get_security(
                instrument_id, knowledge_cutoff, effective_at, mode
            )
            if record and record.exchange == exchange.strip().upper() and record.isin == normalized:
                matches.append(record)
        if len(matches) > 1:
            raise ValueError(f"ambiguous ISIN mapping for {exchange}:{normalized}")
        return matches[0] if matches else None

    def record_symbol_change(
        self,
        instrument_id: str,
        new_symbol: str,
        effective_from: date,
        public_available_at: Optional[datetime],
        source_id: str,
        system_ingested_at: Optional[datetime] = None,
        source_hash: Optional[str] = None,
        availability_uncertain: bool = False,
    ) -> str:
        """Record a symbol change on the same instrument identity."""
        ingested = to_utc(system_ingested_at or datetime.now(timezone.utc))
        cutoff = public_available_at or ingested
        previous = self.get_security(
            instrument_id,
            cutoff,
            date.fromordinal(effective_from.toordinal() - 1),
            mode=TemporalMode.HISTORICAL_PUBLIC if public_available_at else TemporalMode.SYSTEM_REPLAY,
        )
        if previous is None:
            raise KeyError(f"no prior security snapshot for {instrument_id}")
        return self.register_security(
            exchange=previous.exchange,
            symbol=new_symbol,
            effective_from=effective_from,
            public_available_at=public_available_at,
            source_id=source_id,
            isin=previous.isin,
            instrument_id=instrument_id,
            issuer_id=previous.issuer_id,
            series=previous.series,
            listing_date=previous.listing_date,
            delisting_date=previous.delisting_date,
            delisting_reason=previous.delisting_reason,
            system_ingested_at=ingested,
            source_hash=source_hash,
            revision_reason="symbol_change",
            availability_uncertain=availability_uncertain,
        )

    def record_delisting(
        self,
        instrument_id: str,
        delisting_date: date,
        reason: str,
        public_available_at: Optional[datetime],
        source_id: str,
        system_ingested_at: Optional[datetime] = None,
        source_hash: Optional[str] = None,
        availability_uncertain: bool = False,
    ) -> str:
        ingested = to_utc(system_ingested_at or datetime.now(timezone.utc))
        cutoff = public_available_at or ingested
        previous = self.get_security(
            instrument_id,
            cutoff,
            delisting_date.fromordinal(delisting_date.toordinal() - 1),
            mode=TemporalMode.HISTORICAL_PUBLIC if public_available_at else TemporalMode.SYSTEM_REPLAY,
        )
        if previous is None:
            raise KeyError(f"no prior security snapshot for {instrument_id}")
        return self.register_security(
            exchange=previous.exchange,
            symbol=previous.symbol,
            effective_from=delisting_date,
            public_available_at=public_available_at,
            source_id=source_id,
            isin=previous.isin,
            instrument_id=instrument_id,
            issuer_id=previous.issuer_id,
            series=previous.series,
            listing_date=previous.listing_date,
            delisting_date=delisting_date,
            delisting_reason=reason,
            system_ingested_at=ingested,
            source_hash=source_hash,
            revision_reason="delisting",
            availability_uncertain=availability_uncertain,
        )

    def register_lineage(
        self,
        predecessor_instrument_id: str,
        successor_instrument_id: str,
        relationship: str,
        effective_date: date,
        public_available_at: Optional[datetime],
        source_id: str,
        ratio: Optional[str] = None,
        system_ingested_at: Optional[datetime] = None,
        source_hash: Optional[str] = None,
        availability_uncertain: bool = False,
    ) -> str:
        """Append an explicit predecessor/successor relationship."""
        predecessor = predecessor_instrument_id.strip()
        successor = successor_instrument_id.strip()
        if not predecessor or not successor or predecessor == successor:
            raise ValueError("lineage requires distinct, non-empty instrument IDs")
        if not relationship or not relationship.strip():
            raise ValueError("relationship must be non-empty")
        entity_key = f"{predecessor}|{successor}"
        payload = {
            "predecessor_instrument_id": predecessor,
            "successor_instrument_id": successor,
            "relationship": relationship.strip().lower(),
            "effective_date": effective_date.isoformat(),
            "ratio": ratio,
        }
        revision = self._revision(
            entity_key, self.LINEAGE_RECORD, payload, effective_date,
            public_available_at, system_ingested_at, source_id, source_hash,
            "security_lineage", availability_uncertain,
        )
        return self.store.append_revision(revision)

    def get_lineage(
        self,
        predecessor_instrument_id: str,
        successor_instrument_id: str,
        knowledge_cutoff: datetime,
        effective_at: Optional[date | datetime] = None,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ) -> Optional[PITLineage]:
        entity_key = f"{predecessor_instrument_id}|{successor_instrument_id}"
        revision = self.store.query_at(
            entity_key, self.LINEAGE_RECORD, knowledge_cutoff,
            _as_datetime(effective_at) if effective_at is not None else None,
            mode=mode,
        )
        if revision is None:
            return None
        p = revision.payload
        return PITLineage(
            predecessor_instrument_id=p["predecessor_instrument_id"],
            successor_instrument_id=p["successor_instrument_id"],
            relationship=p["relationship"],
            effective_date=_as_date(p["effective_date"]),
            ratio=p.get("ratio"),
            source_id=revision.source_id,
            revision_id=revision.revision_id,
        )
