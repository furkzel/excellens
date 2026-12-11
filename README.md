# ExcelLens 3.2.1 — Precision Bento & Universal Discovery

**Maximum Intelligence. Maximum Performance. Minimum Complexity.**

ExcelLens is an **offline, read-only, local** desktop spreadsheet reverse-engineering application built with **PySide6 Essentials**, **python-calamine**, **openpyxl**, and **defusedxml**. Drop any previously unseen `.xlsx` or `.xlsm` workbook to discover, inspect, explain, and structurally understand its architecture without opening Microsoft Excel.

- **Product Website**: https://furkzel.github.io/excellens/
- **GitHub Release (v3.2.1)**: https://github.com/furkzel/excellens/releases/tag/v3.2.1
- **Source Repository**: https://github.com/furkzel/excellens
- **Installation Guides**: [INSTALL_EN.txt](INSTALL_EN.txt) · [INSTALL_TR.txt](INSTALL_TR.txt) · [docs/INSTALL.md](docs/INSTALL.md)
- **License & Notices**: [All Rights Reserved](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.txt)

---

## Core Capabilities (v3.2.1)

1. **Shared Session & Adaptive Resource Manager**: Single read-only `WorkbookSession` with bounded LRU page/observation/X-Ray/AST caches, string/formula interning, optional isolated temporary disk cache (`PRAGMA max_page_count`), and automatic abandoned-session cleanup.
2. **Progressive Scanning**: **Quick Scan** (immediate inventory + Page 0), **Adaptive Scan** (background discovery yielding to interactive navigation/search), and **Deep Scan** (user-triggered sparse traversal up to 1,000,000 cells/sheet for distant populated regions).
3. **Universal Mechanical Scanner & Region Discovery**: Domain-independent multi-signal segmentation (`conventional_table`, `cross_tab_matrix`, `triangular_structure`, `transposed_table`, `multi_level_header`, `merged_header`, `repeated_block`, `parameter_region`, `formula_dense_region`, `summary_region`, `sparse_structure`, `free_form`) plus session-scoped **Manual Regions** and explicit preservation of numeric zero vs empty vs empty string vs placeholder text vs Excel error vs missing formula cache.
4. **Pivot & Universal Object Intelligence**: Static inspection of Pivot location, source range/table, cache peers, row/column/filter/value fields, aggregations, groupings, calculated fields, refresh metadata, Charts (`<c:f>` series refs), Named Ranges, Conditional Formatting, Data Validation, Comments, Drawings, Power Query metadata, and static VBA inventory.
5. **Formula AST & Deterministic Explanations**: Bounded expression AST parser, anchor/complexity/wide-range/redundant-subexpression flags, and localized deterministic EN/TR explanations (no LLM or formula recalculation).
6. **Workbook X-Ray (12 Layers)**: Scale-aware sparse-tile spatial visualization (`occupancy`, `types`, `formulas`, `families`, `regions`, `styles`, `errors`, `merges`, `pivots`, `named_ranges`, `objects`, `coverage`) with explicit hatched uninspected areas, collapsible Explorer mini-preview, Presentation Mode, and PNG/SVG export.
7. **Advanced Graph Intelligence**: Precedent → Dependent Workbook Map, Formula Lineage, External Links, Dependency Matrix, Dependency Path Finder, structural bottlenecks (betweenness centrality), region/object dependencies, and SCC cycle inspection.
8. **Advisory Health Score (0–100) & Improvement Advisor**: Deterministic, transparent weighted scoring (`Structural 25%`, `Formula 30%`, `Traceability 25%`, `Technical Errors 20%`) with provisional/withheld status handling and clickable recommendations.
9. **Five Principal Workspaces + Universal Search (`Ctrl+F`)**: **Overview** (Health Score, KPIs, Architecture, Filterable Findings), **Explorer**, **X-Ray**, **Dependencies**, and **Data Studio** (CSV/SQLite/DuckDB extraction + observed summaries), with EN/TR localization and Light/Dark themes.

---

## Supported Environments, Scope & Limitations

- **Supported Runtime**: Windows x64 (`win_amd64`), Python 3.13 (`3.13-win_amd64`, compatible with Python >= 3.12).
- **Supported Formats**: Static `.xlsx` and `.xlsm` only. Password-encrypted workbooks, legacy `.xls`, and binary `.xlsb` are unsupported.
- **Read-Only & Non-Executing**: Never modifies the source workbook. Never executes VBA macros, Power Query, or external connections, and never recalculates Excel formulas.
- **Privacy & Storage Boundaries**: Hidden, `veryHidden`, and protected sheets/rows/columns are not silently disclosed. `pivotCacheRecords*.xml` is never read. External targets are never opened and paths are masked. UNC shares, mapped network drives, and reparse/OneDrive cloud placeholders are blocked cleanly.
- **Advisory Health Score**: Structural indicator only — not an industry standard, financial audit, or business-quality certification.
- **Data Studio Scope**: P04 statistical and relational transformation pipelines are not part of 3.2.0.

---

## Installation & Launch

### Option A — Windows Offline Package (`ExcelLens-v3.2.1-Windows.zip`)

Extract `ExcelLens-v3.2.1-Windows.zip` into a direct local directory and run the one-command offline installer (no admin privileges required):

```powershell
Expand-Archive .\ExcelLens-v3.2.1-Windows.zip -DestinationPath C:\Approved\ExcelLens
Set-Location C:\Approved\ExcelLens
.\Install.ps1
.\ExcelLens.cmd
```

### Option B — TXT-Only Source Package + Offline Wheelhouse

For institutional security review where binary archives are separated:
- `ExcelLens-v3.2.1-Source-TXT.zip`: Individual `.txt` files preserving the directory hierarchy + `MANIFEST.json.txt`, `INSTALL_EN.txt`, `INSTALL_TR.txt` (zero binaries).
- `ExcelLens-v3.2.1-Wheelhouse-Windows-x64.zip`: The 6 hash-pinned offline wheels (`defusedxml`, `PySide6-Essentials`, `shiboken6`, `python-calamine`, `openpyxl`, `et_xmlfile`).

Follow [INSTALL_EN.txt](INSTALL_EN.txt) or [INSTALL_TR.txt](INSTALL_TR.txt) to provision the reviewed source files, run `.\Install.ps1 -Wheelhouse <path>` (or `pip install --no-index --only-binary=:all: --require-hashes`), and launch `.\ExcelLens.cmd`.

---

## Minimal Source Overview

- `main.py`, `check_environment.py`, `Install.ps1`, `ExcelLens.cmd`, `Run.cmd` — CLI/GUI entry points, offline installer, and launchers.
- `src/explorer/` — V3.2 desktop engine: `session.py`, `resources.py`, `scanner.py`, `objects.py`, `formula_ast.py`, `xray.py`, `intelligence.py`, `health.py`, `search.py`, `discovery.py`, `reader.py`, `export.py`, `worker.py`, `diagnostics.py`, `i18n.py`, and `ui/`.
- `src/` & `src/v2/` — Core OOXML security/reader, formula lexer, VBA static reader, and CLI audit/extraction engines.
- `tools/` & `tests/` — Packaging scripts (`build_pilot.py`, `build_txt_distribution.py`, `wheel_manifest.py`) and existing verification suite.
- `docs/` — Release notes, installation guides, and GitHub Pages product site (`docs/index.html`).

---

## License

ExcelLens is proprietary software ([LICENSE](LICENSE)). Third-party runtime dependencies remain governed by their upstream open-source licenses ([THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt)).
