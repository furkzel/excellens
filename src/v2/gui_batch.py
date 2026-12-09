"""Headless GUI workflow controllers for Batch & Partner Intelligence without implicit permission escalation."""
from pathlib import Path
from typing import Any

from src.contracts import AuthorizationScope, CancellationToken
from src.exporter import json_file
from src.models import Limits
from src.security import AuditError, local_path
from src.v2.batch import (
    LocalBatchOrchestrator,
    PartnerBatchItemSpec,
    PartnerBatchJobConfig,
    discover_batch_inputs,
)
from src.v2.batch_reporter import write_batch_reports
from src.v2.partner_contracts import (
    CanonicalColumnSpec,
    PartnerContract,
    approve_partner_contract,
    load_partner_contract,
    save_partner_contract,
)


def scan_batch_folder(
    folder: Path,
    *,
    recursive: bool = False,
    partner_id: str = "default_partner",
    reporting_period: str = "unspecified",
) -> tuple[list[PartnerBatchItemSpec], list[dict[str, str]]]:
    """Safely discover .xlsx/.xlsm files in a local folder, excluding Excel lock files."""
    items, excluded = discover_batch_inputs(folder=folder, recursive=recursive)
    tagged = [
        PartnerBatchItemSpec(
            item_id=it.item_id,
            source_path=it.source_path,
            partner_id=partner_id,
            reporting_period=reporting_period,
            expected_sha256=it.expected_sha256,
            contract_path=it.contract_path,
            approved_mapping_path=it.approved_mapping_path,
            authorization=it.authorization,
            limits=it.limits,
        )
        for it in items
    ]
    return tagged, excluded


def approve_mapping_document(
    mapping_record: dict[str, Any],
    out_path: Path,
    *,
    overrides_by_region: dict[str, dict[str, str]] | None = None,
) -> Path:
    """Explicitly approve resolved/clarified column mappings and persist local mapping JSON."""
    local_path(out_path)
    doc = dict(mapping_record)
    reg_maps = dict(doc.get("region_mappings", {}))
    for r_alias, col_fixes in (overrides_by_region or {}).items():
        rm = dict(reg_maps.get(r_alias, {}))
        new_cols = []
        for c in rm.get("columns", ()):
            c_copy = dict(c)
            cid = c_copy.get("source_col_id")
            if cid in col_fixes:
                c_copy["canonical_name"] = col_fixes[cid]
                c_copy["mapping_state"] = "verified_exact"
                c_copy["conflicts"] = []
                c_copy["requires_user_approval"] = False
            new_cols.append(c_copy)
        rm["columns"] = new_cols
        rm["ambiguous_columns"] = [c["source_col_id"] for c in new_cols if c.get("mapping_state") == "ambiguous"]
        reg_maps[r_alias] = rm

    for r_alias, rm in reg_maps.items():
        if rm.get("ambiguous_columns"):
            raise AuditError("plan_approval", 2, (f"unresolved_ambiguous_mapping:{r_alias}",))

    doc["region_mappings"] = reg_maps
    doc["approved"] = True
    json_file(out_path, doc)
    return out_path


def create_and_save_contract(
    out_path: Path,
    *,
    contract_id: str,
    partner_id: str,
    business_grain: str,
    currency: str | None,
    columns: list[dict[str, Any]],
    approve: bool = False,
) -> PartnerContract:
    """Create, validate, optionally approve, and persist a local PartnerContract."""
    specs = tuple(
        CanonicalColumnSpec(
            canonical_name=str(c["canonical_name"]),
            aliases=tuple(c.get("aliases", ())),
            required=bool(c.get("required", True)),
            expected_type=str(c.get("expected_type", "text")),
            is_key=bool(c.get("is_key", False)),
            allowed_values=tuple(c.get("allowed_values", ())),
            missing_policy=str(c.get("missing_policy", "flag")),
            currency=c.get("currency", currency),
            unit_scale=str(c.get("unit_scale", "units")),
            concept_tag=str(c.get("concept_tag", "")),
        )
        for c in columns
    )
    ctr = PartnerContract(
        contract_id=contract_id,
        partner_id=partner_id,
        business_grain=business_grain,
        currency=currency,
        columns=specs,
    )
    if approve:
        ctr = approve_partner_contract(ctr)
    save_partner_contract(out_path, ctr)
    return ctr


