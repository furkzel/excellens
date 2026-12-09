"""Build and verify the allowlisted workplace archive including manifest-verified wheels."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from tools.wheel_manifest import (
    collect_wheelhouse_from_disk,
    load_manifest,
    parse_sha256sums,
    render_manifest,
    render_sha256sums,
    verify_wheelhouse_contents,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASENAME = "ExcelLens-v3.1.0-Windows.zip"
V1 = "ExcelLens-V1.0.0-Workplace-Pilot.zip"
V2 = "ExcelLens-V2.0.0-Workplace-Pilot.zip"
V1_STABLE = "ExcelLens-1.0.0-Stable-Windows.zip"
V2_STABLE = "ExcelLens-v2.0.0-Windows.zip"
V3_0_STABLE = "ExcelLens-v3.0.0-Windows.zip"
V1_SHA256 = "ef0d8d9275188109b096c92609923c1a8319df03fbccd2ffcc74ad2e7cf1ab60"
V1_STABLE_SHA256 = "37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb"
PRESERVED_ARCHIVES = {
    V1: V1_SHA256,
    V2: None,
    V1_STABLE: V1_STABLE_SHA256,
    V2_STABLE: None,
    V3_0_STABLE: None,
}
EXPLORER_WHEEL_GROUPS = frozenset({"core", "optional", "explorer"})
MANIFEST = "MANIFEST.sha256"
BASE_FILES = (
    "main.py", "Run.cmd", "ExcelLens.cmd", "check_environment.py", "LICENSE", "THIRD_PARTY_NOTICES.txt", "pyproject.toml",
    "requirements.txt", "requirements-optional.txt", "requirements-explorer.txt", "requirements-sql.txt",
    "requirements-v2.txt", "requirements-arrow.txt", "requirements-experimental.txt",
    "README.md", "CHANGELOG.md", ".gitignore", ".gitattributes",
    "src/__init__.py", "src/version.py", "src/models.py", "src/security.py", "src/extractor.py",
    "src/formulas.py", "src/profiling.py", "src/analyzer.py", "src/reporter.py",
    "src/intelligence.py", "src/optimizer.py", "src/exporter.py", "src/vba_reader.py",
    "src/guidance.py", "src/gui.py", "src/capabilities.py", "src/contracts.py",
    "src/explorer/__init__.py", "src/explorer/app.py", "src/explorer/models.py",
    "src/explorer/i18n.py", "src/explorer/diagnostics.py", "src/explorer/reader.py",
    "src/explorer/discovery.py", "src/explorer/intelligence.py", "src/explorer/export.py", "src/explorer/worker.py",
    "src/explorer/ui/__init__.py", "src/explorer/ui/theme.py", "src/explorer/ui/drop_zone.py",
    "src/explorer/ui/overview_view.py", "src/explorer/ui/worksheet_view.py",
    "src/explorer/ui/dependencies_view.py", "src/explorer/ui/findings_view.py",
    "src/explorer/ui/extract_dialog.py", "src/explorer/ui/main_window.py",
    "src/v2/__init__.py", "src/v2/ingest.py", "src/v2/staging.py", "src/v2/duckdb_engine.py",
    "src/v2/polars_engine.py", "src/v2/relational.py", "src/v2/fast_reader.py", "src/v2/exporter.py",
    "src/v2/inventory.py", "src/v2/regions.py", "src/v2/classifier.py", "src/v2/discovery_engine.py",
    "src/v2/lineage.py", "src/v2/schema_advisor.py", "src/v2/model_builder.py", "src/v2/gui_advisor.py",
    "src/v2/partner_contracts.py", "src/v2/column_matcher.py", "src/v2/quality.py", "src/v2/drift.py",
    "src/v2/batch_store.py", "src/v2/batch.py", "src/v2/consolidator.py", "src/v2/batch_reporter.py",
    "src/v2/gui_batch.py", "src/v2/gui_theme.py",
    "examples/generate_samples.py", "examples/generate_r02_fixtures.py", "examples/generate_r03_batch_fixtures.py",
    "tests/test_extraction.py", "tests/test_analysis.py",
    "tests/test_security.py", "tests/test_reporting.py", "tests/test_cli.py",
    "tests/test_architecture.py", "tests/test_export.py",
    "tests/test_fr01_math_oracles.py", "tests/test_fr03_analytical_sql.py",
    "tests/test_fr04_transformations.py", "tests/test_fr05_coverage_lineage.py",
    "tests/test_fr06_security_privacy.py", "tests/test_fr08_vba_sql.py",
    "tests/test_fr10_terminology_reporting.py", "tests/test_v21_hardening.py",
    "tests/test_gui_and_guidance.py", "tests/test_wheel_manifest.py", "tests/test_r00_adversarial.py",
    "tests/test_r01_duckdb_polars.py", "tests/test_r01_staging_export_relational.py",
    "tests/test_r01_cli_gui_cancellation.py",
    "tests/test_r02_inventory_classification_regions.py",
    "tests/test_r02_relational_lineage_advisor.py",
    "tests/test_r02_plan_v2_and_fixtures.py",
    "tests/test_r02_gui_workflow.py",
    "tests/test_r03_r02_integrity_fixes.py",
    "tests/test_r03_contracts_matching_quality_drift.py",
    "tests/test_r03_batch_checkpoints_crash_recovery.py",
    "tests/test_r03_consolidation_and_reporting.py",
    "tests/test_r03_gui_cli_batch.py",
    "tests/test_r04_priority_zero_integrity.py",
    "tests/test_r04_ux_and_packaging.py",
    "docs/USER_GUIDE.md", "docs/METHODOLOGY.md", "docs/MAINTENANCE.md", "docs/VERIFICATION.md",
    "docs/DEPENDENCIES.md", "docs/PERFORMANCE.json",
    "docs/FINAL_REVIEW_REPORT.md", "docs/FINAL_REVIEW_EVIDENCE.json",
    "tools/benchmark.py", "tools/build_pilot.py", "tools/measure.py", "tools/scale.py",
    "tools/wheel_manifest.py",
    "wheelhouse/manifest.json", "wheelhouse/SHA256SUMS.txt",
)


def allowlisted_files(
    root: Path = ROOT,
    wheel_groups: frozenset[str] | None = EXPLORER_WHEEL_GROUPS,
) -> tuple[str, ...]:
    """Build the allowlisted archive file list dynamically from wheelhouse/manifest.json."""
    manifest_data = load_manifest((root / "wheelhouse" / "manifest.json").read_bytes())
    wheel_paths = tuple(
        sorted(
            f"wheelhouse/{entry['filename']}"
            for entry in manifest_data["wheels"]
            if wheel_groups is None or entry["group"] in wheel_groups
        )
    )
    return BASE_FILES + wheel_paths


def hashes(contents: dict[str, bytes]) -> dict[str, str]:
    return {name: sha256(data).hexdigest() for name, data in contents.items()}


def manifest(entries: dict[str, str]) -> bytes:
    return "".join(f"{checksum}  {name}\n" for name, checksum in sorted(entries.items())).encode("ascii")


def verify_wheels(contents: dict[str, bytes], entries: dict[str, str], root: Path | None = ROOT) -> dict:
    """Verify wheelhouse files cryptographically against manifest.json and SHA256SUMS.txt."""
    summary = verify_wheelhouse_contents(contents, root=root)
    for filename, checksum in summary["digests"].items():
        if entries.get(f"wheelhouse/{filename}") != checksum:
            raise ValueError(f"Wheel SHA-256 mismatch in archive entries for {filename}")
    return summary


def verify(path: Path) -> str:
    if path.name == V1:
        checksum = sha256(path.read_bytes()).hexdigest()
        if checksum != V1_SHA256:
            raise ValueError("Preserved V1 SHA-256 mismatch")
        return checksum
    if path.name == V1_STABLE and path.parent.resolve() == (ROOT / "dist").resolve():
        checksum = sha256(path.read_bytes()).hexdigest()
        if checksum != V1_STABLE_SHA256:
            raise ValueError("Preserved v1.0.0 Stable SHA-256 mismatch")
        return checksum
    with ZipFile(path, "r") as archive:
        names = archive.namelist()
        if archive.testzip() is not None or MANIFEST not in names:
            raise ValueError("Unexpected ZIP membership or bad CRC")
        if "wheelhouse/manifest.json" not in names:
            raise ValueError("Missing wheelhouse/manifest.json")
        manifest_data = load_manifest(archive.read("wheelhouse/manifest.json"))
        expected_wheels = tuple(sorted(f"wheelhouse/{e['filename']}" for e in manifest_data["wheels"]))
        expected_files = BASE_FILES + expected_wheels
        if len(names) != len(expected_files) + 1 or set(names) != {*expected_files, MANIFEST}:
            raise ValueError("Unexpected ZIP membership or bad CRC")
        contents = {name: archive.read(name) for name in expected_files}
        entries = hashes(contents)
        if archive.read(MANIFEST) != manifest(entries):
            raise ValueError("Content manifest mismatch")
        verify_wheels(contents, entries, root=None)
    return sha256(path.read_bytes()).hexdigest()


def build(
    output_dir: Path | None = None,
    basename: str = DEFAULT_BASENAME,
    root: Path = ROOT,
    wheel_groups: frozenset[str] | None = EXPLORER_WHEEL_GROUPS,
) -> Path:
    output = (output_dir or (root / "dist")).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if basename in PRESERVED_ARCHIVES and output == (root / "dist").resolve():
        raise ValueError(f"Refusing to overwrite preserved archive {basename}")
    if not basename.endswith(".zip") or "/" in basename or "\\" in basename:
        raise ValueError(f"Invalid archive basename: {basename}")

    files = allowlisted_files(root, wheel_groups=wheel_groups)
    contents = {name: (root / name).read_bytes() for name in files}

    manifest_data = load_manifest(contents["wheelhouse/manifest.json"])
    if wheel_groups is not None:
        manifest_data["wheels"] = [
            entry for entry in manifest_data["wheels"] if entry["group"] in wheel_groups
        ]
    kept_wheels = {entry["filename"] for entry in manifest_data["wheels"]}
    sums = {
        name: digest
        for name, digest in parse_sha256sums(contents["wheelhouse/SHA256SUMS.txt"]).items()
        if name in kept_wheels
    }
    contents["wheelhouse/SHA256SUMS.txt"] = render_sha256sums(sums)
    contents["wheelhouse/manifest.json"] = render_manifest(manifest_data)

    entries = hashes(contents)
    verify_wheels(contents, entries, root=root)
    contents[MANIFEST] = manifest(entries)

    with TemporaryDirectory(dir=output, prefix=".pilot-") as stage:
        archive_path = Path(stage) / basename
        with ZipFile(archive_path, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(contents.items()):
                item = ZipInfo(name, (2025, 1, 1, 0, 0, 0))
                item.compress_type = ZIP_DEFLATED
                item.external_attr = 0o100644 << 16
                archive.writestr(item, data, compresslevel=9)
        checksum = verify(archive_path)
        sidecar = archive_path.with_suffix(".zip.sha256")
        sidecar.write_bytes(f"{checksum}  {basename}\n".encode("ascii"))
        final = output / basename
        os.replace(archive_path, final)
        os.replace(sidecar, final.with_suffix(".zip.sha256"))
    return final


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ExcelLens paket üretimi ve bütünlük doğrulaması")
    parser.add_argument("--verify", type=Path, help="Var olan arşivi doğrula")
    parser.add_argument("--verify-wheels", action="store_true", help="Çalışma ağacındaki wheelhouse bütünlüğünü doğrula")
    parser.add_argument("--output-dir", type=Path, help="Çıktı arşiv dizini (varsayılan dist/)")
    parser.add_argument("--name", default=DEFAULT_BASENAME, help="Üretilecek ZIP dosya adı")
    parser.add_argument("--full-wheels", action="store_true", help="Tüm V2 opsiyonel wheel paketlerini de dahil et")
    args = parser.parse_args(argv)
    if args.verify_wheels:
        summary = verify_wheelhouse_contents(collect_wheelhouse_from_disk(ROOT), root=ROOT)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    wheel_groups = None if args.full_wheels else EXPLORER_WHEEL_GROUPS
    path = args.verify or build(output_dir=args.output_dir, basename=args.name, wheel_groups=wheel_groups)
    checksum = verify(path)
    sidecar = path.with_suffix(".zip.sha256")
    if sidecar.is_file() and sidecar.read_text(encoding="ascii").split()[0] != checksum:
        raise ValueError("External ZIP SHA-256 mismatch")
    print(f"{checksum}  {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
