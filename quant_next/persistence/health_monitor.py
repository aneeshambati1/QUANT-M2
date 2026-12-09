"""Operational health monitoring and alerting.

Tracks system vitals: accounting integrity, event delivery failures,
risk kernel status, data freshness, and position reconciliation.
Produces structured health reports suitable for external monitoring.

Does NOT take autonomous corrective action. Alerts only.
"""

import logging
from datetime import datetime, date
from decimal import Decimal
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field
from enum import Enum

logger = logging.getLogger(__name__)


class HealthStatus(Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HealthCheckResult:
    component: str
    status: HealthStatus
    message: str
    checked_at: str
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SystemHealthReport:
    overall_status: HealthStatus
    checks: List[HealthCheckResult]
    generated_at: str
    actionable_alerts: List[str]


class HealthMonitor:
    def __init__(self):
        self._checks: List[HealthCheckResult] = []

    def check_accounting_integrity(self, validation_errors: List[str]) -> HealthCheckResult:
        status = HealthStatus.HEALTHY if not validation_errors else HealthStatus.CRITICAL
        msg = "Accounting identity holds" if not validation_errors else f"{len(validation_errors)} integrity violations"
        result = HealthCheckResult(component="accounting", status=status, message=msg,
                                   checked_at=datetime.utcnow().isoformat(),
                                   details={"errors": validation_errors})
        self._checks.append(result)
        return result

    def check_event_delivery(self, critical_failures: int, total_events: int) -> HealthCheckResult:
        if critical_failures > 0:
            status, msg = HealthStatus.CRITICAL, f"{critical_failures} critical delivery failures"
        elif total_events == 0:
            status, msg = HealthStatus.UNKNOWN, "No events processed yet"
        else:
            status, msg = HealthStatus.HEALTHY, f"All {total_events} events delivered"
        result = HealthCheckResult(component="event_store", status=status, message=msg,
                                   checked_at=datetime.utcnow().isoformat(),
                                   details={"critical_failures": critical_failures, "total_events": total_events})
        self._checks.append(result)
        return result

    def check_risk_kernel(self, is_halted: bool, halt_reason: str, drawdown: Decimal) -> HealthCheckResult:
        if is_halted:
            status, msg = HealthStatus.CRITICAL, f"Risk kernel HALTED: {halt_reason}"
        elif drawdown > Decimal("0.10"):
            status, msg = HealthStatus.DEGRADED, f"Elevated drawdown: {drawdown:.2%}"
        else:
            status, msg = HealthStatus.HEALTHY, f"Risk kernel active, drawdown={drawdown:.2%}"
        result = HealthCheckResult(component="risk_kernel", status=status, message=msg,
                                   checked_at=datetime.utcnow().isoformat(),
                                   details={"halted": is_halted, "drawdown": str(drawdown)})
        self._checks.append(result)
        return result

    def check_data_freshness(self, last_data_date: Optional[date], expected_date: date) -> HealthCheckResult:
        if last_data_date is None:
            status, msg = HealthStatus.UNKNOWN, "No data ingested"
        elif (expected_date - last_data_date).days > 3:
            status, msg = HealthStatus.DEGRADED, f"Data stale: last={last_data_date}, expected={expected_date}"
        else:
            status, msg = HealthStatus.HEALTHY, f"Data fresh: last={last_data_date}"
        result = HealthCheckResult(component="data_pipeline", status=status, message=msg,
                                   checked_at=datetime.utcnow().isoformat(),
                                   details={"last_date": str(last_data_date) if last_data_date else None})
        self._checks.append(result)
        return result

    def generate_report(self) -> SystemHealthReport:
        statuses = [c.status for c in self._checks]
        if HealthStatus.CRITICAL in statuses:
            overall = HealthStatus.CRITICAL
        elif HealthStatus.DEGRADED in statuses:
            overall = HealthStatus.DEGRADED
        elif HealthStatus.UNKNOWN in statuses:
            overall = HealthStatus.UNKNOWN
        else:
            overall = HealthStatus.HEALTHY
        alerts = [f"[{c.component}] {c.message}" for c in self._checks
                  if c.status in (HealthStatus.CRITICAL, HealthStatus.DEGRADED)]
        report = SystemHealthReport(overall_status=overall, checks=list(self._checks),
                                    generated_at=datetime.utcnow().isoformat(),
                                    actionable_alerts=alerts)
        self._checks.clear()
        return report
