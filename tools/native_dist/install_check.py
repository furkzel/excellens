"""Preflight the frozen v4 wheel set and verify the installed native identity."""

from importlib import metadata
import json
from pathlib import Path
import re
import sys


REQUIREMENTS = {
        "requirements.txt", "requirements-explorer.txt",
        "requirements-optional.txt", "requirements-native.txt",
        "requirements-v2.txt", "requirements-arrow.txt", "requirements-sql.txt", "requirements-experimental.txt",
}


def verify_requirement_pins(contents, manifest):
    groups = REQUIREMENTS
    if {entry["requirements_file"] for entry in manifest["wheels"]} != groups:
        raise ValueError("Unexpected offline requirement groups")
    for group in groups:
        raw = contents[group]
        pins = {}
        for line in raw.decode("utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!]+) --hash=sha256:([a-f0-9]{64})", line)
            if match is None or match[1].lower() in pins:
                raise ValueError("Invalid or duplicate offline requirement")
            pins[match[1].lower()] = (match[2], match[3])
        expected = {
            entry["package"].lower(): (entry["version"], entry["sha256"])
            for entry in manifest["wheels"] if entry["requirements_file"] == group
        }
        if pins != expected:
            raise ValueError("Requirement pin does not match the wheel manifest")


def preflight(root, wheelhouse):
    sys.path.insert(0, str(root))
    from tools.wheel_manifest import load_manifest, verify_wheelhouse_contents

    if root.resolve(strict=True) != root or wheelhouse.resolve(strict=True) != wheelhouse:
        raise ValueError("Use direct local application and wheelhouse directories")
    contents = {}
    for file in wheelhouse.iterdir():
        if file.name in {"manifest.json", "SHA256SUMS.txt"} or file.suffix.lower() == ".whl":
            if file.resolve(strict=True) != file or not file.is_file():
                raise ValueError("Redirected or invalid wheelhouse file")
            contents[f"wheelhouse/{file.name}"] = file.read_bytes()
    manifest = load_manifest(contents["wheelhouse/manifest.json"])
    for group in REQUIREMENTS:
        file = root / group
        if file.resolve(strict=True) != file:
            raise ValueError("Redirected requirements file")
        contents[group] = file.read_bytes()
    verify_requirement_pins(contents, manifest)
    identity = json.loads((root / "native-build.json").read_bytes())
    native_entries = [entry for entry in manifest["wheels"] if entry["group"] == "native"]
    if len(native_entries) != 1:
        raise ValueError("Expected one native wheel")
    native = native_entries[0]
    if (
        native["filename"] != "excellens_native-4.0.0.dev4-cp313-cp313-win_amd64.whl"
        or native["version"] != identity["version"]
        or native["sha256"] != identity["sha256"]
        or not native["required"]
        or native["requirements_file"] != "requirements-native.txt"
    ):
        raise ValueError("Native wheel identity or ABI mismatch")
    verify_wheelhouse_contents(contents)


def installed(root):
    import excellens_native

    identity = json.loads((root / "native-build.json").read_bytes())
    capabilities = excellens_native.capabilities()
    if capabilities["engine_version"] != identity["version"] or metadata.version("excellens-native") != identity["version"] or any(
        capabilities[key] != identity[key] for key in ("api", "schema", "build_id")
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
        print(f"Native verification failed ({type(error).__name__}). Check the approved wheel set and runtime prerequisites.", file=sys.stderr)
        raise SystemExit(4) from None
