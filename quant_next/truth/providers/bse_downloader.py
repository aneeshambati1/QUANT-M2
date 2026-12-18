"""BSE UDiFF equity bhavcopy downloader.

Downloads only explicitly supplied BSE exchange sessions from the public
BSE equity bhavcopy archive. Original response bytes are retained in a
content-addressed archive; extracted/current CSV bytes are written atomically.
This module does not register permissions or make legal-use determinations.
"""
from __future__ import annotations

import csv
import hashlib
import io
import logging
import math
import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional
from urllib.error import HTTPError
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

BSE_UDIFF_BASE = "https://www.bseindia.com/download/BhavCopy/Equity"
DEFAULT_DELAY_SEC = 1.5
MAX_RETRIES = 3


@dataclass(frozen=True)
class BSEDownloadResult:
    trade_date: date
    status: str
    file_path: Optional[str]
    bytes_downloaded: int
    error: str = ""
    archive_path: Optional[str] = None
    archive_sha256: Optional[str] = None
    csv_sha256: Optional[str] = None
    row_count: int = 0


@dataclass
class BSEDownloadReport:
    requested: int
    downloaded: int
    failed: int
    skipped_existing: int
    results: List[BSEDownloadResult] = field(default_factory=list)
    failed_dates: List[date] = field(default_factory=list)

    def summary(self) -> Dict:
        return {
            "requested": self.requested,
            "downloaded": self.downloaded,
            "failed": self.failed,
            "skipped_existing": self.skipped_existing,
            "failed_dates": [day.isoformat() for day in self.failed_dates[:20]],
        }


