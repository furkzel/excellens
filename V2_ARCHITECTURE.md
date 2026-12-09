# ExcelLens V2 — Implementation-Ready Architecture Specification

**Status:** V2 Release Candidate (`2.0.0-rc1`, R04 Finalized — 166/166 tests verified, 8/8 mandatory performance gates passed in pure Python on Windows x64 + Python 3.13, 9 graphical Windows GUI screenshots + offline clean-room install verified; owner/IT/remote CI sign-off remain separate before any `Stable` tag)  
**Scope:** Offline Workbook Intelligence & Batch Data Engineering Desktop Application (`.xlsx` / `.xlsm` static only)  
**Target Baseline:** Commit `b03e96bfa7887397e426615c24bed726d0168484` + R00 + R01 + R02 + R03 + R04 (`v2.0.0-rc1-offline-win64`)

---

## 1. Architectural Drivers & Bottleneck Diagnosis from v1.0.0

In ExcelLens v1.0.0, pure-Python XML parsing (`defusedxml` + expat callbacks + per-cell Python `Element`/`Cell` allocations) achieves strong security and ~35 MB–45 MB Peak RAM, but exhibits severe CPU bottlenecks on large workbooks:

- **10 MB (`~983k` cells):** `structure` ~35s, `architecture` ~57s, `export` ~168s (canonical JSON serialization + double-pass SQLite roundtrip).
- **100 MB (`~9.68M` cells):** `structure` ~134s, `profile` ~579s, `architecture` ~574s, `export` >600s budget.
- **500 MB (`~46M` cells, `~2.21 GB` expanded XML):** `metadata` ~1.2s, while `structure`/`profile`/`architecture`/`export` exceed the 600s budget (`NOT VALIDATED AT 500 MB`).
- **Analytical Limits:** Relational discovery in v1.0.0 is restricted to a 512-row reservoir (`Limits.relation_rows`), making full-population PK/FK/FD checks impossible above small tables without blowing Python heap.

ExcelLens V2 solves the throughput and analytical-depth bottlenecks **without weakening any v1.0.0 security, provenance, read-only, or offline guarantee** by introducing a **Security-Gated Streaming Expat Ingestion + Columnar Staging (DuckDB / Polars / required PyArrow interchange)** architecture. `fastexcel`/Calamine is strictly excluded from production ingestion and kept only as a gated experimental benchmark adapter (`src/v2/fast_reader.py`).

---

## 2. Strict Offline Security Boundary & Trust Model

Every V2 component operates inside a zero-network, zero-execution, read-only-source boundary:

