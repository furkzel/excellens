# ExcelLens V2 — R02 Handover Report

**Status:** `R02_WORKBOOK_INTELLIGENCE_PARTIAL_ACCEPTANCE`  
**Date:** `2026-12-08`  
**Baseline:** `b03e96bfa7887397e426615c24bed726d0168484` + R00 + R01 + R02  
**Preserved v1.0.0 Stable Archive:** `dist/ExcelLens-1.0.0-Stable-Windows.zip` (`sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`, untouched)

---

## 1. Executive Summary

R02 delivers the complete **Workbook Intelligence, Explainable Role Classification, Integrated Two-Stage Exact DuckDB Relational Discovery, Unified Lineage, Executable Schema Advisor, Versioned Transformation Plan v2 (`schema=2`), and Advisor GUI** inside the existing offline read-only security boundary:

- **143 / 143 automated tests pass** (`77.261s`, `0` failures, `0` errors, `0` skips): all **130 baseline R00/R01 tests** plus **13 new R02 adversarial & end-to-end fixture tests** across Fixtures A, B (`120K+` fact + `5K` customer + `500` composite-PK products), and C (adversarial security/formula/precision).
- **Offline Packaging & Clean-Room Verification:** `tools.build_pilot --verify-wheels` verified all `9` wheels (`defusedxml`, `openpyxl`, `et_xmlfile`, `sqlglot`, `duckdb`, `polars`, `polars-runtime-32`, `pyarrow`, `fastexcel`). Candidate ZIP built and verified (`%TEMP%`), clean-room offline venv installed with `--no-index --only-binary=:all: --require-hashes` + `pip check` + smoke test PASS (`4/4` in `2.457s`).
- **Priority A Throughput & Memory:**
  - `10 MiB raw` canonical `export` dropped to **`28.84s`** (**5.80x faster** than R00 `167.37s`, well below the `<=45s` gate; with DuckDB **`39.94s <= 45s`**).
  - `10 MiB raw` `structure` passed at **`5.45s <= 8s`** (`35.5 MiB` peak RAM).
  - `100 MiB raw` **all 5 modes completed cleanly under 300s** including `export` (**`265.10s`**, previously TIMED OUT in R00 and R01), with `profile` holding **`72.3 MiB` Peak RSS** on `9.68M` cells.
- **Why Partial Acceptance (Honest Gate Status):** Performance targets requiring compiled OpenXML streaming (`10 MiB profile <=12s`, `100 MiB structure <=30s / profile <=60s / architecture <=90s / export <=120s`, and `500 MiB structure <=240s`) remain OPEN because CPython `pyexpat` element callbacks cap pure-Python multi-million-cell parsing, and a Rust/PyO3 PoC is environment-blocked on this host (no `rustc`, `cargo`, or MSVC `cl.exe`).

---

## 2. Implemented & Changed Files

### New V2 Intelligence Modules
- `src/v2/inventory.py` — Static security-gated Workbook Object Inventory (`InventoryObject`, `PivotSummary`, `WorkbookInventory`, shared pivot cache detection without opening `pivotCacheRecords*.xml`, strict redacted target masking).
- `src/v2/regions.py` — Manual region override contract (`ManualRegionOverride`), strict parser, SHA-256/permission validator, wide monthly matrix detector.
- `src/v2/classifier.py` — 15-role explainable multi-label classifier (`SUPPORTED_ROLES`, `is_calibrated_probability=False`, `safe_to_delete=False`, `requires_human_confirmation=True`).
- `src/v2/discovery_engine.py` — Integrated Stage 1 bounded candidate generation + Stage 2 exact full-data DuckDB verification (`run_two_stage_discovery`, `canonical_stage_token`, composite PK/FK, orphan counts, FD checks, small ref tables `>=2` rows).
- `src/v2/lineage.py` — Unified static lineage (`build_workbook_lineage`: sheet/region/pivot/named/structured/connection graphs, `fully_reconstructable`, 6 recommendation categories).
- `src/v2/schema_advisor.py` — Executable Schema Advisor (`advise_schema`, `conservative_relational` vs `star_schema_candidate`, 5 model layers, SQL views/indexes, `plan_v2_draft`, AS-IS/TO-BE SVG & Mermaid ERD renderers).
- `src/v2/model_builder.py` — Versioned Plan v2 DAG validator & physical executor (`validate_plan_v2`, `execute_plan_v2` implementing all 9 ops incl. bidirectional `EXCEPT ALL` `decompose` and Decimal-reconciled `unpivot`, DuckDB + optional `--model-sqlite`).
- `src/v2/gui_advisor.py` — Headless Advisor workflow helpers (`save_region_overrides`, opt-in max-50-row `bounded_region_preview`, `save_approved_plan_any`, `extract_advisor_view_data`).

