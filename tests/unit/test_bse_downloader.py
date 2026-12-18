"""Offline-safe tests for the BSE UDiFF public-report downloader."""
import hashlib
from datetime import date
from pathlib import Path

import pytest

from quant_next.truth.providers.bse_downloader import (
    BSEDownloadResult,
    BSEUDiffArchiveDownloader,
)

HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
    "XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,"
    "LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
    "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,"
    "Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4\n"
)
ROW = (
    "2026-12-18,2026-12-18,CM,BSE,STK,500002,INE117A01022,ABB,A,,,,,"
    "ABB INDIA LIMITED,7606.40,7669.90,7507.85,7507.85,7507.85,7525.10,"
    ",7507.69,,,5187,39239460.00,868,F1,1,,,,,\n"
)
CSV = (HEADER + ROW).encode("utf-8")


def test_candidate_url_matches_bse_public_udiff_archive(tmp_path):
    downloader = BSEUDiffArchiveDownloader(tmp_path)
    assert downloader._candidate_url(date(2026, 12, 18)) == (
        "https://www.bseindia.com/download/BhavCopy/Equity/"
        "BhavCopy_BSE_CM_0_0_0_20261218_F_0000.CSV"
    )


def test_download_day_validates_date_archives_original_and_hashes_csv(tmp_path, monkeypatch):
    downloader = BSEUDiffArchiveDownloader(tmp_path, delay_sec=0)
    urls = []
    monkeypatch.setattr(downloader, "_fetch", lambda url: urls.append(url) or CSV)

    result = downloader.download_day(date(2026, 12, 18))

    assert result.status == "downloaded"
    assert result.row_count == 1
    assert result.bytes_downloaded == len(CSV)
    assert urls == [downloader._candidate_url(date(2026, 12, 18))]
    output = Path(result.file_path)
    archive = Path(result.archive_path)
    assert output.read_bytes() == CSV
    assert archive.read_bytes() == CSV
    digest = hashlib.sha256(CSV).hexdigest()
    assert result.csv_sha256 == digest
    assert result.archive_sha256 == digest


def test_payload_date_extraction_matches_case_insensitive_header_validation(tmp_path):
    downloader = BSEUDiffArchiveDownloader(tmp_path)
    uppercase_header_csv = (HEADER.upper() + ROW).encode("utf-8")

    assert downloader._validate_csv_payload(
        uppercase_header_csv, date(2026, 12, 18)
    ) == 1


def test_existing_valid_file_is_skipped_without_network(tmp_path, monkeypatch):
    downloader = BSEUDiffArchiveDownloader(tmp_path)
    existing = tmp_path / downloader._filename(date(2026, 12, 18))
    existing.write_bytes(CSV)
    monkeypatch.setattr(downloader, "_fetch", lambda url: pytest.fail("network must not be used"))

    result = downloader.download_day(date(2026, 12, 18))

    assert result.status == "skipped_exists"
    assert result.row_count == 1
    assert result.csv_sha256 == hashlib.sha256(CSV).hexdigest()


def test_invalid_existing_file_does_not_suppress_fresh_download(tmp_path, monkeypatch):
    downloader = BSEUDiffArchiveDownloader(tmp_path)
    existing = tmp_path / downloader._filename(date(2026, 12, 18))
    existing.write_text("<html>access denied</html>", encoding="utf-8")
    monkeypatch.setattr(downloader, "_fetch", lambda url: CSV)

    result = downloader.download_day(date(2026, 12, 18))

    assert result.status == "downloaded"
    assert existing.read_bytes() == CSV


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"<html>Forbidden</html>", "not a CSV"),
        (b"a,b,c\n1,2,3\n", "missing required columns"),
        (
            HEADER.encode() + ROW.replace("2026-12-18", "2026-12-17").encode(),
            "does not match",
        ),
        (
            HEADER.encode()
            + ROW.encode()
            + ROW.replace("2026-12-18", "2026-12-17").encode(),
            "mixed",
        ),
    ],
)
def test_invalid_payloads_are_rejected(tmp_path, payload, message):
    downloader = BSEUDiffArchiveDownloader(tmp_path)
    with pytest.raises(ValueError, match=message):
        downloader._validate_csv_payload(payload, date(2026, 12, 18))


def test_download_sessions_uses_only_sorted_explicit_sessions(tmp_path, monkeypatch):
    downloader = BSEUDiffArchiveDownloader(tmp_path, delay_sec=0)
    calls = []
    monkeypatch.setattr(
        downloader,
        "download_day",
        lambda day: calls.append(day) or BSEDownloadResult(day, "failed", None, 0, "fixture"),
    )
    sessions = (date(2026, 12, 17), date(2026, 12, 18))
    report = downloader.download_sessions(sessions)

    assert calls == list(sessions)
    assert report.requested == 2
    assert report.failed == 2
    assert report.failed_dates == list(sessions)


@pytest.mark.parametrize(
    ("kwargs", "error", "message"),
    [
        ({"delay_sec": -1}, ValueError, "delay_sec"),
        ({"delay_sec": float("nan")}, ValueError, "delay_sec"),
        ({"delay_sec": True}, TypeError, "delay_sec"),
        ({"max_retries": 0}, ValueError, "max_retries"),
        ({"max_retries": True}, ValueError, "max_retries"),
        ({"timeout_sec": 0}, ValueError, "timeout_sec"),
    ],
)
def test_constructor_rejects_invalid_limits(tmp_path, kwargs, error, message):
    with pytest.raises(error, match=message):
        BSEUDiffArchiveDownloader(tmp_path, **kwargs)
