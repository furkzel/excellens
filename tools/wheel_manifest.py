"""Deterministic, extensible offline wheelhouse manifest and SHA-256 verification."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

SCHEMA_VERSION = 1
MANIFEST_KIND = "excellens-offline-wheelhouse"
WHEEL_NAME_RE = re.compile(
    r"^(?P<distribution>[A-Za-z0-9](?:[A-Za-z0-9._]*[A-Za-z0-9])?)"
    r"-(?P<version>[A-Za-z0-9_.+!]+?)"
    r"(?:-(?P<build>[0-9][A-Za-z0-9_]*))?"
    r"-(?P<python_tag>[A-Za-z0-9_.]+)"
    r"-(?P<abi_tag>[A-Za-z0-9_]+)"
    r"-(?P<platform_tag>[A-Za-z0-9_.]+)\.whl$"
)
SHA256_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._+-]+\.whl)$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
REQ_HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})\b")
REQUIRED_WHEEL_FIELDS = frozenset({
    "filename", "package", "version", "group", "required",
    "requirements_file", "python_tag", "abi_tag", "platform_tag",
    "size_bytes", "sha256", "license",
})


def parse_wheel_filename(filename: str) -> dict[str, str]:
    """Parse a PEP 427 wheel filename into its distribution, version, and tags."""
    match = WHEEL_NAME_RE.fullmatch(filename)
    if match is None:
        raise ValueError(f"Invalid PEP 427 wheel filename: {filename}")
    return match.groupdict()


def parse_sha256sums(raw_bytes: bytes) -> dict[str, str]:
    """Parse SHA256SUMS.txt strictly while tolerating LF or CRLF line endings."""
    try:
        text = raw_bytes.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError("SHA256SUMS.txt must be ASCII") from exc
    if not text.strip():
        raise ValueError("SHA256SUMS.txt is empty")
    entries: dict[str, str] = {}
    for line in text.splitlines():
        if not line:
            raise ValueError("SHA256SUMS.txt contains blank lines")
        match = SHA256_LINE_RE.fullmatch(line)
        if match is None:
            raise ValueError(f"Malformed SHA256SUMS.txt line: {line}")
        checksum, filename = match.groups()
        if filename in entries:
            raise ValueError(f"Duplicate wheel entry in SHA256SUMS.txt: {filename}")
        entries[filename] = checksum
    return entries


def render_sha256sums(entries: dict[str, str]) -> bytes:
    """Render canonical LF-only ASCII SHA256SUMS.txt sorted by wheel filename."""
    return "".join(f"{checksum}  {name}\n" for name, checksum in sorted(entries.items())).encode("ascii")


def _strict_object_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_nonfinite(token: str) -> object:
    raise ValueError(f"Non-finite JSON constant: {token}")


def load_manifest(raw_bytes: bytes) -> dict:
    """Load and strictly validate wheelhouse/manifest.json."""
    try:
        text = raw_bytes.decode("utf-8")
        data = json.loads(
            text,
            object_pairs_hook=_strict_object_hook,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"Invalid wheelhouse manifest JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Manifest root must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION or type(data.get("schema_version")) is not int:
        raise ValueError("Unsupported wheelhouse manifest schema_version")
    if data.get("manifest_kind") != MANIFEST_KIND:
        raise ValueError("Unexpected wheelhouse manifest_kind")
    if data.get("hash_algorithm") != "sha256":
        raise ValueError("Unsupported wheelhouse hash_algorithm")
    wheels = data.get("wheels")
    if not isinstance(wheels, list) or not wheels:
        raise ValueError("Manifest wheels list must be non-empty")
    seen_files: set[str] = set()
    for entry in wheels:
        if not isinstance(entry, dict) or set(entry) != REQUIRED_WHEEL_FIELDS:
            raise ValueError("Invalid wheel entry fields in manifest.json")
        filename = entry["filename"]
        if not isinstance(filename, str) or filename in seen_files:
            raise ValueError(f"Duplicate or invalid wheel filename in manifest: {filename}")
        seen_files.add(filename)
        parsed = parse_wheel_filename(filename)
        for tag_key in ("python_tag", "abi_tag", "platform_tag"):
            if entry[tag_key] != parsed[tag_key]:
                raise ValueError(f"Manifest {tag_key} mismatch for {filename}")
        if type(entry["required"]) is not bool:
            raise ValueError(f"Invalid required flag for {filename}")
        if type(entry["size_bytes"]) is not int or entry["size_bytes"] <= 0:
            raise ValueError(f"Invalid size_bytes for {filename}")
        if not isinstance(entry["sha256"], str) or not SHA256_HEX_RE.fullmatch(entry["sha256"]):
            raise ValueError(f"Invalid sha256 digest for {filename}")
        if not isinstance(entry["requirements_file"], str) or not entry["requirements_file"]:
            raise ValueError(f"Invalid requirements_file for {filename}")
    return data


def render_manifest(data: dict) -> bytes:
    """Render canonical LF-only UTF-8 wheelhouse/manifest.json."""
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def parse_requirements_hashes(
    req_files: set[str],
    contents: dict[str, bytes] | None = None,
    root: Path | None = None,
) -> dict[str, set[str]]:
    """Extract pinned --hash=sha256 digests per requirements file."""
    result: dict[str, set[str]] = {}
    for req_file in sorted(req_files):
        raw: bytes | None = None
        if contents is not None and req_file in contents:
            raw = contents[req_file]
        elif root is not None:
            candidate = root / req_file
            if candidate.is_file():
                raw = candidate.read_bytes()
        if raw is None:
            raise ValueError(f"Missing requirements file referenced by manifest: {req_file}")
        text = raw.decode("utf-8").replace("\\\r\n", " ").replace("\\\n", " ")
        result[req_file] = set(REQ_HASH_RE.findall(text))
    return result


def verify_wheelhouse_contents(contents: dict[str, bytes], root: Path | None = None) -> dict:
    """Verify wheelhouse/*.whl against manifest.json, SHA256SUMS.txt, and requirements*.txt."""
    if "wheelhouse/manifest.json" not in contents:
        raise ValueError("Missing wheelhouse/manifest.json")
    if "wheelhouse/SHA256SUMS.txt" not in contents:
        raise ValueError("Missing wheelhouse/SHA256SUMS.txt")

    manifest = load_manifest(contents["wheelhouse/manifest.json"])
    sums = parse_sha256sums(contents["wheelhouse/SHA256SUMS.txt"])
    actual_wheels = {
        name.removeprefix("wheelhouse/"): data
        for name, data in contents.items()
        if name.startswith("wheelhouse/") and name.endswith(".whl")
    }
    if not actual_wheels:
        raise ValueError("No wheel files found in wheelhouse")

    manifest_by_name = {entry["filename"]: entry for entry in manifest["wheels"]}
    if set(actual_wheels) != set(manifest_by_name):
        raise ValueError("Wheel SHA-256 mismatch: wheelhouse files do not match manifest.json")
    if set(actual_wheels) != set(sums):
        raise ValueError("Wheel SHA-256 mismatch: wheelhouse files do not match SHA256SUMS.txt")

    req_files = {entry["requirements_file"] for entry in manifest["wheels"]}
    req_hashes = parse_requirements_hashes(req_files, contents=contents, root=root)

    verified_digests: dict[str, str] = {}
    groups: dict[str, int] = {}
    platforms: set[str] = set()
    for filename in sorted(actual_wheels):
        data = actual_wheels[filename]
        entry = manifest_by_name[filename]
        actual_sha = sha256(data).hexdigest()
        if len(data) != entry["size_bytes"] or actual_sha != entry["sha256"] or actual_sha != sums[filename]:
            raise ValueError(f"Wheel SHA-256 mismatch for {filename}")
        if actual_sha not in req_hashes[entry["requirements_file"]]:
            raise ValueError(
                f"Wheel SHA-256 mismatch: {filename} not pinned in {entry['requirements_file']}"
            )
        verified_digests[filename] = actual_sha
        groups[entry["group"]] = groups.get(entry["group"], 0) + 1
        platforms.add(entry["platform_tag"])

    return {
        "schema_version": manifest["schema_version"],
        "wheel_count": len(verified_digests),
        "platforms": sorted(platforms),
        "groups": dict(sorted(groups.items())),
        "digests": verified_digests,
    }


def collect_wheelhouse_from_disk(root: Path) -> dict[str, bytes]:
    """Read wheelhouse files and referenced requirements files from a workspace root."""
    wheelhouse_dir = root / "wheelhouse"
    contents: dict[str, bytes] = {}
    for path in sorted(wheelhouse_dir.iterdir()):
        if path.is_file() and (path.suffix == ".whl" or path.name in ("manifest.json", "SHA256SUMS.txt")):
            contents[f"wheelhouse/{path.name}"] = path.read_bytes()
    if "wheelhouse/manifest.json" in contents:
        manifest = load_manifest(contents["wheelhouse/manifest.json"])
        for req_file in {entry["requirements_file"] for entry in manifest["wheels"]}:
            req_path = root / req_file
            if req_path.is_file():
                contents[req_file] = req_path.read_bytes()
    return contents


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify ExcelLens offline wheelhouse manifest and hashes")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    try:
        contents = collect_wheelhouse_from_disk(args.root)
        summary = verify_wheelhouse_contents(contents, root=args.root)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
