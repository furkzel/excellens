# ExcelLens 3.1.0 — Workbook Intelligence

> **Release Status:** **v3.1.0** — Official offline final release (`https://github.com/furkzel/excellens/releases/tag/v3.1.0`). Available in two distribution options: **Option A** (`ExcelLens-v3.1.0-Windows.zip` + `.sha256`) and **Option B** (`ExcelLens-v3.1.0-Source.txt` + `.sha256`). Historical `v3.0.0`, `v2.0.0`, and `v1.0.0` releases remain preserved untouched.

- **Product Website**: https://furkzel.github.io/excellens/
- **GitHub Releases**: https://github.com/furkzel/excellens/releases/tag/v3.1.0
- **Option A — Windows Offline ZIP & SHA-256**: https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip · https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip.sha256
- **Option B — Plain Text Source Distribution & SHA-256**: https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source.txt · https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source.txt.sha256
- **Installation Guide (EN / TR)**: [docs/INSTALL.md](docs/INSTALL.md)
- **Source Repository**: https://github.com/furkzel/excellens
- **License & Notices**: [All Rights Reserved](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.txt)

**See the architecture behind your Excel workbooks.**

ExcelLens 3.1 is an **offline, read-only, local** desktop Workbook Intelligence application built with **PySide6 Essentials**, **python-calamine**, **openpyxl**, and **defusedxml**. Drop an `.xlsx` or `.xlsm` workbook to inspect worksheets, trace formula lineage, map cross-sheet and external workbook dependencies, and review explainable structural findings—without opening Microsoft Excel.

---

## Core Workflow & Capabilities

1. **Drop → Open**: Launch `ExcelLens.cmd` (drop a file onto the window, pick via dialog, or paste a local path—including quotes, spaces, Turkish/Unicode characters, and Windows long paths).
2. **Discover → Progressive Exploration**:
   - **Overview**: Executive KPI summary, native Qt distributions, heuristic roles, formula analytics (top functions, pattern diversity, nesting depth), and graph highlights.
   - **Worksheets**: Virtualized `QTableView` spreadsheet explorer (`ooxml_stream`, `python-calamine`, and `openpyxl` fallback) with formula bar, **Explore Lineage** action, and contextual **Cell & Formula Inspector** (clickable direct precedents).
3. **Understand → Dependency Workspace (4 Integrated Views)**:
   - **Workbook Map**: Deterministic `Precedent → Dependent` left-to-right graph with category colors, SCC cycle groups, zoom/pan/search/filter, explicit edge limits, and graph-theory metrics.
   - **Formula Lineage**: Bounded cell-level `Precedent → Focus → Dependent` tracing with compact range nodes and on-demand **"What depends on this?"** background reverse search.
   - **External Links**: Static inspection of OOXML `externalLink` parts, data connections, Power Query metadata, and hyperlinks with masked paths.
   - **Dependency Matrix**: Virtualized `Precedent × Dependent` heatmap distinguishing observed `0`, partial `?`, and restricted `🔒`.
   - **Findings**: Prioritized, coverage-labeled findings (`Fully Inspected`, `Leading-Region Bounded`, `Metadata Only`) with double-click navigation to authorized evidence.
4. **Extract → Safe Optional Export**: Stream authorized sheets or regions in bounded batches to **CSV (UTF-8, formula-prefix escaping)**, **SQLite**, or optional **DuckDB** using atomic staged output and collision/overwrite protection.

---

## Scope, Security & Known Limitations

- **Supported Formats**: Static `.xlsx` and `.xlsm` only. Encrypted/password-protected workbooks, legacy `.xls`, and binary `.xlsb` are unsupported.
- **Read-Only & Non-Executing**: Never modifies the source workbook. Never executes VBA macros, Power Query, or external connections, and never recalculates Excel formulas.
- **Privacy & Storage Boundaries**: Hidden, `veryHidden`, and protected sheets/rows/columns are not silently disclosed. External targets are never opened and absolute paths are masked. UNC shares, mapped drives, and reparse-point/OneDrive storage boundaries are enforced with clear explanations.
- **Bounded Discovery**: Default discovery inspects up to `200,000` cells per sheet / `1,500,000` cells per workbook (`Leading-Region Bounded`), with contextual **Inspect Further** up to `1,000,000` cells on a selected sheet.
- **Validated Runtime Matrix**: **Windows x64 + Python 3.13 (`3.13-win_amd64`)**.

---

## Distribution Options & Installation (Windows x64 · Python 3.13)

For full bilingual instructions (English & Türkçe), prerequisites, troubleshooting, and institutional approval notes, see [docs/INSTALL.md](docs/INSTALL.md). Neither option requires administrator privileges or endpoint protection changes.

### Option A — Windows Offline ZIP (Self-Contained)

Includes application source, `ExcelLens.cmd`, and the 6 hash-pinned runtime wheels (`defusedxml`, `PySide6-Essentials`, `shiboken6`, `python-calamine`, `openpyxl`, `et_xmlfile`).

```powershell
$PackageDir = 'C:\Approved\ExcelLens'
Set-Location $PackageDir
(Get-FileHash .\ExcelLens-v3.1.0-Windows.zip -Algorithm SHA256).Hash
Get-Content .\ExcelLens-v3.1.0-Windows.zip.sha256
Expand-Archive .\ExcelLens-v3.1.0-Windows.zip -DestinationPath .\App
Set-Location .\App

py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
```

### Option B — Plain Text Source Distribution (`ExcelLens-v3.1.0-Source.txt`)

Human-readable UTF-8 plain text containing the exact v3.1.0 source files (`6a851dc0f21243d955a7ea09fa5eca81f565fddd`), configuration, pinned dependency hashes, third-party notices, and setup steps—with **no binary wheels, DLLs, executables, archives, or Base64**. Because it is source-only, it **cannot by itself install binary dependencies** where those 6 packages are unavailable; provision the reviewed source files into an approved directory and point `$Wheelhouse` to an approved offline wheelhouse (or use an approved internal package index):

```powershell
Get-FileHash 'C:\Approved\ExcelLens\ExcelLens-v3.1.0-Source.txt' -Algorithm SHA256
Get-Content 'C:\Approved\ExcelLens\ExcelLens-v3.1.0-Source.txt.sha256'

Set-Location 'C:\Approved\ExcelLens\App'
$Wheelhouse = 'C:\Approved\ExcelLens\wheelhouse'
py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheelhouse" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
& $Python main.py --check
```

### Launch ExcelLens 3.1

- Desktop Explorer: double-click `ExcelLens.cmd` (or run `.\ExcelLens.cmd "C:\path\workbook.xlsx"`).
- Environment check: `.\Run.cmd --check`.

---

## Documentation

- [Installation & Deployment Guide (EN / TR)](docs/INSTALL.md)
- [Release Notes (v3.1.0)](docs/RELEASE_NOTES_v3.1.0.md)
- [Offline Dependencies & Licenses](docs/DEPENDENCIES.md) · [Third-Party Notices](THIRD_PARTY_NOTICES.txt)
- [Changelog](CHANGELOG.md)
