"""Point-in-time source permissions and licence-use registry.

This registry records source/terms evidence and grants use only when an
explicit, reviewed permission revision was public and ingested by the decision
cutoff. It does not interpret legal documents or certify that a reviewer made
the correct legal decision.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Iterable, Mapping, Optional

from quant_next.truth.pit_model import (
    PITRevision,
    TemporalMode,
)
from quant_next.truth.pit_store import PersistentPITStore


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RECORD_TYPE = "source_registry"


class SourcePermissionStatus(str, Enum):
    UNVERIFIED = "unverified"
    RESEARCH_ONLY = "research_only"
    PAPER_ALLOWED = "paper_allowed"
    PRODUCTION_ALLOWED = "production_allowed"
    SUSPENDED = "suspended"


class SourceUse(str, Enum):
    RESEARCH = "research"
    BACKTEST = "backtest"
    PAPER = "paper"
    PRODUCTION = "production"


class SourceRegistryError(ValueError):
    """Raised when source permission evidence is incomplete or unavailable."""


@dataclass(frozen=True)
class SourceRegistration:
    source_id: str
    provider_name: str
    source_type: str
    data_types: tuple[str, ...]
    permission_status: SourcePermissionStatus
    allowed_uses: tuple[SourceUse, ...]
    effective_from: datetime
    public_available_at: datetime
    system_ingested_at: datetime
    revision_recorded_at: datetime
    source_timezone: str
    timestamp_semantics: str
    terms_reference: Optional[str] = None
    licence_document_sha256: Optional[str] = None
    review_reference: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    effective_to: Optional[datetime] = None
    supersedes_revision_id: Optional[str] = None
    revision_reason: str = "initial registration"

    def __post_init__(self) -> None:
        for name, value in (
            ("source_id", self.source_id),
            ("provider_name", self.provider_name),
            ("source_type", self.source_type),
            ("source_timezone", self.source_timezone),
            ("timestamp_semantics", self.timestamp_semantics),
            ("revision_reason", self.revision_reason),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if not self.source_id.strip():
            raise ValueError("source_id must be non-empty")
        if not isinstance(self.permission_status, SourcePermissionStatus):
            raise TypeError("permission_status must be SourcePermissionStatus")
        if not isinstance(self.data_types, tuple) or not self.data_types:
            raise ValueError("data_types must be a non-empty tuple")
        if any(not isinstance(item, str) or not item.strip() for item in self.data_types):
            raise ValueError("data_types must contain non-empty strings")
        if len(set(self.data_types)) != len(self.data_types):
            raise ValueError("data_types cannot contain duplicates")
        if not isinstance(self.allowed_uses, tuple):
            raise TypeError("allowed_uses must be a tuple")
        if any(not isinstance(item, SourceUse) for item in self.allowed_uses):
            raise TypeError("allowed_uses must contain SourceUse values")
        if len(set(self.allowed_uses)) != len(self.allowed_uses):
            raise ValueError("allowed_uses cannot contain duplicates")
        for name, value in (
            ("effective_from", self.effective_from),
            ("public_available_at", self.public_available_at),
            ("system_ingested_at", self.system_ingested_at),
            ("revision_recorded_at", self.revision_recorded_at),
        ):
            _require_aware(name, value)
        if self.system_ingested_at > self.revision_recorded_at:
            raise ValueError("system_ingested_at cannot be later than revision_recorded_at")
        if self.effective_to is not None:
            _require_aware("effective_to", self.effective_to)
            if self.effective_to <= self.effective_from:
                raise ValueError("effective_to must be later than effective_from")
        if self.reviewed_at is not None:
            _require_aware("reviewed_at", self.reviewed_at)
            if self.reviewed_at > self.revision_recorded_at:
                raise ValueError("reviewed_at cannot be later than revision_recorded_at")
        if self.licence_document_sha256 is not None and not _SHA256.fullmatch(
            self.licence_document_sha256
        ):
            raise ValueError("licence_document_sha256 must be a lowercase SHA-256 digest")
        if self.permission_status is SourcePermissionStatus.UNVERIFIED:
            if self.allowed_uses:
                raise ValueError("UNVERIFIED sources cannot have allowed uses")
        elif self.permission_status is SourcePermissionStatus.SUSPENDED:
            if self.allowed_uses:
                raise ValueError("SUSPENDED sources cannot have allowed uses")
        else:
            if (
                not self.terms_reference
                or not self.licence_document_sha256
                or not self.review_reference
                or not self.reviewed_by
                or self.reviewed_at is None
            ):
                raise ValueError(
                    "reviewed source permissions require terms reference, document hash, "
                    "review reference, reviewer and review timestamp"
                )
            if self.public_available_at > self.revision_recorded_at:
                raise ValueError("reviewed permission cannot be recorded before publication")
            if self.reviewed_at > self.system_ingested_at:
                raise ValueError("reviewed_at cannot be later than system_ingested_at")
            if not self.allowed_uses:
                raise ValueError("reviewed source permissions require at least one explicit use")
            if (
                self.permission_status is SourcePermissionStatus.PAPER_ALLOWED
                and SourceUse.PAPER not in self.allowed_uses
            ):
                raise ValueError("PAPER_ALLOWED status requires explicit PAPER use")
            if (
                self.permission_status is SourcePermissionStatus.PRODUCTION_ALLOWED
                and SourceUse.PRODUCTION not in self.allowed_uses
            ):
                raise ValueError("PRODUCTION_ALLOWED status requires explicit PRODUCTION use")
            if (
                self.permission_status is SourcePermissionStatus.RESEARCH_ONLY
                and not ({SourceUse.RESEARCH, SourceUse.BACKTEST} & set(self.allowed_uses))
            ):
                raise ValueError("RESEARCH_ONLY status requires RESEARCH or BACKTEST use")
            status_uses = {
                SourcePermissionStatus.RESEARCH_ONLY: {SourceUse.RESEARCH, SourceUse.BACKTEST},
                SourcePermissionStatus.PAPER_ALLOWED: {
                    SourceUse.RESEARCH, SourceUse.BACKTEST, SourceUse.PAPER,
                },
                SourcePermissionStatus.PRODUCTION_ALLOWED: set(SourceUse),
            }[self.permission_status]
            if not set(self.allowed_uses).issubset(status_uses):
                raise ValueError("allowed_uses exceed the permission status ceiling")


@dataclass(frozen=True)
class SourceAuthorization:
    source_id: str
    data_type: str
    use: SourceUse
    permission_status: SourcePermissionStatus
    revision_id: str
    source_document_sha256: str
    review_reference: str
    reviewer: str
    reviewed_at: datetime
    knowledge_cutoff: datetime
    effective_at: datetime


def _require_aware(name: str, value: datetime) -> None:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _canonical(payload: Mapping[str, object]) -> str:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


class SourceRegistry:
    """Append-only source permission revisions backed by the canonical PIT store."""

    def __init__(self, store: PersistentPITStore):
        if not isinstance(store, PersistentPITStore):
            raise TypeError("store must be a PersistentPITStore")
        self._store = store

    @staticmethod
    def _payload(registration: SourceRegistration) -> dict[str, object]:
        return {
            "source_id": registration.source_id,
            "provider_name": registration.provider_name,
            "source_type": registration.source_type,
            "data_types": list(registration.data_types),
            "permission_status": registration.permission_status.value,
            "allowed_uses": sorted(item.value for item in registration.allowed_uses),
            "source_timezone": registration.source_timezone,
            "timestamp_semantics": registration.timestamp_semantics,
            "terms_reference": registration.terms_reference,
            "licence_document_sha256": registration.licence_document_sha256,
            "review_reference": registration.review_reference,
            "reviewed_by": registration.reviewed_by,
            "reviewed_at": (
                registration.reviewed_at.isoformat()
                if registration.reviewed_at else None
            ),
        }

    def register(self, registration: SourceRegistration) -> str:
        if not isinstance(registration, SourceRegistration):
            raise TypeError("registration must be a SourceRegistration")
        payload = self._payload(registration)
        content_hash = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
        revision_id = hashlib.sha256(_canonical({
            "source_id": registration.source_id,
            "record_type": _RECORD_TYPE,
            "content_hash": content_hash,
            "effective_from": registration.effective_from.isoformat(),
            "effective_to": (
                registration.effective_to.isoformat()
                if registration.effective_to else None
            ),
            "public_available_at": registration.public_available_at.isoformat(),
            "system_ingested_at": registration.system_ingested_at.isoformat(),
            "revision_recorded_at": registration.revision_recorded_at.isoformat(),
            "revision_reason": registration.revision_reason,
        }).encode("utf-8")).hexdigest()
        history = self._store.history(registration.source_id, _RECORD_TYPE)
        latest = max(history, key=lambda item: item.revision_recorded_at, default=None)
        if latest is not None and registration.revision_recorded_at <= latest.revision_recorded_at:
            raise SourceRegistryError(
                "source permission revision_recorded_at must be later than the latest revision"
            )
        if latest is not None and registration.supersedes_revision_id != latest.revision_id:
            raise SourceRegistryError(
                "source permission revision must explicitly supersede the latest known revision"
            )
        if latest is None and registration.supersedes_revision_id is not None:
            raise SourceRegistryError("initial source registration cannot supersede a revision")
        revision = PITRevision(
            revision_id=revision_id,
            entity_key=registration.source_id,
            record_type=_RECORD_TYPE,
            payload=payload,
            effective_from=registration.effective_from,
            effective_to=registration.effective_to,
            public_available_at=registration.public_available_at,
            system_ingested_at=registration.system_ingested_at,
            revision_recorded_at=registration.revision_recorded_at,
            source_published_at=registration.public_available_at,
            source_timezone=registration.source_timezone,
            supersedes_revision_id=registration.supersedes_revision_id,
            source_id=registration.source_id,
            source_hash=registration.licence_document_sha256 or content_hash,
            revision_reason=registration.revision_reason,
            availability_uncertain=False,
        )
        self._store.append_revision(revision)
        return revision_id

    def history(self, source_id: str) -> tuple[PITRevision, ...]:
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("source_id is required")
        return tuple(self._store.history(source_id, _RECORD_TYPE))

    def authorize(
        self,
        source_id: str,
        data_type: str,
        use: SourceUse,
        *,
        knowledge_cutoff: datetime,
        effective_at: datetime,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ) -> SourceAuthorization:
        """Authorize one exact data type/use at a bitemporal decision cutoff."""
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("source_id is required")
        if not isinstance(data_type, str) or not data_type.strip():
            raise ValueError("data_type is required")
        if not isinstance(use, SourceUse):
            raise TypeError("use must be a SourceUse")
        _require_aware("knowledge_cutoff", knowledge_cutoff)
        _require_aware("effective_at", effective_at)
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be TemporalMode")

        revision = self._store.query_at(
            source_id,
            _RECORD_TYPE,
            knowledge_cutoff=knowledge_cutoff,
            effective_at=effective_at,
            mode=mode,
        )
        if revision is None:
            raise SourceRegistryError(
                f"no source permission revision was knowable for {source_id!r}"
            )
        payload = revision.payload
        try:
            status = SourcePermissionStatus(payload["permission_status"])
            data_types = tuple(payload["data_types"])
            allowed_uses = tuple(SourceUse(value) for value in payload["allowed_uses"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceRegistryError("stored source permission revision is malformed") from exc
        if status in {SourcePermissionStatus.UNVERIFIED, SourcePermissionStatus.SUSPENDED}:
            raise SourceRegistryError(f"source {source_id!r} is not permitted for any data use")
        if data_type not in data_types:
            raise SourceRegistryError(
                f"source {source_id!r} is not registered for data type {data_type!r}"
            )
        if use not in allowed_uses:
            raise SourceRegistryError(
                f"source {source_id!r} is not permitted for use {use.value!r}"
            )
        document_hash = payload.get("licence_document_sha256")
        review_reference = payload.get("review_reference")
        reviewer = payload.get("reviewed_by")
        reviewed_at = payload.get("reviewed_at")
        if not (
            isinstance(document_hash, str)
            and _SHA256.fullmatch(document_hash)
            and isinstance(review_reference, str)
            and review_reference
            and isinstance(reviewer, str)
            and reviewer
            and isinstance(reviewed_at, str)
        ):
            raise SourceRegistryError("stored permission lacks required licence review evidence")
        from datetime import datetime as _datetime
        reviewed_timestamp = _datetime.fromisoformat(reviewed_at)
        _require_aware("reviewed_at", reviewed_timestamp)
        if reviewed_timestamp > knowledge_cutoff:
            raise SourceRegistryError(
                "source permission review was not completed by the knowledge cutoff"
            )
        return SourceAuthorization(
            source_id=source_id,
            data_type=data_type,
            use=use,
            permission_status=status,
            revision_id=revision.revision_id,
            source_document_sha256=document_hash,
            review_reference=review_reference,
            reviewer=reviewer,
            reviewed_at=reviewed_timestamp,
            knowledge_cutoff=knowledge_cutoff,
            effective_at=effective_at,
        )

    def require(
        self,
        source_id: str,
        data_type: str,
        use: SourceUse,
        *,
        knowledge_cutoff: datetime,
        effective_at: datetime,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ) -> SourceAuthorization:
        return self.authorize(
            source_id,
            data_type,
            use,
            knowledge_cutoff=knowledge_cutoff,
            effective_at=effective_at,
            mode=mode,
        )
