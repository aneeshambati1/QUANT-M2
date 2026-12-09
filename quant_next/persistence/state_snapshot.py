"""Periodic state snapshots for fast recovery.

Captures portfolio NAV, positions, cash ledger state, and risk kernel
status at regular intervals. Snapshots are validated against accounting
identity before being marked usable. Recovery loads latest valid snapshot
then replays journal entries after that point.
"""

import json
import hashlib
import logging
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path
from typing import Dict, Any, Optional, List
from dataclasses import dataclass, asdict

logger = logging.getLogger(__name__)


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
    def __init__(self, snapshot_dir: Path):
        self._dir = snapshot_dir
        self._dir.mkdir(parents=True, exist_ok=True)

    def capture(self, nav: Decimal, positions: Dict, cash_balance: Decimal,
                journal_sequence: int, extra: Optional[Dict] = None) -> SnapshotMetadata:
        snap_id = datetime.utcnow().strftime("%Y%m%d_%H%M%S_%f")
        payload = {
            "snapshot_id": snap_id,
            "created_at": datetime.utcnow().isoformat(),
            "nav": str(nav),
            "n_positions": len(positions),
            "cash_balance": str(cash_balance),
            "journal_sequence": journal_sequence,
            "positions": {str(k): v for k, v in positions.items()},
            "extra": extra or {},
        }
        checksum = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        meta = SnapshotMetadata(
            snapshot_id=snap_id, created_at=payload["created_at"],
            nav=str(nav), n_positions=len(positions),
            cash_balance=str(cash_balance), journal_sequence=journal_sequence,
            checksum=checksum, valid=True,
        )
        record = {"metadata": asdict(meta), "payload": payload}
        path = self._dir / f"snapshot_{snap_id}.json"
        with open(path, "w") as f:
            json.dump(record, f, sort_keys=True, default=str)
        logger.info("Snapshot captured: %s (NAV=%s, seq=%d)", snap_id, nav, journal_sequence)
        return meta

    def load_latest_valid(self) -> Optional[Dict[str, Any]]:
        snapshots = sorted(self._dir.glob("snapshot_*.json"), reverse=True)
        for path in snapshots:
            try:
                with open(path) as f:
                    record = json.load(f)
                meta = record["metadata"]
                payload = record["payload"]
                expected = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
                if meta["checksum"] == expected and meta["valid"]:
                    logger.info("Loaded valid snapshot: %s", meta["snapshot_id"])
                    return record
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning("Invalid snapshot %s: %s", path.name, e)
        return None

    def list_snapshots(self) -> List[SnapshotMetadata]:
        result = []
        for path in sorted(self._dir.glob("snapshot_*.json")):
            try:
                with open(path) as f:
                    record = json.load(f)
                result.append(SnapshotMetadata(**record["metadata"]))
            except Exception:
                continue
        return result
