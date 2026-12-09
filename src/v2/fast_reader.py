"""Experimental, strictly policy-gated fastexcel/Calamine evaluation adapter."""
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter
import tracemalloc

from src.capabilities import CapabilityState
from src.contracts import IngestionRequest
from src.extractor import WorkbookReader
from src.models import AnalysisResult, Limits, Policy
from src.security import Package, local_path
from src.v2 import fast_reader_available
from src.v2.ingest import SecureExpatIngestionEngine


class ExperimentalCalamineAdapter:
    """Strictly policy-gated experimental reader over fastexcel (disabled for restricted/financial canonical use)."""

    def check_policy_compliance(self, source_path: Path, limits: Limits) -> tuple[bool, str, dict[str, object]]:
        """Run Layer 1 defusedxml preflight BEFORE touching fastexcel; refuse any hidden/protected workbook."""
        local_path(source_path)
        with ExitStack() as stack:
            stream = stack.enter_context(source_path.open("rb"))
            pkg = stack.enter_context(Package(stream, limits))
            res = AnalysisResult("structure", limits)
            reader = WorkbookReader(pkg, Policy("structure"), res, stack)
            reader.load()
            has_hidden_sheet = any(s.visibility != "visible" for s in reader.sheets)
            has_protected_sheet = any(s.protected for s in reader.sheets)
            has_hidden_areas = any(s.hidden_rows or s.hidden_columns for s in reader.sheets)
            meta = {
                "workbook_protected": reader.workbook_protected,
                "has_hidden_sheet": has_hidden_sheet,
                "has_protected_sheet": has_protected_sheet,
                "has_hidden_areas": has_hidden_areas,
                "sheet_count": len(reader.sheets),
                "expanded_bytes": pkg.expanded,
            }
            if reader.workbook_protected or has_hidden_sheet or has_protected_sheet or has_hidden_areas:
                return False, CapabilityState.RESTRICTED.value, meta
            return True, CapabilityState.VERIFIED.value, meta

    def read_experimental(self, source_path: Path, limits: Limits) -> dict[str, object]:
        """Read clean, unrestricted workbooks with fastexcel; fails closed on restricted scopes."""
        if not fast_reader_available():
            return {"status": CapabilityState.UNSUPPORTED.value, "reason": "fastexcel_not_installed"}
        compliant, state, meta = self.check_policy_compliance(source_path, limits)
        if not compliant:
            return {
                "status": CapabilityState.RESTRICTED.value,
                "reason": "fastexcel_refused_restricted_workbook",
                "preflight": meta,
            }
        import fastexcel

        t0 = perf_counter()
        tracemalloc.start()
        try:
            reader = fastexcel.read_excel(source_path)
            sheets = {}
            total_rows = 0
            total_cols = 0
            for idx, name in enumerate(reader.sheet_names):
                sh = reader.load_sheet(idx, header_row=None, dtypes="string")
                df = sh.to_polars()
                sheets[f"S{idx + 1:03}"] = {
                    "rows": df.height,
                    "cols": df.width,
                    "df": df,
                }
                total_rows += df.height
                total_cols += df.width
            elapsed = perf_counter() - t0
            _, peak_py = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        return {
            "status": CapabilityState.INFERRED.value,
            "elapsed_seconds": round(elapsed, 6),
            "tracemalloc_peak_bytes": peak_py,
            "total_rows": total_rows,
            "sheets": sheets,
            "preflight": meta,
        }

    def compare_with_secure_reader(self, source_path: Path, limits: Limits | None = None) -> dict[str, object]:
        """Compare experimental fastexcel vs SecureExpatIngestionEngine on speed and financial fidelity."""
        limits = limits or Limits.for_profile("large")
        exp_res = self.read_experimental(source_path, limits)

        engine = SecureExpatIngestionEngine()
        t0 = perf_counter()
        env = engine.inspect_envelope(IngestionRequest(source_path, limits, authorization=__import__("src.contracts", fromlist=["AuthorizationScope"]).AuthorizationScope(read_only_source=True)))
        from src.contracts import AuthorizationScope
        req = IngestionRequest(source_path, limits, AuthorizationScope(read_only_source=True))
        secure_rows = 0
        secure_cells = 0
        fidelity_findings: list[str] = []
        decimal_texts: list[tuple[str, int, int, str]] = []
        error_cells: list[tuple[str, int, int, str]] = []
        uncached_formulas: list[tuple[str, int, int]] = []
        for chunk in engine.stream_chunks(req, env):
            secure_rows += len(chunk.row_numbers)
            secure_cells += chunk.scanned_cell_count
            for row in chunk.rows:
                for cell in row:
                    if cell.kind == "number" and cell.raw_xml_value and len(cell.raw_xml_value.replace(".", "").replace("-", "").lstrip("0")) > 15:
                        decimal_texts.append((chunk.sheet_alias, cell.row, cell.col, cell.raw_xml_value))
                    if cell.kind == "error":
                        error_cells.append((chunk.sheet_alias, cell.row, cell.col, str(cell.value)))
                    if cell.formula_text is not None and not cell.cached_value_present:
                        uncached_formulas.append((chunk.sheet_alias, cell.row, cell.col))
        secure_elapsed = perf_counter() - t0

        if exp_res["status"] == CapabilityState.INFERRED.value:
            # Check fidelity gaps in fastexcel output
            exp_sheets = exp_res["sheets"]
            for s_alias, r_num, c_num, raw_dec in decimal_texts[:10]:
                df = exp_sheets[s_alias]["df"]
                if r_num - 1 < df.height and c_num - 1 < df.width:
                    got = df[r_num - 1, c_num - 1]
                    if str(got) != raw_dec:
                        fidelity_findings.append(f"decimal_precision_loss:{s_alias}/R{r_num}C{c_num}:expected={raw_dec}:got={got}")
            for s_alias, r_num, c_num, err_tok in error_cells[:10]:
                df = exp_sheets[s_alias]["df"]
                if r_num - 1 < df.height and c_num - 1 < df.width:
                    got = df[r_num - 1, c_num - 1]
                    if got is None or str(got) != err_tok:
                        fidelity_findings.append(f"error_token_lost:{s_alias}/R{r_num}C{c_num}:expected={err_tok}:got={got}")
            if uncached_formulas:
                fidelity_findings.append(f"uncached_formulas_without_metadata:{len(uncached_formulas)}")

        return {
            "experimental_status": exp_res["status"],
            "experimental_elapsed_seconds": exp_res.get("elapsed_seconds"),
            "secure_expat_elapsed_seconds": round(secure_elapsed, 6),
            "secure_expat_rows": secure_rows,
            "secure_expat_cells": secure_cells,
            "fidelity_findings": fidelity_findings,
            "recommended_for_financial_canonical": False,
        }
