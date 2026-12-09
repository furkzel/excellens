# ExcelLens V2 — R03 Batch & Partner Intelligence Handover

**Status:** `R03_BATCH_INTELLIGENCE_PARTIAL_ACCEPTANCE`  
**Baseline Commit:** `b03e96bfa7887397e426615c24bed726d0168484` + R00 + R01 + R02 + R03 (local working tree; no release commit/tag/push)  
**Preserved Stable Release:** [`dist/ExcelLens-1.0.0-Stable-Windows.zip`](dist/ExcelLens-1.0.0-Stable-Windows.zip) (`sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`, untouched)

---

## 1. What Was Implemented & Verified

### Priority Zero — R02 Artifact Integrity Fixes (Sections 4.1–4.8) & Engine Hardening
- **FK Integration (4.1):** [`src/v2/schema_advisor.py`](src/v2/schema_advisor.py) and [`src/v2/model_builder.py`](src/v2/model_builder.py) wire `validate_fk` draft steps for verified FK candidates and revalidate them against materialized physical tables into `model_validation.json`, separating `observed_relationship`, `full_population_verified`, `business_approved`, `physically_enforced`, and `validation_only_constraint`.
- **PK vs Alternative Candidate Keys (4.2):** Selected `primary_key` is separated from `alternative_candidate_keys` in `schema_advisor.json` (`is_pk=true` reserved strictly for the selected PK, prioritizing business identifier fields over descriptive labels).
- **Reciprocal/Overlapping FDs (4.3):** Grouped into `fd_equivalence_groups`, with conflicting overlapping `decompose` selections rejected by `validate_plan_v2`.
- **Standalone DDL vs Execution Log (4.4):** [`src/v2/model_builder.py`](src/v2/model_builder.py) writes DuckDB catalog-introspected standalone `schema.sql` separately from `execution_log.sql`, verified executable inside an empty `:memory:` DuckDB instance.
- **Strong Unpivot Verification (4.5):** [`verify_unpivot_equivalence`](src/v2/model_builder.py) checks bidirectional `EXCEPT ALL` reconstruction, entity identity, period labels, NULL/blank multiplicity, and 64-digit Decimal totals (adversarial swapped-period test passes).
- **Provenance & Coverage (4.6–4.8):** `approved_plan_snapshot.json` binds `approved_plan_sha256`, `source_sha256`, `authorization_scope`, `plan_version`, and `run_id`; `model_coverage` and cached-value disclaimers explicitly separate Excel formula semantics from cached-value `SELECT` views.
- **Zero-Spill & 1x XML Pass:** [`src/v2/duckdb_engine.py`](src/v2/duckdb_engine.py) enforces `SET temp_directory = ''` / `SET max_temp_directory_size = '0B'` when temp staging is unauthorized; [`src/analyzer.py`](src/analyzer.py) skips the redundant precheck scan when no sharedStrings/table parts exist.

### R03 Batch & Partner Intelligence Core
- **Partner Schema Contracts ([`src/v2/partner_contracts.py`](src/v2/partner_contracts.py)):** Versioned `PartnerContract` + `CanonicalColumnSpec` JSON persistence, SHA-256 pinning, and explicit approval metadata.
- **Bilingual EN/TR Column Matcher ([`src/v2/column_matcher.py`](src/v2/column_matcher.py)):** Unicode-aware Turkish/English normalization, neighboring-column & type compatibility scoring, and hard concept-conflict blocking (e.g., gross vs net, written vs earned, issue vs effective vs transaction dates, customer vs policy ID, amount vs percentage) flagging conflicts as `ambiguous`.
- **Quality & Drift ([`src/v2/quality.py`](src/v2/quality.py), [`src/v2/drift.py`](src/v2/drift.py)):** 15 structured quality checks distinguishing `verified` vs `sampled`, 64-digit `Decimal` totals, precision-overflow reporting, and separation of schema drift from data-distribution drift without auto-mutating contracts.
- **Crash-Safe Batch Store, Orchestrator, Consolidator & Reporter ([`src/v2/batch_store.py`](src/v2/batch_store.py), [`src/v2/batch.py`](src/v2/batch.py), [`src/v2/consolidator.py`](src/v2/consolidator.py), [`src/v2/batch_reporter.py`](src/v2/batch_reporter.py)):** SQLite job checkpointing, 6-point crash recovery, post-publish recovery, stale/tamper/source-mutation rejection (hashing `manifest.json` + `report.html` + documentation JSONs), lock-file (`~$*`) exclusion, logical `quarantined_review` without touching sources, Bronze/Silver/Gold DuckDB consolidation (zero auto-dedup, strict currency/unit/grain enforcement, Decimal reconciliation), and atomic CSP/formula-neutralized HTML/XLSX/JSON batch reporting.
- **CLI & Minimal Tkinter Tab ([`main.py`](main.py), [`src/v2/gui_batch.py`](src/v2/gui_batch.py), [`src/gui.py`](src/gui.py)):** Folder/manifest batch execution, `--resume`, `--retry-failed`, `--consolidate`, `--allow-data-export` gating, and headless-testable UI controllers with non-escalating defaults.

