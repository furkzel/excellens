# ExcelLens v1.0.0 (Stable) — Independent Final Review & Handover Report

**Release Status**: `V1_0_0_STABLE_READY` (Windows 11 x64 + Python 3.13.17 validated; explicit scope envelope documented below for Python 3.15, 500 MB scan modes, and corporate acceptance)  
**Review Date**: 2026-12-08  
**Target Platform Validated**: Windows 11 Pro 10.0.26200 x64 · Python 3.13.17 x64 · Offline Wheelhouse (`defusedxml==0.7.1`, `openpyxl==3.1.5`, `et_xmlfile==2.0.0`, `sqlglot==27.0.0`)

---

## 1. Executive Verdict & Gate Matrix

| Gate | Scope | Status | Evidence / Restriction |
|---|---|---|---|
| Baseline & V1/V2 Preservation | Original ZIPs untouched | **BLOCKED (Hash Read)** | Directory metadata unchanged (`V1`: 347,500 B; `V2`: 874,416 B). OS ACL denies read access (`PermissionError(13)`); ACLs intentionally untouched. |
| FR01 — Math & Core Code | Dates, formats, Welford, quantiles, MAD, SCC, formulas | **PASS** | 6 confirmed defects fixed + verified via independent `Fraction`/Tarjan oracles in `tests/test_fr01_math_oracles.py`. |
| FR02 — Scale & 500 MB | 10 MB / 100 MB / ≥500 MB multi-sheet benchmarks | **PARTIAL (Scope Restricted)** | 10 MB all 5 modes **PASS**; 100 MB `metadata`/`structure`/`profile`/`architecture` **PASS** (`export` not run within 600s budget); 500 MB (`500,074,225` B, 5 sheets) `metadata` **PASS** (1.163s), `structure`/`profile`/`architecture`/`export` **NOT VALIDATED AT 500 MB** (600s per-mode budget exceeded on ~2.21 GB XML). |
| FR03 — Analytical SQL | `--analytical-sql` projection + exact decimal/scaled int | **PASS** | Verified in `tests/test_fr03_analytical_sql.py` (Orders/Products `JOIN`/`GROUP BY`/`SUM`, `scaled_integer_with_text`, `exact_decimal_text`, leading zeros, `""` vs `NULL`, pre-publish rollback). |
| FR04 — Transformations | Approved plans, `decompose`/`append`/`reorder`/`rename` | **PASS** | Full row+multiplicity+value-level FD checks verified in `tests/test_fr04_transformations.py`. |
| FR05 — Coverage & Lineage | 6-bucket non-overlapping cell reconciliation | **PASS** | `Sentetik Mimari.xlsx`: 6 sheets, 8 regions, 136 body rows, 26+432+2+0+7+0 = 467 cells, 16 absent positions (`tests/test_fr05_coverage_lineage.py`). |
| FR06 — Security & Privacy | ZIP/XML/SQL/HTML/XLSX/network/subprocess isolation | **PASS** | Verified in `tests/test_fr06_security_privacy.py` & `tests/test_security.py`. OS isolation/sync remain IT responsibility. |
| FR07 — Python Compatibility | Python 3.13.17 x64 runtime; Python 3.15 check | **PARTIAL** | Python 3.13.17 x64 **PASS**. Python 3.15 **NOT VALIDATED ON PYTHON 3.15** (not installed locally). |
| FR08 — VBA & SQL | SQLGlot static parsing; built-in MS-CFB/MS-OVBA VBA | **PASS (Synthetic Binary Oracles)** | SQLGlot **PASS** (`tests/test_fr08_vba_sql.py`). Built-in pure-Python MS-CFB + MS-OVBA RLE static reader (`src/vba_reader.py`) **PASS** on synthetic binary `vbaProject.bin` (multi-chunk RLE, protection `DPB=`, malformed/bomb rejection); zero external wheels needed. |
| FR09 — Reporting Polish | Executive summary, SVG figures, HTML/XLSX parity | **PARTIAL (Browser Pending)** | Canonical HTML/XLSX parity & accessible `<figure>`/`<figcaption>` SVGs **PASS** (`tests/test_fr10_terminology_reporting.py`). Headless Chrome/Edge screenshot blocked in sandbox → visual render **PENDING**. |
| FR10 — Terminology & Ranking | TR/EN terms, insurance concepts, KPI grouping, ranking | **PASS** | Verified in `tests/test_fr05_coverage_lineage.py` & `tests/test_fr10_terminology_reporting.py`. |
| FR11 — Stable Release Package | Non-overwriting ZIP, clean-room offline venv install | **PASS** | Verified on extracted `ExcelLens-1.0.0-Stable-Windows.zip` (`107/107` tests, `--check`, GUI + CLI). |
| FR12 — Handover & Docs | Updated docs + Turkish quick-start + handover gates | **PASS** | Complete in `README.md`, `docs/USER_GUIDE.md`, `docs/METHODOLOGY.md`, `docs/VERIFICATION.md`, `docs/DEPENDENCIES.md`, `docs/MAINTENANCE.md`, `CHANGELOG.md`. |
| Corporate Gates | IT security review, real-data pilot, owner acceptance | **BLOCKED (External)** | Outside local synthetic scope; requires authorized workplace execution. |

