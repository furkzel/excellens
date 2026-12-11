# ExcelLens v3.2.0 — Stabilization & Universal Discovery

**Maximum Intelligence. Maximum Performance. Minimum Complexity.**

ExcelLens 3.2.0 transforms the desktop application into a responsive, domain-independent spreadsheet reverse-engineering platform while preserving strict offline read-only security, EN/TR localization, Light/Dark themes, and zero-execution guarantees.

## Highlights

- **Shared Session & Adaptive Resource Manager**: Single read-only `WorkbookSession`, P04 `CellObservation` streaming contract, bounded LRU caches, string interning, and optional isolated temporary disk cache with abandoned-session cleanup.
- **Progressive Scanning**: Quick Scan, background Adaptive Scan (yielding to interactive UI actions), and explicit Deep Scan supporting sparse distant regions.
- **Universal Mechanical Scanner & Region Discovery**: Distinguishes numeric zero, empty, empty string, placeholder text, Excel error, and missing formula cache; discovers 12 structural region classes plus session-scoped Manual Regions.
- **Pivot & Universal Object Intelligence**: Static Pivot structure, aggregations, groupings, calculated fields, refresh metadata (never reading `pivotCacheRecords`), Charts (`<c:f>` series), Named Ranges, Conditional Formatting, Data Validation, Comments, Power Query metadata, static VBA inventory, and OOXML footprints.
- **Formula AST & Deterministic Explanations**: Bounded expression AST parser and deterministic EN/TR explanations without LLMs or formula recalculation.
- **Workbook X-Ray (12 Layers)**: Sparse-tile spatial visualization with explicit hatched uninspected areas, Explorer mini-preview, Presentation Mode, and PNG/SVG export.
- **Advanced Graph Intelligence**: Dependency Path Finder, structural bottlenecks (betweenness centrality), region/object dependency edges, and SCC cycle inspection.
- **Advisory Health Score (0–100) & Improvement Advisor**: Transparent weighted scoring (`v1.0.0`) with provisional/withheld status and clickable recommendations.
- **5 Principal Workspaces + Universal Search (`Ctrl+F`)**: Overview (with embedded filterable Findings), Explorer, X-Ray, Dependencies, and Data Studio.
- **One-Command Installer (`.\Install.ps1`)**: Repeatable offline installation without administrator rights.

## Distribution Artifacts

- `ExcelLens-v3.2.0-Windows.zip` (+ `.sha256`)
- `ExcelLens-v3.2.0-Source-TXT.zip` (+ `.sha256`)
- `ExcelLens-v3.2.0-Wheelhouse-Windows-x64.zip` (+ `.sha256`)