def run_batch_job_headless(
    *,
    job_id: str,
    output_root: Path,
    items: tuple[PartnerBatchItemSpec, ...],
    mode: str = "architecture",
    report_policy: str = "redacted",
    contract_path: Path | None = None,
    allow_data_export: bool = False,
    allow_consolidation: bool = False,
    export_duckdb: bool = True,
    model_sqlite: bool = False,
    export_parquet: bool = False,
    consolidation_decisions: dict[str, dict[str, Any] | str] | None = None,
    resume: bool = False,
    retry_failed: bool = False,
    fail_fast: bool = False,
    max_workers: int = 1,
    limits: Limits | None = None,
    cancellation: CancellationToken | None = None,
    progress_hook=None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Headless Batch UI runner enforcing fail-closed permissions before orchestration."""
    if allow_consolidation and not allow_data_export:
        raise AuditError("export_permission", 2, ("consolidation_requires_allow_data_export",))
    if mode != "export" and (allow_data_export or allow_consolidation):
        raise AuditError("arguments", 2, ("export_or_consolidation_requires_export_mode",))

    norm_decisions = {
        k: ({"disposition": v} if isinstance(v, str) else dict(v))
        for k, v in (consolidation_decisions or {}).items()
    }

    # Do NOT escalate per-item AuthorizationScope silently; preserve explicit item permissions
    cfg = PartnerBatchJobConfig(
        job_id=job_id,
        output_root=output_root,
        items=items,
        limits=limits or Limits(),
        mode=mode,
        report_policy=report_policy,
        engine="v2",
        max_workers=max_workers,
        fail_fast=fail_fast,
        resume=resume,
        retry_failed=retry_failed,
        allow_consolidation=allow_consolidation,
        allow_data_export=allow_data_export,
        export_duckdb=export_duckdb,
        export_parquet=export_parquet,
        model_sqlite=model_sqlite,
        default_contract_path=contract_path,
        consolidation_decisions=norm_decisions,
    )
    orch = LocalBatchOrchestrator(progress_hook=progress_hook)
    summary = orch.run_partner_batch(cfg, cancellation=cancellation)
    report_paths = write_batch_reports(output_root, summary, write_xlsx=True)
    return summary, report_paths


def extract_batch_view_data(summary: dict[str, Any] | None) -> dict[str, list[tuple]]:
    """Convert batch summary into privacy-safe tuples for Tkinter Treeviews."""
    if not summary:
        return {"outcomes": [], "drifts": [], "quality": []}
    outcomes = [
        (
            o.get("item_id", ""),
            o.get("partner_id", ""),
            o.get("reporting_period", ""),
            o.get("operational_status", ""),
            o.get("capability_state", ""),
            o.get("quality_issues", 0),
            o.get("schema_drift_count", 0),
        )
        for o in summary.get("outcomes", ())
    ]
    drifts = []
    for dr in summary.get("drift_findings", ()):
        for sd in dr.get("schema_drift", ()):
            drifts.append((dr.get("item_id", ""), "schema", sd.get("drift_kind", ""), sd.get("scope", ""), sd.get("severity", "")))
        for dd in dr.get("data_distribution_drift", ()):
            drifts.append((dr.get("item_id", ""), "distribution_review", dd.get("metric", ""), dd.get("scope", ""), "review"))
    quality = []
    for qr in summary.get("quality_findings", ()):
        for iss in qr.get("issues", ()):
            quality.append((qr.get("item_id", ""), iss.get("category", ""), iss.get("severity", ""), iss.get("source_coordinates", ""), iss.get("affected_count")))
    return {"outcomes": outcomes, "drifts": drifts, "quality": quality}