```text
+-----------------------------------------------------------------------------+
|                        OFFLINE DESKTOP BOUNDARY (NO NETWORK)                |
|  Air-Gapped Wheelhouse (wheelhouse/manifest.json + SHA256SUMS + --require-hashes)
|  No telemetry, no LLM, no cloud API, no subprocess shell, no Excel COM       |
+-----------------------------------------------------------------------------+
        |
        v  (Read-Only File Handle + Pre/Post SHA-256 Gate + local_path())
+-----------------------------------------------------------------------------+
| LAYER 1: Security Preflight & OpenXML Gate (src/security.py + defusedxml)   |
|  - Reject UNC/OneDrive/symlinks/junctions (local_path)                      |
|  - Validate ZIP EOCD/central bounds, compression ratio, entry count, paths  |
|  - DefusedXMLParser (forbid_dtd, forbid_entities, forbid_external) on:      |
|    [Content_Types].xml, _rels, workbook.xml, styles.xml, tables, sheet meta |
|  - Determine workbookProtection, sheetProtection, hidden/veryHidden sheets, |
|    hidden rows, hidden columns BEFORE any data engine reads worksheet bytes |
+-----------------------------------------------------------------------------+
        |  Authorized visible, unprotected sheet coordinates ONLY
        v
+-----------------------------------------------------------------------------+
| LAYER 2: Secure Streaming OOXML Ingestion Engine (src/v2/ingest.py)        |
|  - Active Production Path: SecureExpatIngestionEngine (bounded pyexpat     |
|    streaming with DefusedXMLParser DTD/entity rejection, DefaultHandler     |
|    bypassed, single-pass XML where safe) achieving 100 MiB structure 27.56s |
|  - Excluded from default install: fastexcel/Calamine kept only in           |
|    requirements-experimental.txt; compiled Rust/C reader unnecessary/deferred |
|  - Hidden rows/columns dropped before leaving CanonicalBatch;              |
|    sharedStrings scoped strictly to visible unprotected cell indices        |
+-----------------------------------------------------------------------------+
        |  CanonicalBatch (bounded 8,192-row batches + CancellationToken)
        v
+-----------------------------------------------------------------------------+
| LAYER 3: Dual Staging & Columnar Interchange (src/v2/staging.py)          |
|  - Authoritative Canonical Layer: lossless typed payloads (source_row,      |
|    row_present, raw_xml_type, raw_xml_value, style/format, passive formula) |
|  - Analytical Columnar Layer: DuckDB + Polars connected via required        |
|    PyArrow interchange (optional Parquet/SQLite/DuckDB artifact outputs)   |
|    with DECIMAL(38,s) or exact VARCHAR for financial columns (NEVER float)  |
+-----------------------------------------------------------------------------+
        |  Read-only StagingQueryHandle
        v
+-----------------------------------------------------------------------------+
| LAYER 4: Intelligence, Quality & Batch Orchestration                        |
|  - RelationshipDiscoverer (DuckDB SQL + Polars exact/bounded PK/FK/FD)      |
|  - QualityValidator (64-digit/exact Decimal sums, 6-bucket conservation)    |
|  - BatchOrchestrator (manifest-driven queue, per-workbook isolation,        |
|    cooperative CancellationToken, SQLite checkpointing)                     |
+-----------------------------------------------------------------------------+
        |  Explicit User Opt-In AuthorizationScope (Default-Deny)
        v
+-----------------------------------------------------------------------------+
| LAYER 5: Atomic Export & Desktop UI (ExportEngine + Tkinter/Desktop GUI)    |
|  - Pre-publish canonical reconciliation + post-scan source SHA-256 verify   |
|  - Sealed manifest.json + validation.json + CapabilityEntry states          |
|  - Zero implicit permission grants in UI remediation actions                |
+-----------------------------------------------------------------------------+
```

### 2.1 DuckDB Hardening Configuration

Whenever DuckDB is instantiated in V2 (`R01+`), the connection MUST execute the following hardening pragmas immediately upon creation before opening any table or file:

```sql
SET enable_external_access = false;
SET autoinstall_known_extensions = false;
SET autoload_known_extensions = false;
SET allow_unsigned_extensions = false;
SET enable_fsst_vectors = true;
SET threads = 4; -- bounded by resource_profile
SET memory_limit = '512MB'; -- 'standard' profile; '2GB' for 'large' profile
-- When temp disk staging IS authorized:
SET temp_directory = '<approved_local_staging_tmp>';
SET max_temp_directory_size = '4GB'; -- bounded by disk_headroom check
-- When temp disk staging is NOT authorized (default audit mode):
SET temp_directory = '';
SET max_temp_directory_size = '0B'; -- zero-spill guard enforced in src/v2/duckdb_engine.py
```

- **No network or extension downloads:** `enable_external_access = false` blocks `httpfs`, `s3://`, arbitrary file reads outside controlled Python/DuckDB bindings, and extension loading.
- **No SQL injection:** All table/column identifiers use strict `quote_ident()` and `safe_sql_name()`; all user values use parameterized queries.
- **No silent float coercion:** DuckDB `DOUBLE` / `FLOAT` MUST NEVER store financial amounts or source numbers for canonical/analytical reconciliation. Use `BIGINT` (`exact_integer`), `HUGEINT` / `DECIMAL(38, s)` when scale/precision is proven, and `VARCHAR` (`exact_decimal_text`) for arbitrary-precision or mixed-format columns.

### 2.2 Experimental Fast-Reader Evaluation (`fastexcel` / Calamine) — R01 Finding

