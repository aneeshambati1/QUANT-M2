"""Data quality validation and monitoring."""

from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional
from enum import Enum
import logging

from quant_next.core.enums import DataQualityStatus
from quant_next.core.exceptions import DataQualityError

logger = logging.getLogger(__name__)


class QualityCheckType(Enum):
    """Types of data quality checks."""
    COMPLETENESS = "completeness"
    TIMELINESS = "timeliness"
    CONSISTENCY = "consistency"
    ACCURACY = "accuracy"
    UNIQUENESS = "uniqueness"


class DataQualityMonitor:
    """Monitor and validate data quality across the system.
    
    Performs continuous quality checks and maintains quality metrics.
    """
    
    def __init__(self):
        self._quality_scores: Dict[str, float] = {}
        self._check_results: List[Dict[str, Any]] = []
    
    def check_completeness(self, data_points: List[Any],
                          expected_count: int,
                          entity_id: str) -> DataQualityStatus:
        """Check data completeness.
        
        Args:
            data_points: Available data points
            expected_count: Expected number of points
            entity_id: Entity being checked
            
        Returns:
            Quality status
        """
        actual_count = len(data_points)
        completeness_ratio = actual_count / expected_count if expected_count > 0 else 0
        
        if completeness_ratio >= 0.95:
            status = DataQualityStatus.VALID
        elif completeness_ratio >= 0.80:
            status = DataQualityStatus.SUSPECT
        else:
            status = DataQualityStatus.MISSING
        
        self._record_check(
            entity_id=entity_id,
            check_type=QualityCheckType.COMPLETENESS,
            status=status,
            details={
                'actual': actual_count,
                'expected': expected_count,
                'ratio': completeness_ratio
            }
        )
        
        return status
    
    def check_timeliness(self, last_update: datetime,
                        max_staleness: timedelta,
                        entity_id: str) -> DataQualityStatus:
        """Check data timeliness.
        
        Args:
            last_update: Last update timestamp
            max_staleness: Maximum allowed staleness
            entity_id: Entity being checked
            
        Returns:
            Quality status
        """
        now = datetime.utcnow()
        staleness = now - last_update
        
        if staleness <= max_staleness:
            status = DataQualityStatus.VALID
        elif staleness <= max_staleness * 2:
            status = DataQualityStatus.STALE
        else:
            status = DataQualityStatus.INVALID
        
        self._record_check(
            entity_id=entity_id,
            check_type=QualityCheckType.TIMELINESS,
            status=status,
            details={
                'last_update': last_update.isoformat(),
                'staleness_seconds': staleness.total_seconds(),
                'max_staleness_seconds': max_staleness.total_seconds()
            }
        )
        
        return status
    
    def check_consistency(self, values: List[float],
                         tolerance: float,
                         entity_id: str) -> DataQualityStatus:
        """Check data consistency (no extreme outliers).
        
        Args:
            values: Data values to check
            tolerance: Tolerance for outlier detection (in std devs)
            entity_id: Entity being checked
            
        Returns:
            Quality status
        """
        if len(values) < 3:
            return DataQualityStatus.VALID
        
        mean_val = sum(values) / len(values)
        variance = sum((x - mean_val) ** 2 for x in values) / len(values)
        std_dev = variance ** 0.5
        
        if std_dev == 0:
            return DataQualityStatus.VALID
        
        outliers = [v for v in values if abs(v - mean_val) > tolerance * std_dev]
        
        if len(outliers) == 0:
            status = DataQualityStatus.VALID
        elif len(outliers) <= len(values) * 0.05:  # 5% outliers OK
            status = DataQualityStatus.SUSPECT
        else:
            status = DataQualityStatus.INVALID
        
        self._record_check(
            entity_id=entity_id,
            check_type=QualityCheckType.CONSISTENCY,
            status=status,
            details={
                'mean': mean_val,
                'std_dev': std_dev,
                'outlier_count': len(outliers),
                'tolerance': tolerance
            }
        )
        
        return status
    
    def check_duplicates(self, identifiers: List[str],
                        entity_id: str) -> DataQualityStatus:
        """Check for duplicate records.
        
        Args:
            identifiers: List of record identifiers
            entity_id: Entity being checked
            
        Returns:
            Quality status
        """
        unique_ids = set(identifiers)
        duplicate_count = len(identifiers) - len(unique_ids)
        
        if duplicate_count == 0:
            status = DataQualityStatus.VALID
        elif duplicate_count <= len(identifiers) * 0.01:  # 1% duplicates OK
            status = DataQualityStatus.SUSPECT
        else:
            status = DataQualityStatus.INVALID
        
        self._record_check(
            entity_id=entity_id,
            check_type=QualityCheckType.UNIQUENESS,
            status=status,
            details={
                'total': len(identifiers),
                'unique': len(unique_ids),
                'duplicates': duplicate_count
            }
        )
        
        return status
    
    def _record_check(self, entity_id: str, check_type: QualityCheckType,
                     status: DataQualityStatus, details: Dict[str, Any]) -> None:
        """Record a quality check result."""
        result = {
            'timestamp': datetime.utcnow(),
            'entity_id': entity_id,
            'check_type': check_type.value,
            'status': status.value,
            'details': details
        }
        self._check_results.append(result)
        
        # Update quality score
        score_map = {
            DataQualityStatus.VALID: 1.0,
            DataQualityStatus.SUSPECT: 0.7,
            DataQualityStatus.STALE: 0.5,
            DataQualityStatus.INVALID: 0.0,
            DataQualityStatus.MISSING: 0.0
        }
        
        if entity_id not in self._quality_scores:
            self._quality_scores[entity_id] = []
        
        self._quality_scores[entity_id].append(score_map[status])
        
        logger.debug(f"Quality check: {entity_id} {check_type.value} = {status.value}")
    
    def get_quality_score(self, entity_id: str) -> float:
        """Get aggregate quality score for an entity.
        
        Args:
            entity_id: Entity identifier
            
        Returns:
            Quality score (0.0 to 1.0)
        """
        if entity_id not in self._quality_scores:
            return 0.0
        
        scores = self._quality_scores[entity_id]
        if not scores:
            return 0.0
        
        return sum(scores) / len(scores)
    
    def get_recent_issues(self, entity_id: str, 
                         limit: int = 10) -> List[Dict[str, Any]]:
        """Get recent quality issues for an entity.
        
        Args:
            entity_id: Entity identifier
            limit: Maximum number of issues to return
            
        Returns:
            List of quality check results with non-VALID status
        """
        issues = [
            r for r in self._check_results
            if r['entity_id'] == entity_id and r['status'] != DataQualityStatus.VALID.value
        ]
        
        # Sort by timestamp descending
        issues.sort(key=lambda x: x['timestamp'], reverse=True)
        
        return issues[:limit]
    
    def generate_report(self) -> Dict[str, Any]:
        """Generate overall data quality report.
        
        Returns:
            Comprehensive quality report
        """
        report = {
            'generated_at': datetime.utcnow().isoformat(),
            'total_checks': len(self._check_results),
            'entities_monitored': len(self._quality_scores),
            'summary': {},
            'issues_by_type': {}
        }
        
        # Summary statistics
        status_counts = {}
        for result in self._check_results:
            status = result['status']
            status_counts[status] = status_counts.get(status, 0) + 1
        
        report['summary'] = status_counts
        
        # Issues by check type
        for result in self._check_results:
            if result['status'] != DataQualityStatus.VALID.value:
                check_type = result['check_type']
                if check_type not in report['issues_by_type']:
                    report['issues_by_type'][check_type] = 0
                report['issues_by_type'][check_type] += 1
        
        return report
