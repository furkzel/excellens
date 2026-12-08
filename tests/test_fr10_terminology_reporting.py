"""FR09 & FR10 reporting polish, HTML/XLSX canonical parity, and TR/EN localization tests."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import re

from openpyxl import load_workbook

from examples.generate_samples import write_architecture_sample
from src.analyzer import analyze
from src.models import Limits, Policy
from src.reporter import ARCH_TR, SECTION_TR, report_rows, write_html, write_xlsx, xlsx_available


class FR09AndFR10ReportingTests(TestCase):
    def test_html_and_xlsx_canonical_parity_and_accessible_diagrams(self):
        if not xlsx_available():
            self.skipTest("requires openpyxl")
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "arch.xlsx"
            write_architecture_sample(src)
            with src.open("rb") as s:
                result = analyze(s, Policy("architecture"), Limits())

            for lang in ("tr", "en"):
                html_path = root / f"report_{lang}.html"
                xlsx_path = root / f"report_{lang}.xlsx"
                write_html(html_path, result, lang)
                write_xlsx(xlsx_path, result, lang)

                html_text = html_path.read_text(encoding="utf-8")
                self.assertIn('class="exec-panel"', html_text)
                self.assertIn('class="skip-link"', html_text)
                self.assertIn("<figure>", html_text)
                self.assertIn("<figcaption>", html_text)
                self.assertIn("<desc>", html_text)
                # Three diagrams in architecture: Dependencies, AS-IS, TO-BE
                self.assertEqual(len(re.findall(r"<svg\b", html_text)), 3)
                self.assertIn("@media print", html_text)
                self.assertIn("focus-visible", html_text)

                wb = load_workbook(xlsx_path)
                try:
                    canonical = dict(report_rows(result, lang))
                    self.assertIn("AS-IS", wb.sheetnames)
                    self.assertIn("TO-BE", wb.sheetnames)
                    for sheet_name, expected_rows in canonical.items():
                        target_sheet = "Profile Detail" if sheet_name == "Data Profile" and "Profile Detail" in wb.sheetnames else sheet_name
                        ws = wb[target_sheet]
                        actual_rows = list(ws.values)[1:]
                        self.assertEqual(actual_rows, expected_rows)
                        self.assertEqual(ws.freeze_panes, "B2")
                        self.assertTrue(ws.auto_filter.ref)
                finally:
                    wb.close()

            # Verify Turkish localization covers key FR10 architecture & relational terms
            tr_html = (root / "report_tr.html").read_text(encoding="utf-8")
            for term in ("Olgu (Fact)", "Boyut", "Çoktan bire", "İçerilme", "Fonksiyonel bağımlılık", "Net Kazanılmış Prim"):
                self.assertIn(term, tr_html)
            for heading in (*SECTION_TR, *ARCH_TR):
                self.assertIn(heading, tr_html)
