# ExcelLens v3.2.1 — P03-POLISH (Precision Bento & Architecture X-Ray)

ExcelLens **3.2.1** refines the v3.2.0 Universal Discovery desktop experience into a crisp, native Precision Bento interface with automatic architectural X-Ray visualization and non-destructive Explorer data workflows.

## Key Refinements

- **Precision Bento Shell & Themes (`Glacier` Light & `Midnight` Dark)**: Centralized color tokens across Qt widgets, `QPainter` canvases, graphs, matrices, and exports; modern slim scrollbars without legacy arrows/corners; clean styled dropdown menus; and locally painted crisp vector icons.
- **Single-Screen Overview**: Compact 12-column viewport-balanced executive dashboard fitting cleanly on `1366×768` screens without outer scrolling, paired with dedicated **Findings** and **Health Methodology & Advisor** drawers.
- **Automatic Architecture X-Ray**: Immediate composite **Architecture (Auto)** map showing observed tables, regions, header bands, formula blocks, missing-cache/error indicators, objects, adaptive Excel column/row rulers, bounded axis-compression disclosure, focus-to-region navigation, synced **Architectural Minimap**, and unified SVG/PNG export.
- **Complete Localization & Cleaner Inspectors**: Native EN/TR translation across Health Score, Advisor, Findings, Formula/Cell Inspector, Pivots, OOXML Objects, Data Studio, and Dependency graphs.
- **Non-Destructive Explorer Working View + Values-Only XLSX Export**: Multi-signal column filters (text, numeric expressions, date range, explicit blank/zero/error/missing-cache states, bounded distinct lists), typed column sorting, column visibility toggles, `Original View` / `Working View` switch preserving original Excel row coordinates, and safe **Export Current View** to CSV, **Values-Only XLSX** (literal string safety + `_Provenance` sheet), SQLite, and optional DuckDB.

## Distribution Options

- `ExcelLens-v3.2.1-Windows.zip` (+ `.sha256`): Complete offline package with `.\Install.ps1` and pinned runtime wheels.
- `ExcelLens-v3.2.1-Source-TXT.zip` (+ `.sha256`): Separate readable `.txt` source files + `MANIFEST.json.txt` + `INSTALL_EN.txt` / `INSTALL_TR.txt`.
- `ExcelLens-v3.2.1-Wheelhouse-Windows-x64.zip` (+ `.sha256`): Signed-off offline wheelhouse for Python 3.13 x64.
