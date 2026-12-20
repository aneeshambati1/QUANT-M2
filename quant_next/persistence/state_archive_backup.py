"""Verified, atomic archives for QUANT-M2 paper-state directories.

These archives preserve files and produce a SHA-256 inventory. SQLite databases
are copied with SQLite's backup API so committed WAL state is included. Restore
always targets a new, non-existent directory; it never overwrites an account.

An archive is an encrypted-storage/transport aid, not a broker reconciliation,
domain-level account approval, or permission to resume trading automatically.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


_SCHEMA_VERSION = 1
_MANIFEST_NAME = "manifest.json"
_PAYLOAD_PREFIX = "payload/"
_SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_CHUNK_SIZE = 1024 * 1024


class StateArchiveError(ValueError):
    """Raised when a state archive cannot be safely created, verified or restored."""


@dataclass(frozen=True)
class StateArchiveReport:
    operation: str
    archive: str
    status: str
    file_count: int
    total_bytes: int
    manifest_sha256: str
    destination: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": _SCHEMA_VERSION,
            "operation": self.operation,
            "archive": self.archive,
            "status": self.status,
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "manifest_sha256": self.manifest_sha256,
            "destination": self.destination,
            "accounting_reconciliation": "NOT_PERFORMED",
            "automatic_trading_resume": "NOT_AUTHORIZED",
        }


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise StateArchiveError(f"manifest contains non-JSON data: {exc}") from exc


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            block = handle.read(_CHUNK_SIZE)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def _safe_relative_path(raw: str) -> PurePosixPath:
    if not isinstance(raw, str) or not raw or "\\" in raw:
        raise StateArchiveError("archive paths must be non-empty POSIX relative paths")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise StateArchiveError(f"unsafe archive path: {raw!r}")
    if path.as_posix() != raw:
        raise StateArchiveError(f"non-canonical archive path: {raw!r}")
    return path


def _sqlite_integrity_check(path: Path) -> None:
    try:
        # sqlite3.Connection.__exit__ commits/rolls back but does not close.
        # Close explicitly so archive verification does not leak descriptors.
        connection = sqlite3.connect(
            f"file:{path.resolve().as_posix()}?mode=ro", uri=True
        )
        try:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
        finally:
            connection.close()
    except sqlite3.DatabaseError as exc:
        raise StateArchiveError(f"SQLite integrity check failed for {path.name}: {exc}") from exc
    if rows != [("ok",)]:
        raise StateArchiveError(f"SQLite integrity check did not return ok for {path.name}")


def _copy_sqlite_consistently(source: Path, destination: Path) -> None:
    try:
        source_connection = sqlite3.connect(
            f"file:{source.resolve().as_posix()}?mode=ro", uri=True
        )
        destination_connection = sqlite3.connect(destination)
        try:
            source_connection.backup(destination_connection)
            destination_connection.commit()
        finally:
            destination_connection.close()
            source_connection.close()
    except sqlite3.DatabaseError as exc:
        destination.unlink(missing_ok=True)
        raise StateArchiveError(
            f"could not create a consistent SQLite backup for {source.name}: {exc}"
        ) from exc
    _sqlite_integrity_check(destination)


def _inventory_source(source_dir: Path) -> list[Path]:
    if not source_dir.exists() or not source_dir.is_dir():
        raise StateArchiveError(f"source directory does not exist: {source_dir}")
    files: list[Path] = []
    for path in sorted(source_dir.rglob("*")):
        if path.is_symlink():
            raise StateArchiveError(f"symlinks are not allowed in paper state: {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise StateArchiveError(f"non-regular filesystem entry is not allowed: {path}")
        files.append(path)
    if not files:
        raise StateArchiveError("refusing to archive an empty state directory")
    return files


def create_backup(source_dir: str | Path, archive_path: str | Path) -> StateArchiveReport:
    """Create an atomic ZIP archive with a content-hash inventory."""
    source_input = Path(source_dir).expanduser()
    if source_input.is_symlink():
        raise StateArchiveError("source directory must not be a symlink")
    source = source_input.resolve()
    requested_archive = Path(archive_path).expanduser()
    requested_archive.parent.mkdir(parents=True, exist_ok=True)
    archive = requested_archive.parent.resolve() / requested_archive.name
    if archive.exists():
        raise StateArchiveError(f"refusing to overwrite existing archive: {archive}")
    if archive == source or source in archive.parents:
        raise StateArchiveError("archive must be outside the source state directory")
    if not archive.name or archive.name in {".", ".."}:
        raise StateArchiveError("archive path must name a file")

    source_files = _inventory_source(source)
    # SQLite's backup API captures committed WAL content. Copying its live
    # -wal/-shm sidecars separately could reintroduce stale or inconsistent data.
    sqlite_bases = {path for path in source_files if path.suffix.lower() in _SQLITE_SUFFIXES}
    skipped_sidecars: set[Path] = set()
    for path in source_files:
        if path.name.endswith(("-wal", "-shm")):
            base = Path(str(path)[:-4]) if path.name.endswith("-wal") else Path(str(path)[:-4])
            if base in sqlite_bases:
                skipped_sidecars.add(path)

    archive.parent.mkdir(parents=True, exist_ok=True)
    temp_root = Path(tempfile.mkdtemp(prefix=".quant-m2-state-backup-", dir=archive.parent))
    staged_archive = temp_root / "archive.zip"
    staged_payload = temp_root / "payload"
    staged_payload.mkdir(mode=0o700)
    entries: list[dict[str, Any]] = []
    total_bytes = 0
    try:
        for source_file in source_files:
            if source_file in skipped_sidecars:
                continue
            relative = source_file.relative_to(source).as_posix()
            _safe_relative_path(relative)
            destination = staged_payload.joinpath(*PurePosixPath(relative).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source_file.suffix.lower() in _SQLITE_SUFFIXES:
                _copy_sqlite_consistently(source_file, destination)
                method = "sqlite_backup_api"
            else:
                shutil.copyfile(source_file, destination)
                method = "byte_copy"
            digest, size = _sha256_file(destination)
            entries.append({
                "path": relative,
                "size": size,
                "sha256": digest,
                "method": method,
            })
            total_bytes += size

        entries.sort(key=lambda row: row["path"])
        manifest = {
            "schema_version": _SCHEMA_VERSION,
            "archive_type": "quant_m2_paper_state",
            "archive_id": uuid.uuid4().hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_directory_name": source.name,
            "files": entries,
            "file_count": len(entries),
            "total_bytes": total_bytes,
        }
        manifest_bytes = _canonical_json(manifest) + b"\n"
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        with zipfile.ZipFile(staged_archive, "w", allowZip64=True) as bundle:
            for row in entries:
                file_path = staged_payload.joinpath(*PurePosixPath(row["path"]).parts)
                compression = zipfile.ZIP_STORED if row["method"] == "sqlite_backup_api" else zipfile.ZIP_DEFLATED
                bundle.write(file_path, _PAYLOAD_PREFIX + row["path"], compress_type=compression)
            bundle.writestr(_MANIFEST_NAME, manifest_bytes, compress_type=zipfile.ZIP_DEFLATED)
        # Verify the exact bytes before making the archive visible.
        verify_backup(staged_archive)
        file_descriptor = os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(file_descriptor, "wb") as target, staged_archive.open("rb") as source_handle:
                shutil.copyfileobj(source_handle, target, length=_CHUNK_SIZE)
                target.flush()
                os.fsync(target.fileno())
        except Exception:
            archive.unlink(missing_ok=True)
            raise
        return StateArchiveReport(
            operation="create",
            archive=str(archive),
            status="verified",
            file_count=len(entries),
            total_bytes=total_bytes,
            manifest_sha256=manifest_sha,
        )
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def _read_and_validate_manifest(bundle: zipfile.ZipFile) -> tuple[dict[str, Any], bytes, list[zipfile.ZipInfo]]:
    infos = bundle.infolist()
    names = [item.filename for item in infos]
    if len(names) != len(set(names)):
        raise StateArchiveError("archive contains duplicate member names")
    if _MANIFEST_NAME not in names:
        raise StateArchiveError("archive is missing manifest.json")
    for info in infos:
        if info.is_dir():
            raise StateArchiveError("archive directory entries are not permitted")
        mode = (info.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(mode):
            raise StateArchiveError("archive symlink entries are not permitted")
        if info.filename != _MANIFEST_NAME:
            if not info.filename.startswith(_PAYLOAD_PREFIX):
                raise StateArchiveError(f"unexpected archive member: {info.filename!r}")
            _safe_relative_path(info.filename[len(_PAYLOAD_PREFIX):])

    manifest_bytes = bundle.read(_MANIFEST_NAME)
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StateArchiveError("archive manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise StateArchiveError("archive manifest must be a JSON object")
    if manifest.get("schema_version") != _SCHEMA_VERSION or manifest.get("archive_type") != "quant_m2_paper_state":
        raise StateArchiveError("unsupported QUANT-M2 state archive format")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise StateArchiveError("archive manifest must contain at least one file")
    expected_names = {_MANIFEST_NAME}
    seen_paths: set[str] = set()
    total_bytes = 0
    for index, row in enumerate(entries):
        if not isinstance(row, dict) or set(row) != {"path", "size", "sha256", "method"}:
            raise StateArchiveError(f"manifest file entry {index} has an invalid shape")
        relative = row["path"]
        _safe_relative_path(relative)
        if relative in seen_paths:
            raise StateArchiveError(f"duplicate path in manifest: {relative}")
        seen_paths.add(relative)
        size = row["size"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise StateArchiveError(f"invalid file size for {relative}")
        digest = row["sha256"]
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise StateArchiveError(f"invalid SHA-256 for {relative}")
        if row["method"] not in {"byte_copy", "sqlite_backup_api"}:
            raise StateArchiveError(f"unsupported backup method for {relative}")
        expected_names.add(_PAYLOAD_PREFIX + relative)
        total_bytes += size
    if manifest.get("file_count") != len(entries) or manifest.get("total_bytes") != total_bytes:
        raise StateArchiveError("manifest summary does not match file inventory")
    if set(names) != expected_names:
        raise StateArchiveError("archive member list does not exactly match the manifest")
    return manifest, manifest_bytes, infos


def _verify_sqlite_temp(path: Path) -> None:
    _sqlite_integrity_check(path)


def verify_backup(archive_path: str | Path) -> StateArchiveReport:
    """Verify ZIP integrity, member inventory, SHA-256 hashes and SQLite files."""
    archive = Path(archive_path).expanduser().resolve()
    if not archive.is_file():
        raise StateArchiveError(f"archive does not exist: {archive}")
    try:
        with zipfile.ZipFile(archive, "r") as bundle:
            manifest, manifest_bytes, infos = _read_and_validate_manifest(bundle)
            info_by_name = {item.filename: item for item in infos}
            with tempfile.TemporaryDirectory(prefix="quant-m2-verify-") as temp_dir:
                temp_root = Path(temp_dir)
                for row in manifest["files"]:
                    member = _PAYLOAD_PREFIX + row["path"]
                    digest = hashlib.sha256()
                    size = 0
                    extracted = temp_root.joinpath(*PurePosixPath(row["path"]).parts)
                    extracted.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(info_by_name[member], "r") as source, extracted.open("xb") as target:
                        while True:
                            block = source.read(_CHUNK_SIZE)
                            if not block:
                                break
                            digest.update(block)
                            size += len(block)
                            target.write(block)
                    if size != row["size"] or digest.hexdigest() != row["sha256"]:
                        raise StateArchiveError(f"content checksum/size mismatch for {row['path']}")
                    if row["method"] == "sqlite_backup_api":
                        _verify_sqlite_temp(extracted)
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        if isinstance(exc, StateArchiveError):
            raise
        raise StateArchiveError(f"cannot verify archive: {exc}") from exc
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    return StateArchiveReport(
        operation="verify",
        archive=str(archive),
        status="verified",
        file_count=manifest["file_count"],
        total_bytes=manifest["total_bytes"],
        manifest_sha256=manifest_sha,
    )


def restore_backup(archive_path: str | Path, destination_dir: str | Path) -> StateArchiveReport:
    """Restore into a new directory only; never overwrite an existing account."""
    archive = Path(archive_path).expanduser().resolve()
    requested_destination = Path(destination_dir).expanduser()
    requested_destination.parent.mkdir(parents=True, exist_ok=True)
    destination = requested_destination.parent.resolve() / requested_destination.name
    if destination.exists():
        raise StateArchiveError(f"restore destination already exists; refusing overwrite: {destination}")
    if not requested_destination.name or requested_destination.name in {".", ".."}:
        raise StateArchiveError("restore destination must name a new directory")

    verification = verify_backup(archive)
    stage = Path(tempfile.mkdtemp(prefix=".quant-m2-state-restore-", dir=destination.parent))
    try:
        with zipfile.ZipFile(archive, "r") as bundle:
            manifest, manifest_bytes, infos = _read_and_validate_manifest(bundle)
            info_by_name = {item.filename: item for item in infos}
            for row in manifest["files"]:
                relative = PurePosixPath(row["path"])
                output = stage.joinpath(*relative.parts)
                output.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                size = 0
                with bundle.open(info_by_name[_PAYLOAD_PREFIX + row["path"]], "r") as source, output.open("xb") as target:
                    while True:
                        block = source.read(_CHUNK_SIZE)
                        if not block:
                            break
                        digest.update(block)
                        size += len(block)
                        target.write(block)
                    target.flush()
                    os.fsync(target.fileno())
                if size != row["size"] or digest.hexdigest() != row["sha256"]:
                    raise StateArchiveError(f"content checksum/size mismatch during restore: {row['path']}")
                os.chmod(output, 0o600)
                if row["method"] == "sqlite_backup_api":
                    _verify_sqlite_temp(output)
        if destination.exists():
            raise StateArchiveError(f"restore destination appeared during operation: {destination}")
        os.replace(stage, destination)
        return StateArchiveReport(
            operation="restore",
            archive=str(archive),
            status="restored_to_new_directory_requires_manual_reconciliation",
            file_count=verification.file_count,
            total_bytes=verification.total_bytes,
            manifest_sha256=verification.manifest_sha256,
            destination=str(destination),
        )
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-m2-state-backup",
        description="Create, verify and restore checksummed paper-state archives.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create an atomic archive of a state directory")
    create.add_argument("--source-dir", type=Path, required=True)
    create.add_argument("--archive", type=Path, required=True)
    verify = commands.add_parser("verify", help="verify hashes and SQLite integrity")
    verify.add_argument("--archive", type=Path, required=True)
    restore = commands.add_parser("restore", help="restore to a new, non-existent directory")
    restore.add_argument("--archive", type=Path, required=True)
    restore.add_argument("--destination", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "create":
            report = create_backup(args.source_dir, args.archive)
        elif args.command == "verify":
            report = verify_backup(args.archive)
        else:
            report = restore_backup(args.archive, args.destination)
        print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
        return 0
    except (StateArchiveError, OSError, sqlite3.DatabaseError, zipfile.BadZipFile) as exc:
        print(f"quant-m2-state-backup: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
