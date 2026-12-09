# ExcelLens V2 — R00 Handover & R01 Implementation Contracts

**Reference Baseline Commit:** `b03e96bfa7887397e426615c24bed726d0168484`  
**R00 Acceptance Boundary:** Hardening, packaging, regression, benchmark, and V2 architecture contracts complete. **No new tag or Stable release has been published** (`v1.0.0` and `dist/` archives remain untouched).

---

## 1. Remaining Blockers & Open Gates

| Blocker / Gate | Current State | Impact & Required Resolution |
|---|---|---|
| 500 MB scan modes (`structure`/`profile`/`architecture`/`export`) | `failed` (`structure` timed out at `240.02s` probe; `profile`/`architecture`/`export` `not_evaluated`) | Pure-Python XML streaming on `~2.21 GB` expanded XML cannot meet interactive latency. **Resolved in R01–R02** via security-gated `python-calamine` + DuckDB/Polars. |
| 100 MB `export` mode | `failed` (`TIMEOUT_240S_BUDGET` at `240.02s`, `848.86 MB` peak temp disk) | Canonical JSON + single-row SQLite roundtrip bottleneck. **Resolved in R01/R04** via DuckDB/Parquet columnar staging. |
| Preserved V1/V2 pilot ZIP checksum read (`dist/ExcelLens-V1.0.0-*.zip`, `V2.0.0-*.zip`) | `restricted` (OS ACL `PermissionError(13)`) | ACLs intentionally untouched per constraint; owner/IT must verify in authorized shell if historical V1/V2 hashes are required. |
| Python 3.15 compatibility | `not_evaluated` | Not installed locally; target corporate Python 3.15 runtime must execute `unittest` + `build_pilot --verify-wheels` before R05 Stable claim. |
| Browser visual render screenshot | `not_evaluated` | Headless Chrome/Edge screenshot check pending local visual inspection of HTML/SVG output. |
| Corporate IT, real-data pilot & owner sign-off | `not_evaluated` | External institutional gates; required prior to any production deployment or Stable release tag. |

---

## 2. Exact Test, Wheelhouse & Benchmark Results