---

## 2. Verification & Benchmark Summary

- **Full Test Suite:** Verified via `unittest discover -s tests -v` (`0` failures, `0` errors, `0` skips across all baseline, R00, R01, R02, and R03 suites, including [`examples/generate_r03_batch_fixtures.py`](examples/generate_r03_batch_fixtures.py) 3-partner x 4-period suite).
- **Clean-Room Offline Installation:** [`tools/build_pilot.py`](tools/build_pilot.py) `--verify-wheels` verified `9` offline wheels in [`wheelhouse/manifest.json`](wheelhouse/manifest.json). Clean-room `%TEMP%` venv installed offline with `--no-index --only-binary=:all: --require-hashes` (`pip check` clean, `check_environment.py` validated, 6/6 R03 smoke tests OK in `11.734s`).
- **Performance (`R03_BENCHMARK.json` vs `R02_BENCHMARK.json`):**
  - `10 MiB structure`: `3.252s` (gate `<= 8s` **PASS**)
  - `10 MiB profile`: `6.502s` (gate `<= 12s` **PASS**, down from `18.461s` in R02)
  - `10 MiB export`: `10.244s` / DuckDB `13.190s` (gate `<= 45s` **PASS**)
  - `100 MiB structure`: **`31.986s`** (gate `<= 30s` **OPEN — missed by 1.986s**, improved from `90.148s` in R02)
  - `100 MiB profile`: `58.632s` (gate `<= 60s` **PASS**, down from `185.743s` in R02)
  - `100 MiB architecture`: `78.174s` (gate `<= 90s` **PASS**, down from `205.970s` in R02)
  - `100 MiB export`: `96.655s` (gate `<= 120s` **PASS**, down from `265.097s` in R02)
  - `500 MiB structure`: `157.078s` at `37.9 MB` Peak RSS (gate `<= 240s` **PASS**, previously timed out at 300s)
  - **Batch Benchmark (3x4 suite, 8 items):** Serial `1.558s`, individual sequential sum `0.790s`, full resume `0.343s` (`7` checkpoints reused), retry-failed `0.313s` (`7` checkpoints reused).
- **Representative Artifacts:** [`artifacts/r02_synthetic_outputs/`](artifacts/r02_synthetic_outputs) and [`artifacts/r03_batch_outputs/`](artifacts/r03_batch_outputs).

---

## 3. Remaining Open Gates & R04 Contracts

- **Open Performance Gate:** `100 MiB structure` (`31.986s` vs `<= 30s`) and compiled streaming OOXML reader wheel remain open/blocked on this host (`rustc: null`, `cargo: null`, `msvc_cl: null`).
- **R04 Contracts:** R04 V2 desktop UI redesign MUST keep `AuthorizationScope` default-deny, invoke [`LocalBatchOrchestrator`](src/v2/batch.py), [`match_columns_to_contract`](src/v2/column_matcher.py), [`consolidate_batch_outputs`](src/v2/consolidator.py), and [`write_batch_reports`](src/v2/batch_reporter.py) without weakening security/provenance/reconciliation guarantees.
