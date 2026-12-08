"""FR06 security, privacy, injection, and fail-closed verification tests."""
import io
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
import sqlite3

from openpyxl import Workbook
from openpyxl.worksheet.table import Table

from examples.generate_samples import INJECTION, PERSON, SECRET_ID, SQL_SECRET, VBA_SECRET, write_sample
from src.analyzer import analyze
from src.models import AnalysisResult, Limits, Policy
from src.reporter import publish, write_html, write_xlsx, xlsx_available
from src.security import AuditError, DefusedXMLParser, Package
from test_cli import call


class FR06SecurityPrivacyTests(TestCase):
    def test_xxe_dtd_entity_and_malformed_xml_blocked(self):
        for payload, code in (
            (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><root>&xxe;</root>', "xml_forbidden"),
            (b'<?xml version="1.0"?><root><unclosed></root>', "xml_invalid"),
        ):
            buf = io.BytesIO()
            with ZipFile(buf, "w", ZIP_DEFLATED) as zf:
                zf.writestr("part.xml", payload)
            with Package(buf, Limits()) as pkg:
                with self.assertRaisesRegex(AuditError, code):
                    list(pkg.records("part.xml", {"root"}))

    def test_zip_bomb_ratio_and_oversized_entry_rejected(self):
        buf = io.BytesIO()
        with ZipFile(buf, "w", ZIP_DEFLATED) as zf:
            zf.writestr("bomb.xml", b"A" * 200_000)
        with self.assertRaisesRegex(AuditError, "ratio_limit"):
            Package(buf, replace(Limits(), ratio=20))
        with self.assertRaisesRegex(AuditError, "expansion_limit"):
            Package(buf, replace(Limits(), expanded_bytes=50_000))

    def test_xlsx_formula_injection_neutralized_as_literal_strings(self):
        if not xlsx_available():
            self.skipTest("requires openpyxl")
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            result = AnalysisResult("profile", Limits())
            payloads = ("=CMD|' /C calc'!A0", "+1+1", "-2+3", "@SUM(1,1)", "\t=1", "\r=1")
            for p in payloads:
                result.add("Findings", "Workbook", "test_item", p, "inferred", 1, p)
            xlsx_path = root / "report.xlsx"
            write_xlsx(xlsx_path, result, "en")
            from openpyxl import load_workbook
            wb = load_workbook(xlsx_path)
            try:
                tab = wb["Findings"]
                for r in range(2, 2 + len(payloads)):
                    self.assertEqual(tab.cell(r, 3).data_type, "s")
                    self.assertEqual(tab.cell(r, 6).data_type, "s")
            finally:
                wb.close()
            with ZipFile(xlsx_path) as zf:
                for name in zf.namelist():
                    if name.startswith("xl/worksheets/"):
                        raw = zf.read(name)
                        self.assertNotIn(b"<f>", raw)
                        self.assertNotIn(b"<f ", raw)

    def test_html_csp_escaping_and_zero_external_urls(self):
        import re
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            result = AnalysisResult("architecture", Limits())
            result.add("Findings", "Workbook", "xss", INJECTION + "<svg onload=alert(1)>", "inferred", 1)
            html_path = root / "report.html"
            write_html(html_path, result, "en")
            text = html_path.read_text(encoding="utf-8")
            self.assertIn("default-src 'none'", text)
            self.assertIn("form-action 'none'", text)
            self.assertNotIn("<script", text.lower())
            self.assertNotIn("<img", text.lower())
            self.assertNotIn("<link", text.lower())
            self.assertNotIn("@import", text.lower())
            self.assertIsNone(re.search(r'(?:src|href)\s*=\s*["\']?https?://', text, re.I))
            self.assertIsNone(re.search(r'url\s*\(\s*["\']?https?://', text, re.I))

    def test_metadata_docprops_secrets_redacted_and_network_denied_all_modes(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "secrets.xlsm"
            out = root / "out"
            out.mkdir()
            write_sample(src, restricted=True, extras=True)
            # Inject sensitive docProps/core.xml
            buf = io.BytesIO()
            with ZipFile(src, "r") as zin, ZipFile(buf, "w", ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    zout.writestr(item, zin.read(item.filename))
                zout.writestr("docProps/core.xml",
                              b'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                              b'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>ELCANARY_AUTHOR</dc:creator></cp:coreProperties>')
            src.write_bytes(buf.getvalue())

            with (patch("socket.socket", side_effect=AssertionError("net")),
                  patch("urllib.request.urlopen", side_effect=AssertionError("http")),
                  patch("subprocess.Popen", side_effect=AssertionError("proc"))):
                for mode in ("metadata", "structure", "profile", "architecture"):
                    code, stdout, stderr = call([str(src), "--mode", mode, "--format", "both", "--output", str(out)])
                    self.assertIn(code, (0, 3), stderr)
                    self.assertNotIn("ELCANARY", stdout + stderr)
                    self.assertNotIn(SQL_SECRET, stdout + stderr)
                    self.assertNotIn(VBA_SECRET, stdout + stderr)
            for html_file in out.glob("ExcelLens-*/report.html"):
                body = html_file.read_text(encoding="utf-8")
                for secret in ("ELCANARY_AUTHOR", PERSON, SECRET_ID, SQL_SECRET, VBA_SECRET):
                    self.assertNotIn(secret, body)
