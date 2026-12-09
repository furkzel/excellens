"""Build and verify the human-readable plain-text source distribution for ExcelLens."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from tools.wheel_manifest import (
    load_manifest,
    parse_requirements_hashes,
    parse_sha256sums,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REF = "v3.1.0"
DEFAULT_BASENAME = "ExcelLens-v3.1.0-Source.txt"
EXPECTED_VERSION = "3.1.0"
EXPLORER_WHEEL_GROUPS = frozenset({"core", "optional", "explorer"})

EXACT_ROOT_FILES = (
    "ExcelLens.cmd",
    "LICENSE",
    "Run.cmd",
    "THIRD_PARTY_NOTICES.txt",
    "check_environment.py",
    "main.py",
    "pyproject.toml",
    "requirements-arrow.txt",
    "requirements-experimental.txt",
    "requirements-explorer.txt",
    "requirements-optional.txt",
    "requirements-sql.txt",
    "requirements-v2.txt",
    "requirements.txt",
    "wheelhouse/SHA256SUMS.txt",
    "wheelhouse/manifest.json",
)

PUBLISHED_ZIP_NAME = "ExcelLens-v3.1.0-Windows.zip"
PUBLISHED_ZIP_SHA256 = "38cc2608611ad2f798b0393e6777b1f22810b3d9d15ec98ce93ae0136211d5ed"

BORDER = "=" * 80
BEGIN_PREFIX = "BEGIN FILE: "
END_PREFIX = "END FILE: "
USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\")

BLOCK_RE = re.compile(
    r"^={80}\n"
    r"BEGIN FILE: (?P<path>[^\n]+)\n"
    r"SHA-256: (?P<sha256>[0-9a-f]{64})\n"
    r"BYTES: (?P<bytes>[0-9]+)\n"
    r"LINES: (?P<lines>[0-9]+)\n"
    r"={80}\n"
    r"(?P<content>.*?)"
    r"\n={80}\n"
    r"END FILE: (?P=path)\n"
    r"={80}$",
    re.DOTALL | re.MULTILINE,
)


def _git_output(args: list[str], root: Path) -> bytes:
    """Run git in root and return raw stdout bytes."""
    proc = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {' '.join(args)} failed: {err}")
    return proc.stdout


def resolve_commit_sha(ref: str, root: Path = ROOT) -> str:
    """Resolve a git tag, branch, or commit ref to its full 40-char commit SHA."""
    out = _git_output(["rev-parse", f"{ref}^{{commit}}"], root).decode("ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", out):
        raise ValueError(f"Unexpected commit SHA for {ref}: {out}")
    return out


def select_source_paths(commit_sha: str, root: Path = ROOT) -> tuple[str, ...]:
    """Return sorted relative paths of application-owned textual files at commit_sha."""
    raw = _git_output(["ls-tree", "-r", "--name-only", commit_sha], root).decode("utf-8")
    all_files = set(raw.splitlines())
    missing = [path for path in EXACT_ROOT_FILES if path not in all_files]
    if missing:
        raise ValueError(f"Missing expected root files at {commit_sha}: {', '.join(missing)}")
    selected = sorted(
        path
        for path in all_files
        if path in EXACT_ROOT_FILES or path.startswith("src/")
    )
    return tuple(selected)


def read_validated_blobs(
    commit_sha: str,
    paths: tuple[str, ...],
    root: Path = ROOT,
) -> dict[str, str]:
    """Read and validate UTF-8 LF source blobs from git for commit_sha."""
    contents: dict[str, str] = {}
    for rel_path in paths:
        raw = _git_output(["cat-file", "blob", f"{commit_sha}:{rel_path}"], root)
        if b"\x00" in raw:
            raise ValueError(f"Binary NUL byte found in {rel_path}")
        if b"\r\n" in raw:
            raise ValueError(f"CRLF line ending found in {rel_path}")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Non-UTF-8 content in {rel_path}") from exc
        if not text.endswith("\n"):
            raise ValueError(f"Missing trailing newline in {rel_path}")
        for line in text.splitlines():
            if line.startswith(BEGIN_PREFIX) or line.startswith(END_PREFIX):
                raise ValueError(f"Delimiter collision in {rel_path}: {line}")
        if USER_PATH_RE.search(text):
            raise ValueError(f"Disallowed local user path in {rel_path}")
        contents[rel_path] = text
    return contents


def verify_pinned_dependencies(contents: dict[str, str]) -> list[dict]:
    """Validate and return the 6 pinned Explorer runtime wheel entries from manifest.json."""
    manifest_bytes = contents["wheelhouse/manifest.json"].encode("utf-8")
    sums_bytes = contents["wheelhouse/SHA256SUMS.txt"].encode("utf-8")
    manifest = load_manifest(manifest_bytes)
    sums = parse_sha256sums(sums_bytes)

    req_blobs = {
        name: text.encode("utf-8")
        for name, text in contents.items()
        if name.startswith("requirements") and name.endswith(".txt")
    }
    req_files = {entry["requirements_file"] for entry in manifest["wheels"]}
    req_hashes = parse_requirements_hashes(req_files, contents=req_blobs, root=None)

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
    return explorer_wheels


def _render_document(
    commit_sha: str,
    ref: str,
    contents: dict[str, str],
    explorer_wheels: list[dict],
) -> str:
    """Render the complete human-readable plain-text source distribution."""
    lines: list[str] = []

    def add(text: str = "") -> None:
        lines.append(text)

    add(BORDER)
    add(f"EXCELLENS v{EXPECTED_VERSION} — PLAIN TEXT SOURCE DISTRIBUTION")
    add(BORDER)
    add("")
    add("SECTION 1 — DISTRIBUTION METADATA")
    add("-" * 80)
    add("Product Name          : ExcelLens")
    add(f"Product Version       : {EXPECTED_VERSION}")
    add(f"Release Tag           : {ref}")
    add(f"Source Commit SHA     : {commit_sha}")
    add("Source Repository     : https://github.com/furkzel/excellens")
    add("Product Website       : https://furkzel.github.io/excellens/")
    add("Distribution Type     : Plain Text Source Distribution (Source-Only, Human-Readable)")
    add("Supported Runtime     : Windows x64 + Python 3.13 (3.13-win_amd64)")
    add(f"Included Source Files : {len(contents)} UTF-8 text files")
    add("Embedded Binaries     : None (0 wheels, 0 DLLs, 0 executables, 0 archives, 0 Base64)")
    add("")

    add("SECTION 2 — DISTRIBUTION OPTIONS & DEPLOYMENT LIMITATIONS")
    add("-" * 80)
    add("ExcelLens v3.1.0 is published in two distinct distribution options:")
    add("")
    add(f"  Option A — Windows Offline ZIP ({PUBLISHED_ZIP_NAME})")
    add(f"    ZIP SHA-256 : {PUBLISHED_ZIP_SHA256}")
    add("    Contents    : Application source + ExcelLens.cmd + 6 hash-pinned offline wheels")
    add("    Use When    : Standard offline installation where ZIP archives are permitted.")
    add("")
    add(f"  Option B — Plain Text Source Distribution ({DEFAULT_BASENAME})")
    add("    Contents    : Exact v3.1.0 source files, configuration, pinned dependency hashes,")
    add("                  third-party license notices, and installation instructions.")
    add("    Use When    : Institutional inspection, security review, or approved-channel")
    add("                  source provisioning where binary archives are restricted.")
    add("")
    add("IMPORTANT DEPLOYMENT LIMITATIONS:")
    add("  1. This file is strictly source-only and human-readable. It contains NO binary")
    add("     wheels, DLLs, executables, compressed archives, Base64 payloads, or binary")
    add("     reconstruction scripts.")
    add("  2. This text file alone CANNOT install binary runtime dependencies on a computer")
    add("     where those dependency packages are unavailable. An institutionally approved")
    add("     offline wheelhouse or approved internal Python package index is required to")
    add("     install the 6 pinned runtime dependencies.")
    add("  3. Validated runtime matrix: Windows x64 with approved Python 3.13 (3.13-win_amd64).")
    add("  4. No administrator privileges and no changes to endpoint protection are required.")
    add("  5. Corporate rollout remains subject to organizational IT and security approval.")
    add("  6. Product scope: static .xlsx and .xlsm workbooks only (no .xls, .xlsb, or")
    add("     password-encrypted workbooks); strict read-only non-executing posture; default")
    add("     bounded discovery of 200,000 cells/sheet and 1,500,000 cells/workbook")
    add("     (Leading-Region Bounded), with Inspect Further up to 1,000,000 cells/sheet.")
    add("")

    add("SECTION 3 — PINNED RUNTIME DEPENDENCIES & WHEEL INTEGRITY HASHES")
    add("-" * 80)
    add("The 6 pinned runtime dependencies required for ExcelLens 3.1.0 (from")
    add("requirements.txt, requirements-optional.txt, and requirements-explorer.txt):")
    add("")
    for idx, entry in enumerate(explorer_wheels, start=1):
        tags = f"{entry['python_tag']}-{entry['abi_tag']}-{entry['platform_tag']}"
        add(f"  {idx}. {entry['package']}=={entry['version']}")
        add(f"     Wheel File        : {entry['filename']}")
        add(f"     Tags / Size       : {tags} ({entry['size_bytes']} bytes)")
        add(f"     SHA-256           : {entry['sha256']}")
        add(f"     License           : {entry['license']}")
        add(f"     Requirements File : {entry['requirements_file']}")
    add("")
    add("Note: wheelhouse/manifest.json (included in full in Section 7) also lists")
    add("optional V2/SQL/Arrow/Experimental wheels (duckdb, polars, polars-runtime-32,")
    add("pyarrow, sqlglot, fastexcel) that are NOT required for default ExcelLens 3.1")
    add("Workbook Intelligence operation.")
    add("")

    add("SECTION 4 — LICENSE & THIRD-PARTY NOTICES SUMMARY")
    add("-" * 80)
    add("- ExcelLens itself is proprietary software (All Rights Reserved; see LICENSE in")
    add("  Section 7). Organizational review and deployment must follow institutional IT")
    add("  and security governance.")
    add("- Default runtime dependencies remain governed by their upstream licenses:")
    add("  * defusedxml (0.7.1): PSFL")
    add("  * PySide6-Essentials (6.12.1) & shiboken6 (6.12.1): LGPL-3.0-only OR")
    add("    GPL-2.0-only OR GPL-3.0-only")
    add("  * python-calamine (0.10.0), openpyxl (3.1.5), et_xmlfile (2.0.0): MIT")
    add("- Full verbatim LICENSE and THIRD_PARTY_NOTICES.txt are included in Section 7.")
    add("")

    add("SECTION 5 — INSTALLATION & LAUNCH DOCUMENTATION (EN & TR)")
    add("-" * 80)
    add("[ENGLISH — Authorized Source Deployment (Windows x64 · Python 3.13)]")
    add("1. Verify the SHA-256 of this file against ExcelLens-v3.1.0-Source.txt.sha256:")
    add("     Get-FileHash .\\ExcelLens-v3.1.0-Source.txt -Algorithm SHA256")
    add("2. Provision the reviewed ExcelLens v3.1.0 source tree into an approved local")
    add("   directory (for example C:\\Approved\\ExcelLens\\App) via your approved channel.")
    add("   Verify each provisioned file against Section 6 SHA-256 hashes.")
    add("3. Create an isolated virtual environment with approved Python 3.13 (x64) and")
    add("   install the 6 pinned wheels from your approved offline wheelhouse ($Wheelhouse):")
    add("     Set-Location C:\\Approved\\ExcelLens\\App")
    add("     $Wheelhouse = 'C:\\Approved\\ExcelLens\\wheelhouse'")
    add("     py -3.13 -m venv .venv")
    add("     $Python = (Resolve-Path '.\\.venv\\Scripts\\python.exe').Path")
    add("     & $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: `")
    add('       --require-hashes --find-links "$Wheelhouse" `')
    add("       -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt")
    add("   (If your organization provides an approved internal package index instead of a")
    add('   local folder, replace --no-index --find-links "$Wheelhouse" with')
    add('   --index-url "<ApprovedInternalIndexUrl>".)')
    add("4. Verify the environment and launch ExcelLens (no admin rights required):")
    add("     & $Python -m pip check")
    add("     & $Python main.py --version")
    add("     & $Python main.py --check")
    add("     .\\ExcelLens.cmd")
    add("")
    add("[TÜRKÇE — Yetkili Kaynak Kurulumu (Windows x64 · Python 3.13)]")
    add("1. Bu dosyanın SHA-256 özetini ExcelLens-v3.1.0-Source.txt.sha256 ile doğrulayın:")
    add("     Get-FileHash .\\ExcelLens-v3.1.0-Source.txt -Algorithm SHA256")
    add("2. İncelenmiş ExcelLens v3.1.0 kaynak dosyalarını kurumun onayladığı dağıtım")
    add("   kanalı üzerinden yerel bir klasöre (ör. C:\\Approved\\ExcelLens\\App) yerleştirin")
    add("   ve Bölüm 6'daki SHA-256 değerleriyle eşleştiğini doğrulayın.")
    add("3. Onaylı Python 3.13 (x64) ile yalıtılmış sanal ortam (.venv) oluşturun ve 6 sabit")
    add("   bağımlılığı onaylı çevrimdışı wheel klasöründen ($Wheelhouse) kurun:")
    add("     Set-Location C:\\Approved\\ExcelLens\\App")
    add("     $Wheelhouse = 'C:\\Approved\\ExcelLens\\wheelhouse'")
    add("     py -3.13 -m venv .venv")
    add("     $Python = (Resolve-Path '.\\.venv\\Scripts\\python.exe').Path")
    add("     & $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: `")
    add('       --require-hashes --find-links "$Wheelhouse" `')
    add("       -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt")
    add("4. Ortamı doğrulayın ve ExcelLens'i başlatın (yönetici yetkisi gerekmez):")
    add("     & $Python -m pip check")
    add("     & $Python main.py --version")
    add("     & $Python main.py --check")
    add("     .\\ExcelLens.cmd")
    add("")

    add("SECTION 6 — SOURCE FILE INTEGRITY MANIFEST (SHA-256)")
    add("-" * 80)
    file_meta: dict[str, tuple[str, int, int]] = {}
    for rel_path, text in sorted(contents.items()):
        raw = text.encode("utf-8")
        digest = sha256(raw).hexdigest()
        byte_len = len(raw)
        line_count = len(text.splitlines())
        file_meta[rel_path] = (digest, byte_len, line_count)
        add(f"{digest}  {byte_len:>7}  {line_count:>5}  {rel_path}")
    add("")

    add("SECTION 7 — APPLICATION SOURCE & CONFIGURATION FILES")
    add("-" * 80)
    for rel_path, text in sorted(contents.items()):
        digest, byte_len, line_count = file_meta[rel_path]
        add(BORDER)
        add(f"{BEGIN_PREFIX}{rel_path}")
        add(f"SHA-256: {digest}")
        add(f"BYTES: {byte_len}")
        add(f"LINES: {line_count}")
        add(BORDER)
        lines.append(text[:-1])
        add(BORDER)
        add(f"{END_PREFIX}{rel_path}")
        add(BORDER)
    return "\n".join(lines) + "\n"


def verify(path: Path, ref: str = DEFAULT_REF, root: Path = ROOT) -> str:
    """Verify a plain-text source distribution against git ref and sidecar SHA-256."""
    raw = path.read_bytes()
    if b"\x00" in raw:
        raise ValueError("Source distribution contains NUL bytes")
    if b"\r\n" in raw:
        raise ValueError("Source distribution must use LF line endings only")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Source distribution is not valid UTF-8") from exc
    if USER_PATH_RE.search(text):
        raise ValueError(f"Disallowed local user path in {path.name}")

    commit_sha = resolve_commit_sha(ref, root=root)
    if f"Product Version       : {EXPECTED_VERSION}" not in text:
        raise ValueError(f"Missing expected product version {EXPECTED_VERSION}")
    if f"Source Commit SHA     : {commit_sha}" not in text:
        raise ValueError(f"Missing expected source commit SHA {commit_sha}")

    expected_paths = select_source_paths(commit_sha, root=root)
    expected_blobs = read_validated_blobs(commit_sha, expected_paths, root=root)
    explorer_wheels = verify_pinned_dependencies(expected_blobs)
    for entry in explorer_wheels:
        if entry["sha256"] not in text:
            raise ValueError(f"Missing pinned dependency SHA-256 for {entry['package']}")

    parsed_files: dict[str, str] = {}
    for match in BLOCK_RE.finditer(text):
        rel_path = match.group("path")
        if rel_path in parsed_files:
            raise ValueError(f"Duplicate file block: {rel_path}")
        block_content = match.group("content") + "\n"
        block_bytes = block_content.encode("utf-8")
        block_sha = sha256(block_bytes).hexdigest()
        block_lines = len(block_content.splitlines())
        if block_sha != match.group("sha256"):
            raise ValueError(f"Block SHA-256 mismatch for {rel_path}")
        if len(block_bytes) != int(match.group("bytes")):
            raise ValueError(f"Block byte count mismatch for {rel_path}")
        if block_lines != int(match.group("lines")):
            raise ValueError(f"Block line count mismatch for {rel_path}")
        parsed_files[rel_path] = block_content

    if tuple(sorted(parsed_files)) != expected_paths:
        raise ValueError("Embedded file set does not match expected v3.1.0 source paths")
    for rel_path, expected_text in expected_blobs.items():
        if parsed_files[rel_path] != expected_text:
            raise ValueError(f"Embedded content mismatch against {ref} for {rel_path}")

    digest = sha256(raw).hexdigest()
    sidecar = Path(f"{path}.sha256")
    if sidecar.is_file():
        sidecar_tokens = sidecar.read_text(encoding="ascii").strip().split()
        if not sidecar_tokens or sidecar_tokens[0] != digest:
            raise ValueError("External Source TXT SHA-256 sidecar mismatch")
    return digest


def build(
    output_dir: Path | None = None,
    basename: str = DEFAULT_BASENAME,
    ref: str = DEFAULT_REF,
    root: Path = ROOT,
) -> Path:
    """Build and verify the plain-text source distribution atomically."""
    if not basename.endswith(".txt") or "/" in basename or "\\" in basename:
        raise ValueError(f"Invalid plain-text basename: {basename}")
    output = (output_dir or (root / "dist")).resolve()
    output.mkdir(parents=True, exist_ok=True)

    commit_sha = resolve_commit_sha(ref, root=root)
    paths = select_source_paths(commit_sha, root=root)
    contents = read_validated_blobs(commit_sha, paths, root=root)
    explorer_wheels = verify_pinned_dependencies(contents)
    rendered = _render_document(commit_sha, ref, contents, explorer_wheels)
    payload = rendered.encode("utf-8")

    with TemporaryDirectory(dir=output, prefix=".source-txt-") as stage:
        stage_file = Path(stage) / basename
        stage_file.write_bytes(payload)
        checksum = verify(stage_file, ref=ref, root=root)
        sidecar_stage = Path(f"{stage_file}.sha256")
        sidecar_stage.write_bytes(f"{checksum}  {basename}\n".encode("ascii"))
        final_file = output / basename
        final_sidecar = Path(f"{final_file}.sha256")
        os.replace(stage_file, final_file)
        os.replace(sidecar_stage, final_sidecar)
    return final_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build and verify ExcelLens human-readable plain-text source distribution"
    )
    parser.add_argument("--ref", default=DEFAULT_REF, help="Git ref/tag to package (default v3.1.0)")
    parser.add_argument("--output-dir", type=Path, help="Output directory (default dist/)")
    parser.add_argument("--name", default=DEFAULT_BASENAME, help="Output text filename")
    parser.add_argument("--verify", type=Path, help="Verify an existing plain-text source file")
    args = parser.parse_args(argv)
    target = args.verify or build(output_dir=args.output_dir, basename=args.name, ref=args.ref)
    checksum = verify(target, ref=args.ref)
    print(f"{checksum}  {target.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
