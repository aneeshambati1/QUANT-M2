"""Persistent append-only PIT store: DuckDB catalogue + Parquet facts + raw archive.

Stage 1B canonical production/historical data foundation. The DuckDB current-state
view is a CACHE rebuildable from immutable revisions and raw files; never the sole
source of truth. No float for exact money: monetary columns use DECIMAL.
"""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4
import duckdb
from quant_next.truth.pit_model import (
    PITRevision, TemporalMode, select_revision, reconstruct_history, to_utc,
)

SCHEMA_VERSION = "1.3"

_DDL = """
CREATE TABLE IF NOT EXISTS pit_revisions (
    revision_id VARCHAR PRIMARY KEY, entity_key VARCHAR NOT NULL,
    record_type VARCHAR NOT NULL, payload_json VARCHAR NOT NULL,
    effective_from TIMESTAMP NOT NULL, effective_to TIMESTAMP,
    public_available_at TIMESTAMP, vendor_available_at TIMESTAMP,
    system_ingested_at TIMESTAMP NOT NULL, revision_recorded_at TIMESTAMP NOT NULL,
    source_published_at TIMESTAMP, source_timezone VARCHAR,
    supersedes_revision_id VARCHAR, source_id VARCHAR NOT NULL,
    source_hash VARCHAR, revision_reason VARCHAR,
    availability_uncertain BOOLEAN NOT NULL DEFAULT FALSE, schema_version VARCHAR NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pit_entity ON pit_revisions(entity_key, record_type);
CREATE TABLE IF NOT EXISTS tax_policy_revisions (
    policy_id VARCHAR PRIMARY KEY,
    family_id VARCHAR NOT NULL,
    revision_number INTEGER NOT NULL,
    jurisdiction VARCHAR NOT NULL,
    asset_class VARCHAR NOT NULL,
    policy_scope VARCHAR NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE,
    public_available_at TIMESTAMP NOT NULL,
    system_ingested_at TIMESTAMP NOT NULL,
    grade VARCHAR NOT NULL,
    payload_json VARCHAR NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tax_policy_lookup
ON tax_policy_revisions(jurisdiction, asset_class, policy_scope, effective_from, effective_to);
CREATE TABLE IF NOT EXISTS fact_source_files (
    file_hash VARCHAR PRIMARY KEY, source_id VARCHAR NOT NULL, requested_date DATE,
    internal_date DATE, original_name VARCHAR, byte_length BIGINT NOT NULL,
    http_status INTEGER, parser_version VARCHAR, schema_version VARCHAR,
    license_tag VARCHAR, acquired_method VARCHAR, ingested_at TIMESTAMP NOT NULL,
    supersedes_hash VARCHAR, storage_path VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS fact_ingestion_runs (
    run_id VARCHAR PRIMARY KEY, started_at TIMESTAMP NOT NULL, finished_at TIMESTAMP,
    source_id VARCHAR NOT NULL, parser_version VARCHAR, schema_version VARCHAR,
    files_seen INTEGER DEFAULT 0, rows_ok INTEGER DEFAULT 0, rows_error INTEGER DEFAULT 0,
    git_commit VARCHAR, notes VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_schema_versions (
    schema_version VARCHAR PRIMARY KEY, applied_at TIMESTAMP NOT NULL,
    ddl_hash VARCHAR NOT NULL, description VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_eod_ohlcv_raw (
    instrument_id VARCHAR, issuer_id VARCHAR, isin VARCHAR, exchange VARCHAR NOT NULL,
    symbol VARCHAR, trade_date DATE NOT NULL, series VARCHAR, prev_close DECIMAL(18,4),
    open DECIMAL(18,4), high DECIMAL(18,4), low DECIMAL(18,4), close DECIMAL(18,4),
    last_price DECIMAL(18,4), volume BIGINT, turnover DECIMAL(20,2), num_trades BIGINT,
    deliverable_qty BIGINT, delivery_pct DECIMAL(9,4), trading_status VARCHAR,
    identity_resolved BOOLEAN NOT NULL DEFAULT FALSE, source_file_hash VARCHAR NOT NULL,
    source_id VARCHAR NOT NULL DEFAULT 'unknown',
    parser_version VARCHAR, public_available_at TIMESTAMP, system_ingested_at TIMESTAMP NOT NULL,
    availability_uncertain BOOLEAN NOT NULL DEFAULT TRUE,
    availability_evidence_hash VARCHAR,
    row_fingerprint VARCHAR NOT NULL, UNIQUE(row_fingerprint)
);
CREATE TABLE IF NOT EXISTS fact_corporate_action_revisions (
    revision_id VARCHAR PRIMARY KEY, action_id VARCHAR NOT NULL,
    revision_number INTEGER NOT NULL, instrument_id VARCHAR NOT NULL,
    source_id VARCHAR NOT NULL, source_hash VARCHAR NOT NULL,
    public_available_at TIMESTAMP, system_ingested_at TIMESTAMP NOT NULL,
    availability_uncertain BOOLEAN NOT NULL DEFAULT TRUE, payload_json VARCHAR NOT NULL,
    UNIQUE(action_id, revision_number)
);
CREATE TABLE IF NOT EXISTS fact_data_quality_issues (
    issue_id VARCHAR PRIMARY KEY, detected_at TIMESTAMP NOT NULL, source_file_hash VARCHAR,
    entity_key VARCHAR, severity VARCHAR NOT NULL, category VARCHAR NOT NULL,
    detail VARCHAR, raw_row_json VARCHAR
);
CREATE TABLE IF NOT EXISTS dim_issuer (
    issuer_id VARCHAR PRIMARY KEY, legal_name VARCHAR, sector VARCHAR,
    recorded_at TIMESTAMP NOT NULL, source_id VARCHAR
);
CREATE TABLE IF NOT EXISTS dim_security_master (
    instrument_id VARCHAR NOT NULL, issuer_id VARCHAR, isin VARCHAR, exchange VARCHAR,
    symbol VARCHAR, scrip_code VARCHAR, series VARCHAR, listing_date DATE, delisting_date DATE,
    delisting_reason VARCHAR, valid_from TIMESTAMP NOT NULL, valid_to TIMESTAMP,
    recorded_at TIMESTAMP NOT NULL, source_id VARCHAR, revision_id VARCHAR,
    PRIMARY KEY (instrument_id, valid_from, revision_id)
);
CREATE TABLE IF NOT EXISTS security_identifier_history (
    instrument_id VARCHAR NOT NULL, identifier_type VARCHAR NOT NULL,
    identifier_value VARCHAR NOT NULL, effective_from TIMESTAMP NOT NULL, effective_to TIMESTAMP,
    public_available_at TIMESTAMP, recorded_at TIMESTAMP NOT NULL, source_id VARCHAR,
    revision_id VARCHAR NOT NULL, PRIMARY KEY (revision_id)
);
CREATE TABLE IF NOT EXISTS security_corporate_lineage (
    lineage_id VARCHAR PRIMARY KEY, predecessor_instrument_id VARCHAR,
    successor_instrument_id VARCHAR, relationship VARCHAR NOT NULL, effective_date DATE,
    ratio VARCHAR, public_available_at TIMESTAMP, recorded_at TIMESTAMP NOT NULL, source_id VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_corporate_actions (
    action_id VARCHAR PRIMARY KEY, instrument_id VARCHAR, issuer_id VARCHAR,
    action_type VARCHAR NOT NULL, announced_at TIMESTAMP, public_available_at TIMESTAMP,
    system_ingested_at TIMESTAMP NOT NULL, ex_date DATE, record_date DATE, effective_date DATE,
    ratio_numerator DECIMAL(18,6), ratio_denominator DECIMAL(18,6), cash_amount DECIMAL(18,4),
    rights_terms VARCHAR, demerger_allocation VARCHAR, successor_isin VARCHAR,
    source_url VARCHAR, source_hash VARCHAR, revision_id VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_surveillance_daily (
    surveillance_id VARCHAR PRIMARY KEY, instrument_id VARCHAR, exchange VARCHAR NOT NULL,
    category VARCHAR NOT NULL, stage VARCHAR, restrictions VARCHAR, announced_at TIMESTAMP,
    public_available_at TIMESTAMP, effective_date DATE NOT NULL, end_date DATE, series VARCHAR,
    price_band VARCHAR, source_circular VARCHAR, source_file_hash VARCHAR,
    system_ingested_at TIMESTAMP NOT NULL, revision_id VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_fundamental_filings (
    filing_id VARCHAR PRIMARY KEY, issuer_id VARCHAR, instrument_id VARCHAR, exchange VARCHAR,
    filing_category VARCHAR, period_end DATE, filing_timestamp TIMESTAMP,
    public_available_at TIMESTAMP, system_ingested_at TIMESTAMP NOT NULL,
    consolidation_type VARCHAR, statement_type VARCHAR, source_format VARCHAR,
    document_hash VARCHAR, supersedes_filing_id VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_fundamental_values_pit (
    value_id VARCHAR PRIMARY KEY, filing_id VARCHAR NOT NULL, issuer_id VARCHAR,
    xbrl_concept VARCHAR, context VARCHAR, unit VARCHAR, scale INTEGER,
    reported_value DECIMAL(24,6), statement_type VARCHAR, consolidation VARCHAR, period_end DATE,
    is_restated BOOLEAN DEFAULT FALSE, public_available_at TIMESTAMP,
    system_ingested_at TIMESTAMP NOT NULL, revision_id VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_shareholding_pit (
    shareholding_id VARCHAR PRIMARY KEY, issuer_id VARCHAR, quarter_end DATE,
    public_available_at TIMESTAMP, promoter_pct DECIMAL(9,4), promoter_pledge_pct DECIMAL(9,4),
    fpi_pct DECIMAL(9,4), dii_pct DECIMAL(9,4), mf_pct DECIMAL(9,4), public_pct DECIMAL(9,4),
    system_ingested_at TIMESTAMP NOT NULL, source_id VARCHAR, revision_id VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_index_constituents_pit (
    membership_id VARCHAR PRIMARY KEY, index_name VARCHAR, instrument_id VARCHAR,
    effective_date DATE, announced_at TIMESTAMP, public_available_at TIMESTAMP, removal_date DATE,
    system_ingested_at TIMESTAMP NOT NULL, source_id VARCHAR, revision_id VARCHAR
);
CREATE TABLE IF NOT EXISTS fact_macro_market_daily (
    series_id VARCHAR NOT NULL, obs_date DATE NOT NULL, value DECIMAL(24,6),
    public_available_at TIMESTAMP, system_ingested_at TIMESTAMP NOT NULL, source_id VARCHAR,
    revision_id VARCHAR, PRIMARY KEY (series_id, obs_date, revision_id)
);
CREATE TABLE IF NOT EXISTS fact_exchange_documents (
    document_id VARCHAR PRIMARY KEY, exchange VARCHAR, instrument_id VARCHAR, issuer_id VARCHAR,
    filing_category VARCHAR, publication_timestamp TIMESTAMP, system_ingested_at TIMESTAMP NOT NULL,
    source_url VARCHAR, document_format VARCHAR, document_hash VARCHAR NOT NULL,
    supersedes_document_id VARCHAR, parser_version VARCHAR, storage_path VARCHAR
);
"""