### 2.1 Regression Test Suite
- **Command:** `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- **Before R00 (commit `b03e96b`):** `107` tests run, `107` passed, `0` failed, `0` errors, `0` skipped (`28.226s`).
- **After R00:** `117` tests run, `117` passed, `0` failed, `0` errors, `0` skipped (`13.127s`).
  - Added [`tests/test_wheel_manifest.py`](tests/test_wheel_manifest.py) (3 tests: CI `48050211638` CRLF repro + tamper detection, extensible platform binary wheel manifest, preserved release protection + candidate ZIP verification).
  - Added [`tests/test_r00_adversarial.py`](tests/test_r00_adversarial.py) (7 tests: hidden-column coverage accounting & DoS cell budget, restricted data & `sharedStrings` & `definedNames`, formula cache status matrix & uncached quantitative column guards, malformed inputs, CLI/GUI/`CancellationToken` cancellation, CLI/GUI authorization non-escalation, 7-state capability taxonomy).
  - Updated [`tests/test_gui_and_guidance.py`](tests/test_gui_and_guidance.py) (asserts `prepare_clean_export` never enables `allow_data_export`, `allow_formula_data`, or `analytical_sql`).

### 2.2 Wheelhouse & Package Verification
- `.\.venv\Scripts\python.exe -m tools.build_pilot --verify-wheels` -> **PASS** (`4` wheels verified against [`wheelhouse/manifest.json`](wheelhouse/manifest.json), [`wheelhouse/SHA256SUMS.txt`](wheelhouse/SHA256SUMS.txt), and `requirements*.txt`).
- `.\.venv\Scripts\python.exe -m tools.build_pilot --verify dist\ExcelLens-1.0.0-Stable-Windows.zip` -> **PASS** (`37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`, untouched).
- Candidate ZIP smoke build & verify in temp dir (`ExcelLens-1.0.0-R00-Candidate-Windows.zip`) -> **PASS** (`63fd3f866a96d589b54fd294f83549e7bb32e0a931dcd604db7b79c1d2ef1f0e`, temp dir cleaned up, not published).
- `.\.venv\Scripts\python.exe main.py --check --output <temp>` -> **PASS** (exit `0`, `safe_xml: true`, `xlsx: true`, `sql_optional: true`, `vba_static_builtin: true`).

### 2.3 Benchmark Summary (`R00_BENCHMARK.json`)
- **10 MB** (`10,627,423` B compressed / `46,111,605` B expanded / `983,046` scanned cells): `metadata` `0.029s` (`33.80 MB` peak RAM, `verified`), `structure` `17.442s` (`34.59 MB`, `verified`), `profile` `26.399s` (`35.85 MB`, `sampled`), `architecture` `27.188s` (`39.21 MB`, `sampled`), `export` `167.367s` (`44.45 MB`, `126,223,395` B output dir, `sampled`).
- **100 MB** (`104,912,623` B compressed / `463,908,756` B expanded / `9,682,950` scanned cells): `metadata` `0.193s` (`33.59 MB`, `verified`), `structure` `101.684s` (`35.16 MB`, `verified`), `profile` `150.047s` (`35.83 MB`, `sampled`), `architecture` `159.459s` (`39.22 MB`, `sampled`), `export` `TIMEOUT_240S_BUDGET` at `240.017s` (`848,855,040` B peak temp disk, `failed`).
- **500 MB** (`500,074,225` B compressed / `2,213,982,268` B expanded / `46,149,221` estimated physical cells, 5 sheets, `1,442,159` body rows): `metadata` `0.897s` (`33.66 MB`, `verified`), `structure` `TIMEOUT_240S_BUDGET` at `240.025s` (`failed`), `profile`/`architecture`/`export` `not_evaluated`.

---

## 3. Complete Inventory of Changed & Added Files

### Modified Files
- [`.github/workflows/ci.yml`](.github/workflows/ci.yml) — Added `$ErrorActionPreference = 'Stop'`, `$PSNativeCommandUseErrorActionPreference = $true`, and `build_pilot --verify-wheels`.
- [`.github/workflows/release.yml`](.github/workflows/release.yml) — Added strict `pwsh` error handling, `--verify-wheels`, non-overwriting tag-derived archive naming, and `--verify`.
- [`main.py`](main.py) — Enforced `--allow-internal-names` requires `--report-policy internal`; added `KeyboardInterrupt` handler returning `130` in `run_audit_for_gui()`.
- [`src/analyzer.py`](src/analyzer.py) — Added non-disclosing `hidden_cells_excluded` and `hidden_cell_count = "restricted_not_disclosed"` in coverage metadata.
- [`src/exporter.py`](src/exporter.py) — Checked `formula is not None` before `kind == "blank"` skip in `Ledger.observe()` and `infer_analytical_columns()`.
- [`src/extractor.py`](src/extractor.py) — Separated `budget_cells` (DoS limit) from `scanned_cells` (visible unprotected cells yielded) to preserve 6-bucket conservation without leaking hidden-column counts.
- [`src/formulas.py`](src/formulas.py) — Rejected whitespace-only formulas as `unsupported_syntax` in `shape()`.
- [`src/guidance.py`](src/guidance.py) — Removed misleading `& Retry` action label and clarified `prepare_clean_export` requires explicit user approval of export permissions.
- [`src/gui.py`](src/gui.py) — Set `GuiState.analytical_sql = False` default; enforced non-escalating `apply_action` remediation boundaries.
- [`src/reporter.py`](src/reporter.py) — Aligned Welford Decimal methodology text to `64-digit Decimal`.
- [`tests/test_gui_and_guidance.py`](tests/test_gui_and_guidance.py) — Added non-escalation assertions for `prepare_clean_export`.
- [`tools/build_pilot.py`](tools/build_pilot.py) — Removed hard-coded wheel count (`!= 4`), delegated verification to `tools/wheel_manifest.py`, canonicalized manifest LF bytes inside ZIPs, protected all preserved releases.
- [`tools/publish_github.ps1`](tools/publish_github.ps1) — Removed destructive `-f`/`--clobber` flags, fixed stale commit text, required `-ConfirmPublish`.

### Added Files
- [`.gitattributes`](.gitattributes) — Deterministic LF/CRLF/binary checkout rules.
- [`wheelhouse/manifest.json`](wheelhouse/manifest.json) — Schema v1 extensible dependency manifest supporting platform binary wheels.
- [`tools/wheel_manifest.py`](tools/wheel_manifest.py) — PEP 427 + strict SHA-256 + `requirements*.txt` cross-verifier.
- [`src/capabilities.py`](src/capabilities.py) — 7 canonical `CapabilityState` values and `CapabilityEntry` model.
- [`src/contracts.py`](src/contracts.py) — 6 V2 subsystem protocols (`IngestionEngine`, `StagingStore`, `RelationshipDiscoverer`, `QualityValidator`, `BatchOrchestrator`, `ExportEngine`), `AuthorizationScope`, and `CancellationToken`.
- [`tests/test_wheel_manifest.py`](tests/test_wheel_manifest.py) — Wheelhouse & CI CRLF regression tests.
- [`tests/test_r00_adversarial.py`](tests/test_r00_adversarial.py) — Adversarial security, coverage, cache, malformed, cancellation, and authorization tests.
- [`R00_RED_TEAM_REPORT.md`](R00_RED_TEAM_REPORT.md), [`R00_FINDINGS.json`](R00_FINDINGS.json), [`R00_BASELINE_EVIDENCE.json`](R00_BASELINE_EVIDENCE.json), [`R00_BENCHMARK.json`](R00_BENCHMARK.json), [`V2_ARCHITECTURE.md`](V2_ARCHITECTURE.md), [`V2_ROADMAP.md`](V2_ROADMAP.md), [`R00_HANDOVER.md`](R00_HANDOVER.md).

---

## 4. R01 Implementation Contracts (Entry Specification)

R01 engineers MUST implement against the following frozen contracts established in R00:

1. **Dependency & Wheelhouse Contract (`wheelhouse/manifest.json`, `tools/wheel_manifest.py`):**
   - Acquire `win_amd64` + Python 3.13 (and target 3.12+) wheels for `duckdb` and `python-calamine` into `wheelhouse/` and `requirements-v2.txt` with `--hash=sha256:...`.
   - Register every wheel in `wheelhouse/manifest.json` (`group: "v2-engine"` or `"v2-ingest"`) and `wheelhouse/SHA256SUMS.txt`.
   - `python -m tools.build_pilot --verify-wheels` and `pip install --no-index --only-binary=:all: --require-hashes` MUST pass before merging any R01 code.
2. **Ingestion Contract (`src/contracts.py::IngestionEngine`):**
   - Layer 1 `Package` + `defusedxml` preflight MUST construct `WorkbookEnvelope` and enforce `workbookProtection`, `sheetProtection`, `visibility`, `hidden_rows`, and `hidden_columns` BEFORE `python-calamine` reads any worksheet bytes.
   - Yield `IngestionChunk` batches (`chunk_rows=8192` default) checking `CancellationToken.check()` per chunk.
   - `CellRecord.cache_status` MUST remain `CapabilityState.NOT_EVALUATED` for formula freshness.
3. **Staging Contract (`src/contracts.py::StagingStore`):**
   - Execute DuckDB hardening pragmas (`enable_external_access=false`, `autoinstall_known_extensions=false`, `autoload_known_extensions=false`, `allow_unsigned_extensions=false`, local `temp_directory`, bounded `memory_limit` and `max_temp_directory_size`) immediately on connection open.
   - Preserve canonical lossless layer (`source_row`, `row_present`, `raw_xml_type`, `raw_xml_value`) separately from analytical columns; never coerce financial decimals to `DOUBLE`/`FLOAT`.
4. **Capability & Regression Gate (`src/capabilities.py`):**
   - All outputs must use the 7 `CapabilityState` values (`verified`, `sampled`, `inferred`, `restricted`, `unsupported`, `failed`, `not_evaluated`).
   - All `117+` R00 tests MUST continue passing with zero skipped or weakened assertions, plus new R01 parity tests matching v1.0.0 `WorkbookReader` cell-for-cell on all existing fixtures.
