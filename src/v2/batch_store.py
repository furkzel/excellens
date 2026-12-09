"""Durable local SQLite batch checkpoint store with strict operational vs capability state separation."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

from src.capabilities import CapabilityState
from src.security import AuditError, local_path

OPERATIONAL_STATES = frozenset({
    "pending",
    "running",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "skipped",
    "restricted",
    "quarantined_review",
})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_local_file(path: Path, max_bytes: int | None = None) -> tuple[str, int, int]:
    """Compute SHA-256, byte size, and mtime_ns of a local file without modifying it."""
    local_path(path)
    st = path.stat()
    if max_bytes is not None and st.st_size > max_bytes:
        raise AuditError("archive_size", 2)
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest(), int(st.st_size), int(st.st_mtime_ns)


def redacted_source_ref(item_id: str, path: Path, source_sha256: str | None, report_policy: str) -> str:
    """Keep sensitive local paths out of checkpoints & logs under redacted policy."""
    if report_policy == "internal":
        return str(path.name)
    prefix = (source_sha256 or "")[:12]
    return f"{item_id}:{prefix}" if prefix else item_id


class BatchCheckpointStore:
    """Crash-safe SQLite checkpoint database separated from raw workbook contents."""

    def __init__(self, db_path: Path) -> None:
        local_path(db_path)
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=30.0)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA busy_timeout=5000")
        return con

    def _init_schema(self) -> None:
        with closing(self._connect()) as con, con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_jobs (
                    job_id TEXT PRIMARY KEY,
                    created_utc TEXT NOT NULL,
                    config_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    engine_version TEXT NOT NULL,
                    report_policy TEXT NOT NULL,
                    summary_json TEXT
                )
                """
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_items (
                    job_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    source_identity TEXT NOT NULL,
                    source_sha256 TEXT,
                    file_size INTEGER,
                    mtime_ns INTEGER,
                    partner_id TEXT NOT NULL,
                    reporting_period TEXT NOT NULL,
                    contract_id TEXT,
                    contract_version INTEGER,
                    contract_sha256 TEXT,
                    mapping_sha256 TEXT,
                    engine_version TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    authorization_scope_json TEXT NOT NULL,
                    requested_mode TEXT NOT NULL,
                    operational_status TEXT NOT NULL,
                    capability_state TEXT NOT NULL,
                    stage_reached TEXT NOT NULL,
                    artifact_dir TEXT,
                    artifact_manifest_sha256 TEXT,
                    submission_classification TEXT,
                    quarantine_reason TEXT,
                    error_code TEXT,
                    result_meta_json TEXT,
                    updated_utc TEXT NOT NULL,
                    PRIMARY KEY (job_id, item_id)
                )
                """
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_snapshots (
                    job_id TEXT NOT NULL,
                    partner_id TEXT NOT NULL,
                    reporting_period TEXT NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    PRIMARY KEY (job_id, partner_id, reporting_period, source_sha256)
                )
                """
            )

    def upsert_job(
        self,
        job_id: str,
        config_sha256: str,
        status: str,
        engine_version: str,
        report_policy: str,
        summary: dict[str, Any] | None = None,
    ) -> None:
        with closing(self._connect()) as con, con:
            con.execute(
                """
                INSERT INTO batch_jobs (job_id, created_utc, config_sha256, status, engine_version, report_policy, summary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status=excluded.status,
                    summary_json=excluded.summary_json
                """,
                (
                    job_id,
                    _utc_now(),
                    config_sha256,
                    status,
                    engine_version,
                    report_policy,
                    json.dumps(summary, ensure_ascii=False) if summary is not None else None,
                ),
            )

    def upsert_item(
        self,
        *,
        job_id: str,
        item_id: str,
        source_identity: str,
        source_sha256: str | None,
        file_size: int | None,
        mtime_ns: int | None,
        partner_id: str,
        reporting_period: str,
        contract_id: str | None,
        contract_version: int | None,
        contract_sha256: str | None,
        mapping_sha256: str | None,
        engine_version: str,
        config_hash: str,
        authorization_scope: dict[str, Any],
        requested_mode: str,
        operational_status: str,
        capability_state: str,
        stage_reached: str,
        artifact_dir: Path | None = None,
        artifact_manifest_sha256: str | None = None,
        submission_classification: str | None = None,
        quarantine_reason: str | None = None,
        error_code: str | None = None,
        result_meta: dict[str, Any] | None = None,
    ) -> None:
        if operational_status not in OPERATIONAL_STATES:
            raise ValueError(f"Unsupported operational status: {operational_status}")
        if capability_state not in {s.value for s in CapabilityState}:
            raise ValueError(f"Unsupported capability state: {capability_state}")

        auth_json = json.dumps(authorization_scope, sort_keys=True, ensure_ascii=False)
        with closing(self._connect()) as con, con:
            con.execute(
                """
                INSERT INTO batch_items (
                    job_id, item_id, source_identity, source_sha256, file_size, mtime_ns,
                    partner_id, reporting_period, contract_id, contract_version, contract_sha256,
                    mapping_sha256, engine_version, config_hash, authorization_scope_json,
                    requested_mode, operational_status, capability_state, stage_reached,
                    artifact_dir, artifact_manifest_sha256, submission_classification,
                    quarantine_reason, error_code, result_meta_json, updated_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id, item_id) DO UPDATE SET
                    source_identity=excluded.source_identity,
                    source_sha256=excluded.source_sha256,
                    file_size=excluded.file_size,
                    mtime_ns=excluded.mtime_ns,
                    contract_id=excluded.contract_id,
                    contract_version=excluded.contract_version,
                    contract_sha256=excluded.contract_sha256,
                    mapping_sha256=excluded.mapping_sha256,
                    engine_version=excluded.engine_version,
                    config_hash=excluded.config_hash,
                    authorization_scope_json=excluded.authorization_scope_json,
                    requested_mode=excluded.requested_mode,
                    operational_status=excluded.operational_status,
                    capability_state=excluded.capability_state,
                    stage_reached=excluded.stage_reached,
                    artifact_dir=excluded.artifact_dir,
                    artifact_manifest_sha256=excluded.artifact_manifest_sha256,
                    submission_classification=excluded.submission_classification,
                    quarantine_reason=excluded.quarantine_reason,
                    error_code=excluded.error_code,
                    result_meta_json=excluded.result_meta_json,
                    updated_utc=excluded.updated_utc
                """,
                (
                    job_id,
                    item_id,
                    source_identity,
                    source_sha256,
                    file_size,
                    mtime_ns,
                    partner_id,
                    reporting_period,
                    contract_id,
                    contract_version,
                    contract_sha256,
                    mapping_sha256,
                    engine_version,
                    config_hash,
                    auth_json,
                    requested_mode,
                    operational_status,
                    capability_state,
                    stage_reached,
                    str(artifact_dir) if artifact_dir else None,
                    artifact_manifest_sha256,
                    submission_classification,
                    quarantine_reason,
                    error_code,
                    json.dumps(result_meta, ensure_ascii=False) if result_meta is not None else None,
                    _utc_now(),
                ),
            )

    def get_item(self, job_id: str, item_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as con:
            con.row_factory = sqlite3.Row
            row = con.execute(
                "SELECT * FROM batch_items WHERE job_id = ? AND item_id = ?",
                (job_id, item_id),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_items(self, job_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT * FROM batch_items WHERE job_id = ? ORDER BY partner_id, reporting_period, item_id",
                (job_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_snapshot(
        self,
        job_id: str,
        partner_id: str,
        reporting_period: str,
        source_sha256: str,
        snapshot: dict[str, Any],
    ) -> None:
        with closing(self._connect()) as con, con:
            con.execute(
                """
                INSERT INTO batch_snapshots (job_id, partner_id, reporting_period, source_sha256, snapshot_json, updated_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, partner_id, reporting_period, source_sha256) DO UPDATE SET
                    snapshot_json=excluded.snapshot_json,
                    updated_utc=excluded.updated_utc
                """,
                (job_id, partner_id, reporting_period, source_sha256, json.dumps(snapshot, ensure_ascii=False), _utc_now()),
            )

    def load_snapshots(self, job_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            rows = con.execute(
                "SELECT partner_id, reporting_period, source_sha256, snapshot_json FROM batch_snapshots WHERE job_id = ? ORDER BY partner_id, reporting_period",
                (job_id,),
            ).fetchall()
            return [
                {
                    "partner_id": r[0],
                    "reporting_period": r[1],
                    "source_sha256": r[2],
                    "snapshot": json.loads(r[3]),
                }
                for r in rows
            ]


def compute_artifact_manifest_sha256(artifact_dir: Path | None) -> str | None:
    """Verify and hash key immutable artifact outputs (docs + exported SQLite/DuckDB/Parquet files)."""
    if artifact_dir is None or not artifact_dir.is_dir():
        return None
    h = hashlib.sha256()
    found = False
    fixed_rels = (
        "manifest.json",
        "report.html",
        "documentation/validation.json",
        "documentation/source_mapping.json",
        "extracted/tables.sqlite",
        "model/data_model.duckdb",
        "model/data_model.sqlite",
        "analytics/analytical.duckdb",
        "analytics/analytical.sqlite",
    )
    rel_paths: list[str] = [r for r in fixed_rels if (artifact_dir / r).is_file()]
    for sub_dir in ("analytics", "model"):
        sd = artifact_dir / sub_dir
        if sd.is_dir():
            for pq in sorted(sd.glob("*.parquet")):
                rel_paths.append(f"{sub_dir}/{pq.name}")
    for rel in sorted(set(rel_paths)):
        p = artifact_dir / rel
        if p.is_file():
            found = True
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            with p.open("rb") as fh:
                while chunk := fh.read(65536):
                    h.update(chunk)
            h.update(b"\n")
    return h.hexdigest() if found else None


def verify_resumable_item(
    checkpoint_row: dict[str, Any] | None,
    source_path: Path,
    *,
    current_source_sha256: str,
    contract_sha256_val: str | None,
    mapping_sha256_val: str | None,
    config_hash: str,
    authorization_scope: dict[str, Any],
    requested_mode: str,
    engine_version: str,
) -> tuple[bool, str]:
    """Validate whether a checkpointed batch item may be safely reused on resume without re-running."""
    if checkpoint_row is None:
        return False, "no_checkpoint"

    status = checkpoint_row.get("operational_status")
    if status not in ("completed", "partial", "restricted"):
        return False, f"status_{status}"

    # 1. Reject changed source files
    if checkpoint_row.get("source_sha256") != current_source_sha256:
        return False, "source_sha256_changed"

    # 2. Reject stale contracts, mappings, auth scopes, mode, or engine/config changes
    if checkpoint_row.get("contract_sha256") != contract_sha256_val:
        return False, "contract_changed"
    if checkpoint_row.get("mapping_sha256") != mapping_sha256_val:
        return False, "mapping_changed"
    if checkpoint_row.get("config_hash") != config_hash:
        return False, "config_changed"
    if checkpoint_row.get("requested_mode") != requested_mode:
        return False, "mode_changed"
    if checkpoint_row.get("engine_version") != engine_version:
        return False, "engine_changed"

    expected_auth = json.dumps(authorization_scope, sort_keys=True, ensure_ascii=False)
    if checkpoint_row.get("authorization_scope_json") != expected_auth:
        return False, "authorization_scope_changed"

    # 3. Revalidate existing published artifact directory & hash before reusing
    if status == "restricted":
        return True, "verified_restricted_checkpoint"
    art_raw = checkpoint_row.get("artifact_dir")
    if not art_raw:
        return False, "missing_artifact_dir"
    art_dir = Path(art_raw)
    if not art_dir.is_dir():
        return False, "artifact_dir_removed"
    actual_art_hash = compute_artifact_manifest_sha256(art_dir)
    if not actual_art_hash or actual_art_hash != checkpoint_row.get("artifact_manifest_sha256"):
        return False, "artifact_hash_mismatch"

    return True, "verified_resumable"
