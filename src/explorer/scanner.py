"""Universal mechanical scanner, progressive scan modes, adaptive region discovery, and X-Ray tiling."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
import threading
import time
from typing import Any

from src.extractor import MAX_COL, MAX_ROW, coord, hidden, integer, local, q, rectangle
from src.security import AuditError

from .formula_ast import parse_formula_ast
from .models import (
    CellInfo,
    ColumnProfile,
    FormulaFamilySummary,
    FormulaRecord,
    FormulaReviewCandidate,
    FindingItem,
    NamedRangeInfo,
    RegionInfo,
    SheetPage,
    SheetSummary,
    WorkbookIntelligence,
)
from .objects import extract_universal_objects
from .session import (
    DEFAULT_PAGE_SIZE,
    WorkbookSession,
    cell_coord,
    classify_value_state,
    col_letter,
    format_cell_display,
)
from .xray import XRaySheetMap, XRayTile, choose_tile_step

MAX_DEP_SAMPLES = 6
MAX_FORMULA_INDEX = 40_000
MAX_FORMULA_INDEX_UNIFIED = 200_000
MAX_SAMPLE_ROWS_PER_COL = 2_000


def _heuristic_sheet_role(
    sheet: SheetSummary,
    in_deg: int = 0,
    out_deg: int = 0,
) -> tuple[str, list[str]]:
    """Assign an explainable structural role using observed layout, formula ratio, and graph flow."""
    if not sheet.accessible:
        return "restricted", [sheet.restriction_reason or "Hidden or protected"]
    if sheet.populated_cells == 0:
        return "empty", ["No populated cells observed"]

    evidence: list[str] = []
    if sheet.object_counts.get("pivot_table", 0) > 0:
        evidence.append(f"{sheet.object_counts['pivot_table']} pivot table(s)")
        return "pivot_report", evidence

    formula_ratio = sheet.formula_cells / max(1, sheet.populated_cells)
    if out_deg > 0 and in_deg == 0 and formula_ratio < 0.20 and sheet.populated_cells <= 12_000:
        evidence.append(f"Supplies {out_deg} downstream sheet(s) ({formula_ratio:.0%} formulas)")
        return "parameter_table", evidence

    if (
        (in_deg >= 1 and out_deg == 0 and formula_ratio >= 0.20)
        or (sheet.object_counts.get("chart", 0) > 0 and formula_ratio >= 0.05)
    ):
        evidence.append(
            f"Terminal consumer/reporting signals ({sheet.formula_cells:,} formulas, {in_deg} upstream sheet(s))"
        )
        return "summary_dashboard", evidence

    if formula_ratio >= 0.35 or (in_deg >= 1 and out_deg >= 1 and formula_ratio >= 0.15):
        evidence.append(f"High formula density ({formula_ratio:.0%}, {sheet.formula_cells:,} formulas)")
        return "calculation", evidence

    if sheet.regions or (sheet.observed_rows >= 8 and sheet.observed_cols >= 3 and formula_ratio < 0.2):
        evidence.append(
            f"Tabular layout ({sheet.observed_rows:,} rows x {sheet.observed_cols} cols, {formula_ratio:.0%} formulas)"
        )
        return "raw_data", evidence

    if sheet.observed_rows <= 30 and sheet.observed_cols <= 4 and formula_ratio < 0.1:
        evidence.append("Compact text/key-value block")
        return "documentation", evidence

    evidence.append(f"Mixed layout ({sheet.populated_cells:,} cells, {sheet.formula_cells:,} formulas)")
    return "general", evidence


def _classify_region_kind(
    *,
    first_r: int,
    last_r: int,
    first_c: int,
    last_c: int,
    pop_count: int,
    formula_count: int,
    row_pops: list[int],
    row_types_top: Counter[str],
    col1_types: Counter[str],
    merge_count_inside: int,
    header_multi_row: bool,
    repeat_score: int,
) -> tuple[str, list[str]]:
    """Classify a candidate coordinate block using multi-signal structural observations."""
    rows = max(1, last_r - first_r + 1)
    cols = max(1, last_c - first_c + 1)
    area = max(1, rows * cols)
    density = pop_count / area
    f_ratio = formula_count / max(1, pop_count)
    obs: list[str] = [f"Density {density:.0%}", f"Formulas {f_ratio:.0%}"]

    if merge_count_inside > 0:
        obs.append(f"{merge_count_inside} merged cell(s)")
    if header_multi_row:
        obs.append("Multi-level top header rows")

    # Triangular check (monotonically shrinking or growing row widths across >= 4 rows)
    if rows >= 4 and cols >= 4 and len(row_pops) >= 4:
        diffs = [row_pops[i + 1] - row_pops[i] for i in range(len(row_pops) - 1)]
        dec = sum(1 for d in diffs if d < 0)
        inc = sum(1 for d in diffs if d > 0)
        if dec >= len(diffs) * 0.7 or inc >= len(diffs) * 0.7:
            obs.append("Monotonic width progression (triangular profile)")
            return "triangular_structure", obs

    # Cross-tabulated matrix: text headers across top + text labels down col 1 + numeric/formula interior
    top_text = row_types_top.get("text", 0)
    left_text = col1_types.get("text", 0)
    if rows >= 4 and cols >= 4 and top_text >= max(2, cols // 2) and left_text >= max(2, rows // 2):
        if f_ratio >= 0.15 or density >= 0.55:
            obs.append("Row labels + column headers around numeric/formula interior")
            return "cross_tab_matrix", obs

    # Transposed table: few rows (<= 6), wide columns (>= 5), col 1 predominantly text labels
    if rows <= 6 and cols >= 5 and left_text >= max(2, rows - 1):
        obs.append("Wide horizontal orientation with left-hand label column")
        return "transposed_table", obs

    if merge_count_inside >= 1 and rows >= 2 and cols >= 2:
        return "merged_header", obs
    if header_multi_row and rows >= 4:
        return "multi_level_header", obs
    if repeat_score >= 2:
        obs.append(f"Repeated row/block signature ({repeat_score}x)")
        return "repeated_block", obs
    if cols <= 4 and rows <= 35 and f_ratio < 0.15 and density >= 0.45:
        obs.append("Compact key-value/parameter footprint")
        return "parameter_region", obs
    if f_ratio >= 0.60 and pop_count >= 6:
        if rows <= 4 or cols <= 3:
            obs.append("Compact high-formula aggregation block")
            return "summary_region", obs
        return "formula_dense_region", obs
    if density < 0.25 and rows >= 5:
        obs.append("Low occupancy sparse block")
        return "sparse_structure", obs
    if rows >= 3 and cols >= 2 and density >= 0.40:
        return "conventional_table", obs
    return "free_form", obs


def discover_regions(
    sheet: SheetSummary,
    *,
    row_spans: list[tuple[int, int, int, int]],
    cell_types: dict[tuple[int, int], str],
    cell_styles: dict[tuple[int, int], int | None],
    cell_formulas: set[tuple[int, int]],
    header_texts: dict[tuple[int, int], str],
    manual_regions: list[RegionInfo] | None = None,
    native_blocks=None,
) -> list[RegionInfo]:
    """Adaptive deterministic segmentation combining connected components, gap/density/style/type transitions."""
    existing_tables = [r for r in sheet.regions if r.source == "excel_table"]
    if not row_spans:
        return existing_tables + list(manual_regions or ())

    sorted_spans = sorted(row_spans, key=lambda x: x[0])
    blocks: list[list[tuple[int, int, int, int]]] = []
    current: list[tuple[int, int, int, int]] = []

    for span in sorted_spans:
        r, c_min, c_max, pop = span
        if not current:
            current = [span]
            continue
        prev_r, prev_cmin, prev_cmax, prev_pop = current[-1]
        row_gap = r - prev_r
        horiz_overlap = not (c_max < prev_cmin - 2 or c_min > prev_cmax + 2)

        # Split if gap > 2 rows, or no horizontal overlap, or strong structural width/density jump
        prev_width = max(1, prev_cmax - prev_cmin + 1)
        cur_width = max(1, c_max - c_min + 1)
        width_jump = (max(prev_width, cur_width) / min(prev_width, cur_width)) >= 3.5 and row_gap >= 2
        if row_gap <= 2 and horiz_overlap and not width_jump:
            current.append(span)
        else:
            blocks.append(current)
            current = [span]
    if current:
        blocks.append(current)

    detected: list[RegionInfo] = []
    for b_idx, blk in enumerate(blocks, start=1):
        first_r = blk[0][0]
        last_r = blk[-1][0]
        first_c = min(x[1] for x in blk)
        last_c = max(x[2] for x in blk)
        pop_cnt = sum(x[3] for x in blk)
        if pop_cnt < 2 or (last_r - first_r + 1 < 2 and last_c - first_c + 1 < 2):
            continue

        # Avoid duplicate exact match with existing Excel Table, but allow meaningful alternative overlapping summary blocks
        exact_table_match = any(
            ex.first_row == first_r and ex.last_row == last_r
            and ex.first_col == first_c and ex.last_col == last_c
            for ex in existing_tables
        )
        if exact_table_match:
            continue

        top_types: Counter[str] = Counter()
        row2_types: Counter[str] = Counter()
        col1_types: Counter[str] = Counter()
        f_cnt = 0
        if native_blocks is not None:
            counts, f_cnt = native_blocks[first_r]
            labels = ("text", "number", "date", "boolean", "error", "other")
            top_types, row2_types, col1_types = (
                Counter({k: v for k, v in zip(labels, values) if v}) for values in counts
            )
        else:
            for r_cur, _, _, _ in blk:
                for c_cur in range(first_c, min(last_c + 1, first_c + 64)):
                    tp = cell_types.get((r_cur, c_cur))
                    if tp:
                        if r_cur == first_r:
                            top_types[tp] += 1
                        elif r_cur == first_r + 1:
                            row2_types[tp] += 1
                        if c_cur == first_c:
                            col1_types[tp] += 1
                    if (r_cur, c_cur) in cell_formulas:
                        f_cnt += 1

        merge_cnt = sum(
            1 for mr1, mc1, mr2, mc2 in sheet.merges
            if mr1 >= first_r and mr2 <= last_r and mc1 >= first_c and mc2 <= last_c
        )
        header_multi = (
            top_types.get("text", 0) >= 2
            and row2_types.get("text", 0) >= 2
            and row2_types.get("number", 0) == 0
            and (last_r - first_r + 1) >= 4
        )

        # Check horizontal style/type repetition for repeated blocks
        repeat_score = 0
        if len(blk) >= 4:
            sig_counts = Counter((x[1], x[2], x[3]) for x in blk)
            repeat_score = max(sig_counts.values(), default=0)

        r_kind, obs = _classify_region_kind(
            first_r=first_r,
            last_r=last_r,
            first_c=first_c,
            last_c=last_c,
            pop_count=pop_cnt,
            formula_count=f_cnt,
            row_pops=[x[3] for x in blk[:24]],
            row_types_top=top_types,
            col1_types=col1_types,
            merge_count_inside=merge_cnt,
            header_multi_row=header_multi,
            repeat_score=repeat_score,
        )

        overlaps_table = any(
            not (ex.last_row < first_r or ex.first_row > last_r or ex.last_col < first_c or ex.first_col > last_c)
            for ex in existing_tables
        )
        interp_status = "ambiguous" if overlaps_table else "inferred"
        area = max(1, (last_r - first_r + 1) * (last_c - first_c + 1))
        hdrs = tuple(
            header_texts.get((first_r, c), col_letter(c))
            for c in range(first_c, min(last_c + 1, first_c + 64))
        )
        rng = f"{cell_coord(first_r, first_c)}:{cell_coord(last_r, last_c)}"
        detected.append(
            RegionInfo(
                region_id=f"{sheet.alias}_B{b_idx}",
                sheet_name=sheet.name,
                name=f"{r_kind.replace('_', ' ').title()} ({rng})",
                cell_range=rng,
                first_row=first_r,
                first_col=first_c,
                last_row=last_r,
                last_col=last_c,
                header_row=first_r,
                headers=hdrs,
                row_count=max(0, last_r - first_r),
                col_count=last_c - first_c + 1,
                source="detected_block",
                region_kind=r_kind,
                evidence_class="inferred",
                interpretation_status=interp_status,
                density=round(pop_cnt / area, 3),
                formula_ratio=round(f_cnt / max(1, pop_cnt), 3),
                supporting_observations=tuple(obs),
                is_manual=False,
            )
        )
        if len(detected) >= 24:
            break

    return existing_tables + detected + list(manual_regions or ())


def _build_indexes(session: WorkbookSession) -> tuple[
    dict[str, SheetSummary],
    dict[tuple[str | None, str], NamedRangeInfo],
    dict[str, list[tuple[Any, Any]]],
]:
    assert session.overview is not None and session.reader is not None
    sheet_lookup = {s.name.casefold(): s for s in session.overview.sheets}
    named_lookup: dict[tuple[str | None, str], NamedRangeInfo] = {}
    for nr in session.overview.named_ranges:
        scope_key = None if nr.scope == "Workbook" else nr.scope.casefold()
        named_lookup[(scope_key, nr.name.casefold())] = nr

    table_index: dict[str, list[tuple[Any, Any]]] = {}
    for r_sh in session.reader.sheets:
        if session.reader.accessible(r_sh):
            for tbl in session.reader.tables(r_sh):
                if tbl.name:
                    table_index.setdefault(tbl.name.casefold(), []).append((r_sh, tbl))
                table_index.setdefault("", []).append((r_sh, tbl))
    return sheet_lookup, named_lookup, table_index


def scan_sheet_mechanical(
    session: WorkbookSession,
    sh_summary: SheetSummary,
    *,
    formula_capacity: int = MAX_FORMULA_INDEX_UNIFIED,
    report_cells: Callable[[int], None] | None = None,
    cell_budget: int,
    remaining_workbook_budget: int,
    scan_level: str,
    sheet_lookup: dict[str, SheetSummary],
    named_lookup: dict[tuple[str | None, str], NamedRangeInfo],
    table_index: dict[str, list[tuple[Any, Any]]],
    ext_index_map: dict[int, tuple[str, str]],
    cancel_event: threading.Event | None = None,
    yield_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Single-pass mechanical discovery + X-Ray tiling + Page 0 seeding using shared WorkbookSession."""
    from .intelligence import analyze_formula_cell

    assert session.reader is not None and session.overview is not None
    target_sh = session.reader.sheets[sh_summary.index]
    hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}

    obs_rows = 0
    obs_cols = 0
    pop_cells = 0
    formula_cells = 0
    missing_cache = 0
    error_cells = 0
    budget_hit = False
    last_row = 0
    prev_pop_row = 0
    distant_region_detected = False

    value_states: Counter[str] = Counter()
    col_types: dict[int, Counter[str]] = defaultdict(Counter)
    col_non_empty: Counter[int] = Counter()
    col_formulas: Counter[int] = Counter()
    col_values_in_formula_col: dict[int, list[tuple[int, str]]] = defaultdict(list)
    col_errors: Counter[int] = Counter()
    col_distinct: dict[int, set[str]] = defaultdict(set)
    header_texts: dict[tuple[int, int], str] = {}
    cell_types: dict[tuple[int, int], str] = {}
    cell_styles: dict[tuple[int, int], int | None] = {}
    cell_formulas: set[tuple[int, int]] = set()
    first_pop_row: int | None = None
    first_error_coord: str | None = None
    first_missing_cache_coord: str | None = None
    row_spans: list[tuple[int, int, int, int]] = []
    row_signatures: Counter[tuple[str, ...]] = Counter()
    tags_by_ns: dict[str, tuple[str, str, str, str]] = {}

    shared_anchors: dict[str, tuple[tuple[int, int], tuple[int, int, int, int] | None, str]] = {}
    formula_records: list[FormulaRecord] = []
    index_cut = False
    col_formula_sigs: dict[int, list[tuple[int, str]]] = defaultdict(list)

    dep_counts: dict[tuple[str, str, str, str], int] = defaultdict(int)
    dep_samples: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    ext_ref_counts: dict[tuple[str, str], int] = defaultdict(int)
    ext_ref_samples: dict[tuple[str, str], list[str]] = defaultdict(list)

    fn_counts: Counter[str] = Counter()
    pattern_counts: Counter[str] = Counter()
    pattern_samples: dict[str, str] = {}
    pattern_coords: dict[str, list[str]] = defaultdict(list)
    pattern_funcs: dict[str, tuple[str, ...]] = {}
    max_depth = 0
    sum_depth = analyzed_count = 0
    internal_refs = 0
    cross_refs = 0
    ext_refs = 0
    dyn_unres_refs = 0
    review_candidates: list[FormulaReviewCandidate] = []

    # Prepare Page 0 seed buffer so Explorer view loads instantaneously
    page0_rows: dict[int, dict[int, CellInfo]] = {}
    page0_max_col = 1
    page0_complete = True

    # Prepare X-Ray sparse tile grid
    est_max_r = max(sh_summary.declared_rows, 200)
    est_max_c = max(sh_summary.declared_cols, 40)
    tile_r_step, tile_c_step = choose_tile_step(est_max_r, est_max_c)
    xray_tiles: dict[tuple[int, int], XRayTile] = {}
    fam_id_map: dict[str, int] = {}
    style_bucket_map: dict[str, int] = {}

    col_widths: dict[int, float] = {}
    first_row_col_types: dict[int, str] = {}
    row_counter = 0
    max_formula_cap = MAX_FORMULA_INDEX_UNIFIED if scan_level == "unified" else MAX_FORMULA_INDEX

    max_formula_cap = min(max_formula_cap, formula_capacity)
    facts = direct_shape = native_blocks = None
    distinct_counts = {}
    sheet_snap = session.snapshot.get_sheet(sh_summary.name) if session.snapshot is not None else None
    if sheet_snap is not None and sheet_snap.accessible and scan_level != "legacy_xml":
        if sheet_snap.col_widths:
            col_widths.update(sheet_snap.col_widths)

        if sheet_snap.native_rows and sheet_snap.cell_count <= min(cell_budget, remaining_workbook_budget):
            def progress(done):
                session._check_cancel(cancel_event)
                if report_cells:
                    report_cells(done)

            facts = sheet_snap.native_rows.discover(
                sheet_snap.sheet_alias, (tile_r_step, tile_c_step), session.style_map, progress)
            native_blocks = {top: (counts, formulas) for top, counts, formulas in facts["blocks"]}
            styles = []
            for key, counts, style in facts.pop("tiles"):
                xray_tiles[key] = XRayTile(*key, *counts)
                if style:
                    styles.append((*style, key))
            for _, sid, key in sorted(styles):
                signature = session.style_map[sid].signature
                xray_tiles[key].style_bucket = style_bucket_map.setdefault(signature, len(style_bucket_map) + 1)
            for c, counts, distinct, numbers, errors in facts.pop("columns"):
                col_types[c].update(dict(counts))
                col_non_empty[c] = sum(col_types[c].values())
                col_errors[c] = errors
                distinct_counts[c] = distinct
                col_values_in_formula_col[c] = numbers

        def _iter_rows_for_scan():
            nonlocal direct_shape
            if facts is not None:
                stream = sheet_snap.native_rows(sheet_snap.sheet_alias, 1, sheet_snap.cell_count, formulas=True)
                for seq, (sc, ordinal, direct_shape) in enumerate(stream):
                    if seq % 512 == 0:
                        if report_cells:
                            report_cells(sheet_snap.cell_count - facts["formula_count"] + seq)
                        if not session.resources.ensure_available(1):
                            raise session.resources.refusal("analysis", 1)
                    yield sc.row, ((sc.col, sc.style_id, sc.kind, sc.value, sc.raw_numeric,
                                    sc.formula, sc.formula_kind, sc.shared_index, sc.formula_range,
                                    sc.has_cached_value),)
                return
            for row_num, snap_cells in sheet_snap.iter_rows():
                yield row_num, [
                    (
                        sc.col,
                        sc.style_id,
                        sc.kind,
                        sc.value,
                        sc.raw_numeric,
                        sc.formula,
                        sc.formula_kind,
                        sc.shared_index,
                        sc.formula_range,
                        sc.has_cached_value,
                    )
                    for sc in snap_cells
                ]
    else:
        def _iter_rows_for_scan():
            nonlocal last_row
            with session.borrow_reader("background") as reader:
                t_sh = reader.sheets[sh_summary.index]
                for path_nodes, elem in reader.spreadsheet(
                    t_sh.part,
                    "worksheet",
                    retain=("sheetData/row",),
                    track=("cols/col",),
                    conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
                ):
                    if cancel_event and cancel_event.is_set():
                        raise AuditError("cancelled", 130)
                    if local(path_nodes[-1]) == "col":
                        c_min = integer(elem.get("min"), 1, MAX_COL)
                        c_max = integer(elem.get("max"), 1, MAX_COL)
                        raw_w = elem.get("width")
                        if c_min is not None and c_max is not None and raw_w is not None:
                            try:
                                w_val = max(2.0, min(60.0, float(raw_w)))
                                for ci in range(c_min, min(c_max, c_min + 64) + 1):
                                    col_widths[ci] = w_val
                            except ValueError:
                                pass
                        continue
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

                    parsed_cells: list[tuple[Any, ...]] = []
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
                        style_id = integer(child.get("s"))
                        c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
                        has_formula = c_obj.formula is not None
                        if c_obj.kind == "blank" and not has_formula:
                            continue
                        parsed_cells.append(
                            (
                                prev_col,
                                style_id,
                                c_obj.kind,
                                c_obj.value,
                                c_obj.raw_numeric,
                                str(c_obj.formula) if has_formula else None,
                                c_obj.formula_kind if has_formula else None,
                                c_obj.shared_index if has_formula else None,
                                c_obj.formula_range if has_formula else None,
                                bool(c_obj.cached) if has_formula else True,
                            )
                        )
                    yield row_num, parsed_cells

    for row_num, row_items in _iter_rows_for_scan():
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        row_counter += 1
        if facts is None and report_cells and row_counter % 512 == 0:
            report_cells(pop_cells)
        if row_counter % 200 == 0 and (facts is None or yield_event is not None and yield_event.is_set()):
            if yield_event is not None and yield_event.is_set():
                paused_until = time.monotonic() + 2.0
                while yield_event.is_set() and time.monotonic() < paused_until:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    time.sleep(0.01)
            else:
                time.sleep(0.001)

        row_min_c = MAX_COL + 1
        row_max_c = 0
        row_pop = 0
        row_sig_vals: list[str] = []
        p0_row_map: dict[int, CellInfo] = {}

        for (
            prev_col,
            style_id,
            c_kind,
            c_value,
            c_raw_numeric,
            c_formula,
            c_formula_kind,
            c_shared_index,
            c_formula_range,
            has_cache,
        ) in row_items:
            if pop_cells >= cell_budget or pop_cells >= remaining_workbook_budget:
                budget_hit = True
                page0_complete = False
                break

            has_formula = c_formula is not None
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

            if prev_pop_row > 0 and (row_num - prev_pop_row) >= 50:
                distant_region_detected = True

            if first_pop_row is None:
                first_pop_row = row_num
            if facts is None and row_num <= first_pop_row + 3 and prev_col <= 64:
                disp = format_cell_display(c_kind, c_value, c_raw_numeric)
                if disp:
                    header_texts[(row_num, prev_col)] = disp[:80]

            formula_txt: str | None = None
            fam_id = 0

            if has_formula:
                if facts is None:
                    cell_formulas.add((row_num, prev_col))
                formula_cells += 1
                col_formulas[prev_col] += 1
                coord_str = cell_coord(row_num, prev_col)
                if not has_cache:
                    missing_cache += 1
                    if first_missing_cache_coord is None:
                        first_missing_cache_coord = coord_str

                f_text = str(c_formula or "")
                origin = (row_num, prev_col)
                shift = (0, 0)
                if c_formula_kind == "shared" and c_shared_index:
                    si = c_shared_index
                    if f_text.strip():
                        bounds = rectangle(c_formula_range)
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
                    index_cut = True
                formula_txt = session.resources.intern_text(
                    f_text if (f_text.startswith("=") or f_text.startswith("[")) else ("=" + f_text)
                )
                if f_text.strip():
                    disp_val = (
                        format_cell_display(c_kind, c_value, c_raw_numeric)
                        if has_cache and c_value is not None
                        else ""
                    )
                    rec = analyze_formula_cell(
                        direct_shape=direct_shape,
                        formula=f_text,
                        sheet=sh_summary,
                        row=row_num,
                        col=prev_col,
                        formula_kind=c_formula_kind or "normal",
                        origin=origin,
                        shift=shift,
                        cached_display=disp_val,
                        has_cached_value=has_cache,
                        cell_kind="error" if c_kind == "error" else "formula",
                        sheet_lookup=sheet_lookup,
                        named_lookup=named_lookup,
                        table_index=table_index,
                        reader_sheet_obj=target_sh,
                        ext_index_map=ext_index_map,
                    )
                    if len(formula_records) < max_formula_cap:
                        formula_records.append(rec)
                    else:
                        index_cut = True
                    fn_counts.update(rec.functions)
                    max_depth = max(max_depth, rec.depth)
                    analyzed_count += 1
                    sum_depth += rec.depth
                    if rec.signature_hex:
                        pattern_counts[rec.signature_hex] += 1
                        pattern_samples.setdefault(rec.signature_hex, rec.formula)
                        pattern_funcs.setdefault(rec.signature_hex, rec.functions)
                        if len(pattern_coords[rec.signature_hex]) < 6:
                            pattern_coords[rec.signature_hex].append(coord_str)
                        fam_id = fam_id_map.setdefault(rec.signature_hex, len(fam_id_map) + 1)
                    if len(col_formula_sigs[prev_col]) < 1500:
                        col_formula_sigs[prev_col].append((row_num, rec.signature_hex))

                    if len(review_candidates) < 250 and len(formula_records) <= 4000:
                        ast_res = session.resources.ast_cache.get(rec.formula)
                        if ast_res is None:
                            ast_res = parse_formula_ast(rec.formula)
                            session.resources.ast_cache.put(rec.formula, ast_res, 1024)
                        if ast_res.has_wide_range:
                            review_candidates.append(
                                FormulaReviewCandidate(
                                    candidate_kind="wide_range_ref",
                                    sheet_name=sh_summary.name,
                                    coord=coord_str,
                                    detail="Formula references full column/row or >=50k-row range",
                                    evidence=rec.formula[:100],
                                    coverage="exact",
                                )
                            )
                        if ast_res.redundant_subexpr_count > 0:
                            review_candidates.append(
                                FormulaReviewCandidate(
                                    candidate_kind="redundant_calc",
                                    sheet_name=sh_summary.name,
                                    coord=coord_str,
                                    detail="Repeated identical function sub-expression inside formula",
                                    evidence=rec.formula[:100],
                                    coverage="exact",
                                )
                            )
                        if rec.depth >= 5:
                            review_candidates.append(
                                FormulaReviewCandidate(
                                    candidate_kind="deep_nesting",
                                    sheet_name=sh_summary.name,
                                    coord=coord_str,
                                    detail=f"High formula nesting depth ({rec.depth})",
                                    evidence=rec.formula[:100],
                                    coverage="exact",
                                )
                            )

                    for ref in rec.refs:
                        if ref.resolution_status != "resolved" and ref.ref_kind in (
                            "internal_cell", "internal_range", "cross_sheet_cell", "cross_sheet_range",
                            "named_range", "structured_table",
                        ):
                            dyn_unres_refs += 1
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
            else:
                if row_num > (first_pop_row or 1) and len(col_values_in_formula_col[prev_col]) < 256:
                    if c_kind in ("number", "percent", "currency"):
                        col_values_in_formula_col[prev_col].append(
                            (row_num, format_cell_display(c_kind, c_value, c_raw_numeric))
                        )

            if facts is not None:
                tile = xray_tiles[((row_num - 1) // tile_r_step, (prev_col - 1) // tile_c_step)]
                if fam_id and not tile.family_id:
                    tile.family_id = fam_id
                continue

            if c_kind == "error":
                error_cells += 1
                col_errors[prev_col] += 1
                if first_error_coord is None:
                    first_error_coord = cell_coord(row_num, prev_col)

            v_state = classify_value_state(c_kind, c_value, c_raw_numeric, formula_txt, has_cache)
            value_states[v_state] += 1

            norm_type = (
                "error" if c_kind == "error"
                else "boolean" if c_kind == "boolean"
                else "date" if c_kind in ("date", "date_serial", "date_fictitious")
                else "number" if c_kind in ("number", "percent", "currency")
                else "text" if c_kind == "text"
                else "other"
            )
            if len(cell_types) < 60_000:
                cell_types[(row_num, prev_col)] = norm_type
                cell_styles[(row_num, prev_col)] = style_id

            if prev_col <= 64:
                if row_num == first_pop_row:
                    first_row_col_types[prev_col] = norm_type
                col_non_empty[prev_col] += 1
                col_types[prev_col][norm_type] += 1
                if len(col_distinct[prev_col]) < 500:
                    val_str = format_cell_display(c_kind, c_value, c_raw_numeric)
                    if val_str:
                        col_distinct[prev_col].add(val_str[:80])
                if len(row_sig_vals) < 8:
                    row_sig_vals.append(format_cell_display(c_kind, c_value, c_raw_numeric)[:40])

            # Feed sparse X-Ray tile
            tr_idx = (row_num - 1) // tile_r_step
            tc_idx = (prev_col - 1) // tile_c_step
            t_key = (tr_idx, tc_idx)
            tile = xray_tiles.get(t_key)
            if tile is None:
                tile = XRayTile(tile_r=tr_idx, tile_c=tc_idx)
                xray_tiles[t_key] = tile
            tile.count += 1
            if norm_type == "text":
                tile.text_count += 1
            elif norm_type == "number":
                tile.number_count += 1
            elif norm_type == "date":
                tile.date_count += 1
            elif norm_type == "boolean":
                tile.bool_count += 1
            if has_formula:
                tile.formula_count += 1
                if not has_cache:
                    tile.missing_cache_count += 1
                if fam_id and tile.family_id == 0:
                    tile.family_id = fam_id
            if c_kind == "error":
                tile.error_count += 1
            if v_state == "placeholder_text":
                tile.placeholder_count += 1
            elif v_state == "numeric_zero":
                tile.zero_count += 1
            if style_id is not None and tile.style_bucket == 0:
                s_desc = session.style_map.get(style_id)
                if s_desc:
                    tile.style_bucket = style_bucket_map.setdefault(s_desc.signature, len(style_bucket_map) + 1)

            # Seed Page 0 cache during rows 1..DEFAULT_PAGE_SIZE
            if row_num <= DEFAULT_PAGE_SIZE:
                if prev_col > page0_max_col:
                    page0_max_col = prev_col
                s_desc = session.style_map.get(style_id) if style_id is not None else None
                if has_formula:
                    if has_cache and c_value is not None:
                        p_disp = format_cell_display(c_kind, c_value, c_raw_numeric)
                    elif has_cache and c_kind == "text":
                        p_disp = str(c_value or "")
                    else:
                        p_disp = f"[no cache] {formula_txt}"
                    p_kind = "error" if c_kind == "error" else "formula"
                else:
                    p_disp = format_cell_display(c_kind, c_value, c_raw_numeric)
                    p_kind = c_kind
                p0_row_map[prev_col] = CellInfo(
                    row=row_num,
                    col=prev_col,
                    coord=cell_coord(row_num, prev_col),
                    display=p_disp,
                    value=c_value,
                    raw_value=c_raw_numeric,
                    formula=formula_txt,
                    has_cached_value=has_cache,
                    kind=p_kind,
                    value_state=v_state,
                    style_id=style_id,
                    number_format=s_desc.format_code if s_desc else "",
                )

        if p0_row_map and row_num <= DEFAULT_PAGE_SIZE:
            page0_rows[row_num] = p0_row_map
        if facts is None and row_pop > 0:
            prev_pop_row = row_num
            if len(row_spans) < 8000:
                row_spans.append((row_num, row_min_c, row_max_c, row_pop))
            if len(row_signatures) < MAX_SAMPLE_ROWS_PER_COL and len(row_sig_vals) >= 2:
                row_signatures[tuple(row_sig_vals)] += 1

        if budget_hit:
            break

    if facts is not None:
        obs_rows, obs_cols, pop_cells, first, distant_region_detected, err, error_cells = facts["summary"]
        first_pop_row = first or None
        first_error_coord = cell_coord(*err) if err else None
        first_row_col_types = facts["first_types"]
        header_texts = facts["headers"]
        row_spans = facts["spans"]
        value_states.update(facts["states"])
        if formula_cells != facts["formula_count"]:
            raise AuditError("stale_snapshot", 2)
        if report_cells:
            report_cells(pop_cells)
    cov = "leading_region" if budget_hit else "exact"
    sh_summary.observed_rows = obs_rows
    sh_summary.observed_cols = obs_cols
    sh_summary.populated_cells = pop_cells
    sh_summary.formula_cells = formula_cells
    sh_summary.missing_cache_cells = missing_cache
    sh_summary.error_cells = error_cells
    sh_summary.coverage = cov
    sh_summary.scan_level = scan_level
    sh_summary.inspected_cell_budget = cell_budget
    sh_summary.value_state_counts = dict(value_states)
    sh_summary.distant_region_detected = distant_region_detected
    sh_summary.uninspected_note = (
        f"Inspected {pop_cells:,} cells up to row {obs_rows:,}; remaining cells beyond budget {cell_budget:,} are uninspected."
        if budget_hit
        else ""
    )

    manual_regs = session.manual_regions.get(sh_summary.name, [])
    sh_summary.regions = discover_regions(
        sh_summary,
        row_spans=row_spans,
        cell_types=cell_types,
        cell_styles=cell_styles,
        cell_formulas=cell_formulas,
        native_blocks=native_blocks,
        header_texts=header_texts,
        manual_regions=manual_regs,
    )

    # Seed Page 0 in session cache if complete
    if page0_complete and page0_rows:
        from .reader import _build_sheet_page_from_rows

        p0 = _build_sheet_page_from_rows(
            sheet=sh_summary,
            raw_rows=page0_rows,
            page_index=0,
            page_size=DEFAULT_PAGE_SIZE,
            start_row=1,
            end_row=DEFAULT_PAGE_SIZE,
            min_col=1,
            max_col=page0_max_col,
            total_rows_estimate=obs_rows,
            total_rows_exact=obs_rows if not budget_hit else None,
            reader_used=f"{session.backend_name}_snapshot" if sheet_snap is not None else "ooxml_stream",
            formulas_loaded=True,
            region=None,
        )
        session.put_cached_page(sh_summary.name, 0, True, None, p0)

    # Build & cache X-Ray sheet map
    xray_map = XRaySheetMap(
        sheet_name=sh_summary.name,
        sheet_alias=sh_summary.alias,
        accessible=True,
        tile_rows=tile_r_step,
        tile_cols=tile_c_step,
        inspected_max_row=obs_rows,
        inspected_max_col=obs_cols,
        declared_max_row=sh_summary.declared_rows,
        declared_max_col=sh_summary.declared_cols,
        coverage_status=cov,
        tiles=xray_tiles,
        regions=list(sh_summary.regions),
        merges=list(sh_summary.merges),
        family_labels={fid: sig for sig, fid in fam_id_map.items()},
        style_labels={sid: sig for sig, sid in style_bucket_map.items()},
        col_widths=col_widths,
        total_populated=pop_cells,
        total_formulas=formula_cells,
        total_errors=error_cells,
        total_missing_cache=missing_cache,
    )
    session.resources.xray_cache.put(sh_summary.name, xray_map, 2048 + len(xray_tiles) * 448)

    # Column profiles (exclude detected header row from column type checks so text headers never trigger mixed-type false positives)
    hdr_row = sh_summary.regions[0].header_row if sh_summary.regions else first_pop_row
    hdr_is_text_row = (
        hdr_row is not None
        and hdr_row == first_pop_row
        and sum(1 for t in first_row_col_types.values() if t == "text") >= max(1, len(first_row_col_types) // 2)
    )
    col_profiles: list[ColumnProfile] = []
    for c_idx in sorted(col_non_empty):
        counts_t = Counter(col_types[c_idx])
        non_emp = col_non_empty[c_idx]
        if hdr_is_text_row and non_emp > 1 and c_idx in first_row_col_types:
            ht = first_row_col_types[c_idx]
            if counts_t.get(ht, 0) > 0:
                counts_t[ht] -= 1
                if counts_t[ht] <= 0:
                    del counts_t[ht]
                non_emp -= 1
        dominant, dom_cnt = counts_t.most_common(1)[0] if counts_t else ("empty", 0)
        dtype = "mixed" if (len(counts_t) > 1 and dom_cnt < non_emp * 0.85) else dominant
        est_rows = max(1, obs_rows - (hdr_row or 1) + (0 if hdr_is_text_row else 1))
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
                sample_distinct=distinct_counts[c_idx] if facts is not None else len(col_distinct[c_idx]),
                coverage=cov,
            )
        )
    sh_summary.columns = col_profiles

    # Neighboring formula deviations (both column-wise and row-wise)
    inconsistent: list[tuple[str, str, str]] = []
    for c_idx, entries in col_formula_sigs.items():
        if len(entries) < 3:
            continue
        for i in range(1, len(entries) - 1):
            r_prev, s_prev = entries[i - 1]
            r_cur, s_cur = entries[i]
            r_next, s_next = entries[i + 1]
            if r_cur == r_prev + 1 and r_next == r_cur + 1 and s_prev == s_next and s_cur != s_prev:
                c_str = cell_coord(r_cur, c_idx)
                msg = f"Formula pattern in {c_str} differs from neighbors above/below"
                inconsistent.append((sh_summary.name, c_str, msg))
                review_candidates.append(
                    FormulaReviewCandidate(
                        candidate_kind="neighbor_deviation",
                        sheet_name=sh_summary.name,
                        coord=c_str,
                        detail=msg,
                        evidence=f"Pattern {s_cur[:8]} vs neighbor {s_prev[:8]}",
                        coverage=cov,
                    )
                )
                if len(inconsistent) >= 12:
                    break
        if len(inconsistent) >= 12:
            break

    # Hardcoded value candidates inside formula-dominant columns
    hardcoded_candidates: list[str] = []
    for c_idx, f_cnt in col_formulas.items():
        tot_col = col_non_empty.get(c_idx, 0)
        if f_cnt >= 5 and tot_col >= 6 and (f_cnt / tot_col) >= 0.65:
            for r_val, disp_val in col_values_in_formula_col.get(c_idx, ()):
                c_str = cell_coord(r_val, c_idx)
                hardcoded_candidates.append(c_str)
                review_candidates.append(
                    FormulaReviewCandidate(
                        candidate_kind="hardcoded_in_formula_region",
                        sheet_name=sh_summary.name,
                        coord=c_str,
                        detail=f"Hardcoded numeric value ({disp_val}) inside formula-dominant column {col_letter(c_idx)}",
                        evidence=f"{f_cnt}/{tot_col} cells in column are formulas",
                        coverage=cov,
                    )
                )
                if len(hardcoded_candidates) >= 12:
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
    if hardcoded_candidates:
        sheet_findings.append(
            FindingItem(
                severity="warning",
                category="Formula Consistency",
                sheet_name=sh_summary.name,
                title=f"{len(hardcoded_candidates)} hardcoded value candidate(s) inside formula column(s)",
                detail=f"Review cell {hardcoded_candidates[0]} (constant value in formula-dominant column).",
                coverage=cov,
                coord=hardcoded_candidates[0],
                is_heuristic=True,
            )
        )
    if distant_region_detected:
        sheet_findings.append(
            FindingItem(
                severity="info",
                category="Sparse Layout",
                sheet_name=sh_summary.name,
                title="Distant populated region(s) detected across large empty gap",
                detail=f"Populated cells span up to row {obs_rows:,} with gaps >= 50 rows.",
                coverage=cov,
                is_heuristic=False,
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
                detail="Columns in inspected rows: " + ", ".join(mixed_cols[:5]),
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
    if not budget_hit and sh_summary.declared_rows > max(1000, obs_rows * 4) and obs_rows > 0:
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

    out = {
        "pop_cells": pop_cells,
        "budget_hit": budget_hit,
        "formula_records": formula_records,
        "index_cut": index_cut,
        "dep_counts": dep_counts,
        "dep_samples": dep_samples,
        "ext_ref_counts": ext_ref_counts,
        "ext_ref_samples": ext_ref_samples,
        "fn_counts": fn_counts,
        "pattern_counts": pattern_counts,
        "pattern_samples": pattern_samples,
        "pattern_coords": pattern_coords,
        "pattern_funcs": pattern_funcs,
        "max_depth": max_depth,
        "analyzed_count": analyzed_count,
        "sum_depth": sum_depth,
        "internal_refs": internal_refs,
        "cross_refs": cross_refs,
        "ext_refs": ext_refs,
        "dyn_unres_refs": dyn_unres_refs,
        "inconsistent": inconsistent,
        "review_candidates": review_candidates,
        "findings": sheet_findings,
    }
    session._check_cancel(cancel_event)
    session.verify_source_unchanged()
    session.scan_outputs[sh_summary.name] = out
    return out


def discover_workbook_session(
    session: WorkbookSession,
    *,
    scan_level: str = "unified",
    target_sheet_name: str | None = None,
    cancel_event: threading.Event | None = None,
    yield_event: threading.Event | None = None,
    on_sheet_discovered: Callable[[SheetSummary], None] | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    isolated: bool = False,
    cell_progress: Callable[[int, int, str], None] | None = None,
) -> WorkbookIntelligence:
    """Run unified, adaptive, or deep discovery on an open WorkbookSession without reopening ZIP."""
    from .discovery import _aggregate_intelligence, _workbook_metadata_findings
    from .intelligence import extract_ooxml_external_metadata

    assert session.overview is not None and session.reader is not None and session.package is not None
    session.verify_source_unchanged()
    if isolated:
        from copy import deepcopy
        overview = deepcopy(session.overview)
    else:
        overview = session.overview

    session.resources.ensure_xray_capacity(len(overview.sheets))

    with session.borrow_reader("background") as bg_reader:
        assert session.package is not None
        ext_index_map, base_ext_links = extract_ooxml_external_metadata(session.package, bg_reader, overview)
        sheet_lookup, named_lookup, table_index = _build_indexes(session)
        if not hasattr(session, "_object_inventory"):
            inventory = extract_universal_objects(session)
            session._check_cancel(cancel_event)
            session._object_inventory = inventory
        objects, pivots, footprints = session._object_inventory

    wb_findings = _workbook_metadata_findings(overview)

    cfg = session.resources.config
    if scan_level == "unified":
        wb_budget = session.limits.cells
        default_sheet_budget = session.limits.cells
    else:
        wb_budget = cfg.adaptive_workbook_budget
        default_sheet_budget = (
            cfg.deep_scan_cells_per_sheet
            if scan_level == "deep"
            else cfg.quick_scan_cells_per_sheet
            if scan_level == "quick"
            else cfg.adaptive_cells_per_sheet
        )

    sheet_results: dict[str, dict[str, Any]] = dict(session.scan_outputs)
    workbook_scanned = sum(res.get("pop_cells", 0) for res in sheet_results.values())

    sheets_to_scan = [
        s for s in overview.sheets
        if target_sheet_name is None or s.name == target_sheet_name
    ]
    if scan_level == "adaptive" and target_sheet_name is None:
        sheets_to_scan.sort(key=lambda s: (0 if s.accessible else 1, s.xml_size_bytes))

    total_sheets = max(1, len(sheets_to_scan))
    total_cells = session.snapshot.total_cells if session.snapshot else 0
    last_update = 0.0

    def report_cells(current):
        nonlocal last_update
        now = time.monotonic()
        if cell_progress and (not current or now - last_update >= .25):
            last_update = now
            cell_progress(workbook_scanned + current, total_cells, sh_summary.name)

    for seq, sh_summary in enumerate(sheets_to_scan, start=1):
        session._check_cancel(cancel_event)
        if progress_cb is not None:
            progress_cb(seq - 1, total_sheets, sh_summary.name)
        if not sh_summary.accessible or not sh_summary.part:
            sh_summary.role = "restricted"
            sh_summary.role_evidence = [sh_summary.restriction_reason]
            sh_summary.coverage = "restricted"
            sh_summary.scan_level = "metadata"
            sh_summary.discovered = True
            if on_sheet_discovered:
                on_sheet_discovered(sh_summary)
            continue

        if (
            scan_level not in ("deep", "unified")
            and sh_summary.name in sheet_results
            and sh_summary.coverage == "exact"
        ):
            continue

        if scan_level in ("deep", "unified"):
            rem = default_sheet_budget if scan_level == "deep" else max(0, wb_budget - workbook_scanned)
        else:
            rem = max(0, wb_budget - workbook_scanned)
            if rem <= 0:
                sh_summary.coverage = "metadata"
                sh_summary.discovered = True
                if on_sheet_discovered:
                    on_sheet_discovered(sh_summary)
                continue

        sheet_results.pop(sh_summary.name, None)
        if cell_progress:
            report_cells(0)
        available = max(0, MAX_FORMULA_INDEX_UNIFIED - sum(len(r["formula_records"]) for r in sheet_results.values()))
        res = scan_sheet_mechanical(
            session,
            sh_summary,
            cell_budget=default_sheet_budget,
            formula_capacity=available,
            report_cells=report_cells if cell_progress else None,
            remaining_workbook_budget=rem,
            scan_level=scan_level,
            sheet_lookup=sheet_lookup,
            named_lookup=named_lookup,
            table_index=table_index,
            ext_index_map=ext_index_map,
            cancel_event=cancel_event,
            yield_event=yield_event,
        )
        workbook_scanned = sum(r.get("pop_cells", 0) for r in sheet_results.values()) + res["pop_cells"]
        role, evidence = _heuristic_sheet_role(sh_summary)
        sh_summary.role = role
        sh_summary.role_is_heuristic = True
        sh_summary.role_evidence = evidence
        sh_summary.discovered = True
        sheet_results[sh_summary.name] = res
        if on_sheet_discovered:
            on_sheet_discovered(sh_summary)

    session.verify_source_unchanged()

    intel = _aggregate_intelligence(
        overview,
        wb_findings,
        sheet_results,
        ext_index_map,
        base_ext_links,
        objects=objects,
        pivots=pivots,
        footprints=footprints,
        native_snapshot=session.snapshot,
    )

    # Pre-attach pivot & named-range overlays onto every cached X-Ray map before Ready
    for sh_summary in overview.sheets:
        if not sh_summary.accessible:
            continue
        xmap = session.resources.xray_cache.get(sh_summary.name)
        if xmap is None:
            if intel.coverage_status == "exact":
                intel.coverage_status = "partial"
            note = " Some X-Ray maps were evicted under the cache budget."
            if note not in intel.coverage_note:
                intel.coverage_note += note
            continue
        if not xmap.pivot_bounds:
            for pv in pivots:
                if pv.sheet_name == sh_summary.name and pv.location_ref:
                    b = rectangle(pv.location_ref)
                    if b:
                        xmap.pivot_bounds.append((pv.name, *b))
        if not xmap.named_bounds:
            for nr in overview.named_ranges:
                tgt = nr.target.lstrip("=")
                if "!" in tgt:
                    sh_part, _, ref_part = tgt.partition("!")
                    if sh_part.strip("'").casefold() == sh_summary.name.casefold():
                        b = rectangle(ref_part)
                        if b:
                            xmap.named_bounds.append((nr.name, *b))
        xmap.regions = list(sh_summary.regions)

    if progress_cb is not None:
        progress_cb(total_sheets, total_sheets, "")

    if cell_progress:
        cell_progress(workbook_scanned, total_cells, "")
    intel._sheet_cache = sheet_results
    intel._base_ext_links = base_ext_links
    return intel
