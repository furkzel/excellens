"""R01 tests for CLI V2 flags, permission gates, GUI state non-escalation, and cancellation."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import main
from examples.generate_samples import write_architecture_sample
from src.analyzer import analyze
from src.contracts import CancellationToken
from src.gui import GuiState, build_gui_argv
from src.models import Limits, Policy
from src.security import AuditError


class R01CliGuiCancellationTests(TestCase):
    def test_cli_export_duckdb_and_parquet_permission_gates(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "arch.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)

            # DuckDB export rejected outside export mode
            proc_bad_mode = subprocess.run(
                [sys.executable, "main.py", "--mode", "architecture", "--export-duckdb", "--output", str(out), str(src)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_bad_mode.returncode, 2)

            # DuckDB/Parquet export rejected without --allow-data-export
            proc_no_perm = subprocess.run(
                [sys.executable, "main.py", "--mode", "export", "--export-duckdb", "--export-parquet",
                 "--output", str(out), str(src)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_no_perm.returncode, 2)

            # Invalid memory/thread parameters rejected with exit code 2
            proc_bad_mem = subprocess.run(
                [sys.executable, "main.py", "--mode", "structure", "--memory-limit-mb", "1",
                 "--output", str(out), str(src)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_bad_mem.returncode, 2)

            # Authorized export succeeds and creates analytical.duckdb + parquet files
            proc_ok = subprocess.run(
                [sys.executable, "main.py", "--lang", "en", "--mode", "export",
                 "--allow-data-export", "--allow-formula-data", "--export-duckdb", "--export-parquet",
                 "--engine", "v2", "--threads", "2", "--memory-limit-mb", "256",
                 "--output", str(out), str(src)],
                capture_output=True, text=True,
            )
            self.assertIn(proc_ok.returncode, (0, 3), proc_ok.stderr)
            subdirs = [p for p in out.iterdir() if p.is_dir()]
            self.assertEqual(len(subdirs), 1)
            run_dir = subdirs[0]
            self.assertTrue((run_dir / "extracted" / "tables.sqlite").is_file())
            self.assertTrue((run_dir / "analytics" / "analytical.duckdb").is_file())
            parquets = list((run_dir / "analytics").glob("*.parquet"))
            self.assertGreaterEqual(len(parquets), 1)
            val = json.loads((run_dir / "documentation" / "validation.json").read_text(encoding="utf-8"))
            self.assertEqual(val["engine"], "v2")
            self.assertEqual(val["duckdb_export"]["status"], "verified")

    def test_gui_state_engine_and_duckdb_strict_opt_in(self):
        st = GuiState(
            source=r"C:\Data\book.xlsx",
            output=r"C:\Out",
            mode="architecture",
            engine="legacy",
            export_duckdb=True,
            allow_data_export=False,
        )
        argv_arch = build_gui_argv(st)
        self.assertIn("--engine", argv_arch)
        self.assertIn("legacy", argv_arch)
        self.assertNotIn("--export-duckdb", argv_arch)
        self.assertNotIn("--allow-data-export", argv_arch)

        st.mode = "export"
        st.allow_data_export = True
        argv_exp = build_gui_argv(st)
        self.assertIn("--export-duckdb", argv_exp)
        self.assertIn("--allow-data-export", argv_exp)

    def test_cancellation_token_aborts_v2_mid_scan_with_exit_130_and_clean_output(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "arch.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)

            token = CancellationToken()

            def cancel_on_scan(stage_name):
                if stage_name == "ingest_single_pass":
                    token.cancel()

            status, result, target, error = main.run_audit_for_gui(
                ["--lang", "en", "--mode", "structure", "--engine", "v2", "--output", str(out), str(src)],
                cancel_token=token,
                stage_hook=cancel_on_scan,
            )
            self.assertEqual(status, 130)
            self.assertIsNone(result)
            self.assertIsNone(target)
            self.assertIsNotNone(error)
            self.assertEqual(list(out.iterdir()), [])
