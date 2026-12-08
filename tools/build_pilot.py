"""Build and verify the allowlisted workplace archive including pinned wheels."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
BASENAME = "ExcelLens-1.0.0-Stable-Windows.zip"
V1 = "ExcelLens-V1.0.0-Workplace-Pilot.zip"
V2 = "ExcelLens-V2.0.0-Workplace-Pilot.zip"
V1_SHA256 = "ef0d8d9275188109b096c92609923c1a8319df03fbccd2ffcc74ad2e7cf1ab60"
MANIFEST = "MANIFEST.sha256"
FILES = (
    "main.py", "Run.cmd", "ExcelLens.cmd", "check_environment.py", "LICENSE", "pyproject.toml",
    "requirements.txt", "requirements-optional.txt", "requirements-sql.txt",
    "README.md", "CHANGELOG.md", ".gitignore",
    "src/__init__.py", "src/models.py", "src/security.py", "src/extractor.py",
    "src/formulas.py", "src/profiling.py", "src/analyzer.py", "src/reporter.py",
    "src/intelligence.py", "src/optimizer.py", "src/exporter.py", "src/vba_reader.py",
    "src/guidance.py", "src/gui.py",
    "examples/generate_samples.py", "tests/test_extraction.py", "tests/test_analysis.py",
    "tests/test_security.py", "tests/test_reporting.py", "tests/test_cli.py",
    "tests/test_architecture.py", "tests/test_export.py",
    "tests/test_fr01_math_oracles.py", "tests/test_fr03_analytical_sql.py",
    "tests/test_fr04_transformations.py", "tests/test_fr05_coverage_lineage.py",
    "tests/test_fr06_security_privacy.py", "tests/test_fr08_vba_sql.py",
    "tests/test_fr10_terminology_reporting.py", "tests/test_v21_hardening.py",
    "tests/test_gui_and_guidance.py",
    "docs/USER_GUIDE.md", "docs/METHODOLOGY.md", "docs/MAINTENANCE.md", "docs/VERIFICATION.md",
    "docs/DEPENDENCIES.md", "docs/PERFORMANCE.json",
    "docs/FINAL_REVIEW_REPORT.md", "docs/FINAL_REVIEW_EVIDENCE.json",
    "tools/benchmark.py", "tools/build_pilot.py", "tools/measure.py", "tools/scale.py", "wheelhouse/SHA256SUMS.txt",
    "wheelhouse/defusedxml-0.7.1-py2.py3-none-any.whl",
    "wheelhouse/et_xmlfile-2.0.0-py3-none-any.whl",
    "wheelhouse/openpyxl-3.1.5-py2.py3-none-any.whl",
    "wheelhouse/sqlglot-27.0.0-py3-none-any.whl",
)


def hashes(contents):
    return {name: sha256(data).hexdigest() for name, data in contents.items()}


def manifest(entries):
    return "".join(f"{checksum}  {name}\n" for name, checksum in sorted(entries.items())).encode("ascii")


def verify_wheels(contents, entries):
    expected = {name.removeprefix("wheelhouse/"): checksum for name, checksum in entries.items()
                if name.startswith("wheelhouse/") and name.endswith(".whl")}
    if len(expected) != 4 or contents["wheelhouse/SHA256SUMS.txt"] != manifest(expected):
        raise ValueError("Wheel SHA-256 mismatch")


def verify(path):
    if path.name == V1:
        checksum = sha256(path.read_bytes()).hexdigest()
        if checksum != V1_SHA256:
            raise ValueError("Preserved V1 SHA-256 mismatch")
        return checksum
    with ZipFile(path, "r") as archive:
        names = archive.namelist()
        if len(names) != len(FILES) + 1 or set(names) != {*FILES, MANIFEST} or archive.testzip() is not None:
            raise ValueError("Unexpected ZIP membership or bad CRC")
        contents = {name: archive.read(name) for name in FILES}
        entries = hashes(contents)
        if archive.read(MANIFEST) != manifest(entries):
            raise ValueError("Content manifest mismatch")
        verify_wheels(contents, entries)
    return sha256(path.read_bytes()).hexdigest()


def build():
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    if BASENAME in (V1, V2):
        raise ValueError("Refusing to overwrite preserved V1 or V2 pilot archive")
    contents = {name: (ROOT / name).read_bytes() for name in FILES}
    entries = hashes(contents)
    verify_wheels(contents, entries)
    contents[MANIFEST] = manifest(entries)
    with TemporaryDirectory(dir=output, prefix=".pilot-") as stage:
        archive_path = Path(stage) / BASENAME
        with ZipFile(archive_path, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(contents.items()):
                item = ZipInfo(name, (2025, 1, 1, 0, 0, 0))
                item.compress_type = ZIP_DEFLATED
                item.external_attr = 0o100644 << 16
                archive.writestr(item, data, compresslevel=9)
        checksum = verify(archive_path)
        sidecar = archive_path.with_suffix(".zip.sha256")
        sidecar.write_bytes(f"{checksum}  {BASENAME}\n".encode("ascii"))
        final = output / BASENAME
        os.replace(archive_path, final)
        os.replace(sidecar, final.with_suffix(".zip.sha256"))
    return final


def main():
    parser = argparse.ArgumentParser(description="ExcelLens pilot ZIP üretimi ve doğrulaması")
    parser.add_argument("--verify", type=Path, help="Var olan pilot arşivini doğrula")
    args = parser.parse_args()
    path = args.verify or build()
    checksum = verify(path)
    sidecar = path.with_suffix(".zip.sha256")
    if sidecar.is_file() and sidecar.read_text(encoding="ascii").split()[0] != checksum:
        raise ValueError("External ZIP SHA-256 mismatch")
    print(f"{checksum}  {path.name}")


if __name__ == "__main__":
    main()
