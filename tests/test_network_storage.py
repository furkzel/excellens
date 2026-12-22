"""Role-aware storage checks. The share is SIMULATED on a local folder: this is not SMB acceptance."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import BufferedReader, FileIO, StringIO
import os
import random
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
from src.explorer.resources import ResourceConfig, ResourceManager, _validate_temp_root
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


class CountingShare:
    """Count raw reads of one source file and optionally run a hook before each of them."""

    def __init__(self, book, hook=None):
        self.calls = self.bytes = self.opens = 0
        owner, real = self, Path.open

        class Raw(FileIO):
            def readinto(self, buffer):
                if hook:
                    hook(owner)
                count = super().readinto(buffer)
                owner.calls += 1
                owner.bytes += count or 0
                return count

            def read(self, amount=-1):
                if hook:
                    hook(owner)
                data = super().read(amount)
                owner.calls += 1
                owner.bytes += len(data)
                return data

        def opened(path, mode="r", buffering=-1, *args, **kwargs):
            if path != book or mode != "rb":
                return real(path, mode, buffering, *args, **kwargs)
            owner.opens += 1
            raw = Raw(str(path), "rb")
            return raw if buffering == 0 else BufferedReader(raw)

        self.patch = patch.object(Path, "open", opened)

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()


def reserved(resources):
    return resources._native_reserved_bytes, resources._snapshot_bytes, resources._transport_bytes, resources._workers


def content(session):
    return [[(cell.coord, cell.display) for cell in row]
            for row in session.read_sheet_page(session.overview.sheets[0]).rows]


@skipUnless(os.name == "nt", "Windows storage policy")
class SourceStreamTests(SimulatedShare):
    def stream(self, resources, size=3_000_000):
        from src.storage import SourceStats, SourceStream
        path = self.share / "raw.bin"
        data = random.Random(4).randbytes(size)
        path.write_bytes(data)
        raw = path.open("rb", buffering=0)
        self.addCleanup(raw.close)
        return SourceStream(raw, size, resources, SourceStats()), data, path

    def test_memory_released_and_direct_reads_are_identical(self):
        resources = ResourceManager()
        for direct in (False, True):
            allowed = (lambda size: False) if direct else resources.reserve_transport
            with patch.object(resources, "reserve_transport", allowed):
                stream, data, _ = self.stream(resources)
                seen = []
                self.assertEqual(stream.load(lambda: None, lambda done, total: seen.append(done)), sha256(data).digest())
            self.assertEqual(seen, [1 << 20, 2 << 20, 3_000_000])
            self.assertEqual(resources._transport_bytes, (2 << 20) + (0 if direct else len(data)))
            choose = random.Random(1)
            for turn in range(400):
                if turn == 200:
                    self.assertEqual(resources.reclaim(), 0 if direct else len(data))
                    self.assertEqual(resources.reclaim(), 0)
                start, amount = choose.randrange(len(data) + 10), choose.choice((1, 4096, 65536, 600_000))
                stream.seek(start)
                self.assertEqual(stream.read(amount), data[start:start + amount])
            stream.seek(-22, 2)
            self.assertEqual(stream.read(), data[-22:])
            stream.close()
            stream.close()
            self.assertEqual(resources._transport_bytes, 0)

    def test_truncated_source_and_cancel_release_the_buffer(self):
        resources = ResourceManager()
        stream, data, path = self.stream(resources)
        with path.open("r+b") as shorter:
            shorter.truncate(2_000_000)
        with self.assertRaisesRegex(AuditError, "source_changed"):
            stream.load(lambda: None, lambda *_: None)
        stream.close()
        self.assertEqual(reserved(resources), (0, 0, 0, 0))

    def test_buffer_is_optional_and_yields_to_required_memory(self):
        resources = ResourceManager()
        with patch.object(resources, "available_bytes", lambda: 40 << 20):
            self.assertFalse(resources.reserve_transport(11 << 20))
            self.assertTrue(resources.reserve_transport(10 << 20))
        resources.adjust_usage("transport", -(10 << 20))
        stream, data, _ = self.stream(resources)
        stream.load(lambda: None, lambda *_: None)
        with patch.object(resources, "available_bytes", lambda: 0 if stream._data else 2_000_000):
            resources.adjust_usage("memory", 1_000_000)
            self.assertIsNone(stream._data)
            with self.assertRaises(AuditError) as caught:
                resources.adjust_usage("memory", 5_000_000)
        report = classify_runtime_error(caught.exception)
        self.assertEqual(report.code, "memory_limit")
        self.assertIn("operation=native_engine", report.sanitized_details)
        self.assertIn("budget_mib=", report.sanitized_details)
        self.assertEqual(resources._native_reserved_bytes, 1_000_000)
        stream.close()


@skipUnless(os.name == "nt", "Windows storage policy")
class SourceReadTests(SimulatedShare):
    def setUp(self):
        super().setUp()
        write_book(self.book, rows=4000)
        self.before = sha256(self.book.read_bytes()).digest()
        self.size = self.book.stat().st_size
        self.resources = ResourceManager()

    def opened(self, path=None, **options):
        session = WorkbookSession(path or self.book, resource_manager=self.resources, **options)
        self.addCleanup(session.close)
        return session

    def test_buffered_and_direct_sessions_match_local(self):
        copy = self.local / "Copy.xlsx"
        copy.write_bytes(self.book.read_bytes())
        local = self.opened(copy)
        expected = content(local)
        self.assertEqual(local.io_stats.mode, "direct")
        local.close()
        for direct in (False, True):
            allowed = (lambda size: False) if direct else self.resources.reserve_transport
            with CountingShare(self.book) as share, patch.object(self.resources, "reserve_transport", allowed):
                session = self.opened()
                self.assertEqual(content(session), expected)
            self.assertEqual(session.io_stats.mode, "direct" if direct else "memory")
            self.assertLessEqual(share.bytes, (3 if direct else 2) * self.size)
            self.assertLess(share.calls, 20)
            self.assertEqual(session.io_stats.digests, 2)  # a standalone session verifies itself
            session.close()
            self.assertEqual(reserved(self.resources), (0, 0, 0, 0))
        self.assertSourceUntouched()

    def test_change_is_refused_by_the_live_digest(self):
        session = self.opened(defer_final_digest=True)
        self.assertEqual(session.io_stats.digests, 1)
        info = self.book.stat()
        with self.book.open("r+b") as changed:  # same size and time, different content
            changed.seek(self.size // 2)
            byte = changed.read(1)
            changed.seek(self.size // 2)
            changed.write(bytes([byte[0] ^ 1]))
        os.utime(self.book, ns=(info.st_atime_ns, info.st_mtime_ns))
        session.verify_source_unchanged(force=True)
        with self.assertRaisesRegex(AuditError, "source_changed"):
            session.verify_digest()
        session.close()
        self.assertEqual(reserved(self.resources), (0, 0, 0, 0))

    def test_disconnect_while_reading_and_while_scanning(self):
        for direct, lost_at in ((False, 0), (True, 2)):
            def lose(share):
                if share.calls >= lost_at:
                    raise DISCONNECTED

            with patch.object(self.resources, "reserve_transport", lambda size: not direct), \
                    patch.object(storage.SourceStream, "WINDOW", 4096), CountingShare(self.book, lose):
                self.resources._transport_bytes = 0 if direct else self.size
                with self.assertRaises(OSError) as caught:
                    self.opened()
            self.assertEqual(classify_runtime_error(caught.exception).code, "network_unavailable")
            self.assertEqual(reserved(self.resources), (0, 0, 0, 0))

    def test_cancel_while_reading(self):
        event = threading.Event()
        with CountingShare(self.book, lambda share: event.set()):
            with self.assertRaisesRegex(AuditError, "cancelled"):
                self.opened(cancel_event=event)
        self.assertEqual(reserved(self.resources), (0, 0, 0, 0))
        self.assertEqual(self.resources.closing_sessions(), 0)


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

    def open_book(self):
        ready, ended = [], []
        controller = self.window.controller
        controller.workbook_ready.connect(ready.append)
        controller.open_terminal.connect(ended.append)
        self.window.open_input(str(self.book))
        self.wait(self.idle)
        controller.workbook_ready.disconnect(ready.append)
        controller.open_terminal.disconnect(ended.append)
        return ready, ended

    def test_reopening_reads_twice_and_returns_every_reservation(self):
        write_book(self.book, rows=3000)
        size = self.book.stat().st_size
        controller = self.window.controller
        controller.update_resource_config(ResourceConfig(ram_budget_mb=1024))
        details, baseline = [], None
        controller.loading_progress.connect(lambda payload: details.append(payload["detail"]))
        for _ in range(3):
            with CountingShare(self.book) as share:
                ready, ended = self.open_book()
            self.assertEqual((len(ready), ended), (1, ["success"]))
            session = controller.session
            self.assertEqual((session.io_stats.digests, session.io_stats.mode), (2, "released"))
            self.assertLessEqual(share.bytes - 2 * size, min(size, 131072))  # one buffered access probe
            usage = reserved(controller.resources)
            baseline = baseline or usage
            self.assertEqual(usage, baseline)  # nothing is left from the previous workbook
            self.assertEqual(usage[2], storage.SourceStream.WINDOW * storage.SourceStream.SLOTS)
        self.assertTrue(any(text.startswith("Reading workbook") for text in details))
        self.assertTrue(any(text.startswith("Verifying source again") for text in details))
        controller.close_session().wait_disposed(5)
        self.assertEqual(reserved(controller.resources), (0, 0, 0, 0))

    def test_change_during_opening_is_never_ready(self):
        from src.explorer import worker
        real = worker.discover_workbook_session

        def changed(*args, **kwargs):
            result = real(*args, **kwargs)
            write_book(self.book, rows=9)
            return result

        with patch.object(worker, "discover_workbook_session", changed):
            ready, ended = self.open_book()
        self.assertEqual((ready, ended), ([], ["error"]))
        self.assertIsNone(self.window._overview)
        self.assertEqual(self.window.main_stack.currentIndex(), 0)
        self.wait(lambda: reserved(self.window.controller.resources) == (0, 0, 0, 0))

    def test_waiting_text_and_superseded_probe(self):
        view = self.window.loading_view
        view.begin("Book.xlsx")
        view.update_progress({"detail": "Reading", "io": True})
        view._last_progress_ts -= 5
        view._update_elapsed()
        self.assertIn("5 s", view._detail_text)
        view.stop()

        from src.explorer import worker
        release = threading.Event()
        real = worker.resolve_workbook_path

        def blocked(*args, **kwargs):
            release.wait(20)
            return real(*args, **kwargs)

        with patch.object(worker, "resolve_workbook_path", blocked):
            self.window.open_input(str(self.book))
            self.window.controller.cancel_lane("source")
            release.set()
            self.wait(self.idle)
        self.assertEqual(self.window.main_stack.currentIndex(), 0)
        self.assertTrue(self.window.open_btn.isEnabled())