class BSEUDiffArchiveDownloader:
    """Download current BSE UDiFF equity bhavcopy files for explicit sessions."""

    def __init__(
        self,
        dest_dir: Path,
        delay_sec: float = DEFAULT_DELAY_SEC,
        max_retries: int = MAX_RETRIES,
        timeout_sec: int = 30,
    ) -> None:
        if isinstance(delay_sec, bool) or not isinstance(delay_sec, (int, float)):
            raise TypeError("delay_sec must be a finite non-negative number")
        if not math.isfinite(delay_sec) or delay_sec < 0:
            raise ValueError("delay_sec must be a finite non-negative number")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 1:
            raise ValueError("max_retries must be a positive integer")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, int) or timeout_sec < 1:
            raise ValueError("timeout_sec must be a positive integer")
        self._dest = Path(dest_dir)
        self._dest.mkdir(parents=True, exist_ok=True)
        self._delay = float(delay_sec)
        self._max_retries = max_retries
        self._timeout = timeout_sec

    @staticmethod
    def _filename(trade_date: date) -> str:
        if type(trade_date) is not date:
            raise TypeError("trade_date must be datetime.date")
        return f"BhavCopy_BSE_CM_0_0_0_{trade_date:%Y%m%d}_F_0000.CSV"

    @classmethod
    def _candidate_url(cls, trade_date: date) -> str:
        return f"{BSE_UDIFF_BASE}/{cls._filename(trade_date)}"

    @staticmethod
    def _validate_csv_payload(data: bytes, expected_date: Optional[date] = None) -> int:
        """Validate UDiFF headers, data rows and their internal trading date."""
        if not data:
            raise ValueError("download response is empty")
        try:
            decoded = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("download response is not UTF-8 CSV data") from exc
        prefix = decoded.lstrip()[:256].lower()
        if prefix.startswith(("<!doctype html", "<html", "<?xml", "{")):
            raise ValueError("download response is an HTML/JSON/XML error page, not a CSV")

        try:
            reader = csv.DictReader(io.StringIO(decoded))
            if not reader.fieldnames:
                raise ValueError("BSE UDiFF response has no CSV header")
            columns = {str(name).strip().upper() for name in reader.fieldnames if name}
            required = {
                "TRADDT",
                "ISIN",
                "TCKRSYMB",
                "SCTYSRS",
                "OPNPRIC",
                "HGHPRIC",
                "LWPRIC",
                "CLSPRIC",
                "TTLTRADGVOL",
                "TTLTRFVAL",
                "TTLNBOFTXSEXCTD",
            }
            missing = sorted(required - columns)
            if missing:
                raise ValueError(
                    "BSE UDiFF CSV is missing required columns: " + ", ".join(missing)
                )
            count = 0
            observed_dates = set()
            for row_number, row in enumerate(reader, start=2):
                if not row or not any((value or "").strip() for value in row.values()):
                    continue
                # Header validation is case-insensitive; date extraction
                # must use the same normalization or an otherwise valid
                # uppercase/lowercase UDiFF header is rejected inconsistently.
                normalized_row = {
                    str(key).strip().upper(): (value or "").strip()
                    for key, value in row.items()
                    if key is not None
                }
                raw_date = normalized_row.get("TRADDT", "")
                try:
                    observed_dates.add(date.fromisoformat(raw_date))
                except ValueError as exc:
                    raise ValueError(
                        f"invalid TradDt at CSV row {row_number}: {raw_date!r}"
                    ) from exc
                count += 1
        except csv.Error as exc:
            raise ValueError(f"BSE UDiFF CSV is malformed: {exc}") from exc

        if count == 0:
            raise ValueError("BSE UDiFF CSV contains no data rows")
        if len(observed_dates) != 1:
            raise ValueError(
                "BSE UDiFF CSV contains mixed or missing internal trading dates"
            )
        internal_date = next(iter(observed_dates))
        if expected_date is not None and internal_date != expected_date:
            raise ValueError(
                f"BSE UDiFF internal date {internal_date} does not match requested date {expected_date}"
            )
        return count

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def _archive_path(self, filename: str, data: bytes) -> Path:
        """Retain every distinct downloaded payload; corrections never overwrite."""
        archive_dir = self._dest / "archives"
        archive_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(data).hexdigest()
        target = archive_dir / f"{digest}_{Path(filename).stem}.raw"
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise RuntimeError("content-addressed archive path contains different bytes")
        else:
            self._atomic_write(target, data)
        return target

    def _fetch(self, url: str) -> bytes:
        request = Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
                ),
                "Accept": "text/csv,text/plain,*/*",
                "Referer": "https://www.bseindia.com/",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urlopen(request, timeout=self._timeout) as response:
            return response.read()

    def _find_existing(self, trade_date: date) -> Optional[Path]:
        candidate = self._dest / self._filename(trade_date)
        if not candidate.is_file():
            return None
        try:
            self._validate_csv_payload(candidate.read_bytes(), trade_date)
        except (OSError, ValueError):
            return None
        return candidate

    def download_day(self, trade_date: date) -> BSEDownloadResult:
        existing = self._find_existing(trade_date)
        if existing is not None:
            data = existing.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            return BSEDownloadResult(
                trade_date,
                "skipped_exists",
                str(existing),
                0,
                csv_sha256=digest,
                row_count=self._validate_csv_payload(data, trade_date),
            )

        filename = self._filename(trade_date)
        url = self._candidate_url(trade_date)
        last_error = ""
        for attempt in range(self._max_retries):
            try:
                data = self._fetch(url)
                row_count = self._validate_csv_payload(data, trade_date)
                archive_path = self._archive_path(filename, data)
                output_path = self._dest / filename
                self._atomic_write(output_path, data)
                digest = hashlib.sha256(data).hexdigest()
                return BSEDownloadResult(
                    trade_date,
                    "downloaded",
                    str(output_path),
                    len(data),
                    archive_path=str(archive_path),
                    archive_sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                    csv_sha256=digest,
                    row_count=row_count,
                )
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if isinstance(exc, HTTPError) and exc.code in (403, 404):
                    break
                if "403" in last_error or "404" in last_error:
                    break
                if attempt + 1 < self._max_retries:
                    time.sleep(self._delay * (attempt + 1))
        return BSEDownloadResult(trade_date, "failed", None, 0, last_error)

    def download_sessions(self, sessions) -> BSEDownloadReport:
        """Download only explicitly supplied, ordered BSE trading sessions."""
        days = tuple(sessions)
        if not days:
            raise ValueError("at least one explicit BSE exchange session is required")
        if any(type(day) is not date for day in days):
            raise TypeError("sessions must contain datetime.date values, not datetimes")
        if tuple(sorted(set(days))) != days:
            raise ValueError("sessions must be unique and strictly increasing")

        report = BSEDownloadReport(
            requested=0, downloaded=0, failed=0, skipped_existing=0
        )
        for index, day in enumerate(days):
            report.requested += 1
            result = self.download_day(day)
            report.results.append(result)
            if result.status == "downloaded":
                report.downloaded += 1
            elif result.status == "skipped_exists":
                report.skipped_existing += 1
            else:
                report.failed += 1
                report.failed_dates.append(day)
            if index + 1 < len(days):
                time.sleep(self._delay)
        logger.info(
            "BSE UDiFF download complete: %s",
            report.summary(),
        )
        return report