### Updated Core / CLI / GUI / Packaging Files
- `src/models.py`, `src/analyzer.py`, `src/intelligence.py`, `src/formulas.py`, `src/reporter.py`, `src/v2/ingest.py`, `src/v2/staging.py`, `src/v2/relational.py`, `src/v2/exporter.py`, `src/gui.py`, `main.py`, `tools/scale.py`, `tools/build_pilot.py`.

### Fixtures, Tests & Representative Synthetic Outputs
- `examples/generate_r02_fixtures.py` — Deterministic Fixtures A (10-sheet insurance), B (`120K` fact + `5K` customer + `500` composite-PK products + orphans + FD conflict), and C (adversarial hidden/protected/formulas/SQLi/precision/malformed drawing).
- `tests/test_r02_inventory_classification_regions.py`, `tests/test_r02_relational_lineage_advisor.py`, `tests/test_r02_plan_v2_and_fixtures.py`, `tests/test_r02_gui_workflow.py`.
- `artifacts/r02_synthetic_outputs/` — 13 representative Fixture A outputs (`report_architecture.html`, `report_export.html`, `schema_advisor.json`, `transformation_plan_v2.json`, `model_plan.json`, `as_is_erd.svg`, `to_be_erd.svg`, `erd.mmd`, `schema.sql`, `data_dictionary.json`, `transformation_lineage.json`, `model_validation.json`, `data_model.duckdb`).

---

## 3. Verification Summary

| Check | Result | Notes |
|---|---|---|
| Full `unittest discover -s tests -v` | **143 / 143 PASS** (`77.261s`) | 0 failures, 0 errors, 0 skips |
| `python -m tools.build_pilot --verify-wheels` | **PASS** (`9` wheels) | `any` + `win_amd64`, SHA-256 verified |
| Clean-room offline venv install + `pip check` + smoke | **PASS** (`4 / 4`, `2.457s`) | `--no-index --only-binary=:all: --require-hashes` |
| 10 MiB `raw` `structure` / `export` / `export-duckdb` | **PASS** (`5.45s` / `28.84s` / `39.94s`) | Under `8s` and `45s` targets |
| 100 MiB `raw` all 5 modes | **COMPLETED** (`0.27s`–`265.10s`) | All 5 finish under 300s; `>30s/60s/90s/120s` gates open |
| 500 MiB `raw` `metadata` / `structure` | `1.287s` / `TIMEOUT @ 300s` | `>240s` structure gate open |
| Fixture A (10 sheets) `arch` + Plan v2 DuckDB | **PASS** (`0.93s` + `1.17s`) | `4` verified FKs, `104.5 MB` peak RSS |
| Fixture B (120K+5K+500) `arch` + Plan v2 DuckDB | **PASS** (`24.92s` / `12.78s` rss + `56.42s`) | `5` orphans caught, composite PK/FK verified, FD conflict caught |

---

## 4. Remaining Blockers & R03 Contracts

1. **Compiled Offline OpenXML Streaming Wheel (R03 Target):** Provide a pre-built offline `win_amd64` compiled extension wheel (added to `wheelhouse/manifest.json` + `SHA256SUMS.txt` without runtime compiler requirements) preserving `defusedxml` DTD/entity/external-ref prohibition and security coordinate isolation to clear the `100 MiB` (`30s/60s/90s/120s`) and `500 MiB` (`240s`) gates.
2. **R03 Batch & Checkpointing Contract:** Build `src/v2/batch.py` orchestrating recurring partner workbooks on top of `AuthorizedStagingSession`, `validate_plan_v2`, `execute_plan_v2`, and `CancellationToken` with SQLite job checkpoints and per-workbook isolation.
3. **Preserved Acceptance Boundary:** Do NOT tag or release `Stable` until all 100 MB and 500 MB compiled ingestion gates verify cleanly.
