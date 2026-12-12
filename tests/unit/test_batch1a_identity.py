"""Batch 1A identity invariants (D2)."""
import os, subprocess, sys
from quant_next.truth.identity_resolver import resolve_identity, instrument_id_for, normalize_isin, isin_checksum_ok
REPO_ROOT=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
class TestDeterministicIdentity:
    def test_stable_across_calls(self):
        a=instrument_id_for("NSE","INE002A01018"); b=instrument_id_for("NSE","INE002A01018")
        assert a==b and len(a)==32
    def test_stable_across_processes(self):
        code="from quant_next.truth.identity_resolver import instrument_id_for;print(instrument_id_for('NSE','INE002A01018'))"
        out=subprocess.run([sys.executable,"-c",code],capture_output=True,text=True,cwd=REPO_ROOT)
        assert out.stdout.strip()==instrument_id_for("NSE","INE002A01018")
    def test_rename_keeps_instrument(self):
        r1=resolve_identity("NSE","INE002A01018","RELIANCE"); r2=resolve_identity("NSE","INE002A01018","RELIANCE_NEW")
        assert r1.instrument_id==r2.instrument_id and r1.identity_resolved and r2.identity_resolved
    def test_different_isin_different_instrument(self):
        assert resolve_identity("NSE","INE002A01018","A").instrument_id!=resolve_identity("NSE","INE467B01029","B").instrument_id
class TestNoFabrication:
    def test_issuer_not_fabricated(self):
        assert resolve_identity("NSE","INE002A01018","RELIANCE").issuer_id is None
    def test_unresolved_no_id(self):
        r=resolve_identity("NSE",None,"NOISIN"); assert r.instrument_id is None and not r.identity_resolved and r.provisional
    def test_invalid_isin_unresolved(self):
        r=resolve_identity("NSE","INE002A01019","BAD"); assert r.instrument_id is None and not r.identity_resolved
class TestISINChecksum:
    def test_known_valid(self):
        for isin in ("INE002A01018","INE467B01029","INE009A01021","US0378331005"):
            assert isin_checksum_ok(isin) and normalize_isin(isin)==isin
    def test_tampered_rejected(self):
        assert not isin_checksum_ok("INE002A01019") and normalize_isin("INE002A01019") is None
    def test_numeric_code_rejected(self):
        assert normalize_isin("123456") is None