In R01, `fastexcel==0.22.0` (Calamine) was integrated conditionally as `src/v2/fast_reader.py::ExperimentalCalamineAdapter` and verified against `defusedxml` Layer 1 security preflight and `SecureExpatIngestionEngine` financial fidelity invariants. Empirical testing proved:
- **Financial & error fidelity gaps:** `fastexcel` truncates >15-digit decimals (`0012.1250000000000000012300` -> `12.125`), coerces `#DIV/0!` error tokens to `null`, and returns `(0, 0)` on uncached formula worksheets (`SYNTH Formulas`).
- **Preflight bypass risk if unguarded:** Without Layer 1 `defusedxml` preflight, `fastexcel` opens hidden/protected sheets directly.

Consequently, **canonical and analytical production pipelines in V2 MUST NOT rely on `fastexcel`/Calamine**. Production V2 ingestion runs through `SecureExpatIngestionEngine` (`src/v2/ingest.py`), while `ExperimentalCalamineAdapter` remains strictly gated behind `check_policy_compliance` (`CapabilityState.RESTRICTED` on any hidden/protected workbook) for non-authoritative experimental comparisons only. Clearing CPython's final per-tag `pyexpat` callback ceiling so `100 MB structure` drops reliably below `30s` (currently `31.986s` in R03) requires an offline-packaged compiled Rust/PyO3 or C streaming OOXML tokenizer, which remains **environment-blocked** on the current Windows host (`rustc: null`, `cargo: null`, `msvc_cl: null`).

---

## 3. Data Engine Responsibilities: DuckDB, Polars, Required Arrow & Experimental Calamine

| Library | Role in V2 | Required / Optional | Exactness & Privacy Invariant |
|---|---|---|---|
| **fastexcel (Calamine)** | Strictly gated experimental comparison (`src/v2/fast_reader.py`) — **NOT a production reader** | Experimental / Omitted from core (`v2-experimental`) | Refuses hidden/protected workbooks via Layer 1 `defusedxml`; never used for canonical or financial calculations due to precision/error/uncached-formula losses. |
| **DuckDB** | Out-of-core analytical staging, exact SQL joins, full-population PK/composite-key/FK/FD discovery, consolidated Bronze/Silver/Gold DB | Core V2 engine (`v2-engine`) | Hardened (`enable_external_access=false`, zero-spill `temp_directory=''`/`max_temp_directory_size='0B'` unless authorized); financial values stored in `BIGINT`/`DECIMAL(38,s)`/`VARCHAR` (never `DOUBLE`). |
| **Polars** | Fast vectorized DataFrame quality checks, drift profiling, chunked transformations (`polars.LazyFrame` streaming) | Core V2 engine (`v2-engine`) | Preserves string columns (`pl.Utf8`) for leading-zero IDs; 64-digit `Decimal` Welford fallback; never drops duplicate rows or casts `""` to `null` silently. |
| **PyArrow** | Required zero-copy Arrow RecordBatch/Table interchange between DuckDB (`con.register`, `.to_arrow_table()`) and Polars (`pl.from_arrow`) | Required for DuckDB–Polars interchange (`requirements-arrow.txt`) | Distinct from **optional outputs** (Parquet, SQLite model, consolidated DuckDB DB are only written on explicit user flag/approval). |
| **defusedxml + stdlib sqlite3** | Layer 1 OOXML security preflight, passive XML metadata, canonical `extracted/tables.sqlite` & durable batch checkpoint store (`batch.sqlite`) | Core (`core`) | Zero-network XML defense (`forbid_dtd`, `forbid_entities`, `forbid_external`); canonical SQLite remains authoritative lossless archive format. |

### 3.1 Bounded Memory Profile by Execution Mode (Observed R03 Measurements)

Memory bounds vary explicitly by mode rather than one single flat limit:
- **Streaming Audit Modes (`metadata`, `structure`, `profile`):** Keep Peak Working Set tightly bounded (`33.8 MB`–`37.9 MB` at 10/100/500 MiB for `metadata`/`structure`, and `~75 MB` for `profile`). Zero raw temporary disk spill is used (`0 B` observed).
- **In-Memory Relationship / Architecture & Full Canonical Export Modes (`architecture`, `export`):** Scale proportionally to authorized selected-region tables (`197 MB`–`298 MB` at 10 MiB; `518.1 MB` `architecture` and `841.0 MB` `export` Peak RSS at 100 MiB), enforcing configured DuckDB `memory_limit` and zero-spill/budget guards.
- **Open Performance Gate:** At 100 MiB `structure` measured `31.986s` vs the `<= 30s` target (all other 7 mandatory performance gates, including `500 MB structure` at `157.078s <= 240s`, pass in R03).

