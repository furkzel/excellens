"""Priority Zero tests verifying resolution of all R02 artifact integrity findings (4.1-4.8) and DuckDB zero-spill."""
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from examples.generate_r02_fixtures import write_fixture_a_insurance
from main import run_audit_for_gui
from src.security import AuditError
from src.v2.duckdb_engine import DuckDBEngine
from src.v2.gui_advisor import save_approved_plan_any
from src.v2.model_builder import verify_unpivot_equivalence


class R03PriorityZeroIntegrityTests(unittest.TestCase):
    def test_duckdb_zero_spill_enforced_without_temp_authorization(self) -> None:
        with DuckDBEngine(":memory:", threads=2, memory_limit_mb=128, temp_directory=None) as eng:
            temp_dir, max_tmp, ext_acc = eng.conn.execute(
                "SELECT current_setting('temp_directory'), "
                "current_setting('max_temp_directory_size'), "
                "current_setting('enable_external_access')"
            ).fetchone()
            self.assertEqual(temp_dir, "")
            self.assertEqual(str(max_tmp).lower(), "0 bytes")
            self.assertFalse(bool(ext_acc))

    def test_fixture_a_resolves_all_r02_artifact_defects_end_to_end(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_a.xlsx"
            out_a = root / "arch"
            out_e = root / "exp"
            out_a.mkdir()
            out_e.mkdir()
            write_fixture_a_insurance(wb)
            src_sha = hashlib.sha256(wb.read_bytes()).hexdigest()

            # 4.8: Fixture A exits 3 (partial scope due to non-tabular Home sheet), not failure
            rc_a, res_a, tgt_a, err_a = run_audit_for_gui([
                str(wb), "--mode", "architecture", "--output", str(out_a),
                "--lang", "en", "--engine", "v2", "--report-policy", "internal",
                "--allow-internal-names", "--emit-plan",
            ])
            self.assertEqual(rc_a, 3, msg=str(err_a))
            self.assertIn("architecture_scope_partial", res_a.partial)

            advisor = json.loads((tgt_a / "schema_advisor.json").read_text(encoding="utf-8"))
            draft = json.loads((tgt_a / "transformation_plan_v2.json").read_text(encoding="utf-8"))

            # 4.2: Alternative candidate keys separated from single selected primary key
            tables_by_name = {t["table_name"]: t for t in advisor["tables"]}
            prod = tables_by_name["products_table"]
            self.assertEqual(prod["primary_key"], ["product_id"])
            self.assertEqual(prod["alternative_candidate_keys"], [["product_name"]])
            self.assertFalse(prod["longitudinal_uniqueness_verified"])
            prod_cols = {c["sql_name"]: c for c in prod["columns"]}
            self.assertTrue(prod_cols["product_id"]["is_pk"])
            self.assertFalse(prod_cols["product_name"]["is_pk"])
            self.assertTrue(prod_cols["product_name"]["is_candidate_key"])

            params = tables_by_name["parameters_s002_t001"]
            param_cols = {c["sql_name"]: c for c in params["columns"]}
            self.assertEqual(params["primary_key"], ["parameter"])
            self.assertTrue(param_cols["parameter"]["is_pk"])
            self.assertFalse(param_cols["value"]["is_pk"])

            # 4.1: Verified FKs produce validate_fk draft steps + separation of observation vs enforcement
            fk_steps = [s for s in draft["steps"] if s["op"] == "validate_fk"]
            self.assertEqual(len(fk_steps), 4)
            for fk in advisor["foreign_keys"]:
                self.assertEqual(fk["observation_state"], "full_population_verified")
                self.assertEqual(fk["business_approval_state"], "pending_business_approval")
                self.assertEqual(fk["enforcement_state"], "validation_only_analytical")

            # 4.3: Reciprocal product_id <-> partner_id FDs grouped -> single decompose step per conflict group
            dec_steps = [s for s in draft["steps"] if s["op"] == "decompose"]
            self.assertEqual(len(dec_steps), 1)
            self.assertTrue(advisor["fd_equivalence_groups"])
            self.assertTrue(advisor["fd_equivalence_groups"][0]["overlapping_or_reciprocal"])
            self.assertFalse(advisor["fd_equivalence_groups"][0]["permanent_business_constraint"])

            # 4.7: Model coverage reconciles proposed vs formula-excluded vs unresolved + formula view disclaimer
            mc = advisor["model_coverage"]
            self.assertEqual(mc["proposed_tables"], 8)
            self.assertEqual(mc["non_formula_materializable_tables"], 7)
            self.assertEqual(len(mc["formula_excluded_by_default_tables"]), 1)
            self.assertEqual(mc["proposed_views"], 1)
            self.assertFalse(advisor["views"][0]["is_equivalent_formula_translation"])
            self.assertEqual(advisor["views"][0]["cache_freshness"], "unknown")

            # Approve ALL non-lossy steps (now including validate_fk and single grouped decompose!) and export DuckDB
            approved_path = root / "approved_plan_v2.json"
            approved_ids = [s["step_id"] for s in draft["steps"] if not s.get("lossy")]
            save_approved_plan_any(tgt_a / "transformation_plan_v2.json", approved_path, approved_ids)
            expected_plan_sha = hashlib.sha256(approved_path.read_bytes()).hexdigest()

            exp_regions = [r.alias for r in res_a.regions if r.resolved and r.rows > 0 and not r.formula_count]
            argv = [
                str(wb), "--mode", "export", "--output", str(out_e),
                "--lang", "en", "--engine", "v2", "--allow-data-export",
                "--report-policy", "internal", "--allow-internal-names",
                "--export-duckdb", "--model-sqlite", "--plan", str(approved_path),
            ]
            for ra in exp_regions:
                argv += ["--region", ra]
            rc_e, _, tgt_e, err_e = run_audit_for_gui(argv)
            self.assertIn(rc_e, (0, 3), msg=str(err_e))

            # 4.4: Standalone executable schema.sql + catalog reconciliation
            schema_sql = (tgt_e / "model" / "schema.sql").read_text(encoding="utf-8")
            exec_log = (tgt_e / "model" / "execution_log.sql").read_text(encoding="utf-8")
            self.assertNotIn("-- Materialized", schema_sql)
            self.assertIn("CREATE TABLE", schema_sql)
            self.assertIn("-- Materialized", exec_log)
            # Execute schema.sql cleanly into an empty DuckDB catalog
            fresh = duckdb.connect(":memory:")
            for stmt in [s.strip() for s in schema_sql.split(";") if s.strip()]:
                fresh.execute(stmt)
            recreated = {r[0] for r in fresh.execute("SELECT table_name FROM duckdb_tables() WHERE internal=false").fetchall()}
            fresh.close()

            orig = duckdb.connect(str(tgt_e / "model" / "data_model.duckdb"), read_only=True)
            actual = {r[0] for r in orig.execute("SELECT table_name FROM duckdb_tables() WHERE internal=false").fetchall()}
            orig.close()
            self.assertEqual(recreated, actual)

            # 4.1, 4.4, 4.5, 4.6: Provenance, FK validations, strong unpivot & approved snapshot in model_validation.json
            mval = json.loads((tgt_e / "model" / "model_validation.json").read_text(encoding="utf-8"))
            self.assertEqual(mval["source_sha256"], src_sha)
            self.assertEqual(mval["approved_plan_sha256"], expected_plan_sha)
            self.assertTrue(mval["plan_approval_verified"])
            self.assertFalse(mval["business_signoff_inferred_from_execution"])
            self.assertEqual(len(mval["fk_validations"]), 4)
            self.assertTrue((tgt_e / "model" / "approved_plan_snapshot.json").is_file())
            self.assertTrue(mval["physical_catalog_reconciliation"]["schema_sql_validated_in_fresh_duckdb"])
            self.assertTrue(mval["physical_catalog_reconciliation"]["physically_created_objects"]["sqlite_matches_step_tables"])

            unp_check = next(c for c in mval["checks"] if c["op"] == "unpivot")
            self.assertTrue(unp_check["coordinate_equivalence_verified"])
            self.assertTrue(unp_check["multiplicity_verified"])
            self.assertEqual(unp_check["bag_semantics_diff"], {"missing": 0, "extra": 0})
            self.assertEqual(len(unp_check["period_checks"]), 6)

    def test_strong_unpivot_catches_swapped_period_columns_with_same_row_count_and_sum(self) -> None:
        with DuckDBEngine(":memory:", threads=1, memory_limit_mb=128) as duck:
            duck.conn.execute(
                'CREATE TABLE "src_w" ("_source_region" VARCHAR, "_source_row" BIGINT, "_row_present" TINYINT, "id" VARCHAR, "jan" VARCHAR, "feb" VARCHAR)'
            )
            duck.conn.execute("INSERT INTO src_w VALUES ('S001/T001', 2, 1, 'A', '10.00', '20.00')")
            duck.conn.execute(
                'CREATE TABLE "bad_unp" ("_source_region" VARCHAR, "_source_row" BIGINT, "_row_present" TINYINT, "id" VARCHAR, "period_label" VARCHAR, "metric_value" VARCHAR)'
            )
            # Adversarial swap: Jan gets 20.00, Feb gets 10.00 -> same 2 rows, same Decimal sum 30.00!
            duck.conn.execute("INSERT INTO bad_unp VALUES ('S001/T001', 2, 1, 'A', 'Jan', '20.00'), ('S001/T001', 2, 1, 'A', 'Feb', '10.00')")
            with self.assertRaises(AuditError) as ctx:
                verify_unpivot_equivalence(
                    duck, "src_w", "bad_unp", ["id"], ["jan", "feb"], ["Jan", "Feb"],
                    "period_label", "metric_value", Decimal("30.00"),
                )
            self.assertEqual(ctx.exception.code, "export_row_mismatch")


if __name__ == "__main__":
    unittest.main()
