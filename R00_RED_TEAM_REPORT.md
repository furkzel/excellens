# ExcelLens V2 — R00 Independent Red Team & Baseline Hardening Report

**Repository:** `https://github.com/furkzel/excellens`  
**Reference Baseline Commit:** `b03e96bfa7887397e426615c24bed726d0168484`  
**Review Date:** 2026-12-08  
**R00 Readiness Verdict:** `R00_HARDENING_COMPLETE_NOT_STABLE_RELEASED`  
*(All local R00 hardening, regression fixes, packaging manifest hardening, and V2 architectural contracts are complete and verified. **Stable readiness is explicitly NOT claimed** because 500 MB scan modes remain unvalidated in the v1 pure-Python engine, Python 3.15 is not installed locally, preserved V1/V2 pilot ZIP hashes remain OS-ACL-blocked, and corporate IT/real-data/owner gates are external.)*

---

## 1. Repository & Release Reconciliation (Task 1)

| Artifact / Asset | Observed State at Commit `b03e96b` | R00 Reconciliation Verdict |
|---|---|---|
| Git working tree & remote | Clean on `main` (`b03e96b`), synced with `origin/main` | Verified (`git status`, `git log`). Note: `docs/VERIFICATION.md:9` erroneously claimed `"Çalışma dizini Git deposu değildir"`, contradicting `docs/FINAL_REVIEW_EVIDENCE.json:12` (`"git_repo": true`). |
| `dist/ExcelLens-V1.0.0-Workplace-Pilot.zip` | 347,500 B; OS ACL read-denied (`PermissionError(13)`) | Preserved untouched; ACLs intentionally not modified. |
| `dist/ExcelLens-V2.0.0-Workplace-Pilot.zip` | 874,416 B; OS ACL read-denied (`PermissionError(13)`) | Preserved untouched; ACLs intentionally not modified. |
| `dist/ExcelLens-1.0.0-Stable-Windows.zip` | 960,440 B; SHA-256 `37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb` | Verified matching `.sha256` sidecar and `docs/index.html:345`. Preserved untouched (`tools/build_pilot.py` now enforces non-overwrite). |
| GitHub Actions Run `48050211638` (`Release Package`, tag `v1.0.0`) | **FAILED** at step `Build and verify v1.0.0 Stable archive` | Root cause reproduced & fixed (`R00-DEF-01`). Note: `v1.0.0` GitHub Release existed from local `tools/publish_github.ps1` upload despite CI release workflow failing. |
| `docs/FINAL_REVIEW_EVIDENCE.json:4-5` | Claimed `"overall_status": "V1_0_0_STABLE_READY"`, `"stable_claimed": true` | **Contradiction flagged (`R00-RISK-01`):** 500 MB scan modes (`NOT VALIDATED AT 500 MB`), 100 MB `export` (`NOT_RUN`), Python 3.15 (`NOT VALIDATED`), browser screenshot (`PENDING`), and V1/V2 ZIP checksums (`BLOCKED`) were open. |
| Baseline Regression Suite | `107/107` PASS in `28.226s` (Windows 11 Pro x64, Python 3.13.17) | Verified before edits; expanded to `117/117` PASS post-R00. |

---

## 2. Forensic Root Cause of GitHub Actions Run `48050211638` (Tasks 2 & 3)

1. **Observed Failure in CI Log (`gh run view 48050211638 --log-failed`):**
   - Step 4 (`Install offline wheels & verify suite`) installed all 4 wheels using `pip --no-index --only-binary=:all: --require-hashes --find-links wheelhouse` and passed `107/107` unit tests in `9.759s`. This proves the `.whl` binaries and their SHA-256 digests were intact.
   - Step 5 (`Build and verify v1.0.0 Stable archive`) crashed in `tools/build_pilot.py:54` (`verify_wheels`): `ValueError: Wheel SHA-256 mismatch`, followed by `FileNotFoundError: dist\ExcelLens-1.0.0-Stable-Windows.zip`.
2. **Reproduced Root Cause (`R00-DEF-01`):**
   - The repository lacked a `.gitattributes` file. The local developer machine had `core.autocrlf=input` (leaving LF in `wheelhouse/SHA256SUMS.txt`), whereas the GitHub `windows-latest` (`windows-2025-vs2026`) runner defaults to `core.autocrlf=true`, converting `wheelhouse/SHA256SUMS.txt` bytes to CRLF (`\r\n`) on checkout.
   - `tools/build_pilot.py:53` compared raw bytes `contents["wheelhouse/SHA256SUMS.txt"] != manifest(expected)` (where `manifest()` always emits LF `\n`), causing a false-positive `Wheel SHA-256 mismatch` whenever checked out with CRLF.
   - In addition, `tools/build_pilot.py:35-38,53` hard-coded `len(expected) != 4` and the 4 pure-Python wheel names (`R00-DEF-06`).
   - Secondary workflow defect: `.github/workflows/release.yml:28-33` and `ci.yml:17-31` ran multi-line `pwsh` commands without `$PSNativeCommandUseErrorActionPreference = $true`, so `--verify` ran after `build_pilot` failed.
