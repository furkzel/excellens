"""Summary-only offline HTML/XLSX/JSON batch reporting with portable relative paths, provenance & formula safety."""
from html import escape
import json
from pathlib import Path
import shutil
from typing import Any

from src.exporter import json_file
from src.security import local_path
from src.v2.partner_contracts import canonical_json_sha256, file_sha256
from src.version import version_info

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CANONICAL_HASH_RULES = (
    "UTF-8 compact sorted-key canonical JSON: json.dumps(obj, sort_keys=True, "
    "ensure_ascii=False, separators=(',', ':')) hashed with SHA-256; "
    "binary DB/Parquet files additionally carry raw byte file SHA-256."
)


def neutralize_spreadsheet_cell(val: Any) -> Any:
    """Prevent Excel/LibreOffice formula injection in generated summary XLSX reports."""
    if not isinstance(val, str):
        return val
    if val and val[0] in _FORMULA_PREFIXES:
        return "'" + val
    return val


def _portable_outcome(o: dict[str, Any], output_root: Path) -> dict[str, Any]:
    """Strip developer/workstation absolute paths from serialized outcomes into relative refs."""
    copy_o = dict(o)
    raw_dir = copy_o.get("artifact_dir")
    rel_dir = copy_o.get("artifact_rel_dir")
    if not rel_dir and raw_dir:
        try:
            rel_dir = Path(raw_dir).resolve().relative_to(output_root.resolve()).as_posix()
        except Exception:
            rel_dir = Path(raw_dir).name
    copy_o["artifact_dir"] = rel_dir
    copy_o["artifact_rel_dir"] = rel_dir
    return copy_o


