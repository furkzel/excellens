"""Tests for src/guidance.py, HTML recommendation rendering, and src/gui.py."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from unittest import TestCase
from unittest.mock import patch

from examples.generate_samples import (
    INJECTION,
    PERSON,
    SECRET_ID,
    SQL_SECRET,
    VBA_SECRET,
    write_architecture_sample,
    write_sample,
)
from src.analyzer import analyze
from src.guidance import build_recommendations, remediate_error
from src.gui import (
    ExcelLensApp,
    GuiState,
    build_gui_argv,
    missing_requirements,
    save_approved_plan,
    validate_output_dir,
    validate_source_file,
)
from src.models import Limits, Policy
from src.reporter import write_html
from src.security import AuditError


class GuidanceAndRecommendationTests(TestCase):
    def test_remediate_error_actions_in_tr_and_en(self):
        for lang in ("tr", "en"):
            r_sst = remediate_error(
                "incomplete_export",
                ("shared_strings_restricted", "S001/T002:hidden_intersection", "cell_budget"),
                lang,
            )
            action_ids = [a["id"] for a in r_sst["actions"]]
            self.assertEqual(
                action_ids,
                ["enable_visible_shared_strings", "open_region_picker", "switch_large_profile"],
            )
            self.assertEqual(remediate_error("formula_export_permission", (), lang)["actions"][0]["id"],
                             "enable_formula_data")
            self.assertEqual(remediate_error("export_permission", (), lang)["actions"][0]["id"],
                             "enable_data_export")
            self.assertEqual(remediate_error("local_required", (), lang)["actions"][0]["id"],
                             "pick_output_dir")
            self.assertEqual(remediate_error("output_required", (), lang)["actions"][0]["id"],
                             "create_output_dir")
            self.assertEqual(remediate_error("plan_approval", (), lang)["actions"][0]["id"],
                             "open_plan_reviewer")

    def test_build_recommendations_and_html_exec_summary_no_canary_leak(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            arch = root / "ELCANARY_ARCH.xlsx"
            write_architecture_sample(arch)
            with arch.open("rb") as stream:
                res = analyze(stream, Policy("architecture"), Limits())

            for lang in ("tr", "en"):
                recs = build_recommendations(res, lang)
                action_ids = {r["action_id"] for r in recs if r["action_id"]}
                self.assertIn("prepare_clean_export", action_ids)
                self.assertIn("open_plan_reviewer", action_ids)
                html_path = root / f"report_{lang}.html"
                write_html(html_path, res, lang)
                html = html_path.read_text(encoding="utf-8")
                self.assertIn('class="rec-list"', html)
                self.assertNotIn("ELCANARY_ARCH", html)

            restricted = root / "ELCANARY_SECRET.xlsm"
            write_sample(restricted, restricted=True, extras=True)
            with restricted.open("rb") as stream:
                res_r = analyze(stream, Policy("profile"), Limits())
            recs_r = build_recommendations(res_r, "tr")
            self.assertTrue(any(r["action_id"] == "enable_visible_shared_strings" for r in recs_r))
            self.assertTrue(any(r["action_id"] == "switch_architecture" for r in recs_r))
            joined = repr(recs_r)
            for secret in (PERSON, SECRET_ID, SQL_SECRET, VBA_SECRET, INJECTION):
                self.assertNotIn(secret, joined)


class GuiLogicAndWidgetTests(TestCase):
    def test_file_folder_validation_and_missing_requirements(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "sample.xlsx"
            write_architecture_sample(src)
            bad = root / "legacy.xls"
            bad.write_bytes(b"legacy")

            ok, _, info = validate_source_file(str(src), "tr")
            self.assertTrue(ok)
            self.assertGreater(info["bytes"], 0)
            self.assertFalse(validate_source_file(str(bad), "en")[0])
            self.assertFalse(validate_source_file(str(root / "missing.xlsx"), "en")[0])

            with patch("src.gui.local_path", side_effect=AuditError("local_required", 2)):
                ok_net, _, info_net = validate_source_file(str(src), "en")
                self.assertFalse(ok_net)
                self.assertEqual(info_net.get("code"), "local_required")

            sub = root / "new_out"
            self.assertFalse(validate_output_dir(str(sub), "en", create=False)[0])
            ok_dir, _, dir_info = validate_output_dir(str(sub), "en", create=True)
            self.assertTrue(ok_dir)
            self.assertGreater(dir_info["free_mib"], 0)
            self.assertFalse(list(sub.iterdir()))

            with patch("src.gui.local_path", side_effect=AuditError("local_required", 2)):
                blocked = root / "onedrive_sim"
                self.assertFalse(validate_output_dir(str(blocked), "en", create=True)[0])
                self.assertFalse(blocked.exists())

            st = GuiState(source=str(src), output=str(sub), mode="export")
            self.assertEqual(len(missing_requirements(st, "en")), 3)
            st.source_confirmed = True
            st.output_confirmed = True
            self.assertEqual(len(missing_requirements(st, "en")), 1)
            st.allow_data_export = True
            self.assertEqual(missing_requirements(st, "en"), [])

    def test_build_gui_argv_and_save_approved_plan(self):
        st = GuiState(
            source=r"C:\Data\book.xlsx",
            output=r"C:\Out",
            mode="metadata",
            fmt="html",
            allow_visible_shared_strings=True,
            allow_data_export=True,
            analytical_sql=True,
            emit_plan=True,
        )
        argv_meta = build_gui_argv(st)
        for forbidden in ("--allow-visible-shared-strings", "--allow-data-export", "--analytical-sql", "--emit-plan"):
            self.assertNotIn(forbidden, argv_meta)

        st.mode = "export"
        st.regions = ["S001/T001", "../bad"]
        st.allow_formula_data = True
        st.internal_names = True
        argv_exp = build_gui_argv(st)
        for required in ("--allow-data-export", "--analytical-sql", "--allow-formula-data",
                         "--allow-visible-shared-strings", "--allow-internal-names", "S001/T001"):
            self.assertIn(required, argv_exp)
        self.assertNotIn("../bad", argv_exp)

        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            plan_src = root / "model_plan.json"
            plan_dst = root / "approved.json"
            plan_src.write_text(json.dumps({
                "schema": 1,
                "approved": False,
                "operations": [
                    {"op": "decompose", "regions": ["S001/T001"], "columns": ["C001", "C002"], "approved": False},
                    {"op": "rename", "regions": ["S001/T001"], "columns": [], "approved": False},
                    {"op": "rename", "regions": ["S002/T001"], "columns": [], "approved": False},
                ],
            }), encoding="utf-8")
            with self.assertRaisesRegex(AuditError, "plan_approval"):
                save_approved_plan(plan_src, plan_dst, [])
            with self.assertRaisesRegex(AuditError, "conflicting_operations"):
                save_approved_plan(plan_src, plan_dst, [0, 1])
            saved = save_approved_plan(plan_src, plan_dst, [0, 2])
            self.assertTrue(saved["approved"])
            self.assertTrue(saved["operations"][0]["approved"])
            self.assertFalse(saved["operations"][1]["approved"])
            self.assertTrue(saved["operations"][2]["approved"])

    def test_tkinter_app_smoke_guide_modes_lang_and_actions(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        try:
            app = ExcelLensApp(root, initial_lang="tr")
            self.assertTrue(app.guide.is_expanded)
            app.guide.collapse()
            self.assertFalse(app.guide.is_expanded)
            app.guide.expand()
            self.assertTrue(app.guide.is_expanded)

            for mode in ("metadata", "structure", "profile", "architecture", "export"):
                app.set_mode(mode)
                self.assertEqual(app.state.mode, mode)

            app.set_lang("en")
            self.assertEqual(app.lang, "en")
            app.apply_action("enable_visible_shared_strings")
            self.assertTrue(app.state.allow_visible_shared_strings)
            app.apply_action("enable_formula_data")
            self.assertTrue(app.state.allow_formula_data)
            app.apply_action("enable_data_export")
            self.assertTrue(app.state.allow_data_export)
            app.apply_action("switch_large_profile")
            self.assertEqual(app.state.resource_profile, "large")
            app.apply_action("switch_architecture")
            self.assertEqual(app.state.mode, "architecture")
            app.apply_action("prepare_clean_export")
            self.assertEqual(app.state.mode, "export")
            app_fresh = ExcelLensApp(root, initial_lang="en")
            self.assertFalse(app_fresh.state.allow_data_export)
            self.assertFalse(app_fresh.state.allow_formula_data)
            self.assertFalse(app_fresh.state.analytical_sql)
            app_fresh.apply_action("prepare_clean_export")
            self.assertFalse(app_fresh.state.allow_data_export)
            self.assertFalse(app_fresh.state.allow_formula_data)
            self.assertFalse(app_fresh.state.analytical_sql)
            root.update_idletasks()
        finally:
            root.destroy()
