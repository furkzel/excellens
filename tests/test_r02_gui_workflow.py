"""R02 end-to-end GUI workflow and headless controller verification tests."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest

from examples.generate_r02_fixtures import write_fixture_a_insurance, write_fixture_c_adversarial
from main import run_audit_for_gui
from src.gui import ExcelLensApp
from src.security import AuditError


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
from src.v2.gui_advisor import (
    bounded_region_preview,
    extract_advisor_view_data,
    save_approved_plan_any,
    save_region_overrides,
)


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


class R02GuiWorkflowTests(unittest.TestCase):
    def test_headless_select_analyze_override_preview_approve_duckdb_workflow(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_a.xlsx"
            arch_out = root / "arch_out"
            exp_out = root / "exp_out"
            write_fixture_a_insurance(wb)
            sha = _sha256(wb)

            # 1. Analyze + emit schema v2 transformation plan draft
            rc1, res, tgt1, err1 = _run_arch(wb, arch_out, internal=True, emit_plan=True)
            self.assertIn(rc1, (0, 3), msg=str(err1))
            draft_path = tgt1 / "transformation_plan_v2.json"
            self.assertTrue(draft_path.is_file())

            # 2. Extract Advisor UI view tuples
            view = extract_advisor_view_data(res)
            self.assertTrue(view["sheets_regions"])
            self.assertTrue(view["relationships"])
            self.assertTrue(view["model_steps"])

            # 3. Preview requires explicit opt-in consent
            pol_reg = next(r for r in res.regions if res.aliases.get(r.sheet) == "Policy_Production" and r.rows == 40)
            with self.assertRaises(AuditError) as ctx_noperm:
                bounded_region_preview(wb, pol_reg, allow_preview=False)
            self.assertEqual(ctx_noperm.exception.code, "preview_permission")

            prev = bounded_region_preview(wb, pol_reg, allow_preview=True, max_rows=5)
            self.assertEqual(prev["status"], "verified")
            self.assertEqual(len(prev["rows"]), 5)

            # 4. Save manual region override & re-analyze
            ov_path = root / "gui_ov.json"
            save_region_overrides(
                ov_path,
                sha,
                [{"sheet": "Claims", "range": "H35:J40", "header_rows": 1, "intended_grain": "reference_table", "name": "GuiAdj"}],
            )
            rc2, res2, _, err2 = _run_arch(wb, root / "arch2", internal=True, emit_plan=True, region_overrides=ov_path)
            self.assertIn(rc2, (0, 3), msg=str(err2))
            self.assertTrue(any("manual_override" in r.flags for r in res2.regions))

            # 5. Approve non-lossy Plan v2 steps via GUI controller -> export DuckDB physical model
            approved_path = root / "approved_plan_v2.json"
            draft = json.loads(draft_path.read_text(encoding="utf-8"))
            non_lossy_ids = [s["step_id"] for s in draft["steps"] if not s.get("lossy")]
            self.assertTrue(non_lossy_ids)
            save_approved_plan_any(draft_path, approved_path, non_lossy_ids)

            exp_out.mkdir(parents=True, exist_ok=True)
            # Select resolved non-formula data regions from Fixture A when exporting:
            exp_regions = [r.alias for r in res.regions if r.resolved and r.rows > 0 and not r.formula_count]
            exp_argv = [
                str(wb), "--mode", "export", "--output", str(exp_out), "--lang", "en", "--engine", "v2",
                "--allow-data-export", "--report-policy", "internal", "--allow-internal-names",
                "--export-duckdb", "--plan", str(approved_path),
            ]
            for ra in exp_regions:
                exp_argv += ["--region", ra]
            rc3, _, tgt3, err3 = run_audit_for_gui(exp_argv)
            self.assertIn(rc3, (0, 3), msg=str(err3))
            self.assertTrue((tgt3 / "model" / "data_model.duckdb").is_file())
            self.assertTrue((tgt3 / "model" / "schema.sql").is_file())
            self.assertTrue((tgt3 / "documentation" / "erd.mmd").is_file())

    def test_preview_fails_closed_on_restricted_fixture_c_region(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_c.xlsx"
            write_fixture_c_adversarial(wb)
            rc, res, _, err = _run_arch(wb, root / "out_c", internal=False)
            self.assertIn(rc, (0, 3), msg=str(err))
            tainted = next(r for r in res.regions if not r.resolved)
            with self.assertRaises(AuditError) as ctx:
                bounded_region_preview(wb, tainted, allow_preview=True)
            self.assertEqual(ctx.exception.code, "restricted_override")

    def test_tk_app_advisor_tab_mounts_and_refreshes(self) -> None:
        try:
            tk_root = tk.Tk()
            tk_root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
            return
        app = ExcelLensApp(tk_root, initial_lang="en")
        try:
            with TemporaryDirectory() as td:
                root = Path(td)
                wb = root / "fixture_a.xlsx"
                write_fixture_a_insurance(wb)
                rc, res, _, err = _run_arch(wb, root / "out", internal=True)
                self.assertIn(rc, (0, 3), msg=str(err))
                app.last_result = res
                app._populate_advisor_views(res)
                tk_root.update_idletasks()
                self.assertGreater(len(app.tree_regions.get_children()), 0)
                self.assertGreater(len(app.tree_rels.get_children()), 0)
                self.assertGreater(len(app.tree_model.get_children()), 0)
        finally:
            tk_root.destroy()


if __name__ == "__main__":
    unittest.main()
