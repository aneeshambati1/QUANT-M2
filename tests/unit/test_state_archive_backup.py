"""Tests for verified QUANT-M2 paper-state archives."""
import json
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from quant_next.persistence.state_archive_backup import (
    StateArchiveError,
    _safe_relative_path,
    create_backup,
    restore_backup,
    verify_backup,
)


def _state_tree(root: Path) -> None:
    root.mkdir()
    (root / "runtime-manifest.json").write_text(
        json.dumps({"schema_version": 1, "initial_cash": "1000000"}),
        encoding="utf-8",
    )
    nested = root / "opening"
    nested.mkdir()
    (nested / "opening-account-snapshot.json").write_text(
        json.dumps({"cash": "1000000", "positions": []}),
        encoding="utf-8",
    )


def test_create_verify_and_restore_preserves_state_files(tmp_path):
    source = tmp_path / "paper"
    _state_tree(source)
    archive = tmp_path / "backup.zip"
    destination = tmp_path / "restored"

    created = create_backup(source, archive)
    verified = verify_backup(archive)
    restored = restore_backup(archive, destination)

    assert created.status == "verified"
    assert verified.manifest_sha256 == created.manifest_sha256
    assert restored.status == "restored_to_new_directory_requires_manual_reconciliation"
    assert (destination / "runtime-manifest.json").read_bytes() == (
        source / "runtime-manifest.json"
    ).read_bytes()
    assert (destination / "opening" / "opening-account-snapshot.json").read_bytes() == (
        source / "opening" / "opening-account-snapshot.json"
    ).read_bytes()
    assert restored.file_count == 2


def test_sqlite_backup_is_consistent_and_restorable(tmp_path):
    source = tmp_path / "paper"
    source.mkdir()
    database = source / "paper-execution.sqlite"
    with closing(sqlite3.connect(str(database))) as connection:
        connection.execute("CREATE TABLE events (sequence INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        connection.execute("INSERT INTO events VALUES (1, 'accepted')")
        connection.commit()

    archive = tmp_path / "paper-state.zip"
    create_backup(source, archive)
    destination = tmp_path / "restored"
    restore_backup(archive, destination)

    with closing(sqlite3.connect(str(destination / "paper-execution.sqlite"))) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute("SELECT sequence, body FROM events").fetchall() == [(1, "accepted")]


def test_live_sqlite_wal_sidecars_are_not_copied_as_stale_files(tmp_path):
    source = tmp_path / "paper"
    source.mkdir()
    database = source / "paper-execution.sqlite"
    connection = sqlite3.connect(str(database))
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE events (sequence INTEGER PRIMARY KEY)")
    connection.execute("INSERT INTO events VALUES (1)")
    connection.commit()
    try:
        assert (source / "paper-execution.sqlite-wal").exists()
        archive = tmp_path / "backup.zip"
        create_backup(source, archive)
        with zipfile.ZipFile(archive) as bundle:
            assert "payload/paper-execution.sqlite-wal" not in bundle.namelist()
        destination = tmp_path / "restored"
        restore_backup(archive, destination)
        with closing(sqlite3.connect(str(destination / "paper-execution.sqlite"))) as restored:
            assert restored.execute("SELECT sequence FROM events").fetchall() == [(1,)]
    finally:
        connection.close()


def test_archive_refuses_overwrite_or_source_inside_archive(tmp_path):
    source = tmp_path / "paper"
    _state_tree(source)
    archive = tmp_path / "backup.zip"
    create_backup(source, archive)
    with pytest.raises(StateArchiveError, match="refusing to overwrite"):
        create_backup(source, archive)
    with pytest.raises(StateArchiveError, match="outside"):
        create_backup(source, source / "nested.zip")


def test_restore_never_overwrites_existing_directory(tmp_path):
    source = tmp_path / "paper"
    _state_tree(source)
    archive = tmp_path / "backup.zip"
    create_backup(source, archive)
    existing = tmp_path / "existing"
    existing.mkdir()
    sentinel = existing / "keep.txt"
    sentinel.write_text("do not overwrite", encoding="utf-8")
    with pytest.raises(StateArchiveError, match="already exists"):
        restore_backup(archive, existing)
    assert sentinel.read_text(encoding="utf-8") == "do not overwrite"


def test_verify_detects_modified_payload(tmp_path):
    source = tmp_path / "paper"
    _state_tree(source)
    archive = tmp_path / "backup.zip"
    create_backup(source, archive)
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(archive, "r") as old, zipfile.ZipFile(tampered, "w") as new:
        for info in old.infolist():
            data = old.read(info.filename)
            if info.filename == "payload/runtime-manifest.json":
                data += b" "
            new.writestr(info.filename, data)
    with pytest.raises(StateArchiveError, match="checksum/size mismatch"):
        verify_backup(tampered)


def test_archive_path_validation_rejects_traversal_and_absolute_paths():
    for candidate in ("../outside.txt", "/absolute.txt", "a/../../b", "a\\b"):
        with pytest.raises(StateArchiveError):
            _safe_relative_path(candidate)


def test_create_rejects_symlink_state_entries(tmp_path):
    source = tmp_path / "paper"
    source.mkdir()
    real = tmp_path / "real.txt"
    real.write_text("secret", encoding="utf-8")
    (source / "linked.txt").symlink_to(real)
    with pytest.raises(StateArchiveError, match="symlinks"):
        create_backup(source, tmp_path / "backup.zip")


def test_create_rejects_empty_and_missing_state_directories(tmp_path):
    with pytest.raises(StateArchiveError, match="does not exist"):
        create_backup(tmp_path / "missing", tmp_path / "backup.zip")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(StateArchiveError, match="empty"):
        create_backup(empty, tmp_path / "backup.zip")
