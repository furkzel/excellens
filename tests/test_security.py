import io
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
import warnings
from zipfile import ZipFile, ZIP_DEFLATED

from src.models import Limits
from src.security import AuditError, DefusedXMLParser, Package, digest, local_path, resolve_target


def bundle(pairs):
    archive = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
            for name, value in pairs:
                zip_file.writestr(name, value)
    return archive


class PackageTests(TestCase):
    def test_bad_zip_and_ole_container(self):
        for raw, code in ((b"bad", "bad_zip"),
                          (bytes.fromhex("d0cf11e0a1b11ae1"), "encrypted_or_legacy")):
            with self.assertRaisesRegex(AuditError, code):
                Package(io.BytesIO(raw), Limits())

    def test_traversal_and_duplicate(self):
        for pairs, code in (
            ([("../path", b"x")], "zip_path"),
            ([("A", b"a"), ("A", b"b")], "zip_duplicate"),
            ([("A", b"a"), ("a", b"b")], "zip_duplicate"),
            ([("A", b"a"), ("a/b", b"b")], "zip_path"),
        ):
            with self.assertRaisesRegex(AuditError, code):
                Package(bundle(pairs), Limits())

    def test_declared_and_actual_limits(self):
        archive = bundle([("data.xml", b"x" * 70000)])
        with self.assertRaisesRegex(AuditError, "ratio_limit"):
            Package(archive, replace(Limits(), ratio=10))
        with self.assertRaisesRegex(AuditError, "expansion_limit"):
            Package(archive, replace(Limits(), part_bytes=100))
        with self.assertRaisesRegex(AuditError, "directory_limit"):
            Package(archive, replace(Limits(), entries=0))
        with Package(archive, replace(Limits(), ratio=1000, read_bytes=5)) as package:
            with self.assertRaisesRegex(AuditError, "read_limit"):
                with package.open("data.xml") as stream:
                    stream.read()

    def test_relationship_targets(self):
        self.assertEqual(resolve_target("office/book.xml", "../data/x%20y.xml"), "data/x y.xml")
        for target in ("../../escape", "https://example.invalid/x", "//host/x", "../%2fescape"):
            with self.subTest(target=target), self.assertRaisesRegex(AuditError, "relationship_path|zip_path"):
                resolve_target("office/book.xml", target)

    def test_parent_reparse_rejected_before_touching_descendant(self):
        unsafe_parent = Path.cwd() / "synthetic-junction"
        child = unsafe_parent / "later.xlsx"
        seen = []
        def pretend(path):
            seen.append(path)
            return SimpleNamespace(st_mode=0, st_file_attributes=0x400 if path == unsafe_parent else 0)
        with patch.object(Path, "lstat", pretend):
            with self.assertRaisesRegex(AuditError, "local_required"):
                local_path(child)
        self.assertIn(unsafe_parent, seen)
        self.assertNotIn(child, seen)

    def test_symlink_like_zip_member_rejected(self):
        from zipfile import ZipInfo
        item = ZipInfo("data.xml")
        item.create_system = 3
        item.external_attr = 0o120777 << 16
        with self.assertRaisesRegex(AuditError, "zip_entry"):
            Package(bundle([(item, b"file.xml")]), Limits())

    def test_digest_returns_source_to_start(self):
        source = io.BytesIO(b"synthetic")
        value = digest(source, 1024)
        self.assertEqual(source.tell(), 0)
        self.assertEqual(digest(source, 1024), value)
        source.write(b"changed")
        self.assertNotEqual(digest(source, 1024), value)

    @skipUnless(DefusedXMLParser is not None, "requires defusedxml")
    def test_defused_dtd_and_xml_limits(self):
        for data, code in (
            (b"<!DOCTYPE root><root/>", "xml_forbidden"),
            (b"<!DOCTYPE root [<!ENTITY test 'synthetic'>]><root>&test;</root>", "xml_forbidden"),
            (b"<root><a><b><c/></b></a></root>", "xml_limit"),
            (b"<root><a>" + b"x" * 24 + b"</a></root>", "xml_record_limit"),
        ):
            with self.subTest(code=code):
                with Package(bundle([("data.xml", data)]), replace(Limits(), xml_depth=3, record_chars=20)) as package:
                    with self.assertRaisesRegex(AuditError, code):
                        list(package.records("data.xml", {"root"}, {("a",)}))

    @skipUnless(DefusedXMLParser is not None, "requires defusedxml")
    def test_xml_distinct_name_budget(self):
        archive = bundle([("data.xml", b"<root><a/><b/><c/><d/></root>")])
        with Package(archive, replace(Limits(), xml_names=3)) as package:
            with self.assertRaisesRegex(AuditError, "xml_limit"):
                list(package.records("data.xml", {"root"}))