---

## 2. Findings Ledger

| ID | Severity | Area | Expected vs Observed | Fix & Regression Test |
|---|---|---|---|---|
| **DEF-01** | High | `src/extractor.py` (`decode_date_serial`) | Negative serials became pre-1900 dates; 1900 serial `[0,1)` jumped 1 day between `0` and `0.5`; `int(...)` truncated 1 µs on `1/3` day. | Rejected `< 0`; flagged 1900 `[0,1)` as `date_fictitious`; rounded exact `Decimal` microseconds (`test_fr01_math_oracles.py`). |
| **DEF-02** | Medium | `src/extractor.py` (`number_kind`) | 4-section custom format `#,##0.00;(#,##0.00);"-";@` matched `@` in 4th text section and misclassified numbers as `identifier_format`. | Added `_format_sections()` to evaluate only numeric sections `[:3]` outside quotes/escapes (`test_fr01_math_oracles.py`). |
| **DEF-03** | Medium | `src/profiling.py` (`Column`, `quantile`) | Standalone `Column` ran at default 28-digit Decimal precision (catastrophic cancellation on `1e22 + [1..20]`); `quantile([])` raised `IndexError`. | Added `WELFORD_CONTEXT = Context(prec=64)` and empty guard in `quantile()` (`test_fr01_math_oracles.py`). |
| **DEF-04** | High | `src/exporter.py` (FR03 Analytical SQL) | No ordinary named SQL column projection existed over canonical JSON payloads; manual JSON parsing required for `SELECT`/`JOIN`/`GROUP BY`. | Added `--analytical-sql` opt-in producing verified `analytics/analytical.sqlite`, `schema.sql`, `analytical_mapping.json`, `example_queries.sql` (`test_fr03_analytical_sql.py`). |
| **DEF-05** | Low | `src/optimizer.py` (`entropy`, keys) | Single-category `entropy` returned `-0.0`; `single_key` used float `u == 1`; `possible_fk` omitted explicit `unmatched == 0`. | Normalized `-0.0` to `0.0`; used integer `len(freq) == population` and `unmatched == 0` (`test_fr01_math_oracles.py`). |
| **DEF-06** | Medium | `src/formulas.py`, `src/analyzer.py` | `strip("'")` corrupted sheet names starting/ending with `'`; duplicate shared anchor double-counted `unresolved_formulas`; `graph_stats` did not deduplicate caller edges. | Added `unquote_sheet()`, early `return` on invalid shared anchor, and `edge_set = set(edges)` (`test_fr01_math_oracles.py`). |
| **DEF-07** | Medium | `src/intelligence.py`, `src/analyzer.py` (FR05) | No non-overlapping 6-bucket accounting reconciling `scanned_cells` to headers, body, footers, unresolved regions, and standalone formulas; `selected_region_pass_is_not_full_workbook_reconstruction` flag absent. | Added O(1)-fast-path 6-bucket accounting + `validation.json` coverage flags (`test_fr05_coverage_lineage.py`). |
| **DEF-08** | Medium | `src/exporter.py` (`decompose`) | `decompose` checked cell-JSON equality, missing conflicting FD values if cells differed only by Excel `style_id`. | Added value-level `(key_type, key_val) -> (dep_type, dep_val)` FD check in `decompose()` (`test_fr04_transformations.py`). |
| **DEF-09** | Low | `src/analyzer.py` (`audit_connections`) | `savepassword` attribute not listed among restricted connection attributes. | Added `"savepassword"` to credential attribute redaction check. |
| **DEF-10** | Medium | `src/intelligence.py`, `src/optimizer.py`, `src/reporter.py` (FR10) | `Net Earned Premium` lacked domain KPI classification; `Actual`/`Budget`/`Variance` not separated in `NEGATIVE`; `TO-BE`/`Findings` lacked substantive priority ordering; partial TR gaps. | Added `domain_concept()`, `currency_suffix()`, `NEGATIVE` actual/budget/variance group, KPI grouping, substantive sort order, and expanded `TR` (`test_fr05_coverage_lineage.py`, `test_fr10_terminology_reporting.py`). |
| **DEF-11** | Medium | `src/reporter.py` (FR09) | HTML lacked executive first-screen summary, AS-IS diagram, `<figure>`/`<figcaption>` textual alternatives, and collapsed detail tables. | Added `write_exec_summary`, `as_is_diagram`, `<figure>`/`<figcaption>`/`<desc>`, skip-link, focus-visible CSS (`test_fr10_terminology_reporting.py`). |
| **DEF-12** | Medium | `src/security.py`, `src/extractor.py`, `tools/scale.py` (FR02) | `XmlRecords` built path tuples on inner cell nodes; `coord()` used regex on every cell; `scale.py` wrote only 1 data sheet hitting 1,048,576 row limit before 500 MB. | Optimized `XmlRecords`, ASCII `coord()`, direct-child iteration; upgraded `scale.py` to multi-sheet generation (`97/97` parity + 10/100/500 MB benchmarks). |
| **OBS-01** | Blocker (Env) | `dist/ExcelLens-V1/V2*.zip`, Python 3.15, `oletools`, Sandbox Browser | Original V1/V2 ZIPs have OS ACL read denial (`PermissionError`); Python 3.15 absent; `oletools` fails wheel-only resolution (`win-unicode-console`); Chrome/Edge headless screenshot fails in sandbox. | Preserved originals untouched; recorded exact blockers and marked each gate explicitly without weakening criteria. |

