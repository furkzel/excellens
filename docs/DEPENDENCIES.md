# Offline Dependencies & Licenses (ExcelLens 3.1.0)

## Default Explorer Runtime Wheels (6 wheels in `ExcelLens-v3.1.0-Windows.zip`)

| Wheel | Version | Group | Platform / ABI | SHA-256 | License |
|---|---|---|---|---|---|
| `defusedxml` | 0.7.1 | core | `py2.py3-none-any` | `a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61` | PSFL |
| `PySide6-Essentials` | 6.12.1 | explorer | `cp310-abi3-win_amd64` | `b5b31abbf2d5c64e8b756d81b198744ef62b0a3c47f0e33ca87523fdd369a9ea` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `shiboken6` | 6.12.1 | explorer | `cp310-abi3-win_amd64` | `2f1946526681a6b18c5cb9bc3dd40c30d1eb1e074d5ae092ab05ecdd9b50b8ff` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `python-calamine` | 0.10.0 | explorer | `cp313-cp313-win_amd64` | `dae9518a2201dd1e28c6e50fa599407c29bf39948c28bad25febf09b70460fde` | MIT |
| `openpyxl` | 3.1.5 | optional | `py2.py3-none-any` | `5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2` | MIT |
| `et_xmlfile` | 2.0.0 | optional | `py3-none-any` | `7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa` | MIT |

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

- **Option A — Windows Offline ZIP (`ExcelLens-v3.1.0-Windows.zip`):** Extract the ZIP and install from the bundled `.\wheelhouse` folder:

```powershell
py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
```

- **Option B — Plain Text Source Distribution (`ExcelLens-v3.1.0-Source.txt`):** The plain-text distribution contains source, configuration, and pinned hashes only (no binary wheels). Provision the reviewed source files into an approved directory and point `$Wheels` to an institutionally approved offline wheelhouse containing the 6 wheels above (or replace `--no-index --find-links "$Wheels"` with `--index-url "<ApprovedInternalIndexUrl>"`).

See [INSTALL.md](INSTALL.md) for bilingual (EN / TR) installation and troubleshooting instructions, and [THIRD_PARTY_NOTICES.txt](../THIRD_PARTY_NOTICES.txt) for third-party redistribution notices.
