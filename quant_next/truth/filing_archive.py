"""Forward-only exchange filing/document archive (Stage 1E).

Preserves raw PDF/XBRL/document bytes with SHA-256 provenance.
No LLM interpretation in Stage 1 — this is the raw source archive
that Stage 7 AI extraction will consume.

Historical filing timestamps are NOT guessed. If unavailable, the
record is marked availability_uncertain=True and excluded from strict
PIT experiments until verified.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, List, Dict
from dataclasses import dataclass
import logging

from quant_next.truth.providers.raw_archive import RawArchive

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FilingRecord:
    document_id: str
    exchange: str
    instrument_id: Optional[str]
    issuer_id: Optional[str]
    filing_category: str
    publication_timestamp: Optional[datetime]
    system_ingested_at: datetime
    source_url: Optional[str]
    document_format: str
    document_hash: str
    supersedes_document_id: Optional[str]
    parser_version: str
    storage_path: str
    availability_uncertain: bool = False

    def was_public_by(self, cutoff: datetime) -> bool:
        if self.publication_timestamp is None:
            return False
        return self.publication_timestamp <= cutoff


class FilingArchive:
    """Forward-only filing archive backed by RawArchive."""

    def __init__(self, base_dir: Path):
        self.raw = RawArchive(base_dir / "filings")
        self._index: Dict[str, FilingRecord] = {}

    def ingest_document(self, data: bytes, exchange: str, filing_category: str,
                        document_format: str = "pdf",
                        instrument_id: Optional[str] = None,
                        issuer_id: Optional[str] = None,
                        publication_timestamp: Optional[datetime] = None,
                        source_url: Optional[str] = None,
                        supersedes_document_id: Optional[str] = None,
                        parser_version: str = "1.0",
                        availability_uncertain: bool = False) -> FilingRecord:
        doc_hash = hashlib.sha256(data).hexdigest()
        doc_id = doc_hash[:32]

        if doc_id in self._index:
            return self._index[doc_id]

        original_name = f"{exchange}_{filing_category}_{doc_id}.{document_format}"
        raw_rec = self.raw.store(data, f"filing_{exchange}", original_name,
                                  license_tag="EXCHANGE_FILING",
                                  acquired_method="download")

        now = datetime.now(timezone.utc)
        record = FilingRecord(
            document_id=doc_id, exchange=exchange,
            instrument_id=instrument_id, issuer_id=issuer_id,
            filing_category=filing_category,
            publication_timestamp=publication_timestamp,
            system_ingested_at=now, source_url=source_url,
            document_format=document_format, document_hash=doc_hash,
            supersedes_document_id=supersedes_document_id,
            parser_version=parser_version, storage_path=raw_rec.storage_path,
            availability_uncertain=availability_uncertain)
        self._index[doc_id] = record
        logger.info("Filing archived: %s (%s, %d bytes)", doc_id, filing_category, len(data))
        return record

    def get_document(self, document_id: str) -> Optional[bytes]:
        rec = self._index.get(document_id)
        if rec is None:
            return None
        return Path(rec.storage_path).read_bytes()

    def get_record(self, document_id: str) -> Optional[FilingRecord]:
        return self._index.get(document_id)

    def query_by_issuer(self, issuer_id: str,
                        cutoff: Optional[datetime] = None) -> List[FilingRecord]:
        results = [r for r in self._index.values() if r.issuer_id == issuer_id]
        if cutoff is not None:
            results = [r for r in results if r.was_public_by(cutoff)]
        return sorted(results, key=lambda r: r.system_ingested_at)

    def query_by_category(self, category: str,
                          cutoff: Optional[datetime] = None) -> List[FilingRecord]:
        results = [r for r in self._index.values() if r.filing_category == category]
        if cutoff is not None:
            results = [r for r in results if r.was_public_by(cutoff)]
        return sorted(results, key=lambda r: r.system_ingested_at)
