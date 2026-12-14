"""Interface v1 vectors against the Python reuse control. No native module is exercised."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
from unittest import TestCase

from src.models import Limits
from src.security import AuditError, DefusedXMLParser
from tools.native_core.reference import analyze, error_code
from tools.native_core.vectors import build, cases


class VectorTests(TestCase):
    def setUp(self):
        self.assertIsNotNone(DefusedXMLParser, "defusedxml is required")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def write(self, case):
        path = self.folder / f"{case['id']}.xlsx"
        path.write_bytes(build(case))
        return path

    def case(self, name):
        return next(c for c in cases() if c["id"] == name)

    def test_vectors(self):
        for case in cases():
            with self.subTest(case=case["id"]):
                path = self.write(case)
                limits = replace(Limits(), ratio=100_000, **case.get("limits", {}))
                expect = case["expect"]
                if "error" in expect:
                    with self.assertRaises(AuditError) as caught:
                        analyze(path, limits)
                    self.assertEqual([error_code(caught.exception.code), caught.exception.code], expect["error"])
                    continue
                revision = analyze(path, limits)
                self.assertEqual(set(revision["sheets"]), set(expect["sheets"]))
                for name, wanted in expect["sheets"].items():
                    state, cells = revision["sheets"][name]
                    self.assertEqual(state, wanted["state"], name)
                    self.assertEqual([list(cell) for cell in cells], wanted["cells"], name)
                for text in expect.get("absent_strings", ()):
                    self.assertNotIn(text, json.dumps(revision["sheets"]))

    def test_package_bytes_are_deterministic(self):
        for case in cases():
            self.assertEqual(build(case), build(case))

    def test_dtd_is_policy_error(self):
        case = dict(self.case("typed_values"), id="dtd")
        case["workbook_extra"] = ""
        raw = build({"id": "dtd", "sheets": [{"name": "S", "xml": "<sheetData/>"}]})
        from zipfile import ZipFile
        import io
        source, target = io.BytesIO(raw), io.BytesIO()
        with ZipFile(source) as old, ZipFile(target, "w") as new:
            for info in old.infolist():
                data = old.read(info)
                if info.filename == "xl/worksheets/sheet1.xml":
                    data = b'<!DOCTYPE worksheet [<!ENTITY a "x">]>' + data
                new.writestr(info, data)
        path = self.folder / "dtd.xlsx"
        path.write_bytes(target.getvalue())
        with self.assertRaises(AuditError) as caught:
            analyze(path, replace(Limits(), ratio=100_000))
        self.assertEqual(error_code(caught.exception.code), "POLICY")

    def test_cancel_mid_stream_releases_source(self):
        rows = "".join(f'<row r="{i}"><c r="A{i}"><v>{i}</v></c></row>' for i in range(1, 100_001))
        path = self.write({"id": "cancel", "sheets": [{"name": "S", "xml": f"<sheetData>{rows}</sheetData>"}]})

        class AfterPolls:
            polls = 0

            def is_set(self):
                self.polls += 1
                return self.polls > 30

        cancel = AfterPolls()
        stages = {}
        with self.assertRaisesRegex(AuditError, "cancelled"):
            analyze(path, replace(Limits(), ratio=100_000), cancel=cancel, stages=stages)
        self.assertNotIn("scan", stages)
        self.assertIn("metadata", stages)
        os.remove(path)

    def test_preset_cancel(self):
        event = threading.Event()
        event.set()
        with self.assertRaisesRegex(AuditError, "cancelled"):
            analyze(self.write(self.case("typed_values")), Limits(), cancel=event)

    def test_mutation_before_publication_publishes_nothing(self):
        path = self.write(self.case("typed_values"))

        def mutate():
            with path.open("ab") as handle:
                handle.write(b"x")

        with self.assertRaisesRegex(AuditError, "source_changed"):
            analyze(path, replace(Limits(), ratio=100_000), before_publish=mutate)
