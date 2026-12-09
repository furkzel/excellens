# ExcelLens V2 — Release Candidate Acceptance Summary (`2.0.0-rc1`)

**Verdict:** `R04_RELEASE_CANDIDATE_VERIFIED`  
*(Local engineering, security, integrity, desktop UX, offline clean-room installation, and all 8 mandatory performance targets verified. Release Candidate `2.0.0-rc1` is NOT a `Stable` release; owner acceptance, corporate IT review, and remote GitHub Actions CI run upon push/tag remain explicitly separate.)*

---

## 1. Acceptance Gate Matrix

| Gate | Status | Evidence |
|---|---|---|
| Baseline + R04 regression & red-team tests | **PASS** | `166 / 166` passed (`0` failed, `0` errors, `0` skipped) in workspace & clean-room venvs |
| R03 Priority Zero artifact defects (4.1–4.7) | **PASS** | Mapping snapshots hashed, duplicate/revision dispositions enforced (`disposition_required`), `EXCEPT ALL` + `_gold_lineage`, typed `schema.sql` (`BIGINT`/`DECIMAL`/`DATE`) + `duckdb_columns()` catalog reconciliation, coherent `run_id`, relative paths |
| No critical authorization defect / non-escalation | **PASS** | Default-deny preserved; closing `<sheetProtection>` bypass (`src/analyzer.py`) verified by `test_trailing_sheet_protection_fails_closed_even_without_sst_or_tables` |
| Exact financial precision & reconciliation | **PASS** | Leading zeros, 64-digit `Decimal`, exact per-(partner, period, measure) & Bronze/Silver/Gold bag equivalence verified |
| Mandatory performance targets (all 8) | **PASS (8/8)** | `10 MiB` (`2.840s`/`6.235s`/`9.961s`), `100 MiB` (`27.556s` 3-run median `<= 30s`, `57.484s` 3-run median `<= 60s`, `76.524s <= 90s`, `94.475s <= 120s`), `500 MiB structure` (`138.011s <= 240s`, `37.2 MB` Peak WS) |
| Desktop UX & real graphical Windows verification | **PASS** | Unified 7-section Light/Dark Tkinter shell, cold startup median `0.5824s <= 1.5s`, UI switching `< 40ms`, `9` screenshots in `artifacts/r04_gui_screenshots/` |
| Offline clean-room install (Turkish & spaces path) | **PASS** | Unzipped `ExcelLens-2.0.0-rc1-Windows.zip` into `%TEMP%\ExcelLens Çalışma Alanı\App`, installed default `8` wheels (`requirements-experimental.txt` excluded), `pip check` + `166/166` tests PASS |
| Reproducible RC1 package & preserved Stable ZIP | **PASS** | `dist/ExcelLens-2.0.0-rc1-Windows.zip` (`101,654,557` B, SHA-256 `ac1ca157...`) verified; `dist/ExcelLens-1.0.0-Stable-Windows.zip` SHA-256 unchanged (`37203be0...`) |
| External / institutional `Stable` gates | **EXTERNAL / PENDING** | Owner sign-off, corporate IT approval, remote GitHub Actions CI run upon push/tag, non-`3.13-win_amd64` Python expansion, and `500 MiB` full profile/export (explicitly outside validated envelope) |

---

## 2. Validated Operating Boundaries

- **Formats:** Static `.xlsx` / `.xlsm` only (no `.xls`, `.xlsb`, encrypted workbooks, Excel COM, VBA execution, or formula recalculation).
- **500 MiB Scale Envelope:** Validated ONLY for `metadata` (`1.043s`) and `structure` (`138.011s`, `37.2 MB` Peak WS); `profile`, `architecture`, and `export` remain `NOT VALIDATED AT 500 MB`.
- **Supported Runtime Matrix:** Verified exclusively on **Windows 11 x64 + CPython 3.13.17 x64** (`3.13-win_amd64`) due to bundled `pyarrow==26.0.1` (`cp313-win_amd64`).
- **Experimental Reader:** `fastexcel==0.22.0` (`requirements-experimental.txt`) is excluded from default clean-room installations and kept opt-in experimental only.
