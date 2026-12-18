"""Operational workflow guardrails for the paper-only runner."""

from pathlib import Path


def test_paper_workflow_preflights_before_account_initialization():
    workflow = Path(".github/workflows/paper-trading.yml").read_text(encoding="utf-8")

    preflight = workflow.index("Preflight first paper account before creating state")
    calendar = workflow.index("Download exchange holiday calendar")
    initialize = workflow.index("Initialize first paper account")
    run_session = workflow.index("Run one risk-authorized paper session")

    assert preflight < calendar < initialize < run_session
    assert "secrets.QUANT_MARKET_DATA_API_KEY" in workflow
    assert "vars.QUANT_MARKET_DATA_BUNDLE_URL" in workflow
    assert "vars.QUANT_EXCHANGE_HOLIDAY_CSV_URL" in workflow
    assert "Explicit official-calendar attestation is required" in workflow


def test_paper_workflow_refuses_public_repository_before_checkout():
    workflow = Path(".github/workflows/paper-trading.yml").read_text(encoding="utf-8")

    guard = workflow.index("Require a private repository for paper-state persistence")
    checkout = workflow.index("Check out selected branch")

    assert guard < checkout
    assert "if: ${{ github.event.repository.private != true }}" in workflow
    assert "Anyone with repository read access can download workflow artifacts" in workflow
    assert "exit 1" in workflow[guard:checkout]


def test_paper_workflow_is_manual_and_minimally_permissioned():
    workflow = Path(".github/workflows/paper-trading.yml").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "\n  push:" not in workflow
    assert "\n  pull_request:" not in workflow
    assert "permissions:\n  actions: read\n  contents: read" in workflow
    assert "secrets.BROKER_API_KEY" not in workflow
    assert "secrets.LIVE_TRADING_API_KEY" not in workflow
