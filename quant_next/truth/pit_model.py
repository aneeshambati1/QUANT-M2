"""Canonical append-only point-in-time temporal model (Stage 1A).

Immutable revision record + pure query-selection logic enforcing the Golden
Query Invariant. No storage dependency, so temporal semantics are testable in
isolation. Seven temporal concepts are kept separate (never one "as_of_ts").
Two query modes (HISTORICAL_PUBLIC / SYSTEM_REPLAY) are never mixed.
Append-only: a correction is a NEW revision linked via supersedes_revision_id;
selection is computed, never by mutating prior revisions.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple
import hashlib
import json


class TemporalMode(str, Enum):
    HISTORICAL_PUBLIC = "historical_public"
    SYSTEM_REPLAY = "system_replay"


class AvailabilityError(ValueError):
    """Raised when a revision lacks a required, verified availability timestamp."""


def to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class PITRevision:
    revision_id: str
    entity_key: str
    record_type: str
    payload: Dict[str, Any]
    effective_from: datetime
    system_ingested_at: datetime
    revision_recorded_at: datetime
    effective_to: Optional[datetime] = None
    public_available_at: Optional[datetime] = None
    vendor_available_at: Optional[datetime] = None
    source_published_at: Optional[datetime] = None
    source_timezone: Optional[str] = None
    supersedes_revision_id: Optional[str] = None
    source_id: str = "unknown"
    source_hash: Optional[str] = None
    revision_reason: Optional[str] = None
    availability_uncertain: bool = False
    schema_version: str = "1.0"

    def __post_init__(self):
        for f in ("effective_from", "effective_to", "public_available_at",
                  "vendor_available_at", "system_ingested_at",
                  "revision_recorded_at", "source_published_at"):
            v = getattr(self, f)
            if v is not None:
                object.__setattr__(self, f, to_utc(v))
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be strictly after effective_from")

    def availability_at(self, mode: TemporalMode) -> Optional[datetime]:
        if mode is TemporalMode.SYSTEM_REPLAY:
            return self.system_ingested_at
        return self.public_available_at

    def is_available_by(self, cutoff: datetime, mode: TemporalMode,
                        require_vendor: bool = False) -> bool:
        cutoff = to_utc(cutoff)
        if mode is TemporalMode.SYSTEM_REPLAY:
            return self.system_ingested_at <= cutoff
        if self.public_available_at is None:
            return False
        if self.public_available_at > cutoff:
            return False
        if require_vendor:
            if self.vendor_available_at is None or self.vendor_available_at > cutoff:
                return False
        return True

    def covers_effective(self, eff: datetime) -> bool:
        eff = to_utc(eff)
        if self.effective_from > eff:
            return False
        if self.effective_to is not None and self.effective_to <= eff:
            return False
        return True

    def content_hash(self) -> str:
        blob = json.dumps(self.payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def make_revision_id(entity_key: str, record_type: str, source_hash: str,
                     revision_recorded_at: datetime, nonce: str = "") -> str:
    basis = "|".join([entity_key, record_type, source_hash or "",
                      to_utc(revision_recorded_at).isoformat(), nonce])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def select_revision(revisions: List[PITRevision], entity_key: str, record_type: str,
                    knowledge_cutoff: datetime, effective_at: Optional[datetime] = None,
                    mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
                    require_vendor: bool = False) -> Optional[PITRevision]:
    cutoff = to_utc(knowledge_cutoff)
    eff = to_utc(effective_at) if effective_at is not None else cutoff
    covering = [
        r for r in revisions
        if r.entity_key == entity_key and r.record_type == record_type
        and r.is_available_by(cutoff, mode, require_vendor)
        and r.covers_effective(eff)
    ]
    if not covering:
        return None

    def sort_key(r: PITRevision) -> Tuple:
        avail = r.availability_at(mode) or datetime.min.replace(tzinfo=timezone.utc)
        # A later effective revision wins when availability and record clocks
        # tie (common when a historical archive is materialized in one batch).
        return (avail, r.revision_recorded_at, r.effective_from, r.revision_id)

    return max(covering, key=sort_key)


def reconstruct_history(revisions: List[PITRevision], entity_key: str,
                        record_type: str) -> List[PITRevision]:
    chain = [r for r in revisions
             if r.entity_key == entity_key and r.record_type == record_type]
    return sorted(chain, key=lambda r: (r.revision_recorded_at, r.revision_id))
