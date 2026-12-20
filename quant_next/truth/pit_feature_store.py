"""Typed point-in-time feature snapshots stored in the canonical PIT revision log.

Feature computation is intentionally separate. This layer only stores a
versioned value with source/input provenance and lets callers query it using
an explicit historical-public or system-replay knowledge clock.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Iterable, Optional
from uuid import UUID

from quant_next.truth.pit_model import PITRevision, TemporalMode, make_revision_id, to_utc
from quant_next.truth.pit_store import PersistentPITStore


_FEATURE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,127}$")


def _aware(name: str, value: Optional[datetime], *, optional: bool = False) -> None:
    if value is None and optional:
        return
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} must be a timezone-aware datetime")


@dataclass(frozen=True)
class PITFeatureSnapshot:
    instrument_id: UUID
    feature_name: str
    value: Decimal
    unit: str
    feature_version: str
    input_snapshot_id: str
    effective_at: datetime
    public_available_at: Optional[datetime]
    system_ingested_at: datetime
    source_id: str
    vendor_available_at: Optional[datetime] = None
    availability_uncertain: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        if not isinstance(self.feature_name, str) or not _FEATURE_NAME.fullmatch(self.feature_name):
            raise ValueError("feature_name must be a lowercase snake_case identifier")
        if not isinstance(self.value, Decimal) or not self.value.is_finite():
            raise ValueError("feature value must be a finite Decimal")
        for name, value in (
            ("unit", self.unit),
            ("feature_version", self.feature_version),
            ("input_snapshot_id", self.input_snapshot_id),
            ("source_id", self.source_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        _aware("effective_at", self.effective_at)
        _aware("public_available_at", self.public_available_at, optional=True)
        _aware("vendor_available_at", self.vendor_available_at, optional=True)
        _aware("system_ingested_at", self.system_ingested_at)
        if not isinstance(self.availability_uncertain, bool):
            raise TypeError("availability_uncertain must be a boolean")


@dataclass(frozen=True)
class PITFeatureValue:
    instrument_id: UUID
    feature_name: str
    value: Decimal
    unit: str
    feature_version: str
    input_snapshot_id: str
    revision_id: str
    source_id: str
    source_hash: str
    effective_at: datetime
    public_available_at: Optional[datetime]
    system_ingested_at: datetime
    availability_uncertain: bool


class MissingPITFeature(LookupError):
    """Raised when a required feature is unavailable by the selected cutoff."""


class PITFeatureStore:
    """PIT feature interface backed by PersistentPITStore's immutable revisions."""

    def __init__(self, store: PersistentPITStore) -> None:
        if not isinstance(store, PersistentPITStore):
            raise TypeError("store must be a PersistentPITStore")
        self._store = store

    @staticmethod
    def _record_type(feature_name: str) -> str:
        if not isinstance(feature_name, str) or not _FEATURE_NAME.fullmatch(feature_name):
            raise ValueError("feature_name must be a lowercase snake_case identifier")
        return f"feature:{feature_name}"

    @staticmethod
    def _to_value(revision: PITRevision) -> PITFeatureValue:
        payload = revision.payload
        try:
            return PITFeatureValue(
                instrument_id=UUID(revision.entity_key),
                feature_name=str(payload["feature_name"]),
                value=Decimal(str(payload["value"])),
                unit=str(payload["unit"]),
                feature_version=str(payload["feature_version"]),
                input_snapshot_id=str(payload["input_snapshot_id"]),
                revision_id=revision.revision_id,
                source_id=revision.source_id,
                source_hash=str(revision.source_hash or ""),
                effective_at=revision.effective_from,
                public_available_at=revision.public_available_at,
                system_ingested_at=revision.system_ingested_at,
                availability_uncertain=revision.availability_uncertain,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"corrupt PIT feature revision {revision.revision_id}") from exc

    def append(self, snapshot: PITFeatureSnapshot) -> str:
        if not isinstance(snapshot, PITFeatureSnapshot):
            raise TypeError("snapshot must be a PITFeatureSnapshot")
        entity_key = str(snapshot.instrument_id)
        record_type = self._record_type(snapshot.feature_name)
        payload = {
            "feature_name": snapshot.feature_name,
            "value": str(snapshot.value),
            "unit": snapshot.unit,
            "feature_version": snapshot.feature_version,
            "input_snapshot_id": snapshot.input_snapshot_id,
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        recorded_at = to_utc(snapshot.system_ingested_at)
        history = self._store.history(entity_key, record_type)
        supersedes = history[-1].revision_id if history else None
        revision_id = make_revision_id(
            entity_key,
            record_type,
            fingerprint,
            recorded_at,
            nonce=json.dumps({
                "effective_at": to_utc(snapshot.effective_at).isoformat(),
                "public_available_at": (
                    to_utc(snapshot.public_available_at).isoformat()
                    if snapshot.public_available_at else None
                ),
                "vendor_available_at": (
                    to_utc(snapshot.vendor_available_at).isoformat()
                    if snapshot.vendor_available_at else None
                ),
            }, sort_keys=True, separators=(",", ":")),
        )
        revision = PITRevision(
            revision_id=revision_id,
            entity_key=entity_key,
            record_type=record_type,
            payload=payload,
            effective_from=snapshot.effective_at,
            public_available_at=snapshot.public_available_at,
            vendor_available_at=snapshot.vendor_available_at,
            system_ingested_at=snapshot.system_ingested_at,
            revision_recorded_at=recorded_at,
            supersedes_revision_id=supersedes,
            source_id=snapshot.source_id,
            source_hash=fingerprint,
            revision_reason="feature_snapshot",
            availability_uncertain=snapshot.availability_uncertain,
            schema_version="pit-feature-v1",
        )
        return self._store.append_revision(revision)

    def query(
        self,
        instrument_id: UUID,
        feature_name: str,
        *,
        knowledge_cutoff: datetime,
        effective_at: Optional[datetime] = None,
        mode: TemporalMode,
        require_vendor: bool = False,
    ) -> Optional[PITFeatureValue]:
        if not isinstance(instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        _aware("knowledge_cutoff", knowledge_cutoff)
        _aware("effective_at", effective_at, optional=True)
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must explicitly be a TemporalMode")
        revision = self._store.query_at(
            str(instrument_id),
            self._record_type(feature_name),
            knowledge_cutoff=knowledge_cutoff,
            effective_at=effective_at,
            mode=mode,
            require_vendor=require_vendor,
        )
        return self._to_value(revision) if revision is not None else None

    def query_required(
        self,
        instrument_id: UUID,
        feature_names: Iterable[str],
        *,
        knowledge_cutoff: datetime,
        effective_at: Optional[datetime] = None,
        mode: TemporalMode,
        require_vendor: bool = False,
    ) -> dict[str, PITFeatureValue]:
        names = tuple(feature_names)
        if not names or len(names) != len(set(names)):
            raise ValueError("feature_names must be a non-empty unique sequence")
        result: dict[str, PITFeatureValue] = {}
        missing: list[str] = []
        for name in names:
            value = self.query(
                instrument_id, name,
                knowledge_cutoff=knowledge_cutoff,
                effective_at=effective_at,
                mode=mode,
                require_vendor=require_vendor,
            )
            if value is None:
                missing.append(name)
            else:
                result[name] = value
        if missing:
            raise MissingPITFeature(
                "required PIT features unavailable at cutoff: " + ", ".join(sorted(missing))
            )
        return result
