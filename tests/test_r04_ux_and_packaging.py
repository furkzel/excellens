"""R04 UX responsiveness, lazy import isolation, theme switching, and packaging tests."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest

from src.gui import ExcelLensApp
from src.version import PRODUCT_VERSION, version_info


class R04UxAndPackagingTests(unittest.TestCase):
    def test_version_centralization_and_cli_flag(self) -> None:
        info = version_info()
        self.assertEqual(info["product_version"], PRODUCT_VERSION)
        self.assertEqual(info["engine_version"], PRODUCT_VERSION)
        self.assertIn("3.13-win_amd64", info["verified_python_matrix"])
        proc = subprocess.run(
            [sys.executable, "main.py", "--version"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn(PRODUCT_VERSION, proc.stdout)

    def test_gui_startup_lazy_imports_and_all_seven_sections_light_dark(self) -> None:
        # Lazy imports: importing src.gui in a fresh process must NOT load duckdb, polars, pyarrow, openpyxl, or sqlglot
        probe = subprocess.run(
            [
                sys.executable, "-c",
                "import sys, src.gui; "
                "loaded=[m for m in ('duckdb','polars','pyarrow','openpyxl','sqlglot') if m in sys.modules]; "
                "assert not loaded, loaded",
            ],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(probe.returncode, 0, msg=probe.stderr)

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
            return
        root.withdraw()
        try:
            app = ExcelLensApp(root, initial_lang="en")
            for sec in ("home", "workbook", "batch", "models", "quality", "exports", "settings"):
                app.show_section(sec)
                self.assertEqual(app._active_section, sec)
            app.set_theme("dark")
            self.assertEqual(app.state.theme, "dark")
            app.set_theme("light")
            self.assertEqual(app.state.theme, "light")
            app.set_workflow_level("quick")
            self.assertEqual(app.state.workflow_level, "quick")
            self.assertIn(app.state.mode, ("metadata", "structure"))
            app.set_workflow_level("advanced")
            self.assertEqual(app.state.workflow_level, "advanced")
            root.update_idletasks()
        finally:
            root.destroy()

    def test_no_dev_absolute_paths_in_committed_source_and_examples(self) -> None:
        for folder in ("src", "tools", "examples"):
            for pyf in Path(folder).rglob("*.py"):
                txt = pyf.read_text(encoding="utf-8", errors="ignore")
                self.assertNotIn("C:\\Dev\\", txt, msg=str(pyf))
                self.assertNotIn("C:" + chr(92) + "Users" + chr(92), txt, msg=str(pyf))


if __name__ == "__main__":
    unittest.main()
