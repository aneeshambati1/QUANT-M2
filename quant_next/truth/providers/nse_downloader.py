"""NSE bhavcopy archive downloader.

Downloads real daily bhavcopy files from NSE's public archive to a local
directory, ready for HistoricalIngestionPipeline / RealDataAdapter.

Handles:
- Legacy format (pre-2024): cmDDMMMYYYYbhav.csv.zip
- UDiFF format (2024+): BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip
- Automatic format fallback (tries both when date is near the transition)
- Rate limiting (polite delay between requests)
- Retry with backoff on transient failures
- Honest reporting: downloaded / failed / skipped per date

NETWORK NOTE: NSE may return 403 from cloud/datacenter IPs (Colab, AWS).
If downloads fail with 403, run this from a residential/office IP, or
download manually and place files in the directory. The downloader
reports failures clearly — it never fabricates data.

LICENCE: NSE data is subject to NSE terms of use. Research only;
commercial redistribution requires a licence. Operator is responsible.
"""

from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
import csv
import math
import os
import tempfile
import time
import logging
import hashlib
import zipfile
import io

logger = logging.getLogger(__name__)

NSE_ARCHIVE_BASE = "https://archives.nseindia.com/content/historical/EQUITIES"
NSE_UDIFF_BASE = "https://nsearchives.nseindia.com/content/cm"
DEFAULT_DELAY_SEC = 1.5
MAX_RETRIES = 3


@dataclass(frozen=True)
class DownloadResult:
    trade_date: date
    status: str          # "downloaded", "failed", "skipped_exists", "not_trading_day"
    file_path: Optional[str]
    bytes_downloaded: int
    error: str = ""
    archive_path: Optional[str] = None
    archive_sha256: Optional[str] = None
    csv_sha256: Optional[str] = None


@dataclass
class DownloadReport:
    requested: int
    downloaded: int
    failed: int
    skipped_existing: int
    results: List[DownloadResult] = field(default_factory=list)
    failed_dates: List[date] = field(default_factory=list)

    def summary(self) -> Dict:
        return {
            "requested": self.requested,
            "downloaded": self.downloaded,
            "failed": self.failed,
            "skipped_existing": self.skipped_existing,
            "failed_dates": [str(d) for d in self.failed_dates[:20]],
        }