def _ts(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return to_utc(dt).replace(tzinfo=None)


def _from_ts(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc)


class PersistentPITStore:
    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.raw_dir = self.base_dir / "raw"
        self.parquet_dir = self.base_dir / "parquet"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.parquet_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.base_dir / "pit.duckdb"
        self.con = duckdb.connect(str(self.db_path))
        self.con.execute(_DDL)
        # Upgrade databases created before per-row source attribution.
        self.con.execute(
            "ALTER TABLE fact_eod_ohlcv_raw "
            "ADD COLUMN IF NOT EXISTS source_id VARCHAR DEFAULT 'unknown'"
        )
        self.con.execute(
            "ALTER TABLE fact_eod_ohlcv_raw "
            "ADD COLUMN IF NOT EXISTS availability_uncertain BOOLEAN DEFAULT TRUE"
        )
        self.con.execute(
            "ALTER TABLE fact_eod_ohlcv_raw "
            "ADD COLUMN IF NOT EXISTS availability_evidence_hash VARCHAR"
        )
        ddl_hash = hashlib.sha256(_DDL.encode()).hexdigest()
        self.con.execute("INSERT OR IGNORE INTO fact_schema_versions VALUES (?,?,?,?)",
                         [SCHEMA_VERSION, _ts(datetime.now(timezone.utc)), ddl_hash,
                          "Stage 1 PIT foundation"])

    def store_raw_file(self, data: bytes, source_id: str, original_name: str,
                       requested_date=None, internal_date=None, http_status=None,
                       parser_version=None, license_tag="UNVERIFIED",
                       acquired_method="local", supersedes_hash=None) -> str:
        h = hashlib.sha256(data).hexdigest()
        dest = self.raw_dir / source_id / h
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_bytes(data)
        self.con.execute(
            """INSERT OR IGNORE INTO fact_source_files
               (file_hash, source_id, requested_date, internal_date, original_name,
                byte_length, http_status, parser_version, schema_version, license_tag,
                acquired_method, ingested_at, supersedes_hash, storage_path)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [h, source_id, requested_date, internal_date, original_name, len(data),
             http_status, parser_version, SCHEMA_VERSION, license_tag, acquired_method,
             _ts(datetime.now(timezone.utc)), supersedes_hash, str(dest)])
        return h

    def read_raw_file(self, file_hash: str) -> bytes:
        row = self.con.execute("SELECT storage_path FROM fact_source_files WHERE file_hash=?",
                               [file_hash]).fetchone()
        if row is None:
            raise KeyError(file_hash)
        return Path(row[0]).read_bytes()

    def append_revision(self, rev: PITRevision) -> str:
        existing = self.con.execute("SELECT revision_id FROM pit_revisions WHERE revision_id=?",
                                    [rev.revision_id]).fetchone()
        if existing:
            return rev.revision_id
        self.con.execute(
            """INSERT INTO pit_revisions
               (revision_id, entity_key, record_type, payload_json, effective_from,
                effective_to, public_available_at, vendor_available_at, system_ingested_at,
                revision_recorded_at, source_published_at, source_timezone,
                supersedes_revision_id, source_id, source_hash, revision_reason,
                availability_uncertain, schema_version)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [rev.revision_id, rev.entity_key, rev.record_type,
             json.dumps(rev.payload, sort_keys=True, default=str),
             _ts(rev.effective_from), _ts(rev.effective_to), _ts(rev.public_available_at),
             _ts(rev.vendor_available_at), _ts(rev.system_ingested_at),
             _ts(rev.revision_recorded_at), _ts(rev.source_published_at), rev.source_timezone,
             rev.supersedes_revision_id, rev.source_id, rev.source_hash, rev.revision_reason,
             rev.availability_uncertain, rev.schema_version])
        return rev.revision_id

    def _load_revisions(self, entity_key: str, record_type: str) -> List[PITRevision]:
        rows = self.con.execute(
            """SELECT revision_id, entity_key, record_type, payload_json, effective_from,
                      effective_to, public_available_at, vendor_available_at, system_ingested_at,
                      revision_recorded_at, source_published_at, source_timezone,
                      supersedes_revision_id, source_id, source_hash, revision_reason,
                      availability_uncertain, schema_version
               FROM pit_revisions WHERE entity_key=? AND record_type=?""",
            [entity_key, record_type]).fetchall()
        out = []
        for r in rows:
            out.append(PITRevision(
                revision_id=r[0], entity_key=r[1], record_type=r[2], payload=json.loads(r[3]),
                effective_from=_from_ts(r[4]), effective_to=_from_ts(r[5]),
                public_available_at=_from_ts(r[6]), vendor_available_at=_from_ts(r[7]),
                system_ingested_at=_from_ts(r[8]), revision_recorded_at=_from_ts(r[9]),
                source_published_at=_from_ts(r[10]), source_timezone=r[11],
                supersedes_revision_id=r[12], source_id=r[13], source_hash=r[14],
                revision_reason=r[15], availability_uncertain=r[16], schema_version=r[17]))
        return out

    def query_at(self, entity_key: str, record_type: str, knowledge_cutoff: datetime,
                 effective_at: Optional[datetime] = None,
                 mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
                 require_vendor: bool = False) -> Optional[PITRevision]:
        revs = self._load_revisions(entity_key, record_type)
        return select_revision(revs, entity_key, record_type, knowledge_cutoff,
                               effective_at, mode, require_vendor)

    def history(self, entity_key: str, record_type: str) -> List[PITRevision]:
        return reconstruct_history(self._load_revisions(entity_key, record_type),
                                   entity_key, record_type)

    def insert_eod(self, row: Dict[str, Any]) -> bool:
        # The ingest clock is metadata, not row identity. Re-importing the same
        # archived source and evidence is idempotent; a correction to the public
        # timestamp or evidence digest creates a distinct immutable revision.
        fingerprint_payload = {
            key: value for key, value in row.items()
            if key != "system_ingested_at"
        }
        fp = hashlib.sha256(json.dumps(
            fingerprint_payload, sort_keys=True, default=str
        ).encode()).hexdigest()
        if self.con.execute("SELECT 1 FROM fact_eod_ohlcv_raw WHERE row_fingerprint=?",
                            [fp]).fetchone():
            return False
        cols = ["instrument_id","issuer_id","isin","exchange","symbol","trade_date","series",
                "prev_close","open","high","low","close","last_price","volume","turnover",
                "num_trades","deliverable_qty","delivery_pct","trading_status",
                "identity_resolved","source_file_hash","source_id","parser_version",
                "public_available_at","system_ingested_at","availability_uncertain",
                "availability_evidence_hash"]
        vals = [row.get(c) for c in cols]
        vals[21] = row.get("source_id") or "unknown"
        vals[23] = _ts(row.get("public_available_at"))
        vals[24] = _ts(row.get("system_ingested_at"))
        vals[25] = bool(row.get("availability_uncertain", True))
        vals[26] = row.get("availability_evidence_hash")
        self.con.execute(
            f"INSERT INTO fact_eod_ohlcv_raw ({','.join(cols)}, row_fingerprint) "
            f"VALUES ({','.join(['?']*len(cols))}, ?)", vals + [fp])

        return True

    @staticmethod
    def _corporate_action_payload(action) -> dict[str, Any]:
        from quant_next.truth.corporate_actions_v2 import ExtendedCorporateAction
        if not isinstance(action, ExtendedCorporateAction):
            raise TypeError("action must be an ExtendedCorporateAction")
        from uuid import UUID
        try:
            canonical_instrument_id = UUID(action.instrument_id).hex
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("corporate-action instrument_id must be a canonical UUID") from exc
        return {
            "action_id": action.action_id, "instrument_id": canonical_instrument_id,
            "issuer_id": action.issuer_id, "action_type": action.action_type.value,
            "announced_at": action.announced_at.isoformat() if action.announced_at else None,
            "public_available_at": action.public_available_at.isoformat() if action.public_available_at else None,
            "system_ingested_at": action.system_ingested_at.isoformat(),
            "ex_date": action.ex_date.isoformat() if action.ex_date else None,
            "record_date": action.record_date.isoformat() if action.record_date else None,
            "effective_date": action.effective_date.isoformat() if action.effective_date else None,
            "ratio_numerator": action.ratio_numerator, "ratio_denominator": action.ratio_denominator,
            "cash_amount_per_share": str(action.cash_amount_per_share),
            "rights_subscription_price": str(action.rights_subscription_price) if action.rights_subscription_price is not None else None,
            "rights_ratio": action.rights_ratio,
            "demerger_allocation_pct": str(action.demerger_allocation_pct) if action.demerger_allocation_pct is not None else None,
            "successor_isin": action.successor_isin,
            "successor_instrument_id": action.successor_instrument_id,
            "predecessor_instrument_id": action.predecessor_instrument_id,
            "source_url": action.source_url, "source_hash": action.source_hash,
            "source_id": action.source_id, "description": action.description,
            "revision_number": action.revision_number, "revision_id": action.revision_id,
            "availability_uncertain": action.availability_uncertain,
        }

    def append_corporate_action_revision(self, action) -> str:
        """Persist one immutable, revisioned corporate action with source lineage."""
        payload = self._corporate_action_payload(action)
        if not payload["source_id"] or not payload["source_hash"]:
            raise ValueError("corporate actions require source_id and source_hash")
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        revision_id = payload["revision_id"] or hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        existing = self.con.execute(
            "SELECT payload_json FROM fact_corporate_action_revisions WHERE revision_id=?",
            [revision_id],
        ).fetchone()
        if existing is not None:
            if existing[0] != canonical:
                raise ValueError("corporate-action revision ID is immutable")
            return revision_id
        prior = self.con.execute(
            """SELECT revision_id, payload_json FROM fact_corporate_action_revisions
               WHERE action_id=? AND revision_number=?""",
            [payload["action_id"], payload["revision_number"]],
        ).fetchone()
        if prior is not None:
            if prior[1] != canonical:
                raise ValueError("conflicting payload for corporate-action revision")
            return str(prior[0])
        self.con.execute(
            """INSERT INTO fact_corporate_action_revisions
               (revision_id, action_id, revision_number, instrument_id, source_id,
                source_hash, public_available_at, system_ingested_at,
                availability_uncertain, payload_json)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [revision_id, payload["action_id"], payload["revision_number"],
             payload["instrument_id"], payload["source_id"], payload["source_hash"],
             _ts(action.public_available_at), _ts(action.system_ingested_at),
             action.availability_uncertain, canonical],
        )
        return revision_id

    def list_corporate_action_revisions(self, instrument_id: Optional[str] = None):
        """Load typed corporate-action revisions in stable revision order."""
        from datetime import date
        from decimal import Decimal
        from quant_next.truth.corporate_actions_v2 import ExtendedCorporateAction, ExtendedCAType
        if instrument_id is None:
            rows = self.con.execute(
                """SELECT revision_id, payload_json FROM fact_corporate_action_revisions
                   ORDER BY instrument_id, action_id, revision_number"""
            ).fetchall()
        else:
            rows = self.con.execute(
                """SELECT revision_id, payload_json FROM fact_corporate_action_revisions
                   WHERE instrument_id=? ORDER BY action_id, revision_number""",
                [str(instrument_id)],
            ).fetchall()
        result = []
        for revision_id, payload_json in rows:
            payload = json.loads(payload_json)
            for name in ("announced_at", "public_available_at", "system_ingested_at"):
                if payload.get(name) is not None:
                    payload[name] = datetime.fromisoformat(payload[name])
            for name in ("ex_date", "record_date", "effective_date"):
                if payload.get(name) is not None:
                    payload[name] = date.fromisoformat(payload[name])
            for name in ("cash_amount_per_share", "rights_subscription_price", "demerger_allocation_pct"):
                if payload.get(name) is not None:
                    payload[name] = Decimal(payload[name])
            payload["action_type"] = ExtendedCAType(payload["action_type"])
            payload["revision_id"] = revision_id
            result.append(ExtendedCorporateAction(**payload))
        return tuple(result)

    def load_corporate_action_timeline(self, instrument_id: Optional[str] = None):
        from quant_next.truth.corporate_actions_v2 import CorporateActionTimeline
        timeline = CorporateActionTimeline()
        for action in self.list_corporate_action_revisions(instrument_id):
            timeline.add(action)
        return timeline

    def append_tax_policy_revision(self, policy: Dict[str, Any]) -> str:
        """Append one immutable tax-policy revision.

        The payload is JSON data produced by TaxPolicy.to_payload(). Reusing an
        ID with different content is an integrity error, not an update.
        """
        required = (
            "policy_id", "family_id", "revision_number", "jurisdiction",
            "asset_class", "policy_scope", "effective_from", "effective_to",
            "public_available_at", "system_ingested_at", "grade",
        )
        missing = [key for key in required if key not in policy]
        if missing:
            raise ValueError(
                "tax policy payload missing fields: " + ", ".join(missing)
            )
        policy_id = str(policy["policy_id"])
        if not policy_id.strip():
            raise ValueError("policy_id must be non-empty")
        payload_json = json.dumps(policy, sort_keys=True, separators=(",", ":"))
        existing = self.con.execute(
            "SELECT payload_json FROM tax_policy_revisions WHERE policy_id=?",
            [policy_id],
        ).fetchone()
        if existing is not None:
            if existing[0] != payload_json:
                raise ValueError(
                    f"tax policy revision {policy_id} is immutable and already exists with different content"
                )
            return policy_id
        self.con.execute(
            """INSERT INTO tax_policy_revisions
               (policy_id, family_id, revision_number, jurisdiction, asset_class,
                policy_scope, effective_from, effective_to, public_available_at,
                system_ingested_at, grade, payload_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                policy_id,
                str(policy["family_id"]),
                int(policy["revision_number"]),
                str(policy["jurisdiction"]),
                str(policy["asset_class"]),
                str(policy["policy_scope"]),
                policy["effective_from"],
                policy["effective_to"],
                _ts(datetime.fromisoformat(policy["public_available_at"])),
                _ts(datetime.fromisoformat(policy["system_ingested_at"])),
                str(policy["grade"]),
                payload_json,
            ],
        )
        return policy_id

    def list_tax_policy_revisions(
        self,
        jurisdiction: Optional[str] = None,
        asset_class: Optional[str] = None,
        policy_scope: Optional[str] = None,
        family_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Read immutable policy payloads with optional exact-key filters."""
        clauses = []
        params: list[str] = []
        for column, value in (
            ("jurisdiction", jurisdiction),
            ("asset_class", asset_class),
            ("policy_scope", policy_scope),
            ("family_id", family_id),
        ):
            if value is not None:
                clauses.append(f"{column}=?")
                params.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.con.execute(
            f"SELECT payload_json FROM tax_policy_revisions{where} ORDER BY family_id, revision_number",
            params,
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def record_ingestion_run(
        self,
        run_id: Optional[str] = None,
        source_id: str = "unknown",
        started_at: Optional[datetime] = None,
        finished_at: Optional[datetime] = None,
        parser_version: Optional[str] = None,
        schema_version: str = SCHEMA_VERSION,
        files_seen: int = 0,
        rows_ok: int = 0,
        rows_error: int = 0,
        git_commit: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> str:
        """Create or finish an ingestion-run record (idempotent by run_id).

        Counts and timestamps are operational evidence; a run with no rows is
        still recorded. A repeated run_id updates its terminal counts/status but
        cannot change the original start time or source identity.
        """
        if not source_id or not source_id.strip():
            raise ValueError("source_id must be non-empty")
        if min(files_seen, rows_ok, rows_error) < 0:
            raise ValueError("ingestion counts cannot be negative")
        run_id = run_id or uuid4().hex
        started_at = started_at or datetime.now(timezone.utc)
        if finished_at is not None and to_utc(finished_at) < to_utc(started_at):
            raise ValueError("finished_at cannot precede started_at")

        existing = self.con.execute(
            "SELECT source_id, started_at FROM fact_ingestion_runs WHERE run_id=?",
            [run_id],
        ).fetchone()
        if existing is None:
            self.con.execute(
                """INSERT INTO fact_ingestion_runs
                   (run_id, started_at, finished_at, source_id, parser_version,
                    schema_version, files_seen, rows_ok, rows_error, git_commit, notes)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                [run_id, _ts(started_at), _ts(finished_at), source_id,
                 parser_version, schema_version, files_seen, rows_ok, rows_error,
                 git_commit, notes],
            )
        else:
            if existing[0] != source_id or _from_ts(existing[1]) != to_utc(started_at):
                raise ValueError("run_id already belongs to a different source or start time")
            self.con.execute(
                """UPDATE fact_ingestion_runs
                   SET finished_at=?, parser_version=?, schema_version=?,
                       files_seen=?, rows_ok=?, rows_error=?, git_commit=?, notes=?
                   WHERE run_id=?""",
                [_ts(finished_at), parser_version, schema_version, files_seen,
                 rows_ok, rows_error, git_commit, notes, run_id],
            )
        return run_id

    def get_ingestion_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        row = self.con.execute(
            """SELECT run_id, started_at, finished_at, source_id, parser_version,
                      schema_version, files_seen, rows_ok, rows_error, git_commit, notes
               FROM fact_ingestion_runs WHERE run_id=?""",
            [run_id],
        ).fetchone()
        if row is None:
            return None
        columns = [
            "run_id", "started_at", "finished_at", "source_id", "parser_version",
            "schema_version", "files_seen", "rows_ok", "rows_error", "git_commit", "notes",
        ]
        result = dict(zip(columns, row))
        result["started_at"] = _from_ts(result["started_at"])
        result["finished_at"] = _from_ts(result["finished_at"])
        return result

    def list_ingestion_runs(self, source_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        if limit < 1 or limit > 10000:
            raise ValueError("limit must be between 1 and 10000")
        if source_id is None:
            rows = self.con.execute(
                """SELECT run_id, started_at, finished_at, source_id, parser_version,
                          schema_version, files_seen, rows_ok, rows_error, git_commit, notes
                   FROM fact_ingestion_runs ORDER BY started_at DESC LIMIT ?""",
                [limit],
            ).fetchall()
        else:
            rows = self.con.execute(
                """SELECT run_id, started_at, finished_at, source_id, parser_version,
                          schema_version, files_seen, rows_ok, rows_error, git_commit, notes
                   FROM fact_ingestion_runs WHERE source_id=?
                   ORDER BY started_at DESC LIMIT ?""",
                [source_id, limit],
            ).fetchall()
        columns = [
            "run_id", "started_at", "finished_at", "source_id", "parser_version",
            "schema_version", "files_seen", "rows_ok", "rows_error", "git_commit", "notes",
        ]
        result = []
        for row in rows:
            item = dict(zip(columns, row))
            item["started_at"] = _from_ts(item["started_at"])
            item["finished_at"] = _from_ts(item["finished_at"])
            result.append(item)
        return result

    def record_quality_issue(self, entity_key, severity, category, detail,
                             source_file_hash=None, raw_row=None):
        iid = hashlib.sha256(
            f"{entity_key}|{category}|{detail}|{source_file_hash}".encode()).hexdigest()[:32]
        self.con.execute(
            """INSERT OR IGNORE INTO fact_data_quality_issues
               (issue_id, detected_at, source_file_hash, entity_key, severity, category,
                detail, raw_row_json) VALUES (?,?,?,?,?,?,?,?)""",
            [iid, _ts(datetime.now(timezone.utc)), source_file_hash, entity_key,
             severity, category, detail,
             json.dumps(raw_row, default=str) if raw_row is not None else None])

    def export_parquet(self):
        self.con.execute(f"COPY pit_revisions TO '{self.parquet_dir/'pit_revisions.parquet'}' (FORMAT PARQUET)")
        self.con.execute(f"COPY tax_policy_revisions TO '{self.parquet_dir/'tax_policy_revisions.parquet'}' (FORMAT PARQUET)")
        self.con.execute(f"COPY fact_eod_ohlcv_raw TO '{self.parquet_dir/'eod_ohlcv_raw.parquet'}' (FORMAT PARQUET)")
        self.con.execute(f"COPY fact_corporate_action_revisions TO '{self.parquet_dir/'corporate_action_revisions.parquet'}' (FORMAT PARQUET)")

    def close(self):
        self.con.close()

    def reopen(self):
        self.con = duckdb.connect(str(self.db_path))