def write_batch_reports(
    output_root: Path,
    job_summary: dict[str, Any],
    *,
    write_xlsx: bool = True,
) -> dict[str, str]:
    """Emit machine-readable batch JSONs and offline HTML/XLSX summary reports without leaking raw cell data."""
    local_path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    stage_dir = output_root / ".reports_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    reports_dir = output_root / "reports"
    report_policy = job_summary.get("report_policy", "redacted")
    run_id = job_summary.get("run_id") or ""
    parent_job_id = job_summary.get("parent_job_id") or job_summary["job_id"]
    input_manifest_sha256 = job_summary.get("input_manifest_sha256") or ""
    approval_snapshot_sha256 = job_summary.get("approval_snapshot_sha256") or ""
    versions = job_summary.get("versions") or version_info()
    portable_outcomes = [_portable_outcome(o, output_root) for o in job_summary.get("outcomes", [])]
    pre_cov = job_summary.get("pre_consolidation_coverage") or []
    cons = job_summary.get("consolidation", {}) or {}

    try:
        provenance_header = {
            "schema_version": 2,
            "run_id": run_id,
            "job_id": job_summary["job_id"],
            "parent_job_id": parent_job_id,
            "input_manifest_sha256": input_manifest_sha256,
            "approval_snapshot_sha256": approval_snapshot_sha256,
            "versions": versions,
            "canonical_hash_rules": _CANONICAL_HASH_RULES,
        }
        manifest_doc = {
            **provenance_header,
            "status": job_summary["status"],
            "report_policy": report_policy,
            "engine_version": job_summary.get("engine_version") or versions["engine_version"],
            "mode": job_summary.get("mode"),
            "cancelled": job_summary.get("cancelled", False),
            "wall_seconds": job_summary.get("wall_seconds"),
            "counts": job_summary["counts"],
            "submissions": job_summary.get("submissions", []),
            "missing_submissions": job_summary.get("missing_submissions", []),
            "pre_consolidation_coverage": pre_cov,
            "consolidation_status": cons.get("status", "not_requested"),
        }
        manifest_doc["canonical_content_sha256"] = canonical_json_sha256(manifest_doc)
        json_file(stage_dir / "batch_manifest.json", manifest_doc)

        json_file(stage_dir / "batch_results.json", {
            **provenance_header,
            "status": job_summary["status"],
            "outcomes": portable_outcomes,
            "pre_consolidation_coverage": pre_cov,
        })
        json_file(stage_dir / "schema_drift.json", {
            **provenance_header,
            "drift_findings": job_summary.get("drift_findings", []),
        })
        json_file(stage_dir / "quality_findings.json", {
            **provenance_header,
            "quality_findings": job_summary.get("quality_findings", []),
        })
        json_file(stage_dir / "reconciliation.json", {
            **provenance_header,
            "consolidation": cons,
            "pre_consolidation_coverage": pre_cov,
            "per_item_financial_totals": [
                {
                    "item_id": o["item_id"],
                    "partner_id": o["partner_id"],
                    "reporting_period": o["reporting_period"],
                    "financial_totals": o.get("financial_totals", {}),
                }
                for o in portable_outcomes
            ],
        })
        json_file(stage_dir / "mapping_lineage.json", {
            **provenance_header,
            "mappings": job_summary.get("mappings", []),
            "consolidation_lineage": cons.get("lineage", []),
        })

        # Offline CSP-hardened HTML summary & executive report
        cnt = job_summary["counts"]
        rows_html = []
        disp_by_id = {c["item_id"]: c for c in pre_cov}
        for o in portable_outcomes:
            dv = disp_by_id.get(o.get("item_id"), {})
            rows_html.append(
                "<tr>"
                f"<td>{escape(str(o.get('item_id', '')))}</td>"
                f"<td>{escape(str(o.get('partner_id', '')))}</td>"
                f"<td>{escape(str(o.get('reporting_period', '')))}</td>"
                f"<td>{escape(str(o.get('operational_status', '')))}</td>"
                f"<td>{escape(str(o.get('capability_state', '')))}</td>"
                f"<td>{escape(str(dv.get('disposition', 'pending_decision')))}</td>"
                f"<td>{escape(str(o.get('submission_classification', '')))}</td>"
                f"<td>{escape(str(o.get('quality_issues', '—')))}</td>"
                f"<td>{escape(str(o.get('schema_drift_count', '—')))}</td>"
                f"<td>{escape(str(o.get('artifact_rel_dir') or o.get('error_code') or '—'))}</td>"
                "</tr>"
            )
        missing_rows = "".join(
            f"<tr><td>{escape(m['partner_id'])}</td><td>{escape(m['reporting_period'])}</td><td>{escape(m['status'])}</td></tr>"
            for m in job_summary.get("missing_submissions", [])
        ) or "<tr><td colspan='3'>None</td></tr>"

        cov_rows = "".join(
            f"<tr><td>{escape(str(c['item_id']))}</td><td>{escape(str(c.get('disposition', '')))}</td>"
            f"<td>{'Yes' if c.get('included_in_gold') else 'No'}</td>"
            f"<td>{escape(str(c.get('reason', '')))}</td></tr>"
            for c in pre_cov
        ) or "<tr><td colspan='4'>None</td></tr>"

        gold_rows_html = "".join(
            f"<tr><td>{escape(str(g['table_name']))}</td><td>{escape(str(g['currency']))}</td>"
            f"<td>{escape(str(g['rows']))}</td><td>{escape(json.dumps(g.get('measure_totals', {})))}</td>"
            f"<td>{'Verified' if g.get('bag_equivalence_verified') else 'Unverified'}</td></tr>"
            for g in (cons.get("gold_tables") or ())
        ) or "<tr><td colspan='5'>Consolidation not materialized in this run</td></tr>"

        unapproved_maps = sum(1 for m in job_summary.get("mappings", []) if not m.get("approved"))
        unresolved_disp = sum(1 for c in pre_cov if c.get("disposition") in ("pending_decision", "duplicate_candidate_pending_review"))
        html_text = (
            "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline';\">"
            "<title>ExcelLens Batch Report</title>"
            "<style>body{font-family:Segoe UI,system-ui,sans-serif;margin:24px;color:#142333;background:#f4f7f9}"
            "h1,h2{color:#102838}table{width:100%;border-collapse:collapse;background:#fff;margin-bottom:20px}"
            "th,td{padding:8px 10px;border:1px solid #d7e2e8;text-align:left;font-size:13px}"
            "th{background:#143447;color:#fff}.kpi{display:inline-block;background:#fff;border:1px solid #d7e2e8;"
            "border-left:4px solid #187383;padding:8px 14px;margin:0 10px 10px 0}"
            ".exec{background:#fff;border:1px solid #d7e2e8;border-left:4px solid #143447;padding:12px 16px;margin:12px 0}</style></head><body>"
            f"<h1>ExcelLens v{escape(str(versions['product_version']))} · Offline Batch Report</h1>"
            f"<p>Job: <b>{escape(str(job_summary['job_id']))}</b> · Run ID: <code>{escape(str(run_id))}</code> · "
            f"Execution Status: <b>{escape(str(job_summary['status']))}</b> · Policy: <b>{escape(report_policy)}</b> · "
            f"Consolidation: <b>{escape(str(cons.get('status', 'not_requested')))}</b></p>"
            "<div class='exec'><b>Executive Summary (Data Validity vs Execution):</b> "
            f"Inspected={cnt['completed'] + cnt['partial']} of {cnt['total']} items; "
            f"Excluded/Failed/Quarantined={cnt['quarantined_review'] + cnt['failed'] + cnt['restricted']}; "
            f"Mappings awaiting owner approval={unapproved_maps}; Dispositions pending={unresolved_disp}; "
            f"Consolidated DB=<code>{escape(str(cons.get('duckdb_file') or 'none'))}</code> "
            f"(SHA-256: <code>{escape(str(cons.get('duckdb_sha256') or '—')[:16])}</code>).</div>"
            f"<div><span class='kpi'>Total: <b>{cnt['total']}</b></span>"
            f"<span class='kpi'>Completed/Partial: <b>{cnt['completed'] + cnt['partial']}</b></span>"
            f"<span class='kpi'>Quarantined/Failed: <b>{cnt['quarantined_review'] + cnt['failed']}</b></span>"
            f"<span class='kpi'>Resumed: <b>{cnt.get('resumed_from_checkpoint', 0)}</b></span></div>"
            "<h2>Workbook Outcomes, Dispositions & Relative Artifacts</h2>"
            "<table><thead><tr><th>Item</th><th>Partner</th><th>Period</th><th>Op Status</th><th>Capability</th><th>Disposition</th><th>Submission</th><th>Quality Issues</th><th>Schema Drifts</th><th>Artifact / Error</th></tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody></table>"
            "<h2>Pre-Consolidation Coverage & Owner Dispositions</h2>"
            "<table><thead><tr><th>Item</th><th>Disposition</th><th>In Gold</th><th>Reason / Evidence</th></tr></thead>"
            f"<tbody>{cov_rows}</tbody></table>"
            "<h2>Consolidated Gold Reconciliation</h2>"
            "<table><thead><tr><th>Gold Table</th><th>Currency</th><th>Rows</th><th>Exact Decimal Totals</th><th>Bag Equivalence</th></tr></thead>"
            f"<tbody>{gold_rows_html}</tbody></table>"
            "<h2>Missing Expected Submissions</h2>"
            f"<table><thead><tr><th>Partner</th><th>Period</th><th>Status</th></tr></thead><tbody>{missing_rows}</tbody></table>"
            "</body></html>"
        )
        (stage_dir / "batch_report.html").write_text(html_text, encoding="utf-8")

        out_paths: dict[str, str] = {
            "batch_manifest": str(reports_dir / "batch_manifest.json"),
            "batch_results": str(reports_dir / "batch_results.json"),
            "schema_drift": str(reports_dir / "schema_drift.json"),
            "quality_findings": str(reports_dir / "quality_findings.json"),
            "reconciliation": str(reports_dir / "reconciliation.json"),
            "mapping_lineage": str(reports_dir / "mapping_lineage.json"),
            "batch_report_html": str(reports_dir / "batch_report.html"),
        }

        if write_xlsx:
            try:
                import openpyxl
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "Batch_Outcomes"
                ws.append(["Item", "Partner", "Period", "Op_Status", "Capability", "Disposition", "Submission", "Quality_Issues", "Schema_Drifts", "Relative_Artifact_Or_Error"])
                for o in portable_outcomes:
                    dv = disp_by_id.get(o.get("item_id"), {})
                    ws.append([
                        neutralize_spreadsheet_cell(o.get("item_id", "")),
                        neutralize_spreadsheet_cell(o.get("partner_id", "")),
                        neutralize_spreadsheet_cell(o.get("reporting_period", "")),
                        neutralize_spreadsheet_cell(o.get("operational_status", "")),
                        neutralize_spreadsheet_cell(o.get("capability_state", "")),
                        neutralize_spreadsheet_cell(dv.get("disposition", "pending_decision")),
                        neutralize_spreadsheet_cell(o.get("submission_classification", "")),
                        o.get("quality_issues", 0),
                        o.get("schema_drift_count", 0),
                        neutralize_spreadsheet_cell(o.get("artifact_rel_dir") or o.get("error_code") or ""),
                    ])
                ws2 = wb.create_sheet("Missing_Submissions")
                ws2.append(["Partner", "Period", "Status"])
                for m in job_summary.get("missing_submissions", []):
                    ws2.append([
                        neutralize_spreadsheet_cell(m["partner_id"]),
                        neutralize_spreadsheet_cell(m["reporting_period"]),
                        neutralize_spreadsheet_cell(m["status"]),
                    ])
                xlsx_p = stage_dir / "batch_report.xlsx"
                wb.save(xlsx_p)
                out_paths["batch_report_xlsx"] = str(reports_dir / "batch_report.xlsx")
            except ImportError:
                pass

        if reports_dir.exists():
            shutil.rmtree(reports_dir)
        stage_dir.replace(reports_dir)
        return out_paths
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