class NSEArchiveDownloader:
    """Download NSE bhavcopy archives to a local directory."""

    def __init__(self, dest_dir: Path,
                 delay_sec: float = DEFAULT_DELAY_SEC,
                 max_retries: int = MAX_RETRIES,
                 timeout_sec: int = 30):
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

    def download_range(self, start_date: date, end_date: date,
                       skip_weekends: bool = True) -> DownloadReport:
        """Download weekdays in a legacy convenience mode; prefer download_sessions."""
        if type(start_date) is not date or type(end_date) is not date:
            raise TypeError("start_date and end_date must be datetime.date values")
        if end_date < start_date:
            raise ValueError("end_date must be on or after start_date")
        report = DownloadReport(requested=0, downloaded=0, failed=0, skipped_existing=0)
        d = start_date
        while d <= end_date:
            if skip_weekends and d.weekday() >= 5:
                d += timedelta(days=1)
                continue
            report.requested += 1
            result = self.download_day(d)
            report.results.append(result)
            if result.status == "downloaded":
                report.downloaded += 1
            elif result.status == "skipped_exists":
                report.skipped_existing += 1
            elif result.status == "failed":
                report.failed += 1
                report.failed_dates.append(d)
            d += timedelta(days=1)
            if d <= end_date:
                time.sleep(self._delay)
        logger.info("Download complete: %s", report.summary())
        return report


    def download_sessions(self, sessions) -> DownloadReport:
        """Download only explicitly supplied exchange sessions, in strict order."""
        days = tuple(sessions)
        if not days:
            raise ValueError("at least one explicit exchange session is required")
        if any(type(day) is not date for day in days):
            raise TypeError("sessions must contain datetime.date values, not datetimes")
        if tuple(sorted(set(days))) != days:
            raise ValueError("sessions must be unique and strictly increasing")
        report = DownloadReport(requested=0, downloaded=0, failed=0, skipped_existing=0)
        for day in days:
            report.requested += 1
            result = self.download_day(day)
            report.results.append(result)
            if result.status == "downloaded":
                report.downloaded += 1
            elif result.status == "skipped_exists":
                report.skipped_existing += 1
            elif result.status == "failed":
                report.failed += 1
                report.failed_dates.append(day)
            if day != days[-1]:
                time.sleep(self._delay)
        logger.info("Session download complete: %s", report.summary())
        return report

    def download_day(self, trade_date: date) -> DownloadResult:
        """Download one day, trying legacy then UDiFF format."""
        existing = self._find_existing(trade_date)
        if existing:
            return DownloadResult(trade_date, "skipped_exists", str(existing), 0)

        urls = self._candidate_urls(trade_date)
        last_error = ""
        for url, fname in urls:
            for attempt in range(self._max_retries):
                try:
                    data = self._fetch(url)
                    csv_path = self._extract_csv(data, trade_date, fname)
                    if csv_path:
                        archive_path = self._archive_path(fname, data)
                        return DownloadResult(
                            trade_date, "downloaded", str(csv_path), len(data),
                            archive_path=str(archive_path),
                            archive_sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                            csv_sha256=hashlib.sha256(csv_path.read_bytes()).hexdigest(),
                        )
                    last_error = "no CSV in zip"
                    break
                except Exception as e:
                    last_error = str(e)
                    if "403" in str(e) or "404" in str(e):
                        break
                    if attempt + 1 < self._max_retries:
                        time.sleep(self._delay * (attempt + 1))
        return DownloadResult(trade_date, "failed", None, 0, last_error)

    def _candidate_urls(self, trade_date: date) -> List[Tuple[str, str]]:
        urls = []
        day_str = trade_date.strftime("%d%b%Y").upper()
        month_abbr = trade_date.strftime("%b").upper()
        legacy_fname = f"cm{day_str}bhav.csv.zip"
        legacy_url = f"{NSE_ARCHIVE_BASE}/{trade_date.year}/{month_abbr}/{legacy_fname}"
        ymd = trade_date.strftime("%Y%m%d")
        udiff_fname = f"BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
        udiff_url = f"{NSE_UDIFF_BASE}/{udiff_fname}"
        if trade_date >= date(2024, 7, 1):
            urls.append((udiff_url, udiff_fname))
            urls.append((legacy_url, legacy_fname))
        else:
            urls.append((legacy_url, legacy_fname))
            urls.append((udiff_url, udiff_fname))
        return urls

    def _fetch(self, url: str) -> bytes:
        import urllib.request
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "*/*",
            "Referer": "https://www.nseindia.com/",
            "Accept-Language": "en-US,en;q=0.9",
        })
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            return resp.read()

    @staticmethod
    def _validate_csv_payload(data: bytes) -> None:
        """Reject HTML/error pages and malformed payloads before writing a CSV."""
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
            header = next(csv.reader(io.StringIO(decoded)))
        except (StopIteration, csv.Error) as exc:
            raise ValueError("download response does not contain a CSV header") from exc
        if len(header) < 5 or not any(cell.strip() for cell in header):
            raise ValueError("download response does not contain a valid bhavcopy CSV header")
        normalized = {cell.strip().upper() for cell in header if cell and cell.strip()}
        required_groups = (
            {"SYMBOL", "TCKRSYMB", "SECURITY"},
            {"SERIES", "SCTYSRS", "SEGMENT", "SGMT"},
            {"OPEN", "OPEN_PRICE", "OPNPRIC"},
            {"HIGH", "HIGH_PRICE", "HG HPRIC".replace(" ", "")},
            {"LOW", "LOW_PRICE", "LWPRIC"},
            {"CLOSE", "CLOSE_PRICE", "CLSPRIC"},
            {"TOTTRDQTY", "TOTAL_TRADED_QTY", "TTLTRADGVOL"},
            {"TOTTRDVAL", "TOTAL_TRADED_VAL", "TTLTRFVAL"},
        )
        missing = [
            sorted(group)[0]
            for group in required_groups
            if not normalized.intersection(group)
        ]
        if missing:
            raise ValueError(
                "download response is missing required bhavcopy columns: "
                + ", ".join(missing)
            )

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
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

    def _archive_path(self, archive_name: str, data: bytes) -> Path:
        """Retain the exact downloaded payload separately from the parsed CSV."""
        archive_dir = self._dest / "archives"
        archive_dir.mkdir(parents=True, exist_ok=True)
        is_zip = zipfile.is_zipfile(io.BytesIO(data))
        name = archive_name if is_zip else f"{Path(archive_name).stem}.raw"
        digest = hashlib.sha256(data).hexdigest()
        # Content-address the archive so corrected/re-published source files
        # never replace the exact bytes retained from an earlier acquisition.
        target = archive_dir / f"{digest}_{name}"
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise RuntimeError("content-addressed archive path contains different bytes")
        else:
            self._atomic_write(target, data)
        return target

    def _extract_csv(self, zip_data: bytes, trade_date: date,
                     zip_fname: str) -> Optional[Path]:
        try:
            with zipfile.ZipFile(io.BytesIO(zip_data)) as zf:
                csv_names = [name for name in zf.namelist() if name.lower().endswith(".csv")]
                if not csv_names:
                    raise ValueError("downloaded archive contains no CSV member")
                if len(csv_names) != 1:
                    raise ValueError(
                        f"downloaded archive contains {len(csv_names)} CSV members; refusing ambiguous extraction"
                    )
                with zf.open(csv_names[0]) as cf:
                    csv_data = cf.read()
        except zipfile.BadZipFile:
            csv_data = zip_data

        self._validate_csv_payload(csv_data)
        out_name = "PR{:02d}{:02d}{:02d}.csv".format(
            trade_date.day, trade_date.month, trade_date.year % 100)
        out_path = self._dest / out_name
        self._atomic_write(out_path, csv_data)
        return out_path

    def _find_existing(self, trade_date: date) -> Optional[Path]:
        out_name = "PR{:02d}{:02d}{:02d}.csv".format(
            trade_date.day, trade_date.month, trade_date.year % 100)
        candidates = [self._dest / out_name]
        day_str = trade_date.strftime("%d%b%Y").upper()
        candidates.extend(self._dest.glob(f"cm{day_str}bhav.csv"))
        candidates.extend(self._dest.glob(f"BhavCopy*{trade_date.strftime('%Y%m%d')}*.csv"))
        seen = set()
        for candidate in candidates:
            if candidate in seen or not candidate.is_file():
                continue
            seen.add(candidate)
            try:
                self._validate_csv_payload(candidate.read_bytes())
            except (OSError, ValueError):
                # A truncated file or a prior HTTP error page must not suppress
                # a fresh download attempt merely because the filename exists.
                continue
            return candidate
        return None
