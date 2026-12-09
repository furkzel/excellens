"""R01 integration and adversarial tests for DuckDB hardening, Polars profiling, and lazy imports."""
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

import polars as pl

from src.v2 import (
    duckdb_available,
    fast_reader_available,
    polars_available,
    pyarrow_available,
    v2_core_available,
)
from src.v2.duckdb_engine import DuckDBEngine, duckdb_sql_type
from src.v2.polars_engine import PolarsEngine
from src.security import AuditError


class R01DuckDBPolarsTests(TestCase):
    def test_v2_dependencies_available_offline(self):
        self.assertTrue(duckdb_available())
        self.assertTrue(polars_available())
        self.assertTrue(pyarrow_available())
        self.assertTrue(v2_core_available())
        # fastexcel is opt-in experimental (excluded from default offline install); verify boolean probe works either way.
        self.assertIsInstance(fast_reader_available(), bool)

    def test_duckdb_locked_configuration_and_no_external_access(self):
        import duckdb

        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            db_path = root / "hardened.duckdb"
            tmp_dir = root / "ducktmp"
            secret_csv = root / "secret.csv"
            secret_csv.write_text("a,b\n1,secret_val\n", encoding="utf-8")
            pq_out = root / "blocked.parquet"

            with DuckDBEngine(
                db_path,
                threads=2,
                memory_limit_mb=256,
                temp_directory=tmp_dir,
                max_temp_mb=128,
                read_only=False,
            ) as eng:
                # Locked pragmas and external file access must fail closed
                for stmt in (
                    "SET enable_external_access = true",
                    "SET autoinstall_known_extensions = true",
                    "INSTALL httpfs",
                    "LOAD httpfs",
                    f"SELECT * FROM read_csv('{secret_csv.as_posix()}')",
                    f"COPY (SELECT 1 AS x) TO '{pq_out.as_posix()}' (FORMAT PARQUET)",
                ):
                    with self.assertRaises((duckdb.Error, AuditError), msg=f"Statement unexpectedly succeeded: {stmt}"):
                        eng.conn.execute(stmt)

                # Non-SELECT queries must be blocked by query_readonly
                with self.assertRaises(AuditError):
                    eng.query_readonly("DELETE FROM sqlite_master")

                # Normal typed table creation + Arrow/Polars registration works cleanly
                df = pl.DataFrame({"k": [1, 2, 3], "v": ["0012.3400", "99.5", None]})
                eng.create_table_from_polars("sample_tbl", df, col_types={"k": "BIGINT", "v": "VARCHAR"})
                self.assertEqual(eng.exact_row_count("sample_tbl"), 3)
                profile = eng.profile_table("sample_tbl")
                self.assertEqual(profile["row_count"], 3)
                self.assertEqual(profile["duplicate_rows"], 0)
                self.assertEqual(profile["columns"]["v"]["null_count"], 1)
                self.assertEqual(profile["columns"]["v"]["distinct_count"], 2)

                # Parquet export runs via Polars/PyArrow while DuckDB remains locked
                out_pq = eng.export_parquet("sample_tbl", root / "verified.parquet")
                self.assertTrue(out_pq.is_file())
                read_back = pl.read_parquet(out_pq)
                self.assertEqual(read_back.to_dicts(), df.to_dicts())
                eng.commit()

            # Read-only re-open works and blocks writes
            with DuckDBEngine(db_path, read_only=True) as ro_eng:
                rows = ro_eng.query_readonly("SELECT k, v FROM sample_tbl ORDER BY k")
                self.assertEqual(rows, [(1, "0012.3400"), (2, "99.5"), (3, None)])
                with self.assertRaises(AuditError):
                    ro_eng.create_typed_table("evil", [("id", "BIGINT")])

    def test_sql_injection_identifier_quoting_and_sql_types(self):
        with DuckDBEngine(":memory:") as eng:
            nasty_table = 't"; DROP TABLE x; --'
            nasty_col = 'amt"); SELECT 1; --'
            df = pl.DataFrame({nasty_col: [10, 10, 20]})
            eng.create_table_from_polars(nasty_table, df, col_types={nasty_col: "BIGINT"})
            self.assertEqual(eng.exact_row_count(nasty_table), 3)
            aggs = eng.grouped_aggregation(nasty_table, [nasty_col], nasty_col, "SUM")
            self.assertEqual(aggs, [(10, 2, 20), (20, 1, 20)])
            with self.assertRaises(AuditError):
                eng.grouped_aggregation(nasty_table, [nasty_col], nasty_col, "DROP")

        self.assertEqual(duckdb_sql_type({"type_policy": "exact_integer"}), "BIGINT")
        self.assertEqual(duckdb_sql_type({"type_policy": "boolean_integer"}), "TINYINT")
        self.assertEqual(
            duckdb_sql_type({"type_policy": "exact_decimal_text", "decimal_precision": 28, "decimal_scale": 10}),
            "DECIMAL(28, 10)",
        )
        self.assertEqual(duckdb_sql_type({"type_policy": "scaled_integer_with_text"}), "VARCHAR")

    def test_polars_profiling_and_catastrophic_cancellation_decimal_oracle(self):
        # 1e16 + 1, 1e16 + 2, 1e16 + 3 repeated -> binary float64 destroys differences; 64-digit Decimal must preserve exact variance = 1.0 (or 0.8 for 10 items)
        vals = [
            "10000000000000001", "10000000000000002", "10000000000000003",
            "10000000000000001", "10000000000000002", "10000000000000003",
            "10000000000000001", "10000000000000002", "10000000000000003",
            "10000000000000002",
        ]
        kinds = ["number"] * len(vals)
        mixed_vals = ["10", "bad", "20", "30", "40", "50", "60", "70", "80", "90"]
        mixed_kinds = ["number", "error"] + ["number"] * 8
        df = pl.DataFrame({
            "high_prec": vals,
            "__kind_high_prec": kinds,
            "mixed_col": mixed_vals,
            "__kind_mixed_col": mixed_kinds,
            "text_id": ["A", "B", "A", "A", "B", "C", "D", "E", "F", "G"],
            "__kind_text_id": ["text"] * 10,
        })
        prof = PolarsEngine.profile_dataframe(df, value_cols=["high_prec", "mixed_col", "text_id"], min_group=10)
        self.assertEqual(prof["row_count"], 10)
        hp = prof["columns"]["high_prec"]
        self.assertIsNotNone(hp["numeric_stats"])
        self.assertEqual(hp["numeric_stats"]["method"], "decimal_64_oracle")
        # Mean is exact 10000000000000002, sample variance of [1,2,3,1,2,3,1,2,3,2] = 6/9 = 0.666666666667
        self.assertGreater(float(hp["numeric_stats"]["sample_variance"]), 0.6)
        self.assertLess(float(hp["numeric_stats"]["sample_variance"]), 0.7)

        mc = prof["columns"]["mixed_col"]
        self.assertTrue(mc["is_mixed_type"])
        self.assertEqual(mc["invalid_count"], 1)
        self.assertIsNone(mc["numeric_stats"])

    def test_lazy_imports_help_and_metadata_never_load_v2_heavy_engines(self):
        code = (
            "import sys, subprocess\n"
            "import main\n"
            "from tempfile import TemporaryDirectory\n"
            "from pathlib import Path\n"
            "from examples.generate_samples import write_architecture_sample\n"
            "with TemporaryDirectory(dir=Path.cwd()) as d:\n"
            "    root = Path(d)\n"
            "    src = root / 'book.xlsx'\n"
            "    out = root / 'out'\n"
            "    out.mkdir()\n"
            "    write_architecture_sample(src)\n"
            "    rc = main.main(['--mode', 'metadata', '--output', str(out), str(src)])\n"
            "    assert rc == 0, rc\n"
            "loaded = [m for m in ('duckdb', 'polars', 'pyarrow', 'fastexcel') if m in sys.modules]\n"
            "assert not loaded, loaded\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
