# Historical packaging only

For current installation use [pip](../docs/installation.md). The original kit, installer scripts and input records are preserved at [the distribution snapshot](https://github.com/furkzel/excellens/tree/c3ced40c9fa6851b2a5cd37c0b41cf25ea0ed9b3). Use that revision for historical reproduction, including the archived native wheel. The repository checksum list on main tracks current source files.
# Approved-input packaging

Use the licensed Visual Studio Community 2022 native wheel (SHA-256 `09093b1e344a87836e344de503e98a5d2f3a779973ee780bfe6c337c1e70cec8`, build_id `40516af3b888a726`) rebuilt from unchanged `native/` source with locked dependencies. Use CPython 3.13.17 x64 on Windows in the repository root. In PowerShell, set `$wheel` to its absolute path and choose a fresh output directory outside the repository.

~~~powershell
python -I -B .\release\package_public.py --native-wheel $wheel --output ..\Repacked
if ($LASTEXITCODE) { throw 'Packaging failed' }
foreach ($line in Get-Content .\release\packages.sha256) {
    $digest,$name = $line -split '  ',2
    if ((Get-FileHash "..\Repacked\$name").Hash -ne $digest) { throw $name }
}
~~~

The source of record is the repository tree. `public-inputs.json` pins the application and kit text inputs. `native-build.json` records the Community 2022 build provenance (`17.14.46` / `17.14.37930.15`, MSVC `14.44.35207`, `cl` `19.44.35230`, `link` `14.44.35230.0`, Windows SDK `10.0.26100.0`, Rust `1.100.1`, Maturin `1.16.0`, CPython `3.13.17` x64). Keep original bytes, Python and compression versions. Only `release/package_public.py` creates the upstream-acquisition variant. Never package the recipient's offline set in a public release.


