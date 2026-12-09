"""R03 tests for Bronze/Silver/Gold DuckDB Consolidation, Decimal Reconciliation, Compatibility Blocks, and Formula Neutralization."""
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from examples.generate_r03_batch_fixtures import create_r03_partner_batch_suite
from src.contracts import AuthorizationScope
from src.security import AuditError
from src.v2.batch import LocalBatchOrchestrator, PartnerBatchItemSpec, PartnerBatchJobConfig
from src.v2.batch_reporter import neutralize_spreadsheet_cell, write_batch_reports
from src.v2.column_matcher import match_columns_to_contract
from src.v2.partner_contracts import (
    CanonicalColumnSpec,
    PartnerContract,
    approve_partner_contract,
    save_partner_contract,
)


class R03ConsolidationAndReportingTests(unittest.TestCase):
    def test_authorized_bronze_silver_gold_consolidation_preserves_duplicates_and_exact_decimals(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            contract = approve_partner_contract(
                PartnerContract(
                    contract_id="ctr_alpha_cons",
                    partner_id="Partner_Alpha",
                    business_grain="one_row_per_policy_txn",
                    currency="EUR",
                    unit_scale="units",
                    columns=(
                        CanonicalColumnSpec("policy_id", aliases=("Policy No", "Poliçe No"), required=True, expected_type="identifier"),
                        CanonicalColumnSpec("written_premium", aliases=("Written Premium", "Yazılan Prim EUR"), required=True, expected_type="currency", currency="EUR"),
                        CanonicalColumnSpec("effective_date", aliases=("Effective Date", "Yürürlük Tarihi"), required=True, expected_type="date"),
                        CanonicalColumnSpec("status_code", aliases=("Status Code", "Durum Kodu"), required=True, expected_type="text"),
                        CanonicalColumnSpec("branch_code", aliases=("Branch Code", "Şube Kodu"), required=False, expected_type="text"),
                        CanonicalColumnSpec("region_name", aliases=("Region Name", "Bölge Adı"), required=False, expected_type="text"),
                    ),
                )
            )
            c_p = root / "c_cons.json"
            save_partner_contract(c_p, contract)

            # Explicit pre-approved clean mappings for Alpha 2025-01 (rows=14) and Alpha 2025-02 (rows=12)
            # Notice Alpha 2025-01 has duplicate POL "0001" twice AND Alpha 2025-03_identical is an identical duplicate file -> 14 + 12 + 14 = 40 total Gold rows (NO auto-dedup!)
            a1, a2, a3_dup = suite["items"][0], suite["items"][1], suite["items"][3]

            def _make_approved_map(item_spec: PartnerBatchItemSpec, val_map=None) -> Path:
                # Run quick architecture inspect or build exact verified mapping JSON
                from main import run_audit_for_gui
                import hashlib
                tmp_o = root / f"pre_{item_spec.item_id}"
                tmp_o.mkdir(exist_ok=True)
                _, r_obj, _, _ = run_audit_for_gui([
                    str(item_spec.source_path), "--mode", "architecture", "--output", str(tmp_o),
                    "--lang", "en", "--engine", "v2", "--report-policy", "internal", "--allow-internal-names",
                ])
                reg = next(r for r in r_obj.regions if r.resolved and r.rows > 0)
                rm = match_columns_to_contract(reg, contract, result=r_obj, report_policy="internal")
                for col in rm["columns"]:
                    if col["mapping_state"] == "inferred_suggestion":
                        col["mapping_state"] = "verified_exact"
                mp = root / f"map_{item_spec.item_id}.json"
                mp.write_text(json.dumps({
                    "source_sha256": hashlib.sha256(item_spec.source_path.read_bytes()).hexdigest(),
                    "approved": True,
                    "region_mappings": {reg.alias: rm},
                    "value_mappings": val_map or {},
                }), encoding="utf-8")
                return mp

            items_ok = (
                PartnerBatchItemSpec(a1.item_id, a1.source_path, "Partner_Alpha", "2025-01", contract_path=c_p, approved_mapping_path=_make_approved_map(a1, {"status_code": {"CXL": "CANCELLED"}}), authorization=AuthorizationScope(allow_internal_names=True, allow_data_export=True)),
                PartnerBatchItemSpec(a2.item_id, a2.source_path, "Partner_Alpha", "2025-02", contract_path=c_p, approved_mapping_path=_make_approved_map(a2), authorization=AuthorizationScope(allow_internal_names=True, allow_data_export=True)),
                PartnerBatchItemSpec(a3_dup.item_id, a3_dup.source_path, "Partner_Alpha", "2025-03", contract_path=c_p, approved_mapping_path=_make_approved_map(a3_dup), authorization=AuthorizationScope(allow_internal_names=True, allow_data_export=True)),
            )

            out_root = root / "cons_out"
            cfg = PartnerBatchJobConfig(
                job_id="job_gold_ok",
                output_root=out_root,
                items=items_ok,
                mode="export",
                report_policy="internal",
                allow_consolidation=True,
                allow_data_export=True,
                export_duckdb=True,
                export_parquet=True,
                model_sqlite=True,
                default_contract_path=c_p,
                consolidation_decisions={
                    "alpha_2025_01": {
                        "disposition": "included",
                        "reason": "Canonical baseline 2025-01 partner submission",
                        "approved_by": "r03_owner",
                    },
                    "alpha_2025_03_dup": {
                        "disposition": "included",
                        "reason": "Confirmed distinct 2025-03 reporting filing matching 2025-01 content",
                        "approved_by": "r03_owner",
                    },
                },
            )
            summary = LocalBatchOrchestrator().run_partner_batch(cfg)
            write_batch_reports(out_root, summary, write_xlsx=True)

            cons = summary["consolidation"]
            self.assertEqual(cons["status"], "completed")
            self.assertFalse(cons["auto_deduplication_applied"])
            gold = cons["gold_tables"][0]
            self.assertEqual(gold["rows"], 40)  # 14 + 12 + 14 -> zero auto-dedup!
            expected_total = suite["oracle"]["alpha_01_sum"] + suite["oracle"]["alpha_02_sum"] + suite["oracle"]["alpha_01_sum"]
            self.assertEqual(Decimal(gold["measure_totals"]["written_premium"]), expected_total)

            dpath = out_root / cons["duckdb_file"]
            con = duckdb.connect(str(dpath), read_only=True)
            cnt = con.execute(f'SELECT COUNT(*) FROM "{gold["table_name"]}"').fetchone()[0]
            con.close()
            self.assertEqual(cnt, 40)
            self.assertTrue((out_root / "consolidated" / "data_model.sqlite").is_file())
            self.assertTrue(cons["parquet_files"])

    def test_consolidation_blocks_unauthorized_export_and_incompatible_currencies_or_grains(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            # Consolidation without allow_data_export fails closed
            with self.assertRaises(AuditError) as ctx_noauth:
                LocalBatchOrchestrator().run_partner_batch(
                    PartnerBatchJobConfig(
                        job_id="bad_auth",
                        output_root=root / "o_noauth",
                        items=suite["items"][:1],
                        mode="export",
                        allow_consolidation=True,
                        allow_data_export=False,
                    )
                )
            self.assertEqual(ctx_noauth.exception.code, "export_permission")

            # Incompatible currency or grain under the same contract_id must fail closed
            contract_eur = approve_partner_contract(
                PartnerContract(
                    contract_id="ctr_compat",
                    partner_id="Partner_Alpha",
                    business_grain="one_row_per_policy_txn",
                    currency="EUR",
                    unit_scale="units",
                    columns=(
                        CanonicalColumnSpec("policy_id", aliases=("Policy No", "Poliçe No"), required=True, expected_type="identifier"),
                        CanonicalColumnSpec("written_premium", aliases=("Written Premium", "Yazılan Prim EUR"), required=True, expected_type="currency", currency="EUR"),
                        CanonicalColumnSpec("effective_date", aliases=("Effective Date", "Yürürlük Tarihi"), required=True, expected_type="date"),
                        CanonicalColumnSpec("status_code", aliases=("Status Code", "Durum Kodu"), required=True, expected_type="text"),
                        CanonicalColumnSpec("branch_code", aliases=("Branch Code", "Şube Kodu"), required=False, expected_type="text"),
                        CanonicalColumnSpec("region_name", aliases=("Region Name", "Bölge Adı"), required=False, expected_type="text"),
                    ),
                )
            )
            contract_usd = approve_partner_contract(
                PartnerContract(
                    contract_id="ctr_compat",
                    partner_id="Partner_Alpha",
                    business_grain="one_row_per_policy_txn",
                    currency="USD",
                    unit_scale="units",
                    columns=contract_eur.columns,
                )
            )
            c_eur = root / "c_eur.json"
            c_usd = root / "c_usd.json"
            save_partner_contract(c_eur, contract_eur)
            save_partner_contract(c_usd, contract_usd)

            from main import run_audit_for_gui
            import hashlib
            a1, a2 = suite["items"][0], suite["items"][1]

            def _map_for(item_spec: PartnerBatchItemSpec, ctr_obj: PartnerContract) -> Path:
                tmp_o = root / f"cmp_{item_spec.item_id}"
                tmp_o.mkdir(exist_ok=True)
                _, r_obj, _, _ = run_audit_for_gui([
                    str(item_spec.source_path), "--mode", "architecture", "--output", str(tmp_o),
                    "--lang", "en", "--engine", "v2", "--report-policy", "internal", "--allow-internal-names",
                ])
                reg = next(r for r in r_obj.regions if r.resolved and r.rows > 0)
                rm = match_columns_to_contract(reg, ctr_obj, result=r_obj, report_policy="internal")
                for col in rm["columns"]:
                    if col["mapping_state"] == "inferred_suggestion":
                        col["mapping_state"] = "verified_exact"
                mp = root / f"map_cmp_{item_spec.item_id}.json"
                mp.write_text(json.dumps({
                    "source_sha256": hashlib.sha256(item_spec.source_path.read_bytes()).hexdigest(),
                    "approved": True,
                    "region_mappings": {reg.alias: rm},
                    "value_mappings": {},
                }), encoding="utf-8")
                return mp

            incompat_items = (
                PartnerBatchItemSpec(a1.item_id, a1.source_path, "Partner_Alpha", "2025-01", contract_path=c_eur, approved_mapping_path=_map_for(a1, contract_eur), authorization=AuthorizationScope(allow_internal_names=True, allow_data_export=True)),
                PartnerBatchItemSpec(a2.item_id, a2.source_path, "Partner_Alpha", "2025-02", contract_path=c_usd, approved_mapping_path=_map_for(a2, contract_usd), authorization=AuthorizationScope(allow_internal_names=True, allow_data_export=True)),
            )
            with self.assertRaises(AuditError) as ctx_inc:
                LocalBatchOrchestrator().run_partner_batch(
                    PartnerBatchJobConfig(
                        job_id="bad_currency",
                        output_root=root / "o_badcur",
                        items=incompat_items,
                        mode="export",
                        report_policy="internal",
                        allow_consolidation=True,
                        allow_data_export=True,
                        default_contract_path=c_eur,
                    )
                )
            self.assertEqual(ctx_inc.exception.code, "incompatible_consolidation")

    def test_formula_injection_neutralization_in_batch_xlsx_reporter(self) -> None:
        self.assertEqual(neutralize_spreadsheet_cell("=CMD|'/C calc'!A0"), "'=CMD|'/C calc'!A0")
        self.assertEqual(neutralize_spreadsheet_cell("+1+1"), "'+1+1")
        self.assertEqual(neutralize_spreadsheet_cell("-1+1"), "'-1+1")
        self.assertEqual(neutralize_spreadsheet_cell("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(neutralize_spreadsheet_cell("NormalText"), "NormalText")


if __name__ == "__main__":
    unittest.main()
