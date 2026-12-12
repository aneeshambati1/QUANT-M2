"""Immutable raw-file archive with SHA-256 provenance (Stage 1B/1D).

Every exchange/vendor file is stored exactly once by content hash.
Files are never overwritten. Metadata tracks source, dates, parser version,
and licence. Re-ingestion of identical bytes is idempotent.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional
from dataclasses import dataclass
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RawFileRecord:
    file_hash: str
    source_id: str
    original_name: str
    byte_length: int
    requested_date: Optional[date]
    internal_date: Optional[date]
    http_status: Optional[int]
    parser_version: str
    schema_version: str
    license_tag: str
    acquired_method: str
    ingested_at: datetime
    storage_path: str
    supersedes_hash: Optional[str] = None


class RawArchive:
    """Append-only raw file store on disk."""

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir) / "raw"
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def store(self, data: bytes, source_id: str, original_name: str,
              requested_date: Optional[date] = None,
              internal_date: Optional[date] = None,
              http_status: Optional[int] = None,
              parser_version: str = "1.0",
              schema_version: str = "1.0",
              license_tag: str = "UNVERIFIED",
              acquired_method: str = "local",
              supersedes_hash: Optional[str] = None) -> RawFileRecord:
        h = hashlib.sha256(data).hexdigest()
        dest = self.base_dir / source_id / h
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_bytes(data)
        now = datetime.now(timezone.utc)
        rec = RawFileRecord(
            file_hash=h, source_id=source_id, original_name=original_name,
            byte_length=len(data), requested_date=requested_date,
            internal_date=internal_date, http_status=http_status,
            parser_version=parser_version, schema_version=schema_version,
            license_tag=license_tag, acquired_method=acquired_method,
            ingested_at=now, storage_path=str(dest),
            supersedes_hash=supersedes_hash)
        logger.info("Raw file stored: %s (%d bytes, %s)", h[:12], len(data), original_name)
        return rec

    def read(self, file_hash: str, source_id: str = "") -> bytes:
        if source_id:
            p = self.base_dir / source_id / file_hash
        else:
            matches = list(self.base_dir.rglob(file_hash))
            if not matches:
                raise KeyError(file_hash)
            p = matches[0]
        return p.read_bytes()

    def exists(self, file_hash: str, source_id: str = "") -> bool:
        if source_id:
            return (self.base_dir / source_id / file_hash).exists()
        return any(self.base_dir.rglob(file_hash))

    @staticmethod
    def compute_hash(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()
