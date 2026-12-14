"""Build and verify the clean user-facing offline Windows archive including manifest-verified wheels."""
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
DEFAULT_BASENAME = "ExcelLens-legacy-test-Windows.zip"
V1 = "ExcelLens-V1.0.0-Workplace-Pilot.zip"
V2 = "ExcelLens-V2.0.0-Workplace-Pilot.zip"
V1_STABLE = "ExcelLens-1.0.0-Stable-Windows.zip"
V2_STABLE = "ExcelLens-v2.0.0-Windows.zip"
V3_0_STABLE = "ExcelLens-v3.0.0-Windows.zip"
V3_1_STABLE = "ExcelLens-v3.1.0-Windows.zip"
V3_2_STABLE = "ExcelLens-v3.2.0-Windows.zip"
V3_2_1_STABLE = "ExcelLens-v3.2.1-Windows.zip"
V1_SHA256 = "ef0d8d9275188109b096c92609923c1a8319df03fbccd2ffcc74ad2e7cf1ab60"
V1_STABLE_SHA256 = "37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb"
PRESERVED_ARCHIVES = {
    "ExcelLens-v3.3.0-Windows.zip": None,
    V1: V1_SHA256,
    V2: None,
    V1_STABLE: V1_STABLE_SHA256,
    V2_STABLE: None,
    V3_0_STABLE: None,
    V3_1_STABLE: None,
    V3_2_STABLE: None,
    V3_2_1_STABLE: None,
}
EXPLORER_WHEEL_GROUPS = frozenset({"core", "optional", "explorer"})
MANIFEST = "MANIFEST.sha256"

RUNTIME_ROOT_FILES = (
    "BRAND.md",
    "src/assets/excellens.svg",
    "src/assets/excellens-mono.svg",
    "src/assets/ui/check-accent-dark.svg",
    "src/assets/ui/check-accent-light.svg",
    "src/assets/ui/check-dark.svg",
    "src/assets/ui/check-light.svg",
    "src/assets/ui/chevron-down-dark.svg",
    "src/assets/ui/chevron-down-disabled-dark.svg",
    "src/assets/ui/chevron-down-disabled-light.svg",
    "src/assets/ui/chevron-down-light.svg",
    "src/assets/ui/chevron-right-dark.svg",
    "src/assets/ui/chevron-right-light.svg",
    "src/assets/ui/chevron-up-dark.svg",
    "src/assets/ui/chevron-up-light.svg",
    "src/assets/ui/switch-off-dark.svg",
    "src/assets/ui/switch-off-light.svg",
    "src/assets/ui/switch-on-dark.svg",
    "src/assets/ui/switch-on-light.svg",
    "src/assets/excellens.ico",
    "src/assets/excellens-32.png",
    "src/assets/excellens-256.png",
    "LGPL-3.0.txt",
    "CALAMINE_NOTICES.txt",
    "GPL-3.0.txt",
    "main.py",
    "check_environment.py",
    "ExcelLens.cmd",
    "Run.cmd",
    "Install.ps1",
    "LICENSE",
    "THIRD_PARTY_NOTICES.txt",
    "README.md",
    "CHANGELOG.md",
    "INSTALL_EN.txt",
    "INSTALL_TR.txt",
    "pyproject.toml",
    "requirements.txt",
    "requirements-optional.txt",
    "requirements-explorer.txt",
    "requirements-sql.txt",
    "requirements-v2.txt",
    "requirements-arrow.txt",
    "requirements-experimental.txt",
    
    
    
    "wheelhouse/manifest.json",
    "wheelhouse/SHA256SUMS.txt",
)


def _runtime_src_files(root: Path = ROOT) -> tuple[str, ...]:
    src_dir = root / "src"
    files = sorted(
        p.relative_to(root).as_posix()
        for p in src_dir.rglob("*.py")
        if "__pycache__" not in p.parts
    )
    return tuple(files)


BASE_FILES = RUNTIME_ROOT_FILES + _runtime_src_files(ROOT)


def allowlisted_files(
    root: Path = ROOT,
    wheel_groups: frozenset[str] | None = EXPLORER_WHEEL_GROUPS,
) -> tuple[str, ...]:
    """Build the clean allowlisted archive file list dynamically from src/ and wheelhouse/manifest.json."""
    manifest_data = load_manifest((root / "wheelhouse" / "manifest.json").read_bytes())
    wheel_paths = tuple(
        sorted(
            f"wheelhouse/{entry['filename']}"
            for entry in manifest_data["wheels"]
            if wheel_groups is None or entry["group"] in wheel_groups
        )
    )
    return RUNTIME_ROOT_FILES + _runtime_src_files(root) + wheel_paths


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
        src_entries = tuple(sorted(n for n in names if n.startswith("src/") and n.endswith(".py")))
        if not src_entries:
            raise ValueError("Missing src/ Python files in archive")
        expected_files = RUNTIME_ROOT_FILES + src_entries + expected_wheels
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
