"""Tests for point-in-time source-span verification of advisory AI claims."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from quant_next.intelligence.evidence_verification import (
    ClaimEvidenceSpan,
    EvidenceDocument,
    EvidenceVerificationError,
    SourceGrade,
    verify_claim_evidence,
)


UTC = timezone.utc
TEXT = "Exchange filing: company reports a new order worth INR 500 crore."


def _document(**overrides):
    values = dict(
        document_id="doc-1",
        source_id="exchange:filing-1",
        text=TEXT,
        source_sha256=sha256(TEXT.encode()).hexdigest(),
        grade=SourceGrade.EXCHANGE_OR_REGULATOR,
        public_available_at=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
        system_ingested_at=datetime(2026, 12, 17, 9, 5, tzinfo=UTC),
    )
    values.update(overrides)
    return EvidenceDocument(**values)


def _span(document=None, quote=None):
    document = document or _document()
    quote = quote or "company reports a new order worth INR 500 crore"
    start = document.text.index(quote)
    return ClaimEvidenceSpan(
        document_id=document.document_id,
        source_sha256=document.source_sha256,
        start_char=start,
        end_char=start + len(quote),
        exact_quote=quote,
    )


def test_exact_source_span_is_verified_but_not_fact_checked_or_trade_eligible():
    document = _document()
    result = verify_claim_evidence(
        "claim-1",
        "Company announced a material order win.",
        (_span(document),),
        {document.document_id: document},
        decision_cutoff=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
    )

    assert result.source_ids == ("exchange:filing-1",)
    assert result.verification_status == "QUOTE_MATCHED_NOT_FACT_CHECKED"
    assert result.trading_eligible is False
    assert len(result.evidence_sha256) == 64


@pytest.mark.parametrize("clock", ["public_available_at", "system_ingested_at"])
def test_future_or_late_ingested_source_is_rejected(clock):
    cutoff = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    document = _document(**{
        clock: cutoff + timedelta(seconds=1),
    })
    with pytest.raises(EvidenceVerificationError, match="not knowable"):
        verify_claim_evidence(
            "claim-2", "Claim text", (_span(document),),
            {document.document_id: document}, decision_cutoff=cutoff,
        )


def test_exact_character_offsets_and_archived_hash_are_required():
    document = _document()
    correct = _span(document)
    wrong = ClaimEvidenceSpan(
        document_id=correct.document_id,
        source_sha256=correct.source_sha256,
        start_char=correct.start_char,
        end_char=correct.end_char,
        exact_quote="This quote is not in the filing",
    )
    with pytest.raises(EvidenceVerificationError, match="exact source"):
        verify_claim_evidence(
            "claim-3", "Claim text", (wrong,),
            {document.document_id: document},
            decision_cutoff=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        )

    with pytest.raises(EvidenceVerificationError, match="does not match"):
        EvidenceDocument(
            document_id="bad-doc",
            source_id="source",
            text=TEXT,
            source_sha256="0" * 64,
            grade=SourceGrade.PRIMARY_OFFICIAL,
            public_available_at=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
            system_ingested_at=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
        )


def test_secondary_or_unverified_sources_cannot_satisfy_higher_grade_gate():
    document = _document(grade=SourceGrade.SECONDARY)
    with pytest.raises(EvidenceVerificationError, match="below the required"):
        verify_claim_evidence(
            "claim-4", "Claim text", (_span(document),),
            {document.document_id: document},
            decision_cutoff=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
            minimum_source_grade=SourceGrade.COMPANY_DISCLOSURE,
        )


def test_empty_duplicate_or_missing_source_spans_are_rejected():
    document = _document()
    with pytest.raises(EvidenceVerificationError, match="at least one"):
        verify_claim_evidence(
            "claim-5", "Claim text", (),
            {document.document_id: document},
            decision_cutoff=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        )
    span = _span(document)
    with pytest.raises(EvidenceVerificationError, match="duplicate"):
        verify_claim_evidence(
            "claim-5", "Claim text", (span, span),
            {document.document_id: document},
            decision_cutoff=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        )
    with pytest.raises(EvidenceVerificationError, match="unavailable"):
        verify_claim_evidence(
            "claim-5", "Claim text", (span,), {},
            decision_cutoff=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        )


def test_document_requires_timezone_aware_public_and_ingestion_times():
    with pytest.raises(ValueError, match="public_available_at"):
        _document(public_available_at=datetime(2026, 12, 17, 9, 0))
    with pytest.raises(ValueError, match="system_ingested_at"):
        _document(system_ingested_at=datetime(2026, 12, 17, 9, 0))
