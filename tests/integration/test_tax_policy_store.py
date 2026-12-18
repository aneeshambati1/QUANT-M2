"""Durable tax-policy registry round-trip tests."""
from datetime import date, datetime, timezone
from dataclasses import replace
from decimal import Decimal

import pytest
duckdb = pytest.importorskip("duckdb")

from quant_next.accounting.tax_policy import (
    TaxPolicy,
    TaxPolicyGrade,
    TaxPolicyRegistry,
    TaxPolicySource,
    TaxPolicySourceKind,
)
from quant_next.truth.pit_store import PersistentPITStore


UTC = timezone.utc


def policy():
    values = {
        "stcg_rate": Decimal("0.15"),
        "ltcg_rate": Decimal("0.10"),
        "ltcg_annual_exemption": Decimal("100000"),
        "surcharge_cap_rate": Decimal("0.15"),
        "cess_rate": Decimal("0.04"),
        "long_term_holding_months": 12,
        "loss_carry_forward_years": 8,
        "stcl_offsets_stcg": True,
        "stcl_offsets_ltcg": True,
        "ltcl_offsets_ltcg": True,
        "ltcl_offsets_stcg": False,
    }
    sources = tuple(
        TaxPolicySource(
            field_name=name,
            source_id=f"primary:{name}",
            locator=f"https://official.example/{name}",
            kind=TaxPolicySourceKind.PRIMARY_LEGISLATION,
            publication_date=date(2024, 1, 10),
            content_sha256="a" * 64,
        )
        for name in values
    )
    return TaxPolicy(
        policy_id="listed-equity-2024-v1",
        family_id="IN-listed-equity-capital-gains",
        revision_number=1,
        jurisdiction="IN",
        asset_class="listed_equity",
        policy_scope="capital_gains",
        effective_from=date(2024, 4, 1),
        effective_to=None,
        public_available_at=datetime(2024, 1, 10, tzinfo=UTC),
        system_ingested_at=datetime(2024, 1, 11, tzinfo=UTC),
        grade=TaxPolicyGrade.SOURCE_VERIFIED,
        sources=sources,
        **values,
    )


def test_tax_policy_round_trips_through_pit_store_restart(tmp_path):
    db_dir = tmp_path / "pit"
    store = PersistentPITStore(db_dir)
    registry = TaxPolicyRegistry(store=store)
    registry.register(policy())
    assert store.con.execute(
        "SELECT COUNT(*) FROM tax_policy_revisions"
    ).fetchone()[0] == 1
    store.close()

    reopened = PersistentPITStore(db_dir)
    try:
        restored = TaxPolicyRegistry(store=reopened)
        match = restored.resolve(
            "IN",
            "listed_equity",
            "capital_gains",
            date(2024, 6, 1),
            datetime(2024, 2, 1, tzinfo=UTC),
            (
                "stcg_rate",
                "ltcg_rate",
                "ltcg_annual_exemption",
                "surcharge_cap_rate",
                "cess_rate",
            ),
        )
        assert match.policy_id == "listed-equity-2024-v1"
        assert match.stcg_rate == Decimal("0.15")
        assert match.ltcg_annual_exemption == Decimal("100000")
        assert match.grade is TaxPolicyGrade.SOURCE_VERIFIED
        assert len(match.sources) == 11
        assert match.sources[0].content_sha256 == "a" * 64
        reopened.export_parquet()
        assert (db_dir / "parquet" / "tax_policy_revisions.parquet").exists()
    finally:
        reopened.close()


def test_tax_policy_store_is_append_only_for_existing_policy_id(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        registry = TaxPolicyRegistry(store=store)
        original = policy()
        registry.register(original)
        same_payload = original.to_payload()
        assert store.append_tax_policy_revision(same_payload) == original.policy_id

        changed = dict(same_payload)
        changed["stcg_rate"] = "0.99"
        with pytest.raises(ValueError, match="immutable"):
            store.append_tax_policy_revision(changed)
    finally:
        store.close()


def test_tax_policy_registry_rejects_lower_revision_after_restart(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        registry = TaxPolicyRegistry(store=store)
        registry.register(policy())
        store.close()

        reopened = PersistentPITStore(tmp_path / "pit")
        try:
            restored = TaxPolicyRegistry(store=reopened)
            lower = replace(
                policy(),
                policy_id="listed-equity-2024-v0",
                revision_number=1,
            )
            with pytest.raises(ValueError, match="revision_number must increase"):
                restored.register(lower)
        finally:
            reopened.close()
    except Exception:
        # The try/finally above owns the original handle if an error occurs before
        # the explicit close; DuckDB connection.close is idempotent here.
        try:
            store.close()
        except Exception:
            pass
        raise