3. **Implemented Fix (Zero Cryptographic Weakening):**
   - Added [`.gitattributes`](.gitattributes) pinning LF for `wheelhouse/SHA256SUMS.txt`, `wheelhouse/manifest.json`, `requirements*.txt`, source, docs, and workflows, while keeping CRLF for `.cmd`/`.bat` and `binary` for `.whl`/`.zip`/`.xlsx`.
   - Added extensible [`wheelhouse/manifest.json`](wheelhouse/manifest.json) (schema v1) and [`tools/wheel_manifest.py`](tools/wheel_manifest.py) supporting arbitrary numbers of pure-Python and platform-specific binary wheels (PEP 427 tags), strict JSON validation, strict `SHA256SUMS.txt` parsing (CRLF/LF-tolerant line splitting with byte-exact SHA-256 + `size_bytes` verification), and `--hash=sha256:` cross-verification against `requirements*.txt`.
   - Updated [`tools/build_pilot.py`](tools/build_pilot.py) to delegate to `tools/wheel_manifest.py`, remove `len(expected) != 4`, derive archive wheels dynamically from `manifest.json`, canonicalize text manifests to LF inside generated ZIPs after verification, and protect all preserved releases (`V1`, `V2`, `ExcelLens-1.0.0-Stable-Windows.zip`).
   - Hardened [`.github/workflows/ci.yml`](.github/workflows/ci.yml) and [`.github/workflows/release.yml`](.github/workflows/release.yml) with `$ErrorActionPreference = 'Stop'` and `$PSNativeCommandUseErrorActionPreference = $true`.

---

## 3. Reproduced Defects vs. Static Risks vs. Architectural Recommendations

### 3.1 Reproduced Defects (All Fixed & Regression-Tested in R00)

- **`R00-DEF-01` [High] CI Wheel SHA-256 Mismatch on Windows Checkout** (`tools/build_pilot.py:50-55`, `.github/workflows/release.yml:28-33`): Fixed via `.gitattributes`, `tools/wheel_manifest.py`, `wheelhouse/manifest.json`, and workflow error hardening. Tested in [`tests/test_wheel_manifest.py`](tests/test_wheel_manifest.py).
- **`R00-DEF-02` [High] GUI Remediation Implicitly Grants Permissions** (`src/gui.py:176,1167-1215`, `src/guidance.py:163-164,330-332`): Fixed `GuiState.analytical_sql=False`, removed implicit permission grants in `prepare_clean_export`, removed silent mode escalation in `enable_visible_shared_strings`, and gated permission toggles by active mode. Tested in [`tests/test_r00_adversarial.py`](tests/test_r00_adversarial.py) and [`tests/test_gui_and_guidance.py`](tests/test_gui_and_guidance.py).
- **`R00-DEF-03` [High] Hidden-Column Coverage Accounting Mismatch & Side-Channel** (`src/extractor.py:344,742-756`, `src/analyzer.py:468-482,502`): `WorkbookReader.rows()` counted hidden-column cells in `Workbook.scanned_cells` (`65`) while omitting them from `Structure.scanned_cells` (`52`) and the 6 coverage buckets (`52`), leaking hidden cell count (`13`). Fixed via separate `budget_cells` (DoS limit) and `scanned_cells` (visible cells only), plus `hidden_cells_excluded` / `hidden_cell_count='restricted_not_disclosed'`.
- **`R00-DEF-04` [High] Uncached Formula Cells Bypass Quantitative & Analytical Guards** (`src/exporter.py:270-275,461-466`): Uncached formulas (`kind='blank'`, `formula is not None`, `cached=False`) bypassed `Ledger.observe()`'s formula guard (still emitting `exact_decimal_total`) and `infer_analytical_columns()`'s `has_formula` check (promoting the column to `exact_integer` and exposing uncached formulas as SQL `NULL`). Fixed by checking `formula is not None` before skipping `kind == 'blank'`.
- **`R00-DEF-05` [Medium] Whitespace-Only Formula Accepted as Resolved** (`src/formulas.py:84-85`): `shape("   ", (1, 1))` returned empty `reasons`. Fixed to flag `unsupported_syntax`.
- **`R00-DEF-06` [Medium] Hard-Coded Wheel Count (`len != 4`)** (`tools/build_pilot.py:34-38,50-55`): Replaced with manifest-driven wheel discovery.
- **`R00-DEF-07` [Medium] Unused `--allow-internal-names` & GUI `KeyboardInterrupt` Gap** (`main.py:337-345,358-379`): `_validated_run_params()` now rejects `--allow-internal-names` without `--report-policy internal`; `run_audit_for_gui()` now catches `KeyboardInterrupt` and returns `(130, None, None, AuditError("interrupted", 130))`.

