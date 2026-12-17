"""Tests for the append-only, single-use sealed holdout registry."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from quant_next.evaluation.sealed_holdout import (
    SealedHoldoutError,
    SealedHoldoutRegistry,
)


UTC = timezone.utc
SNAPSHOT = "a" * 64
MANIFEST = "b" * 64
RESULTS = "c" * 64


def test_holdout_freeze_and_single_evaluation_survive_restart(tmp_path):
    path = tmp_path / "holdouts.sqlite"
    frozen = datetime(2026, 12, 1, tzinfo=UTC)
    evaluated = datetime(2027, 1, 1, tzinfo=UTC)
    registry = SealedHoldoutRegistry(path)
    registry.freeze_holdout(
        "holdout-v1",
        snapshot_sha256=SNAPSHOT,
        manifest_sha256=MANIFEST,
        frozen_at=frozen,
    )
    registry.record_evaluation(
        "holdout-v1",
        evaluation_sha256=RESULTS,
        evaluated_at=evaluated,
    )
    fingerprint = registry.content_fingerprint()
    registry.close()

    recovered = SealedHoldoutRegistry(path)
    holdout = recovered.get_holdout("holdout-v1")
    assert holdout["state"] == SealedHoldoutRegistry.EVALUATED
    assert holdout["evaluation_count"] == 1
    assert holdout["snapshot_sha256"] == SNAPSHOT
    assert holdout["manifest_sha256"] == MANIFEST
    assert holdout["evaluation_sha256"] == RESULTS
    assert recovered.content_fingerprint() == fingerprint
    recovered.close()


def test_holdout_snapshot_cannot_be_registered_under_multiple_ids(tmp_path):
    registry = SealedHoldoutRegistry(tmp_path / "holdouts.sqlite")
    registry.freeze_holdout(
        "holdout-v1", snapshot_sha256=SNAPSHOT, manifest_sha256=MANIFEST
    )
    with pytest.raises(SealedHoldoutError, match="another holdout ID"):
        registry.freeze_holdout(
            "holdout-v2", snapshot_sha256=SNAPSHOT, manifest_sha256=MANIFEST
        )
    registry.close()


def test_holdout_can_only_be_evaluated_once(tmp_path):
    registry = SealedHoldoutRegistry(tmp_path / "holdouts.sqlite")
    frozen = datetime(2026, 12, 1, tzinfo=UTC)
    registry.freeze_holdout(
        "holdout-v1",
        snapshot_sha256=SNAPSHOT,
        manifest_sha256=MANIFEST,
        frozen_at=frozen,
    )
    registry.record_evaluation(
        "holdout-v1",
        evaluation_sha256=RESULTS,
        evaluated_at=frozen + timedelta(days=1),
    )
    with pytest.raises(SealedHoldoutError, match="already been evaluated"):
        registry.record_evaluation(
            "holdout-v1",
            evaluation_sha256="d" * 64,
            evaluated_at=frozen + timedelta(days=2),
        )
    registry.close()


def test_holdout_evaluation_must_follow_freeze_and_match_identity(tmp_path):
    registry = SealedHoldoutRegistry(tmp_path / "holdouts.sqlite")
    frozen = datetime(2026, 12, 1, tzinfo=UTC)
    registry.freeze_holdout(
        "holdout-v1",
        snapshot_sha256=SNAPSHOT,
        manifest_sha256=MANIFEST,
        frozen_at=frozen,
    )
    with pytest.raises(SealedHoldoutError, match="after freeze"):
        registry.record_evaluation(
            "holdout-v1",
            evaluation_sha256=RESULTS,
            evaluated_at=frozen,
        )
    registry.close()


def test_holdout_event_rows_are_append_only(tmp_path):
    path = tmp_path / "holdouts.sqlite"
    registry = SealedHoldoutRegistry(path)
    registry.freeze_holdout(
        "holdout-v1", snapshot_sha256=SNAPSHOT, manifest_sha256=MANIFEST
    )
    registry.close()

    connection = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM holdout_events")
    connection.close()


def test_holdout_registry_rejects_invalid_digests_and_naive_timestamps(tmp_path):
    registry = SealedHoldoutRegistry(tmp_path / "holdouts.sqlite")
    with pytest.raises(ValueError, match="SHA-256"):
        registry.freeze_holdout(
            "holdout-v1", snapshot_sha256="not-a-hash", manifest_sha256=MANIFEST
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        registry.freeze_holdout(
            "holdout-v1",
            snapshot_sha256=SNAPSHOT,
            manifest_sha256=MANIFEST,
            frozen_at=datetime(2026, 12, 1),
        )
    registry.close()
