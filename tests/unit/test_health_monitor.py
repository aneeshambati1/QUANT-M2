"""Unit tests for HealthMonitor operational monitoring."""
import pytest
from datetime import date
from decimal import Decimal
from quant_next.persistence.health_monitor import HealthMonitor, HealthStatus

class TestHealthChecks:
    def test_healthy_accounting(self):
        hm = HealthMonitor()
        assert hm.check_accounting_integrity([]).status == HealthStatus.HEALTHY

    def test_critical_accounting(self):
        hm = HealthMonitor()
        assert hm.check_accounting_integrity(["NAV mismatch"]).status == HealthStatus.CRITICAL

    def test_risk_halted_is_critical(self):
        hm = HealthMonitor()
        assert hm.check_risk_kernel(True, "drawdown breach", Decimal("0.15")).status == HealthStatus.CRITICAL

    def test_elevated_drawdown_degraded(self):
        hm = HealthMonitor()
        assert hm.check_risk_kernel(False, "", Decimal("0.12")).status == HealthStatus.DEGRADED

    def test_stale_data_degraded(self):
        hm = HealthMonitor()
        assert hm.check_data_freshness(date(2024, 1, 1), date(2024, 1, 10)).status == HealthStatus.DEGRADED

    def test_fresh_data_healthy(self):
        hm = HealthMonitor()
        assert hm.check_data_freshness(date(2024, 1, 9), date(2024, 1, 10)).status == HealthStatus.HEALTHY

class TestReportGeneration:
    def test_overall_critical_if_any_critical(self):
        hm = HealthMonitor()
        hm.check_accounting_integrity([])
        hm.check_risk_kernel(True, "halted", Decimal("0.2"))
        report = hm.generate_report()
        assert report.overall_status == HealthStatus.CRITICAL
        assert len(report.actionable_alerts) >= 1

    def test_overall_healthy_when_all_pass(self):
        hm = HealthMonitor()
        hm.check_accounting_integrity([])
        hm.check_event_delivery(0, 100)
        hm.check_risk_kernel(False, "", Decimal("0.02"))
        report = hm.generate_report()
        assert report.overall_status == HealthStatus.HEALTHY
        assert report.actionable_alerts == []

    def test_report_clears_after_generation(self):
        hm = HealthMonitor()
        hm.check_accounting_integrity([])
        hm.generate_report()
        assert len(hm.generate_report().checks) == 0
