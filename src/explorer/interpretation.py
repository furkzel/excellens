"""Universal domain-independent spreadsheet interpretation and analytical projections."""
from __future__ import annotations

import threading
from typing import Any

from .formula_ast import parse_formula_ast
from .models import CellInfo, RegionInfo, SheetSummary, WorkbookIntelligence
from .session import RegionDataset, WorkbookSession, cell_coord, col_letter

PROJECTION_MODES: tuple[str, ...] = (
    "typed_table",
    "key_value",
    "matrix_preserving",
    "unpivoted_long",
    "transposed_table",
    "formula_dependency_dataset",
    "canonical_coordinates",
)


def default_projection_for_region(region: RegionInfo | None) -> str:
    """Select an honest default projection from observed region geometry without forcing schemas."""
    if region is None:
        return "canonical_coordinates"
    rk = region.region_kind
    if rk in ("conventional_table", "merged_header", "multi_level_header", "repeated_block"):
        return "typed_table"
    if rk == "parameter_region":
        return "key_value"
    if rk in ("cross_tab_matrix", "triangular_structure"):
        return "matrix_preserving"
    if rk == "transposed_table":
        return "transposed_table"
    if rk in ("formula_dense_region", "summary_region"):
        return "formula_dependency_dataset"
    if rk == "manual":
        return "typed_table"
    return "canonical_coordinates"


def available_projections_for_region(region: RegionInfo | None) -> tuple[str, ...]:
    """Return ordered projection choices putting the detected default first."""
    dflt = default_projection_for_region(region)
    rest = tuple(m for m in PROJECTION_MODES if m != dflt)
    return (dflt,) + rest


def _mk_cell(row: int, col: int, display: str, *, value: Any = None, raw: str | None = None, kind: str = "text", v_state: str = "value", formula: str | None = None, has_cached: bool = True, nfmt: str = "") -> CellInfo:
    return CellInfo(
        row=row,
        col=col,
        coord=cell_coord(row, col),
        display=display,
        value=value if value is not None else display,
        raw_value=raw,
        formula=formula,
        has_cached_value=has_cached,
        kind=kind,
        value_state=v_state,
        number_format=nfmt,
    )


def _with_meta(ds: RegionDataset, *, headers: tuple[str, ...], col_indices: tuple[int, ...], row_numbers: tuple[int, ...], rows: tuple[tuple[CellInfo, ...], ...], header_row: int | None, mode: str, status: str) -> RegionDataset:
    return RegionDataset(
        workbook_sha=ds.workbook_sha,
        file_name=ds.file_name,
        sheet_name=ds.sheet_name,
        region_id=ds.region_id,
        region_name=ds.region_name,
        cell_range=ds.cell_range,
        headers=headers,
        col_indices=col_indices,
        row_numbers=row_numbers,
        rows=rows,
        header_row=header_row,
        detected_kind=ds.detected_kind,
        projection_mode=mode,
        interpretation_status=status,
        inspected_rows=len(rows),
        total_rows_estimate=ds.total_rows_estimate if mode in ("typed_table", "matrix_preserving") else len(rows),
        coverage_status=ds.coverage_status,
        scope_truncated=ds.scope_truncated,
        value_state_counts=ds.value_state_counts,
    )


