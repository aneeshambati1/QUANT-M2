"""Fail-closed integrity checks for experiment manifests."""

from dataclasses import replace

from quant_next.evaluation.experiment_manifest import ManifestBuilder


def test_manifest_builder_produces_verifiable_integrity_hash():
    manifest = (
        ManifestBuilder("integrity-regression")
        .with_code_version("test-commit")
        .with_data_snapshot("snapshot-001")
        .with_parameters({"lookback": 20})
        .build()
    )

    assert manifest.config_hash
    assert manifest.verify_integrity() is True


def test_manifest_without_integrity_hash_is_not_verified():
    manifest = (
        ManifestBuilder("unsealed-manifest")
        .with_code_version("test-commit")
        .with_data_snapshot("snapshot-001")
        .build()
    )
    unsealed = replace(manifest, config_hash="")

    assert unsealed.verify_integrity() is False


def test_manifest_tampering_fails_integrity_verification():
    manifest = (
        ManifestBuilder("tamper-regression")
        .with_code_version("test-commit")
        .with_data_snapshot("snapshot-001")
        .with_parameters({"lookback": 20})
        .build()
    )
    tampered = replace(manifest, parameters={"lookback": 21})

    assert tampered.verify_integrity() is False
