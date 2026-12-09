"""Offline multi-workbook Batch Orchestrator with crash-safe checkpoints, isolation, and submission intelligence."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import shutil
from time import perf_counter
from typing import Any, Callable
import uuid

from src import __version__
from src.capabilities import CapabilityEntry, CapabilityState
from src.contracts import (
    AuthorizationScope,
    BatchJobConfig,
    BatchOrchestrator,
    BatchRunReport,
    BatchWorkbookItem,
    CancellationToken,
    WorkbookJobOutcome,
)
from src.exporter import strict_json
from src.models import Limits
from src.security import AuditError, local_path
from src.v2.batch_store import (
    BatchCheckpointStore,
    compute_artifact_manifest_sha256,
    hash_local_file,
    redacted_source_ref,
    verify_resumable_item,
)
from src.v2.column_matcher import match_columns_to_contract
from src.v2.drift import detect_schema_and_data_drift
from src.v2.partner_contracts import PartnerContract, canonical_json_sha256, contract_sha256, load_partner_contract
from src.v2.quality import evaluate_workbook_quality
from src.version import version_info

_TEMP_LOCK_PREFIXES = ("~$", ".~lock.")


@dataclass(frozen=True, slots=True)
class PartnerBatchItemSpec:
    """Rich R03 batch workbook item preserving per-item partner, period, contract, and permissions."""

    item_id: str
    source_path: Path
    partner_id: str = "default_partner"
    reporting_period: str = "unspecified"
    expected_sha256: str | None = None
    contract_path: Path | None = None
    approved_mapping_path: Path | None = None
    approved_mapping: dict[str, Any] | None = None
    authorization: AuthorizationScope = field(default_factory=AuthorizationScope)
    limits: Limits | None = None


@dataclass(frozen=True, slots=True)
class PartnerBatchJobConfig:
    """Configuration for a multi-partner offline batch audit & optional consolidation run."""

    job_id: str
    output_root: Path
    items: tuple[PartnerBatchItemSpec, ...]
    limits: Limits = field(default_factory=Limits)
    mode: str = "architecture"
    report_policy: str = "redacted"
    engine: str = "v2"
    max_workers: int = 1
    fail_fast: bool = False
    resume: bool = False
    retry_failed: bool = False
    allow_consolidation: bool = False
    allow_data_export: bool = False
    export_duckdb: bool = True
    export_parquet: bool = False
    model_sqlite: bool = False
    expected_submissions: tuple[tuple[str, str], ...] = ()
    default_contract_path: Path | None = None
    consolidation_decisions: dict[str, dict[str, Any]] = field(default_factory=dict)


def is_temp_excel_lock_file(path: Path) -> bool:
    """Detect transient Excel or LibreOffice lock/temp files that must be safely excluded."""
    nm = path.name
    return nm.startswith(_TEMP_LOCK_PREFIXES) or nm.lower().endswith(".tmp")


def discover_batch_inputs(
    *,
    files: tuple[Path, ...] = (),
    folder: Path | None = None,
    recursive: bool = False,
    manifest_path: Path | None = None,
) -> tuple[list[PartnerBatchItemSpec], list[dict[str, str]]]:
    """Discover local .xlsx/.xlsm workbooks cleanly, excluding lock files & preserving order."""
    items: list[PartnerBatchItemSpec] = []
    excluded: list[dict[str, str]] = []
    seen_paths: set[Path] = set()

    def _consider_file(p: Path, partner_id: str = "default_partner", period: str = "unspecified", **extra) -> None:
        local_path(p)
        resolved = p.resolve()
        if resolved in seen_paths:
            return
        if is_temp_excel_lock_file(p):
            excluded.append({"name": p.name, "reason": "temp_excel_lock_excluded"})
            return
        if p.suffix.lower() not in (".xlsx", ".xlsm"):
            excluded.append({"name": p.name, "reason": "unsupported_extension_excluded"})
            return
        if not p.is_file():
            excluded.append({"name": p.name, "reason": "not_a_regular_file"})
            return
        seen_paths.add(resolved)
        idx = len(items) + 1
        items.append(PartnerBatchItemSpec(
            item_id=extra.get("item_id") or f"item_{idx:03}",
            source_path=p,
            partner_id=partner_id,
            reporting_period=period,
            expected_sha256=extra.get("expected_sha256"),
            contract_path=extra.get("contract_path"),
            approved_mapping_path=extra.get("approved_mapping_path"),
            approved_mapping=extra.get("approved_mapping"),
            authorization=extra.get("authorization") or AuthorizationScope(),
            limits=extra.get("limits"),
        ))

    if manifest_path is not None:
        raw_m = strict_json(manifest_path, "invalid_batch_manifest")
        if not isinstance(raw_m, dict) or not isinstance(raw_m.get("items"), list):
            raise AuditError("invalid_batch_manifest", 2)
        base_dir = manifest_path.parent
        for idx, entry in enumerate(raw_m["items"], 1):
            if not isinstance(entry, dict) or not isinstance(entry.get("source_path"), str):
                raise AuditError("invalid_batch_manifest", 2)
            sp = Path(entry["source_path"])
            if not sp.is_absolute():
                sp = base_dir / sp
            cp = Path(entry["contract_path"]) if entry.get("contract_path") else None
            if cp is not None and not cp.is_absolute():
                cp = base_dir / cp
            mp = Path(entry["approved_mapping_path"]) if entry.get("approved_mapping_path") else None
            if mp is not None and not mp.is_absolute():
                mp = base_dir / mp
            auth_raw = entry.get("authorization") or {}
            auth = AuthorizationScope(
                allow_visible_shared_strings=bool(auth_raw.get("allow_visible_shared_strings", False)),
                allow_internal_names=bool(auth_raw.get("allow_internal_names", False)),
                allow_data_export=bool(auth_raw.get("allow_data_export", False)),
                allow_formula_data=bool(auth_raw.get("allow_formula_data", False)),
                allow_temp_data=bool(auth_raw.get("allow_temp_data", False)),
            )
            _consider_file(
                sp,
                partner_id=str(entry.get("partner_id", "default_partner")),
                period=str(entry.get("reporting_period", "unspecified")),
                item_id=str(entry.get("item_id") or f"item_{idx:03}"),
                expected_sha256=entry.get("expected_sha256"),
                contract_path=cp,
                approved_mapping_path=mp,
                authorization=auth,
            )

    if folder is not None:
        local_path(folder)
        if not folder.is_dir():
            raise AuditError("output_required", 2, ("batch_folder_not_directory",))
        iterator = sorted(folder.rglob("*") if recursive else folder.iterdir())
        for candidate in iterator:
            if candidate.is_file():
                # Optional folder hint partner/period naming (kept safe)
                _consider_file(candidate)

    for fp in files:
        _consider_file(fp)

    return items, excluded


def _config_digest(cfg: PartnerBatchJobConfig) -> str:
    payload = {
        "mode": cfg.mode,
        "report_policy": cfg.report_policy,
        "engine": cfg.engine,
        "allow_data_export": cfg.allow_data_export,
        "export_duckdb": cfg.export_duckdb,
        "export_parquet": cfg.export_parquet,
        "model_sqlite": cfg.model_sqlite,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _auth_dict(auth: AuthorizationScope, report_policy: str, allow_export_override: bool = False) -> dict[str, Any]:
    return {
        "allow_visible_shared_strings": bool(auth.allow_visible_shared_strings),
        "allow_internal_names": bool(auth.allow_internal_names or report_policy == "internal"),
        "allow_data_export": bool(auth.allow_data_export and allow_export_override),
        "allow_formula_data": bool(auth.allow_formula_data),
        "allow_temp_data": bool(auth.allow_temp_data),
    }


def _adopt_prior_output_if_crashed_post_publish(item_out: Path, source_sha256: str) -> Path | None:
    """Detect completed ExcelLens-<hex> publish directory left behind if crashed before checkpoint commit."""
    if not item_out.is_dir():
        return None
    for sub in sorted(item_out.iterdir()):
        if sub.is_dir() and sub.name.startswith("ExcelLens-"):
            rep = sub / "report.html"
            if rep.is_file():
                # Check tables.sqlite or manifest if export mode
                return sub
    return None


class LocalBatchOrchestrator(BatchOrchestrator):
    """Contracts-compatible local offline BatchOrchestrator with SQLite checkpoint recovery."""

    def __init__(
        self,
        *,
        crash_hook: Callable[[str, str], None] | None = None,
        progress_hook: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self._crash_hook = crash_hook
        self._progress_hook = progress_hook

    def run_batch(
        self,
        config: BatchJobConfig,
        cancellation: CancellationToken | None = None,
    ) -> BatchRunReport:
        """Implement src.contracts.BatchOrchestrator cleanly for standard BatchJobConfig."""
        partner_items = tuple(
            PartnerBatchItemSpec(
                item_id=it.item_id,
                source_path=it.source_path,
                expected_sha256=it.expected_sha256,
                authorization=it.authorization,
                limits=config.limits,
            )
            for it in config.items
        )
        p_cfg = PartnerBatchJobConfig(
            job_id=config.job_id,
            output_root=config.output_root,
            items=partner_items,
            limits=config.limits,
            max_workers=config.max_workers,
            fail_fast=config.fail_fast,
        )
        full_rep = self.run_partner_batch(p_cfg, cancellation=cancellation)
        outcomes = tuple(
            WorkbookJobOutcome(
                item_id=o["item_id"],
                source_digest=None,
                status_code=o["exit_code"],
                output_dir=Path(o["artifact_dir"]) if o.get("artifact_dir") else None,
                capabilities=(CapabilityEntry("batch_item", CapabilityState(o["capability_state"]), o["operational_status"]),),
                error_code=o.get("error_code"),
            )
            for o in full_rep["outcomes"]
        )
        return BatchRunReport(
            job_id=config.job_id,
            outcomes=outcomes,
            completed_count=full_rep["counts"]["completed"] + full_rep["counts"]["partial"],
            failed_count=full_rep["counts"]["failed"] + full_rep["counts"]["quarantined_review"],
            cancelled=full_rep["cancelled"],
        )

    def run_partner_batch(
        self,
        cfg: PartnerBatchJobConfig,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, Any]:
        """Execute multi-partner recurring batch with checkpoints, quality/drift, and optional consolidation."""
        from main import run_audit_for_gui

        t_start = perf_counter()
        run_id = uuid.uuid4().hex
        if cfg.allow_consolidation and not cfg.allow_data_export:
            raise AuditError("export_permission", 2, ("consolidation_requires_allow_data_export",))
        local_path(cfg.output_root)
        cfg.output_root.mkdir(parents=True, exist_ok=True)
        items_root = cfg.output_root / "items"
        items_root.mkdir(exist_ok=True)
        input_manifest_sha256 = canonical_json_sha256([
            {
                "item_id": it.item_id,
                "partner_id": it.partner_id,
                "reporting_period": it.reporting_period,
                "source_name": it.source_path.name,
                "expected_sha256": it.expected_sha256,
            }
            for it in cfg.items
        ])

        def _rel_dir(p: Path | None) -> str | None:
            if p is None:
                return None
            try:
                return p.resolve().relative_to(cfg.output_root.resolve()).as_posix()
            except ValueError:
                return p.name

        db_path = cfg.output_root / "batch_checkpoints.sqlite"
        store = BatchCheckpointStore(db_path)
        cfg_hash = _config_digest(cfg)
        store.upsert_job(cfg.job_id, cfg_hash, "running", __version__, cfg.report_policy)

        default_contract: PartnerContract | None = None
        if cfg.default_contract_path is not None:
            default_contract = load_partner_contract(cfg.default_contract_path)

        seen_sha_by_global: dict[str, str] = {}
        seen_partner_period_sha: dict[tuple[str, str], list[str]] = {}
        observed_partner_periods: set[tuple[str, str]] = set()
        prior_snapshots_by_partner: dict[str, dict[str, Any]] = {}
        for snap_rec in store.load_snapshots(cfg.job_id):
            prior_snapshots_by_partner[snap_rec["partner_id"]] = snap_rec["snapshot"]

        outcomes: list[dict[str, Any]] = []
        mapping_records: list[dict[str, Any]] = []
        drift_records: list[dict[str, Any]] = []
        quality_records: list[dict[str, Any]] = []
        submission_events: list[dict[str, Any]] = []

        cancelled_flag = False
        aborted_fail_fast = False

        def _cleanup_item_strays(item_out: Path) -> None:
            if not item_out.is_dir():
                return
            for p in item_out.iterdir():
                if p.is_dir() and (p.name.startswith(".excel-lens-") or p.name.startswith(".strings-")):
                    shutil.rmtree(p, ignore_errors=True)

        def _process_single(spec: PartnerBatchItemSpec, item_idx: int) -> dict[str, Any]:
            t_item0 = perf_counter()
            item_limits = spec.limits or cfg.limits
            item_id = spec.item_id
            observed_partner_periods.add((spec.partner_id, spec.reporting_period))
            auth_scope = _auth_dict(spec.authorization, cfg.report_policy, allow_export_override=cfg.allow_data_export)

            if self._progress_hook:
                self._progress_hook(item_id, "preflight", "starting")

            if cancellation is not None:
                cancellation.check()
            if self._crash_hook:
                self._crash_hook("before_ingestion", item_id)

            try:
                local_path(spec.source_path)
                src_sha, fsize, mtime_ns = hash_local_file(spec.source_path, max_bytes=item_limits.archive_bytes)
            except AuditError as exc:
                safe_id = redacted_source_ref(item_id, spec.source_path, None, cfg.report_policy)
                store.upsert_item(
                    job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=None,
                    file_size=None, mtime_ns=None, partner_id=spec.partner_id,
                    reporting_period=spec.reporting_period, contract_id=None, contract_version=None,
                    contract_sha256=None, mapping_sha256=None, engine_version=__version__,
                    config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=cfg.mode,
                    operational_status="quarantined_review", capability_state=CapabilityState.FAILED.value,
                    stage_reached="preflight", quarantine_reason=exc.code, error_code=exc.code,
                )
                return {
                    "item_id": item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                    "source_identity": safe_id, "source_sha256": None,
                    "operational_status": "quarantined_review", "capability_state": CapabilityState.FAILED.value,
                    "exit_code": exc.status, "error_code": exc.code, "resumed_from_checkpoint": False,
                    "submission_classification": "failed_preflight", "wall_seconds": round(perf_counter() - t_item0, 4),
                }

            safe_id = redacted_source_ref(item_id, spec.source_path, src_sha, cfg.report_policy)
            # Load contract & optional approved mapping for compatibility check
            contract: PartnerContract | None = (
                load_partner_contract(spec.contract_path) if spec.contract_path is not None else default_contract
            )
            c_id = contract.contract_id if contract else None
            c_ver = contract.contract_version if contract else None
            c_sha = contract_sha256(contract) if contract else None

            raw_app_map = spec.approved_mapping
            if raw_app_map is None and spec.approved_mapping_path is not None:
                raw_app_map = strict_json(spec.approved_mapping_path, "invalid_plan_mapping")
            m_sha = (
                hashlib.sha256(json.dumps(raw_app_map, sort_keys=True).encode("utf-8")).hexdigest()
                if raw_app_map is not None else None
            )

            # Classify submission WITHOUT auto-dropping identical files
            if src_sha in seen_sha_by_global:
                sub_cls = "identical_content_duplicate_submission"
            elif (spec.partner_id, spec.reporting_period) in seen_partner_period_sha and src_sha not in seen_partner_period_sha[(spec.partner_id, spec.reporting_period)]:
                sub_cls = "revised_submission"
            else:
                sub_cls = "unique_submission"
            seen_sha_by_global.setdefault(src_sha, item_id)
            seen_partner_period_sha.setdefault((spec.partner_id, spec.reporting_period), []).append(src_sha)

            submission_events.append({
                "item_id": item_id,
                "partner_id": spec.partner_id,
                "reporting_period": spec.reporting_period,
                "source_identity": safe_id,
                "source_sha256": src_sha,
                "classification": sub_cls,
                "silently_discarded": False,
            })

            # Expected SHA pinning check
            if spec.expected_sha256 and spec.expected_sha256.casefold() != src_sha.casefold():
                store.upsert_item(
                    job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                    file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                    reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                    contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                    config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=cfg.mode,
                    operational_status="failed", capability_state=CapabilityState.FAILED.value,
                    stage_reached="sha_pin_check", quarantine_reason="expected_sha256_mismatch",
                    error_code="source_sha256_mismatch", submission_classification=sub_cls,
                )
                return {
                    "item_id": item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                    "source_identity": safe_id, "source_sha256": src_sha,
                    "operational_status": "failed", "capability_state": CapabilityState.FAILED.value,
                    "exit_code": 4, "error_code": "source_sha256_mismatch", "resumed_from_checkpoint": False,
                    "submission_classification": sub_cls, "wall_seconds": round(perf_counter() - t_item0, 4),
                }

            safe_item_slug = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in item_id)[:40]
            item_out = items_root / f"{safe_item_slug}_{src_sha[:8]}"
            item_out.mkdir(parents=True, exist_ok=True)
            _cleanup_item_strays(item_out)

            # Resume / retry-failed logic
            prior_cp = store.get_item(cfg.job_id, item_id) if (cfg.resume or cfg.retry_failed) else None
            if cfg.retry_failed and prior_cp is not None and prior_cp.get("operational_status") in ("completed", "partial"):
                resumable, res_reason = verify_resumable_item(
                    prior_cp, spec.source_path, current_source_sha256=src_sha,
                    contract_sha256_val=c_sha, mapping_sha256_val=m_sha,
                    config_hash=cfg_hash, authorization_scope=auth_scope,
                    requested_mode=cfg.mode, engine_version=__version__,
                )
                if resumable:
                    meta = json.loads(prior_cp["result_meta_json"]) if prior_cp.get("result_meta_json") else {}
                    meta["resumed_from_checkpoint"] = True
                    meta["resume_reason"] = res_reason
                    meta["wall_seconds"] = round(perf_counter() - t_item0, 4)
                    return meta

            if cfg.resume and prior_cp is not None:
                # Reconcile crash after publish() but before checkpoint finalization!
                if prior_cp.get("operational_status") == "running" and prior_cp.get("source_sha256") == src_sha:
                    recovered_dir = _adopt_prior_output_if_crashed_post_publish(item_out, src_sha)
                    if recovered_dir is not None and prior_cp.get("result_meta_json"):
                        rec_hash = compute_artifact_manifest_sha256(recovered_dir)
                        meta = json.loads(prior_cp["result_meta_json"])
                        op_st = meta.get("operational_status", "completed")
                        cap_st = meta.get("capability_state", CapabilityState.VERIFIED.value)
                        store.upsert_item(
                            job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                            file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                            reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                            contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                            config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=cfg.mode,
                            operational_status=op_st, capability_state=cap_st, stage_reached="completed_recovered",
                            artifact_dir=recovered_dir, artifact_manifest_sha256=rec_hash,
                            submission_classification=sub_cls, result_meta=meta,
                        )
                        meta["resumed_from_checkpoint"] = True
                        meta["resume_reason"] = "recovered_post_publish_before_checkpoint"
                        meta["wall_seconds"] = round(perf_counter() - t_item0, 4)
                        return meta

                resumable, res_reason = verify_resumable_item(
                    prior_cp, spec.source_path, current_source_sha256=src_sha,
                    contract_sha256_val=c_sha, mapping_sha256_val=m_sha,
                    config_hash=cfg_hash, authorization_scope=auth_scope,
                    requested_mode=cfg.mode, engine_version=__version__,
                )
                if resumable:
                    meta = json.loads(prior_cp["result_meta_json"]) if prior_cp.get("result_meta_json") else {}
                    meta["resumed_from_checkpoint"] = True
                    meta["resume_reason"] = res_reason
                    meta["wall_seconds"] = round(perf_counter() - t_item0, 4)
                    return meta

            # Mark checkpoint running before ingestion
            store.upsert_item(
                job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=cfg.mode,
                operational_status="running", capability_state=CapabilityState.NOT_EVALUATED.value,
                stage_reached="ingestion", submission_classification=sub_cls,
            )

            eff_mode = cfg.mode
            argv = [
                str(spec.source_path),
                "--mode", eff_mode,
                "--output", str(item_out),
                "--lang", "en",
                "--engine", cfg.engine,
                "--format", "html",
            ]
            if cfg.report_policy == "internal" and spec.authorization.allow_internal_names:
                argv += ["--report-policy", "internal", "--allow-internal-names"]
            if spec.authorization.allow_visible_shared_strings:
                argv.append("--allow-visible-shared-strings")
            if spec.authorization.allow_temp_data:
                argv.append("--allow-temp-data")
            if spec.authorization.allow_formula_data:
                argv.append("--allow-formula-data")
            if eff_mode == "architecture":
                argv.append("--emit-plan")
            if eff_mode == "export" and auth_scope["allow_data_export"]:
                argv.append("--allow-data-export")
                if cfg.export_duckdb:
                    argv.append("--export-duckdb")
                if cfg.export_parquet:
                    argv.append("--export-parquet")

            def _stage_cb(st_name: str) -> None:
                if self._progress_hook:
                    self._progress_hook(item_id, st_name, "running")
                if self._crash_hook:
                    self._crash_hook(f"during_{st_name}", item_id)

            try:
                if self._crash_hook:
                    self._crash_hook("during_ingestion", item_id)
                exit_code, result_obj, tgt_dir, err_obj = run_audit_for_gui(
                    argv, cancel_token=cancellation, stage_hook=_stage_cb,
                )
            except Exception as exc:
                if self._crash_hook and isinstance(exc, RuntimeError) and str(exc).startswith("simulated_crash:"):
                    raise
                _cleanup_item_strays(item_out)
                if getattr(exc, "code", None) in ("cancelled", "interrupted") or exc.__class__.__name__ == "CancelledError":
                    store.upsert_item(
                        job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                        file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                        reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                        contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                        config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=eff_mode,
                        operational_status="cancelled", capability_state=CapabilityState.NOT_EVALUATED.value,
                        stage_reached="cancelled", error_code="cancelled", submission_classification=sub_cls,
                    )
                    raise
                store.upsert_item(
                    job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                    file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                    reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                    contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                    config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=eff_mode,
                    operational_status="quarantined_review", capability_state=CapabilityState.FAILED.value,
                    stage_reached="execution_error", quarantine_reason=getattr(exc, "code", "unexpected"),
                    error_code=getattr(exc, "code", "unexpected"), submission_classification=sub_cls,
                )
                return {
                    "item_id": item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                    "source_identity": safe_id, "source_sha256": src_sha,
                    "operational_status": "quarantined_review", "capability_state": CapabilityState.FAILED.value,
                    "exit_code": 5, "error_code": getattr(exc, "code", "unexpected"),
                    "resumed_from_checkpoint": False, "submission_classification": sub_cls,
                    "wall_seconds": round(perf_counter() - t_item0, 4),
                }

            if cancellation is not None:
                cancellation.check()

            if err_obj is not None or result_obj is None:
                err_c = getattr(err_obj, "code", "failed")
                _cleanup_item_strays(item_out)
                if err_c in ("cancelled", "interrupted"):
                    store.upsert_item(
                        job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                        file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                        reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                        contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                        config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=eff_mode,
                        operational_status="cancelled", capability_state=CapabilityState.NOT_EVALUATED.value,
                        stage_reached="cancelled", error_code="cancelled", submission_classification=sub_cls,
                    )
                    raise AuditError("cancelled", 130)

                op_st = "restricted" if "restricted" in err_c else "quarantined_review"
                cap_st = CapabilityState.RESTRICTED.value if "restricted" in err_c else CapabilityState.FAILED.value
                store.upsert_item(
                    job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                    file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                    reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                    contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                    config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=eff_mode,
                    operational_status=op_st, capability_state=cap_st,
                    stage_reached="failed", quarantine_reason=err_c, error_code=err_c,
                    submission_classification=sub_cls,
                )
                return {
                    "item_id": item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                    "source_identity": safe_id, "source_sha256": src_sha,
                    "operational_status": op_st, "capability_state": cap_st,
                    "exit_code": exit_code, "error_code": err_c,
                    "resumed_from_checkpoint": False, "submission_classification": sub_cls,
                    "wall_seconds": round(perf_counter() - t_item0, 4),
                }

            # Evaluate Column Mapping, Quality, and Schema/Distribution Drift!
            if self._crash_hook:
                self._crash_hook("during_validation", item_id)

            region_map_dict: dict[str, Any] = {}
            resolved_regs = [r for r in result_obj.regions if r.resolved and r.rows]
            if contract is not None:
                for reg in resolved_regs:
                    region_map_dict[reg.alias] = match_columns_to_contract(
                        reg, contract, result=result_obj, report_policy=cfg.report_policy,
                    )
            mapping_payload = raw_app_map if raw_app_map is not None else {
                "source_sha256": src_sha,
                "approved": False,
                "contract_id": c_id,
                "contract_version": c_ver,
                "region_mappings": region_map_dict,
            }
            mapping_records.append({
                "item_id": item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                "source_sha256": src_sha, **mapping_payload,
            })

            q_rep = evaluate_workbook_quality(
                result_obj,
                contract=contract,
                mapping=mapping_payload,
                report_policy=cfg.report_policy,
                limits=item_limits,
                cancellation=cancellation,
            )
            quality_records.append({
                "item_id": item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                "source_sha256": src_sha, **q_rep,
            })

            prev_snap = prior_snapshots_by_partner.get(spec.partner_id)
            drift_rep = detect_schema_and_data_drift(
                result_obj, q_rep,
                partner_id=spec.partner_id,
                reporting_period=spec.reporting_period,
                contract=contract,
                mapping=mapping_payload,
                previous_snapshot=prev_snap,
                report_policy=cfg.report_policy,
                min_group=item_limits.min_group,
            )
            prior_snapshots_by_partner[spec.partner_id] = drift_rep["current_snapshot"]
            store.save_snapshot(cfg.job_id, spec.partner_id, spec.reporting_period, src_sha, drift_rep["current_snapshot"])
            drift_records.append({
                "item_id": item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                "source_sha256": src_sha,
                "schema_drift_count": drift_rep["schema_drift_count"],
                "distribution_drift_count": drift_rep["distribution_drift_count"],
                "schema_drift": drift_rep["schema_drift"],
                "data_distribution_drift": drift_rep["data_distribution_drift"],
            })

            op_st = "partial" if (result_obj.partial or exit_code == 3) else "completed"
            has_restricted = any(
                k in result_obj.partial
                for k in ("hidden_cells_skipped", "shared_strings_restricted", "worksheet_unavailable")
            )
            cap_st = (
                CapabilityState.RESTRICTED.value if has_restricted
                else CapabilityState.SAMPLED.value if result_obj.partial
                else CapabilityState.VERIFIED.value
            )
            art_hash = compute_artifact_manifest_sha256(tgt_dir)
            meta = {
                "item_id": item_id,
                "partner_id": spec.partner_id,
                "reporting_period": spec.reporting_period,
                "source_identity": safe_id,
                "source_sha256": src_sha,
                "contract_id": c_id,
                "contract_version": c_ver,
                "operational_status": op_st,
                "capability_state": cap_st,
                "exit_code": exit_code,
                "error_code": None,
                "partial_flags": sorted(result_obj.partial),
                "artifact_dir": str(tgt_dir) if tgt_dir else None,
                "artifact_rel_dir": _rel_dir(tgt_dir),
                "artifact_manifest_sha256": art_hash,
                "regions_resolved": len(resolved_regs),
                "regions_total": len(result_obj.regions),
                "quality_issues": q_rep["issue_count"],
                "schema_drift_count": drift_rep["schema_drift_count"],
                "distribution_drift_count": drift_rep["distribution_drift_count"],
                "financial_totals": q_rep["financial_totals"],
                "submission_classification": sub_cls,
                "resumed_from_checkpoint": False,
                "wall_seconds": round(perf_counter() - t_item0, 4),
            }

            # Persist partial meta BEFORE simulated crash_hook("after_publish_before_checkpoint") so recovery can reconcile cleanly!
            store.upsert_item(
                job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=eff_mode,
                operational_status="running", capability_state=cap_st,
                stage_reached="published_pending_checkpoint", artifact_dir=tgt_dir,
                artifact_manifest_sha256=art_hash, submission_classification=sub_cls, result_meta=meta,
            )
            if self._crash_hook:
                self._crash_hook("after_publish_before_checkpoint", item_id)

            store.upsert_item(
                job_id=cfg.job_id, item_id=item_id, source_identity=safe_id, source_sha256=src_sha,
                file_size=fsize, mtime_ns=mtime_ns, partner_id=spec.partner_id,
                reporting_period=spec.reporting_period, contract_id=c_id, contract_version=c_ver,
                contract_sha256=c_sha, mapping_sha256=m_sha, engine_version=__version__,
                config_hash=cfg_hash, authorization_scope=auth_scope, requested_mode=eff_mode,
                operational_status=op_st, capability_state=cap_st, stage_reached="completed",
                artifact_dir=tgt_dir, artifact_manifest_sha256=art_hash,
                submission_classification=sub_cls, result_meta=meta,
            )
            return meta

        workers = max(1, min(4, int(cfg.max_workers)))
        if workers == 1:
            for idx, spec in enumerate(cfg.items, 1):
                if cancellation is not None and cancellation.cancelled:
                    cancelled_flag = True
                    outcomes.append({
                        "item_id": spec.item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                        "operational_status": "cancelled", "capability_state": CapabilityState.NOT_EVALUATED.value,
                        "exit_code": 130, "error_code": "cancelled", "resumed_from_checkpoint": False,
                    })
                    continue
                if aborted_fail_fast:
                    outcomes.append({
                        "item_id": spec.item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                        "operational_status": "skipped", "capability_state": CapabilityState.NOT_EVALUATED.value,
                        "exit_code": 0, "error_code": "fail_fast_skipped", "resumed_from_checkpoint": False,
                    })
                    continue
                try:
                    out = _process_single(spec, idx)
                    outcomes.append(out)
                    if cfg.fail_fast and out["operational_status"] in ("failed", "quarantined_review"):
                        aborted_fail_fast = True
                except Exception as exc:
                    if getattr(exc, "code", None) in ("cancelled", "interrupted") or exc.__class__.__name__ == "CancelledError":
                        cancelled_flag = True
                        outcomes.append({
                            "item_id": spec.item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                            "operational_status": "cancelled", "capability_state": CapabilityState.NOT_EVALUATED.value,
                            "exit_code": 130, "error_code": "cancelled", "resumed_from_checkpoint": False,
                        })
                    else:
                        raise
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_process_single, spec, idx): spec for idx, spec in enumerate(cfg.items, 1)}
                for fut in as_completed(futs):
                    spec = futs[fut]
                    try:
                        outcomes.append(fut.result())
                    except Exception as exc:
                        if getattr(exc, "code", None) in ("cancelled", "interrupted") or exc.__class__.__name__ == "CancelledError":
                            cancelled_flag = True
                            outcomes.append({
                                "item_id": spec.item_id, "partner_id": spec.partner_id, "reporting_period": spec.reporting_period,
                                "operational_status": "cancelled", "capability_state": CapabilityState.NOT_EVALUATED.value,
                                "exit_code": 130, "error_code": "cancelled", "resumed_from_checkpoint": False,
                            })
                        else:
                            raise

        missing_submissions = [
            {"partner_id": p, "reporting_period": per, "status": "missing_expected_submission"}
            for p, per in cfg.expected_submissions
            if (p, per) not in observed_partner_periods
        ]

        counts = {
            "total": len(cfg.items),
            "completed": sum(1 for o in outcomes if o["operational_status"] == "completed"),
            "partial": sum(1 for o in outcomes if o["operational_status"] == "partial"),
            "failed": sum(1 for o in outcomes if o["operational_status"] == "failed"),
            "quarantined_review": sum(1 for o in outcomes if o["operational_status"] == "quarantined_review"),
            "restricted": sum(1 for o in outcomes if o["operational_status"] == "restricted"),
            "cancelled": sum(1 for o in outcomes if o["operational_status"] == "cancelled"),
            "skipped": sum(1 for o in outcomes if o["operational_status"] == "skipped"),
            "resumed_from_checkpoint": sum(1 for o in outcomes if o.get("resumed_from_checkpoint")),
        }

        final_job_status = (
            "cancelled" if cancelled_flag
            else "failed" if (counts["failed"] or counts["quarantined_review"]) and not (counts["completed"] or counts["partial"])
            else "partial" if (counts["partial"] or counts["failed"] or counts["quarantined_review"] or counts["restricted"] or missing_submissions)
            else "completed"
        )

        # Optional Bronze/Silver/Gold Consolidation ONLY when explicitly authorized!
        from src.v2.consolidator import build_pre_consolidation_coverage, consolidate_batch_outputs
        if cfg.allow_consolidation and cfg.allow_data_export and not cancelled_flag:
            consolidation_report = consolidate_batch_outputs(
                cfg=cfg,
                outcomes=outcomes,
                mapping_records=mapping_records,
                default_contract=default_contract,
                cancellation=cancellation,
                run_id=run_id,
                input_manifest_sha256=input_manifest_sha256,
            )
            pre_cov = consolidation_report.get("pre_consolidation_coverage") or build_pre_consolidation_coverage(
                cfg, outcomes, mapping_records, default_contract=default_contract,
            )
        else:
            pre_cov = build_pre_consolidation_coverage(
                cfg, outcomes, mapping_records, default_contract=default_contract,
            )
            consolidation_report = {
                "authorized": False,
                "status": "not_requested",
                "run_id": run_id,
                "parent_job_id": cfg.job_id,
                "pre_consolidation_coverage": pre_cov,
            }

        approval_snapshot_sha256 = canonical_json_sha256({
            "run_id": run_id,
            "job_id": cfg.job_id,
            "decisions": dict(cfg.consolidation_decisions or {}),
            "mappings": [
                {
                    "item_id": m.get("item_id"),
                    "approved": bool(m.get("approved")),
                    "approval_origin": m.get("approval_origin"),
                    "canonical_content_sha256": m.get("canonical_content_sha256"),
                }
                for m in mapping_records
            ],
        })

        summary = {
            "schema_version": 2,
            "run_id": run_id,
            "job_id": cfg.job_id,
            "parent_job_id": cfg.job_id,
            "input_manifest_sha256": input_manifest_sha256,
            "approval_snapshot_sha256": approval_snapshot_sha256,
            "versions": version_info(),
            "status": final_job_status,
            "report_policy": cfg.report_policy,
            "engine_version": __version__,
            "mode": cfg.mode,
            "cancelled": cancelled_flag,
            "wall_seconds": round(perf_counter() - t_start, 4),
            "counts": counts,
            "outcomes": outcomes,
            "submissions": submission_events,
            "missing_submissions": missing_submissions,
            "pre_consolidation_coverage": pre_cov,
            "mappings": mapping_records,
            "quality_findings": quality_records,
            "drift_findings": drift_records,
            "consolidation": consolidation_report,
        }
        store.upsert_job(cfg.job_id, cfg_hash, final_job_status, __version__, cfg.report_policy, {"counts": counts})
        return summary