def project_region(
    session: WorkbookSession,
    sheet: SheetSummary,
    *,
    region: RegionInfo | None = None,
    projection_mode: str | None = None,
    header_row_override: int | None = None,
    row_budget: int = 25_000,
    intelligence: WorkbookIntelligence | None = None,
    cancel_event: threading.Event | None = None,
) -> RegionDataset:
    """Project an authorized sheet or region into an analytical dataset without mutating observations."""
    reg_id = region.region_id if region else "__sheet__"
    override = session.interpretation_overrides.get((sheet.name, reg_id), {})
    eff_hdr = header_row_override if header_row_override is not None else override.get("header_row")
    user_mode = projection_mode or override.get("projection_mode")
    eff_mode = user_mode or default_projection_for_region(region)
    if eff_mode not in PROJECTION_MODES:
        eff_mode = "canonical_coordinates"
    interp_status = "user_approved" if (user_mode is not None or header_row_override is not None or override) else "detected"

    base = session.collect_region_dataset(
        sheet,
        region=region,
        header_row=eff_hdr,
        row_budget=row_budget,
        include_formulas=True,
        cancel_event=cancel_event,
    )

    if eff_mode in ("typed_table", "matrix_preserving"):
        return _with_meta(
            base,
            headers=base.headers,
            col_indices=base.col_indices,
            row_numbers=base.row_numbers,
            rows=base.rows,
            header_row=base.header_row,
            mode=eff_mode,
            status=interp_status,
        )

    if eff_mode == "key_value":
        kv_source = (
            session.collect_region_dataset(
                sheet,
                region=region,
                header_row=-1,
                row_budget=row_budget,
                include_formulas=True,
                cancel_event=cancel_event,
            )
            if (base.header_row is not None and eff_hdr is None)
            else base
        )
        kv_rows: list[tuple[CellInfo, ...]] = []
        kv_rnums: list[int] = []
        all_rows = kv_source.rows
        for idx, row_cells in enumerate(all_rows):
            if cancel_event and cancel_event.is_set():
                break
            non_empty = [c for c in row_cells if c.value_state != "empty"]
            if not non_empty:
                continue
            r_num = kv_source.row_numbers[idx] if idx < len(kv_source.row_numbers) else (idx + 1)
            for pair_i in range(0, len(non_empty), 2):
                k_cell = non_empty[pair_i]
                v_cell = non_empty[pair_i + 1] if (pair_i + 1) < len(non_empty) else _mk_cell(r_num, k_cell.col + 1, "", value=None, kind="empty", v_state="empty")
                kv_rows.append((
                    _mk_cell(r_num, 1, k_cell.display, value=k_cell.display, kind="text", v_state=k_cell.value_state),
                    v_cell,
                    _mk_cell(r_num, 3, v_cell.coord, value=v_cell.coord, kind="text", v_state="value"),
                    _mk_cell(r_num, 4, v_cell.value_state, value=v_cell.value_state, kind="text", v_state="value"),
                ))
                kv_rnums.append(r_num)
        return _with_meta(
            base,
            headers=("Key", "Value", "Coord", "Value State"),
            col_indices=(1, 2, 3, 4),
            row_numbers=tuple(kv_rnums),
            rows=tuple(kv_rows),
            header_row=None,
            mode="key_value",
            status=interp_status,
        )

    if eff_mode == "unpivoted_long":
        unp_rows: list[tuple[CellInfo, ...]] = []
        unp_rnums: list[int] = []
        col_hdrs = base.headers[1:] if len(base.headers) > 1 else base.headers
        for r_idx, row_cells in enumerate(base.rows):
            if cancel_event and cancel_event.is_set():
                break
            if not row_cells:
                continue
            r_num = base.row_numbers[r_idx] if r_idx < len(base.row_numbers) else (r_idx + 1)
            row_lbl = row_cells[0].display if len(row_cells) > 1 else f"Row {r_num}"
            val_cells = row_cells[1:] if len(row_cells) > 1 else row_cells
            for c_off, vc in enumerate(val_cells):
                if vc.value_state == "empty":
                    continue
                c_lbl = col_hdrs[c_off] if c_off < len(col_hdrs) else col_letter(vc.col)
                unp_rows.append((
                    _mk_cell(r_num, 1, row_lbl, value=row_lbl, kind="text", v_state="value"),
                    _mk_cell(r_num, 2, c_lbl, value=c_lbl, kind="text", v_state="value"),
                    vc,
                    _mk_cell(r_num, 4, vc.coord, value=vc.coord, kind="text", v_state="value"),
                    _mk_cell(r_num, 5, vc.value_state, value=vc.value_state, kind="text", v_state="value"),
                ))
                unp_rnums.append(r_num)
        return _with_meta(
            base,
            headers=("Row Label", "Column Label", "Value", "Coord", "Value State"),
            col_indices=(1, 2, 3, 4, 5),
            row_numbers=tuple(unp_rnums),
            rows=tuple(unp_rows),
            header_row=base.header_row,
            mode="unpivoted_long",
            status=interp_status,
        )

    if eff_mode == "transposed_table":
        # Transpose up to 256 rows as columns
        src_rows = list(base.rows[:256])
        if not src_rows:
            return _with_meta(base, headers=(), col_indices=(), row_numbers=(), rows=(), header_row=None, mode="transposed_table", status=interp_status)
        n_orig_cols = len(base.headers)
        t_headers = ("Attribute",) + tuple(
            (r[0].display[:40] if r and r[0].display else f"Row {base.row_numbers[i]}")
            for i, r in enumerate(src_rows)
        )
        t_rows: list[tuple[CellInfo, ...]] = []
        t_rnums: list[int] = []
        for c_i in range(n_orig_cols):
            attr_name = base.headers[c_i] if c_i < len(base.headers) else col_letter(c_i + 1)
            row_items: list[CellInfo] = [_mk_cell(c_i + 1, 1, attr_name, value=attr_name, kind="text", v_state="value")]
            for r_i, sr in enumerate(src_rows):
                cell = sr[c_i] if c_i < len(sr) else _mk_cell(c_i + 1, r_i + 2, "", value=None, kind="empty", v_state="empty")
                row_items.append(cell)
            t_rows.append(tuple(row_items))
            t_rnums.append(c_i + 1)
        return _with_meta(
            base,
            headers=t_headers,
            col_indices=tuple(range(1, len(t_headers) + 1)),
            row_numbers=tuple(t_rnums),
            rows=tuple(t_rows),
            header_row=None,
            mode="transposed_table",
            status=interp_status,
        )

    if eff_mode == "formula_dependency_dataset":
        f_rows: list[tuple[CellInfo, ...]] = []
        f_rnums: list[int] = []
        f_recs = intelligence.formula_records if intelligence else {}
        for r_idx, row_cells in enumerate(base.rows):
            if cancel_event and cancel_event.is_set():
                break
            r_num = base.row_numbers[r_idx] if r_idx < len(base.row_numbers) else (r_idx + 1)
            for cell in row_cells:
                if cell.formula is None:
                    continue
                rec = f_recs.get((sheet.name, cell.row, cell.col))
                if rec is not None:
                    funcs_str = ", ".join(rec.functions)
                    refs_str = ", ".join(f"{rf.source_sheet}!{rf.target_ref}" for rf in rec.refs[:8])
                else:
                    ast_r = parse_formula_ast(cell.formula)
                    funcs_str = ", ".join(ast_r.functions)
                    refs_str = ""
                cached_disp = cell.display if cell.has_cached_value else ""
                f_rows.append((
                    _mk_cell(r_num, 1, cell.coord, value=cell.coord, kind="text"),
                    _mk_cell(r_num, 2, cell.formula, value=cell.formula, kind="text"),
                    _mk_cell(r_num, 3, cached_disp, value=cell.value if cell.has_cached_value else None, raw=cell.raw_value, kind=cell.kind, v_state=cell.value_state),
                    _mk_cell(r_num, 4, cell.value_state, value=cell.value_state, kind="text"),
                    _mk_cell(r_num, 5, funcs_str, value=funcs_str, kind="text", v_state="value" if funcs_str else "empty"),
                    _mk_cell(r_num, 6, refs_str, value=refs_str, kind="text", v_state="value" if refs_str else "empty"),
                ))
                f_rnums.append(r_num)
        return _with_meta(
            base,
            headers=("Coord", "Formula", "Cached Value", "Value State", "Functions", "Precedents"),
            col_indices=(1, 2, 3, 4, 5, 6),
            row_numbers=tuple(f_rnums),
            rows=tuple(f_rows),
            header_row=None,
            mode="formula_dependency_dataset",
            status=interp_status,
        )

    # canonical_coordinates: coordinate-preserving canonical dataset (never forces relational schema)
    can_rows: list[tuple[CellInfo, ...]] = []
    can_rnums: list[int] = []
    # Include header row cells too if base had detected one, since canonical coordinates preserve all rows
    raw_ds = (
        session.collect_region_dataset(
            sheet,
            region=region,
            header_row=-1,  # sentinel so no row is consumed as header
            row_budget=row_budget,
            include_formulas=True,
            cancel_event=cancel_event,
        )
        if base.header_row is not None
        else base
    )
    for r_idx, row_cells in enumerate(raw_ds.rows):
        if cancel_event and cancel_event.is_set():
            break
        for cell in row_cells:
            if cell.value_state == "empty" and cell.formula is None:
                continue
            can_rows.append((
                _mk_cell(cell.row, 1, str(cell.row), value=cell.row, kind="number"),
                _mk_cell(cell.row, 2, str(cell.col), value=cell.col, kind="number"),
                _mk_cell(cell.row, 3, cell.coord, value=cell.coord, kind="text"),
                _mk_cell(cell.row, 4, cell.raw_value or "", value=cell.raw_value, kind="text", v_state="value" if cell.raw_value is not None else "empty"),
                _mk_cell(cell.row, 5, cell.display, value=cell.value, raw=cell.raw_value, kind=cell.kind, v_state=cell.value_state),
                _mk_cell(cell.row, 6, cell.kind, value=cell.kind, kind="text"),
                _mk_cell(cell.row, 7, cell.value_state, value=cell.value_state, kind="text"),
                _mk_cell(cell.row, 8, cell.formula or "", value=cell.formula, kind="text", v_state="value" if cell.formula else "empty"),
                _mk_cell(cell.row, 9, cell.number_format, value=cell.number_format, kind="text", v_state="value" if cell.number_format else "empty"),
            ))
            can_rnums.append(cell.row)
    return _with_meta(
        raw_ds,
        headers=("Row", "Col", "Coord", "Raw Value", "Display Value", "Data Type", "Value State", "Formula", "Number Format"),
        col_indices=(1, 2, 3, 4, 5, 6, 7, 8, 9),
        row_numbers=tuple(can_rnums),
        rows=tuple(can_rows),
        header_row=None,
        mode="canonical_coordinates",
        status=interp_status,
    )
