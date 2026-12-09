# ExcelLens V2 — R01 Handover Report

**Verdict:** `R01_CORE_PARTIAL_ACCEPTANCE`  
**Reference Baseline:** `b03e96bfa7887397e426615c24bed726d0168484` + R00 Hardening  
**Environment:** Windows 11 x64 (`AMD64`, 16 cores), Python `3.13.17` (64-bit), clean-room offline wheelhouse (`9` verified wheels).

---

## 1. Executive Summary

R01 implemented the offline V2 data core under [`src/v2/`](src/v2/__init__.py) with embedded **DuckDB `2.0.1`**, **Polars `2.2.0`**, **PyArrow `26.0.1`**, experimental **fastexcel `0.22.0`**, single-pass `defusedxml`/expat ingestion, bounded O(1)-memory staging, exact full-population relational verification, CLI/GUI opt-in V2 controls with cooperative cancellation, and 13 new adversarial/integration tests.

**Why the verdict is `R01_CORE_PARTIAL_ACCEPTANCE` (not `R01_CORE_VERIFIED`):**
- All functional, offline-packaging, security, canonical-fidelity, relational-oracle, and regression gates passed (**130/130 tests PASS**).
- Bounded streaming memory succeeded cleanly (**~37 MB Peak RAM** in `structure`, **~103–108 MB Peak RAM** in `profile`/`architecture` across both 10 MB and 100 MB), and 10 MB `structure` (**5.08s <= 8s**) + 10 MB `export` (**42.58s <= 45s**, **3.93x** faster than R00 baseline) met their targets.
- However, **6 of the 8 strict large-scale throughput targets missed** (`10 MB profile` `16.46s` vs `<=12s`; `100 MB structure` `89.50s` vs `<=30s`; `100 MB profile` `159.26s` vs `<=60s`; `100 MB architecture` `172.64s` vs `<=90s`; `100 MB export` `TIMEOUT_300S` vs `<=120s`; `500 MB structure` `TIMEOUT_300S` vs `<=240s`). Profiling localized this directly to CPython's per-tag `pyexpat` callback dispatch ceiling (`~50M–240M` Python callbacks per workbook), while `fastexcel`/Calamine was disqualified for canonical financial use due to >15-digit decimal truncation and error/uncached-formula losses.

---

## 2. Implemented & Modified Files

### New V2 Core Modules (`src/v2/`)
- [`src/v2/__init__.py`](src/v2/__init__.py) — lazy `find_spec` capability checks (`duckdb_available`, `polars_available`, `pyarrow_available`, `fast_reader_available`, `v2_core_available`).
- [`src/v2/ingest.py`](src/v2/ingest.py) — single-pass `DefusedXMLParser` expat ingestion (`scan_worksheet_single_pass`, `CanonicalBatch`, `IngestionCounters`, `SecureExpatIngestionEngine`).
- [`src/v2/staging.py`](src/v2/staging.py) — `StagingConfig`, `BoundedStagingContext`, O(1)-memory `ColumnPolicyAccumulator`, `StagedWorkbookStore`.
- [`src/v2/duckdb_engine.py`](src/v2/duckdb_engine.py) — `DuckDBEngine` with ordered hardening pragmas (`enable_external_access=false`, `autoinstall_known_extensions=false`, `lock_configuration=true`), Arrow/Polars registration, controlled read-only queries, and Polars/PyArrow Parquet export.
- [`src/v2/polars_engine.py`](src/v2/polars_engine.py) — `PolarsEngine` vectorized profiling, `merge_numeric_column_chunk` with 64-digit `Decimal` Welford oracle fallback above 13 digits / `1e11`.
- [`src/v2/relational.py`](src/v2/relational.py) — `ExactRelationalVerifier` (`verify_nulls`, `verify_single_key`, `verify_composite_key`, `verify_inclusion`, `verify_functional_dependency`).
- [`src/v2/fast_reader.py`](src/v2/fast_reader.py) — strictly policy-gated `ExperimentalCalamineAdapter` refusing protected/hidden workbooks and reporting fidelity drift.
- [`src/v2/exporter.py`](src/v2/exporter.py) — `extract_v2`, `_verify_canonical_sqlite`, analytical SQLite projection, hardened DuckDB + Parquet verified export.

