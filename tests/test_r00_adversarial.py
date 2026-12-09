"""Adversarial R00 regression tests: hidden coverage, restricted data, formula cache, malformed inputs, cancellation, authorization, and contracts."""
from contextlib import closing
from dataclasses import replace
import io
import json
from pathlib import Path
import sqlite3
import struct
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from examples.generate_samples import CT, MAIN, MIME, REL, info, inline, rel, rels, write_architecture_sample
from main import main as cli_main, run_audit_for_gui
from src.analyzer import analyze
from src.capabilities import ALL_CAPABILITY_STATES, CapabilityEntry, CapabilityState, map_legacy_state
from src.contracts import AuthorizationScope, CancellationToken
from src.exporter import extract
from src.formulas import shape
from src.gui import ExcelLensApp, GuiState
from src.models import Limits, Policy
from src.reporter import xlsx_available
from src.security import AuditError, DefusedXMLParser, Package, digest
from test_cli import call
from test_v21_hardening import _write_mixed_visibility_workbook


def _build_xlsx(path: Path, parts: dict[str, bytes | str]) -> None:
    with path.open("wb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
        for name, content in parts.items():
            payload = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(info(name), payload)


def _minimal_workbook_parts(
    sheet1_xml: str,
    *,
    table1_xml: str | None = None,
    shared_strings: list[str] | None = None,
    extra_sheets: list[tuple[str, str, str]] = (),
    defined_names_xml: str = "",
) -> dict[str, str]:
    parts: dict[str, str] = {
        "_rels/.rels": rels([rel("rWb", "officeDocument", "xl/workbook.xml")]),
        "xl/styles.xml": f'<styleSheet xmlns="{MAIN}"><cellXfs count="1"><xf numFmtId="0"/></cellXfs></styleSheet>',
    }
    wb_sheets = ['<sheet name="Visible" sheetId="1" r:id="rS1"/>']
    wb_rels = [
        rel("rS1", "worksheet", "worksheets/sheet1.xml"),
        rel("rSt", "styles", "styles.xml"),
    ]
    ct_overrides = [
        f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>',
        f'<Override PartName="/xl/styles.xml" ContentType="{MIME}styles+xml"/>',
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{MIME}worksheet+xml"/>',
    ]
    parts["xl/worksheets/sheet1.xml"] = sheet1_xml
    if table1_xml is not None:
        parts["xl/worksheets/_rels/sheet1.xml.rels"] = rels([rel("rT1", "table", "../tables/table1.xml")])
        parts["xl/tables/table1.xml"] = table1_xml
        ct_overrides.append(f'<Override PartName="/xl/tables/table1.xml" ContentType="{MIME}table+xml"/>')
    if shared_strings is not None:
        parts["xl/sharedStrings.xml"] = (
            f'<sst xmlns="{MAIN}" count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">'
            + "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
            + "</sst>"
        )
        wb_rels.append(rel("rSst", "sharedStrings", "sharedStrings.xml"))
        ct_overrides.append(f'<Override PartName="/xl/sharedStrings.xml" ContentType="{MIME}sharedStrings+xml"/>')
    for idx, (sheet_name, state_attr, xml_body) in enumerate(extra_sheets, 2):
        rid = f"rS{idx}"
        part_rel = f"worksheets/sheet{idx}.xml"
        wb_sheets.append(f'<sheet name="{sheet_name}" sheetId="{idx}" {state_attr} r:id="{rid}"/>')
        wb_rels.append(rel(rid, "worksheet", part_rel))
        parts[f"xl/{part_rel}"] = xml_body
        ct_overrides.append(f'<Override PartName="/xl/{part_rel}" ContentType="{MIME}worksheet+xml"/>')
    parts["xl/workbook.xml"] = (
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>{"".join(wb_sheets)}</sheets>'
        f'{defined_names_xml}</workbook>'
    )
    parts["xl/_rels/workbook.xml.rels"] = rels(wb_rels)
    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{CT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        + "".join(ct_overrides)
        + "</Types>"
    )
    return parts


@skipUnless(DefusedXMLParser is not None, "requires defusedxml")
class R00AdversarialTests(TestCase):
    def test_hidden_column_coverage_accounting_and_budget_enforcement(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            mixed = root / "mixed.xlsx"
            _write_mixed_visibility_workbook(mixed)

            with mixed.open("rb") as stream:
                res = analyze(stream, Policy("architecture", allow_visible_shared_strings=True), Limits())

            cov = res.coverage
            bucket_sum = sum(
                cov[k]
                for k in (
                    "resolved_region_header_cells",
                    "resolved_region_body_cells",
                    "excluded_subtotal_footer_cells",
                    "unresolved_region_cells",
                    "standalone_formula_cells",
                    "other_non_tabular_cells",
                )
            )
            sheet_scanned = sum(
                m.value for m in res.rows["Structure"] if m.label == "scanned_cells"
            )
            wb_scanned = next(m.value for m in res.rows["Summary"] if m.label == "scanned_cells")
            self.assertEqual(cov["total_scanned_cells"], 52)
            self.assertEqual(bucket_sum, 52)
            self.assertEqual(sheet_scanned, 52)
            self.assertEqual(wb_scanned, 52)
            self.assertTrue(cov["hidden_cells_excluded"])
            self.assertEqual(cov["hidden_cell_count"], "restricted_not_disclosed")
            self.assertEqual(cov["workbook_scan_coverage"], "partial")

            # DoS check: all-hidden-column sheet must still trip cell_budget
            hidden_dos = root / "all_hidden_dos.xlsx"
            rows_xml = "".join(
                f'<row r="{r}">{inline(f"A{r}", f"H{r}")}{inline(f"B{r}", f"V{r}")}</row>'
                for r in range(1, 20)
            )
            parts = _minimal_workbook_parts(
                f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}">'
                '<cols><col min="1" max="2" hidden="1"/></cols>'
                f"<sheetData>{rows_xml}</sheetData></worksheet>"
            )
            _build_xlsx(hidden_dos, parts)
            with hidden_dos.open("rb") as stream:
                limited = analyze(stream, Policy("structure"), Limits(cells=10))
            self.assertIn("cell_budget", limited.partial)
            self.assertEqual(
                next(m.value for m in limited.rows["Summary"] if m.label == "scanned_cells"),
                0,
            )

    def test_restricted_data_shared_strings_and_defined_names_fail_closed(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "ELCANARY_RESTRICTED.xlsx"
            out = root / "out"
            out.mkdir()
            # Shared index 0: visible only; index 1: used in BOTH visible and hidden col;
            # index 2: hidden col only; index 3: hidden sheet only; index 4: veryHidden sheet only.
            shared = [
                "PublicAlpha",
                "SharedVisibleAndHidden",
                "ELCANARY_HIDDEN_COL_ONLY",
                "ELCANARY_HIDDEN_SHEET_ONLY",
                "ELCANARY_VERY_HIDDEN_ONLY",
            ]
            rows_xml = [
                f'<row r="1">{inline("A1", "ID")}{inline("B1", "Label")}{inline("C1", "SecretCol")}{inline("D1", "Calc")}</row>'
            ]
            for r in range(2, 14):
                rows_xml.append(
                    f'<row r="{r}">'
                    f'{inline(f"A{r}", f"K{r:02}")}'
                    f'<c r="B{r}" t="s"><v>{(r - 2) % 2}</v></c>'
                    f'<c r="C{r}" t="s"><v>{1 if r == 2 else 2}</v></c>'
                    f'<c r="D{r}"><f>HiddenName</f><v>0</v></c>'
                    f"</row>"
                )
            sheet1 = (
                f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}">'
                '<cols><col min="3" max="3" hidden="1"/></cols>'
                f'<sheetData>{"".join(rows_xml)}</sheetData>'
                '<tableParts count="1"><tablePart r:id="rT1"/></tableParts></worksheet>'
            )
            table1 = (
                f'<table xmlns="{MAIN}" id="1" name="Tainted" displayName="Tainted" ref="A1:C13">'
                '<tableColumns count="3">'
                '<tableColumn id="1" name="ID"/>'
                '<tableColumn id="2" name="Label"/>'
                '<tableColumn id="3" name="SecretCol"/>'
                "</tableColumns></table>"
            )
            extra = [
                ("SecretHiddenSheet", 'state="hidden"', f'<worksheet xmlns="{MAIN}"><sheetData><row r="1"><c r="A1" t="s"><v>3</v></c></row></sheetData></worksheet>'),
                ("SecretVeryHidden", 'state="veryHidden"', f'<worksheet xmlns="{MAIN}"><sheetData><row r="1"><c r="A1" t="s"><v>4</v></c></row></sheetData></worksheet>'),
            ]
            parts = _minimal_workbook_parts(
                sheet1,
                table1_xml=table1,
                shared_strings=shared,
                extra_sheets=extra,
                defined_names_xml='<definedNames><definedName name="HiddenName">SecretVeryHidden!$A$1</definedName></definedNames>',
            )
            _build_xlsx(src, parts)

            opened: list[str] = []
            orig_open = Package.open

            def spy_open(pkg, part):
                opened.append(part)
                return orig_open(pkg, part)

            with patch.object(Package, "open", spy_open):
                with src.open("rb") as stream:
                    res = analyze(stream, Policy("architecture", allow_visible_shared_strings=True), Limits())

            self.assertNotIn("xl/worksheets/sheet2.xml", opened)
            self.assertNotIn("xl/worksheets/sheet3.xml", opened)
            self.assertIn("shared_strings_scoped_visible_only", res.partial)
            self.assertIn("hidden_cells_skipped", res.partial)
            # Defined name pointing to veryHidden sheet must yield restricted_sheet / unresolved
            unresolved_labels = {m.label for m in res.rows["Formulas"]}
            self.assertIn("restricted_sheet", unresolved_labels)

            # Tainted region S001/T001 intersects hidden column C -> fail closed on export
            code, stdout, stderr = call([
                str(src), "--mode", "export", "--allow-data-export",
                "--allow-visible-shared-strings", "--region", "S001/T001", "--output", str(out),
            ])
            self.assertEqual(code, 4)
            self.assertIn("S001/T001:hidden_intersection", stderr)
            for secret in ("ELCANARY", "SecretHiddenSheet", "SecretVeryHidden", "Tainted"):
                self.assertNotIn(secret, stdout + stderr)

    def test_formula_cache_statuses_and_uncached_quantitative_guards(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "formula_cache.xlsx"
            out = root / "out"
            out.mkdir()
            # Table with mixed formula cache variants across rows 2..13:
            # Row 2: cached number; Row 3: uncached missing <v>; Row 4: uncached empty <v/>;
            # Row 5: stale/contradictory cache (<f>1+1</f><v>999</v>); Row 6: cached empty t="str";
            # Row 7: cached error t="e"; Row 8..9: shared formula cached + uncached;
            # Row 10..13: plain integers; Row 14 (outside table): whitespace-only formula.
            rows = [f'<row r="1">{inline("A1", "CaseID")}{inline("B1", "Amount")}{inline("C1", "Note")}</row>']
            cases = [
                ('2', '<c r="B2"><f>10+5</f><v>15</v></c>', inline("C2", "cached_num")),
                ('3', '<c r="B3"><f>20+5</f></c>', inline("C3", "uncached_missing_v")),
                ('4', '<c r="B4"><f>30+5</f><v/></c>', inline("C4", "uncached_empty_v")),
                ('5', '<c r="B5"><f>1+1</f><v>999</v></c>', inline("C5", "stale_cache")),
                ('6', '<c r="B6" t="str"><f>""</f><v/></c>', inline("C6", "cached_empty_str")),
                ('7', '<c r="B7" t="e"><f>1/0</f><v>#DIV/0!</v></c>', inline("C7", "cached_error")),
                ('8', '<c r="B8"><f t="shared" ref="B8:B9" si="0">B2+1</f><v>16</v></c>', inline("C8", "shared_master")),
                ('9', '<c r="B9"><f t="shared" si="0"/></c>', inline("C9", "shared_uncached_follower")),
                ('10', '<c r="B10"><v>100</v></c>', inline("C10", "plain1")),
                ('11', '<c r="B11"><v>200</v></c>', inline("C11", "plain2")),
                ('12', '<c r="B12"><v>300</v></c>', inline("C12", "plain3")),
                ('13', '<c r="B13"><v>400</v></c>', inline("C13", "plain4")),
            ]
            for r_num, b_cell, c_cell in cases:
                rows.append(f'<row r="{r_num}">{inline(f"A{r_num}", f"ID{r_num}")}{b_cell}{c_cell}</row>')
            rows.append(f'<row r="15">{inline("A15", "ws")}<c r="B15"><f>   </f></c></row>')
            sheet1 = (
                f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>{"".join(rows)}</sheetData>'
                '<tableParts count="1"><tablePart r:id="rT1"/></tableParts></worksheet>'
            )
            table1 = (
                f'<table xmlns="{MAIN}" id="1" name="FormulaMatrix" displayName="FormulaMatrix" ref="A1:C13">'
                '<tableColumns count="3">'
                '<tableColumn id="1" name="CaseID"/>'
                '<tableColumn id="2" name="Amount"/>'
                '<tableColumn id="3" name="Note"/>'
                "</tableColumns></table>"
            )
            _build_xlsx(src, _minimal_workbook_parts(sheet1, table1_xml=table1))

            # Whitespace formula must be flagged unsupported_syntax
            ws_shape = shape("   ", (15, 2))
            self.assertIn("unsupported_syntax", ws_shape.reasons)

            # Export with formula permission + analytical SQL
            code, _, err = call([
                str(src), "--mode", "export", "--allow-data-export",
                "--allow-formula-data", "--analytical-sql", "--region", "S001/T001", "--output", str(out),
            ])
            self.assertEqual(code, 3, err)
            stage = next(out.glob("ExcelLens-*"))
            val = json.loads((stage / "documentation/validation.json").read_text(encoding="utf-8"))
            self.assertEqual(val["cache_freshness"], "not_evaluated")
            reg_val = val["regions"]["S001/T001"]
            self.assertEqual(reg_val["formula_cache"]["stored_formulas"], 8)
            self.assertEqual(reg_val["formula_cache"]["missing_cache"], 3)
            # CRITICAL R00-DEF-04 regression check: formula column must NEVER emit exact_decimal_total
            self.assertIsNone(reg_val["columns_reconciled"][1]["exact_decimal_total"])

            # Verify canonical payload preserves passive formula, stale cache, empty str, and error verbatim
            with closing(sqlite3.connect(stage / "extracted/tables.sqlite")) as db:
                by_row = {
                    r: {c[0]: c for c in json.loads(cells)}
                    for r, _, cells in db.execute("SELECT source_row, row_present, cells FROM S001_T001").fetchall()
                }
            self.assertEqual(by_row[2][2][8:10], ["10+5", True])
            self.assertEqual(by_row[3][2][8:10], ["20+5", False])
            self.assertEqual(by_row[4][2][8:10], ["30+5", False])
            self.assertEqual((by_row[5][2][4], by_row[5][2][8], by_row[5][2][9]), ("999", "1+1", True))
            self.assertEqual((by_row[6][2][1], by_row[6][2][2], by_row[6][2][9]), ("text", "", True))
            self.assertEqual((by_row[7][2][1], by_row[7][2][4], by_row[7][2][9]), ("error", "#DIV/0!", True))
            self.assertEqual(by_row[9][2][9], False)

            # Analytical SQL must keep Amount as text (never exact_integer)
            amap = json.loads((stage / "analytics/analytical_mapping.json").read_text(encoding="utf-8"))
            amount_spec = amap["tables"][0]["columns"][1]
            self.assertEqual(amount_spec["type_policy"], "text")

            # Also verify a table with ONLY plain integers + ONE uncached formula stays text
            src2 = root / "only_uncached.xlsx"
            out2 = root / "out2"
            out2.mkdir()
            rows2 = [f'<row r="1">{inline("A1", "Item")}{inline("B1", "Amount")}</row>']
            for r in range(2, 12):
                rows2.append(f'<row r="{r}">{inline(f"A{r}", f"I{r}")}<c r="B{r}"><v>{r*10}</v></c></row>')
            rows2.append(f'<row r="12">{inline("A12", "I12")}<c r="B12"><f>SUM(B2:B11)</f></c></row>')
            _build_xlsx(src2, _minimal_workbook_parts(
                f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>{"".join(rows2)}</sheetData>'
                '<tableParts count="1"><tablePart r:id="rT1"/></tableParts></worksheet>',
                table1_xml=(
                    f'<table xmlns="{MAIN}" id="1" name="OnlyUncached" displayName="OnlyUncached" ref="A1:B12">'
                    '<tableColumns count="2"><tableColumn id="1" name="Item"/>'
                    '<tableColumn id="2" name="Amount"/></tableColumns></table>'
                ),
            ))
            code2, _, err2 = call([
                str(src2), "--mode", "export", "--allow-data-export",
                "--allow-formula-data", "--analytical-sql", "--output", str(out2),
            ])
            self.assertEqual(code2, 0, err2)
            stage2 = next(out2.glob("ExcelLens-*"))
            val2 = json.loads((stage2 / "documentation/validation.json").read_text(encoding="utf-8"))
            amap2 = json.loads((stage2 / "analytics/analytical_mapping.json").read_text(encoding="utf-8"))
            self.assertIsNone(val2["regions"]["S001/T001"]["columns_reconciled"][1]["exact_decimal_total"])
            self.assertEqual(amap2["tables"][0]["columns"][1]["type_policy"], "text")

    def test_malformed_inputs_fail_closed(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            out = root / "out"
            out.mkdir()

            # 1. Truncated / non-ZIP / zero-entry ZIP
            for name, raw_bytes in (
                ("truncated.xlsx", b"PK\x03\x04\x14\x00\x00\x00"),
                ("garbage.xlsx", b"NOT_A_ZIP_OR_OLE"),
            ):
                p = root / name
                p.write_bytes(raw_bytes)
                code, _, _ = call([str(p), "--mode", "metadata", "--output", str(out)])
                self.assertEqual(code, 2, name)

            empty_zip = root / "empty.xlsx"
            with ZipFile(empty_zip, "w"):
                pass
            self.assertEqual(call([str(empty_zip), "--mode", "metadata", "--output", str(out)])[0], 2)

            # 2. Bad CRC inside ZIP member
            valid = root / "valid.xlsx"
            write_architecture_sample(valid)
            bad_crc = root / "bad_crc.xlsx"
            with ZipFile(valid) as zf:
                sheet1_off = zf.getinfo("xl/worksheets/sheet1.xml").header_offset
            raw_zip = bytearray(valid.read_bytes())
            # Corrupt compressed payload bytes inside xl/worksheets/sheet1.xml
            raw_zip[sheet1_off + 60] ^= 0xFF
            bad_crc.write_bytes(bytes(raw_zip))
            code_crc, _, _ = call([str(bad_crc), "--mode", "structure", "--output", str(out)])
            self.assertEqual(code_crc, 2)

            # 3. Malformed XML, invalid UTF-8 XML, wrong root tag, out-of-order rows/cells
            for name, xml_bytes, expected_code in (
                ("unclosed.xlsx", f'<worksheet xmlns="{MAIN}"><sheetData>'.encode("utf-8"), "xml_invalid"),
                ("bad_utf8.xlsx", f'<worksheet xmlns="{MAIN}">'.encode("utf-8") + b"\xff\xfe</worksheet>", "xml_invalid"),
                ("wrong_root.xlsx", f'<wrongRoot xmlns="{MAIN}"/>'.encode("utf-8"), "xml_root"),
            ):
                p = root / name
                parts = _minimal_workbook_parts("")
                parts["xl/worksheets/sheet1.xml"] = xml_bytes  # type: ignore[assignment]
                _build_xlsx(p, parts)
                with p.open("rb") as stream:
                    with self.assertRaisesRegex(AuditError, expected_code):
                        analyze(stream, Policy("structure"), Limits())

            # Row out of order & cell coordinate row mismatch
            for bad_sheet, code_regex in (
                (f'<worksheet xmlns="{MAIN}"><sheetData><row r="5"/><row r="3"/></sheetData></worksheet>', "row_order"),
                (f'<worksheet xmlns="{MAIN}"><sheetData><row r="2"><c r="A3"><v>1</v></c></row></sheetData></worksheet>', "cell_order"),
            ):
                p = root / f"{code_regex}.xlsx"
                _build_xlsx(p, _minimal_workbook_parts(bad_sheet))
                with p.open("rb") as stream:
                    with self.assertRaisesRegex(AuditError, code_regex):
                        analyze(stream, Policy("structure"), Limits())

            # 4. Non-finite numeric, out-of-range shared string, bad ISO date, bad boolean
            weird = root / "weird_cells.xlsx"
            weird_sheet = (
                f'<worksheet xmlns="{MAIN}"><sheetData>'
                '<row r="1"><c r="A1"><v>NaN</v></c><c r="B1"><v>Infinity</v></c>'
                '<c r="C1"><v>1e500</v></c><c r="D1" t="s"><v>99</v></c>'
                '<c r="E1" t="d"><v>not-a-date</v></c><c r="F1" t="b"><v>2</v></c></row>'
                "</sheetData></worksheet>"
            )
            _build_xlsx(weird, _minimal_workbook_parts(weird_sheet, shared_strings=["only_zero"]))
            with weird.open("rb") as stream:
                res = analyze(stream, Policy("profile"), Limits())
            self.assertIn("unknown_cell_types", res.partial)

            # 5. Malformed / duplicate-key / NaN JSON in terminology and plan
            bad_term = root / "bad_term.json"
            bad_term.write_text('{"identifier": ["id"], "identifier": ["dup"]}', encoding="utf-8")
            self.assertEqual(call([str(valid), "--mode", "architecture", "--terminology", str(bad_term), "--output", str(out)])[0], 2)

            nan_plan = root / "nan_plan.json"
            nan_plan.write_text('{"schema": 1, "approved": NaN}', encoding="utf-8")
            self.assertEqual(call([str(valid), "--mode", "export", "--allow-data-export", "--plan", str(nan_plan), "--output", str(out)])[0], 2)

            # 6. Corrupt vbaProject.bin (bad CFB header & bad RLE)
            from src.vba_reader import decompress_vba, extract_vba_modules
            with self.assertRaisesRegex(AuditError, "vba_unavailable"):
                extract_vba_modules(b"NOT_OLE2")
            with self.assertRaisesRegex(AuditError, "vba_parse_failed"):
                decompress_vba(b"\x01\x01\xb0\x01\x00\x00")  # Copy token at diff==0

    def test_cancellation_across_cli_gui_and_contract_token(self):
        token = CancellationToken()
        self.assertFalse(token.cancelled)
        token.check()
        token.cancel("operator_stop")
        self.assertTrue(token.cancelled)
        with self.assertRaisesRegex(AuditError, "interrupted"):
            token.check()

        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "sample.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)
            with src.open("rb") as f:
                before_sha = digest(f, Limits().archive_bytes)

            # CLI KeyboardInterrupt during analyze, write_html, and extract
            for target_sym in ("main.analyze", "src.reporter.write_html", "main.extract"):
                argv = [str(src), "--mode", "export", "--allow-data-export", "--region", "S005/T001", "--output", str(out)]
                if target_sym == "main.analyze":
                    argv = [str(src), "--mode", "architecture", "--output", str(out)]
                with patch(target_sym, side_effect=KeyboardInterrupt):
                    buf_err = io.StringIO()
                    with patch("sys.stderr", buf_err):
                        rc = cli_main(argv)
                self.assertEqual(rc, 130, target_sym)
                self.assertEqual(list(out.iterdir()), [], target_sym)

            # GUI pipeline KeyboardInterrupt via progress_hook
            def abort_on_progress(_cells):
                raise KeyboardInterrupt

            with patch("main.analyze", side_effect=lambda s, p, l: (p.progress(1) if p.progress else None)):
                with patch("sys.stderr", io.StringIO()):
                    status, res, target, err = run_audit_for_gui(
                        [str(src), "--mode", "architecture", "--output", str(out)],
                        progress_hook=abort_on_progress,
                    )
            self.assertEqual(status, 130)
            self.assertIsNone(res)
            self.assertIsNone(target)
            self.assertIsNotNone(err)
            self.assertEqual(err.code, "interrupted")
            self.assertEqual(list(out.iterdir()), [])
            with src.open("rb") as f:
                self.assertEqual(digest(f, Limits().archive_bytes), before_sha)

    def test_authorization_scope_cli_and_gui_remediation_never_escalate(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "arch.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)

            # CLI rejects unused/mismatched privilege flags
            invalid_invocations = (
                [str(src), "--mode", "architecture", "--allow-internal-names", "--output", str(out)],
                [str(src), "--mode", "metadata", "--allow-data-export", "--output", str(out)],
                [str(src), "--mode", "architecture", "--analytical-sql", "--output", str(out)],
                [str(src), "--mode", "architecture", "--allow-formula-data", "--output", str(out)],
                [str(src), "--mode", "profile", "--emit-plan", "--output", str(out)],
                [str(src), "--mode", "structure", "--allow-visible-shared-strings", "--output", str(out)],
                [str(src), "--mode", "structure", "--allow-temp-data", "--output", str(out)],
            )
            for argv in invalid_invocations:
                self.assertEqual(call(argv)[0], 2, argv)

        # Contracts default-deny scope check
        scope = AuthorizationScope()
        self.assertFalse(scope.read_only_source)
        self.assertFalse(scope.output_write)
        self.assertFalse(scope.allow_data_export)
        self.assertFalse(scope.allow_formula_data)
        self.assertFalse(scope.allow_analytical_sql)
        self.assertFalse(scope.allow_internal_names)
        self.assertFalse(scope.allow_visible_shared_strings)

        # GUI defaults and remediation non-escalation check
        default_state = GuiState()
        self.assertFalse(default_state.allow_data_export)
        self.assertFalse(default_state.allow_formula_data)
        self.assertFalse(default_state.analytical_sql)
        self.assertFalse(default_state.internal_names)
        self.assertFalse(default_state.allow_visible_shared_strings)

        try:
            tk_root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        tk_root.withdraw()
        try:
            app = ExcelLensApp(tk_root, initial_lang="en")
            with TemporaryDirectory(dir=Path.cwd()) as d:
                arch_path = Path(d) / "arch_formulas.xlsx"
                write_architecture_sample(arch_path, formula_cells=True)
                with arch_path.open("rb") as stream:
                    app._last_result = analyze(stream, Policy("architecture"), Limits())

            # prepare_clean_export selects clean regions & mode=export ONLY; never enables data/formula/analytical SQL
            app.apply_action("prepare_clean_export")
            self.assertEqual(app.state.mode, "export")
            self.assertTrue(app.state.regions)
            self.assertFalse(app.state.allow_data_export)
            self.assertFalse(app.state.allow_formula_data)
            self.assertFalse(app.state.analytical_sql)

            # enable_visible_shared_strings in metadata/structure must NOT escalate mode or flag
            for restricted_mode in ("metadata", "structure"):
                app.set_mode(restricted_mode)
                app.var_visible_sst.set(False)
                app.state.allow_visible_shared_strings = False
                app.apply_action("enable_visible_shared_strings")
                self.assertEqual(app.state.mode, restricted_mode)
                self.assertFalse(app.state.allow_visible_shared_strings)
                app.apply_action("enable_data_export")
                self.assertFalse(app.state.allow_data_export)
                app.apply_action("enable_formula_data")
                self.assertFalse(app.state.allow_formula_data)

            # In export mode, approving data export must NOT approve formula or analytical SQL
            app.set_mode("export")
            app.apply_action("enable_data_export")
            self.assertTrue(app.state.allow_data_export)
            self.assertFalse(app.state.allow_formula_data)
            self.assertFalse(app.state.analytical_sql)
        finally:
            tk_root.destroy()

    def test_capability_states_taxonomy(self):
        self.assertEqual(
            [s.value for s in ALL_CAPABILITY_STATES],
            ["verified", "sampled", "inferred", "restricted", "unsupported", "failed", "not_evaluated"],
        )
        self.assertEqual(map_legacy_state("exact"), CapabilityState.VERIFIED)
        self.assertEqual(map_legacy_state("sampled"), CapabilityState.SAMPLED)
        self.assertEqual(map_legacy_state("candidate"), CapabilityState.INFERRED)
        self.assertEqual(map_legacy_state("not_available", "restricted"), CapabilityState.RESTRICTED)
        self.assertEqual(map_legacy_state("unresolved", "unsupported_syntax"), CapabilityState.UNSUPPORTED)
        self.assertEqual(map_legacy_state("invalid"), CapabilityState.FAILED)
        self.assertEqual(map_legacy_state("not_available", "absent"), CapabilityState.NOT_EVALUATED)
        entry = CapabilityEntry("workbook_scan", CapabilityState.PARTIAL if hasattr(CapabilityState, "PARTIAL") else CapabilityState.INFERRED, "Workbook", "partial")
        self.assertEqual(entry.to_dict()["state"], "inferred")