### 3.2 Static Risks & Governance Observations

- **`R00-RISK-01` [High] Premature `V1_0_0_STABLE_READY` Claim & Destructive Publish Script** (`docs/FINAL_REVIEW_EVIDENCE.json:4-5`, `tools/publish_github.ps1:59,67-68,78`): `publish_github.ps1` hardened to remove `git tag -f`, `git push -f`, and `gh release upload --clobber`, requiring `-ConfirmPublish`. Preserved `dist/` archives were not modified.
- **`R00-RISK-02` [Low] Welford Precision Documentation Mismatch** (`src/reporter.py:180,203` vs `src/profiling.py:15`): Updated methodology text from `50` to `64` Decimal digits to match `WELFORD_CONTEXT = Context(prec=64)`.
- **`R00-RISK-03` [Low] Sheet Alias Disclosure & Cache Presence Semantics** (`src/analyzer.py:276-277` vs `src/intelligence.py:533`; `src/extractor.py:775-777`): `intelligence.py` calls `describe(sheet.alias, sheet.name)` for resolved regions on sheets with hidden rows/cols while `analyzer.py:276` suppresses it (no hidden data leaked since sheet name is visible, but inconsistent); `extractor.py:775` marks `cached=True` if `<v>` text exists even when `value()` decodes to `unsupported`/`unavailable`. Both behaviors are preserved in v1.0.0 for backward test parity and explicitly separated in V2 [`src/contracts.py`](src/contracts.py).

### 3.3 Architectural Recommendations

- **`R00-ARCH-01` [Info] Hybrid Calamine + Hardened DuckDB/Polars Pipeline for 100–500 MB Scale**: Codified in [`V2_ARCHITECTURE.md`](V2_ARCHITECTURE.md) and [`V2_ROADMAP.md`](V2_ROADMAP.md).

---

## 4. GUI Remediation Security Review (Task 6)

| Action ID / State (`src/gui.py`, `src/guidance.py`) | Pre-R00 Behavior | Post-R00 Verified Behavior |
|---|---|---|
| `GuiState.analytical_sql` default | `True` (implicit opt-in) | `False` (strict opt-in) |
| `prepare_clean_export` | Implicitly set `allow_data_export=True`, `analytical_sql=True`, and `allow_formula_data=True` if formulas existed | Switches `mode="export"` and pre-selects clean region aliases ONLY; all export/formula/analytical consent flags remain `False` |
| `enable_visible_shared_strings` | Silently escalated `mode` from `metadata`/`structure` to `architecture` | No-op in `metadata`/`structure`; only toggles `allow_visible_shared_strings` when `mode` is `profile`/`architecture`/`export` |
| `enable_data_export` | Enabled `allow_data_export` in any mode | Only applies in `export` mode; never touches `allow_formula_data` or `analytical_sql` |
| `enable_formula_data` | Enabled `allow_formula_data` in any mode | Only applies in `export` mode; never touches `allow_data_export` or `analytical_sql` |
| `enable_internal_names` | Enabled `internal_names` in any mode | Only applies in `architecture`/`export` modes |

---

## 5. Security & Integrity Guarantees Matrix

| Guarantee | R00 Status | Verification Evidence |
|---|---|---|
| Offline-only / zero network / zero subprocess | **Verified** | `test_architecture.py`, `test_cli.py`, `test_fr06_security_privacy.py` |
| Source workbook immutability (pre/post SHA-256) | **Verified** | `main.py:273-286`, `test_cli.py`, `test_export.py`, `test_r00_adversarial.py` |
| Zero VBA, formula, Power Query, external-link execution | **Verified** | `src/vba_reader.py`, `src/formulas.py`, `test_fr08_vba_sql.py`, `test_r00_adversarial.py` |
| Hidden/protected isolation & zero canary leaks | **Verified** | `test_v21_hardening.py`, `test_r00_adversarial.py` (including hidden-column coverage fix) |
| Exact financial decimals & lossless multiplicity | **Verified** | `test_fr01_math_oracles.py`, `test_fr03_analytical_sql.py`, `test_fr04_transformations.py`, `test_r00_adversarial.py` |
| 500 MB full scan & Python 3.15 runtime | **Not Validated** | Documented in `R00_BENCHMARK.json` and `R00_HANDOVER.md`; Stable NOT claimed |
