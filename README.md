# ExcelLens 3.0.0 — Workbook Explorer

> **Release Status:** **v3.0.0** — Official offline release (`https://github.com/furkzel/excellens/releases/tag/v3.0.0`). Windows archive: `ExcelLens-v3.0.0-Windows.zip` (+ `.sha256` sidecar). Historical `v2.0.0` and `v1.0.0` releases remain preserved untouched.

- **Product Website**: https://furkzel.github.io/excellens/
- **GitHub Releases**: https://github.com/furkzel/excellens/releases/tag/v3.0.0
- **Direct Download (v3.0.0 ZIP & SHA-256)**: https://github.com/furkzel/excellens/releases/download/v3.0.0/ExcelLens-v3.0.0-Windows.zip · https://github.com/furkzel/excellens/releases/download/v3.0.0/ExcelLens-v3.0.0-Windows.zip.sha256
- **Source Repository**: https://github.com/furkzel/excellens
- **License & Notices**: [All Rights Reserved](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.txt)

**Explore large and complex Excel workbooks without opening Microsoft Excel.**

ExcelLens 3.0 is an **offline, read-only, local** desktop Workbook Explorer built with **PySide6 Essentials**, **python-calamine**, **openpyxl**, and **defusedxml**. Drop an `.xlsx` or `.xlsm` workbook onto the window and explore its sheets, formulas, structure, dependencies, and findings immediately—with no mandatory setup screens, output folders, or external services.

---

## Core Workflow & Capabilities

1. **Open**: Launch `ExcelLens.cmd` (or drop a file onto the window, choose via file picker, or paste a local path—including quotes, spaces, Turkish/Unicode characters, and Windows long paths).
2. **Stage 1 — Immediate Inventory**: Validates ZIP/OOXML security bounds and displays workbook size, visible vs. restricted sheets, tables, pivots, charts, and named ranges.
3. **Stage 2 & 3 — Progressive Exploration**:
   - **Overview**: Executive KPI summary with lightweight native Qt distribution charts and coverage indicators.
   - **Worksheets**: Virtualized `QTableView` spreadsheet explorer (`ooxml_stream`, `python-calamine`, and `openpyxl` read-only fallback) with pagination, formula vs. cached-value inspection, region selection, in-page search, and copy support.
   - **Dependencies**: Native Qt sheet-level formula reference graph (`QGraphicsView`) showing static formula links, external workbook references, and dynamic/unresolved formulas (`INDIRECT`, `OFFSET`, `FILTER`).
   - **Findings**: Coverage-labeled findings (`Exact`, `Sampled`, `Metadata`) covering formula errors, missing formula caches, mixed column types, duplicate headers/row candidates, and restricted/unsupported objects.
4. **Optional Data Extraction**: Export selected accessible sheets or detected regions to **CSV (UTF-8)**, **SQLite** (with `_excellens_provenance`), or **DuckDB** (if installed).

---

## Scope, Security & Known Limitations

- **Supported Formats**: Static `.xlsx` and `.xlsm` only. Encrypted/password-protected workbooks, legacy `.xls`, and binary `.xlsb` are unsupported.
- **Read-Only & Non-Executing**: Never modifies the source workbook. Never executes VBA macros, Power Query, or external connections, and never recalculates Excel formulas.
- **Privacy & Storage Boundaries**: Hidden, `veryHidden`, and protected sheets/rows/columns are not silently disclosed. Corporate UNC, mapped-drive, and reparse-point/OneDrive storage boundaries are respected and clearly explained if blocked.
- **Bounded Interactive Discovery**: Discovery scans up to `200,000` cells per sheet / `1,500,000` cells per workbook and labels bounded metrics honestly as `Sampled`.
- **Validated Runtime Matrix**: **Windows x64 + Python 3.13 (`3.13-win_amd64`)**.

---

## Offline Installation & Launch (Windows x64 · Python 3.13)

1. **Verify SHA-256 and extract `ExcelLens-v3.0.0-Windows.zip`**:

```powershell
$PackageDir = 'C:\Approved\ExcelLens'
Set-Location $PackageDir
Get-FileHash .\ExcelLens-v3.0.0-Windows.zip -Algorithm SHA256
Get-Content .\ExcelLens-v3.0.0-Windows.zip.sha256
Expand-Archive .\ExcelLens-v3.0.0-Windows.zip -DestinationPath .\App
Set-Location .\App
```

2. **Create a clean `.venv` and install the 6 pinned offline wheels (`requirements.txt`, `requirements-optional.txt`, `requirements-explorer.txt`)**:

```powershell
python -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
```

3. **Launch ExcelLens 3.0**:
   - Desktop Explorer: double-click `ExcelLens.cmd` (or run `.\ExcelLens.cmd "C:\path\workbook.xlsx"`).
   - Environment check: `.\Run.cmd --check`.

---

## Documentation

- [Release Notes (v3.0.0)](docs/RELEASE_NOTES_v3.0.0.md)
- [Offline Dependencies & Licenses](docs/DEPENDENCIES.md) · [Third-Party Notices](THIRD_PARTY_NOTICES.txt)
- [Changelog](CHANGELOG.md)
