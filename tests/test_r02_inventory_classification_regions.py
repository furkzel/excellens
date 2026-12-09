"""R02 tests for workbook object inventory, 15-role classifier, advanced region discovery, and manual overrides."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.generate_r02_fixtures import write_fixture_a_insurance, write_fixture_c_adversarial
from main import run_audit_for_gui


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
from src.v2.classifier import SUPPORTED_ROLES
from src.v2.gui_advisor import save_region_overrides
from src.v2.regions import detect_wide_monthly_matrix, read_region_overrides


def _run_arch(wb: Path, out: Path, *, internal: bool = False, emit_plan: bool = False, region_overrides: Path | None = None):
    out.mkdir(parents=True, exist_ok=True)
    argv = [str(wb), "--mode", "architecture", "--output", str(out), "--lang", "en", "--engine", "v2"]
    if internal:
        argv += ["--report-policy", "internal", "--allow-internal-names"]
    if emit_plan:
        argv.append("--emit-plan")
    if region_overrides is not None:
        argv += ["--region-overrides", str(region_overrides)]
    return run_audit_for_gui(argv)


class R02InventoryClassificationRegionsTests(unittest.TestCase):
    def test_fixture_a_inventory_shared_pivot_cache_never_opens_records(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_a.xlsx"
            out = root / "out"
            write_fixture_a_insurance(wb)
            rc, res, target, err = _run_arch(wb, out, internal=True, emit_plan=True)
            self.assertIn(rc, (0, 3), msg=str(err))
            self.assertIsNotNone(res.inventory)
            inv = res.inventory.to_dict("internal")
            cats = {o["category"] for o in inv["objects"]}
            for required in ("worksheet", "excel_table", "named_range", "hyperlink", "drawing", "chart", "pivot_table", "pivot_cache_records"):
                self.assertIn(required, cats)
            # Two pivot tables share cacheId 1 pointing to Policy_Production
            self.assertEqual(len(inv["pivots"]), 2)
            self.assertIn("cache:1", inv["shared_caches"])
            self.assertEqual(len(inv["shared_caches"]["cache:1"]), 2)
            # pivotCacheRecords canary must NEVER be read or leaked
            report_blob = (target / "report.html").read_text(encoding="utf-8") + json.dumps(inv)
            self.assertNotIn("ELCANARY_PIVOT_RECORD_SECRET", report_blob)

    def test_fixture_a_multi_label_classifier_all_constraints(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_a.xlsx"
            out = root / "out"
            write_fixture_a_insurance(wb)
            rc, res, _, err = _run_arch(wb, out, internal=True)
            self.assertIn(rc, (0, 3), msg=str(err))
            self.assertTrue(len(SUPPORTED_ROLES) == 15)
            by_name = {res.aliases.get(s_a, s_a): cls_o for s_a, cls_o in res.sheet_classifications.items()}
            self.assertEqual(by_name["Home"].primary_role, "navigation")
            self.assertIn(by_name["Parameters"].primary_role, ("parameter_table", "configuration"))
            self.assertEqual(by_name["Calculations"].primary_role, "calculation")
            self.assertEqual(by_name["Pivot_Report"].primary_role, "pivot_report")
            self.assertEqual(by_name["Dashboard"].primary_role, "dashboard")
            self.assertEqual(by_name["Draft_Scratch"].primary_role, "draft_candidate")
            for cls_o in [*res.sheet_classifications.values(), *res.region_classifications.values()]:
                self.assertFalse(cls_o.safe_to_delete)
                self.assertTrue(cls_o.requires_human_confirmation)
                for ra in cls_o.roles:
                    self.assertIn(ra.role, SUPPORTED_ROLES)
                    self.assertFalse(ra.is_calibrated_probability)
            # Wide monthly matrix flagged on Monthly_Matrix region
            wide_regions = [r for r in res.regions if "wide_monthly_matrix" in r.flags]
            self.assertTrue(wide_regions)
            is_w_t, _, _ = detect_wide_monthly_matrix(("LOB_Code", "Jan", "Feb", "Mar", "Apr"))
            self.assertTrue(is_w_t)
            is_w_f, _, _ = detect_wide_monthly_matrix(("LOB_Code", "Product_Name", "Country"))
            self.assertFalse(is_w_f)

    def test_fixture_a_advanced_regions_and_manual_overrides(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_a.xlsx"
            write_fixture_a_insurance(wb)
            sha = _sha256(wb)

            # Baseline check before manual override
            rc0, res0, _, err0 = _run_arch(wb, root / "out0", internal=True)
            self.assertIn(rc0, (0, 3), msg=str(err0))
            calcs = [r for r in res0.regions if res0.aliases.get(r.sheet) == "Calculations" and r.rows > 0]
            self.assertTrue(calcs)
            self.assertEqual(calcs[0].first - calcs[0].header, 2)
            self.assertIn("Metric_Name", calcs[0].labels[0])
            claims = [r for r in res0.regions if res0.aliases.get(r.sheet) == "Claims" and r.rows > 0]
            self.assertTrue(claims)
            # Claims subtotal footer on row 26 excluded from region rows (rows 6..25 = 20 rows)
            self.assertEqual(claims[0].rows, 20)
            self.assertEqual(claims[0].last, 25)

            # Apply manual region override for Claims H35:J40 adjustment block
            ov_path = root / "overrides.json"
            save_region_overrides(
                ov_path,
                sha,
                [
                    {
                        "sheet": "Claims",
                        "range": "H35:J40",
                        "header_rows": 1,
                        "column_names": ["Adj_ID", "Adj_Amount", "Adj_Status"],
                        "intended_grain": "reference_table",
                        "expected_types": ["identifier", "number", "text"],
                        "name": "Claims_Adjustments",
                    }
                ],
            )
            parsed_sha, parsed_ovs = read_region_overrides(ov_path)
            self.assertEqual(parsed_sha, sha)
            self.assertEqual(len(parsed_ovs), 1)
            rc1, res1, _, err1 = _run_arch(wb, root / "out1", internal=True, region_overrides=ov_path)
            self.assertIn(rc1, (0, 3), msg=str(err1))
            man_regs = [r for r in res1.regions if "manual_override" in r.flags]
            self.assertEqual(len(man_regs), 1)
            self.assertEqual(man_regs[0].rows, 5)
            self.assertEqual(list(man_regs[0].labels), ["Adj_ID", "Adj_Amount", "Adj_Status"])

            # Stale SHA-256 rejected
            stale_ov = root / "stale_ov.json"
            save_region_overrides(
                stale_ov,
                "0" * 64,
                [{"sheet": "Claims", "range": "H35:J40", "header_rows": 1}],
            )
            rc_bad, _, _, err_bad = _run_arch(wb, root / "out_bad", region_overrides=stale_ov)
            self.assertNotEqual(rc_bad, 0)
            self.assertIsNotNone(err_bad)
            self.assertEqual(err_bad.code, "stale_plan")

            # Invalid geometry rejected cleanly
            bad_geom = root / "bad_geom.json"
            bad_geom.write_text(
                json.dumps({"schema": 1, "source_sha256": sha, "overrides": [{"sheet": "Claims", "range": "Z1:A1"}]}),
                encoding="utf-8",
            )
            from src.security import AuditError
            with self.assertRaises(AuditError) as ctx2:
                read_region_overrides(bad_geom)
            self.assertEqual(ctx2.exception.code, "invalid_override")

    def test_fixture_c_hidden_scope_canaries_and_malformed_drawing(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_c.xlsx"
            out = root / "out"
            write_fixture_c_adversarial(wb)
            sha = _sha256(wb)

            # Architecture under default redacted mode succeeds and never leaks hidden/protected/external/SST canaries
            rc, res, target, err = _run_arch(wb, out, internal=False, emit_plan=True)
            self.assertIn(rc, (0, 3), msg=str(err))
            rep_txt = (target / "report.html").read_text(encoding="utf-8") + json.dumps(res.inventory.to_dict("redacted"))
            for canary in (
                "ELCANARY_HIDDEN",
                "ELCANARY_VHIDDEN",
                "ELCANARY_PROTECTED",
                "ELCANARY_RESTRICTED_SST_INDEX1",
                "ELCANARY_HIDDEN_ROW",
                "ELCANARY_EXT",
                "SecretHiddenName",
            ):
                self.assertNotIn(canary, rep_txt)

            # Malformed drawing is surfaced as unresolved without crashing analysis
            inv_dict = res.inventory.to_dict("redacted")
            bad_objs = [o for o in inv_dict["objects"] if o["status"] == "unresolved"]
            self.assertTrue(bad_objs)

            # Override targeting hidden sheet or hidden column B must fail closed!
            ov_hidden = root / "ov_hidden.json"
            save_region_overrides(ov_hidden, sha, [{"sheet": "S002", "range": "A1:B2"}])
            rc_h, _, _, err_h = _run_arch(wb, root / "out_h", region_overrides=ov_hidden)
            self.assertNotEqual(rc_h, 0)
            self.assertIsNotNone(err_h)
            self.assertEqual(err_h.code, "restricted_override")

            ov_col = root / "ov_col.json"
            save_region_overrides(ov_col, sha, [{"sheet": "S001", "range": "A1:D14"}])
            rc_c, _, _, err_c = _run_arch(wb, root / "out_c", region_overrides=ov_col)
            self.assertNotEqual(rc_c, 0)
            self.assertIsNotNone(err_c)
            self.assertEqual(err_c.code, "restricted_override")


if __name__ == "__main__":
    unittest.main()
