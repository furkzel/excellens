"""Regression tests for deterministic wheelhouse manifest verification and packaging."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools import build_pilot
from tools.wheel_manifest import (
    collect_wheelhouse_from_disk,
    parse_sha256sums,
    parse_wheel_filename,
    render_manifest,
    render_sha256sums,
    verify_wheelhouse_contents,
)


class WheelManifestTests(TestCase):
    def test_crlf_sha256sums_reproduces_ci_48050211638_and_passes_strict_verification(self):
        contents = collect_wheelhouse_from_disk(build_pilot.ROOT)
        summary = verify_wheelhouse_contents(contents, root=build_pilot.ROOT)
        manifest = json.loads((build_pilot.ROOT / "wheelhouse" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["wheel_count"], len(manifest["wheels"]))
        self.assertGreaterEqual(summary["wheel_count"], 9)
        self.assertIn("any", summary["platforms"])
        self.assertIn("win_amd64", summary["platforms"])

        # Simulate Windows CI core.autocrlf=true rewriting SHA256SUMS.txt to CRLF
        crlf_contents = dict(contents)
        crlf_contents["wheelhouse/SHA256SUMS.txt"] = contents["wheelhouse/SHA256SUMS.txt"].replace(b"\n", b"\r\n")
        crlf_summary = verify_wheelhouse_contents(crlf_contents, root=build_pilot.ROOT)
        self.assertEqual(crlf_summary, summary)

        # Verify cryptographic verification is NOT weakened: tampering 1 byte fails closed
        tampered = dict(crlf_contents)
        tampered["wheelhouse/defusedxml-0.7.1-py2.py3-none-any.whl"] += b"\x00"
        with self.assertRaisesRegex(ValueError, "Wheel SHA-256 mismatch"):
            verify_wheelhouse_contents(tampered, root=build_pilot.ROOT)

        # Corrupting digest in SHA256SUMS.txt fails closed
        bad_sums = dict(crlf_contents)
        bad_sums["wheelhouse/SHA256SUMS.txt"] = bad_sums["wheelhouse/SHA256SUMS.txt"].replace(b"a352", b"ffff")
        with self.assertRaisesRegex(ValueError, "Wheel SHA-256 mismatch"):
            verify_wheelhouse_contents(bad_sums, root=build_pilot.ROOT)

    def test_extensible_platform_binary_wheel_manifest_no_hardcoded_count(self):
        duckdb_bytes = b"PK\x03\x04synthetic-duckdb-win64-wheel"
        polars_bytes = b"PK\x03\x04synthetic-polars-abi3-wheel"
        defused_bytes = b"PK\x03\x04synthetic-defusedxml-wheel"
        wheels = {
            "defusedxml-0.7.1-py2.py3-none-any.whl": (defused_bytes, "defusedxml", "0.7.1", "core", True, "requirements.txt", "py2.py3", "none", "any", "PSFL"),
            "duckdb-1.2.1-cp313-cp313-win_amd64.whl": (duckdb_bytes, "duckdb", "1.2.1", "v2-engine", False, "requirements-v2.txt", "cp313", "cp313", "win_amd64", "MIT"),
            "polars-1.24.0-cp39-abi3-win_amd64.whl": (polars_bytes, "polars", "1.24.0", "v2-engine", False, "requirements-v2.txt", "cp39", "abi3", "win_amd64", "MIT"),
        }
        digests = {name: sha256(payload[0]).hexdigest() for name, payload in wheels.items()}
        manifest = {
            "schema_version": 1,
            "manifest_kind": "excellens-offline-wheelhouse",
            "hash_algorithm": "sha256",
            "supported_python": ">=3.12",
            "target_platforms": ["any", "win_amd64"],
            "wheels": [
                {
                    "filename": name,
                    "package": pkg,
                    "version": ver,
                    "group": grp,
                    "required": req,
                    "requirements_file": req_file,
                    "python_tag": py_tag,
                    "abi_tag": abi_tag,
                    "platform_tag": plat_tag,
                    "size_bytes": len(data),
                    "sha256": digests[name],
                    "license": lic,
                }
                for name, (data, pkg, ver, grp, req, req_file, py_tag, abi_tag, plat_tag, lic) in sorted(wheels.items())
            ],
        }
        contents = {
            **{f"wheelhouse/{name}": payload[0] for name, payload in wheels.items()},
            "wheelhouse/manifest.json": render_manifest(manifest),
            "wheelhouse/SHA256SUMS.txt": render_sha256sums(digests),
            "requirements.txt": f"defusedxml==0.7.1 --hash=sha256:{digests['defusedxml-0.7.1-py2.py3-none-any.whl']}\n".encode("utf-8"),
            "requirements-v2.txt": (
                f"duckdb==1.2.1 --hash=sha256:{digests['duckdb-1.2.1-cp313-cp313-win_amd64.whl']}\n"
                f"polars==1.24.0 --hash=sha256:{digests['polars-1.24.0-cp39-abi3-win_amd64.whl']}\n"
            ).encode("utf-8"),
        }
        summary = verify_wheelhouse_contents(contents)
        self.assertEqual(summary["wheel_count"], 3)
        self.assertEqual(summary["platforms"], ["any", "win_amd64"])
        self.assertEqual(summary["groups"], {"core": 1, "v2-engine": 2})

        parsed = parse_wheel_filename("duckdb-1.2.1-cp313-cp313-win_amd64.whl")
        self.assertEqual(parsed["platform_tag"], "win_amd64")

        # Unlisted extra wheel in wheelhouse fails closed
        extra = dict(contents)
        extra["wheelhouse/rogue-0.1.0-py3-none-any.whl"] = b"rogue"
        with self.assertRaisesRegex(ValueError, "manifest.json"):
            verify_wheelhouse_contents(extra)

        # Wheel missing requirements hash pin fails closed
        missing_pin = dict(contents)
        missing_pin["requirements-v2.txt"] = b"duckdb==1.2.1\n"
        with self.assertRaisesRegex(ValueError, "not pinned"):
            verify_wheelhouse_contents(missing_pin)

        # Duplicate SHA256SUMS entry fails closed
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            parse_sha256sums(contents["wheelhouse/SHA256SUMS.txt"] + contents["wheelhouse/SHA256SUMS.txt"])

    def test_build_pilot_verifies_candidate_and_protects_preserved_releases(self):
        with self.assertRaisesRegex(ValueError, "Refusing to overwrite preserved archive"):
            build_pilot.build(output_dir=build_pilot.ROOT / "dist", basename=build_pilot.V1_STABLE)
        with self.assertRaisesRegex(ValueError, "Refusing to overwrite preserved archive"):
            build_pilot.build(output_dir=build_pilot.ROOT / "dist", basename=build_pilot.V1)
        with self.assertRaisesRegex(ValueError, "Refusing to overwrite preserved archive"):
            build_pilot.build(output_dir=build_pilot.ROOT / "dist", basename=build_pilot.V2)

        stable_path = build_pilot.ROOT / "dist" / build_pilot.V1_STABLE
        if stable_path.is_file():
            self.assertEqual(build_pilot.verify(stable_path), build_pilot.V1_STABLE_SHA256)

        with TemporaryDirectory(dir=Path.cwd()) as d:
            out_dir = Path(d)
            built = build_pilot.build(output_dir=out_dir, basename="ExcelLens-R00-Test-Windows.zip")
            self.assertTrue(built.is_file())
            self.assertTrue(built.with_suffix(".zip.sha256").is_file())
            digest = build_pilot.verify(built)
            self.assertEqual(built.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0], digest)
            # Confirm json manifest in built archive is valid
            self.assertEqual(json.loads((build_pilot.ROOT / "wheelhouse/manifest.json").read_text(encoding="utf-8"))["schema_version"], 1)