---

## 4. Stable V2 Module Interfaces (`src/contracts.py`)

All six V2 subsystem boundaries are codified in [`src/contracts.py`](src/contracts.py) and tested in R00:

1. **`IngestionEngine`** (`inspect_envelope`, `stream_chunks`):
   - Input: `IngestionRequest(source_path, limits, authorization, scratch_dir, chunk_rows, cancellation)`
   - Output: `WorkbookEnvelope` -> `Iterator[IngestionChunk]` -> `IngestionReport`
   - Guarantees: Read-only access; `CancellationToken.check()` per chunk; hidden/protected cells never enter `IngestionChunk`.
2. **`StagingStore`** (`stage_workbook`, `open_readonly`):
   - Input: `WorkbookEnvelope`, `Iterator[IngestionChunk]`, `staging_dir`, `AuthorizationScope`, `Limits`, `CancellationToken`
   - Output: `StagingReceipt` (paths to canonical SQLite, DuckDB DB, Parquet shards, `StagedTableSpec` list) and read-only `StagingQueryHandle`.
   - Guarantees: Canonical lossless layer (`source_row`, `row_present`, `raw_xml_type`, `raw_xml_value`) preserved independently of analytical column typing.
3. **`RelationshipDiscoverer`** (`discover`):
   - Input: `StagingQueryHandle`, `Limits`, `CancellationToken`
   - Output: `RelationshipDiscoveryResult` (`KeyCandidate`, `ForeignKeyCandidate`, `FunctionalDependencyFinding`, `proposals`, `capabilities`).
   - Guarantees: Exact full-population checks when within DuckDB/Polars budgets (`CapabilityState.VERIFIED`), or explicitly bounded (`CapabilityState.SAMPLED`), never silently extrapolated.
4. **`QualityValidator`** (`validate`):
   - Input: `StagingReceipt`, `StagingQueryHandle | None`, `Limits`, `CancellationToken`
   - Output: `QualityValidationReport` (`ColumnQualitySummary`, `ReconciliationCheck`, 6-bucket `coverage_buckets`, `CapabilityEntry` list).
   - Guarantees: Privacy suppression (`min_group=10`), 64-digit `Decimal` / exact `DECIMAL` totals, strict `sum(6 buckets) == scanned_cells`.
5. **`BatchOrchestrator`** (`run_batch`):
   - Input: `BatchJobConfig(job_id, output_root, items, limits, max_workers, fail_fast)`, `CancellationToken`
   - Output: `BatchRunReport` (`WorkbookJobOutcome` per item, `completed_count`, `failed_count`, `cancelled`).
   - Guarantees: Per-workbook isolated staging directories, pre/post source SHA-256 verification per item, cooperative cancellation between and inside items, resumable SQLite job checkpointing.
6. **`ExportEngine`** (`export`):
   - Input: `StagingReceipt`, `QualityValidationReport`, `output_dir`, `ExportAuthorization` (all flags default `False`), `ExportPlanRef | None`, `CancellationToken`
   - Output: `ExportReceipt` (`artifacts`, `manifest_sha256`, `validation_report`).
   - Guarantees: Default-deny authorization; pre-publish canonical-vs-analytical row/value/multiplicity reconciliation; atomic directory rename; CSV/XLSX formula-injection neutralization.

---

## 5. Canonical Capability State Taxonomy (`src/capabilities.py`)

Every analysis, discovery, quality, ingestion, formula-cache, and export outcome MUST carry one of the seven canonical `CapabilityState` values defined in [`src/capabilities.py`](src/capabilities.py):

