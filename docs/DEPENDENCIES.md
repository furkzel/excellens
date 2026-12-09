# Offline Dependencies & Licenses (ExcelLens 3.0)

## Default Explorer Runtime Wheels (6 wheels in `ExcelLens-v3.0.0-Windows.zip`)

| Wheel | Version | Group | Platform / ABI | License |
|---|---|---|---|---|
| `defusedxml` | 0.7.1 | core | `py2.py3-none-any` | PSFL |
| `PySide6-Essentials` | 6.12.1 | explorer | `cp310-abi3-win_amd64` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `shiboken6` | 6.12.1 | explorer | `cp310-abi3-win_amd64` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `python-calamine` | 0.10.0 | explorer | `cp313-cp313-win_amd64` | MIT |
| `openpyxl` | 3.1.5 | optional | `py2.py3-none-any` | MIT |
| `et_xmlfile` | 2.0.0 | optional | `py3-none-any` | MIT |

## Optional / Legacy V2 Wheels (in source repo `wheelhouse/`, excluded from default Explorer ZIP)

| Wheel | Version | Group | Platform / ABI | License |
|---|---|---|---|---|
| `duckdb` | 2.0.1 | v2-engine | `cp312-abi3-win_amd64` | Apache-2.0 / MIT |
| `polars` | 2.2.0 | v2-engine | `py3-none-any` | MIT |
| `polars-runtime-32` | 2.2.0 | v2-engine | `cp311-abi3-win_amd64` | MIT |
| `pyarrow` | 26.0.1 | v2-arrow | `cp313-cp313-win_amd64` | Apache-2.0 |
| `sqlglot` | 27.0.0 | sql | `py3-none-any` | MIT |
| `fastexcel` | 0.22.0 | v2-experimental | `cp311-abi3-win_amd64` | MIT |

## Offline Installation (Windows x64 · Python 3.13)

```powershell
python -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
```

See [THIRD_PARTY_NOTICES.txt](../THIRD_PARTY_NOTICES.txt) for third-party redistribution notices.
