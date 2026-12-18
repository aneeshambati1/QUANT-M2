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
    assert "order-book snapshots" in student["notes"].lower()
    assert "confirm" in student["notes"].lower()
    assert student["technical_specification_url"].endswith("Data_details_CM_1.pdf")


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


def test_nse_academic_research_request_is_the_noncommercial_access_route():
    catalogue = _json("configs/data_source_catalog.json")
    research = next(
        item for item in catalogue["sources"]
        if item["source_id"] == "nse:research:approved_academic_request"
    )
    assert research["status"] == "application_not_submitted"
    assert research["access_class"] == "academic_noncommercial_research_request"
    assert research["contact"] == "nseri@nse.co.in"
    assert "strictly" in research["permission_gate"].lower()


def test_nse_public_mcp_is_not_backtest_data():
    catalogue = _json("configs/data_source_catalog.json")
    source = next(
        item for item in catalogue["sources"]
        if item["source_id"] == "nse:mcp:cm:bhavcopy:informational_only"
    )
    assert source["status"] == "documentation_only_not_for_backtest"
    assert source["coverage"].startswith("NSE states 5 years")
    assert any("no order-book" in item.lower() for item in source["limitations"])
    assert "simulation" in source["permission_gate"].lower()


def test_nse_research_request_pack_does_not_claim_approval():
    doc = (ROOT / "docs/operations/nse-data-for-research-request.md").read_text(encoding="utf-8")
    assert "not approval or a licence" in doc.lower()
    assert "nseri@nse.co.in" in doc
    assert "do not invent an institution" in doc.lower()
