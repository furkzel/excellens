# ExcelLens 3.1.0 — Workbook Intelligence

> **Release Status:** **v3.1.0** — Official offline final release (`https://github.com/furkzel/excellens/releases/tag/v3.1.0`). Windows archive: `ExcelLens-v3.1.0-Windows.zip` (+ `.sha256` sidecar). Historical `v3.0.0`, `v2.0.0`, and `v1.0.0` releases remain preserved untouched.

- **Product Website**: https://furkzel.github.io/excellens/
- **GitHub Releases**: https://github.com/furkzel/excellens/releases/tag/v3.1.0
- **Direct Download (v3.1.0 ZIP & SHA-256)**: https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip · https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip.sha256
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

## Offline Installation & Launch (Windows x64 · Python 3.13)

1. **Verify SHA-256 and extract `ExcelLens-v3.1.0-Windows.zip`**:

```powershell
$PackageDir = 'C:\Approved\ExcelLens'
Set-Location $PackageDir
Get-FileHash .\ExcelLens-v3.1.0-Windows.zip -Algorithm SHA256
Get-Content .\ExcelLens-v3.1.0-Windows.zip.sha256
Expand-Archive .\ExcelLens-v3.1.0-Windows.zip -DestinationPath .\App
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

3. **Launch ExcelLens 3.1**:
   - Desktop Explorer: double-click `ExcelLens.cmd` (or run `.\ExcelLens.cmd "C:\path\workbook.xlsx"`).
   - Environment check: `.\Run.cmd --check`.

---

## Documentation

- [Release Notes (v3.1.0)](docs/RELEASE_NOTES_v3.1.0.md)
- [Offline Dependencies & Licenses](docs/DEPENDENCIES.md) · [Third-Party Notices](THIRD_PARTY_NOTICES.txt)
- [Changelog](CHANGELOG.md)
