# Build requirements (for DIST)

The dev4 candidate uses the local locked offline build below. Updating the native inputs changes the build ID. Update the adapter and DIST pins together after verifying wheel identity.

```
python tools/native_core/build_wheel.py <output-directory>
```

Runs `maturin build --release --locked --offline` and stamps `build_id` with a hash of the build inputs.

| Item | T02 build environment |
| --- | --- |
| Rust | 1.100.1, `x86_64-pc-windows-msvc` |
| Linker and SDK | Visual Studio 2022 Build Tools, Windows SDK 10.0.26100.0 |
| maturin | 1.16.0 |
| Python | CPython 3.13.17 x64 |

For an offline rebuild elsewhere, vendor the crates in `Cargo.lock` (`cargo vendor`); none are vendored here.
Build tools carry no fee to rustup or the crates; Microsoft's build tool licence terms restrict some
organizations, which the owner must confirm.

## Dependencies

| Crate | Why |
| --- | --- |
| `pyo3` 0.25.1 (and its locked dependencies) | Python binding with GIL release |

No XML or ZIP crate. Tokenizing uses the Expat bundled with CPython through `pyexpat.expat_CAPI` (the parser
PA01 uses), and Python's `Package` owns ZIP inflation and its checks. The wheel therefore requires CPython's
standard `pyexpat`, and refuses to start if the capsule layout does not match.

The wheel embeds maturin's CycloneDX SBOM. Licences should be read from it and verified by DIST.
