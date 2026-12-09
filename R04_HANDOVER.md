# ExcelLens V2 — R04 Release Candidate Handover (`2.0.0-rc1`)

## 1. Executive Summary
ExcelLens V2 R04 has finalized the platform into an offline desktop product (**v2.0.0-rc1** Release Candidate) while preserving `dist/ExcelLens-1.0.0-Stable-Windows.zip` (`sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`) unmodified and keeping git clean of unauthorized commits, tags, pushes, or releases.

- **Tests:** Full regression and R04 adversarial test suites verified with zero skipped tests (`0` failures, `0` errors).
- **Performance (8/8 Mandatory Targets Closed in Pure Python):**
  - `10 MiB`: `structure` **2.840s** (`<= 8s`), `profile` median **6.235s** (`<= 12s`), `export` **9.961s** SQLite / **13.261s** +DuckDB (`<= 45s`).
  - `100 MiB`: `structure` 3-run median **27.556s** (`27.556s`, `27.705s`, `27.442s`, all `< 30s`), `profile` 3-run median **57.484s** (`56.940s`, `57.484s`, `57.516s`, all `< 60s`), `architecture` **76.524s** (`<= 90s`), `export` **94.475s** (`<= 120s`).
  - `500 MiB`: `metadata` **1.043s**, `structure` **138.011s** (`<= 240s`, `37.2 MB` Peak WS, `0 B` temp disk). Note: `profile`/`architecture`/`export` remain **NOT VALIDATED AT 500 MB**.
- **Desktop UX & Visual Verification:** Unified 7-section Tkinter/ttk shell (`src/gui.py`, `src/v2/gui_theme.py`) verified with `9` real Windows graphical screenshots (`artifacts/r04_gui_screenshots/`), Light/Dark themes, `960x680` resize, cold startup median **0.5824s** (`<= 1.5s`), and sub-40 ms section/mode/theme transitions.

## 2. Priority Zero Integrity & Red Team Fixes Implemented
1. **Mapping Approval Integrity (`src/v2/partner_contracts.py`, `src/v2/consolidator.py`):** Signed mapping snapshots (`canonical_content_sha256`), source SHA-256, contract hash/version, and `authorization_scope` are verified strictly before Silver/Gold consolidation.
2. **Explicit Submission Disposition (`src/v2/consolidator.py`, `src/v2/gui_batch.py`):** Unresolved duplicate/revision candidates fail closed (`AuditError("disposition_required", 2)`), requiring explicit owner selection without silent deduplication.
3. **Exact Reconciliation & Lineage:** `_gold_lineage`, bidirectional `EXCEPT ALL` Bronze→Silver & Silver→Gold bag checks, 64-digit `Decimal` per-(partner, period, measure) totals, and binary DB/Parquet SHA-256 verification.
4. **Typed Physical DuckDB Projections (`src/v2/model_builder.py`):** Emits safe lossless `BIGINT`, `DECIMAL(p,s)`, `DATE`, `TIMESTAMP`, `BOOLEAN`, or `VARCHAR` fallback with catalog reconciliation against standalone `schema.sql`, preserving leading zeros and `>38`-digit precision.
5. **Coherent Provenance & Portable Outputs:** Unified `run_id`/`approval_snapshot_sha256`/`schema_ddl_sha256`/`duckdb_sha256`, standalone `as_is.mmd` (`flowchart LR`) vs `to_be_erd.mmd` (`erDiagram`), and zero developer paths in regenerated `artifacts/r02_synthetic_outputs/` and `artifacts/r03_batch_outputs/`.
6. **Trailing `<sheetProtection>` Fix (`src/analyzer.py`):** Closed R03 shortcut so `_xml_bytes_clearly_unrestricted` always scans worksheet bytes before single-pass streaming.
7. **Default-Install Experimental Test Alignment (`tests/test_r01_duckdb_polars.py`, `tests/test_r01_staging_export_relational.py`):** Excluded `fastexcel==0.22.0` (`requirements-experimental.txt`) from default offline install and CI workflow; tests now assert required V2 wheels (`duckdb`, `polars`, `pyarrow`) while verifying `fastexcel` absence cleanly (`CapabilityState.UNSUPPORTED`) without skipping.

## 3. Changed & Added Files (R04)
- **Source & Packaging:** `src/version.py`, `src/__init__.py`, `pyproject.toml`, `main.py`, `src/analyzer.py`, `src/reporter.py`, `src/v2/ingest.py`, `src/v2/schema_advisor.py`, `src/v2/model_builder.py`, `src/v2/partner_contracts.py`, `src/v2/batch_store.py`, `src/v2/consolidator.py`, `src/v2/batch.py`, `src/v2/batch_reporter.py`, `src/v2/drift.py`, `src/v2/gui_batch.py`, `src/v2/gui_theme.py`, `src/gui.py`, `tools/build_pilot.py`, `.github/workflows/release.yml`.
- **Tests & Artifacts:** `tests/test_r04_priority_zero_integrity.py`, `tests/test_r04_ux_and_packaging.py`, `tests/test_r03_consolidation_and_reporting.py`, `tests/test_r01_duckdb_polars.py`, `tests/test_r01_staging_export_relational.py`, regenerated `artifacts/r02_synthetic_outputs/`, `artifacts/r03_batch_outputs/`, `artifacts/r04_gui_screenshots/`, `dist/ExcelLens-2.0.0-rc1-Windows.zip` (+ `.sha256`).
- **Docs & Deliverables:** `README.md`, `CHANGELOG.md`, `V2_ARCHITECTURE.md`, `V2_ROADMAP.md`, `docs/{USER_GUIDE,DEPENDENCIES,MAINTENANCE,VERIFICATION}.md`, `docs/index.html`, `R04_BENCHMARK.json`, `R04_ENGINE_EVIDENCE.json`, `R04_FINDINGS.json`, `R04_HANDOVER.md`, `V2_RELEASE_ACCEPTANCE.md`, `R04_PROGRESS.md`.

## 4. Release & Rollback Instructions (Owner-Gated)
- **Inspect RC1 Locally:** Verify SHA-256 (`Get-FileHash dist\ExcelLens-2.0.0-rc1-Windows.zip -Algorithm SHA256`), extract to a local non-OneDrive folder, create Python 3.13 x64 `.venv`, install default 8 wheels via `--no-index --only-binary=:all: --require-hashes` from `wheelhouse/`, run `ExcelLens.cmd`.
- **Tag / Publish (Only With Explicit Owner Authorization):** Commit reviewed changes, push branch, verify remote `.github/workflows/release.yml` workflow dispatch succeeds, and only then tag (`v2.0.0-rc1` or final approved tag) and publish.
- **Rollback:** Preserved `dist/ExcelLens-1.0.0-Stable-Windows.zip` (`sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`) remains untouched as the immediate rollback artifact.

## 5. Remaining Institutional Gates (Outside Local Engineering Verification)
1. Explicit owner sign-off and workplace IT security review.
2. Remote GitHub Actions CI run verification upon authorized push/tag.
3. Optional expansion beyond verified `3.13-win_amd64` matrix requires acquiring matching ABI `pyarrow` wheels and re-running full clean-room tests.
