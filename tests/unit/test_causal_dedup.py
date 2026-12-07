"""Unit tests for causal deduplication."""

import pytest
from datetime import datetime
from uuid import uuid4

from quant_next.research.causal_dedup import (
    CausalDeduplicator, CausalSourceType
)


class TestCausalDeduplicator:
    
    def setup_method(self):
        self.dedup = CausalDeduplicator()
    
    def test_register_source(self):
        source_id = self.dedup.register_source(
            source_type=CausalSourceType.EARNINGS_RELEASE,
            entity_id="INE002A01018",
            event_date=datetime(2020, 6, 15),
            description="Q1 FY21 earnings"
        )
        assert source_id is not None
    
    def test_duplicate_source_returns_same_id(self):
        id1 = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE,
            "INE002A01018",
            datetime(2020, 6, 15)
        )
        id2 = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE,
            "INE002A01018",
            datetime(2020, 6, 15)
        )
        assert id1 == id2
    
    def test_different_dates_are_different_sources(self):
        id1 = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE,
            "INE002A01018",
            datetime(2020, 6, 15)
        )
        id2 = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE,
            "INE002A01018",
            datetime(2020, 9, 15)
        )
        assert id1 != id2
    
    def test_link_and_siblings(self):
        source_id = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE,
            "INE002A01018",
            datetime(2020, 6, 15)
        )
        
        obs1 = uuid4()
        obs2 = uuid4()
        obs3 = uuid4()
        
        self.dedup.link_observation(obs1, source_id, "disclosure_flow")
        self.dedup.link_observation(obs2, source_id, "fundamental_inflection")
        self.dedup.link_observation(obs3, source_id, "residual_momentum")
        
        siblings = self.dedup.get_sibling_observations(obs1)
        assert len(siblings) == 2
        assert obs2 in siblings
        assert obs3 in siblings
    
    def test_independent_groups(self):
        src1 = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE, "SEC_A", datetime(2020, 6, 15)
        )
        src2 = self.dedup.register_source(
            CausalSourceType.INDEX_REBALANCE, "NIFTY50", datetime(2020, 6, 15)
        )
        
        obs_a1 = uuid4()
        obs_a2 = uuid4()
        obs_b1 = uuid4()
        
        self.dedup.link_observation(obs_a1, src1, "family_1")
        self.dedup.link_observation(obs_a2, src1, "family_2")
        self.dedup.link_observation(obs_b1, src2, "family_3")
        
        groups = self.dedup.get_independent_groups([obs_a1, obs_a2, obs_b1])
        
        # Should be 2 groups: {obs_a1, obs_a2} and {obs_b1}
        assert len(groups) == 2
    
    def test_independent_evidence_count(self):
        src = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE, "SEC_A", datetime(2020, 6, 15)
        )
        
        obs_ids = [uuid4() for _ in range(5)]
        for oid in obs_ids:
            self.dedup.link_observation(oid, src, "different_family")
        
        # 5 observations but only 1 independent source
        assert self.dedup.count_independent_evidence(obs_ids) == 1
    
    def test_multi_family_detection(self):
        src = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE, "SEC_A", datetime(2020, 6, 15)
        )
        
        self.dedup.link_observation(uuid4(), src, "family_a")
        self.dedup.link_observation(uuid4(), src, "family_b")
        
        multi = self.dedup.get_multi_family_sources()
        assert len(multi) == 1
        assert set(multi[0][1]) == {"family_a", "family_b"}
    
    def test_statistics(self):
        src = self.dedup.register_source(
            CausalSourceType.EARNINGS_RELEASE, "SEC_A", datetime(2020, 6, 15)
        )
        self.dedup.link_observation(uuid4(), src, "f1")
        self.dedup.link_observation(uuid4(), src, "f2")
        
        stats = self.dedup.get_statistics()
        assert stats['total_observations'] == 2
        assert stats['unique_causal_sources'] == 1
        assert stats['independence_ratio'] == 0.5
