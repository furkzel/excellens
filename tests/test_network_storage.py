"""Role-aware storage checks. The share is SIMULATED on a local folder: this is not SMB acceptance."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from unittest import TestCase, skipUnless
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src import storage
from src.explorer.diagnostics import _clean_raw_input, classify_runtime_error, resolve_workbook_path
from src.explorer.export import ExtractionTarget, export_selected_data
from src.explorer.export_modes import export_canonical, export_insights
from src.explorer.resources import _validate_temp_root
from src.explorer.session import WorkbookSession
from src.security import AuditError, local_path

DISCONNECTED = OSError(22, "synthetic", None, 64)


def write_book(path, rows=6):
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["Id", "Amount"])
    for index in range(rows):
        sheet.append([index + 1, (index + 1) * 10])
    sheet["D2"] = "=SUM(B2:B7)"
    book.save(path)
    book.close()


@skipUnless(os.name == "nt", "Windows storage policy")
class PathPolicyTests(TestCase):
    def test_classification_does_not_contact_a_server(self):
        for text in (r"\\server\share\Book.xlsx", "//server/share/Book.xlsx", r"\\?\UNC\server\share\Book.xlsx"):
            self.assertTrue(storage.is_network(Path(text)), text)
        for text in (r"C:\Work\Book.xlsx", r"\\?\C:\Work\Book.xlsx", r"\\.\PhysicalDrive0", r"\\?\GLOBALROOT\x"):
            self.assertFalse(storage.is_network(Path(text)), text)
        with patch.object(storage.ctypes.windll.kernel32, "GetDriveTypeW", return_value=4):
            self.assertTrue(storage.is_network(Path(r"S:\Team\Book.xlsx")))

    def test_disallowed_kinds_are_rejected_before_any_access(self):
        blocked = (
            r"\\server\pipe\Book.xlsx", r"\\server\IPC$\Book.xlsx", r"\\server@SSL\DavWWWRoot\Book.xlsx",
            r"\\server\DavWWWRoot\Book.xlsx", r"\\server\share\Book.xlsx:stream.xlsx",
        )
        with patch.object(storage, "_remote_protocol", side_effect=AssertionError("contacted")), \
                patch.object(Path, "lstat", side_effect=AssertionError("contacted")):
            for text in blocked:
                path, err = resolve_workbook_path(text)
                self.assertIsNone(path)
                self.assertEqual(err.code, "unsupported_storage", text)
        for text in (r"\\.\C:\Book.xlsx", r"\\?\GLOBALROOT\Device\Mup\server\share\Book.xlsx"):
            self.assertIsNotNone(resolve_workbook_path(text)[1], text)

    def test_runtime_state_stays_strictly_local(self):
        for text in (r"\\server\share\cache", r"\\?\UNC\server\share\cache"):
            with self.assertRaises(AuditError):
                local_path(Path(text))
            with self.assertRaises(AuditError):
                _validate_temp_root(Path(text))

    def test_real_handle_query_reports_no_protocol_for_local_storage(self):
        self.assertIsNone(storage._remote_protocol(Path(__file__)))
        self.assertEqual(storage.ctypes.sizeof(storage._RemoteProtocol), 116)
        with self.assertRaises(FileNotFoundError):
            storage._remote_protocol(Path(__file__).with_name("missing-file"))

    def test_input_forms(self):
        from PySide6.QtCore import QUrl
        expected = Path(r"\\server\Team Share\Şube\Book.xlsx")
        for raw in (
            QUrl.fromLocalFile(str(expected)), f'"{expected}"', f"& '{expected}'",
            "file://server/Team%20Share/%C5%9Eube/Book.xlsx",
        ):
            self.assertEqual(Path(_clean_raw_input(raw)), expected, raw)

    def test_os_errors_stay_distinct_and_hide_the_address(self):
        cases = {53: "network_unavailable", 64: "network_unavailable", 67: "network_unavailable",
                 5: "access_denied", 1326: "access_denied", 32: "sharing_violation", 2: "missing_file"}
        for winerror, code in cases.items():
            for lang in ("en", "tr"):
                err = classify_runtime_error(OSError(22, "x", r"\\secret\share\Book.xlsx", winerror), lang)
                self.assertEqual(err.code, code, winerror)
                self.assertNotIn("secret", str(err))


class SimulatedShare(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path.cwd(), prefix="sim-share-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.share, self.local = root / "share", root / "local"
        self.share.mkdir()
        self.local.mkdir()
        marker = str(self.share).casefold()
        for target in (
            patch.object(storage, "_on_remote_drive", lambda text: str(Path(text).absolute()).casefold().startswith(marker)),
            patch.object(storage, "_remote_protocol", lambda path: os.stat(path) and storage._WNNC_NET_SMB),
            patch.object(storage, "_universal", lambda path: os.path.normpath(str(path)).casefold()),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.book = self.share / "Book.xlsx"
        write_book(self.book)
        self.before = sha256(self.book.read_bytes()).digest()

    def assertSourceUntouched(self):
        self.assertEqual(sha256(self.book.read_bytes()).digest(), self.before)

    def session(self):
        session = WorkbookSession(self.book)
        self.addCleanup(session.request_close)
        return session


@skipUnless(os.name == "nt", "Windows storage policy")
class SourceTests(SimulatedShare):
    def test_resolution_and_access_errors(self):
        self.assertEqual(resolve_workbook_path(f'"{self.book}"'), (self.book, None))
        self.assertEqual(resolve_workbook_path(self.share / "No.xlsx")[1].code, "missing_file")
        self.assertEqual(resolve_workbook_path(self.share)[1].code, "unsupported_format")
        with patch.object(storage, "_remote_protocol", return_value=0x002E0000):  # WebDAV redirector
            self.assertEqual(resolve_workbook_path(self.book)[1].code, "unsupported_storage")
        with patch.object(storage, "_remote_protocol", side_effect=DISCONNECTED):
            self.assertEqual(resolve_workbook_path(self.book)[1].code, "network_unavailable")

    def test_real_exclusive_lock_is_reported(self):
        from ctypes import WinDLL, wintypes
        kernel = WinDLL("kernel32")
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateFileW(str(self.book), 0x80000000, 0, None, 3, 0, None)
        try:
            self.assertEqual(resolve_workbook_path(self.book)[1].code, "sharing_violation")
        finally:
            kernel.CloseHandle(handle)

    def test_disconnect_is_not_reported_as_change_and_change_invalidates(self):
        session = self.session()
        self.assertTrue(session.remote)
        with patch.object(Path, "stat", side_effect=DISCONNECTED):
            with self.assertRaisesRegex(AuditError, "network_unavailable"):
                session.verify_source_unchanged()
        session.verify_source_unchanged()
        write_book(self.book, rows=9)
        for _ in range(2):
            with self.assertRaisesRegex(AuditError, "source_changed"):
                session.verify_source_unchanged()


@skipUnless(os.name == "nt", "Windows storage policy")
class OutputTests(SimulatedShare):
    def export(self, destination, fmt="csv", **options):
        overview = self.session().overview
        return export_selected_data(
            self.book, overview, [ExtractionTarget(overview.sheets[0])], fmt, destination, **options)

    def leftovers(self):
        return [p.name for p in self.share.rglob("*") if ".excel" in p.name]

    def test_new_outputs_match_local_exports(self):
        out = self.share / "out"
        self.assertEqual(self.export(out), out)
        self.export(self.local / "out")
        for item in (self.local / "out").iterdir():
            self.assertEqual((out / item.name).read_bytes(), item.read_bytes())
        self.assertEqual(self.export(self.share / "x.sqlite", "sqlite"), self.share / "x.sqlite")
        session = self.session()
        result = export_canonical(session, session.overview, session.overview.sheets, "csv", out)
        self.assertTrue(result.output_path.is_file() and result.companion_paths[0].is_file())
        self.assertEqual(result.output_path.parent, out)
        self.assertEqual(self.leftovers(), [])
        self.assertSourceUntouched()

    def test_existing_and_source_destinations_are_refused_even_with_overwrite(self):
        target = self.share / "x.sqlite"
        target.write_bytes(b"another user")
        with self.assertRaisesRegex(AuditError, "network_output_exists"):
            self.export(target, "sqlite", allow_overwrite=True)
        with self.assertRaisesRegex(AuditError, "output_collision"):
            self.export(self.book, "sqlite", allow_overwrite=True)
        self.assertEqual(target.read_bytes(), b"another user")
        self.assertEqual(self.leftovers(), [])
        self.assertSourceUntouched()

    def test_local_alias_of_a_network_source_fails_closed(self):
        alias = self.local / "Book.xlsx"
        alias.write_bytes(self.book.read_bytes())
        info = self.book.stat()
        os.utime(alias, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertTrue(storage.may_alias(self.book, alias))
        self.assertFalse(storage.may_alias(self.book, self.local / "new.sqlite"))

    def publish_pair(self, rename):
        files = []
        for name in ("a.csv", "b.csv"):
            (self.local / name).write_text(name)
            files.append((self.local / name, self.share / name))
        with patch.object(storage.os, "rename", rename):
            storage.publish_new(files)

    def test_failure_at_publication_withdraws_only_own_files(self):
        real = os.rename

        def raced(source, target):
            if Path(target).name == "b.csv":
                Path(target).write_text("another user")
            real(source, target)

        with self.assertRaisesRegex(AuditError, "network_output_exists"):
            self.publish_pair(raced)
        self.assertFalse((self.share / "a.csv").exists())
        self.assertEqual((self.share / "b.csv").read_text(), "another user")
        self.assertEqual(self.leftovers(), [])

    def test_lost_connection_during_publication_is_uncertain(self):
        def lost(source, target):
            raise DISCONNECTED

        with patch.object(Path, "unlink", side_effect=DISCONNECTED):
            with self.assertRaisesRegex(AuditError, "output_uncertain"):
                self.publish_pair(lost)

    def test_cancelled_export_leaves_nothing(self):
        event = threading.Event()
        real = storage._copy_new

        def cancel(*args):
            event.set()
            return real(*args)

        with patch.object(storage, "_copy_new", cancel):
            with self.assertRaisesRegex(AuditError, "cancelled"):
                self.export(self.share / "x.sqlite", "sqlite", cancel_event=event)
        self.assertEqual([p.name for p in self.share.iterdir()], ["Book.xlsx"])

    def test_insights_and_cli_report(self):
        from main import main
        export_insights(self.session().overview, None, None, None, "json", self.share / "i.json")
        self.assertTrue((self.share / "i.json").is_file())
        out = self.share / "reports"
        out.mkdir()
        for mode in (["--mode", "metadata"], ["--mode", "export", "--allow-data-export"]):
            log = StringIO()
            with redirect_stdout(log), redirect_stderr(log):
                status = main([str(self.book), "--output", str(out), "--lang", "en", *mode])
            self.assertIn(status, (0, 3), log.getvalue())
        self.assertEqual(len(list(out.glob("ExcelLens-*/report.html"))), 2)
        self.assertEqual(self.leftovers(), [])
        self.assertSourceUntouched()


@skipUnless(os.name == "nt", "Windows storage policy")
class WindowTests(SimulatedShare):
    def setUp(self):
        super().setUp()
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        from src.explorer.ui.main_window import MainWindow
        self.window = MainWindow()
        self.addCleanup(self.window.close)

    def wait(self, ready, seconds=40):
        deadline = time.monotonic() + seconds
        while not ready():
            self.assertLess(time.monotonic(), deadline, self.window.status_lbl.text())
            self.app.processEvents()
            time.sleep(0.005)

    def idle(self):
        return not self.window._opening and not self.window._stopping and not self.window.controller._live_threads

    def test_open_probe_error_cancel_and_change(self):
        from src.explorer.ui import main_window
        from src.explorer import worker
        window, threads = self.window, []
        real = worker.resolve_workbook_path

        def probe(*args, **kwargs):
            threads.append(threading.current_thread())
            return real(*args, **kwargs)

        with patch.object(worker, "resolve_workbook_path", probe), \
                patch.object(main_window, "resolve_workbook_path", side_effect=AssertionError("GUI thread")):
            window.open_input(f'"{self.book}"')
            self.assertTrue(window._opening)
            self.wait(self.idle)
            self.assertIsNotNone(window._overview)
            self.assertIsNot(threads[0], threading.main_thread())
            self.assertEqual(window.tabs.count(), 5)
            self.assertEqual(window.main_stack.currentIndex(), 1)

            # A failed second selection reports its error and keeps the open workbook.
            overview = window._overview
            with patch.object(main_window.QMessageBox, "warning") as warned:
                window.open_input(str(self.share / "No.xlsx"))
                self.wait(self.idle)
            warned.assert_called_once()
            self.assertIs(window._overview, overview)
            self.assertEqual(window.main_stack.currentIndex(), 1)

        # Cancelling a blocked probe is honest: it finishes when Windows returns, and its result is ignored.
        release = threading.Event()

        def blocked(*args, **kwargs):
            release.wait(20)
            return real(*args, **kwargs)

        with patch.object(worker, "resolve_workbook_path", blocked):
            window.open_input(str(self.book))
            self.wait(lambda: window.controller._live_threads)
            window._cancel_work()
            self.assertTrue(window._stopping)
            release.set()
            self.wait(self.idle)
        self.assertIs(window._overview, overview)
        self.assertEqual(window.main_stack.currentIndex(), 1)

        # A replaced source clears the stale workbook on the next request.
        write_book(self.book, rows=9)
        sheet = window._active_sheet
        window.controller.load_sheet_page(self.book, overview, sheet, 0, True, None, "en")
        self.wait(lambda: window._overview is None)
        self.assertEqual(window.main_stack.currentIndex(), 0)
        self.wait(self.idle)
