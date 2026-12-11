"""Build and verify ExcelLens TXT-only source ZIP and offline wheelhouse ZIP."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from tools.wheel_manifest import (
    load_manifest,
    parse_requirements_hashes,
    parse_sha256sums,
    render_manifest,
    render_sha256sums,
    verify_wheelhouse_contents,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REF = "v3.2.0"
DEFAULT_SOURCE_ZIP = "ExcelLens-v3.2.0-Source-TXT.zip"
DEFAULT_WHEELHOUSE_ZIP = "ExcelLens-v3.2.0-Wheelhouse-Windows-x64.zip"
EXPECTED_VERSION = "3.2.0"
EXPLORER_WHEEL_GROUPS = frozenset({"core", "optional", "explorer"})

SOURCE_ROOT_FILES = (
    "ExcelLens.cmd",
    "Install.ps1",
    "LICENSE",
    "Run.cmd",
    "THIRD_PARTY_NOTICES.txt",
    "check_environment.py",
    "main.py",
    "pyproject.toml",
    "requirements-explorer.txt",
    "requirements-optional.txt",
    "requirements.txt",
)

WHEELHOUSE_DOC_FILES = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.txt",
    "requirements-explorer.txt",
    "requirements-optional.txt",
    "requirements.txt",
)

INSTALL_GUIDE_FILES = ("INSTALL_EN.txt", "INSTALL_TR.txt")
SOURCE_MANIFEST_NAME = "MANIFEST.json.txt"
WHEELHOUSE_MANIFEST_NAME = "MANIFEST.sha256"
USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\")


def _git_output(args: list[str], root: Path) -> bytes:
    """Run git in root and return raw stdout bytes."""
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {' '.join(args)} failed: {err}")
    return proc.stdout


def resolve_commit_sha(ref: str, root: Path = ROOT) -> str:
    """Resolve a git ref or tag to its full 40-char commit SHA."""
    out = _git_output(["rev-parse", f"{ref}^{{commit}}"], root).decode("ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", out):
        raise ValueError(f"Unexpected commit SHA for {ref}: {out}")
    return out


def _is_safe_rel_path(rel_path: str) -> bool:
    if not rel_path or rel_path.startswith(("/", "\\")) or "\\" in rel_path or ":" in rel_path:
        return False
    parts = rel_path.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def to_txt_path(original_path: str) -> str:
    """Map an original relative path to its distributed .txt path."""
    if not _is_safe_rel_path(original_path):
        raise ValueError(f"Unsafe relative path: {original_path}")
    return original_path if original_path.endswith(".txt") else f"{original_path}.txt"


def select_app_source_paths(commit_sha: str, root: Path = ROOT) -> tuple[str, ...]:
    """Return sorted relative paths of the curated v3.2.0 application source files."""
    raw = _git_output(["ls-tree", "-r", "--name-only", commit_sha], root).decode("utf-8")
    all_files = set(raw.splitlines())
    missing = [path for path in SOURCE_ROOT_FILES if path not in all_files]
    if missing:
        raise ValueError(f"Missing expected source root files at {commit_sha}: {', '.join(missing)}")
    selected = sorted(
        path for path in all_files if path in SOURCE_ROOT_FILES or path.startswith("src/")
    )
    for path in selected:
        if path.startswith("src/") and not path.endswith(".py"):
            raise ValueError(f"Unexpected non-Python file under src/: {path}")
    return tuple(selected)


def _validate_text_bytes(raw: bytes, label: str) -> str:
    if b"\x00" in raw:
        raise ValueError(f"Binary NUL byte found in {label}")
    if b"\r\n" in raw:
        raise ValueError(f"CRLF line ending found in {label}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Non-UTF-8 content in {label}") from exc
    if USER_PATH_RE.search(text):
        raise ValueError(f"Disallowed local user path in {label}")
    return text


def read_git_text_blobs(
    commit_sha: str,
    paths: tuple[str, ...],
    root: Path = ROOT,
) -> dict[str, bytes]:
    """Read and validate raw UTF-8 LF text blobs from git for commit_sha."""
    blobs: dict[str, bytes] = {}
    for rel_path in paths:
        raw = _git_output(["cat-file", "blob", f"{commit_sha}:{rel_path}"], root)
        _validate_text_bytes(raw, rel_path)
        blobs[rel_path] = raw
    return blobs


def load_explorer_wheels(
    commit_sha: str,
    root: Path = ROOT,
) -> tuple[dict, dict[str, str], list[dict]]:
    """Load and verify the 6 Explorer runtime wheel entries against v3.2.0 pins."""
    manifest_raw = _git_output(["cat-file", "blob", f"{commit_sha}:wheelhouse/manifest.json"], root)
    sums_raw = _git_output(["cat-file", "blob", f"{commit_sha}:wheelhouse/SHA256SUMS.txt"], root)
    manifest = load_manifest(manifest_raw)
    sums = parse_sha256sums(sums_raw)

    req_files = tuple(sorted({entry["requirements_file"] for entry in manifest["wheels"]}))
    req_blobs = {
        req_file: _git_output(["cat-file", "blob", f"{commit_sha}:{req_file}"], root)
        for req_file in req_files
    }
    req_hashes = parse_requirements_hashes(set(req_files), contents=req_blobs, root=None)

    explorer_wheels: list[dict] = []
    for entry in manifest["wheels"]:
        filename = entry["filename"]
        digest = entry["sha256"]
        if sums.get(filename) != digest:
            raise ValueError(f"SHA256SUMS mismatch for {filename}")
        if digest not in req_hashes[entry["requirements_file"]]:
            raise ValueError(f"Missing requirements hash pin for {filename}")
        if entry["group"] in EXPLORER_WHEEL_GROUPS:
            explorer_wheels.append(entry)

    if len(explorer_wheels) != 6:
        raise ValueError(f"Expected 6 Explorer runtime wheels, found {len(explorer_wheels)}")
    return manifest, sums, explorer_wheels


def _write_deterministic_zip(
    contents: dict[str, bytes],
    output_dir: Path,
    basename: str,
) -> Path:
    """Atomically write a deterministic ZIP and return its path in a staging dir? No, final path."""
    with TemporaryDirectory(dir=output_dir, prefix=".pkg-") as stage:
        archive_path = Path(stage) / basename
        with ZipFile(archive_path, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(contents.items()):
                item = ZipInfo(name, (2025, 1, 1, 0, 0, 0))
                item.compress_type = ZIP_DEFLATED
                item.external_attr = 0o100644 << 16
                archive.writestr(item, data, compresslevel=9)
        digest = sha256(archive_path.read_bytes()).hexdigest()
        sidecar_stage = Path(f"{archive_path}.sha256")
        sidecar_stage.write_bytes(f"{digest}  {basename}\n".encode("ascii"))
        final_zip = output_dir / basename
        final_sha = Path(f"{final_zip}.sha256")
        os.replace(archive_path, final_zip)
        os.replace(sidecar_stage, final_sha)
    return final_zip


def _build_source_manifest(
    commit_sha: str,
    ref: str,
    blobs: dict[str, bytes],
    explorer_wheels: list[dict],
) -> bytes:
    """Build deterministic MANIFEST.json.txt bytes for the TXT-only source ZIP."""
    deps = [
        {
            "package": entry["package"],
            "version": entry["version"],
            "wheel_filename": entry["filename"],
            "python_tag": entry["python_tag"],
            "abi_tag": entry["abi_tag"],
            "platform_tag": entry["platform_tag"],
            "size_bytes": entry["size_bytes"],
            "sha256": entry["sha256"],
            "requirements_file": entry["requirements_file"],
            "license": entry["license"],
        }
        for entry in sorted(explorer_wheels, key=lambda item: item["package"].lower())
    ]
    files = [
        {
            "original_path": rel_path,
            "distributed_path": to_txt_path(rel_path),
            "sha256": sha256(data).hexdigest(),
            "size_bytes": len(data),
            "encoding": "utf-8",
        }
        for rel_path, data in sorted(blobs.items())
    ]
    payload = {
        "schema_version": 1,
        "manifest_kind": "excellens-txt-source-distribution",
        "product": "ExcelLens",
        "product_version": EXPECTED_VERSION,
        "release_tag": ref,
        "source_commit": commit_sha,
        "repository": "https://github.com/furkzel/excellens",
        "supported_runtime": "Windows x64 + Python 3.13 (3.13-win_amd64)",
        "hash_algorithm": "sha256",
        "distribution_files": [*INSTALL_GUIDE_FILES, SOURCE_MANIFEST_NAME],
        "required_runtime_dependencies": deps,
        "required_non_text_runtime_assets": [],
        "files": files,
    }
    return (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def build_source_zip(
    output_dir: Path | None = None,
    basename: str = DEFAULT_SOURCE_ZIP,
    ref: str = DEFAULT_REF,
    root: Path = ROOT,
) -> Path:
    """Build and verify ExcelLens-v3.2.0-Source-TXT.zip and its .sha256 sidecar."""
    if not basename.endswith(".zip") or "/" in basename or "\\" in basename:
        raise ValueError(f"Invalid source ZIP basename: {basename}")
    output = (output_dir or (root / "dist")).resolve()
    output.mkdir(parents=True, exist_ok=True)

    commit_sha = resolve_commit_sha(ref, root=root)
    app_paths = select_app_source_paths(commit_sha, root=root)
    blobs = read_git_text_blobs(commit_sha, app_paths, root=root)
    _, _, explorer_wheels = load_explorer_wheels(commit_sha, root=root)

    zip_contents: dict[str, bytes] = {
        to_txt_path(rel_path): data for rel_path, data in blobs.items()
    }
    if len(zip_contents) != len(blobs):
        raise ValueError("Distributed .txt filename collision detected")

    for guide_name in INSTALL_GUIDE_FILES:
        guide_path = root / guide_name
        if not guide_path.is_file():
            raise ValueError(f"Missing required install guide: {guide_name}")
        guide_bytes = guide_path.read_bytes()
        _validate_text_bytes(guide_bytes, guide_name)
        zip_contents[guide_name] = guide_bytes

    manifest_bytes = _build_source_manifest(commit_sha, ref, blobs, explorer_wheels)
    zip_contents[SOURCE_MANIFEST_NAME] = manifest_bytes

    final_zip = _write_deterministic_zip(zip_contents, output, basename)
    verify_source_zip(final_zip, ref=ref, root=root)
    return final_zip


def verify_source_zip(path: Path, ref: str = DEFAULT_REF, root: Path = ROOT) -> str:
    """Strictly verify TXT-only source ZIP membership, text purity, manifest, and hashes."""
    commit_sha = resolve_commit_sha(ref, root=root)
    expected_app_paths = select_app_source_paths(commit_sha, root=root)
    expected_blobs = read_git_text_blobs(commit_sha, expected_app_paths, root=root)
    _, _, explorer_wheels = load_explorer_wheels(commit_sha, root=root)

    expected_txt_to_orig = {to_txt_path(p): p for p in expected_app_paths}
    expected_members = {*expected_txt_to_orig, *INSTALL_GUIDE_FILES, SOURCE_MANIFEST_NAME}

    with ZipFile(path, "r") as archive:
        if archive.testzip() is not None:
            raise ValueError("Bad CRC in source TXT ZIP")
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate member in source TXT ZIP")
        for name in names:
            if not _is_safe_rel_path(name):
                raise ValueError(f"Unsafe ZIP member path: {name}")
            if not name.endswith(".txt"):
                raise ValueError(f"Non-.txt member found in source TXT ZIP: {name}")
            _validate_text_bytes(archive.read(name), name)

        if set(names) != expected_members:
            raise ValueError("Unexpected membership in source TXT ZIP")

        manifest = json.loads(archive.read(SOURCE_MANIFEST_NAME).decode("utf-8"))
        if manifest.get("product_version") != EXPECTED_VERSION:
            raise ValueError("Manifest product_version mismatch")
        if manifest.get("source_commit") != commit_sha:
            raise ValueError("Manifest source_commit mismatch")
        if manifest.get("required_non_text_runtime_assets") != []:
            raise ValueError("Manifest required_non_text_runtime_assets must be empty")

        manifest_deps = {
            (d["package"], d["version"], d["sha256"])
            for d in manifest.get("required_runtime_dependencies", [])
        }
        expected_deps = {
            (w["package"], w["version"], w["sha256"]) for w in explorer_wheels
        }
        if manifest_deps != expected_deps or len(manifest.get("required_runtime_dependencies", [])) != 6:
            raise ValueError("Manifest required_runtime_dependencies mismatch")

        manifest_files = manifest.get("files", [])
        if len(manifest_files) != len(expected_app_paths):
            raise ValueError("Manifest file count mismatch")

        seen_orig: set[str] = set()
        for entry in manifest_files:
            orig = entry["original_path"]
            dist_path = entry["distributed_path"]
            if dist_path != to_txt_path(orig):
                raise ValueError(f"Manifest path mapping mismatch for {orig}")
            if orig in seen_orig:
                raise ValueError(f"Duplicate manifest entry for {orig}")
            seen_orig.add(orig)
            member_bytes = archive.read(dist_path)
            if member_bytes != expected_blobs[orig]:
                raise ValueError(f"Source content mismatch against {ref} for {orig}")
            if sha256(member_bytes).hexdigest() != entry["sha256"]:
                raise ValueError(f"Manifest SHA-256 mismatch for {orig}")
            if len(member_bytes) != entry["size_bytes"]:
                raise ValueError(f"Manifest size mismatch for {orig}")

    digest = sha256(path.read_bytes()).hexdigest()
    sidecar = Path(f"{path}.sha256")
    if sidecar.is_file():
        tokens = sidecar.read_text(encoding="ascii").strip().split()
        if not tokens or tokens[0] != digest:
            raise ValueError("External Source TXT ZIP SHA-256 sidecar mismatch")
    return digest


def build_wheelhouse_zip(
    output_dir: Path | None = None,
    basename: str = DEFAULT_WHEELHOUSE_ZIP,
    ref: str = DEFAULT_REF,
    root: Path = ROOT,
) -> Path:
    """Build and verify ExcelLens-v3.2.0-Wheelhouse-Windows-x64.zip and its .sha256."""
    if not basename.endswith(".zip") or "/" in basename or "\\" in basename:
        raise ValueError(f"Invalid wheelhouse ZIP basename: {basename}")
    output = (output_dir or (root / "dist")).resolve()
    output.mkdir(parents=True, exist_ok=True)

    commit_sha = resolve_commit_sha(ref, root=root)
    manifest_data, sums, explorer_wheels = load_explorer_wheels(commit_sha, root=root)

    filtered_manifest = dict(manifest_data)
    filtered_manifest["wheels"] = explorer_wheels
    kept_wheels = {entry["filename"] for entry in explorer_wheels}
    filtered_sums = {name: digest for name, digest in sums.items() if name in kept_wheels}

    contents: dict[str, bytes] = {
        "wheelhouse/manifest.json": render_manifest(filtered_manifest),
        "wheelhouse/SHA256SUMS.txt": render_sha256sums(filtered_sums),
    }
    for filename in sorted(kept_wheels):
        wheel_path = root / "wheelhouse" / filename
        if not wheel_path.is_file():
            raise ValueError(f"Missing local wheel file: {wheel_path}")
        contents[f"wheelhouse/{filename}"] = wheel_path.read_bytes()

    for doc_file in WHEELHOUSE_DOC_FILES:
        contents[doc_file] = _git_output(["cat-file", "blob", f"{commit_sha}:{doc_file}"], root)

    verify_wheelhouse_contents(contents, root=None)
    content_hashes = "".join(
        f"{sha256(data).hexdigest()}  {name}\n" for name, data in sorted(contents.items())
    ).encode("ascii")
    contents[WHEELHOUSE_MANIFEST_NAME] = content_hashes

    final_zip = _write_deterministic_zip(contents, output, basename)
    verify_wheelhouse_zip(final_zip, ref=ref, root=root)
    return final_zip


def verify_wheelhouse_zip(path: Path, ref: str = DEFAULT_REF, root: Path = ROOT) -> str:
    """Strictly verify offline dependency wheelhouse ZIP integrity and membership."""
    commit_sha = resolve_commit_sha(ref, root=root)
    _, _, explorer_wheels = load_explorer_wheels(commit_sha, root=root)
    expected_members = {
        *(f"wheelhouse/{w['filename']}" for w in explorer_wheels),
        "wheelhouse/manifest.json",
        "wheelhouse/SHA256SUMS.txt",
        *WHEELHOUSE_DOC_FILES,
        WHEELHOUSE_MANIFEST_NAME,
    }

    with ZipFile(path, "r") as archive:
        if archive.testzip() is not None:
            raise ValueError("Bad CRC in wheelhouse ZIP")
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != expected_members:
            raise ValueError("Unexpected membership in wheelhouse ZIP")

        non_manifest = {name: archive.read(name) for name in sorted(expected_members - {WHEELHOUSE_MANIFEST_NAME})}
        expected_manifest = "".join(
            f"{sha256(data).hexdigest()}  {name}\n" for name, data in sorted(non_manifest.items())
        ).encode("ascii")
        if archive.read(WHEELHOUSE_MANIFEST_NAME) != expected_manifest:
            raise ValueError("MANIFEST.sha256 mismatch in wheelhouse ZIP")

        summary = verify_wheelhouse_contents(non_manifest, root=None)
        if summary["wheel_count"] != 6:
            raise ValueError(f"Expected 6 verified wheels, got {summary['wheel_count']}")

    digest = sha256(path.read_bytes()).hexdigest()
    sidecar = Path(f"{path}.sha256")
    if sidecar.is_file():
        tokens = sidecar.read_text(encoding="ascii").strip().split()
        if not tokens or tokens[0] != digest:
            raise ValueError("External Wheelhouse ZIP SHA-256 sidecar mismatch")
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build and verify ExcelLens TXT-only source ZIP and offline wheelhouse ZIP"
    )
    parser.add_argument("--ref", default=DEFAULT_REF, help="Git ref/tag to package (default v3.2.0)")
    parser.add_argument("--output-dir", type=Path, help="Output directory (default dist/)")
    parser.add_argument("--verify-source-zip", type=Path, help="Verify an existing TXT-only source ZIP")
    parser.add_argument("--verify-wheelhouse-zip", type=Path, help="Verify an existing wheelhouse ZIP")
    args = parser.parse_args(argv)

    if args.verify_source_zip or args.verify_wheelhouse_zip:
        if args.verify_source_zip:
            s_sha = verify_source_zip(args.verify_source_zip, ref=args.ref)
            print(f"{s_sha}  {args.verify_source_zip.name}")
        if args.verify_wheelhouse_zip:
            w_sha = verify_wheelhouse_zip(args.verify_wheelhouse_zip, ref=args.ref)
            print(f"{w_sha}  {args.verify_wheelhouse_zip.name}")
        return 0

    src_zip = build_source_zip(output_dir=args.output_dir, ref=args.ref)
    whl_zip = build_wheelhouse_zip(output_dir=args.output_dir, ref=args.ref)
    src_sha = verify_source_zip(src_zip, ref=args.ref)
    whl_sha = verify_wheelhouse_zip(whl_zip, ref=args.ref)
    print(f"{src_sha}  {src_zip.name}")
    print(f"{whl_sha}  {whl_zip.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
