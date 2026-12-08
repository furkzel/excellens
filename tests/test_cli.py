from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from examples.generate_samples import write_sample
from main import main
from check_environment import check
from src.reporter import publish as real_publish
from src.reporter import xlsx_available
from src.security import DefusedXMLParser


def call(argv):
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        status = main(argv)
    return status, output.getvalue(), errors.getvalue()


class CliTests(TestCase):
    def test_invalid_argument_discloses_no_values(self):
        with self.assertRaises(SystemExit) as raised, redirect_stderr(StringIO()) as log:
            main(["--mode", "ELCANARY_UNEXPECTED_VALUE"])
        self.assertEqual(raised.exception.code, 2)
        self.assertNotIn("ELCANARY", log.getvalue())
        status, _, errors = call(["invalid.xls", "--output", "."])
        self.assertEqual(status, 2)
        self.assertNotIn("invalid.xls", errors)

    def test_path_mask_and_probe_cleanup(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            info = check(Path(d))
            self.assertEqual(info["interpreter"], "[masked]")
            self.assertEqual(info["output_write"], "writable")
            self.assertFalse(list(Path(d).iterdir()))

    def test_workflow_prevents_network_and_process_spawn(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            folder = Path(d)
            source = folder / "ELCANARY Çığ.xlsx"
            write_sample(source)
            before = sha256(source.read_bytes()).digest()
            with (patch("socket.socket", side_effect=AssertionError("network")) as sock,
                  patch("urllib.request.urlopen", side_effect=AssertionError("http")) as http,
                  patch("subprocess.Popen", side_effect=AssertionError("process")) as popen):
                status, out, err = call([str(source), "--output", str(folder), "--lang", "en"])
                sock.assert_not_called()
                http.assert_not_called()
                popen.assert_not_called()
            self.assertIn(status, (0, 3))
            self.assertNotIn("ELCANARY", out + err)
            self.assertEqual(len(list(folder.glob("ExcelLens-*/report.html"))), 1)
            self.assertEqual(sha256(source.read_bytes()).digest(), before)

    @skipUnless(DefusedXMLParser is not None and xlsx_available(), "requires defusedxml and openpyxl")
    def test_full_profile_workflow_with_offline_guards(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            source = root / "Synthetic.xlsx"
            write_sample(source, extras=True)
            with (patch("socket.socket", side_effect=AssertionError("socket")) as sock,
                  patch("socket.create_connection", side_effect=AssertionError("connection")) as connection,
                  patch("urllib.request.urlopen", side_effect=AssertionError("http")) as http,
                  patch("subprocess.Popen", side_effect=AssertionError("process")) as popen):
                status, logs, errors = call([str(source), "--mode", "profile", "--format", "both", "--output", d])
                for guard in sock, connection, http, popen:
                    guard.assert_not_called()
            self.assertEqual(status, 3)
            self.assertNotIn("Synthetic.xlsx", logs + errors)
            self.assertEqual(len(list(root.glob("ExcelLens-*/report.*"))), 2)

    def test_source_mutation_blocks_publication_and_cleans(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            source = root / "fixture.xlsx"
            write_sample(source)
            old = source.read_bytes()
            def mutate(output, result, formats, lang, verify):
                def callback():
                    source.write_bytes(old + b"change")
                    verify()
                return real_publish(output, result, formats, lang, callback)
            with patch("main.publish", mutate):
                status, out, _ = call([str(source), "--output", d])
            self.assertEqual(status, 4)
            self.assertFalse(out)
            self.assertEqual(list(root.iterdir()), [source])

    def test_xlsx_without_optional_dependency(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "fixture.xlsx"
            write_sample(source)
            with patch("main.xlsx_available", return_value=False):
                status, _, _ = call([str(source), "--output", d, "--format", "xlsx"])
                self.assertEqual(status, 3)
                self.assertEqual(list(Path(d).iterdir()), [source])
                status, _, _ = call([str(source), "--output", d, "--format", "both"])
            self.assertEqual(status, 3)
            self.assertEqual(len(list(Path(d).glob("ExcelLens-*/report.html"))), 1)

    def test_io_failure_and_interruption(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            source = Path(d) / "fixture.xlsx"
            write_sample(source)
            for exception, expected in ((PermissionError("ELCANARY"), 5), (KeyboardInterrupt(), 130)):
                with patch("src.reporter.write_html", side_effect=exception):
                    status, out, err = call([str(source), "--output", d])
                self.assertEqual(status, expected)
                self.assertNotIn("ELCANARY", out + err)
                self.assertEqual(list(Path(d).iterdir()), [source])
