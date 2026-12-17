"""Offline-safe tests for NSEArchiveDownloader.

No network calls. Tests URL construction, zip extraction, skip-existing,
and report structure. Live download is tested separately by the operator.
"""
import pytest
import io
import zipfile
from datetime import date
from pathlib import Path

from quant_next.truth.providers.nse_downloader import (
    NSEArchiveDownloader, DownloadResult, DownloadReport,
)


def _make_zip(csv_content: str, inner_name: str = "cm01JAN2024bhav.csv") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(inner_name, csv_content)
    return buf.getvalue()


SAMPLE_CSV = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,"
              "TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
              "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,"
              "01-JAN-2024,5000,INE002A01018\n")


class TestURLConstruction:
    def test_legacy_url_format(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        urls = dl._candidate_urls(date(2024, 1, 15))
        legacy_url, legacy_fname = urls[0]
        assert "archives.nseindia.com" in legacy_url
        assert "2024/JAN" in legacy_url
        assert legacy_fname == "cm15JAN2024bhav.csv.zip"

    def test_udiff_url_for_newer_dates(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        urls = dl._candidate_urls(date(2024, 8, 1))
        udiff_url, udiff_fname = urls[0]
        assert "BhavCopy_NSE_CM" in udiff_fname
        assert "20240801" in udiff_fname

    def test_both_formats_available(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        urls = dl._candidate_urls(date(2024, 6, 15))
        assert len(urls) == 2


class TestZipExtraction:
    def test_extract_csv_from_zip(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        zip_data = _make_zip(SAMPLE_CSV)
        path = dl._extract_csv(zip_data, date(2024, 1, 1), "cm01JAN2024bhav.csv.zip")
        assert path is not None
        assert path.exists()
        assert path.name == "PR010124.csv"
        content = path.read_text()
        assert "RELIANCE" in content

    def test_extract_plain_csv_fallback(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        path = dl._extract_csv(SAMPLE_CSV.encode(), date(2024, 1, 1), "x.zip")
        assert path is not None
        assert "RELIANCE" in path.read_text()

    def test_extract_empty_zip_is_rejected(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("readme.txt", "no csv here")
        with pytest.raises(ValueError, match="contains no CSV member"):
            dl._extract_csv(buf.getvalue(), date(2024, 1, 1), "x.zip")


class TestSkipExisting:
    def test_skip_when_file_exists(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        (tmp_path / "PR010124.csv").write_text(SAMPLE_CSV)
        result = dl.download_day(date(2024, 1, 1))
        assert result.status == "skipped_exists"
        assert result.bytes_downloaded == 0

    def test_find_existing_pr_naming(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        (tmp_path / "PR150124.csv").write_text(SAMPLE_CSV)
        assert dl._find_existing(date(2024, 1, 15)) is not None

    def test_find_existing_none(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        assert dl._find_existing(date(2024, 1, 15)) is None


class TestReportStructure:
    def test_report_summary(self):
        report = DownloadReport(requested=5, downloaded=3, failed=1, skipped_existing=1)
        report.failed_dates.append(date(2024, 1, 3))
        s = report.summary()
        assert s["requested"] == 5
        assert s["downloaded"] == 3
        assert s["failed"] == 1
        assert "2024-01-03" in s["failed_dates"]

    def test_result_frozen(self):
        r = DownloadResult(date(2024, 1, 1), "downloaded", "/tmp/x.csv", 1000)
        with pytest.raises(AttributeError):
            r.status = "failed"


class TestDirectoryCreation:
    def test_creates_dest_dir(self, tmp_path):
        dest = tmp_path / "new_subdir" / "bhavcopies"
        dl = NSEArchiveDownloader(dest)
        assert dest.exists()


class TestRawArchiveRetention:
    def test_downloaded_zip_payload_is_retained_and_hashed(self, tmp_path, monkeypatch):
        dl = NSEArchiveDownloader(tmp_path, delay_sec=0)
        payload = _make_zip(SAMPLE_CSV)
        monkeypatch.setattr(dl, "_fetch", lambda url: payload)
        result = dl.download_day(date(2024, 1, 1))
        assert result.status == "downloaded"
        assert result.archive_path is not None
        archive = Path(result.archive_path)
        assert archive.exists()
        assert archive.read_bytes() == payload
        assert result.archive_sha256 == __import__("hashlib").sha256(payload).hexdigest()
        assert result.csv_sha256 == __import__("hashlib").sha256(
            (tmp_path / "PR010124.csv").read_bytes()
        ).hexdigest()

    def test_plain_csv_payload_is_retained_as_raw(self, tmp_path):
        dl = NSEArchiveDownloader(tmp_path)
        path = dl._archive_path("daily.zip", SAMPLE_CSV.encode())
        assert path.name.endswith("_daily.raw")
        assert path.read_bytes() == SAMPLE_CSV.encode()



def test_download_sessions_uses_only_supplied_ordered_exchange_sessions(tmp_path, monkeypatch):
    dl = NSEArchiveDownloader(tmp_path, delay_sec=0)
    calls = []
    def fake_download_day(day):
        calls.append(day)
        return DownloadResult(day, "failed", None, 0, "fixture failure")
    monkeypatch.setattr(dl, "download_day", fake_download_day)
    sessions = (date(2024, 1, 1), date(2024, 1, 3))
    report = dl.download_sessions(sessions)
    assert calls == list(sessions)
    assert report.requested == 2
    assert report.failed == 2
    assert report.failed_dates == list(sessions)


def test_download_sessions_rejects_duplicate_or_unsorted_dates(tmp_path):
    dl = NSEArchiveDownloader(tmp_path, delay_sec=0)
    with pytest.raises(ValueError, match="unique and strictly increasing"):
        dl.download_sessions((date(2024, 1, 2), date(2024, 1, 1)))
    with pytest.raises(ValueError, match="unique and strictly increasing"):
        dl.download_sessions((date(2024, 1, 1), date(2024, 1, 1)))



def test_downloader_rejects_success_status_html_error_page(tmp_path, monkeypatch):
    dl = NSEArchiveDownloader(tmp_path, delay_sec=0, max_retries=1)
    monkeypatch.setattr(dl, "_fetch", lambda url: b"<html><body>Access denied</body></html>")
    result = dl.download_day(date(2024, 1, 1))
    assert result.status == "failed"
    assert "not a CSV" in result.error
    assert not (tmp_path / "PR010124.csv").exists()
    assert not (tmp_path / "archives" / "cm01JAN2024bhav.csv.zip").exists()


def test_downloader_rejects_archive_with_multiple_csv_members(tmp_path, monkeypatch):
    dl = NSEArchiveDownloader(tmp_path, delay_sec=0, max_retries=1)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("first.csv", SAMPLE_CSV)
        archive.writestr("second.csv", SAMPLE_CSV)
    monkeypatch.setattr(dl, "_fetch", lambda url: buffer.getvalue())
    result = dl.download_day(date(2024, 1, 1))
    assert result.status == "failed"
    assert "ambiguous extraction" in result.error
    assert not (tmp_path / "PR010124.csv").exists()


def test_download_sessions_rejects_datetime_values(tmp_path):
    from datetime import datetime, timezone
    dl = NSEArchiveDownloader(tmp_path, delay_sec=0)
    with pytest.raises(TypeError, match="not datetimes"):
        dl.download_sessions((datetime(2024, 1, 1, tzinfo=timezone.utc),))



def test_archive_is_append_only_for_revised_payloads(tmp_path):
    dl = NSEArchiveDownloader(tmp_path)
    first = _make_zip(SAMPLE_CSV)
    revised = _make_zip(SAMPLE_CSV.replace("2540", "2541"))
    first_path = dl._archive_path("cm01JAN2024bhav.csv.zip", first)
    revised_path = dl._archive_path("cm01JAN2024bhav.csv.zip", revised)
    assert first_path != revised_path
    assert first_path.read_bytes() == first
    assert revised_path.read_bytes() == revised
    assert len(list((tmp_path / "archives").iterdir())) == 2


def test_downloader_rejects_non_bhavcopy_csv_headers(tmp_path):
    dl = NSEArchiveDownloader(tmp_path)
    with pytest.raises(ValueError, match="missing required bhavcopy columns"):
        dl._extract_csv(
            b"date,name,open,close,volume\n2024-01-01,TEST,10,11,100\n",
            date(2024, 1, 1),
            "x.csv",
        )



def test_invalid_existing_file_does_not_suppress_fresh_download(tmp_path):
    dl = NSEArchiveDownloader(tmp_path)
    existing = tmp_path / "PR010124.csv"
    existing.write_text("<html>temporary access denied</html>", encoding="utf-8")
    assert dl._find_existing(date(2024, 1, 1)) is None



@pytest.mark.parametrize(
    ("kwargs", "error", "message"),
    [
        ({"delay_sec": -0.1}, ValueError, "delay_sec"),
        ({"delay_sec": float("inf")}, ValueError, "delay_sec"),
        ({"delay_sec": True}, TypeError, "delay_sec"),
        ({"max_retries": 0}, ValueError, "max_retries"),
        ({"max_retries": True}, ValueError, "max_retries"),
        ({"timeout_sec": 0}, ValueError, "timeout_sec"),
        ({"timeout_sec": True}, ValueError, "timeout_sec"),
    ],
)
def test_downloader_rejects_invalid_runtime_limits(tmp_path, kwargs, error, message):
    with pytest.raises(error, match=message):
        NSEArchiveDownloader(tmp_path, **kwargs)


def test_download_sessions_sleeps_only_between_requests(tmp_path, monkeypatch):
    dl = NSEArchiveDownloader(tmp_path, delay_sec=0.25)
    sleeps = []
    calls = []
    monkeypatch.setattr("quant_next.truth.providers.nse_downloader.time.sleep", sleeps.append)
    monkeypatch.setattr(
        dl, "download_day",
        lambda day: calls.append(day) or DownloadResult(day, "failed", None, 0, "fixture"),
    )
    dl.download_sessions((date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3)))
    assert len(calls) == 3
    assert sleeps == [0.25, 0.25]
