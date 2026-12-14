"""Build the wheel offline from the lockfile, with a build_id derived from its inputs."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys

NATIVE = Path(__file__).resolve().parents[2] / "native"


def inputs():
    named = ["Cargo.toml", "Cargo.lock", "pyproject.toml", "excellens_native.pyi"]
    return sorted([NATIVE / n for n in named] + list((NATIVE / "src").glob("*.rs")))


def build_id():
    total = hashlib.sha256()
    for path in inputs():
        total.update(path.relative_to(NATIVE).as_posix().encode() + b"\0")
        total.update(hashlib.sha256(path.read_bytes()).digest())
    return total.hexdigest()[:16]


def main(out):
    identity = build_id()
    env = {**os.environ, "EXCELLENS_BUILD_ID": identity}
    env["PATH"] = str(Path.home() / ".cargo" / "bin") + os.pathsep + env["PATH"]
    subprocess.run(["maturin", "build", "--release", "--locked", "--offline", "--out", str(Path(out).resolve())],
                   cwd=NATIVE, env=env, check=True)
    print("build_id", identity)


if __name__ == "__main__":
    main(sys.argv[1])
