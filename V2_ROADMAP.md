# ExcelLens V2 — Phased Implementation Roadmap (R00–R04 Release Candidate)

**Baseline:** Commit `b03e96bfa7887397e426615c24bed726d0168484` + R00 + R01 + R02 + R03 + R04 (`2.0.0-rc1`)  
**Governance Rule:** No release may be tagged or labeled `Stable` while any mandatory verification gate remains `failed`, `restricted`, or `not_evaluated` for its claimed scope, or without explicit owner, workplace IT, and remote CI acceptance.

---

## Phase Overview

| Release | Focus | Primary Modules / Deliverables | Exit Status |
|---|---|---|---|
| **R00** *(Completed)* | Baseline Audit, Release Hardening, Defect Fixes, Contracts | `.gitattributes`, `wheelhouse/manifest.json`, `tools/wheel_manifest.py`, `src/capabilities.py`, `src/contracts.py`, R00 fixes | `117/117` tests PASS, CI CRLF hash fix verified. |
| **R01** *(Completed — Partial Acceptance)* | High-Performance Data Core, DuckDB/Polars/Arrow Integration | `duckdb==2.0.1`, `polars==2.2.0`, `pyarrow==26.0.1`, experimental `fastexcel==0.22.0` (excluded from default install), `src/v2/*` | `130/130` tests PASS, bounded streaming & exact relational primitives verified. |
| **R02** *(Completed — Partial Acceptance)* | Workbook Intelligence, 15-Role Classifier, DuckDB Relational Advisor & Plan v2 | `inventory.py`, `regions.py`, `classifier.py`, `discovery_engine.py`, `lineage.py`, `schema_advisor.py`, `model_builder.py`, `gui_advisor.py` | `143/143` tests PASS, 120K+ full-population verification & DuckDB physical model generation. |
| **R03** *(Completed — Partial Acceptance)* | R02 Priority-Zero, Partner Contracts, EN/TR Column Matcher, Quality/Drift, Checkpointing & Batch Consolidator | `partner_contracts.py`, `column_matcher.py`, `quality.py`, `drift.py`, `batch_store.py`, `batch.py`, `consolidator.py`, `batch_reporter.py`, `gui_batch.py` | `158/158` tests PASS, 7/8 performance targets closed (`100 MB structure` `31.986s > 30s` stayed open). |
| **R04** *(Current — Finalized Release Candidate `2.0.0-rc1`, R05 release verification folded in)* | Priority-Zero Artifact Integrity, Unified 7-Section Light/Dark Desktop UX, Pure-Python Performance Closure & Offline RC1 Packaging | `src/version.py`, `src/v2/gui_theme.py`, `src/gui.py`, `src/analyzer.py`, `src/v2/ingest.py`, `tools/build_pilot.py`, `.github/workflows/release.yml`, `V2_RELEASE_ACCEPTANCE.md` | **166/166 tests PASS**, **8/8 mandatory performance targets PASS** (`100 MiB structure` median `27.556s`, `500 MiB structure` `138.011s`), 9 graphical Windows GUI screenshots, clean-room Turkish/spaces offline install verified. Compiled Rust/C tokenizer deferred/unnecessary. |

---

## Detailed Release Scope & Gates

### R00 — Baseline & Release Hardening *(Completed)*
- Reproduced and fixed CI run `48050211638` Wheel SHA-256 mismatch (`tools/build_pilot.py`, `.gitattributes`, `wheelhouse/manifest.json`, `tools/wheel_manifest.py`).
- Fixed hidden-column coverage accounting (`src/extractor.py`, `src/analyzer.py`), uncached quantitative formula guards (`src/exporter.py`), whitespace formula handling (`src/formulas.py`), GUI permission non-escalation (`src/gui.py`, `src/guidance.py`), CLI `--allow-internal-names` guard and GUI `KeyboardInterrupt` handling (`main.py`).
- Codified 7 canonical capability states (`src/capabilities.py`) and 6 stable V2 module contracts (`src/contracts.py`).

