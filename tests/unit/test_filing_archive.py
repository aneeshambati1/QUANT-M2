"""Tests for FilingArchive (Stage 1E)."""
import pytest
from datetime import datetime, timezone
from quant_next.truth.filing_archive import FilingArchive


def dt(y, m, d, h=18):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


class TestFilingArchive:
    def test_ingest_and_retrieve(self, tmp_path):
        fa = FilingArchive(tmp_path)
        data = b"%PDF-1.4 fake annual report content"
        rec = fa.ingest_document(data, "NSE", "ANNUAL_REPORT", "pdf",
                                  issuer_id="ISS1", publication_timestamp=dt(2024,5,15))
        assert rec.document_hash
        assert fa.get_document(rec.document_id) == data
        assert rec.was_public_by(dt(2024,6,1))
        assert not rec.was_public_by(dt(2024,5,1))

    def test_idempotent_ingest(self, tmp_path):
        fa = FilingArchive(tmp_path)
        data = b"same filing"
        r1 = fa.ingest_document(data, "NSE", "RESULTS", issuer_id="I1")
        r2 = fa.ingest_document(data, "NSE", "RESULTS", issuer_id="I1")
        assert r1.document_id == r2.document_id

    def test_query_by_issuer(self, tmp_path):
        fa = FilingArchive(tmp_path)
        fa.ingest_document(b"a", "NSE", "RESULTS", issuer_id="I1", publication_timestamp=dt(2024,1,1))
        fa.ingest_document(b"b", "NSE", "ANNUAL_REPORT", issuer_id="I1", publication_timestamp=dt(2024,5,1))
        fa.ingest_document(b"c", "NSE", "RESULTS", issuer_id="I2", publication_timestamp=dt(2024,3,1))
        filings = fa.query_by_issuer("I1")
        assert len(filings) == 2
        assert all(f.issuer_id == "I1" for f in filings)

    def test_query_with_cutoff(self, tmp_path):
        fa = FilingArchive(tmp_path)
        fa.ingest_document(b"a", "NSE", "RESULTS", issuer_id="I1", publication_timestamp=dt(2024,1,1))
        fa.ingest_document(b"b", "NSE", "RESULTS", issuer_id="I1", publication_timestamp=dt(2024,6,1))
        filings = fa.query_by_issuer("I1", cutoff=dt(2024,3,1))
        assert len(filings) == 1

    def test_availability_uncertain_flag(self, tmp_path):
        fa = FilingArchive(tmp_path)
        rec = fa.ingest_document(b"x", "NSE", "UNKNOWN", availability_uncertain=True)
        assert rec.availability_uncertain
        assert not rec.was_public_by(dt(2099,1,1))

    def test_query_by_category(self, tmp_path):
        fa = FilingArchive(tmp_path)
        fa.ingest_document(b"a", "NSE", "RESULTS", issuer_id="I1", publication_timestamp=dt(2024,1,1))
        fa.ingest_document(b"b", "BSE", "RESULTS", issuer_id="I2", publication_timestamp=dt(2024,2,1))
        fa.ingest_document(b"c", "NSE", "SHAREHOLDING", issuer_id="I1", publication_timestamp=dt(2024,3,1))
        results = fa.query_by_category("RESULTS")
        assert len(results) == 2
