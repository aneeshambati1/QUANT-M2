"""Bitemporal, source-attributed tax policy registry.

This module intentionally contains no default tax rates or legal conclusions.
Operators load effective-dated rules from primary legislation/authority
materials, record when those rules became public and when this system ingested
them, and select an explicit verification grade. The registry supports
historical "known as of" queries and fails closed on missing/under-verified
inputs.

It is a policy-data boundary, not a tax opinion or a substitute for legal review.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Iterable, Optional, Sequence, Tuple
import re


class TaxPolicyGrade(str, Enum):
    UNVERIFIED = "unverified"
    SOURCE_VERIFIED = "source_verified"
    PROFESSIONAL_REVIEWED = "professional_reviewed"

    @property
    def rank(self) -> int:
        return {
            TaxPolicyGrade.UNVERIFIED: 0,
            TaxPolicyGrade.SOURCE_VERIFIED: 1,
            TaxPolicyGrade.PROFESSIONAL_REVIEWED: 2,
        }[self]


class TaxPolicySourceKind(str, Enum):
    PRIMARY_LEGISLATION = "primary_legislation"
    TAX_AUTHORITY = "tax_authority"
    PROFESSIONAL_OPINION = "professional_opinion"
    SECONDARY_REFERENCE = "secondary_reference"
    OPERATOR_NOTE = "operator_note"


@dataclass(frozen=True)
class TaxPolicySource:
    field_name: str
    source_id: str
    locator: str
    kind: TaxPolicySourceKind
    publication_date: Optional[date] = None
    content_sha256: Optional[str] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("field_name", self.field_name),
            ("source_id", self.source_id),
            ("locator", self.locator),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"source {name} is required")
        if self.publication_date is not None and type(self.publication_date) is not date:
            raise TypeError("source publication_date must be a datetime.date or None")
        try:
            kind = TaxPolicySourceKind(self.kind)
        except (TypeError, ValueError) as exc:
            raise ValueError("source kind is invalid") from exc
        object.__setattr__(self, "kind", kind)
        if self.content_sha256 is not None:
            if not isinstance(self.content_sha256, str) or not re.fullmatch(
                r"[0-9a-fA-F]{64}", self.content_sha256
            ):
                raise ValueError("content_sha256 must be a 64-character hexadecimal SHA-256 digest")
            object.__setattr__(self, "content_sha256", self.content_sha256.lower())


@dataclass(frozen=True)
class TaxPolicy:
    """One immutable revision of a policy family over a legal effective range.

    effective_to is exclusive. Rates are decimal fractions (0.10 means 10%).
    A None value means the field is not populated; resolution with that field
    in required_fields will fail closed. Tax rules can vary by jurisdiction,
    asset class, and policy scope.
    """

    policy_id: str
    family_id: str
    revision_number: int
    jurisdiction: str
    asset_class: str
    policy_scope: str
    effective_from: date
    effective_to: Optional[date]
    public_available_at: datetime
    system_ingested_at: datetime
    grade: TaxPolicyGrade
    sources: Tuple[TaxPolicySource, ...]
    stcg_rate: Optional[Decimal] = None
    ltcg_rate: Optional[Decimal] = None
    ltcg_annual_exemption: Optional[Decimal] = None
    surcharge_cap_rate: Optional[Decimal] = None
    cess_rate: Optional[Decimal] = None
    long_term_holding_months: Optional[int] = None
    loss_carry_forward_years: Optional[int] = None
    stcl_offsets_stcg: Optional[bool] = None
    stcl_offsets_ltcg: Optional[bool] = None
    ltcl_offsets_ltcg: Optional[bool] = None
    ltcl_offsets_stcg: Optional[bool] = None
    professional_review_ref: Optional[str] = None

    RATE_FIELDS = (
        "stcg_rate",
        "ltcg_rate",
        "surcharge_cap_rate",
        "cess_rate",
    )
    AMOUNT_FIELDS = ("ltcg_annual_exemption",)
    OTHER_FIELDS = (
        "long_term_holding_months",
        "loss_carry_forward_years",
        "stcl_offsets_stcg",
        "stcl_offsets_ltcg",
        "ltcl_offsets_ltcg",
        "ltcl_offsets_stcg",
    )

    def __post_init__(self) -> None:
        for name in ("policy_id", "family_id", "jurisdiction", "asset_class", "policy_scope"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
            object.__setattr__(self, name, value.strip())
        if (
            isinstance(self.revision_number, bool)
            or not isinstance(self.revision_number, int)
            or self.revision_number < 1
        ):
            raise ValueError("revision_number must be a positive integer")
        if type(self.effective_from) is not date:
            raise TypeError("effective_from must be a datetime.date")
        if self.effective_to is not None and type(self.effective_to) is not date:
            raise TypeError("effective_to must be a datetime.date or None")
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be later than effective_from (exclusive)")
        for name in ("public_available_at", "system_ingested_at"):
            value = getattr(self, name)
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be a timezone-aware datetime")
        if self.system_ingested_at < self.public_available_at:
            raise ValueError("system_ingested_at cannot precede public_available_at")
        try:
            grade = TaxPolicyGrade(self.grade)
        except (TypeError, ValueError) as exc:
            raise ValueError("tax policy grade is invalid") from exc
        object.__setattr__(self, "grade", grade)
        if not isinstance(self.sources, tuple) or any(
            not isinstance(source, TaxPolicySource) for source in self.sources
        ):
            raise TypeError("sources must be a tuple of TaxPolicySource records")
        known_fields = set(self.RATE_FIELDS + self.AMOUNT_FIELDS + self.OTHER_FIELDS)
        for source in self.sources:
            if source.field_name not in known_fields:
                raise ValueError(f"source references unknown tax policy field {source.field_name!r}")
            if getattr(self, source.field_name) is None:
                raise ValueError(f"source references unpopulated tax policy field {source.field_name!r}")

        for name in self.RATE_FIELDS:
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or not Decimal("0") <= value <= Decimal("1")
            ):
                raise ValueError(f"{name} must be a finite Decimal in [0, 1]")
        for name in self.AMOUNT_FIELDS:
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, Decimal) or not value.is_finite() or value < 0
            ):
                raise ValueError(f"{name} must be a finite non-negative Decimal")
        if self.long_term_holding_months is not None and (
            isinstance(self.long_term_holding_months, bool)
            or not isinstance(self.long_term_holding_months, int)
            or self.long_term_holding_months < 1
        ):
            raise ValueError("long_term_holding_months must be a positive integer")
        if self.loss_carry_forward_years is not None and (
            isinstance(self.loss_carry_forward_years, bool)
            or not isinstance(self.loss_carry_forward_years, int)
            or self.loss_carry_forward_years < 0
        ):
            raise ValueError("loss_carry_forward_years must be a non-negative integer")
        for name in (
            "stcl_offsets_stcg", "stcl_offsets_ltcg",
            "ltcl_offsets_ltcg", "ltcl_offsets_stcg",
        ):
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise TypeError(f"{name} must be a boolean or None")
        if self.professional_review_ref is not None and (
            not isinstance(self.professional_review_ref, str)
            or not self.professional_review_ref.strip()
        ):
            raise ValueError("professional_review_ref must be a non-empty string or None")

        populated = {
            name for name in self.RATE_FIELDS + self.AMOUNT_FIELDS + self.OTHER_FIELDS
            if getattr(self, name) is not None
        }
        source_fields = {source.field_name for source in self.sources}
        if self.grade.rank >= TaxPolicyGrade.SOURCE_VERIFIED.rank:
            missing_sources = populated - source_fields
            if missing_sources:
                raise ValueError(
                    "source-verified policy fields lack source references: "
                    + ", ".join(sorted(missing_sources))
                )
            sources_by_field = {
                name: [source for source in self.sources if source.field_name == name]
                for name in populated
            }
            non_primary = [
                name for name, refs in sources_by_field.items()
                if not any(
                    source.kind in {
                        TaxPolicySourceKind.PRIMARY_LEGISLATION,
                        TaxPolicySourceKind.TAX_AUTHORITY,
                    }
                    and source.content_sha256 is not None
                    for source in refs
                )
            ]
            if non_primary:
                raise ValueError(
                    "source-verified fields require a primary legislation or tax-authority "
                    "reference with a SHA-256 content hash: "
                    + ", ".join(sorted(non_primary))
                )
        if (
            self.grade is TaxPolicyGrade.PROFESSIONAL_REVIEWED
            and not (self.professional_review_ref or "").strip()
        ):
            raise ValueError("professional-reviewed policy requires professional_review_ref")

    def is_effective_on(self, day: date) -> bool:
        return self.effective_from <= day and (
            self.effective_to is None or day < self.effective_to
        )

    def require_complete(
        self,
        required_fields: Sequence[str],
        minimum_grade: TaxPolicyGrade = TaxPolicyGrade.SOURCE_VERIFIED,
    ) -> "TaxPolicy":
        if self.grade.rank < TaxPolicyGrade(minimum_grade).rank:
            raise TaxPolicyUnavailable(
                f"policy grade {self.grade.value} is below required "
                f"{TaxPolicyGrade(minimum_grade).value}"
            )
        missing = [
            name for name in required_fields
            if name not in self.RATE_FIELDS + self.AMOUNT_FIELDS + self.OTHER_FIELDS
            or getattr(self, name) is None
        ]
        if missing:
            raise TaxPolicyUnavailable(
                "tax policy is missing required fields: " + ", ".join(missing)
            )
        return self

    def as_metadata(self) -> dict:
        return {
            "policy_id": self.policy_id,
            "family_id": self.family_id,
            "revision_number": self.revision_number,
            "jurisdiction": self.jurisdiction,
            "asset_class": self.asset_class,
            "policy_scope": self.policy_scope,
            "effective_from": self.effective_from.isoformat(),
            "effective_to": self.effective_to.isoformat() if self.effective_to else None,
            "public_available_at": self.public_available_at.isoformat(),
            "system_ingested_at": self.system_ingested_at.isoformat(),
            "grade": self.grade.value,
            "professional_review_ref": self.professional_review_ref,
            "sources": [
                {
                    "field_name": source.field_name,
                    "source_id": source.source_id,
                    "locator": source.locator,
                    "kind": source.kind.value,
                    "content_sha256": source.content_sha256,
                    "publication_date": (
                        source.publication_date.isoformat()
                        if source.publication_date else None
                    ),
                }
                for source in self.sources
            ],
        }

    def to_payload(self) -> dict:
        """Serialize all rule parameters for immutable durable storage."""
        payload = self.as_metadata()
        for name in self.RATE_FIELDS + self.AMOUNT_FIELDS:
            value = getattr(self, name)
            payload[name] = str(value) if value is not None else None
        for name in self.OTHER_FIELDS:
            payload[name] = getattr(self, name)
        return payload

    @classmethod
    def from_payload(cls, payload: dict) -> "TaxPolicy":
        """Reconstruct and revalidate a stored policy payload without coercion."""
        if not isinstance(payload, dict):
            raise TypeError("tax policy payload must be a dictionary")

        def required_string(name: str) -> str:
            value = payload.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"stored tax policy {name} must be a non-empty string")
            return value

        def parse_date(name: str, *, optional: bool = False):
            raw = payload.get(name)
            if optional and raw is None:
                return None
            if not isinstance(raw, str):
                raise ValueError(f"stored tax policy {name} must be an ISO date string")
            try:
                return date.fromisoformat(raw)
            except ValueError as exc:
                raise ValueError(f"stored tax policy {name} is not a valid ISO date") from exc

        def parse_datetime(name: str) -> datetime:
            raw = payload.get(name)
            if not isinstance(raw, str):
                raise ValueError(f"stored tax policy {name} must be an ISO timestamp string")
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"stored tax policy {name} is not a valid ISO timestamp") from exc

        revision = payload.get("revision_number")
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise ValueError("stored tax policy revision_number must be an integer")

        decimal_fields = cls.RATE_FIELDS + cls.AMOUNT_FIELDS
        values = {}
        for name in decimal_fields:
            raw = payload.get(name)
            if raw is None:
                values[name] = None
                continue
            if not isinstance(raw, str):
                raise ValueError(f"stored tax policy {name} must be a decimal string")
            try:
                values[name] = Decimal(raw)
            except Exception as exc:
                raise ValueError(f"stored tax policy {name} is not a valid Decimal") from exc

        for name in ("long_term_holding_months", "loss_carry_forward_years"):
            raw = payload.get(name)
            if raw is not None and (isinstance(raw, bool) or not isinstance(raw, int)):
                raise ValueError(f"stored tax policy {name} must be an integer or None")
        for name in (
            "stcl_offsets_stcg", "stcl_offsets_ltcg",
            "ltcl_offsets_ltcg", "ltcl_offsets_stcg",
        ):
            raw = payload.get(name)
            if raw is not None and not isinstance(raw, bool):
                raise ValueError(f"stored tax policy {name} must be a boolean or None")

        raw_sources = payload.get("sources", ())
        if not isinstance(raw_sources, (list, tuple)):
            raise TypeError("stored tax policy sources must be a list or tuple")
        source_records = []
        for index, item in enumerate(raw_sources):
            if not isinstance(item, dict):
                raise TypeError(f"stored tax policy sources[{index}] must be a dictionary")
            source_records.append(TaxPolicySource(
                field_name=item.get("field_name"),
                source_id=item.get("source_id"),
                locator=item.get("locator"),
                kind=item.get("kind"),
                content_sha256=item.get("content_sha256"),
                publication_date=(
                    parse_date_value
                    if False else None
                ),
            ))
        # Parse source dates separately so missing publication dates remain None.
        source_records = tuple(
            TaxPolicySource(
                field_name=item.get("field_name"),
                source_id=item.get("source_id"),
                locator=item.get("locator"),
                kind=item.get("kind"),
                content_sha256=item.get("content_sha256"),
                publication_date=(
                    date.fromisoformat(item["publication_date"])
                    if isinstance(item.get("publication_date"), str)
                    else None if item.get("publication_date") is None
                    else (_ for _ in ()).throw(ValueError(
                        f"stored tax policy sources[{index}].publication_date must be an ISO date string or None"
                    ))
                ),
            )
            for index, item in enumerate(raw_sources)
        )
        return cls(
            policy_id=required_string("policy_id"),
            family_id=required_string("family_id"),
            revision_number=revision,
            jurisdiction=required_string("jurisdiction"),
            asset_class=required_string("asset_class"),
            policy_scope=required_string("policy_scope"),
            effective_from=parse_date("effective_from"),
            effective_to=parse_date("effective_to", optional=True),
            public_available_at=parse_datetime("public_available_at"),
            system_ingested_at=parse_datetime("system_ingested_at"),
            grade=payload.get("grade"),
            sources=source_records,
            professional_review_ref=payload.get("professional_review_ref"),
            **values,
            **{name: payload.get(name) for name in cls.OTHER_FIELDS},
        )


class TaxPolicyUnavailable(RuntimeError):
    """Raised when no sufficiently trusted policy exists for a transaction."""


class TaxPolicyAmbiguous(RuntimeError):
    """Raised when equally ranked policy revisions are visible at one cutoff."""


class TaxPolicyRegistry:
    """Append-only registry with effective-time and knowledge-time selection.

    An optional persistent store retains immutable revisions across restarts.
    The registry applies the same deterministic bitemporal selection whether
    backed by memory fixtures or the canonical PIT DuckDB store.
    """

    def __init__(
        self,
        policies: Iterable[TaxPolicy] = (),
        store=None,
    ) -> None:
        self._policies: list[TaxPolicy] = []
        self._policy_ids: set[str] = set()
        self.store = store
        if store is not None:
            if not hasattr(store, "list_tax_policy_revisions") or not hasattr(store, "append_tax_policy_revision"):
                raise TypeError("store must support immutable tax policy revision storage")
            for payload in store.list_tax_policy_revisions():
                self._add_in_memory(TaxPolicy.from_payload(payload))
        for policy in policies:
            self.register(policy)

    def _add_in_memory(self, policy: TaxPolicy) -> None:
        if policy.policy_id in self._policy_ids:
            raise ValueError(f"duplicate tax policy ID: {policy.policy_id}")
        family_revisions = [
            item.revision_number for item in self._policies
            if item.family_id == policy.family_id
        ]
        if family_revisions and policy.revision_number <= max(family_revisions):
            raise ValueError("new policy revision_number must increase within its family")
        self._policies.append(policy)
        self._policy_ids.add(policy.policy_id)

    def register(self, policy: TaxPolicy) -> None:
        if not isinstance(policy, TaxPolicy):
            raise TypeError("policy must be a TaxPolicy")
        if policy.policy_id in self._policy_ids:
            raise ValueError(f"duplicate tax policy ID: {policy.policy_id}")
        family_revisions = [
            item.revision_number for item in self._policies
            if item.family_id == policy.family_id
        ]
        if family_revisions and policy.revision_number <= max(family_revisions):
            raise ValueError("new policy revision_number must increase within its family")
        if self.store is not None:
            self.store.append_tax_policy_revision(policy.to_payload())
        self._add_in_memory(policy)

    def resolve(
        self,
        jurisdiction: str,
        asset_class: str,
        policy_scope: str,
        transfer_date: date,
        knowledge_cutoff: datetime,
        required_fields: Sequence[str],
        minimum_grade: TaxPolicyGrade = TaxPolicyGrade.SOURCE_VERIFIED,
    ) -> TaxPolicy:
        if (
            not isinstance(knowledge_cutoff, datetime)
            or knowledge_cutoff.tzinfo is None
            or knowledge_cutoff.utcoffset() is None
        ):
            raise ValueError("knowledge_cutoff must be a timezone-aware datetime")
        if type(transfer_date) is not date:
            raise TypeError("transfer_date must be a datetime.date")
        for name, value in (
            ("jurisdiction", jurisdiction),
            ("asset_class", asset_class),
            ("policy_scope", policy_scope),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(required_fields, (tuple, list)) or not required_fields:
            raise ValueError("required_fields must be a non-empty sequence")
        if any(not isinstance(field, str) or not field.strip() for field in required_fields):
            raise ValueError("required_fields must contain non-empty strings")
        try:
            selected_minimum_grade = TaxPolicyGrade(minimum_grade)
        except (TypeError, ValueError) as exc:
            raise ValueError("minimum_grade is invalid") from exc

        cutoff_utc = knowledge_cutoff.astimezone(timezone.utc)
        candidates = [
            policy for policy in self._policies
            if policy.jurisdiction.casefold() == jurisdiction.casefold()
            and policy.asset_class.casefold() == asset_class.casefold()
            and policy.policy_scope.casefold() == policy_scope.casefold()
            and policy.is_effective_on(transfer_date)
            and policy.public_available_at <= cutoff_utc
            and policy.system_ingested_at <= cutoff_utc
        ]
        if not candidates:
            raise TaxPolicyUnavailable(
                "no tax policy is effective for the transaction and knowable "
                "by the requested cutoff"
            )
        matching_families = {policy.family_id for policy in candidates}
        if len(matching_families) > 1:
            raise TaxPolicyAmbiguous(
                "multiple tax policy families match the same jurisdiction, "
                "asset class, scope, effective date and knowledge cutoff"
            )

        highest_revision = max(policy.revision_number for policy in candidates)
        newest = [
            policy for policy in candidates
            if policy.revision_number == highest_revision
        ]
        if len(newest) != 1:
            raise TaxPolicyAmbiguous(
                "multiple equally ranked tax policy revisions match this transaction"
            )
        return newest[0].require_complete(required_fields, selected_minimum_grade)
