# ExcelLens v2.0.0 — Stable

ExcelLens v2.0.0 is an **offline, read-only Workbook Intelligence, Relational Schema Advisor, and Batch Data Engineering** desktop application and CLI for financial planning, actuarial, insurance, and data engineering teams.

This release promotes the verified `v2.0.0-rc1` platform to `2.0.0 Stable`. The preserved `v1.0.0 (Stable)` release and its archive (`ExcelLens-1.0.0-Stable-Windows.zip`, `sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`) remain untouched.

---

## Major Improvements Over v1.0.0

- **Workbook Intelligence (`structure` & `profile`):** Single-pass `DefusedXMLParser` / guarded Expat ingestion (`scan_worksheet_single_pass`), structured workbook object inventory, 15-role sheet & region classification, range-aware formula lineage (DAG/SCC), built-in pure-Python static MS-CFB/MS-OVBA VBA inspection (`src/vba_reader.py`), and `64`-digit `Decimal` Welford profiling via Polars.
- **Relational Schema Advisor (`architecture` & `export`):** Two-stage candidate generation and full-population DuckDB key/FK/FD verification (`ExactRelationalVerifier`), independent AS-IS (`flowchart LR`) and TO-BE (`erDiagram`) Mermaid & SVG diagrams, explicit mapping/plan approval (`transformation_plan_v2.json`), physical typed DuckDB + compatible SQLite database generation (`BIGINT`, `DECIMAL(p,s)`, `DATE`, `TIMESTAMP`, `BOOLEAN`, `VARCHAR`), catalog reconciliation (`duckdb_columns()`), and lossless unpivot/bag-equivalence checks.
- **Batch & Partner Intelligence (`src/v2/batch.py`, `consolidator.py`):** Folder/manifest queueing, SQLite crash-safe checkpoints & resume, versioned `PartnerContract` definitions, TR/EN Unicode-aware column matching with immutable signed approval snapshots, schema vs distribution drift separation, explicit duplicate/revision disposition gates, and Bronze/Silver/Gold `EXCEPT ALL` financial reconciliation.
- **Data Quality & Exact Financial Reconciliation:** Preserves leading zeros, large string identifiers, exact decimals, currency/unit/grain boundaries, explicit blank vs `NULL` distinctions, and passive formula cache availability status.
- **Redesigned 7-Section Desktop UX (`src/gui.py`, `src/v2/gui_theme.py`):** Unified Tkinter/ttk desktop shell (*Home*, *Workbook*, *Batch & Partners*, *Data Models*, *Quality & Compare*, *Exports & History*, *Settings & Diagnostics*), Light/Dark themes, Turkish/English localization, Quick Inspection vs Advanced Analysis levels, lazy heavy-engine imports (`0.58s` median cold startup), background worker isolation, cancellation checkpoints, and UTF-8 stdio handling (`configure_stdio()` in `main.main()`) for non-UTF8 Windows locales.
- **Verified Performance & Security Packaging:** All `8/8` mandatory pure-Python performance gates closed (`10 MiB`: `2.840s`/`6.235s`/`9.961s`; `100 MiB`: `27.556s`/`57.484s`/`76.524s`/`94.475s`; `500 MiB structure`: `138.011s`, `37.2 MB` Peak WS), cryptographic `wheelhouse/manifest.json` verification, and `166/166` passing regression & red-team tests.

---

## Release Assets

- `ExcelLens-v2.0.0-Windows.zip` — Verified allowlisted Windows application archive with pinned offline wheelhouse (`8` default wheels: `defusedxml`, `openpyxl`, `et_xmlfile`, `sqlglot`, `duckdb`, `polars`, `polars_runtime_32`, `pyarrow`).
- `ExcelLens-v2.0.0-Windows.zip.sha256` — Cryptographic SHA-256 verification sidecar.

---

## Offline Installation (Windows x64 · Python 3.13)

```powershell
# 1. Verify archive checksum against .sha256 sidecar and extract locally (outside OneDrive)
Get-FileHash .\ExcelLens-v2.0.0-Windows.zip -Algorithm SHA256
Get-Content .\ExcelLens-v2.0.0-Windows.zip.sha256
Expand-Archive .\ExcelLens-v2.0.0-Windows.zip -DestinationPath .\ExcelLens-App
Set-Location .\ExcelLens-App

# 2. Create clean Python 3.13 venv and install strictly offline from pinned wheelhouse
python -m venv .venv
$Py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wh = (Resolve-Path '.\wheelhouse').Path
& $Py -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wh" `
  -r requirements.txt -r requirements-optional.txt -r requirements-sql.txt -r requirements-v2.txt -r requirements-arrow.txt
& $Py -m pip check
& $Py main.py --version

# 3. Launch Desktop GUI (or CLI via .\Run.cmd --cli)
.\ExcelLens.cmd
```

*(Experimental `fastexcel==0.22.0` in `requirements-experimental.txt` is intentionally excluded from the default installation.)*

---

## Honest Support Boundaries & Known Limitations

- **Verified Runtime Matrix:** Windows x64 with **CPython 3.13** (`3.13-win_amd64`), due to the bundled `pyarrow==26.0.1` `cp313-win_amd64` wheel. Compatibility with Python 3.12, 3.14, or 3.15 is not claimed without matching verified offline wheels.
- **Supported Workbook Formats:** Static **`.xlsx`** and **`.xlsm`** only. Legacy `.xls`, binary `.xlsb`, and encrypted workbooks are rejected fail-closed.
- **Static Inspection Only:** ExcelLens never invokes Excel COM, macros/VBA, Power Query, external connections, or formula recalculation. Stored formula cache values represent passive workbook state rather than recalculated truth.
- **500 MiB Envelope:** At `500 MiB`, only `metadata` (`1.043s`) and `structure` (`138.011s`) are validated. Full `profile`, `architecture`, and `export` at `500 MiB` remain outside the validated envelope.
- **Sampled vs Exact Results:** Any sampled metrics or heuristic classifications/match suggestions are explicitly distinguished from full-population DuckDB/SQLite verification and never imply automatic business approval.
- **Experimental Readers:** `fastexcel` / Calamine remains excluded from default installation and is not an authoritative canonical financial reader.
- **Institutional Deployment:** Corporate deployment, internal transfer channels, and data-classification policies remain subject to each organization's IT and information-security approval.
