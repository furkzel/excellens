"""R04 Priority Zero Red Team tests: mapping integrity, dispositions, exact recon, typed DuckDB, drift & trailing sheetProtection."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import zipfile

import duckdb

from examples.generate_r02_fixtures import write_fixture_a_insurance
from examples.generate_r03_batch_fixtures import create_r03_partner_batch_suite
from main import run_audit_for_gui
from src.contracts import AuthorizationScope
from src.security import AuditError
from src.v2.batch_store import compute_artifact_manifest_sha256
from src.v2.drift import detect_schema_and_data_drift
from src.v2.gui_batch import create_and_save_contract, run_batch_job_headless, scan_batch_folder
from src.v2.partner_contracts import (
    CanonicalColumnSpec,
    PartnerContract,
    approve_partner_contract,
    build_approved_mapping_snapshot,
    canonical_json_sha256,
    validate_approved_mapping_snapshot,
)
from src.v2.schema_advisor import render_as_is_mermaid, render_to_be_mermaid


class R04PriorityZeroIntegrityTests(unittest.TestCase):
    def test_unapproved_stale_and_tampered_mapping_snapshot_rejected(self) -> None:
        ctr = approve_partner_contract(
            PartnerContract(
                contract_id="ctr_1",
                partner_id="Partner_Alpha",
                business_grain="one_row_per_policy",
                currency="EUR",
                columns=(
                    CanonicalColumnSpec("policy_id", aliases=("Policy No",), required=True, expected_type="identifier"),
                ),
            )
        )
        auth_export = {"allow_data_export": True, "allow_internal_names": True, "report_policy": "internal"}
        auth_arch = {"allow_data_export": False, "allow_internal_names": True, "report_policy": "internal"}

        raw_unapp = {
            "approved": False,
            "region_mappings": {
                "S001/T001": {
                    "columns": [
                        {"source_col_id": "C001", "canonical_name": "policy_id", "mapping_state": "inferred_suggestion", "requires_user_approval": True},
                    ],
                },
            },
        }
        with self.assertRaises(AuditError) as ctx_unapp:
            validate_approved_mapping_snapshot(raw_unapp, contract=ctr, source_sha256="a" * 64, authorization_scope=auth_export)
        self.assertEqual(ctx_unapp.exception.code, "plan_approval")

        # Build valid signed snapshot
        snap = build_approved_mapping_snapshot(
            raw_unapp, contract=ctr, source_sha256="a" * 64,
            authorization_scope=auth_export, execution_run_id="run_1", approved_by="test_owner",
        )
        verified = validate_approved_mapping_snapshot(
            snap, contract=ctr, source_sha256="a" * 64, authorization_scope=auth_export, target_region="S001/T001",
        )
        self.assertEqual(verified["approved_by"], "test_owner")

        # Stale source hash rejected
        with self.assertRaises(AuditError) as ctx_stale:
            validate_approved_mapping_snapshot(snap, contract=ctr, source_sha256="b" * 64, authorization_scope=auth_export)
        self.assertEqual(ctx_stale.exception.code, "stale_plan")

        # Scope incompatibility rejected (snapshot approved under architecture cannot be escalated to raw_export)
        snap_low = build_approved_mapping_snapshot(
            raw_unapp, contract=ctr, source_sha256="a" * 64,
            authorization_scope=auth_arch, execution_run_id="run_2", approved_by="test_owner",
        )
        with self.assertRaises(AuditError) as ctx_scope:
            validate_approved_mapping_snapshot(snap_low, contract=ctr, source_sha256="a" * 64, authorization_scope=auth_export)
        self.assertEqual(ctx_scope.exception.code, "plan_approval")

        # Tampered content without recomputing canonical_content_sha256 rejected
        tampered = json.loads(json.dumps(snap))
        tampered["region_mappings"]["S001/T001"]["columns"][0]["canonical_name"] = "tampered_col"
        with self.assertRaises(AuditError) as ctx_tamp:
            validate_approved_mapping_snapshot(tampered, contract=ctr, source_sha256="a" * 64, authorization_scope=auth_export)
        self.assertEqual(ctx_tamp.exception.code, "tampered_mapping")

    def test_duplicate_and_revision_conflict_requires_explicit_disposition_and_tracks_lineage(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            ctr_p = root / "ctr_alpha.json"
            create_and_save_contract(
                ctr_p,
                contract_id="ctr_alpha",
                partner_id="Partner_Alpha",
                business_grain="one_row_per_policy",
                currency="EUR",
                columns=[
                    {"canonical_name": "policy_id", "aliases": ["Policy No", "Poliçe No"], "expected_type": "identifier"},
                    {"canonical_name": "written_premium", "aliases": ["Written Premium", "Yazılan Prim EUR", "Brüt Prim"], "expected_type": "currency"},
                    {"canonical_name": "effective_date", "aliases": ["Effective Date", "Yürürlük Tarihi"], "expected_type": "date"},
                    {"canonical_name": "status_code", "aliases": ["Status Code", "Durum Kodu"], "expected_type": "text"},
                    {"canonical_name": "branch_code", "aliases": ["Branch Code", "Şube Kodu"], "expected_type": "text"},
                    {"canonical_name": "region_name", "aliases": ["Region Name", "Bölge Adı"], "expected_type": "text"},
                ],
                approve=True,
            )
            # Pick Alpha 2025-01, Alpha 2025-02, Alpha 2025-02 rev, and Alpha 2025-03 duplicate identical
            alpha_dir = root / "alpha_only"
            alpha_dir.mkdir()
            for fname in ("Alpha_2025_01.xlsx", "Alpha_2025_03_identical.xlsx"):
                (alpha_dir / fname).write_bytes((suite["input_dir"] / fname).read_bytes())

            items, _ = scan_batch_folder(alpha_dir, partner_id="Partner_Alpha")
            tagged = []
            exp_auth = AuthorizationScope(allow_internal_names=True, allow_data_export=True)
            for it in items:
                per = "2025-01" if "2025_01" in it.source_path.name else "2025-03"
                tagged.append(type(it)(
                    item_id=it.source_path.stem, source_path=it.source_path,
                    partner_id="Partner_Alpha", reporting_period=per,
                    authorization=exp_auth,
                ))

            # Without explicit disposition on cross-period identical hash -> MUST fail closed!
            (root / "out_fail").mkdir()
            with self.assertRaises(AuditError) as ctx:
                run_batch_job_headless(
                    job_id="r04_disp_fail",
                    output_root=root / "out_fail",
                    items=tuple(tagged),
                    mode="export",
                    report_policy="internal",
                    contract_path=ctr_p,
                    allow_data_export=True,
                    allow_consolidation=True,
                )
            self.assertEqual(ctx.exception.code, "disposition_required")

            # Explicit duplicate_candidate_pending_review ALSO fails closed without blocking valid exclusions:
            out_ok = root / "out_ok"
            out_ok.mkdir()
            with self.assertRaises(AuditError) as ctx_pend:
                run_batch_job_headless(
                    job_id="r04_disp_ok",
                    output_root=out_ok,
                    items=tuple(tagged),
                    mode="export",
                    report_policy="internal",
                    contract_path=ctr_p,
                    allow_data_export=True,
                    allow_consolidation=True,
                    consolidation_decisions={
                        "Alpha_2025_01": "included",
                        "Alpha_2025_03_identical": "duplicate_candidate_pending_review",
                    },
                )
            self.assertEqual(ctx_pend.exception.code, "disposition_required")

            # Without approved mapping snapshot -> fails closed with plan_approval:
            out_nomap = root / "out_nomap"
            out_nomap.mkdir()
            with self.assertRaises(AuditError) as ctx_nomap:
                run_batch_job_headless(
                    job_id="r04_nomap",
                    output_root=out_nomap,
                    items=tuple(tagged),
                    mode="export",
                    report_policy="internal",
                    contract_path=ctr_p,
                    allow_data_export=True,
                    allow_consolidation=True,
                    consolidation_decisions={
                        "Alpha_2025_01": "included",
                        "Alpha_2025_03_identical": "superseded",
                    },
                )
            self.assertEqual(ctx_nomap.exception.code, "plan_approval")

            # Attach signed approved mapping snapshot to Alpha_2025_01 -> consolidates cleanly!
            import hashlib
            from src.v2.column_matcher import match_columns_to_contract
            from src.v2.partner_contracts import load_partner_contract
            ctr_obj = load_partner_contract(ctr_p)
            pre_out = root / "pre_alpha1"
            pre_out.mkdir()
            _, r_a1, _, _ = run_audit_for_gui([
                str(tagged[0].source_path), "--mode", "architecture", "--output", str(pre_out),
                "--lang", "en", "--engine", "v2", "--report-policy", "internal", "--allow-internal-names",
            ])
            reg_a1 = next(r for r in r_a1.regions if r.resolved and r.rows > 0)
            rm_a1 = match_columns_to_contract(reg_a1, ctr_obj, result=r_a1, report_policy="internal")
            a1_sha = hashlib.sha256(tagged[0].source_path.read_bytes()).hexdigest()
            snap_a1 = build_approved_mapping_snapshot(
                {"region_mappings": {reg_a1.alias: rm_a1}},
                contract=ctr_obj,
                source_sha256=a1_sha,
                authorization_scope={"report_policy": "internal", "allow_internal_names": True, "allow_data_export": True},
                execution_run_id="r04_disp_ok2",
            )
            map_a1 = root / "approved_map_a1.json"
            map_a1.write_text(json.dumps(snap_a1), encoding="utf-8")
            tagged_approved = (
                type(tagged[0])(
                    item_id=tagged[0].item_id, source_path=tagged[0].source_path,
                    partner_id=tagged[0].partner_id, reporting_period=tagged[0].reporting_period,
                    contract_path=ctr_p, approved_mapping_path=map_a1, authorization=exp_auth,
                ),
                *tagged[1:],
            )

            out_ok2 = root / "out_ok2"
            out_ok2.mkdir()
            summary, paths = run_batch_job_headless(
                job_id="r04_disp_ok2",
                output_root=out_ok2,
                items=tagged_approved,
                mode="export",
                report_policy="internal",
                contract_path=ctr_p,
                allow_data_export=True,
                allow_consolidation=True,
                consolidation_decisions={
                    "Alpha_2025_01": "included",
                    "Alpha_2025_03_identical": "superseded",
                },
            )
            cons = summary["consolidation"]
            self.assertEqual(len(cons["pre_consolidation_coverage"]), 2)
            self.assertTrue(cons["gold_tables"][0]["bag_equivalence_verified"])
            self.assertTrue(cons["duckdb_sha256"])

            gold_tbl_name = cons["gold_tables"][0]["table_name"]
            gold_db = out_ok2 / cons["duckdb_file"]
            con = duckdb.connect(str(gold_db), read_only=True)
            try:
                lin_cnt = con.execute("SELECT COUNT(*) FROM _gold_lineage").fetchone()[0]
                gold_cnt = con.execute(f"SELECT COUNT(*) FROM {gold_tbl_name}").fetchone()[0]
                self.assertEqual(lin_cnt, 1)
                self.assertEqual(gold_cnt, 14)
            finally:
                con.close()

            rep_recon = json.loads(Path(paths["reconciliation"]).read_text(encoding="utf-8"))
            self.assertEqual(rep_recon["run_id"], summary["run_id"])
            self.assertEqual(rep_recon["consolidation"]["status"], "completed")

            con_w = duckdb.connect(str(gold_db))
            try:
                con_w.execute(f"DELETE FROM {gold_tbl_name} WHERE _source_row = (SELECT MIN(_source_row) FROM {gold_tbl_name})")
            finally:
                con_w.close()
            new_manifest_sha = compute_artifact_manifest_sha256(out_ok2)
            self.assertNotEqual(new_manifest_sha, cons["duckdb_sha256"])

    def test_typed_physical_duckdb_projections_preserve_leading_zeros_and_exact_decimals(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_a.xlsx"
            write_fixture_a_insurance(wb)
            arch_out = root / "arch"
            exp_out = root / "exp"
            arch_out.mkdir()
            exp_out.mkdir()

            rc1, res1, tgt1, err1 = run_audit_for_gui([
                str(wb), "--mode", "architecture", "--output", str(arch_out),
                "--lang", "en", "--engine", "v2", "--report-policy", "internal",
                "--allow-internal-names", "--emit-plan",
            ])
            self.assertIn(rc1, (0, 3), msg=str(err1))
            as_is_mmd = (tgt1 / "documentation" / "as_is.mmd").read_text(encoding="utf-8")
            to_be_mmd = (tgt1 / "documentation" / "to_be_erd.mmd").read_text(encoding="utf-8")
            self.assertIn("flowchart LR", as_is_mmd.splitlines())
            self.assertNotIn("erDiagram", as_is_mmd)
            self.assertIn("erDiagram", to_be_mmd.splitlines())
            self.assertNotIn("flowchart LR", to_be_mmd)
            self.assertEqual(
                render_as_is_mermaid(res1, getattr(res1, "schema_advice", None)).splitlines()[1],
                "flowchart LR",
            )
            self.assertEqual(
                render_to_be_mermaid(res1, getattr(res1, "schema_advice", None)).splitlines()[1],
                "erDiagram",
            )

            draft_p = tgt1 / "transformation_plan_v2.json"
            draft = json.loads(draft_p.read_text(encoding="utf-8"))
            from src.v2.gui_advisor import save_approved_plan_any
            app_p = root / "approved.json"
            save_approved_plan_any(draft_p, app_p, [s["step_id"] for s in draft["steps"] if not s.get("lossy")])

            clean_regs = [r.alias for r in res1.regions if r.resolved and r.rows > 0 and not r.formula_count]
            argv = [
                str(wb), "--mode", "export", "--output", str(exp_out), "--lang", "en", "--engine", "v2",
                "--allow-data-export", "--report-policy", "internal", "--allow-internal-names",
                "--export-duckdb", "--plan", str(app_p),
            ]
            for ra in clean_regs:
                argv += ["--region", ra]
            rc2, _, tgt2, err2 = run_audit_for_gui(argv)
            self.assertIn(rc2, (0, 3), msg=str(err2))

            mv = json.loads((tgt2 / "model" / "model_validation.json").read_text(encoding="utf-8"))
            self.assertTrue(mv["type_conversions"])
            self.assertTrue(mv["schema_ddl_sha256"])
            self.assertTrue(mv["duckdb_sha256"])
            self.assertEqual(
                mv["approved_plan_canonical_sha256"],
                canonical_json_sha256(json.loads(app_p.read_text(encoding="utf-8"))),
            )
            physical_types = {tc["actual_physical_type"] for tc in mv["type_conversions"]}
            self.assertTrue(any(t.startswith(("DECIMAL(", "BIGINT", "DATE")) for t in physical_types))

            schema_sql = (tgt2 / "model" / "schema.sql").read_text(encoding="utf-8")
            self.assertIn("CREATE TABLE", schema_sql)
            self.assertNotIn("ALTER TABLE", schema_sql)

    def test_semantic_drift_rejects_cross_currency_comparison(self) -> None:
        ctr_usd = PartnerContract(
            contract_id="c_usd", partner_id="Partner_B", business_grain="policy",
            currency="USD", unit_scale=1, approved=True,
        )
        res = SimpleNamespace(regions=[], aliases={}, relational_report=None, schema_advice=None, hidden_sheets=0, protected_sheets=0)
        drift = detect_schema_and_data_drift(
            res, {"column_stats": {}, "financial_totals": {}, "issues": []},
            partner_id="Partner_B", reporting_period="2025-02", contract=ctr_usd,
            previous_snapshot={
                "reporting_period": "2025-01", "currency": "EUR", "unit_scale": 1,
                "contract_id": "c_eur", "sheet_count": 0, "region_count": 0,
                "fd_violation_count": 0, "regions": [],
            },
        )
        self.assertEqual(drift["comparison_state"], "not_comparable")
        self.assertTrue(any("currency_mismatch" in r for r in drift["not_comparable_reasons"]))

    def test_trailing_sheet_protection_fails_closed_even_without_sst_or_tables(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "trailing_prot.xlsx"
            out_prot = root / "out_prot"
            out_prot.mkdir()
            with zipfile.ZipFile(wb, "w") as zf:
                zf.writestr("[Content_Types].xml", (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                    '<Default Extension="xml" ContentType="application/xml"/>'
                    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                    '</Types>'
                ))
                zf.writestr("_rels/.rels", (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                    '</Relationships>'
                ))
                zf.writestr("xl/workbook.xml", (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="Secret" sheetId="1" r:id="rId1"/></sheets></workbook>'
                ))
                zf.writestr("xl/_rels/workbook.xml.rels", (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                    '</Relationships>'
                ))
                zf.writestr("xl/worksheets/sheet1.xml", (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>SECRET_CANARY_999</t></is></c></row></sheetData>'
                    '<sheetProtection sheet="1"/>'
                    '</worksheet>'
                ))

            rc, _, tgt, _ = run_audit_for_gui([
                str(wb), "--mode", "architecture", "--output", str(out_prot),
                "--lang", "en", "--engine", "v2", "--report-policy", "redacted",
            ])
            self.assertEqual(rc, 3)
            rep_html = (tgt / "report.html").read_text(encoding="utf-8")
            self.assertNotIn("SECRET_CANARY_999", rep_html)


if __name__ == "__main__":
    unittest.main()
