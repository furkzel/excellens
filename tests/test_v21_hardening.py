"""Regression and security tests for V2.1 hardening items."""
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from examples.generate_samples import CT, MAIN, MIME, REL, info, inline, rel, rels, write_architecture_sample, write_sample
from main import clean_interactive_path
from src.analyzer import analyze
from src.models import Limits, Policy
from src.reporter import xlsx_available
from src.security import AuditError, DefusedXMLParser, Package
from test_cli import call


def _write_mixed_visibility_workbook(path):
    """Create a workbook with a clean visible table, hidden col/row, and a hidden sheet."""
    parts = {}
    parts["_rels/.rels"] = rels([rel("rWb", "officeDocument", "xl/workbook.xml")])
    parts["xl/workbook.xml"] = (
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
        '<sheet name="VisibleSheet" sheetId="1" r:id="rS1"/>'
        '<sheet name="HiddenSheet" sheetId="2" state="hidden" r:id="rS2"/>'
        "</sheets></workbook>"
    )
    parts["xl/_rels/workbook.xml.rels"] = rels([
        rel("rS1", "worksheet", "worksheets/sheet1.xml"),
        rel("rS2", "worksheet", "worksheets/sheet2.xml"),
        rel("rSt", "styles", "styles.xml"),
        rel("rSst", "sharedStrings", "sharedStrings.xml"),
    ])
    parts["xl/styles.xml"] = (
        f'<styleSheet xmlns="{MAIN}"><cellXfs count="1"><xf numFmtId="0"/></cellXfs></styleSheet>'
    )
    # 0: VisibleCatA, 1: VisibleCatB, 2: ELCANARY_HIDDEN_COL_STR, 3: ELCANARY_HIDDEN_ROW_STR, 4: ELCANARY_HIDDEN_SHEET_STR
    shared = [
        "VisibleCatA",
        "VisibleCatB",
        "ELCANARY_HIDDEN_COL_STR",
        "ELCANARY_HIDDEN_ROW_STR",
        "ELCANARY_HIDDEN_SHEET_STR",
    ]
    parts["xl/sharedStrings.xml"] = (
        f'<sst xmlns="{MAIN}" count="{len(shared)}" uniqueCount="{len(shared)}">'
        + "".join(f"<si><t>{text}</t></si>" for text in shared)
        + "</sst>"
    )
    parts["xl/worksheets/_rels/sheet1.xml.rels"] = rels([
        rel("rT1", "table", "../tables/table1.xml"),
        rel("rT2", "table", "../tables/table2.xml"),
    ])
    parts["xl/tables/table1.xml"] = (
        f'<table xmlns="{MAIN}" id="1" name="CleanVisible" displayName="CleanVisible" ref="A1:C13">'
        '<tableColumns count="3">'
        '<tableColumn id="1" name="Record ID"/>'
        '<tableColumn id="2" name="Category"/>'
        '<tableColumn id="3" name="Amount"/>'
        "</tableColumns></table>"
    )
    parts["xl/tables/table2.xml"] = (
        f'<table xmlns="{MAIN}" id="2" name="HitsHiddenCol" displayName="HitsHiddenCol" ref="E1:F13">'
        '<tableColumns count="2">'
        '<tableColumn id="1" name="Note ID"/>'
        '<tableColumn id="2" name="Hidden Flag"/>'
        "</tableColumns></table>"
    )
    rows = [
        '<row r="1">'
        + inline("A1", "Record ID") + inline("B1", "Category") + inline("C1", "Amount")
        + inline("E1", "Note ID") + inline("F1", "Hidden Flag")
        + "</row>"
    ]
    for r in range(2, 14):
        sst_idx = (r - 2) % 2
        rows.append(
            f'<row r="{r}">'
            f'{inline(f"A{r}", f"REC-{r:03}")}'
            f'<c r="B{r}" t="s"><v>{sst_idx}</v></c>'
            f'<c r="C{r}"><v>{r * 100}.25</v></c>'
            f'{inline(f"E{r}", f"N-{r:03}")}'
            f'<c r="F{r}" t="s"><v>2</v></c>'
            f"</row>"
        )
    rows.append('<row r="20" hidden="1"><c r="A20" t="s"><v>3</v></c></row>')
    parts["xl/worksheets/sheet1.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}">'
        '<cols><col min="6" max="6" hidden="1"/></cols>'
        f'<sheetData>{"".join(rows)}</sheetData>'
        '<tableParts count="2"><tablePart r:id="rT1"/><tablePart r:id="rT2"/></tableParts>'
        "</worksheet>"
    )
    parts["xl/worksheets/sheet2.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}">'
        '<sheetData><row r="1"><c r="A1" t="s"><v>4</v></c></row></sheetData>'
        "</worksheet>"
    )
    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{CT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{MIME}worksheet+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{MIME}worksheet+xml"/>'
        f'<Override PartName="/xl/tables/table1.xml" ContentType="{MIME}table+xml"/>'
        f'<Override PartName="/xl/tables/table2.xml" ContentType="{MIME}table+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{MIME}styles+xml"/>'
        f'<Override PartName="/xl/sharedStrings.xml" ContentType="{MIME}sharedStrings+xml"/>'
        "</Types>"
    )
    with path.open("wb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
        for name, content in parts.items():
            zf.writestr(info(name), content.encode("utf-8"))


class V21HardeningTests(TestCase):
    def test_clean_interactive_path_handles_powershell_drag_drop(self):
        cases = (
            (r"C:\Temp\book.xlsx", r"C:\Temp\book.xlsx"),
            (r'  "C:\My Folder\book.xlsx"  ', r"C:\My Folder\book.xlsx"),
            (r"  'C:\My Folder\book.xlsx'  ", r"C:\My Folder\book.xlsx"),
            (r"& 'C:\My Folder\book.xlsx'", r"C:\My Folder\book.xlsx"),
            (r'& "C:\My Folder\book.xlsx"', r"C:\My Folder\book.xlsx"),
            (r"& 'C:\O''Brien\book.xlsx'", r"C:\O'Brien\book.xlsx"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(clean_interactive_path(raw), expected)

    @skipUnless(DefusedXMLParser is not None, "requires defusedxml")
    def test_expat_fast_path_xml_security_and_workbook_parity(self):
        # Verify xml_root, xml_names, xml_depth, xml_record_limit, and xml_forbidden in both retain and preflight modes
        cases = (
            (b"<wrong/>", {"right"}, (), (), "xml_root"),
            (b"<root><a/><b/><c/><d/></root>", {"root"}, (), (), "xml_limit"),
            (b"<root><a><b><c/></b></a></root>", {"root"}, (), (), "xml_limit"),
            (b"<root><a>" + b"x" * 24 + b"</a></root>", {"root"}, (), (), "xml_record_limit"),
            (b"<!DOCTYPE root><root/>", {"root"}, (), (), "xml_forbidden"),
        )
        for data, roots, retain, track, code in cases:
            buf = io.BytesIO()
            with ZipFile(buf, "w", ZIP_DEFLATED) as zf:
                zf.writestr("part.xml", data)
            with Package(buf, Limits(xml_depth=3, xml_names=3, record_chars=20)) as pkg:
                with self.assertRaisesRegex(AuditError, code):
                    list(pkg.records("part.xml", roots, retain, track))

        with TemporaryDirectory(dir=Path.cwd()) as d:
            arch = Path(d) / "arch.xlsx"
            write_architecture_sample(arch)
            with arch.open("rb") as stream:
                res = analyze(stream, Policy("architecture"), Limits())
            self.assertEqual(res.coverage["resolved_region_header_cells"], 26)
            self.assertEqual(res.coverage["resolved_region_body_cells"], 432)
            self.assertEqual(res.coverage["excluded_subtotal_footer_cells"], 2)
            self.assertEqual(res.coverage["standalone_formula_cells"], 7)

    @skipUnless(DefusedXMLParser is not None, "requires defusedxml")
    def test_cli_safe_diagnostics_never_leak_secrets(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "ELCANARY_FILENAME.xlsx"
            out = root / "out"
            out.mkdir()
            _write_mixed_visibility_workbook(src)

            # Default export fails closed and prints safe reason codes without leaking canary names
            code, stdout, stderr = call([
                str(src), "--mode", "export", "--allow-data-export", "--output", str(out), "--lang", "en",
            ])
            self.assertEqual(code, 4)
            self.assertIn("shared_strings_restricted", stderr)
            self.assertIn("S001/T001:uninterpreted_value", stderr)
            for secret in ("ELCANARY", "VisibleSheet", "HiddenSheet", "HitsHiddenCol"):
                self.assertNotIn(secret, stdout + stderr)

            # Selecting the hidden-intersecting table explicitly reports hidden_intersection
            code_h, stdout_h, stderr_h = call([
                str(src), "--mode", "export", "--allow-data-export", "--region", "S001/T002", "--output", str(out),
            ])
            self.assertEqual(code_h, 4)
            self.assertIn("S001/T002:hidden_intersection", stderr_h)
            for secret in ("ELCANARY", "VisibleSheet", "HiddenSheet", "HitsHiddenCol"):
                self.assertNotIn(secret, stdout_h + stderr_h)

            # Unknown region alias is safely echoed as an anonymized alias
            code2, stdout2, stderr2 = call([
                str(src), "--mode", "export", "--allow-data-export", "--region", "S099/T001", "--output", str(out),
            ])
            self.assertEqual(code2, 4)
            self.assertIn("unknown_region:S099/T001", stderr2)
            self.assertNotIn("ELCANARY", stdout2 + stderr2)

    @skipUnless(DefusedXMLParser is not None and xlsx_available(), "requires defusedxml and openpyxl")
    def test_allow_visible_shared_strings_isolates_hidden_strings_and_exports_clean_region(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "mixed.xlsx"
            out = root / "out"
            out.mkdir()
            _write_mixed_visibility_workbook(src)

            # Mode validation: rejected in metadata and structure
            for bad_mode in ("metadata", "structure"):
                code, _, _ = call([
                    str(src), "--mode", bad_mode, "--allow-visible-shared-strings", "--output", str(out),
                ])
                self.assertEqual(code, 2)

            # Without flag: sharedStrings.xml is never opened
            opened = []
            orig_open = Package.open

            def spy_open(pkg, part):
                opened.append(part)
                return orig_open(pkg, part)

            with patch.object(Package, "open", spy_open):
                with src.open("rb") as stream:
                    res_default = analyze(stream, Policy("profile"), Limits())
            self.assertNotIn("xl/sharedStrings.xml", opened)
            self.assertNotIn("xl/worksheets/sheet2.xml", opened)
            self.assertIn("shared_strings_restricted", res_default.partial)

            # With --allow-visible-shared-strings: HiddenSheet still never opened, clean S001/T001 exports cleanly
            opened.clear()
            with patch.object(Package, "open", spy_open):
                code, stdout, stderr = call([
                    str(src), "--mode", "export", "--allow-data-export", "--analytical-sql",
                    "--allow-visible-shared-strings", "--allow-temp-data", "--region", "S001/T001",
                    "--format", "both", "--output", str(out),
                ])
            self.assertEqual(code, 3, stderr)
            self.assertIn("shared_strings_scoped_visible_only", stderr)
            self.assertNotIn("xl/worksheets/sheet2.xml", opened)

            stage = next(out.glob("ExcelLens-*"))
            with closing(sqlite3.connect(stage / "extracted/tables.sqlite")) as db:
                rows = db.execute("SELECT source_row, cells FROM S001_T001 ORDER BY source_row").fetchall()
            self.assertEqual(len(rows), 12)
            first_cells = {c[0]: c for c in json.loads(rows[0][1])}
            self.assertEqual(first_cells[2][2], "VisibleCatA")

            with closing(sqlite3.connect(stage / "analytics/analytical.sqlite")) as adb:
                cats = adb.execute("SELECT category, COUNT(*) FROM a_clean_visible GROUP BY category ORDER BY category").fetchall()
            self.assertEqual(cats, [("VisibleCatA", 6), ("VisibleCatB", 6)])

            # Verify zero leakage of hidden column/row/sheet strings across ALL outputs
            secrets = ("ELCANARY_HIDDEN_COL_STR", "ELCANARY_HIDDEN_ROW_STR", "ELCANARY_HIDDEN_SHEET_STR")
            for file_path in stage.rglob("*"):
                if file_path.is_file() and file_path.suffix in (".html", ".json", ".sql", ".sqlite"):
                    blob = file_path.read_bytes()
                    for secret in secrets:
                        self.assertNotIn(secret.encode("utf-8"), blob, str(file_path))

            # Verify SQLite spill path with strings_bytes=1 also never stores hidden-only strings
            spill_file = root / "spill_check.txt"
            orig_add_at = None
            from src.extractor import Strings
            orig_add_at = Strings.add_at
            seen_spilled = []

            def spy_add_at(self_s, idx, val):
                seen_spilled.append((idx, val))
                return orig_add_at(self_s, idx, val)

            with patch.object(Strings, "add_at", spy_add_at):
                with src.open("rb") as stream:
                    res_spill = analyze(
                        stream,
                        Policy("profile", scratch=out, allow_visible_shared_strings=True),
                        Limits(strings_bytes=1),
                    )
            self.assertIn("shared_strings_scoped_visible_only", res_spill.partial)
            self.assertFalse(list(out.glob(".strings-*")))
            spilled_text = "\n".join(v for _, v in seen_spilled)
            for secret in secrets:
                self.assertNotIn(secret, spilled_text)

            # Selecting S001/T002 (intersecting hidden column F) MUST still fail closed!
            code_bad, _, stderr_bad = call([
                str(src), "--mode", "export", "--allow-data-export",
                "--allow-visible-shared-strings", "--region", "S001/T002", "--output", str(out),
            ])
            self.assertEqual(code_bad, 4)
            self.assertIn("S001/T002:hidden_intersection", stderr_bad)
