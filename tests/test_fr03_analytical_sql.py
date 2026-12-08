"""FR03 analytical SQL projection tests: joins, aggregates, exact decimal/scaled int, redaction, rollback."""
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import sqlite3

from openpyxl import Workbook
from openpyxl.worksheet.table import Table

from examples.generate_samples import write_architecture_sample
from src import exporter
from test_cli import call


class FR03AnalyticalSqlTests(TestCase):
    def test_analytical_sql_requires_export_opt_in(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "arch.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)
            self.assertEqual(call([str(src), "--mode", "architecture", "--analytical-sql", "--output", str(out)])[0], 2)
            self.assertEqual(call([str(src), "--mode", "export", "--analytical-sql", "--output", str(out)])[0], 2)

    def test_joins_group_by_exact_decimals_and_canonical_parity(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "Sentetik Mimari.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)
            before = sha256(src.read_bytes()).hexdigest()

            status, _, err = call([
                str(src), "--mode", "export", "--allow-data-export",
                "--analytical-sql", "--format", "both", "--output", str(out),
            ])
            self.assertEqual(status, 3, err)
            self.assertEqual(sha256(src.read_bytes()).hexdigest(), before)

            stage = next(out.glob("ExcelLens-*"))
            ana_db = stage / "analytics/analytical.sqlite"
            self.assertTrue(ana_db.is_file())
            mapping = json.loads((stage / "analytics/analytical_mapping.json").read_text(encoding="utf-8"))
            self.assertEqual(mapping["date_system"], 1904)

            # Redacted HTML & XLSX reports must NOT leak internal table/column names or raw values
            html = (stage / "report.html").read_text(encoding="utf-8")
            self.assertNotIn("OrdersTable", html)
            self.assertNotIn("SYNTH INTERNAL ALPHA", html)
            self.assertNotIn("0012.1250000000000000012300", html)

            # Manifest covers analytics artifacts
            manifest = json.loads((stage / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("analytics/analytical.sqlite", manifest["files"])
            self.assertIn("analytics/schema.sql", manifest["files"])
            self.assertIn("analytics/analytical_mapping.json", manifest["files"])
            self.assertIn("analytics/example_queries.sql", manifest["files"])

            with closing(sqlite3.connect(ana_db)) as db:
                # Ordinary SELECT / JOIN / GROUP BY on Orders and Products
                rows = db.execute(
                    'SELECT p."product_category", COUNT(*) AS cnt, SUM(o."amount") AS total_amt '
                    'FROM "a_orders_table" o '
                    'JOIN "a_products_table" p ON o."product_id" = p."product_id" '
                    'GROUP BY p."product_category" '
                    'ORDER BY p."product_category"'
                ).fetchall()
                self.assertEqual(len(rows), 3)
                self.assertEqual(sum(r[1] for r in rows), 36)
                expected_total = sum(1001 + i * 3 for i in range(36))
                self.assertEqual(sum(r[2] for r in rows), expected_total)

                # Types table: leading zeros, high-precision decimal text, ISO date, boolean, error, '' vs NULL
                types_rows = db.execute(
                    'SELECT "_source_row", "_row_present", "text_id", "amount", "temporal_date", '
                    '"boolean", "error", "empty", "c_text" '
                    'FROM "a_types_table" ORDER BY "_source_row"'
                ).fetchall()
                self.assertEqual([(r[0], r[1]) for r in types_rows], [(2, 1), (3, 0), (4, 1), (5, 1)])
                r2, r3, r4, r5 = types_rows
                self.assertEqual(r2[2], "000012")
                self.assertEqual(r2[3], "0012.1250000000000000012300")
                self.assertIsInstance(r2[3], str)
                self.assertEqual(r2[4], "2025-01-01T00:00:00")
                self.assertEqual(r2[5], 1)
                self.assertEqual(r2[6], "#DIV/0!")
                self.assertEqual(r2[7], "")
                self.assertEqual(r2[8], "SYNTH Çağrı Ω")
                # Absent row 3 has NULLs
                self.assertTrue(all(v is None for v in r3[2:]))
                # Row 4: B4=0 (text in exact_decimal_text column), C4 blank->NULL, F4="", G4="SYNTH Çift"
                self.assertEqual(r4[3], "0")
                self.assertIsNone(r4[4])
                self.assertEqual(r4[7], "")
                self.assertEqual(r4[8], "SYNTH Çift")
                # Row 5 preserves duplicate "SYNTH Çift"
                self.assertEqual(r5[8], "SYNTH Çift")

                # Verify analytical_mapping records exact_decimal_text for high-precision amount
                amt_map = next(
                    c for t in mapping["tables"] if t["source_region"] == "S005/T001"
                    for c in t["columns"] if c["source_header"] == "Amount"
                )
                self.assertEqual(amt_map["type_policy"], "exact_decimal_text")

    def test_scaled_integer_exactness_and_sql_injection_headers(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "scaled.xlsx"
            out = root / "out"
            out.mkdir()
            wb = Workbook()
            ws = wb.active
            ws.title = "Orders"
            ws.append(['Group"; DROP TABLE x; --', "Net Amount"])
            expected_sum = Decimal("0")
            for i in range(1, 15):
                amt = Decimal(f"{100 + i}.{i:02}")
                expected_sum += amt
                ws.append([f"G{i % 3}", float(amt)])
            ws.add_table(Table(displayName="T_Inj", ref="A1:B15"))
            wb.save(src)
            wb.close()

            status, _, err = call([
                str(src), "--mode", "export", "--allow-data-export",
                "--analytical-sql", "--output", str(out),
            ])
            self.assertEqual(status, 0, err)
            stage = next(out.glob("ExcelLens-*"))
            mapping = json.loads((stage / "analytics/analytical_mapping.json").read_text(encoding="utf-8"))
            tbl = mapping["tables"][0]
            net_col = tbl["columns"][1]
            self.assertEqual(net_col["type_policy"], "scaled_integer_with_text")
            self.assertEqual(net_col["scale_exponent"], 2)
            self.assertEqual(net_col["divisor"], 100)

            with closing(sqlite3.connect(stage / "analytics/analytical.sqlite")) as db:
                scaled_col = net_col["scaled_sql_name"]
                total_scaled = db.execute(f'SELECT SUM("{scaled_col}") FROM "{tbl["table_name"]}"').fetchone()[0]
                self.assertEqual(Decimal(total_scaled) / Decimal(100), expected_sum)

    def test_analytical_tamper_aborts_publication(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "arch.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)

            real_build = exporter.build_analytical_projection
            with patch("src.exporter.build_analytical_projection", side_effect=exporter.AuditError("export_row_mismatch")):
                status, _, _ = call([
                    str(src), "--mode", "export", "--allow-data-export",
                    "--analytical-sql", "--output", str(out),
                ])
            self.assertEqual(status, 4)
            self.assertFalse(list(out.iterdir()))
            self.assertIsNotNone(real_build)
