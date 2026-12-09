"""Progressive Stage 2 & Stage 4 workbook discovery, formula lineage, and findings."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
import threading
from typing import Any

from src.extractor import MAX_COL, MAX_ROW, WorkbookReader, coord, hidden, integer, local, q
from src.formulas import DYNAMIC, shape, unquote_sheet
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, Package

from .models import (
    ColumnProfile,
    DependencyEdge,
    FindingItem,
    RegionInfo,
    SheetSummary,
    WorkbookOverview,
)
from .reader import cell_coord, col_letter, format_cell_display

SHEET_CELL_BUDGET = 200_000
WORKBOOK_CELL_BUDGET = 1_500_000
MAX_SAMPLE_ROWS_PER_COL = 2_000
MAX_DEP_SAMPLES = 5


def _heuristic_sheet_role(sheet: SheetSummary) -> tuple[str, list[str]]:
    """Assign an explainable heuristic sheet role based strictly on observed metrics."""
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
    if any(k in name_cf for k in ("param", "input", "ayar", "config", "varsayim", "rate")):
        evidence.append("Sheet name matches parameter/input pattern")
        return "parameter_table", evidence
    if any(k in name_cf for k in ("readme", "doc", "note", "notes", "aciklama", "bilgi", "info")):
        evidence.append("Sheet name matches documentation pattern")
        return "documentation", evidence
    if any(k in name_cf for k in ("summary", "dash", "kpi", "ozet", "report", "rapor")) or (
        sheet.object_counts.get("chart", 0) > 0 and formula_ratio >= 0.1
    ):
        evidence.append(f"Summary/chart signals ({sheet.formula_cells} formulas)")
        return "summary_dashboard", evidence

    if formula_ratio >= 0.35:
        evidence.append(f"High formula density ({formula_ratio:.0%})")
        return "calculation", evidence

    if sheet.regions or (sheet.observed_rows >= 10 and sheet.observed_cols >= 3 and formula_ratio < 0.2):
        evidence.append(
            f"Tabular layout ({sheet.observed_rows} rows x {sheet.observed_cols} cols, {formula_ratio:.0%} formulas)"
        )
        return "raw_data", evidence

    if sheet.observed_rows <= 30 and sheet.observed_cols <= 4 and formula_ratio < 0.1:
        evidence.append("Compact text/key-value block")
        return "documentation", evidence

    evidence.append(f"Mixed content ({sheet.populated_cells} cells, {sheet.formula_cells} formulas)")
    return "general", evidence


def _detect_contiguous_blocks(
    sheet: SheetSummary,
    row_spans: list[tuple[int, int, int, int]],
    header_texts: dict[tuple[int, int], str],
) -> list[RegionInfo]:
    """Identify contiguous row blocks when no explicit Excel Table covers them."""
    existing = list(sheet.regions)
    if not row_spans:
        return existing

    # Group consecutive populated rows separated by at most 1 blank row
    blocks: list[list[tuple[int, int, int, int]]] = []
    current: list[tuple[int, int, int, int]] = []
    for span in sorted(row_spans, key=lambda x: x[0]):
        r, c_min, c_max, cnt = span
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
        # Skip if already fully covered by an explicit Excel Table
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


def discover_workbook(
    path: Path,
    overview: WorkbookOverview,
    *,
    limits: Limits | None = None,
    cancel_event: threading.Event | None = None,
    on_sheet_discovered: Callable[[SheetSummary], None] | None = None,
) -> tuple[list[DependencyEdge], list[FindingItem]]:
    """Run progressive Stage 2 & Stage 4 discovery with bounded cell budgets."""
    eff_limits = limits or Limits.for_profile("standard")
    findings: list[FindingItem] = []
    dep_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    dep_samples: dict[tuple[str, str, str], list[str]] = defaultdict(list)

    # Workbook-level metadata findings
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
                detail="External links are reported statically and never queried.",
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

    workbook_scanned = 0
    any_sampled = False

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

            sheet_name_lookup = {s.name.casefold(): s for s in overview.sheets}

            for sh_summary in overview.sheets:
                if cancel_event and cancel_event.is_set():
                    break

                if not sh_summary.accessible or not sh_summary.part:
                    sh_summary.role = "restricted"
                    sh_summary.role_evidence = [sh_summary.restriction_reason]
                    sh_summary.coverage = "metadata"
                    sh_summary.discovered = True
                    findings.append(
                        FindingItem(
                            severity="info",
                            category="Restricted",
                            sheet_name=sh_summary.name,
                            title=f"Restricted sheet ({sh_summary.visibility})",
                            detail=sh_summary.restriction_reason or "Hidden or protected worksheet.",
                            coverage="metadata",
                        )
                    )
                    if on_sheet_discovered:
                        on_sheet_discovered(sh_summary)
                    continue

                if sh_summary.hidden_rows or sh_summary.hidden_columns:
                    findings.append(
                        FindingItem(
                            severity="info",
                            category="Hidden Scope",
                            sheet_name=sh_summary.name,
                            title="Hidden rows or columns excluded from preview",
                            detail="Hidden rows/columns are skipped in read-only inspection and export.",
                            coverage="metadata",
                        )
                    )

                target_sh = reader.sheets[sh_summary.index]
                hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}

                obs_rows = 0
                obs_cols = 0
                pop_cells = 0
                formula_cells = 0
                missing_cache = 0
                error_cells = 0
                sheet_budget_hit = False
                last_row = 0

                col_types: dict[int, Counter[str]] = defaultdict(Counter)
                col_non_empty: Counter[int] = Counter()
                col_formulas: Counter[int] = Counter()
                col_errors: Counter[int] = Counter()
                col_distinct: dict[int, set[str]] = defaultdict(set)
                header_texts: dict[tuple[int, int], str] = {}
                first_pop_row: int | None = None
                row_spans: list[tuple[int, int, int, int]] = []
                row_signatures: Counter[tuple[str, ...]] = Counter()
                tags_by_ns: dict[str, tuple[str, str, str, str]] = {}

                for path_nodes, elem in reader.spreadsheet(
                    target_sh.part,
                    "worksheet",
                    retain=("sheetData/row",),
                    conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
                ):
                    if cancel_event and cancel_event.is_set():
                        sheet_budget_hit = True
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
                        if pop_cells >= SHEET_CELL_BUDGET or workbook_scanned >= WORKBOOK_CELL_BUDGET:
                            sheet_budget_hit = True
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
                        workbook_scanned += 1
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
                            if not c_obj.cached:
                                missing_cache += 1
                            # Static formula dependency extraction
                            f_text = str(c_obj.formula or "")
                            if f_text.strip():
                                sh_shape = shape(f_text, (row_num, prev_col))
                                for ref in sh_shape.refs:
                                    if ref.sheet:
                                        tgt_raw = unquote_sheet(ref.sheet)
                                        if "[" in tgt_raw and "]" in tgt_raw:
                                            key = (sh_summary.name, tgt_raw, "external_ref")
                                            dep_counts[key] += 1
                                            if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                                dep_samples[key].append(cell_coord(row_num, prev_col))
                                        else:
                                            tgt_sh = sheet_name_lookup.get(tgt_raw.casefold())
                                            tgt_label = tgt_sh.name if tgt_sh else tgt_raw
                                            if tgt_label != sh_summary.name:
                                                kind = "formula_ref" if tgt_sh else "unresolved_or_dynamic"
                                                key = (sh_summary.name, tgt_label, kind)
                                                dep_counts[key] += 1
                                                if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                                    dep_samples[key].append(cell_coord(row_num, prev_col))
                                dyn_funcs = [fn for fn in sh_shape.functions if fn in DYNAMIC]
                                if dyn_funcs or "external" in sh_shape.reasons or "three_d" in sh_shape.reasons:
                                    key = (sh_summary.name, f"Dynamic/Special ({', '.join(sorted(set(dyn_funcs) or sh_shape.reasons))})", "unresolved_or_dynamic")
                                    dep_counts[key] += 1
                                    if len(dep_samples[key]) < MAX_DEP_SAMPLES:
                                        dep_samples[key].append(cell_coord(row_num, prev_col))

                        if c_obj.kind == "error":
                            error_cells += 1
                            col_errors[prev_col] += 1

                        # Column type profile (bounded to first 64 columns)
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

                    if sheet_budget_hit:
                        break

                if sheet_budget_hit:
                    any_sampled = True

                cov = "sampled" if sheet_budget_hit else "exact"
                sh_summary.observed_rows = obs_rows
                sh_summary.observed_cols = obs_cols
                sh_summary.populated_cells = pop_cells
                sh_summary.formula_cells = formula_cells
                sh_summary.missing_cache_cells = missing_cache
                sh_summary.error_cells = error_cells
                sh_summary.coverage = cov

                # Detect contiguous blocks beyond explicit Excel tables
                sh_summary.regions = _detect_contiguous_blocks(sh_summary, row_spans, header_texts)

                # Build column profiles
                hdr_row = sh_summary.regions[0].header_row if sh_summary.regions else first_pop_row
                col_profiles: list[ColumnProfile] = []
                for c_idx in sorted(col_non_empty):
                    counts_t = col_types[c_idx]
                    dominant, dom_cnt = counts_t.most_common(1)[0]
                    non_emp = col_non_empty[c_idx]
                    if len(counts_t) > 1 and dom_cnt < non_emp * 0.85:
                        dtype = "mixed"
                    else:
                        dtype = dominant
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

                role, evidence = _heuristic_sheet_role(sh_summary)
                sh_summary.role = role
                sh_summary.role_is_heuristic = True
                sh_summary.role_evidence = evidence
                sh_summary.discovered = True

                # Sheet-level actionable findings (strictly labeled with coverage)
                if error_cells > 0:
                    findings.append(
                        FindingItem(
                            severity="error",
                            category="Formula Errors",
                            sheet_name=sh_summary.name,
                            title=f"{error_cells} formula/cell error(s) detected",
                            detail="Cells contain Excel errors such as #REF!, #DIV/0!, #VALUE!, or #N/A.",
                            coverage=cov,
                        )
                    )
                if missing_cache > 0:
                    findings.append(
                        FindingItem(
                            severity="warning",
                            category="Formula Cache",
                            sheet_name=sh_summary.name,
                            title=f"{missing_cache} formula cell(s) have no cached value",
                            detail="Formula text is visible, but cached result is absent (ExcelLens does not recalculate formulas).",
                            coverage=cov,
                        )
                    )
                mixed_cols = [cp.header for cp in col_profiles if cp.detected_type == "mixed"]
                if mixed_cols:
                    findings.append(
                        FindingItem(
                            severity="warning",
                            category="Mixed Types",
                            sheet_name=sh_summary.name,
                            title=f"{len(mixed_cols)} column(s) have mixed data types",
                            detail="Sampled columns: " + ", ".join(mixed_cols[:5]),
                            coverage=cov,
                        )
                    )
                hdr_names = [cp.header.strip().casefold() for cp in col_profiles if cp.header]
                dup_hdrs = [h for h, cnt in Counter(hdr_names).items() if cnt > 1]
                if dup_hdrs:
                    findings.append(
                        FindingItem(
                            severity="warning",
                            category="Headers",
                            sheet_name=sh_summary.name,
                            title=f"{len(dup_hdrs)} duplicate header name(s)",
                            detail="Repeated column headers: " + ", ".join(dup_hdrs[:4]),
                            coverage=cov,
                        )
                    )
                dup_rows = sum(cnt - 1 for cnt in row_signatures.values() if cnt > 1)
                if dup_rows > 0:
                    findings.append(
                        FindingItem(
                            severity="info",
                            category="Duplicates",
                            sheet_name=sh_summary.name,
                            title=f"{dup_rows} candidate duplicate row signature(s)",
                            detail="Observed across sampled leading columns; verify full-row keys before deduping.",
                            coverage="sampled",
                        )
                    )
                if sh_summary.declared_rows > max(1000, obs_rows * 4) and obs_rows > 0:
                    findings.append(
                        FindingItem(
                            severity="info",
                            category="Empty Region",
                            sheet_name=sh_summary.name,
                            title="Declared dimension is much larger than populated area",
                            detail=f"Declared {sh_summary.declared_rows:,} rows vs observed {obs_rows:,} populated rows.",
                            coverage=cov,
                        )
                    )

                if on_sheet_discovered:
                    on_sheet_discovered(sh_summary)

    overview.stage = "partial" if any_sampled else "ready"
    overview.coverage_note = (
        "Discovery budget reached on large sheet(s); metrics marked 'Sampled' are bounded."
        if any_sampled
        else "All accessible sheets inspected within safety limits."
    )

    edges = [
        DependencyEdge(
            source_sheet=src,
            target_sheet=tgt,
            ref_count=cnt,
            edge_kind=kind,
            sample_refs=tuple(dep_samples[(src, tgt, kind)]),
            is_heuristic=False,
        )
        for (src, tgt, kind), cnt in sorted(dep_counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1]))
    ]
    return edges, findings
