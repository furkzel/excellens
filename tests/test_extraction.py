import io
import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from examples.generate_samples import write_sample
from src.analyzer import analyze
from src.extractor import WorkbookReader, coord, rectangle
from src.models import AnalysisResult, Limits, Policy
from src.security import DefusedXMLParser, Package


class ReaderUnits(TestCase):
    def test_coordinate_and_sparse_bounds(self):
        self.assertEqual(coord("$XFD$1048576"), (1048576, 16384))
        self.assertIsNone(coord("XFE1"))
        self.assertIsNone(coord("A1048577"))
        self.assertEqual(rectangle("A2:XFD1048576"), (2, 1, 1048576, 16384))

    def test_missing_defused_xml_keeps_zip_inventory(self):
        src = io.BytesIO()
        with ZipFile(src, "w") as archive:
            archive.writestr("[Content_Types].xml", b"<legacy />")
        with patch("src.security.DefusedXMLParser", None):
            result = analyze(src, Policy("profile"), Limits())
        self.assertEqual(result.partial, {"xml_dependency"})
        self.assertFalse(result.rows["Data Profile"])


@skipUnless(DefusedXMLParser is not None, "requires defusedxml")
class ExtractionTests(TestCase):
    def exercise(self, source, mode="profile", limits=None, scratch=None):
        with source.open("rb") as stream:
            return analyze(stream, Policy(mode, scratch), limits or Limits())

    def test_relationships_types_cache_sparse_and_shared_strings(self):
        with TemporaryDirectory(dir=Path.cwd()) as d, ExitStack() as stack:
            source = Path(d) / "fixture.xlsx"
            write_sample(source)
            package = stack.enter_context(Package(stack.enter_context(source.open("rb")), Limits()))
            reader = WorkbookReader(package, Policy("profile"), AnalysisResult("profile", Limits()), stack)
            reader.load()
            self.assertEqual(reader.workbook, "book/audit.xml")
            rows = list(reader.rows(reader.sheets[0]))
            table, = reader.tables(reader.sheets[0])
            self.assertEqual((table.first_row, table.last_col), (1, 7))
            row = rows[1]
            cells = {cell.col: cell for cell in row.cells}
            self.assertEqual(cells[5].kind, "date")
            self.assertEqual(cells[4].kind, "percent")
            self.assertEqual(cells[3].kind, "identifier_format")
            self.assertTrue(cells[6].cached)
            self.assertFalse(cells[8].cached)
            self.assertEqual(cells[7].value, "ELCANARY_SHARED_NAME")
            other = list(reader.rows(reader.sheets[1]))
            self.assertEqual(other[1].cells[0].value, "")
            self.assertEqual(other[1].cells[1].kind, "error")
            self.assertEqual([r.number for r in other], [1, 2, 4])

    def test_metadata_does_not_open_worksheet_parts(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "fixture.xlsx"
            write_sample(source)
            original = Package.open
            seen = []
            def record(self, part):
                seen.append(part)
                return original(self, part)
            with patch.object(Package, "open", record):
                report = self.exercise(source, "metadata")
            self.assertFalse(any(name.startswith(("sheets/", "resources/", "tables/")) for name in seen))
            self.assertFalse(report.partial)

    def test_protection_and_hidden_shared_pool_fail_closed(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "fixture.xlsx"
            write_sample(source, restricted=True)
            seen = []
            original = Package.open
            def record(self, part):
                seen.append(part)
                return original(self, part)
            with patch.object(Package, "open", record):
                result = self.exercise(source)
            self.assertNotIn("sheets/hidden.xml", seen)
            self.assertNotIn("resources/strings.xml", seen)
            self.assertEqual(seen.count("sheets/locked.xml"), 1)
            self.assertIn("shared_strings_restricted", result.partial)
            self.assertEqual(next(m.value for m in result.rows["Formulas"] if m.label == "volatile_formulas"), 1)

    def test_graph_cycles_scope_and_connection_aliases(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            path = Path(d) / "fixture.xlsx"
            write_sample(path, extras=True)
            result = self.exercise(path, "structure")
            deps = {(m.scope, m.label): m.value for m in result.rows["Dependencies"]}
            self.assertEqual(deps["S002", "source_to_dependent"], "S001")
            self.assertEqual(deps["cell_graph", "cycle_components"], 1)
            self.assertEqual(deps["sheet_graph", "cycle_components"], 0)
            self.assertTrue(any(m.value == "S001/T001" for m in result.rows["Connections"]))
            self.assertIn("binary_components", result.partial)
            query = next(m for m in result.rows["Structure"] if m.label == "power_query")
            self.assertEqual((query.value, query.state), (2, "detected_not_parsed"))

    def test_cell_budget_and_scratch_cleanup(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            path = Path(d) / "fixture.xlsx"
            write_sample(path, date1904=True)
            limited = self.exercise(path, limits=replace(Limits(), strings_bytes=1, cells=20), scratch=Path(d))
            self.assertIn("cell_budget", limited.partial)
            self.assertFalse(list(Path(d).glob(".strings-*")))
            self.assertTrue(any(m.label == "scratch_bytes" and m.value > 0 for m in limited.rows["Audit Limits"]))
            self.assertTrue(any(m.label == "date_system" and m.value == 1904 for m in limited.rows["Structure"]))

    def test_fake_vba_is_inventory_only(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            path = Path(d) / "fixture.xlsm"
            write_sample(path, extras=True)
            result = self.exercise(path, "structure")
            row, = result.rows["Macros"]
            self.assertEqual(row.state, "detected_not_parsed")
            self.assertEqual(row.value, 1)

    def test_optional_parser_absence_is_reported(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "fixture.xlsm"
            write_sample(source, extras=True)
            with patch.dict(sys.modules, {"olefile": None, "sqlglot": None}):
                result = self.exercise(source, "structure")
            self.assertIn("vba_unavailable", result.partial)
            self.assertIn("sql_dependency", result.partial)
            self.assertTrue(any(m.label == "sql_summary" and m.state == "detected_not_parsed"
                                for m in result.rows["Connections"]))

    def test_workbook_protection_prevents_all_content_opens(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "fixture.xlsx"
            write_sample(source, extras=True, edits={
                "book/audit.xml": lambda xml: xml.replace("<sheets>", '<workbookProtection lockStructure="1"/><sheets>'),
            })
            seen = []
            original = Package.open
            def record(package, part):
                seen.append(part)
                return original(package, part)
            with patch.object(Package, "open", record):
                result = self.exercise(source)
            self.assertNotIn("book/links.xml", seen)
            self.assertFalse(any(name.startswith(("sheets/", "resources/", "tables/")) for name in seen))
            self.assertEqual(result.partial, {"workbook_restricted"})

    def test_standard_office_paths_and_fallback_region(self):
        from src.reporter import xlsx_available
        if not xlsx_available():
            self.skipTest("requires openpyxl")
        from openpyxl import Workbook
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "standard.xlsx"
            book = Workbook()
            sheet = book.active
            sheet.append(["Amount", "Budget"])
            for value in range(1, 13):
                sheet.append([value, value * 2])
            book.save(source)
            book.close()
            result = self.exercise(source)
            self.assertFalse(result.partial)
            data = {(m.scope, m.label): m for m in result.rows["Data Profile"]}
            self.assertEqual(data["S001/T001", "region_rows"].note, "density_candidate")
            self.assertEqual(data["S001/T001/C001", "mean"].value, 6.5)
            self.assertEqual(data["S001/T001/C002", "mean"].value, 13)
