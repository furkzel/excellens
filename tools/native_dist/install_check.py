"""Preflight the frozen v4.0.1 wheel set (CPython 3.13 & 3.15) and verify native identity."""

from hashlib import sha256
from importlib import metadata
import json
from pathlib import Path
import re
import sys
import sysconfig


REQUIREMENTS = {
    "requirements.txt", "requirements-explorer.txt",
    "requirements-optional.txt", "requirements-native.txt",
    "requirements-v2.txt", "requirements-arrow.txt", "requirements-sql.txt", "requirements-experimental.txt",
}
SUPPORTED_PYTHONS = {(3, 13): "cp313", (3, 15): "cp315"}
REQ_LINE_RE = re.compile(
    r"^(?P<pkg>[A-Za-z0-9_.-]+)==(?P<ver>[A-Za-z0-9_.+!]+)"
    r"(?:\s*;\s*python_version\s*==\s*['\"](?P<pyver>[0-9]+\.[0-9]+)['\"])?"
    r"(?P<hashes>(?:\s+--hash=sha256:[a-f0-9]{64})+)$"
)
HASH_RE = re.compile(r"--hash=sha256:([a-f0-9]{64})")


def current_target():
    if sys.implementation.name != "cpython":
        raise ValueError("Unsupported Python implementation; standard CPython 3.13 or 3.15 x64 is required")
    if sysconfig.get_platform() != "win-amd64":
        raise ValueError("Unsupported platform; Windows x64 (win-amd64) is required")
    if sysconfig.get_config_var("Py_GIL_DISABLED"):
        raise ValueError("Free-threaded CPython builds are unsupported; use standard GIL-enabled CPython 3.13 or 3.15 x64")
    tag = SUPPORTED_PYTHONS.get(sys.version_info[:2])
    if tag is None:
        raise ValueError(f"Unsupported Python {sys.version_info.major}.{sys.version_info.minor}; use CPython 3.13 or 3.15 x64")
    return tag, f"{sys.version_info.major}.{sys.version_info.minor}"


def parse_logical_lines(raw_bytes):
    text = raw_bytes.decode("utf-8").replace("\r\n", "\n")
    logical = []
    buf = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        if stripped.endswith("\\"):
            buf += stripped[:-1].strip() + " "
        else:
            buf += stripped
            logical.append(buf.strip())
            buf = ""
    if buf.strip():
        logical.append(buf.strip())
    return logical


def verify_requirement_pins(contents, manifest, py_ver):
    groups = REQUIREMENTS
    if {entry["requirements_file"] for entry in manifest["wheels"]} != groups:
        raise ValueError("Unexpected offline requirement groups")
    for group in groups:
        pins = {}
        for line in parse_logical_lines(contents[group]):
            match = REQ_LINE_RE.fullmatch(line)
            if match is None:
                raise ValueError(f"Invalid offline requirement line in {group}")
            marker = match.group("pyver")
            if marker is not None and marker != py_ver:
                continue
            pkg = match.group("pkg").lower()
            if pkg in pins:
                raise ValueError(f"Duplicate offline requirement {pkg} in {group}")
            pins[pkg] = (match.group("ver"), set(HASH_RE.findall(match.group("hashes"))))
        expected = {
            entry["package"].lower(): (entry["version"], entry["sha256"])
            for entry in manifest["wheels"] if entry["requirements_file"] == group
        }
        if set(pins) != set(expected):
            raise ValueError(f"Requirement package set mismatch in {group}")
        for pkg, (exp_ver, exp_hash) in expected.items():
            got_ver, got_hashes = pins[pkg]
            if got_ver != exp_ver or exp_hash not in got_hashes:
                raise ValueError(f"Requirement pin mismatch for {pkg} in {group}")


def target_identity(root, target_tag):
    raw = json.loads((root / "native-build.json").read_bytes())
    targets = raw.get("targets")
    if isinstance(targets, dict) and target_tag in targets:
        return targets[target_tag]
    if target_tag == "cp313" and "version" in raw:
        return raw
    raise ValueError(f"Missing native build identity for {target_tag}")


def preflight(root, wheelhouse):
    target_tag, py_ver = current_target()
    sys.path.insert(0, str(root))
    from tools.wheel_manifest import load_manifest, parse_sha256sums

    if root.resolve(strict=True) != root or wheelhouse.resolve(strict=True) != wheelhouse:
        raise ValueError("Use direct local application and wheelhouse directories")
    files = {}
    for file in wheelhouse.iterdir():
        if file.name in {"manifest.json", "manifest-cp313.json", "manifest-cp315.json", "SHA256SUMS.txt"} or file.suffix.lower() == ".whl":
            if file.resolve(strict=True) != file or not file.is_file():
                raise ValueError("Redirected or invalid wheelhouse file")
            files[file.name] = file.read_bytes()

    if "SHA256SUMS.txt" not in files:
        raise ValueError("Missing wheelhouse SHA256SUMS.txt")
    sums = parse_sha256sums(files["SHA256SUMS.txt"])
    actual_wheels = {name: data for name, data in files.items() if name.endswith(".whl")}
    if not actual_wheels or set(actual_wheels) != set(sums):
        raise ValueError("Wheelhouse files do not match SHA256SUMS.txt")
    for name, data in actual_wheels.items():
        if sha256(data).hexdigest() != sums[name]:
            raise ValueError(f"Wheel SHA-256 mismatch for {name}")

    manifest_name = f"manifest-{target_tag}.json"
    if manifest_name not in files:
        manifest_name = "manifest.json"
    if manifest_name not in files:
        raise ValueError(f"Missing wheelhouse manifest for {target_tag}")
    manifest = load_manifest(files[manifest_name])

    req_contents = {}
    for group in REQUIREMENTS:
        file = root / group
        if file.resolve(strict=True) != file:
            raise ValueError("Redirected requirements file")
        req_contents[group] = file.read_bytes()
    verify_requirement_pins(req_contents, manifest, py_ver)

    identity = target_identity(root, target_tag)
    native_entries = [entry for entry in manifest["wheels"] if entry["group"] == "native"]
    if len(native_entries) != 1:
        raise ValueError("Expected one native wheel")
    native = native_entries[0]
    if (
        native["filename"] != identity["filename"]
        or native["version"] != identity["version"]
        or native["sha256"] != identity["sha256"]
        or not native["required"]
        or native["requirements_file"] != "requirements-native.txt"
    ):
        raise ValueError("Native wheel identity or ABI mismatch")

    for entry in manifest["wheels"]:
        fn = entry["filename"]
        if fn not in actual_wheels:
            raise ValueError(f"Missing required wheel for {target_tag}: {fn}")
        data = actual_wheels[fn]
        if len(data) != entry["size_bytes"] or sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError(f"Manifest integrity mismatch for {fn}")


def installed(root):
    target_tag, _ = current_target()
    import excellens_native

    identity = target_identity(root, target_tag)
    capabilities = excellens_native.capabilities()
    if (
        capabilities["engine_version"] != identity["version"]
        or metadata.version("excellens-native") != identity["version"]
        or any(capabilities[key] != identity[key] for key in ("api", "schema", "build_id"))
    ):
        raise ValueError("Installed native API, schema or build identity mismatch")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "preflight":
            preflight(Path(sys.argv[2]), Path(sys.argv[3]))
        elif len(sys.argv) == 3 and sys.argv[1] == "installed":
            installed(Path(sys.argv[2]))
        else:
            raise ValueError("Invalid native verification command")
    except Exception as error:
        print(f"Native verification failed ({type(error).__name__}): {error}", file=sys.stderr)
        raise SystemExit(4) from None