### R01 — Security-Gated Expat Ingestion, DuckDB Staging & Polars Profiling *(Completed — Partial Acceptance)*
- **Implemented:** `duckdb==2.0.1`, `polars==2.2.0`, required `pyarrow==26.0.1` (`requirements-arrow.txt`), and gated experimental `fastexcel==0.22.0` (`requirements-v2-experimental.txt`) registered in `wheelhouse/manifest.json` (`9` verified wheels). Implemented `SecureExpatIngestionEngine` (`src/v2/ingest.py`), `DuckDBEngine` (`src/v2/duckdb_engine.py` with `enable_external_access=false` + zero-spill guard), `PolarsProfiler` (`src/v2/polars_profiler.py`), and `ExperimentalCalamineAdapter` (`src/v2/fast_reader.py` — **excluded from canonical/production paths** due to precision truncation, error coercion, and uncached formula failures).
- **Status:** `R01_CORE_PARTIAL_ACCEPTANCE`.

### R02 — Workbook Intelligence, Exact Relational Discovery & Plan v2 *(Completed — Partial Acceptance)*
- **Implemented:** `src/v2/{inventory,regions,classifier,discovery_engine,lineage,schema_advisor,model_builder,gui_advisor}.py`, integrating `ExactRelationalVerifier` across full populations (tested on 125K+ synthetic rows), manual region overrides, AS-IS/TO-BE diagrams, Plan v2 (`rename`, `reorder`, `safe_cast`, `split`, `append`, `validate_key`, `validate_fk`, `decompose`, `unpivot`), and DuckDB/SQLite model generation. Artifact-review defects resolved in R03 Priority Zero.
- **Status:** `R02_WORKBOOK_INTELLIGENCE_PARTIAL_ACCEPTANCE`.

### R03 — Batch Orchestration, Partner Intelligence & Priority-Zero Fixes *(Current — Partial Acceptance)*
- **Implemented:**
  - Priority-Zero R02 fixes (verified FK integration into Plan v2 & `model_validation.json`, PK vs alternative candidate keys, grouped FD equivalence/decompositions, catalog-introspected standalone `schema.sql`, bidirectional `EXCEPT ALL` unpivot check, snapshot/SHA-256 plan provenance, explicit model coverage & formula disclaimers, DuckDB zero-spill, 1x XML precheck pass).
  - Partner Schema Contracts (`src/v2/partner_contracts.py`), Bilingual EN/TR Explainable Column Matcher with hard business-concept conflict blocking (`src/v2/column_matcher.py`), 15-check Data Quality Engine (`src/v2/quality.py`), Schema vs Distribution Drift (`src/v2/drift.py`), Durable SQLite Checkpointing & Crash Recovery (`src/v2/batch_store.py`), Local Batch Orchestrator (`src/v2/batch.py`), Bronze/Silver/Gold DuckDB Consolidator (`src/v2/consolidator.py`), Atomic Formula-Safe Batch Reporter (`src/v2/batch_reporter.py`), Batch CLI (`main.py`), and Minimal "Batch & Partners" UI Tab (`src/v2/gui_batch.py`, `src/gui.py`).
- **Status & Open Gate:** `R03_BATCH_INTELLIGENCE_PARTIAL_ACCEPTANCE` (`158/158` tests PASS, `7/8` performance gates PASS; `100 MB structure` `31.986s > 30s` and compiled OOXML reader blocked on build host lacking `rustc`/`cargo`/`cl.exe`).

### R04 — Product Finalization, Unified Desktop UX & Release Candidate (`2.0.0-rc1`) *(Completed)*
- **Scope Implemented (folding R05 release verification in locally):**
  - Priority-Zero artifact integrity (signed mapping approval snapshots, mandatory duplicate/revision disposition gate, `_gold_lineage` + `EXCEPT ALL` Bronze/Silver/Gold reconciliation, typed `BIGINT`/`DECIMAL`/`DATE`/`TIMESTAMP`/`BOOLEAN` DuckDB projections + catalog reconciliation, unified `run_id` & relative paths, semantic vs raw-header drift separation, standalone AS-IS/TO-BE Mermaid diagrams).
  - Pure-Python `DefusedXMLParser`/Expat `DefaultHandler` optimization closing `100 MiB structure <= 30s` (`27.556s` median across 3 isolated runs) and improving `500 MiB structure` to `138.011s`, keeping trailing `<sheetProtection>` precheck active.
  - Unified 7-section Desktop UI (`src/gui.py`, `src/v2/gui_theme.py`) with Light/Dark themes, TR/EN toggle, Quick vs Advanced levels, lazy engine imports, and `9` graphical Windows screenshots.
  - External/Institutional Gates Remaining Open Before `Stable`: Explicit owner acceptance, corporate IT review, and remote GitHub Actions CI run upon push/tag.
