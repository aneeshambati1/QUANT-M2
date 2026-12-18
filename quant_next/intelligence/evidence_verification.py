"""PIT source-span verification for advisory AI claims.

A successful result proves only that supplied quoted text exactly matches a
source document whose publication and ingestion clocks are before the decision
cutoff. It does not prove the quoted statement is true or permit trading.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Iterable, Mapping


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class EvidenceVerificationError(ValueError):
    """Raised when source provenance or source-span evidence is invalid."""


class SourceGrade(IntEnum):
    UNVERIFIED = 0
    SECONDARY = 1
    COMPANY_DISCLOSURE = 2
    EXCHANGE_OR_REGULATOR = 3
    PRIMARY_OFFICIAL = 4


@dataclass(frozen=True)
class EvidenceDocument:
    document_id: str
    source_id: str
    text: str
    source_sha256: str
    grade: SourceGrade
    public_available_at: datetime
    system_ingested_at: datetime

    def __post_init__(self) -> None:
        for name, value in (
            ("document_id", self.document_id),
            ("source_id", self.source_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("source text must be a non-empty string")
        if not isinstance(self.grade, SourceGrade):
            raise TypeError("grade must be a SourceGrade")
        for name, value in (
            ("public_available_at", self.public_available_at),
            ("system_ingested_at", self.system_ingested_at),
        ):
            if (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise ValueError(f"{name} must be timezone-aware")
        actual_hash = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        if not isinstance(self.source_sha256, str) or not _SHA256.fullmatch(self.source_sha256):
            raise ValueError("source_sha256 must be a lowercase SHA-256 digest")
        if actual_hash != self.source_sha256:
            raise EvidenceVerificationError("source_sha256 does not match the exact source text")


@dataclass(frozen=True)
class ClaimEvidenceSpan:
    document_id: str
    source_sha256: str
    start_char: int
    end_char: int
    exact_quote: str

    def __post_init__(self) -> None:
        if not isinstance(self.document_id, str) or not self.document_id.strip():
            raise ValueError("span document_id is required")
        if not isinstance(self.source_sha256, str) or not _SHA256.fullmatch(self.source_sha256):
            raise ValueError("span source_sha256 must be a lowercase SHA-256 digest")
        for name, value in (("start_char", self.start_char), ("end_char", self.end_char)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.end_char <= self.start_char:
            raise ValueError("span end_char must be greater than start_char")
        if not isinstance(self.exact_quote, str) or not self.exact_quote.strip():
            raise ValueError("exact_quote must be non-empty")


@dataclass(frozen=True)
class VerifiedClaimEvidence:
    claim_id: str
    claim_text: str
    decision_cutoff: datetime
    evidence_spans: tuple[ClaimEvidenceSpan, ...]
    source_ids: tuple[str, ...]
    minimum_source_grade: SourceGrade
    evidence_sha256: str
    verification_status: str = "QUOTE_MATCHED_NOT_FACT_CHECKED"
    trading_eligible: bool = False


def verify_claim_evidence(
    claim_id: str,
    claim_text: str,
    spans: Iterable[ClaimEvidenceSpan],
    documents: Mapping[str, EvidenceDocument],
    *,
    decision_cutoff: datetime,
    minimum_source_grade: SourceGrade = SourceGrade.COMPANY_DISCLOSURE,
) -> VerifiedClaimEvidence:
    """Verify exact quote spans, source hashes, grade and both PIT clocks."""
    if not isinstance(claim_id, str) or not claim_id.strip():
        raise ValueError("claim_id is required")
    if not isinstance(claim_text, str) or not claim_text.strip():
        raise ValueError("claim_text is required")
    if (
        not isinstance(decision_cutoff, datetime)
        or decision_cutoff.tzinfo is None
        or decision_cutoff.utcoffset() is None
    ):
        raise ValueError("decision_cutoff must be timezone-aware")
    if not isinstance(minimum_source_grade, SourceGrade):
        raise TypeError("minimum_source_grade must be a SourceGrade")
    if not isinstance(documents, Mapping):
        raise TypeError("documents must be a mapping keyed by document_id")

    evidence = tuple(spans)
    if not evidence:
        raise EvidenceVerificationError("at least one source span is required")
    if any(not isinstance(span, ClaimEvidenceSpan) for span in evidence):
        raise TypeError("spans must contain ClaimEvidenceSpan values")

    seen: set[tuple[str, int, int]] = set()
    source_ids: set[str] = set()
    canonical_spans: list[dict[str, object]] = []
    for span in evidence:
        key = (span.document_id, span.start_char, span.end_char)
        if key in seen:
            raise EvidenceVerificationError("duplicate evidence span is not allowed")
        seen.add(key)
        document = documents.get(span.document_id)
        if not isinstance(document, EvidenceDocument):
            raise EvidenceVerificationError(
                f"source document {span.document_id!r} is unavailable"
            )
        if document.source_sha256 != span.source_sha256:
            raise EvidenceVerificationError("span source hash does not match the archived document")
        if span.end_char > len(document.text):
            raise EvidenceVerificationError("source span extends beyond the archived document")
        actual_quote = document.text[span.start_char:span.end_char]
        if actual_quote != span.exact_quote:
            raise EvidenceVerificationError("quoted text does not match the exact source character span")
        if document.grade < minimum_source_grade:
            raise EvidenceVerificationError(
                f"source {document.source_id!r} is below the required evidence grade"
            )
        if (
            document.public_available_at > decision_cutoff
            or document.system_ingested_at > decision_cutoff
        ):
            raise EvidenceVerificationError(
                f"source {document.source_id!r} was not knowable at the decision cutoff"
            )
        source_ids.add(document.source_id)
        canonical_spans.append({
            "document_id": document.document_id,
            "source_id": document.source_id,
            "source_sha256": document.source_sha256,
            "start_char": span.start_char,
            "end_char": span.end_char,
            "quote_sha256": hashlib.sha256(
                span.exact_quote.encode("utf-8")
            ).hexdigest(),
            "grade": document.grade.name,
            "public_available_at": document.public_available_at.isoformat(),
            "system_ingested_at": document.system_ingested_at.isoformat(),
        })

    canonical = {
        "claim_id": claim_id,
        "claim_text": claim_text,
        "decision_cutoff": decision_cutoff.isoformat(),
        "minimum_source_grade": minimum_source_grade.name,
        "spans": canonical_spans,
    }
    import json
    evidence_hash = hashlib.sha256(json.dumps(
        canonical, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return VerifiedClaimEvidence(
        claim_id=claim_id,
        claim_text=claim_text,
        decision_cutoff=decision_cutoff,
        evidence_spans=evidence,
        source_ids=tuple(sorted(source_ids)),
        minimum_source_grade=minimum_source_grade,
        evidence_sha256=evidence_hash,
    )
