# ExcelLens 3.1.0 — Workbook Intelligence

> **Final Release:** `v3.1.0` · Windows x64 (`3.13-win_amd64`) · Offline · Read-Only · Local

**See the architecture behind your Excel workbooks.**

ExcelLens 3.1.0 builds on the lightweight PySide6 3.0 foundation to deliver explainable workbook intelligence—making formula relationships, cell-level data lineage, external workbook dependencies, and sheet-level graph structure immediately clear without opening Microsoft Excel.

---

## What's New in 3.1.0

- **Unified Dependency Workspace (4 Integrated Views in `Dependencies`)**:
  - **Workbook Map**: Deterministic Left-to-Right (`Precedent → Dependent`) architecture graph with category distinctions, directional arrowheads, edge weights, SCC cycle-group enclosures, zoom/pan/fit/search, explicit edge-limit disclosure (`Showing X of Y edges`), and graph-theoretic metrics (in/out degrees, weighted refs, SCC cyclic groups, condensed DAG chain length, and downstream reach).
  - **Formula Lineage**: Focused cell-level `Precedent → Focus → Dependent` lineage traversal with compact range nodes, named-range and structured-table resolution, confirmed cell-cycle detection, and on-demand **"What depends on this?"** background reverse search.
  - **External Links**: Dedicated static inspection of OOXML `externalLink` metadata, external data connections, Power Query definitions, and worksheet hyperlinks with automatic masking of confidential local/UNC paths (never opening external workbooks or shares).
  - **Dependency Matrix**: Virtualized `Precedent × Dependent` heatmap distinguishing observed `0`, partial/leading-region `?`, restricted `🔒`, and self-reference `—`, with direct jump to representative formula evidence.
- **Formula Intelligence & Deep Inspection**:
  - Preserves external workbook identities, quoted/escaped sheet names, named ranges, structured table references, full-column/row ranges, and shared-formula expansion without expanding large ranges into millions of nodes.
  - Contextual **Cell & Formula Inspector** displays functions, nesting depth, resolved vs. special references, clickable **Direct Precedents**, **"Explore Lineage"**, and **"What depends on this?"** actions.
  - Progressive coverage labels (`Fully Inspected`, `Leading-Region Bounded`, `Partially Inspected`, `Metadata Only`, `Restricted`) plus contextual **"Inspect Further"** for deeper single-sheet inspection and stale-file detection if the source changes on disk.
- **Export Safety Hardening (`CSV`, `SQLite`, `DuckDB`)**:
  - Streams rows in bounded batches instead of buffering entire worksheets in memory.
  - Atomic staged publication (`os.replace`) prevents partial/corrupt outputs or loss of existing files on cancellation or failure.
  - Blocks source-destination path collisions and requires explicit confirmation before replacing existing destinations.
  - Protects CSV consumers by escaping formula-like prefixes (`=`, `+`, `-`, `@`) by default and discloses `TEXT`/`VARCHAR` schemas in `_excellens_provenance`.

---

## Known Limitations

- Supports static `.xlsx` and `.xlsm` files only; encrypted workbooks, legacy `.xls`, and binary `.xlsb` are unsupported.
- Hidden, `veryHidden`, and protected worksheets/rows/columns are intentionally not disclosed.
- Formulas are analyzed statically and never recalculated; dynamic references (`INDIRECT`, `OFFSET`, `FILTER`, etc.), 3D ranges, and unresolved external links remain explicitly labeled.
- Default discovery scans up to `200,000` cells per sheet / `1,500,000` cells per workbook (`Leading-Region Bounded`), with on-demand **Inspect Further** up to `1,000,000` cells on a selected sheet.
- Validated runtime matrix: **Windows x64 + Python 3.13 (`3.13-win_amd64`)**.

## Preserved Previous Releases

- `v3.0.0` (`ExcelLens-v3.0.0-Windows.zip`), `v2.0.0` (`ExcelLens-v2.0.0-Windows.zip`), and `v1.0.0` (`ExcelLens-1.0.0-Stable-Windows.zip`) remain preserved untouched on GitHub Releases.
