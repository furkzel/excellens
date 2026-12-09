"""Offline feature and interpreter check, with path masking on by default."""
import argparse
from importlib import metadata, util
import json
import platform
from pathlib import Path
import secrets
import struct
import sys

from src.security import AuditError, local_path

STANDARD = ("zipfile", "xml.etree.ElementTree", "pathlib", "hashlib", "argparse", "collections",
            "statistics", "math", "decimal", "sqlite3", "html", "json", "dataclasses",
            "unittest", "tempfile", "time")
PACKAGES = (
    "defusedxml", "openpyxl", "et_xmlfile", "PySide6-Essentials", "shiboken6", "python-calamine",
    "oletools", "olefile", "sqlglot", "networkx", "duckdb", "polars", "pyarrow", "fastexcel",
)
IMPORT_MAP = {
    "PySide6-Essentials": "PySide6",
    "python-calamine": "python_calamine",
}


def probe_output(directory):
    local_path(directory)
    if not directory.is_dir():
        raise AuditError("output_required", 2)
    probe = directory / (".excel-lens-check-" + secrets.token_hex(12))
    with probe.open("xb") as stream:
        try:
            stream.write(b"ExcelLens output probe")
        finally:
            stream.close()
            probe.unlink()


def installed(name):
    import_name = IMPORT_MAP.get(name, name)
    try:
        return metadata.version(name) if util.find_spec(import_name) else None
    except (ImportError, ValueError):
        return None


def check(directory=None, show_path=False):
    from src import security
    from src.reporter import xlsx_available

    packages = {name: installed(name) for name in PACKAGES}
    output = "skipped"
    if directory is not None:
        try:
            probe_output(directory)
            output = "writable"
        except (OSError, AuditError):
            output = "unavailable"
    secure_xml = security.DefusedXMLParser is not None
    return {
        "python": platform.python_version(), "architecture_bits": struct.calcsize("P") * 8,
        "interpreter": sys.executable if show_path else "[masked]",
        "standard_modules": {name: util.find_spec(name) is not None for name in STANDARD},
        "packages": packages, "output_write": output,
        "features": {"zip_inventory": True, "safe_xml": secure_xml,
                     "html": True, "xlsx": xlsx_available(),
                     "architecture": secure_xml, "canonical_export": secure_xml and util.find_spec("sqlite3") is not None,
                     "vba_static_builtin": True,
                     "vba_optional": bool(packages["oletools"] and packages["olefile"]),
                     "sql_optional": bool(packages["sqlglot"]),
                     "v2_duckdb": bool(packages["duckdb"]),
                     "v2_polars": bool(packages["polars"]),
                     "v2_arrow": bool(packages["pyarrow"]),
                     "v2_fast_reader_experimental": bool(packages["fastexcel"]),
                     "explorer_gui": bool(packages["PySide6-Essentials"] and packages["shiboken6"]),
                     "calamine_fast_reader": bool(packages["python-calamine"])},
    }


class EnvironmentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "Geçersiz seçenek. --help ile desteklenen seçenekleri görüntüleyin.\n")


def main(argv=None):
    parser = EnvironmentParser(prog="check_environment.py", description="Çevrimdışı ortam denetimi")
    parser.add_argument("--output", type=Path, help="Kurumca onaylanmış mevcut çıktı dizini")
    parser.add_argument("--show-path", action="store_true", help="Yorumlayıcı yolunu yerel ekranda göster")
    args = parser.parse_args(argv)
    try:
        status = check(args.output, args.show_path)
        print(json.dumps(status, ensure_ascii=False, indent=2))
        if status["output_write"] == "unavailable":
            return 5
        return 0 if status["features"]["safe_xml"] else 3
    except KeyboardInterrupt:
        print("Ortam denetimi kesildi.", file=sys.stderr)
        return 130

def configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

if __name__ == "__main__":
    configure_stdio()
    raise SystemExit(main())
