"""Unit tests for bi-temporal data store."""

import pytest
from datetime import datetime, timedelta
from uuid import uuid4

from quant_next.truth.bi_temporal import BiTemporalStore, BiTemporalRecord
from quant_next.core.exceptions import PointInTimeError


class TestBiTemporalStore:
    """Test suite for BiTemporalStore."""
    
    def test_add_and_query_single_record(self):
        """Test adding and querying a single record."""
        store = BiTemporalStore()
        
        record = BiTemporalRecord(
            record_id=uuid4(),
            entity_id="TEST001",
            record_type="price",
            valid_from=datetime(2020, 1, 1, 9, 0),
            valid_to=None,
            observed_at=datetime(2020, 1, 1, 9, 0),
            data={'close': 100.0},
            source="test"
        )
        
        store.add_record(record)
        
        # Query at valid time
        result = store.query_at("TEST001", "price", datetime(2020, 1, 1, 10, 0))
        assert result is not None
        assert result.data['close'] == 100.0
        
        # Query before valid time
        result = store.query_at("TEST001", "price", datetime(2020, 1, 1, 8, 0))
        assert result is None
    
    def test_supersession(self):
        """Test record supersession."""
        store = BiTemporalStore()
        
        # Add initial record
        record1 = BiTemporalRecord(
            record_id=uuid4(),
            entity_id="TEST001",
            record_type="price",
            valid_from=datetime(2020, 1, 1, 9, 0),
            valid_to=None,
            observed_at=datetime(2020, 1, 1, 9, 0),
            data={'close': 100.0},
            source="test"
        )
        store.add_record(record1)
        
        # Add superseding record
        record2 = BiTemporalRecord(
            record_id=uuid4(),
            entity_id="TEST001",
            record_type="price",
            valid_from=datetime(2020, 1, 1, 15, 0),
            valid_to=None,
            observed_at=datetime(2020, 1, 1, 15, 0),
            data={'close': 105.0},
            source="test"
        )
        store.add_record(record2)
        
        # Query before supersession
        result = store.query_at("TEST001", "price", datetime(2020, 1, 1, 12, 0))
        assert result.data['close'] == 100.0
        
        # Query after supersession
        result = store.query_at("TEST001", "price", datetime(2020, 1, 1, 16, 0))
        assert result.data['close'] == 105.0
        
        # Verify first record was superseded
        history = store.get_history("TEST001", "price")
        assert len(history) == 2
        assert history[0].valid_to == datetime(2020, 1, 1, 15, 0)
    
    def test_query_range(self):
        """Test range queries."""
        store = BiTemporalStore()
        
        # Add multiple records
        for i in range(5):
            record = BiTemporalRecord(
                record_id=uuid4(),
                entity_id="TEST001",
                record_type="price",
                valid_from=datetime(2020, 1, 1, 9 + i, 0),
                valid_to=None,
                observed_at=datetime(2020, 1, 1, 9 + i, 0),
                data={'close': 100.0 + i},
                source="test"
            )
            store.add_record(record)
        
        # Query range
        results = store.query_range(
            "TEST001", "price",
            datetime(2020, 1, 1, 10, 0),
            datetime(2020, 1, 1, 12, 0)
        )
        
        assert len(results) == 3  # Records at 10, 11, 12
    
    def test_invalid_temporal_structure(self):
        """Test rejection of invalid temporal structure."""
        store = BiTemporalStore()
        
        # valid_from after observed_at should fail
        record = BiTemporalRecord(
            record_id=uuid4(),
            entity_id="TEST001",
            record_type="price",
            valid_from=datetime(2020, 1, 2, 9, 0),  # Future
            valid_to=None,
            observed_at=datetime(2020, 1, 1, 9, 0),  # Past
            data={'close': 100.0},
            source="test"
        )
        
        with pytest.raises(PointInTimeError):
            store.add_record(record)
    
    def test_no_lookahead_verification(self):
        """Test look-ahead verification."""
        store = BiTemporalStore()
        
        # Add record with future publication time
        class MockData:
            publication_time = datetime(2020, 1, 2, 9, 0)
        
        record = BiTemporalRecord(
            record_id=uuid4(),
            entity_id="TEST001",
            record_type="price",
            valid_from=datetime(2020, 1, 1, 9, 0),
            valid_to=None,
            observed_at=datetime(2020, 1, 1, 9, 0),
            data=MockData(),
            source="test"
        )
        
        store.add_record(record)
        
        # Should detect look-ahead violation
        is_clean = store.verify_no_lookahead(datetime(2020, 1, 1, 10, 0))
        assert not is_clean
