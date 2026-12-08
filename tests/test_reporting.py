from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from zipfile import ZipFile

from examples.generate_samples import FAKE_PATH, INJECTION, PERSON, SECRET_ID, SQL_SECRET, VBA_SECRET, write_sample
from src.analyzer import analyze
from src.models import AnalysisResult, Limits, Policy, SECTIONS
from src.reporter import publish, report_rows, write_html, write_xlsx, xlsx_available
from src.security import AuditError, DefusedXMLParser


class ReportingTests(TestCase):
    def test_html_escapes_and_uses_local_sections(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            path = Path(d) / "report.html"
            result = AnalysisResult("metadata", Limits())
            result.add("Summary", "Workbook", "text", INJECTION)
            write_html(path, result, "tr")
            text = path.read_text(encoding="utf8")
            self.assertIn("&lt;img", text)
            self.assertNotIn("<img", text)
            self.assertIn("default-src 'none'", text)
            self.assertIn('href="#section-0"', text)
            self.assertNotIn("<script", text)

    def test_collision_and_abort_leave_no_staged_outputs(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            report_id = "ExcelLens-" + "0" * 32
            prior = root / report_id
            prior.mkdir()
            (prior / "report.html").write_text("prior")
            result = AnalysisResult("metadata", Limits())
            with self.assertRaisesRegex(AuditError, "output_collision"):
                publish(root, result, ("html",), "tr", lambda: None, report_id)
            self.assertEqual((prior / "report.html").read_text(), "prior")
            def invalid():
                raise AuditError("integrity")
            with self.assertRaisesRegex(AuditError, "integrity"):
                publish(root, result, ("html",), "tr", invalid)
            self.assertEqual(list(root.iterdir()), [prior])

    @skipUnless(xlsx_available(), "requires openpyxl")
    def test_literal_xlsx_and_shared_model(self):
        from openpyxl import load_workbook
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            result = AnalysisResult("profile", Limits())
            for text in ("=2+2", "+2", "-2", "@User"):
                result.add("Data Profile", "S001", "text", text, n=1)
            result.add("Data Profile", "S001", "mean", 23.125, "sampled", 10)
            path = root / "report.xlsx"
            write_xlsx(path, result, "en")
            with ZipFile(path) as archive:
                self.assertFalse(any("externalLink" in n or "vba" in n.lower() for n in archive.namelist()))
            book = load_workbook(path)
            try:
                self.assertEqual(tuple(book.sheetnames), SECTIONS)
                tab = book["Data Profile"]
                self.assertEqual(tab.freeze_panes, "B2")
                self.assertEqual(tab.auto_filter.ref, "A1:F6")
                for i in range(2, 6):
                    self.assertEqual(tab.cell(i, 3).data_type, "s")
                self.assertEqual(list(tab.values)[1:], dict(report_rows(result, "en"))["Data Profile"])
            finally:
                book.close()
            path = root / "report.html"
            write_html(path, result, "en")
            self.assertIn("<td>23.125</td><td>sampled</td><td>10</td>", path.read_text(encoding="utf8"))

    @skipUnless(DefusedXMLParser is not None, "requires defusedxml")
    def test_source_canaries_in_neither_renderer(self):
        tokens = (FAKE_PATH, INJECTION, PERSON, SECRET_ID, SQL_SECRET, VBA_SECRET,
                  "ELCANARY_SHARED_NAME", "SyntheticTable", "Other's Inputs", "Örnek Plan")
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "ELCANARY source.xlsm"
            write_sample(source, extras=True)
            with source.open("rb") as stream:
                result = analyze(stream, Policy("profile"), Limits())
            formats = ("html", "xlsx") if xlsx_available() else ("html",)
            folder = publish(Path(d), result, formats, "en", lambda: None)
            html = (folder / "report.html").read_text(encoding="utf8")
            for token in tokens:
                self.assertNotIn(token, html)
            if "xlsx" in formats:
                with ZipFile(folder / "report.xlsx") as archive:
                    for entry in archive.namelist():
                        text = archive.read(entry).decode("utf8")
                        for token in tokens:
                            self.assertNotIn(token, text)
