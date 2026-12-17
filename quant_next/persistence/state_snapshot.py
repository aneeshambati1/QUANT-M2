"""Checksummed diagnostic state snapshots.

Snapshot files can be useful to a domain-specific recovery implementation,
but their checksum alone does not prove that holdings, cash, tax lots, risk
limits and market marks are mutually consistent. The generic DurableEventStore
therefore never uses these snapshots as a journal replay offset.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional
import threading

logger = logging.getLogger(__name__)


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"snapshot contains non-finite or non-JSON data: {exc}") from exc


@dataclass(frozen=True)
class SnapshotMetadata:
    snapshot_id: str
    created_at: str
    nav: str
    n_positions: int
    cash_balance: str
    journal_sequence: int
    checksum: str
    valid: bool


class StateSnapshotter:
    """Write and validate checksummed snapshots; never implies accounting approval."""

    def __init__(self, snapshot_dir: Path):
        self._dir = Path(snapshot_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    @staticmethod
    def _validate_decimal(name: str, value: Decimal, *, non_negative: bool = False) -> None:
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValueError(f"{name} must be a finite Decimal")
        if non_negative and value < 0:
            raise ValueError(f"{name} must be non-negative")

    def capture(
        self,
        nav: Decimal,
        positions: Dict,
        cash_balance: Decimal,
        journal_sequence: int,
        extra: Optional[Dict] = None,
    ) -> SnapshotMetadata:
        self._validate_decimal("nav", nav, non_negative=True)
        self._validate_decimal("cash_balance", cash_balance)
        if not isinstance(positions, dict):
            raise TypeError("positions must be a dictionary")
        if any(not isinstance(key, (str, uuid.UUID)) for key in positions):
            raise TypeError("position keys must be strings or UUIDs")
        if isinstance(journal_sequence, bool) or not isinstance(journal_sequence, int) or journal_sequence < 0:
            raise ValueError("journal_sequence must be a non-negative integer")
        if extra is not None and not isinstance(extra, dict):
            raise TypeError("extra must be a dictionary or None")

        snapshot_id = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
            + "_" + uuid.uuid4().hex[:12]
        )
        created_at = datetime.now(timezone.utc).isoformat()
        payload = {
            "snapshot_id": snapshot_id,
            "created_at": created_at,
            "nav": str(nav),
            "n_positions": len(positions),
            "cash_balance": str(cash_balance),
            "journal_sequence": journal_sequence,
            "positions": {str(key): value for key, value in positions.items()},
            "extra": extra or {},
        }
        checksum = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
        metadata = SnapshotMetadata(
            snapshot_id=snapshot_id,
            created_at=created_at,
            nav=str(nav),
            n_positions=len(positions),
            cash_balance=str(cash_balance),
            journal_sequence=journal_sequence,
            checksum=checksum,
            valid=True,
        )
        record = {"metadata": asdict(metadata), "payload": payload}
        serialized = _canonical_json(record) + "\n"
        path = self._dir / f"snapshot_{snapshot_id}.json"
        temp_path = path.with_suffix(".json.tmp")

        with self._lock:
            try:
                with open(temp_path, "x", encoding="utf-8", newline="") as handle:
                    handle.write(serialized)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_path, path)
                try:
                    directory_fd = os.open(self._dir, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                except OSError:
                    # Some filesystems do not expose directory fsync. The file
                    # itself has still been flushed and atomically renamed.
                    logger.debug("Directory fsync unavailable for snapshot directory %s", self._dir)
            except Exception:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    logger.exception("Could not remove incomplete snapshot temp file %s", temp_path)
                raise

        logger.info(
            "Snapshot captured: %s (NAV=%s, sequence=%d)",
            snapshot_id, nav, journal_sequence,
        )
        return metadata

    @staticmethod
    def _validate_record(record: Any) -> Dict[str, Any]:
        if not isinstance(record, dict) or set(record) != {"metadata", "payload"}:
            raise ValueError("snapshot record must contain metadata and payload")
        metadata, payload = record["metadata"], record["payload"]
        if not isinstance(metadata, dict) or not isinstance(payload, dict):
            raise ValueError("snapshot metadata and payload must be JSON objects")

        expected_meta = {
            "snapshot_id": payload.get("snapshot_id"),
            "created_at": payload.get("created_at"),
            "nav": payload.get("nav"),
            "n_positions": payload.get("n_positions"),
            "cash_balance": payload.get("cash_balance"),
            "journal_sequence": payload.get("journal_sequence"),
        }
        if set(metadata) != set(expected_meta) | {"checksum", "valid"}:
            raise ValueError("snapshot metadata has missing or unexpected fields")
        for key, value in expected_meta.items():
            if metadata.get(key) != value:
                raise ValueError(f"snapshot metadata mismatch for {key}")
        if metadata.get("valid") is not True:
            raise ValueError("snapshot is not marked valid")
        if not isinstance(metadata.get("checksum"), str):
            raise ValueError("snapshot checksum is missing")

        checksum = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
        if metadata["checksum"] != checksum:
            raise ValueError("snapshot content checksum mismatch")

        if not isinstance(payload.get("snapshot_id"), str) or not payload["snapshot_id"]:
            raise ValueError("snapshot ID is missing")
        try:
            datetime.fromisoformat(payload["created_at"].replace("Z", "+00:00"))
        except (AttributeError, ValueError) as exc:
            raise ValueError("snapshot timestamp is invalid") from exc
        for key in ("nav", "cash_balance"):
            value = payload.get(key)
            if not isinstance(value, str):
                raise ValueError(f"snapshot {key} must be a decimal string")
            try:
                number = Decimal(value)
            except Exception as exc:
                raise ValueError(f"snapshot {key} is not a valid Decimal string") from exc
            if not number.is_finite() or (key == "nav" and number < 0):
                raise ValueError(f"snapshot {key} is not a valid finite amount")
        positions = payload.get("positions")
        if not isinstance(positions, dict):
            raise ValueError("snapshot positions must be an object")
        count = payload.get("n_positions")
        if isinstance(count, bool) or not isinstance(count, int) or count != len(positions):
            raise ValueError("snapshot position count does not match payload")
        sequence = payload.get("journal_sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("snapshot journal sequence is invalid")
        if not isinstance(payload.get("extra"), dict):
            raise ValueError("snapshot extra must be an object")
        return record

    def load_latest_valid(self) -> Optional[Dict[str, Any]]:
        """Return newest internally consistent checksum-valid snapshot.

        Callers must still validate domain accounting and the snapshot's
        relationship to the journal before using it for recovery.
        """
        snapshots = sorted(self._dir.glob("snapshot_*.json"), reverse=True)
        with self._lock:
            for path in snapshots:
                try:
                    with open(path, encoding="utf-8") as handle:
                        record = json.load(handle)
                    validated = self._validate_record(record)
                    logger.info(
                        "Loaded checksum-valid diagnostic snapshot: %s",
                        validated["metadata"]["snapshot_id"],
                    )
                    return validated
                except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                    logger.warning("Invalid snapshot %s: %s", path.name, exc)
        return None

    def list_snapshots(self) -> List[SnapshotMetadata]:
        result: List[SnapshotMetadata] = []
        with self._lock:
            for path in sorted(self._dir.glob("snapshot_*.json")):
                try:
                    with open(path, encoding="utf-8") as handle:
                        record = json.load(handle)
                    validated = self._validate_record(record)
                    result.append(SnapshotMetadata(**validated["metadata"]))
                except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                    logger.warning("Skipping invalid snapshot listing entry %s: %s", path.name, exc)
        return result
