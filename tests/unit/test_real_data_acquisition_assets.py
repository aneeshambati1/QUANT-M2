"""Regression tests for the official source catalogue and real-data intake gate."""
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _json(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_data_source_catalog_is_explicitly_planning_only():
    catalogue = _json("configs/data_source_catalog.json")
    assert catalogue["schema_version"] == 1
    assert catalogue["status"] == "planning_only_no_permission_or_market_data_imported"
    assert len(catalogue["sources"]) >= 8
    assert all(item["source_id"] and item["provider"] and item["data_types"] for item in catalogue["sources"])
    assert all(item["status"] != "acquired" for item in catalogue["sources"])


def test_student_historical_trade_price_is_not_misrepresented_as_eod_quote_entitlement():
    catalogue = _json("configs/data_source_catalog.json")
    student = next(
        item for item in catalogue["sources"]
        if item["source_id"] == "nse:cm:historical_trade:student_researcher"
    )
    eod = next(
        item for item in catalogue["sources"]
        if item["source_id"] == "nse:cm:eod_subscription"
    )
    assert student["tariff"]["fee_inr_per_year"] == 22000
    assert student["data_types"] == ["historical_trade_data"]
    assert eod["tariff"]["fee_inr_per_year_per_site"] == 100000
    assert "historical_best_bid_offer" in student["notes"] or (
        "best bid/offer" in student["notes"].lower()
    )


def test_historical_experiment_template_starts_fail_closed():
    template = _json("configs/historical_experiment_intake.template.json")
    assert template["schema_version"] == 1
    assert template["status"] == "NOT_READY"
    assert template["experiment"]["code_version"] == "REPLACE_WITH_EXACT_40_CHARACTER_GIT_SHA"
    assert all(value is False for value in template["readiness_gates"].values())
    assert template["datasets"]["historical_quotes"]["best_bid_offer_and_size_verified"] is False


def test_catalog_does_not_claim_permission_or_verified_real_data():
    catalogue = _json("configs/data_source_catalog.json")
    assert "no_permission" in catalogue["status"]
    assert all(
        item.get("permission_gate") is not None
        for item in catalogue["sources"]
        if item["provider"].startswith("National Stock Exchange")
        and item["source_id"] == "nse:cm:public_reports:udiff_bhavcopy"
    )
