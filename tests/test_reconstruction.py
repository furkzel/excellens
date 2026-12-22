"""Focused acceptance for the Reconstruction Blueprint. All names and values below are synthetic sentinels."""
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import patch
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.explorer import reconstruction
from src.explorer.models import PivotDetail, WorkbookObjectItem
from src.explorer.reconstruction import Budget, export_blueprint
from src.explorer.scanner import discover_workbook_session
from src.explorer.session import WorkbookSession
from src.security import AuditError

SECRETS = (
    "Zephyrine", "Quokkaville", "OrchidLedger", "PlutoniumRate", "Marzipan", "Velociraptor", "Tarragon", "Kumquat",
    "0.187532", "918273645", "00417-ZX", "Saskatoon", "secretfolder", "hush-server", "Bandersnatch", "Jabberwock",
)


def build(folder: Path) -> tuple[Path, Path]:
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.packaging.relationship import Relationship
    from openpyxl.styles import Font
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.workbook.external_link.external import ExternalBook, ExternalLink, ExternalSheetNames
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.worksheet.formula import ArrayFormula
    from openpyxl.worksheet.table import Table

    folder.mkdir()
    prices = Workbook()
    sheet = prices.active
    sheet.title = "Saskatoon Prices"
    sheet.append(["Kumquat Code", "Velociraptor Cost"])
    for code, cost in (("00417-ZX", 11.5), ("00418-ZX", 12.5), ("00419-ZX", 918273645), ("00999-ZX", 14.5)):
        sheet.append([code, cost])
    prices.save(folder / "plain.xlsx")
    # openpyxl cannot write shared formulas, so the related book gets them as XML.
    with zipfile.ZipFile(folder / "plain.xlsx") as plain, zipfile.ZipFile(folder / "Tarragon Prices.xlsx", "w") as out:
        for name in plain.namelist():
            text = plain.read(name)
            if name == "xl/worksheets/sheet1.xml":
                for row in range(2, 6):
                    formula = '<f t="shared" ref="D2:D5" si="0">B2*2</f>' if row == 2 else '<f t="shared" si="0"/>'
                    end = text.index(b"</row>", text.index(f'r="B{row}"'.encode()))
                    text = text[:end] + f'<c r="D{row}">{formula}<v>{row}</v></c>'.encode() + text[end:]
            out.writestr(name, text)
    (folder / "plain.xlsx").unlink()

    book = Workbook()
    data = book.active
    data.title = "OrchidLedger"
    data.append(["Kumquat Code", "Zephyrine City", "Marzipan Units", "Gross", "Region Sum", "Price"])
    rows = (("00417-ZX", "Quokkaville", 5), ("00418-ZX", "Quokkaville", 0), ("00417-ZX", "Zephyrine", 7),
            ("00500-ZX", "Zephyrine", 918273645), ("00419-ZX", "", 9), (None, "Quokkaville", 4))
    for index, (code, city, units) in enumerate(rows, 2):
        data.append([code, city, units, f"=C{index}*0.187532", f"=SUMIF($B$2:$B$7,B{index},$C$2:$C$7)",
                     f"=VLOOKUP(A{index},'[1]Saskatoon Prices'!$A$2:$B$5,2,FALSE)"])
    data["D5"] = 42
    data["H2"] = "#N/A"
    data["H2"].data_type = "e"
    data["H3"] = '=COUNTIF(B2:B7,"Quokkaville")+PlutoniumRate'
    data["H4"] = '=WEBSERVICE("https://hush-server/secretfolder")'
    data["H5"] = "=SUMIFS(C2:C7,A2:A7,Cities!C2,B2:B7,Cities!A2)"
    data["H6"] = "=SUM(H6:H7)"
    data["H7"] = '=IF(C2>=1,"Bandersnatch",0)+Hidden!A1'
    data.merge_cells("J1:K2")
    data.column_dimensions["B"].width = 31
    data["A1"].font = Font(bold=True)
    data["C3"].number_format = '"Jabberwock" 0.00'
    data.add_table(Table(displayName="MarzipanTable", ref="A1:F7"))
    rule = DataValidation(type="list", formula1='"Bandersnatch,Jabberwock"')
    rule.add("B2:B7")
    data.add_data_validation(rule)
    chart = BarChart()
    chart.title = "Velociraptor chart"
    chart.add_data(Reference(data, min_col=3, min_row=1, max_row=7), titles_from_data=True)
    data.add_chart(chart, "M2")

    cities = book.create_sheet("Cities")
    cities.append(["Zephyrine City", "Total", "Code"])
    cities.append(["Quokkaville", "=SUM(MarzipanTable[Marzipan Units])", "00417-ZX"])
    cities.append(["Zephyrine", "=INDEX(OrchidLedger!C$2:C$7,3)", "00500-ZX"])
    cities.append(["Saskatoon", "=OrchidLedger!C2+PlutoniumRate", None])
    cities["F2"] = ArrayFormula("F2:F4", "=LEN(A2:A4)")
    data["I2"] = "=MarzipanTable[[#This Row],[Marzipan Units]]+SUM({5,7})+SUM(OrchidLedger:Cities!C2)"
    hidden = book.create_sheet("Hidden")
    hidden["A1"] = "Jabberwock"
    hidden.sheet_state = "hidden"
    book.defined_names["PlutoniumRate"] = DefinedName("PlutoniumRate", attr_text="Cities!$B$2")
    link = ExternalLink(externalBook=ExternalBook(sheetNames=ExternalSheetNames(["Saskatoon Prices"]), id="rId1"))
    link.file_link = Relationship(type="externalLinkPath", Target="Tarragon%20Prices.xlsx", TargetMode="External", Id="rId1")
    book._external_links.append(link)
    book.save(folder / "Bandersnatch Book.xlsx")
    return folder / "Bandersnatch Book.xlsx", folder / "Tarragon Prices.xlsx"


