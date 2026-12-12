"""Golden Query Invariant at the canonical temporal-model layer (pure Python)."""
from datetime import datetime, timezone
from quant_next.truth.pit_model import PITRevision, TemporalMode, select_revision
def _rev(rid,avail,eff_from,eff_to=None,ingested=None,payload=None,supersedes=None,vendor=None):
    return PITRevision(revision_id=rid,entity_key="E1",record_type="fundamental",payload=payload or {"v":rid},
        effective_from=eff_from,effective_to=eff_to,public_available_at=avail,vendor_available_at=vendor,
        system_ingested_at=ingested or avail,revision_recorded_at=avail,supersedes_revision_id=supersedes)
D=lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
class TestGoldenQuery:
    def test_future_append_does_not_change_history(self):
        r1=_rev("r1",D("2024-01-01T18:00"),D("2024-01-01")); revs=[r1]
        before=select_revision(revs,"E1","fundamental",D("2024-06-01"))
        revs.append(_rev("r2",D("2025-01-01T18:00"),D("2025-01-01")))
        after=select_revision(revs,"E1","fundamental",D("2024-06-01"))
        assert before.revision_id==after.revision_id=="r1"
    def test_corrupted_future_revision_ignored(self):
        r1=_rev("r1",D("2024-01-01T18:00"),D("2024-01-01"))
        revs=[r1,_rev("bad",D("2025-01-01"),D("2024-01-01"),payload={"corrupt":True})]
        assert select_revision(revs,"E1","fundamental",D("2024-06-01")).revision_id=="r1"
    def test_latest_eligible_revision_selected(self):
        r1=_rev("r1",D("2024-01-01"),D("2024-01-01")); r2=_rev("r2",D("2024-03-01"),D("2024-01-01"),supersedes="r1",payload={"restated":True})
        revs=[r1,r2]
        assert select_revision(revs,"E1","fundamental",D("2024-06-01")).revision_id=="r2"
        assert select_revision(revs,"E1","fundamental",D("2024-02-01")).revision_id=="r1"
    def test_system_replay_vs_historical_public(self):
        r=_rev("r1",D("2024-01-01"),D("2024-01-01"),ingested=D("2024-05-01")); revs=[r]
        assert select_revision(revs,"E1","fundamental",D("2024-04-01"),mode=TemporalMode.HISTORICAL_PUBLIC).revision_id=="r1"
        assert select_revision(revs,"E1","fundamental",D("2024-04-01"),mode=TemporalMode.SYSTEM_REPLAY) is None
        assert select_revision(revs,"E1","fundamental",D("2024-06-01"),mode=TemporalMode.SYSTEM_REPLAY).revision_id=="r1"
    def test_require_vendor_gate(self):
        r=_rev("r1",D("2024-01-01"),D("2024-01-01"),vendor=D("2024-07-01")); revs=[r]
        assert select_revision(revs,"E1","fundamental",D("2024-06-01"),require_vendor=True) is None
        assert select_revision(revs,"E1","fundamental",D("2024-08-01"),require_vendor=True).revision_id=="r1"
    def test_missing_public_availability_excluded(self):
        r=PITRevision(revision_id="r1",entity_key="E1",record_type="fundamental",payload={},effective_from=D("2024-01-01"),
            system_ingested_at=D("2024-01-01"),revision_recorded_at=D("2024-01-01"),public_available_at=None)
        assert select_revision([r],"E1","fundamental",D("2024-06-01")) is None
    def test_effective_window_respected(self):
        r=_rev("r1",D("2024-01-01"),D("2024-01-01"),eff_to=D("2024-06-01"))
        assert select_revision([r],"E1","fundamental",D("2024-07-01"),effective_at=D("2024-07-01")) is None
