# ExcelLens 3.0.0 — Workbook Explorer

> **Official Release:** `v3.0.0` · Windows x64 (`3.13-win_amd64`) · Offline · Read-Only · Local

**Explore Excel without opening Microsoft Excel.**

ExcelLens 3.0 rebuilds the desktop experience from the ground up around one clear purpose: open large and complex `.xlsx` / `.xlsm` workbooks quickly and safely through a single drag-and-drop action.

---

## What's New in 3.0.0

- **Modern Native Desktop UI (`PySide6-Essentials`)**:
  - Clean central drop zone with drag-and-drop, standard file picker, and pasted path support (including quotes, spaces, Turkish/Unicode characters, and Windows long paths).
  - Unified 4-view workspace (**Overview**, **Worksheets**, **Dependencies**, **Findings**) + collapsible **Cell & Sheet Inspector**.
  - Light & Dark corporate themes and instant **English / Turkish** language switching.
- **Fast, Capability-Aware Workbook Reading**:
  - Secure, bounded OpenXML validation (`defusedxml` + ZIP bounds) before reading.
  - Progressive exploration: Stage 1 metadata & worksheet inventory opens immediately, followed by bounded virtualized `QTableView` page previews (`ooxml_stream`, `python-calamine`, and `openpyxl` streaming fallback) and background discovery.
  - Strictly read-only: never modifies source files, never executes VBA or Power Query, and never recalculates Excel formulas.
- **Workbook Intelligence & Dependencies**:
  - Executive overview with native Qt size, formula-vs-value, and heuristic role summaries.
  - Interactive sheet-level dependency graph (`QGraphicsView`) showing static formula references, external links, and dynamic/unresolved formulas (`INDIRECT`, `OFFSET`, `FILTER`).
  - Coverage-labeled findings (`Exact`, `Sampled`, `Metadata`).
- **Contextual Data Extraction**:
  - Export selected accessible sheets or detected regions to **CSV (UTF-8)**, **SQLite** (with `_excellens_provenance`), or optional **DuckDB** when installed.
- **Lean Offline Distribution**:
  - `ExcelLens-v3.0.0-Windows.zip` bundles only the 6 core Explorer wheels (`defusedxml`, `openpyxl`, `et_xmlfile`, `PySide6-Essentials`, `shiboken6`, `python-calamine`). Heavy analytical engines (`polars`, `pyarrow`, `duckdb`, `sqlglot`, `fastexcel`) are no longer required for ordinary workbook exploration.

---

## Deactivated in Default 3.0 Workflow

Batch folder/manifest pipelines, partner contract management, period drift comparison, Bronze/Silver/Gold consolidation, manual engine selection, transformation-plan editors, mandatory output directories, and heavy ML/PCA workflows have been removed from the default interface (legacy CLI/code remains preserved in the repository).

## Known Limitations

- Supports static `.xlsx` and `.xlsm` files only; encrypted workbooks, legacy `.xls`, and binary `.xlsb` are unsupported.
- Hidden, `veryHidden`, and protected worksheets/rows/columns are intentionally not disclosed.
- Excel formulas are not recalculated; when a workbook lacks cached `<v>` values, ExcelLens explicitly marks cached values as unavailable.
- Discovery scans are bounded (`200,000` cells per sheet / `1,500,000` cells per workbook) for responsiveness and mark bounded results as `Sampled`.
- Validated runtime matrix: **Windows x64 + Python 3.13 (`3.13-win_amd64`)**.

## Preserved Previous Releases

- `v2.0.0` Stable (`ExcelLens-v2.0.0-Windows.zip`) and `v1.0.0` Stable (`ExcelLens-1.0.0-Stable-Windows.zip`) remain preserved on GitHub Releases.
