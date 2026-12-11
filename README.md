# ExcelLens 3.3.0 — Universal Workbook Discovery & Data Intelligence

**Maximum Intelligence. Maximum Performance. Minimum Complexity.**

ExcelLens is an **offline, read-only, local** desktop spreadsheet reverse-engineering and analytical data extraction application built with **PySide6 Essentials**, **python-calamine**, **openpyxl**, and **defusedxml** (with optional **DuckDB**, **Polars**, and **PyArrow** support). Open previously unseen `.xlsx` or `.xlsm` workbooks to discover structure, profile data, uncover relationships, apply non-destructive transformations, and export clean analytical datasets without opening Microsoft Excel.

- **Product Website**: https://furkzel.github.io/excellens/
- **GitHub Release (v3.3.0)**: https://github.com/furkzel/excellens/releases/tag/v3.3.0
- **Source Repository**: https://github.com/furkzel/excellens
- **Installation Guides**: [INSTALL_EN.txt](INSTALL_EN.txt) · [INSTALL_TR.txt](INSTALL_TR.txt) · [docs/INSTALL.md](docs/INSTALL.md)
- **License & Notices**: [All Rights Reserved](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.txt)

---

## Core Capabilities (v3.3.0)

1. **Responsive Asynchronous Architecture**: Off-GUI `WorkbookSession` initialization, dual-lane reader isolation (`borrow_reader`), session generation versioning, non-blocking disposal, async progressive column filtering, visibility-aware coalesced UI updates, and sanitized **Performance Diagnostics** in Settings.
2. **Shared Canonical Observation Engine**: Unified `CellObservation` and `RegionDataset` contracts preserving original coordinates, raw representations, formulas, cached results, styles, and explicit value-state distinctions (`value`, `numeric_zero`, `empty`, `empty_string`, `placeholder_text`, `excel_error`, `missing_formula_cache`, `conversion_failed`, `uninspected`, `restricted`).
3. **Universal Discovery & Interpretation**: Mechanical region segmentation (12 structural classes + session-scoped Manual Regions) and 7 analytical projections (`typed_table`, `key_value`, `matrix_preserving`, `unpivoted_long`, `transposed_table`, `formula_dependency_dataset`, `canonical_coordinates`).
4. **Adaptive Statistical Intelligence**: Numerically stable numeric summaries (mean, median, sample/population variance & std, quantiles, IQR, MAD, skewness, excess kurtosis, CV, IQR/MAD outlier candidates, histogram + box plot), categorical frequencies/entropy/HHI, temporal intervals & gaps, text lexical patterns/leading zeros, semantic role inference, and on-demand multivariate analysis (Pearson, Spearman, missingness, Cramér's V, scatter).
5. **Relational & Semantic Discovery**: Candidate single/composite keys, value-set inclusion dependencies, join multiplicity & row-explosion warnings, bounded functional dependencies, and interactive ERD visualization with PNG/SVG export.
6. **Non-Destructive Transformations**: Ordered `TransformPlan` with undo/redo/reset, paginated preview, full-scope execution option, and 13 declarative operations (`filter`, `sort`, `select_columns`, `rename_columns`, `cast_type`, `normalize_whitespace`, `map_placeholders`, `deduplicate`, `group_by`, `join`, `unpivot`, `pivot`, `select_header`).
7. **Four-Mode Intelligent Export & Read-Only SQL Explorer**: **Canonical** (SQLite/CSV/JSON), **Analytical** (CSV, Values-Only XLSX, SQLite, JSON, optional DuckDB/Parquet), **Relational** (SQLite/optional DuckDB + `.schema.sql`), and **Insight** (JSON/CSV); plus a strictly read-only SQLite / optional DuckDB SQL Explorer.
8. **X-Ray, Formula Lineage & Health Score v1.1.0**: 12-layer sparse-tile X-Ray, static Formula AST explanations, Precedent → Dependent dependency graphs, Pivot & OOXML object intelligence, Universal Search (`Ctrl+F`), and explainable Health Score v1.1.0.

---

## Supported Formats, Security Boundaries & Limitations

- **Supported Runtime**: Windows x64 (`win_amd64`), Python 3.13 (`3.13-win_amd64`, compatible with Python >= 3.12).
- **Supported Formats**: Static `.xlsx` and `.xlsm` only. Legacy binary `.xls`, `.xlsb`, and password-encrypted workbooks are unsupported.
- **Read-Only & Non-Executing**: Never modifies the source workbook. Never executes VBA macros, Power Query, or external connections, and never recalculates Excel formulas.
- **Privacy & Storage Boundaries**: Hidden, `veryHidden`, and protected scopes remain excluded across previews, graphs, statistics, SQL, and exports. `pivotCacheRecords*.xml` is never read. UNC shares, mapped network drives, and reparse/OneDrive cloud placeholders are blocked cleanly.
- **Advisory Health Score**: Structural indicator only — not an industry standard, financial audit, or business-quality certification.

---

## Installation & Launch

### Option A — Windows Offline Package (`ExcelLens-v3.3.0-Windows.zip`)

```powershell
Expand-Archive .\ExcelLens-v3.3.0-Windows.zip -DestinationPath C:\Approved\ExcelLens
Set-Location C:\Approved\ExcelLens
.\Install.ps1
.\ExcelLens.cmd
```

### Option B — TXT-Only Source Package + Offline Wheelhouse

- `ExcelLens-v3.3.0-Source-TXT.zip`: Individual `.txt` source files + `MANIFEST.json.txt`, `INSTALL_EN.txt`, `INSTALL_TR.txt` (zero binaries).
- `ExcelLens-v3.3.0-Wheelhouse-Windows-x64.zip`: Hash-pinned offline wheels for Python 3.13 x64.

Follow [INSTALL_EN.txt](INSTALL_EN.txt) or [INSTALL_TR.txt](INSTALL_TR.txt) to provision the reviewed source tree and install strictly offline (`.\Install.ps1 -Wheelhouse <path>`), then launch `.\ExcelLens.cmd`.

---

## Source Directory Structure

- `main.py`, `check_environment.py`, `Install.ps1`, `ExcelLens.cmd`, `Run.cmd` — CLI/GUI entry points, offline installer, and launchers.
- `src/explorer/` — Desktop application engine: `session.py`, `resources.py`, `scanner.py`, `interpretation.py`, `statistics.py`, `relational.py`, `transforms.py`, `export.py`, `export_modes.py`, `sql_explorer.py`, `health.py`, `objects.py`, `formula_ast.py`, `xray.py`, `intelligence.py`, `search.py`, `discovery.py`, `reader.py`, `worker.py`, `diagnostics.py`, `i18n.py`, and `ui/`.
- `src/` & `src/v2/` — Core OOXML security/reader, formula lexer, VBA static reader, and analytical backends.
- `tools/` & `tests/` — Packaging/integrity scripts (`build_pilot.py`, `build_txt_distribution.py`, `wheel_manifest.py`) and verification suite.
- `docs/` — Release notes, installation guides, and GitHub Pages site (`docs/index.html`).

---

## License

ExcelLens is proprietary software ([LICENSE](LICENSE)). Third-party runtime dependencies remain governed by their upstream open-source licenses ([THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt)).
