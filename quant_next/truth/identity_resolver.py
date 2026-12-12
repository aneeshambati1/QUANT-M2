"""Deterministic security identity resolution (Stage 1, Batch 1A).

Stable ISIN-keyed instrument id via uuid5 (never hash()). Issuer identity is NOT
fabricated from an ISIN (issuer_id stays None until a verified mapping exists).
Rows without a valid ISIN are retained UNRESOLVED (instrument_id=None). No DuckDB
dependency; optional PIT-store registration is duck-typed.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Optional
from uuid import UUID, uuid5
from quant_next.truth.pit_model import PITRevision, make_revision_id

PROJECT_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")

def isin_checksum_ok(value: str) -> bool:
    v = value.strip().upper()
    if len(v) != 12 or not v[:2].isalpha() or not v[2:].isalnum() or not v[-1].isdigit():
        return False
    expanded = "".join(str(int(c, 36)) for c in v)
    total = 0
    for i, ch in enumerate(reversed(expanded)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9: d -= 9
        total += d
    return total % 10 == 0

def normalize_isin(value: Optional[str]) -> Optional[str]:
    if not value: return None
    v = value.strip().upper()
    if len(v) != 12 or not v[:2].isalpha() or not v[2:].isalnum(): return None
    if not isin_checksum_ok(v): return None
    return v

def instrument_id_for(exchange: str, isin: str) -> str:
    return uuid5(PROJECT_NAMESPACE, f"{exchange.upper()}|ISIN|{isin.upper()}").hex

@dataclass(frozen=True)
class IdentityResolution:
    exchange: str
    symbol: str
    isin: Optional[str]
    instrument_id: Optional[str]
    issuer_id: Optional[str]
    identity_resolved: bool
    provisional: bool

def resolve_identity(exchange: str, isin: Optional[str], symbol: str) -> IdentityResolution:
    ex = exchange.upper(); norm = normalize_isin(isin)
    if norm is not None:
        return IdentityResolution(ex, symbol, norm, instrument_id_for(ex, norm), None, True, False)
    return IdentityResolution(ex, symbol, None, None, None, False, True)

class PITIdentityResolver:
    def __init__(self, store: Optional[Any] = None, source_id: str = "nse_bhavcopy"):
        self._store = store; self._source_id = source_id; self._registered: set = set()
    def register(self, resolution: IdentityResolution, trade_date: date,
                 source_file_hash: Optional[str] = None) -> Optional[str]:
        if not resolution.identity_resolved or resolution.instrument_id is None:
            return None
        if self._store is None:
            return resolution.instrument_id
        key = (resolution.instrument_id, resolution.symbol, trade_date.isoformat())
        if key in self._registered:
            return resolution.instrument_id
        eff = datetime.combine(trade_date, datetime.min.time(), tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        payload = {"instrument_id": resolution.instrument_id, "issuer_id": resolution.issuer_id,
                   "isin": resolution.isin, "exchange": resolution.exchange,
                   "symbol": resolution.symbol, "series": None, "identity_grade": "isin_validated"}
        rid = make_revision_id(resolution.instrument_id, "security_master", source_file_hash or "",
                               now, nonce=f"{resolution.symbol}|{trade_date.isoformat()}")
        rev = PITRevision(revision_id=rid, entity_key=resolution.instrument_id,
                          record_type="security_master", payload=payload, effective_from=eff,
                          system_ingested_at=now, revision_recorded_at=now, public_available_at=eff,
                          source_id=self._source_id, source_hash=source_file_hash,
                          availability_uncertain=False)
        self._store.append_revision(rev); self._registered.add(key)
        return resolution.instrument_id