### Integration & Packaging Files Updated
- [`src/models.py`](src/models.py), [`src/extractor.py`](src/extractor.py), [`src/profiling.py`](src/profiling.py), [`src/intelligence.py`](src/intelligence.py), [`src/analyzer.py`](src/analyzer.py)
- [`main.py`](main.py), [`src/gui.py`](src/gui.py), [`check_environment.py`](check_environment.py), [`pyproject.toml`](pyproject.toml), [`docs/DEPENDENCIES.md`](docs/DEPENDENCIES.md)
- [`tools/scale.py`](tools/scale.py), [`tools/build_pilot.py`](tools/build_pilot.py)
- [`requirements-v2.txt`](requirements-v2.txt), [`requirements-arrow.txt`](requirements-arrow.txt), [`requirements-experimental.txt`](requirements-experimental.txt), [`wheelhouse/manifest.json`](wheelhouse/manifest.json), [`wheelhouse/SHA256SUMS.txt`](wheelhouse/SHA256SUMS.txt), [`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`.github/workflows/release.yml`](.github/workflows/release.yml)
- Tests: [`tests/test_wheel_manifest.py`](tests/test_wheel_manifest.py), [`tests/test_r01_duckdb_polars.py`](tests/test_r01_duckdb_polars.py), [`tests/test_r01_staging_export_relational.py`](tests/test_r01_staging_export_relational.py), [`tests/test_r01_cli_gui_cancellation.py`](tests/test_r01_cli_gui_cancellation.py)

---

## 3. Exact Benchmark Summary (Fresh Subprocesses via `tools.scale`)

| Benchmark | Target | R00 Baseline | R01 V2 Measured | Peak RAM | Result |
|---|---:|---:|---:|---:|---|
| 10 MB `metadata` | — | 0.029s | 0.028s | 33.8 MB | PASS |
| 10 MB `structure` | <= 8s | 17.442s (rebench 26.693s) | **5.084s** | 37.1 MB | **PASS** |
| 10 MB `profile` | <= 12s | 26.399s (rebench 41.856s) | 16.457s | 103.1 MB | **MISS** (+4.46s) |
| 10 MB `architecture` | — | 27.188s | 18.000s | 103.9 MB | PASS |
| 10 MB `export` | <= 45s | 167.367s | **42.577s** | 200.1 MB | **PASS** |
| 10 MB `export --export-duckdb` | — | N/A | 56.308s | 284.7 MB | PASS |
| 100 MB `metadata` | — | 0.193s | 0.234s | 33.8 MB | PASS |
| 100 MB `structure` | <= 30s | 101.684s | 89.503s | 37.2 MB | **MISS** |
| 100 MB `profile` | <= 60s | 150.047s | 159.265s | 106.4 MB | **MISS** |
| 100 MB `architecture` | <= 90s | 159.459s | 172.641s | 108.7 MB | **MISS** |
| 100 MB `export` | <= 120s | Timeout 240s | Timeout 300s | — | **MISS** |
| 500 MB `metadata` | — | 0.897s | 0.920s | 33.7 MB | PASS |
| 500 MB `structure` | <= 240s | Timeout 240s | Timeout 300s | — | **MISS** |

**Component Benchmarks:**
- `ExactRelationalVerifier` on 120,000 fact rows + 5,000 dim rows: Polars -> DuckDB load `0.2883s`; PK + composite PK + FK + orphan + FD checks `0.0801s`.
- `ExperimentalCalamineAdapter` (`fastexcel==0.22.0`): `1.184s` (10 MB) and `20.647s` (100 MB); rejected for canonical financial paths due to measured fidelity defects.

---

## 4. Verification & Packaging Evidence

- Full unittest suite (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`): **130/130 PASS** (0 failures, 0 errors, 0 skips).
- Legacy fallback spot-check (`test_extraction.py` + `test_architecture.py` under `engine="legacy"`): **26/26 PASS**.
- Wheelhouse manifest verification (`tools.build_pilot --verify-wheels`): **9/9 wheels PASS** (`any`, `win_amd64`).
- Clean-room offline venv install (`--no-index --only-binary=:all: --require-hashes --find-links wheelhouse`): **`pip check` -> No broken requirements found**, smoke import `duckdb 2.0.1`, `polars 2.2.0`, `pyarrow 26.0.1`, `fastexcel 0.22.0` OK.
- Candidate archive built & verified in temporary directory (`db2d38051e49c9baa27ae89c685e74b93c275aa8d8e1291f4a2e6f9f7b09da5a`).
- Preserved release `dist/ExcelLens-1.0.0-Stable-Windows.zip` verified untouched (`37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`).

---

## 5. R02 Handover Contracts

1. **Compiled OOXML SAX Tokenizer (Top Priority):** Replace pure-Python `pyexpat` callback dispatch in `src/v2/ingest.py::scan_worksheet_single_pass` with a compiled native parser (e.g., Rust PyO3 `quick-xml` enforcing `forbid_dtd`, `forbid_entities`, `xml_depth`, `record_chars`, hidden-row/col filtering, and exact `<v>`/`<t>`/`<f>`/`@s`/`@t` string preservation) emitting `CanonicalBatch` / Arrow buffers directly to break the 100 MB–500 MB CPython callback wall.
2. **Single-Pass Export Reuse:** Persist authorized `CanonicalBatch` / Arrow shards into authorized temporary DuckDB/Parquet staging during `analyze(..., "export")` when `--allow-data-export` is set so `extract_v2` avoids re-parsing 464 MB+ XML a second time.
3. **Wire Full-Population `ExactRelationalVerifier` into V2 `Discovery`:** Connect `src/v2/relational.py` to replace the 512-row reservoir in `architecture` mode (`CapabilityState.VERIFIED` vs `CapabilityState.SAMPLED`).