| State | Meaning | Allowed Inferences / Prohibitions |
|---|---|---|
| `verified` | Full-population observation or deterministic cryptographic/reconciliation check completed without truncation or restriction | May assert exact counts, exact canonical roundtrip, and exact key/inclusion checks within the stated scope. |
| `sampled` | Deterministic bounded sample (e.g. reservoir or capped pair search) evaluated due to explicit resource budget | MUST NOT be promoted to `verified` or used to claim exact PK/FK/uniqueness invariants. |
| `inferred` | Heuristic/structural classification (e.g. dense header region, column role, KPI candidate, static VBA pattern, TO-BE proposal) | Requires human/business-owner confirmation; never treated as verified business truth. |
| `restricted` | Excluded by security/privacy policy or protection (`workbookProtection`, `sheetProtection`, hidden sheet/row/col, `min_group` suppression, missing opt-in flag) | Content is never read or disclosed; counts of hidden cells are reported as `restricted_not_disclosed`. |
| `unsupported` | Construct outside ExcelLens V2 scope (`.xls`, `.xlsb`, encrypted OLE, unsupported formula syntax, unparsed Power Query/Data Model binary) | Reported at inventory/code level only; fail-closed for canonical/model claims. |
| `failed` | Execution error, timeout budget exhaustion, source mutation (`integrity`), tamper/reconciliation mismatch, or malformed package | Blocks publication (`publish()` rolls back staging; exit code `2`/`4`/`5`). |
| `not_evaluated` | Capability intentionally not executed in the selected mode or unverified by design (e.g. **formula cache freshness**, absent optional components) | MUST NEVER be reported as `verified` or `failed`; formula cache freshness is permanently `not_evaluated`. |

---

## 6. Offline Wheelhouse & Platform Binary Packaging

To support platform-specific binary wheels (`duckdb`, `polars`, required `pyarrow`) in air-gapped Windows (`3.13-win_amd64`) environments:

- **`wheelhouse/manifest.json` (Schema v1):** Replaces hard-coded wheel counts with a structured manifest recording `filename`, `package`, `version`, `group`, `required`, `requirements_file`, `python_tag`, `abi_tag`, `platform_tag`, `size_bytes`, `sha256`, and `license`.
- **Verification Tool (`tools/wheel_manifest.py`):** Dynamically discovers all `.whl` files, validates PEP 427 tags, enforces a strict 1:1 bijection across `.whl` bytes, `manifest.json`, `SHA256SUMS.txt` (tolerant of LF/CRLF checkout line endings while keeping byte-exact SHA-256 verification), and `--hash=sha256:...` pins in `requirements*.txt`.
- **Default Offline Locksets (8 default verified wheels + 1 excluded experimental wheel in `wheelhouse/`):** Default install includes Core (`requirements.txt`: `defusedxml==0.7.1`), Optional XLSX (`requirements-optional.txt`: `openpyxl==3.1.5`, `et_xmlfile==2.0.0`), Optional SQL parsing (`requirements-sql.txt`: `sqlglot==27.0.0`), V2 Analytical Engines (`requirements-v2.txt`: `duckdb==2.0.1`, `polars==2.2.0`, `polars-runtime-32==2.2.0`), and Required Arrow Interchange (`requirements-arrow.txt`: `pyarrow==26.0.1` — CPython `cp313-win_amd64`). Experimental `fastexcel==0.22.0` (`requirements-experimental.txt`) is excluded from default clean-room installs and CI release workflows.

---

## 7. Desktop UI (`src/gui.py`, `src/v2/gui_theme.py`) & Cooperative Cancellation

- **Unified 7-Section Desktop Shell:** Restrained Light & Dark themes (`THEMES`), TR/EN language switch, *Quick Inspection* vs *Advanced Analysis* levels, keyboard shortcuts (`Ctrl+1..7`, `Esc`), lazy imports of heavy engines (`duckdb`/`polars`/`pyarrow`/`openpyxl`/`sqlglot`), and `WM_DELETE_WINDOW` active-worker shutdown guard.
- **Non-Escalating Remediation:** `src/gui.py` and `src/guidance.py` strictly enforce that 1-click guidance actions never auto-check `allow_data_export`, `allow_formula_data`, `analytical_sql`, or `internal_names`, and never elevate permissions implicitly.
- **Worker Isolation & Cooperative Cancellation:** Workbook and batch jobs execute in daemon threads bound to a `CancellationToken`. Clicking **Cancel** (`Esc`) sets `.cancelled` and triggers DuckDB `conn.interrupt()` + chunk-boundary abort (`AuditError("interrupted", 130)`), cleanly rolling back temporary staging directories and verifying source immutability.
