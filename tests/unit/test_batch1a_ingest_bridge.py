"""Batch 1A ingestion->PIT bridge CONTRACT tests via a recording store double (no DuckDB)."""
from datetime import date
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.providers.raw_archive import RawArchive
from quant_next.truth.identity_resolver import PITIdentityResolver
LEG=("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
     "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,01-JAN-2024,5000,INE002A01018\n"
     "NOISIN,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,\n")
WRONG=LEG.replace("01-JAN-2024","15-JAN-2024")
class RecordingStore:
    def __init__(self): self.raw={}; self.eod=[]; self.issues=[]; self.revisions=[]
    def store_raw_file(self,data,source_id,original_name,**kw):
        import hashlib; h=hashlib.sha256(data).hexdigest(); self.raw[h]=(data,kw); return h
    def read_raw_file(self,file_hash):
        if file_hash not in self.raw: raise KeyError(file_hash)
        return self.raw[file_hash][0]
    def insert_eod(self,row): self.eod.append(row); return True
    def record_quality_issue(self,**kw): self.issues.append(kw)
    def append_revision(self,rev): self.revisions.append(rev); return rev.revision_id
def _engine(tmp_path,store):
    return NSEIngestionEngine(archive=RawArchive(tmp_path),pit_store=store,identity_resolver=PITIdentityResolver(store=store))
class TestBridgePersistence:
    def test_rows_persisted_with_identity(self,tmp_path):
        store=RecordingStore(); f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        res=_engine(tmp_path,store).ingest_file(f,date(2024,1,1))
        assert res.observations==2 and res.rows_persisted==2 and len(store.eod)==2
        rel=next(r for r in store.eod if r["symbol"]=="RELIANCE")
        assert rel["identity_resolved"] is True and rel["isin"]=="INE002A01018" and rel["instrument_id"] and rel["exchange"]=="NSE"
        noi=next(r for r in store.eod if r["symbol"]=="NOISIN")
        assert noi["identity_resolved"] is False and noi["instrument_id"] is None and res.identity_unresolved==1
        assert any(rv.record_type=="security_master" for rv in store.revisions)
    def test_quarantine_on_date_mismatch(self,tmp_path):
        store=RecordingStore(); f=tmp_path/"PR010124.csv"; f.write_text(WRONG)
        res=_engine(tmp_path,store).ingest_file(f,date(2024,1,1))
        assert res.date_mismatch and res.quarantined and res.rows_persisted==0 and len(store.eod)==0
        assert store.raw and any(i["category"]=="date_mismatch" for i in store.issues)
    def test_persistent_dedup_across_engines(self,tmp_path):
        store=RecordingStore(); f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        r1=_engine(tmp_path,store).ingest_file(f,date(2024,1,1)); r2=_engine(tmp_path,store).ingest_file(f,date(2024,1,1))
        assert not r1.skipped_duplicate and r2.skipped_duplicate and len(store.eod)==2
    def test_parse_errors_recorded(self,tmp_path):
        store=RecordingStore(); bad=LEG+"BAD,EQ,abc,110,90,105,,,1000,100000,01-JAN-2024,10,\n"
        f=tmp_path/"PR010124.csv"; f.write_text(bad)
        res=_engine(tmp_path,store).ingest_file(f,date(2024,1,1))
        assert res.parse_errors>=1 and any(i["category"]=="invalid_numeric" for i in store.issues)
    def test_availability_approximation_flagged(self,tmp_path):
        store=RecordingStore(); f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        _engine(tmp_path,store).ingest_file(f,date(2024,1,1))
        assert any(i["category"]=="availability_approximation" for i in store.issues)
class TestLegacyMode:
    def test_archive_only_no_persistence(self,tmp_path):
        f=tmp_path/"PR010124.csv"; f.write_text(LEG)
        res=NSEIngestionEngine(archive=RawArchive(tmp_path)).ingest_file(f,date(2024,1,1))
        assert res.observations==2 and res.rows_persisted==0 and not res.quarantined
    def test_requires_archive_or_store(self):
        import pytest
        with pytest.raises(ValueError): NSEIngestionEngine()