---

## 3. Before / After Verification & Handover Checklist

- **Test Suite**: `72/72` baseline → `107/107` final (`0` failures, `0` skipped) in both dev `.venv` and clean-room extracted `ExcelLens-1.0.0-Stable-Windows.zip` `.venv`.
- **v1.0.0 Desktop GUI, Guidance & Hardening (`src/gui.py`, `src/guidance.py`, `src/vba_reader.py`)**: Zero-dependency offline Tkinter desktop GUI (`ExcelLens.cmd`) with dismissible animated guide, explicit file/folder/scope permission buttons, 1-click error remediation, executive HTML recommendations, direct-expat `DefusedXMLParser` preflight/streaming (100 MB `structure` improved from `374.19s` to `134.65s`), opt-in `--allow-visible-shared-strings`, and built-in pure-Python MS-CFB/MS-OVBA static VBA reader.
- **Corporate Handover Steps**:
  1. **IT Security Review**: Inspect `docs/DEPENDENCIES.md`, `wheelhouse/SHA256SUMS.txt`, `src/security.py`, and OS network/sync isolation controls (OneDrive/SharePoint sync exclusion on approved local paths).
  2. **Python 3.15 Validation (if workplace uses 3.15)**: Extract RC1 ZIP, create clean Python 3.15 venv, install offline from `wheelhouse/`, run `python -m unittest discover -s tests -v` and `python main.py --check`.
  3. **Browser Visual Check**: Open `report.html` generated from `examples\Sentetik Mimari.xlsx` locally in Microsoft Edge / Chrome and confirm print preview & SVG rendering.
  4. **Synthetic Pilot → Approved Real-Data Pilot → Owner Acceptance**: Follow the Turkish quick-start in `README.md`, inspect `documentation/validation.json` and `manifest.json`, and sign off business definitions/grain before authorizing any production use. Do **not** auto-approve real model plans.