def unpack(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def lines(members, name):
    return [json.loads(line) for line in members[name].splitlines()]


class BlueprintTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path.cwd(), prefix="blueprint-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.book, self.prices = build(self.folder / "secretfolder")
        self.digests = [sha256(p.read_bytes()).digest() for p in (self.book, self.prices)]
        self.session = WorkbookSession(self.book)
        self.addCleanup(self.session.close)
        discover_workbook_session(self.session)

    def export(self, name="package.zip", **options):
        target = self.folder / name
        return export_blueprint(self.session, self.session.overview, target, **options), target

    def assert_clean(self, members):
        for name, text in members.items():
            self.assertTrue(name.isascii())
            for secret in SECRETS:
                self.assertNotIn(secret.casefold(), (name + text).casefold(), f"{secret} in {name}")
        self.assertNotIn("REDACTED", "".join(members.values()))
        sums = dict(reversed(line.split("  ")) for line in members["validation/SHA256SUMS.txt"].splitlines())
        self.assertEqual(set(sums), set(members) - {"validation/SHA256SUMS.txt"})
        for name, value in sums.items():
            self.assertEqual(sha256(members[name].encode()).hexdigest(), value)
        defined = {book["id"] for book in json.loads(members["architecture/workbooks.json"])["workbooks"]}
        defined |= {sheet["id"] for sheet in json.loads(members["architecture/workbooks.json"])["sheets"]}
        for stub in json.loads(members["architecture/workspace.json"])["unselected_books"]:
            defined |= {stub["id"], *stub["sheets"]}
        for edge in lines(members, "intelligence/dependencies.jsonl"):
            self.assertIn(edge["from_sheet"], defined)
            self.assertIn(edge.get("to_sheet", "WB01"), defined | {None})

    def test_related_workbook_keeps_relationships_and_no_source_text(self):
        result, target = self.export(related=[self.prices])
        members = unpack(target)
        self.assert_clean(members)
        self.assertEqual((result.workbooks, result.unselected, result.unlinked), (2, 0, 0))
        formulas = {f["id"]: f for f in lines(members, "intelligence/formula_patterns.jsonl")}
        shown = {f["expression_at_anchor"] for f in formulas.values()}
        self.assertIn("=VLOOKUP(A2,'[WB02.xlsx]WB02_S01'!$A$2:$B$5,2,FALSE)", shown)
        self.assertIn("=SUMIF($B$2:$B$7,B2,$C$2:$C$7)", shown)
        self.assertIn("=INDEX('WB01_S01'!C$2:C$7,3)", shown)
        self.assertIn("=SUM(WB01_T001[COL_003])", shown)
        self.assertTrue(any(re.fullmatch(
            r"=WB01_T001\[\[#This Row\],\[COL_003\]\]\+SUM\(\{ \{\{LIT\d+\}\},\{\{LIT\d+\}\} \}\)\+SUM\('WB01_S01:WB01_S02'!C2\)",
            text or "") for text in shown), shown)
        array = next(f for f in formulas.values() if f["storage"] == ["array"])
        self.assertEqual((array["array_ranges"], array["expression_at_anchor"]), (["F2:F4"], "=LEN(A2:A4)"))
        self.assertTrue(any(f"{text}".startswith("=COUNTIF(B2:B7,{{KEY:D") for text in shown), shown)
        gross = next(f for f in formulas.values() if (f["expression_at_anchor"] or "").startswith("=C2*{{LIT"))
        self.assertEqual((gross["cells"], gross["exceptions"]), (5, ["D5"]))
        shared = next(f for f in formulas.values() if f["storage"] == ["shared"])
        self.assertEqual((shared["sheet"], shared["ranges"], shared["cells"], shared["cached_results"]),
                         ("WB02_S01", ["D2:D5"], 4, 4))
        limits = Counter(reason for f in formulas.values() for reason in f["limitations"])
        self.assertTrue(limits["unknown_function"] and limits["restricted_sheet"])
        edges = lines(members, "intelligence/dependencies.jsonl")
        self.assertTrue(any(e["kind"] == "circular_reference" for e in edges))

        relations = json.loads(members["synthetic/schema.json"])["relationships"]
        price = next(r for r in relations if any(c and c.startswith("WB02") for c in r["left"] + r["right"])
                     and r["evidence"] == "formula")
        expected = price["expected"]
        self.assertEqual(expected["matched_distinct"], 3)
        self.assertEqual((expected["unmatched_rows"], expected["right_unmatched_rows"]), (1, 2))  # orphan, orphan+blank
        self.assertEqual(expected["cardinality"], "one_to_many")
        self.assertTrue(any(r["composite"] for r in relations))
        code = {}
        for run in lines(members, "synthetic/row_assignments.jsonl"):
            row = run["first_row"]
            for group, count in run["groups"]:
                for _ in range(count):
                    code[(run["column"], row)] = group
                    row += 1
        self.assertEqual(code[("WB01_S01_C001", 2)], code[("WB01_S01_C001", 4)])
        self.assertEqual(code[("WB01_S01_C001", 2)], code[("WB02_S01_C001", 2)])
        self.assertNotEqual(code[("WB01_S01_C001", 2)], code[("WB01_S01_C001", 3)])
        self.assertNotIn(("WB01_S01_C001", 7), code)

        cells = lines(members, "architecture/geometry.jsonl")
        states = {c["state"] for c in cells if c["record"] == "cells"}
        self.assertLessEqual({"zero", "text", "error", "missing_cache", "number"}, states)
        self.assertIn({"record": "merge", "sheet": "WB01_S01", "range": "J1:K2"}, cells)
        self.assertEqual([sha256(p.read_bytes()).digest() for p in (self.book, self.prices)], self.digests)

    def test_root_only_export_describes_a_stub_and_never_replaces_a_file(self):
        result, target = self.export()
        members = unpack(target)
        self.assert_clean(members)
        self.assertEqual((result.coverage_status, result.unselected), ("PARTIAL", 1))
        stub = json.loads(members["architecture/workspace.json"])["unselected_books"]
        self.assertEqual(stub, [{"id": "EXT01", "status": "UNSELECTED", "sheets": ["EXT01_S01"]}])
        before = target.read_bytes()
        with self.assertRaises(AuditError):
            self.export()
        self.assertEqual(target.read_bytes(), before)

    def test_advanced_objects_are_described_without_names_or_code(self):
        objects, pivots, footprints = self.session._object_inventory
        extra = [WorkbookObjectItem(
            object_id=f"X{i}", category=category, name="Jabberwock", sheet_name="Workbook", location_ref="hush-server",
            status=status, evidence_class="observed", detail=detail, metadata=metadata)
            for i, (category, status, detail, metadata) in enumerate((
                ("vba_module", "parsed", "1,204 lines Bandersnatch · event handler", {}),
                ("power_query", "detected_only", "Zephyrine", {}), ("data_model", "unsupported", "Zephyrine", {}),
                ("external_connection", "parsed", "secretfolder", {"type": 5, "refresh_on_load": True})))]
        pivot = PivotDetail(
            pivot_id="P1", name="Kumquat", sheet_name="Cities", sheet_alias="S02", location_ref="F2:H9", cache_id="1",
            source_kind="table", source_sheet=None, source_ref=None, source_table="MarzipanTable",
            row_fields=("Zephyrine City",), value_fields=(("Marzipan Units", "sum"),))
        extra.append(WorkbookObjectItem(
            object_id="P1", category="pivot_table", name="Kumquat", sheet_name="Cities", location_ref="F2:H9",
            status="parsed", evidence_class="observed", detail=""))
        self.session._object_inventory = objects + extra, pivots + [pivot], footprints
        members = unpack(self.export()[1])
        self.assert_clean(members)
        found = {o["category"]: o for o in lines(members, "intelligence/advanced_objects.jsonl")}
        self.assertEqual((found["vba_module"]["size"], found["vba_module"]["event_handler"]), ("1000_to_9999", True))
        self.assertEqual(found["power_query"]["observation"], "DETECTED_ONLY")
        self.assertEqual(found["data_model"]["observation"], "UNSUPPORTED")
        self.assertEqual(found["external_connection"]["connection_type"], "ole_db")
        shown = next(o for o in lines(members, "intelligence/objects.jsonl") if o["category"] == "pivot_table")
        self.assertEqual((shown["source"], shown["rows"], shown["values"]),
                         ("WB01_T001", ["PF_001"], [{"field": "PF_002", "aggregate": "sum"}]))

    def test_python_reader_gives_the_same_description(self):
        native, target = self.export()
        with_native = unpack(target)
        self.session = WorkbookSession(self.book, native_enabled=False)
        self.addCleanup(self.session.close)
        discover_workbook_session(self.session)
        plain = unpack(self.export("python.zip")[1])
        for name in ("architecture/geometry.jsonl", "architecture/workbooks.json", "intelligence/dependencies.jsonl"):
            self.assertEqual(plain[name], with_native[name], name)

    def test_window_creates_a_package_and_reports_once(self):
        import time
        from PySide6.QtWidgets import QApplication, QDialog
        from src.explorer.ui import blueprint_dialog, main_window
        app = QApplication.instance() or QApplication([])
        window = main_window.MainWindow()
        self.addCleanup(window.close)

        def wait(ready):
            deadline = time.monotonic() + 40
            while not ready():
                self.assertLess(time.monotonic(), deadline, window.status_lbl.text())
                app.processEvents()
                time.sleep(0.005)

        def idle():
            return not window._opening and not window._stopping and not window.controller._live_threads

        window.open_input(str(self.book))
        wait(idle)
        button = window.overview_view.blueprint_btn
        self.assertTrue(button.isEnabled())
        target = self.folder / "window.zip"
        shown, failed = [], []
        with patch.object(blueprint_dialog.QFileDialog, "getSaveFileName", return_value=(str(target), "")), \
                patch.object(main_window.BlueprintDialog, "exec",
                             lambda dialog: (dialog._choose_destination(), QDialog.DialogCode(dialog.result()))[1]), \
                patch.object(main_window, "show_blueprint_result", lambda *args: shown.append(args[2])), \
                patch.object(window, "_present_error", failed.append):
            button.click()
            app.processEvents()
            self.assertFalse(button.isEnabled())
            wait(idle)
            self.assertEqual((len(shown), failed), (1, []))
            self.assertTrue(button.isEnabled())
            self.assert_clean(unpack(target))
            before = target.read_bytes()
            with patch.object(blueprint_dialog.QMessageBox, "warning") as warned:
                button.click()
                warned.assert_called_once()
            self.assertEqual(target.read_bytes(), before)
            target.unlink()
            button.click()
            window._cancel_work()
            wait(idle)
            self.assertEqual((len(shown), failed, target.exists()), (1, [], False))

    def test_same_file_name_in_another_folder_is_not_the_linked_workbook(self):
        other = self.folder / "elsewhere"
        other.mkdir()
        copy = other / self.prices.name
        copy.write_bytes(self.prices.read_bytes())
        result, _ = self.export(related=[copy])
        self.assertEqual((result.unselected, result.unlinked), (1, 1))

    def test_cancel_change_and_budget_leave_no_partial_output(self):
        event = threading.Event()

        def stop(stage, _):
            if stage == "bp_stage_formulas":
                event.set()

        with self.assertRaises(AuditError):
            self.export(cancel_event=event, progress_cb=stop)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["secretfolder"])
        result, target = self.export(budget=Budget(geometry_records=5, formula_families=3, key_tokens=4))
        members = unpack(target)
        self.assert_clean(members)
        self.assertTrue(result.limited)
        self.assertIn("BUDGET_LIMITED", members["validation/coverage.json"])
        target.unlink()

        def change(stage, _):
            if stage == "bp_stage_save":
                self.prices.write_bytes(self.prices.read_bytes() + b" ")

        with self.assertRaises(AuditError) as caught:
            self.export(related=[self.prices], progress_cb=change)
        self.assertEqual(caught.exception.code, "source_changed")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["secretfolder"])

    def test_leak_scan_blocks_publication(self):
        original = reconstruction._README
        reconstruction._README = original + "\nVelociraptor Cost\n"
        self.addCleanup(setattr, reconstruction, "_README", original)
        reconstruction._vocabulary()  # The vocabulary is fixed before the simulated defect.
        with self.assertRaises(AuditError) as caught:
            self.export(related=[self.prices])
        self.assertEqual(caught.exception.code, "blueprint_privacy")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["secretfolder"])
