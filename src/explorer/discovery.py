"""Progressive Stage 2 & Stage 4 workbook discovery, formula intelligence, and deep inspection."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
import threading
from typing import Any

from src.extractor import MAX_COL, MAX_ROW, WorkbookReader, coord, hidden, integer, q, rectangle
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, Package

from .health import build_architecture_summary, compute_health_score
from .intelligence import (
    analyze_formula_cell,
    build_cell_lineage,
    build_object_dependency_edges,
    build_region_dependency_edges,
    check_source_unchanged,
    compute_bottlenecks,
    compute_graph_metrics,
    extract_ooxml_external_metadata,
)
from .models import (
    ColumnProfile,
    DependencyEdge,
    ExternalLinkItem,
    FindingItem,
    FormulaAnalyticsSummary,
    FormulaFamilySummary,
    FormulaRecord,
    FormulaReviewCandidate,
    GraphMetrics,
    LineageGraph,
    NamedRangeInfo,
    PackageFootprintItem,
    PivotDetail,
    RegionInfo,
    RegionDependencyEdge,
    SheetSummary,
    WorkbookIntelligence,
    WorkbookObjectItem,
    WorkbookOverview,
)
from .reader import cell_coord, col_letter, format_cell_display

SHEET_CELL_BUDGET = 200_000
WORKBOOK_CELL_BUDGET = 1_500_000
DEEP_SHEET_CELL_BUDGET = 1_000_000
MAX_SAMPLE_ROWS_PER_COL = 2_000
MAX_DEP_SAMPLES = 6
MAX_FORMULA_INDEX = 200_000
MAX_RANGE_INDEX = 200_000

_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def _heuristic_sheet_role(
    sheet: SheetSummary,
    in_deg: int = 0,
    out_deg: int = 0,
) -> tuple[str, list[str]]:
    """Assign an explainable heuristic sheet role based on observed metrics and graph flow."""
    if not sheet.accessible:
        return "restricted", [sheet.restriction_reason or "Hidden or protected"]
    if sheet.populated_cells == 0:
        return "empty", ["No populated cells observed"]

    name_cf = sheet.name.casefold()
    evidence: list[str] = []
    if sheet.object_counts.get("pivot_table", 0) > 0:
        evidence.append(f"{sheet.object_counts['pivot_table']} pivot table(s)")
        return "pivot_report", evidence

    formula_ratio = sheet.formula_cells / max(1, sheet.populated_cells)
    if (
        (any(k in name_cf for k in ("param", "input", "ayar", "config", "varsayim", "rate", "assump"))
         and formula_ratio < 0.35)
        or (out_deg > 0 and in_deg == 0 and formula_ratio < 0.25 and sheet.populated_cells <= 10_000)
    ):
        if out_deg > 0 and in_deg == 0:
            evidence.append(f"Supplies {out_deg} downstream sheet(s) ({formula_ratio:.0%} formulas)")
        else:
            evidence.append("Compact parameter/input structure")
        return "parameter_table", evidence

    if any(k in name_cf for k in ("readme", "doc", "note", "notes", "aciklama", "bilgi", "info")) and formula_ratio < 0.15:
        evidence.append("Documentation/text structure")
        return "documentation", evidence

    if (
        any(k in name_cf for k in ("summary", "dash", "kpi", "ozet", "report", "rapor", "exec"))
        or (sheet.object_counts.get("chart", 0) > 0 and formula_ratio >= 0.05)
        or (in_deg >= 1 and out_deg == 0 and formula_ratio >= 0.2)
    ):
        evidence.append(
            f"Reporting/output signals ({sheet.formula_cells:,} formulas, {in_deg} upstream sheet(s))"
        )
        return "summary_dashboard", evidence

    if formula_ratio >= 0.35 or (in_deg >= 1 and out_deg >= 1 and formula_ratio >= 0.15):
        evidence.append(f"High formula density ({formula_ratio:.0%}, {sheet.formula_cells:,} formulas)")
        return "calculation", evidence

    if sheet.regions or (sheet.observed_rows >= 10 and sheet.observed_cols >= 3 and formula_ratio < 0.2):
        evidence.append(
            f"Tabular layout ({sheet.observed_rows:,} rows x {sheet.observed_cols} cols, {formula_ratio:.0%} formulas)"
        )
        return "raw_data", evidence

    if sheet.observed_rows <= 30 and sheet.observed_cols <= 4 and formula_ratio < 0.1:
        evidence.append("Compact text/key-value block")
        return "documentation", evidence

    evidence.append(f"Mixed content ({sheet.populated_cells:,} cells, {sheet.formula_cells:,} formulas)")
    return "general", evidence


def _detect_contiguous_blocks(
    sheet: SheetSummary,
    row_spans: list[tuple[int, int, int, int]],
    header_texts: dict[tuple[int, int], str],
) -> list[RegionInfo]:
    """Identify contiguous row blocks beyond explicit Excel Tables."""
    existing = [r for r in sheet.regions if r.source == "excel_table"]
    if not row_spans:
        return existing

    blocks: list[list[tuple[int, int, int, int]]] = []
    current: list[tuple[int, int, int, int]] = []
    for span in sorted(row_spans, key=lambda x: x[0]):
        r, c_min, c_max, _ = span
        if not current or (r - current[-1][0] <= 2 and c_min <= current[-1][2] + 2 and c_max >= current[-1][1] - 2):
            current.append(span)
        else:
            blocks.append(current)
            current = [span]
    if current:
        blocks.append(current)

    detected: list[RegionInfo] = []
    for b_idx, blk in enumerate(blocks, start=1):
        if len(blk) < 2:
            continue
        first_r = blk[0][0]
        last_r = blk[-1][0]
        first_c = min(x[1] for x in blk)
        last_c = max(x[2] for x in blk)
        if last_c - first_c + 1 < 2:
            continue
        if any(
            ex.first_row <= first_r and ex.last_row >= last_r
            and ex.first_col <= first_c and ex.last_col >= last_c
            for ex in existing
        ):
            continue
        hdrs = tuple(
            header_texts.get((first_r, c), col_letter(c))
            for c in range(first_c, min(last_c + 1, first_c + 64))
        )
        detected.append(
            RegionInfo(
                region_id=f"{sheet.alias}_B{b_idx}",
                sheet_name=sheet.name,
                name=f"Block {b_idx} ({cell_coord(first_r, first_c)}:{cell_coord(last_r, last_c)})",
                cell_range=f"{cell_coord(first_r, first_c)}:{cell_coord(last_r, last_c)}",
                first_row=first_r,
                first_col=first_c,
                last_row=last_r,
                last_col=last_c,
                header_row=first_r,
                headers=hdrs,
                row_count=max(0, last_r - first_r),
                col_count=last_c - first_c + 1,
                source="detected_block",
            )
        )
        if len(detected) >= 12:
            break

    return existing + detected


def _build_indexes(
    reader: WorkbookReader,
    overview: WorkbookOverview,
) -> tuple[
    dict[str, SheetSummary],
    dict[tuple[str | None, str], NamedRangeInfo],
    dict[str, list[tuple[Any, Any]]],
]:
    sheet_lookup = {s.name.casefold(): s for s in overview.sheets}
    named_lookup: dict[tuple[str | None, str], NamedRangeInfo] = {}
    for nr in overview.named_ranges:
        scope_key = None if nr.scope == "Workbook" else nr.scope.casefold()
        named_lookup[(scope_key, nr.name.casefold())] = nr

    table_index: dict[str, list[tuple[Any, Any]]] = {}
    for r_sh in reader.sheets:
        if reader.accessible(r_sh):
            for tbl in reader.tables(r_sh):
                if tbl.name:
                    table_index.setdefault(tbl.name.casefold(), []).append((r_sh, tbl))
                table_index.setdefault("", []).append((r_sh, tbl))
    return sheet_lookup, named_lookup, table_index


def _scan_accessible_sheet(
    reader: WorkbookReader,
    sh_summary: SheetSummary,
    *,
    sheet_cell_budget: int,
    remaining_workbook_budget: int,
    sheet_lookup: dict[str, SheetSummary],
    named_lookup: dict[tuple[str | None, str], NamedRangeInfo],
    table_index: dict[str, list[tuple[Any, Any]]],
    ext_index_map: dict[int, tuple[str, str]],
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    """Scan one accessible worksheet within bounded budgets and collect intelligence data."""
    target_sh = reader.sheets[sh_summary.index]
    hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}

    obs_rows = 0
    obs_cols = 0
    pop_cells = 0
    formula_cells = 0
    missing_cache = 0
    error_cells = 0
    budget_hit = False
    last_row = 0

    col_types: dict[int, Counter[str]] = defaultdict(Counter)
    col_non_empty: Counter[int] = Counter()
    col_formulas: Counter[int] = Counter()
    col_errors: Counter[int] = Counter()
    col_distinct: dict[int, set[str]] = defaultdict(set)
    header_texts: dict[tuple[int, int], str] = {}
    first_pop_row: int | None = None
    first_error_coord: str | None = None
    first_missing_cache_coord: str | None = None
    row_spans: list[tuple[int, int, int, int]] = []
    row_signatures: Counter[tuple[str, ...]] = Counter()
    tags_by_ns: dict[str, tuple[str, str, str, str]] = {}

    shared_anchors: dict[str, tuple[tuple[int, int], tuple[int, int, int, int] | None, str]] = {}
    formula_records: list[FormulaRecord] = []
    col_formula_sigs: dict[int, list[tuple[int, str]]] = defaultdict(list)

    dep_counts: dict[tuple[str, str, str, str], int] = defaultdict(int)
    dep_samples: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    ext_ref_counts: dict[tuple[str, str], int] = defaultdict(int)
    ext_ref_samples: dict[tuple[str, str], list[str]] = defaultdict(list)

    fn_counts: Counter[str] = Counter()
    pattern_counts: Counter[str] = Counter()
    pattern_samples: dict[str, str] = {}
    max_depth = 0
    sum_depth = 0
    internal_refs = 0
    cross_refs = 0
    ext_refs = 0
    dyn_unres_refs = 0

    for path_nodes, elem in reader.spreadsheet(
        target_sh.part,
        "worksheet",
        retain=("sheetData/row",),
        conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
    ):
        if cancel_event and cancel_event.is_set():
            budget_hit = True
            break
        row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row + 1
        if row_num is None or not last_row < row_num <= MAX_ROW:
            raise AuditError("row_order", 2)
        last_row = row_num
        if hidden(elem.attrib):
            continue

        ns = path_nodes[-1][1:].split("}", 1)[0]
        tags = tags_by_ns.get(ns)
        if tags is None:
            tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
            tags_by_ns[ns] = tags
        c_tag, f_tag, v_tag, is_tag = tags

        row_min_c = MAX_COL + 1
        row_max_c = 0
        row_pop = 0
        row_sig_vals: list[str] = []
        prev_col = 0

        for child in elem:
            if child.tag != c_tag:
                continue
            if pop_cells >= sheet_cell_budget or pop_cells >= remaining_workbook_budget:
                budget_hit = True
                break
            loc = coord(child.get("r")) if "r" in child.attrib else (row_num, prev_col + 1)
            if not loc or loc[0] != row_num or not prev_col < loc[1] <= MAX_COL:
                raise AuditError("cell_order", 2)
            prev_col = loc[1]
            if prev_col in hidden_cols:
                continue

            c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
            has_formula = c_obj.formula is not None
            if c_obj.kind == "blank" and not has_formula:
                continue

            pop_cells += 1
            row_pop += 1
            if prev_col < row_min_c:
                row_min_c = prev_col
            if prev_col > row_max_c:
                row_max_c = prev_col
            if prev_col > obs_cols:
                obs_cols = prev_col
            if row_num > obs_rows:
                obs_rows = row_num

            if first_pop_row is None:
                first_pop_row = row_num
            if row_num <= first_pop_row + 2 and prev_col <= 64:
                disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                if disp:
                    header_texts[(row_num, prev_col)] = disp[:80]

            if has_formula:
                formula_cells += 1
                col_formulas[prev_col] += 1
                coord_str = cell_coord(row_num, prev_col)
                if not c_obj.cached:
                    missing_cache += 1
                    if first_missing_cache_coord is None:
                        first_missing_cache_coord = coord_str

                f_text = str(c_obj.formula or "")
                origin = (row_num, prev_col)
                shift = (0, 0)
                if c_obj.formula_kind == "shared" and c_obj.shared_index:
                    si = c_obj.shared_index
                    if f_text.strip():
                        bounds = rectangle(c_obj.formula_range)
                        if len(shared_anchors) < 4096:
                            shared_anchors[si] = ((row_num, prev_col), bounds, f_text)
                    elif si in shared_anchors:
                        anc_origin, anc_bounds, anc_text = shared_anchors[si]
                        if anc_bounds is None or (
                            anc_bounds[0] <= row_num <= anc_bounds[2]
                            and anc_bounds[1] <= prev_col <= anc_bounds[3]
                        ):
                            origin = anc_origin
                            shift = (row_num - anc_origin[0], prev_col - anc_origin[1])
                            f_text = anc_text

                if f_text.strip():
                    disp_val = (
                        format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        if c_obj.cached and c_obj.value is not None
                        else ""
                    )
                    rec = analyze_formula_cell(
                        formula=f_text,
                        sheet=sh_summary,
                        row=row_num,
                        col=prev_col,
                        formula_kind=c_obj.formula_kind or "normal",
                        origin=origin,
                        shift=shift,
                        cached_display=disp_val,
                        has_cached_value=bool(c_obj.cached),
                        cell_kind="error" if c_obj.kind == "error" else "formula",
                        sheet_lookup=sheet_lookup,
                        named_lookup=named_lookup,
                        table_index=table_index,
                        reader_sheet_obj=target_sh,
                        ext_index_map=ext_index_map,
                    )
                    formula_records.append(rec)
                    fn_counts.update(rec.functions)
                    max_depth = max(max_depth, rec.depth)
                    sum_depth += rec.depth
                    if rec.signature_hex:
                        pattern_counts[rec.signature_hex] += 1
                        pattern_samples.setdefault(rec.signature_hex, rec.formula)
                    if len(col_formula_sigs[prev_col]) < 1500:
                        col_formula_sigs[prev_col].append((row_num, rec.signature_hex))

                    for ref in rec.refs:
                        if ref.ref_kind in ("internal_cell", "internal_range"):
                            internal_refs += 1
                        elif ref.ref_kind in ("cross_sheet_cell", "cross_sheet_range"):
                            cross_refs += 1
                            key = (ref.source_sheet, sh_summary.name, "cross_sheet", ref.resolution_status)
                            dep_counts[key] += 1
                            if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                dep_samples[key].append(f"{sh_summary.name}!{coord_str} ← {ref.source_sheet}!{ref.target_ref}")
                        elif ref.ref_kind == "named_range":
                            if ref.source_sheet != sh_summary.name:
                                cross_refs += 1
                                key = (ref.source_sheet, sh_summary.name, "named_range", ref.resolution_status)
                                dep_counts[key] += 1
                                if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                    dep_samples[key].append(f"{sh_summary.name}!{coord_str} ← {ref.raw_token}")
                            else:
                                internal_refs += 1
                        elif ref.ref_kind == "structured_table":
                            if ref.source_sheet != sh_summary.name:
                                cross_refs += 1
                                key = (ref.source_sheet, sh_summary.name, "structured_table", ref.resolution_status)
                                dep_counts[key] += 1
                                if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                    dep_samples[key].append(f"{sh_summary.name}!{coord_str} ← {ref.raw_token}")
                            else:
                                internal_refs += 1
                        elif ref.ref_kind == "external_ref":
                            ext_refs += 1
                            wb_id = ref.external_workbook or ref.source_sheet
                            key = (wb_id, sh_summary.name, "external_ref", ref.resolution_status)
                            dep_counts[key] += 1
                            if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                dep_samples[key].append(f"{sh_summary.name}!{coord_str} ← {ref.target_ref}")
                            ext_key = (wb_id, ref.resolution_status)
                            ext_ref_counts[ext_key] += 1
                            if len(ext_ref_samples[ext_key]) < MAX_DEP_SAMPLES:
                                ext_ref_samples[ext_key].append(coord_str)
                        elif ref.ref_kind == "restricted_ref":
                            dyn_unres_refs += 1
                            key = (ref.source_sheet, sh_summary.name, "restricted_ref", "restricted")
                            dep_counts[key] += 1
                            if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                dep_samples[key].append(f"{sh_summary.name}!{coord_str} ← {ref.source_sheet}")
                        else:
                            dyn_unres_refs += 1
                            src_lbl = f"Dynamic / Unresolved ({ref.target_ref[:32]})"
                            key = (src_lbl, sh_summary.name, "unresolved_or_dynamic", ref.resolution_status)
                            dep_counts[key] += 1
                            if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                dep_samples[key].append(f"{sh_summary.name}!{coord_str}")

            if c_obj.kind == "error":
                error_cells += 1
                col_errors[prev_col] += 1
                if first_error_coord is None:
                    first_error_coord = cell_coord(row_num, prev_col)

            if prev_col <= 64:
                col_non_empty[prev_col] += 1
                norm_type = (
                    "error" if c_obj.kind == "error"
                    else "boolean" if c_obj.kind == "boolean"
                    else "date" if c_obj.kind in ("date", "date_serial", "date_fictitious")
                    else "number" if c_obj.kind in ("number", "percent", "currency")
                    else "text" if c_obj.kind == "text"
                    else "other"
                )
                col_types[prev_col][norm_type] += 1
                if len(col_distinct[prev_col]) < 500:
                    val_str = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                    if val_str:
                        col_distinct[prev_col].add(val_str[:80])
                if len(row_sig_vals) < 8:
                    row_sig_vals.append(format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)[:40])

        if row_pop > 0:
            if len(row_spans) < 5000:
                row_spans.append((row_num, row_min_c, row_max_c, row_pop))
            if len(row_signatures) < MAX_SAMPLE_ROWS_PER_COL and len(row_sig_vals) >= 2:
                row_signatures[tuple(row_sig_vals)] += 1

        if budget_hit:
            break

    cov = "leading_region" if budget_hit else "exact"
    sh_summary.observed_rows = obs_rows
    sh_summary.observed_cols = obs_cols
    sh_summary.populated_cells = pop_cells
    sh_summary.formula_cells = formula_cells
    sh_summary.missing_cache_cells = missing_cache
    sh_summary.error_cells = error_cells
    sh_summary.coverage = cov
    sh_summary.inspected_cell_budget = sheet_cell_budget
    sh_summary.regions = _detect_contiguous_blocks(sh_summary, row_spans, header_texts)

    hdr_row = sh_summary.regions[0].header_row if sh_summary.regions else first_pop_row
    col_profiles: list[ColumnProfile] = []
    for c_idx in sorted(col_non_empty):
        counts_t = col_types[c_idx]
        dominant, dom_cnt = counts_t.most_common(1)[0]
        non_emp = col_non_empty[c_idx]
        dtype = "mixed" if (len(counts_t) > 1 and dom_cnt < non_emp * 0.85) else dominant
        est_rows = max(1, obs_rows - (hdr_row or 1) + 1)
        emp_cnt = max(0, est_rows - non_emp)
        hdr_label = header_texts.get((hdr_row or 1, c_idx), f"Column {col_letter(c_idx)}")
        col_profiles.append(
            ColumnProfile(
                col_index=c_idx,
                col_letter=col_letter(c_idx),
                header=hdr_label,
                detected_type=dtype,
                non_empty=non_emp,
                empty=emp_cnt,
                formula_count=col_formulas[c_idx],
                error_count=col_errors[c_idx],
                sample_distinct=len(col_distinct[c_idx]),
                coverage=cov,
            )
        )
    sh_summary.columns = col_profiles

    # Detect inconsistent neighboring formulas inside columns (review candidates, heuristic)
    inconsistent: list[tuple[str, str, str]] = []
    for c_idx, entries in col_formula_sigs.items():
        if len(entries) < 3:
            continue
        for i in range(1, len(entries) - 1):
            r_prev, s_prev = entries[i - 1]
            r_cur, s_cur = entries[i]
            r_next, s_next = entries[i + 1]
            if (
                r_cur == r_prev + 1
                and r_next == r_cur + 1
                and s_prev == s_next
                and s_cur != s_prev
            ):
                inconsistent.append(
                    (
                        sh_summary.name,
                        cell_coord(r_cur, c_idx),
                        f"Formula pattern in {cell_coord(r_cur, c_idx)} differs from neighbors above/below",
                    )
                )
                if len(inconsistent) >= 10:
                    break
        if len(inconsistent) >= 10:
            break
    sh_summary.inconsistent_formula_count = len(inconsistent)

    # Sheet-level findings
    sheet_findings: list[FindingItem] = []
    if sh_summary.hidden_rows or sh_summary.hidden_columns:
        sheet_findings.append(
            FindingItem(
                severity="info",
                category="Hidden Scope",
                sheet_name=sh_summary.name,
                title="Hidden rows or columns excluded from inspection",
                detail="Hidden rows/columns are skipped in read-only inspection and export.",
                coverage="metadata",
            )
        )
    if error_cells > 0:
        sheet_findings.append(
            FindingItem(
                severity="error",
                category="Formula Errors",
                sheet_name=sh_summary.name,
                title=f"{error_cells} formula/cell error(s) detected",
                detail="Cells contain Excel errors such as #REF!, #DIV/0!, #VALUE!, or #N/A.",
                coverage=cov,
                coord=first_error_coord,
                is_heuristic=False,
            )
        )
    if missing_cache > 0:
        sheet_findings.append(
            FindingItem(
                severity="warning",
                category="Formula Cache",
                sheet_name=sh_summary.name,
                title=f"{missing_cache} formula cell(s) lack cached values",
                detail="Formula text is visible, but cached result is absent (ExcelLens does not recalculate formulas).",
                coverage=cov,
                coord=first_missing_cache_coord,
                is_heuristic=False,
            )
        )
    if inconsistent:
        sheet_findings.append(
            FindingItem(
                severity="warning",
                category="Formula Consistency",
                sheet_name=sh_summary.name,
                title=f"{len(inconsistent)} inconsistent neighboring formula candidate(s)",
                detail=inconsistent[0][2] + " (heuristic review candidate).",
                coverage=cov,
                coord=inconsistent[0][1],
                is_heuristic=True,
            )
        )
    mixed_cols = [cp.header for cp in col_profiles if cp.detected_type == "mixed"]
    if mixed_cols:
        sheet_findings.append(
            FindingItem(
                severity="warning",
                category="Mixed Types",
                sheet_name=sh_summary.name,
                title=f"{len(mixed_cols)} column(s) have mixed data types",
                detail="Columns in leading/inspected rows: " + ", ".join(mixed_cols[:5]),
                coverage=cov,
                is_heuristic=False,
            )
        )
    hdr_names = [cp.header.strip().casefold() for cp in col_profiles if cp.header]
    dup_hdrs = [h for h, cnt in Counter(hdr_names).items() if cnt > 1]
    if dup_hdrs:
        sheet_findings.append(
            FindingItem(
                severity="warning",
                category="Headers",
                sheet_name=sh_summary.name,
                title=f"{len(dup_hdrs)} duplicate header name(s)",
                detail="Repeated column headers: " + ", ".join(dup_hdrs[:4]),
                coverage=cov,
                is_heuristic=False,
            )
        )
    dup_rows = sum(cnt - 1 for cnt in row_signatures.values() if cnt > 1)
    if dup_rows > 0:
        sheet_findings.append(
            FindingItem(
                severity="info",
                category="Duplicates",
                sheet_name=sh_summary.name,
                title=f"{dup_rows} candidate duplicate row signature(s)",
                detail="Observed in leading columns; verify full-row keys before deduping.",
                coverage="leading_region",
                is_heuristic=True,
            )
        )
    if sh_summary.declared_rows > max(1000, obs_rows * 4) and obs_rows > 0:
        sheet_findings.append(
            FindingItem(
                severity="info",
                category="Empty Region",
                sheet_name=sh_summary.name,
                title="Declared dimension is much larger than populated area",
                detail=f"Declared {sh_summary.declared_rows:,} rows vs observed {obs_rows:,} populated rows.",
                coverage=cov,
                is_heuristic=True,
            )
        )

    return {
        "pop_cells": pop_cells,
        "budget_hit": budget_hit,
        "formula_records": formula_records,
        "dep_counts": dep_counts,
        "dep_samples": dep_samples,
        "ext_ref_counts": ext_ref_counts,
        "ext_ref_samples": ext_ref_samples,
        "fn_counts": fn_counts,
        "pattern_counts": pattern_counts,
        "pattern_samples": pattern_samples,
        "max_depth": max_depth,
        "sum_depth": sum_depth,
        "internal_refs": internal_refs,
        "cross_refs": cross_refs,
        "ext_refs": ext_refs,
        "dyn_unres_refs": dyn_unres_refs,
        "inconsistent": inconsistent,
        "findings": sheet_findings,
    }


def _aggregate_intelligence(
    overview: WorkbookOverview,
    wb_findings: list[FindingItem],
    sheet_results: dict[str, dict[str, Any]],
    ext_index_map: dict[int, tuple[str, str]],
    base_ext_links: list[ExternalLinkItem],
    *,
    objects: list[WorkbookObjectItem] | None = None,
    pivots: list[PivotDetail] | None = None,
    footprints: list[PackageFootprintItem] | None = None,
    native_snapshot=None,
) -> WorkbookIntelligence:
    """Assemble WorkbookIntelligence from per-sheet discovery results."""
    dep_counts: dict[tuple[str, str, str, str], int] = defaultdict(int)
    dep_samples: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    formula_records: dict[tuple[str, int, int], FormulaRecord] = {}
    reverse_index: dict[tuple[str, int, int], list[tuple[str, int, int]]] = defaultdict(list)
    range_reverse_index: dict[str, list[tuple[int, int, int, int, str, int, int]]] = defaultdict(list)
    formula_index_truncated = False

    fn_counts: Counter[str] = Counter()
    pattern_counts: Counter[str] = Counter()
    pattern_samples: dict[str, str] = {}
    pattern_sheets: dict[str, set[str]] = defaultdict(set)
    pattern_funcs: dict[str, tuple[str, ...]] = {}
    pattern_coords: dict[str, list[str]] = defaultdict(list)
    max_depth = 0
    sum_depth = 0
    total_formulas_indexed = 0
    internal_refs = 0
    cross_refs = 0
    ext_refs = 0
    dyn_unres_refs = 0
    inconsistent_all: list[tuple[str, str, str]] = []
    review_candidates_all: list[FormulaReviewCandidate] = []
    findings: list[FindingItem] = list(wb_findings)

    ext_formula_usage: dict[tuple[str, str, str], int] = defaultdict(int)
    ext_formula_samples: dict[tuple[str, str, str], list[str]] = defaultdict(list)

    native_edges = None
    if native_snapshot and any(res["formula_records"] for res in sheet_results.values()):
        source = next((s for s in native_snapshot.sheets_by_name.values() if s.accessible and s.native_rows), None)
        if source:
            regions = {s.name: [(r.first_row, r.first_col, r.last_row, r.last_col, r.name)
                                for r in s.regions] for s in overview.sheets if s.accessible}
            formula_records, reverse_index, range_reverse_index, formula_index_truncated, native_edges = (
                source.native_rows.summary("aggregate", source.sheet_alias,
                    groups=[res["formula_records"] for res in sheet_results.values()],
                    regions=regions, caps=(MAX_FORMULA_INDEX, MAX_RANGE_INDEX),
                    region_bytes=sum(256 + 4 * len(region[-1]) for group in regions.values() for region in group))
            )

    range_count = 0
    for sh_name, res in sheet_results.items():
        for k, cnt in res["dep_counts"].items():
            dep_counts[k] += cnt
            for smp in res["dep_samples"][k]:
                if len(dep_samples[k]) < MAX_DEP_SAMPLES and smp not in dep_samples[k]:
                    dep_samples[k].append(smp)

        for (wb_id, status), cnt in res["ext_ref_counts"].items():
            ek = (wb_id, sh_name, status)
            ext_formula_usage[ek] += cnt
            for smp in res["ext_ref_samples"][(wb_id, status)]:
                if len(ext_formula_samples[ek]) < MAX_DEP_SAMPLES:
                    ext_formula_samples[ek].append(smp)

        fn_counts.update(res["fn_counts"])
        for sig, cnt in res["pattern_counts"].items():
            pattern_counts[sig] += cnt
            pattern_sheets[sig].add(sh_name)
        pattern_samples.update(res["pattern_samples"])
        for sig, fns in res.get("pattern_funcs", {}).items():
            pattern_funcs.setdefault(sig, fns)
        for sig, coords in res.get("pattern_coords", {}).items():
            for c_str in coords:
                if len(pattern_coords[sig]) < 6:
                    pattern_coords[sig].append(f"{sh_name}!{c_str}")
        max_depth = max(max_depth, res["max_depth"])
        sum_depth += res["sum_depth"]
        internal_refs += res["internal_refs"]
        cross_refs += res["cross_refs"]
        ext_refs += res["ext_refs"]
        dyn_unres_refs += res["dyn_unres_refs"]
        inconsistent_all.extend(res["inconsistent"])
        review_candidates_all.extend(res.get("review_candidates", ()))
        findings.extend(res["findings"])

        formula_index_truncated |= res.get("index_cut", False)
        total_formulas_indexed += res.get("analyzed_count", len(res["formula_records"]))
        if native_edges is not None:
            continue
        for rec in res["formula_records"]:
            if len(formula_records) < MAX_FORMULA_INDEX:
                formula_records[(rec.sheet_name, rec.row, rec.col)] = rec
            else:
                formula_index_truncated = True
                continue

            for ref in rec.refs:
                if ref.resolution_status != "resolved" or ref.first is None:
                    continue
                if ref.last is None or ref.last == ref.first:
                    reverse_index[(ref.source_sheet, ref.first[0], ref.first[1])].append(
                        (rec.sheet_name, rec.row, rec.col)
                    )
                elif range_count < MAX_RANGE_INDEX:
                    range_reverse_index[ref.source_sheet].append(
                        (
                            ref.first[0],
                            ref.first[1],
                            ref.last[0],
                            ref.last[1],
                            rec.sheet_name,
                            rec.row,
                            rec.col,
                        )
                    )
                    range_count += 1
                else:
                    formula_index_truncated = True

    any_leading = any((s.accessible and s.coverage != "exact") or s.restriction_reason == "validation_pending" for s in overview.sheets)
    notes = []
    if any_leading:
        notes.append("Some sheets have limited cell coverage.")
    if formula_index_truncated:
        notes.append("Formula or range index limit reached. Reverse lineage is partial.")
    if dyn_unres_refs or ext_refs:
        notes.append("Dynamic, unresolved or external references limit dependency coverage.")
    if not any(sh.accessible for sh in overview.sheets):
        notes.append("No accessible worksheets.")
    cov_status = "leading_region" if any_leading else "partial" if notes else "exact"
    overview.stage = "partial" if notes else "ready"
    overview.coverage_note = " ".join(notes) or "All accessible sheets inspected within safety limits."

    edges = [
        DependencyEdge(
            source_sheet=src,
            target_sheet=tgt,
            ref_count=cnt,
            edge_kind=kind,
            sample_refs=tuple(dep_samples[(src, tgt, kind, status)]),
            direction="precedent_to_dependent",
            resolution_status=status,
            coverage=cov_status,
            is_heuristic=False,
        )
        for (src, tgt, kind, status), cnt in sorted(
            dep_counts.items(),
            key=lambda item: (-item[1], item[0][0], item[0][1]),
        )
    ]

    obj_list = list(objects or ())
    pv_list = list(pivots or ())
    fp_list = list(footprints or ())
    edges.extend(build_object_dependency_edges(overview, obj_list, pv_list))

    graph_metrics = compute_graph_metrics(overview, edges, cov_status)
    bottlenecks = compute_bottlenecks(overview, edges)
    if native_edges is None:
        region_edges = build_region_dependency_edges(overview, formula_records)
    else:
        region_edges = [
            RegionDependencyEdge(source_sheet=src, source_region=sr, target_sheet=dst, target_region=dr,
                                 ref_count=count, edge_kind=kind, sample_refs=tuple(samples))
            for (src, sr, dst, dr, kind), count, samples in native_edges
        ]

    # Refine sheet roles using graph degree signals now that edges exist
    for sh in overview.sheets:
        if sh.accessible and sh.discovered:
            role, ev = _heuristic_sheet_role(
                sh,
                in_deg=graph_metrics.in_degree.get(sh.name, 0),
                out_deg=graph_metrics.out_degree.get(sh.name, 0),
            )
            sh.role = role
            sh.role_is_heuristic = True
            sh.role_evidence = ev

    # Add graph-level SCC finding if worksheet-level cycles observed
    if graph_metrics.scc_groups:
        grp_labels = [" ↔ ".join(g[:4]) + ("…" if len(g) > 4 else "") for g in graph_metrics.scc_groups[:3]]
        findings.append(
            FindingItem(
                severity="warning",
                category="Dependency Cycle",
                sheet_name=graph_metrics.scc_groups[0][0],
                title=f"{len(graph_metrics.scc_groups)} worksheet-level cyclic group(s) detected",
                detail=(
                    f"Mutually reachable worksheets: {'; '.join(grp_labels)}. "
                    "Indicates worksheet-level bidirectional references (not necessarily a circular cell formula)."
                ),
                coverage=cov_status,
                is_heuristic=False,
            )
        )

    # Merge OOXML external metadata with formula-level external references
    ext_links: list[ExternalLinkItem] = []
    matched_identities: set[str] = set()
    meta_by_ident = {it.workbook_identity.casefold(): it for it in base_ext_links if it.link_type == "external_workbook"}

    for (wb_id, ref_sh, status), cnt in sorted(ext_formula_usage.items(), key=lambda x: (-x[1], x[0][0], x[0][1])):
        matched_identities.add(wb_id.casefold())
        meta = meta_by_ident.get(wb_id.casefold())
        ext_links.append(
            ExternalLinkItem(
                workbook_identity=wb_id,
                masked_target=meta.masked_target if meta else f"[external]/{wb_id}",
                link_type="external_workbook",
                referring_sheet=ref_sh,
                ref_count=cnt,
                sample_coords=tuple(ext_formula_samples[(wb_id, ref_sh, status)]),
                resolution_status=status,
                detail="Detected statically in formula references (external workbook never opened)",
            )
        )
    for it in base_ext_links:
        if it.link_type == "external_workbook" and it.workbook_identity.casefold() in matched_identities:
            continue
        ext_links.append(it)

    density_rows = tuple(
        (
            s.name,
            s.formula_cells,
            s.populated_cells,
            (s.formula_cells / s.populated_cells) if s.populated_cells else 0.0,
        )
        for s in overview.sheets
        if s.accessible and s.discovered
    )
    total_f_cells = sum(s.formula_cells for s in overview.sheets if s.accessible)
    total_err_cells = sum(s.error_cells for s in overview.sheets if s.accessible)
    total_miss_cache = sum(s.missing_cache_cells for s in overview.sheets if s.accessible)

    formula_analytics = FormulaAnalyticsSummary(
        total_formulas=total_f_cells,
        distinct_patterns=len(pattern_counts),
        top_functions=tuple(fn_counts.most_common(12)),
        top_patterns=tuple((sig, cnt, pattern_samples.get(sig, "")) for sig, cnt in pattern_counts.most_common(6)),
        max_nesting_depth=max_depth,
        avg_nesting_depth=(sum_depth / total_formulas_indexed) if total_formulas_indexed else 0.0,
        internal_ref_count=internal_refs,
        cross_sheet_ref_count=cross_refs,
        external_ref_count=ext_refs,
        dynamic_unresolved_count=dyn_unres_refs,
        error_cell_count=total_err_cells,
        missing_cache_count=total_miss_cache,
        formula_density_by_sheet=density_rows,
        inconsistent_candidates=tuple(inconsistent_all[:30]),
        coverage=cov_status,
    )

    families = [
        FormulaFamilySummary(
            signature_hex=sig,
            sample_formula=pattern_samples.get(sig, ""),
            count=cnt,
            sheets=tuple(sorted(pattern_sheets.get(sig, ()))),
            functions=pattern_funcs.get(sig, ()),
            sample_coords=tuple(pattern_coords.get(sig, ())),
        )
        for sig, cnt in pattern_counts.most_common(40)
    ]

    findings.sort(key=lambda f: (_SEVERITY_ORDER.get(f.severity, 9), int(f.is_heuristic), f.sheet_name, f.category))

    intel = WorkbookIntelligence(
        source_mtime_ns=overview.source_mtime_ns,
        source_size=overview.source_size_snapshot,
        sha256_prefix=overview.sha256_prefix,
        edges=edges,
        external_links=ext_links,
        external_index_map=ext_index_map,
        graph_metrics=graph_metrics,
        formula_analytics=formula_analytics,
        findings=findings,
        formula_records=formula_records,
        formula_index_truncated=formula_index_truncated,
        reverse_index=reverse_index if native_edges is not None else dict(reverse_index),
        range_reverse_index=range_reverse_index if native_edges is not None else dict(range_reverse_index),
        coverage_status=cov_status,
        coverage_note=overview.coverage_note,
        pivots=pv_list,
        objects=obj_list,
        package_footprints=fp_list,
        formula_families=families,
        review_candidates=review_candidates_all[:150],
        region_edges=region_edges,
        bottlenecks=bottlenecks,
    )
    arch = build_architecture_summary(overview, intel, fp_list)
    intel.architecture = arch
    intel.health_score = compute_health_score(overview, intel, arch)
    return intel


def _workbook_metadata_findings(overview: WorkbookOverview) -> list[FindingItem]:
    findings: list[FindingItem] = []
    if overview.workbook_protected:
        findings.append(
            FindingItem(
                severity="warning",
                category="Protection",
                sheet_name="Workbook",
                title="Workbook structure is protected",
                detail="All worksheets are marked restricted under read-only privacy policy.",
                coverage="metadata",
            )
        )
    if overview.has_vba:
        findings.append(
            FindingItem(
                severity="info",
                category="Macros",
                sheet_name="Workbook",
                title="VBA macro project detected (not executed)",
                detail="This .xlsm workbook contains vbaProject.bin. ExcelLens never executes VBA.",
                coverage="metadata",
            )
        )
    if overview.has_power_query:
        findings.append(
            FindingItem(
                severity="info",
                category="Connections",
                sheet_name="Workbook",
                title="Power Query / Data Mashup detected (not executed)",
                detail="Workbook contains Power Query definitions. External queries are not refreshed.",
                coverage="metadata",
            )
        )
    if overview.has_external_connections:
        findings.append(
            FindingItem(
                severity="warning",
                category="Connections",
                sheet_name="Workbook",
                title="External workbook or data connections detected",
                detail="External links are reported statically and never opened or queried.",
                coverage="metadata",
            )
        )
    if overview.has_data_model:
        findings.append(
            FindingItem(
                severity="info",
                category="Model",
                sheet_name="Workbook",
                title="Embedded Data Model / Power Pivot detected",
                detail="Binary model data is detected statically without loading into memory.",
                coverage="metadata",
            )
        )
    for sh in overview.sheets:
        if not sh.accessible or not sh.part:
            findings.append(
                FindingItem(
                    severity="info",
                    category="Restricted",
                    sheet_name=sh.name,
                    title=f"Restricted sheet ({sh.visibility})",
                    detail=sh.restriction_reason or "Hidden or protected worksheet.",
                    coverage="metadata",
                )
            )
    return findings


def discover_workbook(
    path: Path,
    overview: WorkbookOverview,
    *,
    limits: Limits | None = None,
    cancel_event: threading.Event | None = None,
    on_sheet_discovered: Callable[[SheetSummary], None] | None = None,
) -> WorkbookIntelligence:
    """Run progressive Stage 2 & Stage 4 discovery with bounded cell budgets."""
    check_source_unchanged(path, overview)
    eff_limits = limits or Limits.for_profile("standard")
    wb_findings = _workbook_metadata_findings(overview)
    sheet_results: dict[str, dict[str, Any]] = {}
    workbook_scanned = 0

    with path.open("rb") as stream:
        with Package(stream, eff_limits) as package, ExitStack() as stack:
            policy = Policy(
                mode="profile",
                report_policy="internal",
                allow_visible_shared_strings=True,
            )
            result = AnalysisResult(mode="profile", limits=eff_limits, report_policy="internal")
            reader = WorkbookReader(package, policy, result, stack)
            reader.load()

            ext_index_map, base_ext_links = extract_ooxml_external_metadata(package, reader, overview)
            sheet_lookup, named_lookup, table_index = _build_indexes(reader, overview)

            for sh_summary in overview.sheets:
                if cancel_event and cancel_event.is_set():
                    break
                if not sh_summary.accessible or not sh_summary.part:
                    sh_summary.role = "restricted"
                    sh_summary.role_evidence = [sh_summary.restriction_reason]
                    sh_summary.coverage = "restricted"
                    sh_summary.discovered = True
                    if on_sheet_discovered:
                        on_sheet_discovered(sh_summary)
                    continue

                rem = max(0, WORKBOOK_CELL_BUDGET - workbook_scanned)
                if rem <= 0:
                    sh_summary.coverage = "metadata"
                    sh_summary.discovered = True
                    if on_sheet_discovered:
                        on_sheet_discovered(sh_summary)
                    continue

                res = _scan_accessible_sheet(
                    reader,
                    sh_summary,
                    sheet_cell_budget=SHEET_CELL_BUDGET,
                    remaining_workbook_budget=rem,
                    sheet_lookup=sheet_lookup,
                    named_lookup=named_lookup,
                    table_index=table_index,
                    ext_index_map=ext_index_map,
                    cancel_event=cancel_event,
                )
                workbook_scanned += res["pop_cells"]
                role, evidence = _heuristic_sheet_role(sh_summary)
                sh_summary.role = role
                sh_summary.role_is_heuristic = True
                sh_summary.role_evidence = evidence
                sh_summary.discovered = True
                sheet_results[sh_summary.name] = res
                if on_sheet_discovered:
                    on_sheet_discovered(sh_summary)

    intel = _aggregate_intelligence(overview, wb_findings, sheet_results, ext_index_map, base_ext_links)
    intel._sheet_cache = sheet_results  # type: ignore[attr-defined]
    intel._base_ext_links = base_ext_links  # type: ignore[attr-defined]
    return intel


def deep_inspect_sheet(
    path: Path,
    overview: WorkbookOverview,
    intelligence: WorkbookIntelligence,
    sheet_name: str,
    *,
    limits: Limits | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[SheetSummary, WorkbookIntelligence]:
    """Deepen inspection for one selected accessible sheet within bounded safety limits."""
    check_source_unchanged(path, overview)
    sh_summary = next((s for s in overview.sheets if s.name == sheet_name), None)
    if sh_summary is None or not sh_summary.accessible or not sh_summary.part:
        raise AuditError("sheet_metadata", 2)

    eff_limits = limits or Limits.for_profile("large")
    with path.open("rb") as stream:
        with Package(stream, eff_limits) as package, ExitStack() as stack:
            policy = Policy(
                mode="profile",
                report_policy="internal",
                allow_visible_shared_strings=True,
            )
            result = AnalysisResult(mode="profile", limits=eff_limits, report_policy="internal")
            reader = WorkbookReader(package, policy, result, stack)
            reader.load()

            sheet_lookup, named_lookup, table_index = _build_indexes(reader, overview)
            res = _scan_accessible_sheet(
                reader,
                sh_summary,
                sheet_cell_budget=DEEP_SHEET_CELL_BUDGET,
                remaining_workbook_budget=DEEP_SHEET_CELL_BUDGET,
                sheet_lookup=sheet_lookup,
                named_lookup=named_lookup,
                table_index=table_index,
                ext_index_map=intelligence.external_index_map,
                cancel_event=cancel_event,
            )
            sh_summary.discovered = True

    sheet_results: dict[str, dict[str, Any]] = dict(getattr(intelligence, "_sheet_cache", {}))
    sheet_results[sh_summary.name] = res
    base_ext_links = list(getattr(intelligence, "_base_ext_links", []))
    wb_findings = _workbook_metadata_findings(overview)

    new_intel = _aggregate_intelligence(
        overview,
        wb_findings,
        sheet_results,
        intelligence.external_index_map,
        base_ext_links,
    )
    new_intel._sheet_cache = sheet_results  # type: ignore[attr-defined]
    new_intel._base_ext_links = base_ext_links  # type: ignore[attr-defined]
    return sh_summary, new_intel


def search_reverse_dependents(
    path: Path,
    overview: WorkbookOverview,
    intelligence: WorkbookIntelligence,
    target_sheet: str,
    target_row: int,
    target_col: int,
    *,
    limits: Limits | None = None,
    cancel_event: threading.Event | None = None,
    session: Any | None = None,
) -> LineageGraph:
    """Scan accessible sheets (preferring shared WorkbookSnapshot) to discover formulas referencing target cell."""
    check_source_unchanged(path, overview)
    tgt_summary = next((s for s in overview.sheets if s.name == target_sheet), None)
    if tgt_summary is None or not tgt_summary.accessible:
        return build_cell_lineage(overview, intelligence, target_sheet, target_row, target_col)

    hits: list[FormulaRecord] = []
    scanned_cells = 0

    snap = getattr(session, "snapshot", None) if session is not None else None
    reader_obj = getattr(session, "reader", None) if session is not None else None
    if snap is not None and reader_obj is not None:
        sheet_lookup, named_lookup, table_index = _build_indexes(reader_obj, overview)
        for sh_summary in overview.sheets:
            if cancel_event and cancel_event.is_set():
                break
            if not sh_summary.accessible:
                continue
            sheet_snap = snap.get_sheet(sh_summary.name)
            if sheet_snap is None or not sheet_snap.accessible:
                continue
            target_sh = reader_obj.sheets[sh_summary.index]
            shared_anchors: dict[str, tuple[tuple[int, int], tuple[int, int, int, int] | None, str]] = {}
            before = scanned_cells
            if sheet_snap.native_rows:
                # Ordinals include ordinary populated cells, preserving the original search ceiling.
                rows = ((sc.row, (sc,), ordinal, direct) for sc, ordinal, direct in sheet_snap.native_rows(
                    sheet_snap.sheet_alias, 1, 2_500_000 - before, formulas=True,
                    reverse=(tgt_summary.alias, target_row, target_col)))
            else:
                rows = ((r, cells, None, None) for r, cells in sheet_snap.iter_rows())
            for row_num, row_cells, ordinal, direct in rows:
                if cancel_event and cancel_event.is_set():
                    break
                if scanned_cells >= 2_500_000 or len(hits) >= 500:
                    break
                for sc in row_cells:
                    if scanned_cells >= 2_500_000 or len(hits) >= 500:
                        break
                    scanned_cells = before + ordinal if ordinal else scanned_cells + 1
                    if sc.formula is None:
                        continue
                    f_text = str(sc.formula or "")
                    origin = (row_num, sc.col)
                    shift = (0, 0)
                    if sc.formula_kind == "shared" and sc.shared_index:
                        si = sc.shared_index
                        if f_text.strip():
                            bounds = rectangle(sc.formula_range)
                            if len(shared_anchors) < 4096:
                                shared_anchors[si] = ((row_num, sc.col), bounds, f_text)
                        elif si in shared_anchors:
                            anc_origin, anc_bounds, anc_text = shared_anchors[si]
                            if anc_bounds is None or (
                                anc_bounds[0] <= row_num <= anc_bounds[2]
                                and anc_bounds[1] <= sc.col <= anc_bounds[3]
                            ):
                                origin = anc_origin
                                shift = (row_num - anc_origin[0], sc.col - anc_origin[1])
                                f_text = anc_text
                    if not f_text.strip():
                        continue
                    rec = analyze_formula_cell(
                        formula=f_text,
                        sheet=sh_summary,
                        row=row_num,
                        col=sc.col,
                        direct_shape=direct,
                        formula_kind=sc.formula_kind or "normal",
                        origin=origin,
                        shift=shift,
                        cached_display=format_cell_display(sc.kind, sc.value, sc.raw_numeric)
                        if sc.has_cached_value and sc.value is not None else "",
                        has_cached_value=sc.has_cached_value,
                        sheet_lookup=sheet_lookup,
                        named_lookup=named_lookup,
                        table_index=table_index,
                        reader_sheet_obj=target_sh,
                        ext_index_map=intelligence.external_index_map,
                    )
                    for ref in rec.refs:
                        if ref.resolution_status != "resolved" or ref.source_sheet != target_sheet or ref.first is None:
                            continue
                        r1, c1 = ref.first
                        r2, c2 = ref.last if ref.last is not None else ref.first
                        if r1 <= target_row <= r2 and c1 <= target_col <= c2:
                            hits.append(rec)
                            break
            if sheet_snap.native_rows and len(hits) < 500:
                scanned_cells = min(2_500_000, before + sheet_snap.cell_count)
            if scanned_cells >= 2_500_000 or len(hits) >= 500:
                break
        graph = build_cell_lineage(
            overview,
            intelligence,
            target_sheet,
            target_row,
            target_col,
            extra_reverse_records=hits,
        )

        if scanned_cells >= 2_500_000 or len(hits) >= 500:
            from dataclasses import replace
            return replace(graph, is_complete_reverse=False, coverage_note="Targeted reverse search reached its limit.")
        return graph

    eff_limits = limits or Limits.for_profile("large")
    hits: list[FormulaRecord] = []
    scanned_cells = 0

    with path.open("rb") as stream:
        with Package(stream, eff_limits) as package, ExitStack() as stack:
            policy = Policy(
                mode="profile",
                report_policy="internal",
                allow_visible_shared_strings=True,
            )
            result = AnalysisResult(mode="profile", limits=eff_limits, report_policy="internal")
            reader = WorkbookReader(package, policy, result, stack)
            reader.load()

            sheet_lookup, named_lookup, table_index = _build_indexes(reader, overview)
            for sh_summary in overview.sheets:
                if cancel_event and cancel_event.is_set():
                    break
                if not sh_summary.accessible or not sh_summary.part:
                    continue
                target_sh = reader.sheets[sh_summary.index]
                hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}
                last_row = 0
                tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
                shared_anchors: dict[str, tuple[tuple[int, int], tuple[int, int, int, int] | None, str]] = {}

                for path_nodes, elem in reader.spreadsheet(
                    target_sh.part,
                    "worksheet",
                    retain=("sheetData/row",),
                    conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
                ):
                    if cancel_event and cancel_event.is_set():
                        break
                    if scanned_cells >= 2_500_000 or len(hits) >= 200:
                        break
                    row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row + 1
                    if row_num is None or not last_row < row_num <= MAX_ROW:
                        raise AuditError("row_order", 2)
                    last_row = row_num
                    if hidden(elem.attrib):
                        continue

                    ns = path_nodes[-1][1:].split("}", 1)[0]
                    tags = tags_by_ns.get(ns)
                    if tags is None:
                        tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
                        tags_by_ns[ns] = tags
                    c_tag, f_tag, v_tag, is_tag = tags
                    prev_col = 0

                    for child in elem:
                        if child.tag != c_tag:
                            continue
                        loc = coord(child.get("r")) if "r" in child.attrib else (row_num, prev_col + 1)
                        if not loc or loc[0] != row_num or not prev_col < loc[1] <= MAX_COL:
                            raise AuditError("cell_order", 2)
                        prev_col = loc[1]
                        if prev_col in hidden_cols:
                            continue
                        scanned_cells += 1
                        c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
                        if c_obj.formula is None:
                            continue
                        f_text = str(c_obj.formula or "")
                        origin = (row_num, prev_col)
                        shift = (0, 0)
                        if c_obj.formula_kind == "shared" and c_obj.shared_index:
                            si = c_obj.shared_index
                            if f_text.strip():
                                bounds = rectangle(c_obj.formula_range)
                                if len(shared_anchors) < 4096:
                                    shared_anchors[si] = ((row_num, prev_col), bounds, f_text)
                            elif si in shared_anchors:
                                anc_origin, anc_bounds, anc_text = shared_anchors[si]
                                if anc_bounds is None or (
                                    anc_bounds[0] <= row_num <= anc_bounds[2]
                                    and anc_bounds[1] <= prev_col <= anc_bounds[3]
                                ):
                                    origin = anc_origin
                                    shift = (row_num - anc_origin[0], prev_col - anc_origin[1])
                                    f_text = anc_text
                        if not f_text.strip():
                            continue
                        rec = analyze_formula_cell(
                            formula=f_text,
                            sheet=sh_summary,
                            row=row_num,
                            col=prev_col,
                            formula_kind=c_obj.formula_kind or "normal",
                            origin=origin,
                            shift=shift,
                            cached_display=format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                            if c_obj.cached and c_obj.value is not None else "",
                            has_cached_value=bool(c_obj.cached),
                            sheet_lookup=sheet_lookup,
                            named_lookup=named_lookup,
                            table_index=table_index,
                            reader_sheet_obj=target_sh,
                            ext_index_map=intelligence.external_index_map,
                        )
                        for ref in rec.refs:
                            if ref.resolution_status != "resolved" or ref.source_sheet != target_sheet or ref.first is None:
                                continue
                            r1, c1 = ref.first
                            r2, c2 = ref.last if ref.last is not None else ref.first
                            if r1 <= target_row <= r2 and c1 <= target_col <= c2:
                                hits.append(rec)
                                break
                    if scanned_cells >= 2_500_000 or len(hits) >= 200:
                        break

    return build_cell_lineage(
        overview,
        intelligence,
        target_sheet,
        target_row,
        target_col,
        extra_reverse_records=hits,
    )
