# ExcelLens v3.3.0 — Performance Recovery & Universal Data Intelligence

ExcelLens **3.3.0** completes the final functional development phase (P04), combining critical GUI responsiveness recovery with domain-independent spreadsheet interpretation, adaptive statistical profiling, relational discovery, non-destructive transformations, 4-mode intelligent export, and a local read-only SQL Explorer.

> Note: Independent Red Team review is conducted separately by the product owner after publication; this release is not labeled independently audited or final Stable prior to that review.

## Key Capabilities

- **Priority Zero Performance Recovery**: Asynchronous off-GUI `WorkbookSession` initialization, dual-lane reader isolation (`borrow_reader`), session generation versioning, non-blocking session disposal (`request_close`), strict Qt thread affinity (`@Slot()` on `QObject` moved to `QThread`), cache-aware asynchronous `ColumnFilterDialog` distinct-value collection, cooperative scanner yielding, and 150ms visibility-aware coalesced UI updates.
- **Performance Diagnostics**: Local sanitized diagnostics tab in Settings exposing processing stage, active task lanes, last operation timing, cache utilization, estimated cache RAM vs measured process RSS, temporary disk usage, and analysis coverage (zero workbook values or personal paths).
- **Universal Data Interpretation**: Seven analytical projections (`typed_table`, `key_value`, `matrix_preserving`, `unpivoted_long`, `transposed_table`, `formula_dependency_dataset`, `canonical_coordinates`) over the shared `CellObservation` / `RegionDataset` observation contract.
- **Adaptive Statistical Intelligence**: Numerically stable Welford variance/std, quantiles, IQR/MAD outlier candidates, histograms, box plots, categorical entropy/HHI, temporal interval/gap analysis, text lexical pattern/leading-zero detection, deterministic semantic role inference with manual overrides, and on-demand multivariate correlation (Pearson, Spearman, missingness, Cramér's V, scatter).
- **Relational & Semantic Discovery**: Bounded candidate key discovery (single & pruned composite), value-set inclusion dependencies, join cardinality/multiplicity warnings, bounded functional dependencies, and an interactive Entity-Relationship Diagram with PNG/SVG export.
- **Non-Destructive Transformations**: Ordered declarative `TransformPlan` with undo/redo/reset, paginated preview, full-scope execution option, and 13 transformation operations (`filter`, `sort`, `select_columns`, `rename_columns`, `cast_type`, `normalize_whitespace`, `map_placeholders`, `deduplicate`, `group_by`, `join`, `unpivot`, `pivot`, `select_header`).
- **Four-Mode Intelligent Export & Read-Only SQL Explorer**: **Canonical** (SQLite/CSV/JSON), **Analytical** (CSV, Values-Only XLSX, SQLite, JSON, optional DuckDB/Parquet), **Relational** (SQLite/optional DuckDB + `.schema.sql`), and **Insight** (JSON/CSV) exports with atomic staging and provenance; plus a strictly read-only SQLite (and optional hardened DuckDB) SQL Explorer.
- **Workbook Health Score v1.1.0**: Excludes header rows and parameter/free-form layouts from false mixed-type penalties, decouples missing formula caches from confirmed calculation errors, and marks bounded formula indexes as partial.

## Distribution Artifacts

- `ExcelLens-v3.3.0-Windows.zip` (+ `.sha256`): Complete offline Windows package with `.\Install.ps1` and pinned runtime wheels.
- `ExcelLens-v3.3.0-Source-TXT.zip` (+ `.sha256`): Individual readable `.txt` source files preserving directory structure + `MANIFEST.json.txt`, `INSTALL_EN.txt`, `INSTALL_TR.txt`.
- `ExcelLens-v3.3.0-Wheelhouse-Windows-x64.zip` (+ `.sha256`): Verified offline wheelhouse for Windows x64 / Python 3.13.
