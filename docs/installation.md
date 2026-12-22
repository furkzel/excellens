# ExcelLens 4.0.4 on Windows x64

Use standard GIL-enabled CPython 3.13 or 3.15 with pyexpat, VCRUNTIME140.dll and UCRT. Run PowerShell in a fresh folder. Check that python selects the intended interpreter.

## Connected

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install excellens==4.0.4
```

## Offline

On a connected computer choose one download command. The app wheel alone lacks third-party dependencies. pip collects them and [excellens-native](https://pypi.org/project/excellens-native/) automatically.

### Target 3.15

```powershell
python -m pip download excellens==4.0.4 --only-binary=:all: --platform win_amd64 --python-version 3.15 --implementation cp --abi cp315 -d .\wheelhouse
```
### Target 3.13

```powershell
python -m pip download excellens==4.0.4 --only-binary=:all: --platform win_amd64 --python-version 3.13 --implementation cp --abi cp313 -d .\wheelhouse
```

Transfer the wheelhouse folder intact. On the offline computer use the matching interpreter from the parent folder. pip skips incompatible wheel tags and unrelated files. No manifest or separate launcher is required.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-index --only-binary=:all: --find-links .\wheelhouse excellens==4.0.4
```
## Upgrade an existing 4.0.3 or 4.0.2 installation offline

Close ExcelLens. Add only `excellens-4.0.4-py3-none-any.whl` to the wheelhouse you already have. The native engine and all other packages stay as they are. Run this from the folder of the existing installation and adapt the two paths if needed.

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install --no-index --only-binary=:all: --find-links ".\ExcelLens-Wheelhouse" "excellens==4.0.4"
& $python -m pip check
```

To return to the previous version, keep the 4.0.3 application wheel in the same folder:

```powershell
& $python -m pip install --no-index --only-binary=:all: --find-links ".\ExcelLens-Wheelhouse" "excellens==4.0.3"
```

## Launch after either installation

```powershell
.\.venv\Scripts\excellens-gui.exe
```

## Verify

Native processing is enabled by default. Remove any previous EXCELLENS_NATIVE override set to off or 0 in your session.

```powershell
.\.venv\Scripts\python.exe -c "from src.explorer.native_adapter import probe_native_engine; print(probe_native_engine())" 
```

Expect enabled=True and backend='native'. The application is 4.0.4 and excellens-native is 4.0.2. The embedded engine on 3.13 is 4.0.0.dev4 (40516af3b888a726), on 3.15 it is 4.0.1 (01ab2ff5d10321c5). See [original build records](../native-build.json) for compiled module hashes. The release checksums cover the repackaged wheels.
