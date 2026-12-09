"""R03 tests for CLI batch manifest/folder workflows and Tkinter Batch & Partners UI."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest

from examples.generate_r03_batch_fixtures import create_r03_partner_batch_suite
from main import main
from src.gui import ExcelLensApp
from src.security import AuditError
from src.v2.gui_batch import (
    create_and_save_contract,
    extract_batch_view_data,
    run_batch_job_headless,
    scan_batch_folder,
)


class R03GuiAndCliBatchTests(unittest.TestCase):
    def test_cli_batch_manifest_and_folder_discovery_end_to_end(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            out_cli = root / "cli_out"
            out_cli.mkdir()

            # Batch manifest CLI execution in architecture mode (returns 3 partial due to malformed/hidden items)
            rc = main([
                "--batch-manifest", str(suite["manifest_path"]),
                "--output", str(out_cli),
                "--mode", "architecture",
                "--lang", "en",
                "--batch-job-id", "cli_job_1",
            ])
            self.assertEqual(rc, 3)
            self.assertTrue((out_cli / "batch_checkpoints.sqlite").is_file())
            self.assertTrue((out_cli / "reports" / "batch_report.html").is_file())
            self.assertTrue((out_cli / "reports" / "schema_drift.json").is_file())

            # --allow-consolidation without --allow-data-export MUST fail closed with exit 2!
            rc_bad = main([
                "--batch-folder", str(suite["input_dir"]),
                "--output", str(out_cli),
                "--mode", "export",
                "--allow-consolidation",
            ])
            self.assertEqual(rc_bad, 2)

    def test_headless_gui_batch_controllers_and_non_escalation(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            ctr_p = root / "gui_ctr.json"
            create_and_save_contract(
                ctr_p,
                contract_id="ctr_gui",
                partner_id="Partner_Alpha",
                business_grain="one_row_per_policy",
                currency="EUR",
                columns=[
                    {"canonical_name": "policy_id", "aliases": ["Policy No", "Poliçe No"], "expected_type": "identifier"},
                    {"canonical_name": "written_premium", "aliases": ["Written Premium", "Yazılan Prim EUR"], "expected_type": "currency"},
                ],
                approve=True,
            )
            items, _ = scan_batch_folder(suite["input_dir"], partner_id="Partner_Alpha", reporting_period="2025-01")
            out_gui = root / "gui_batch_out"
            summary, paths = run_batch_job_headless(
                job_id="gui_headless_1",
                output_root=out_gui,
                items=tuple(items[:2]),
                mode="architecture",
                contract_path=ctr_p,
            )
            view = extract_batch_view_data(summary)
            self.assertEqual(len(view["outcomes"]), 2)
            self.assertTrue(Path(paths["batch_report_html"]).is_file())

            # Consolidation without export permission blocked cleanly
            with self.assertRaises(AuditError) as ctx:
                run_batch_job_headless(
                    job_id="gui_bad",
                    output_root=root / "bad_out",
                    items=tuple(items[:1]),
                    mode="export",
                    allow_data_export=False,
                    allow_consolidation=True,
                )
            self.assertEqual(ctx.exception.code, "export_permission")

    def test_tk_app_mounts_batch_tab_cleanly(self) -> None:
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
                suite = create_r03_partner_batch_suite(root)
                items, _ = scan_batch_folder(suite["input_dir"])
                app._batch_items = items[:2]
                app._populate_batch_queue_preview()
                tk_root.update_idletasks()
                self.assertEqual(len(app.tree_batch.get_children()), 2)
                self.assertFalse(app.var_batch_export.get())
                self.assertFalse(app.var_batch_consolidate.get())
        finally:
            tk_root.destroy()


if __name__ == "__main__":
    unittest.main()
