"""Non-destructive, reproducible Data Transformation pipeline with undo/redo and provenance."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import threading
from typing import Any
import uuid

from src.security import AuditError

from .interpretation import project_region
from .models import CellInfo, RegionInfo, SheetSummary
from .relational import _norm_key_token, analyze_join_pair
from .session import RegionDataset, WorkbookSession, cell_coord, col_letter, format_cell_display
from .working_view import (
    ColumnFilterSpec,
    WorkingViewState,
    _cell_numeric_val,
    matches_column_filter,
)

MAX_FULL_TRANSFORM_ROWS = 1_000_000
MAX_JOIN_OUTPUT_ROWS = 250_000


@dataclass(frozen=True, slots=True)
class TransformStep:
    """Single declarative, non-executable transformation step."""

    step_id: str
    op: str
    params: dict[str, Any]
    enabled: bool = True

    @staticmethod
    def create(op: str, **params: Any) -> "TransformStep":
        return TransformStep(step_id=uuid.uuid4().hex[:8], op=op, params=dict(params), enabled=True)


@dataclass(slots=True)
class TransformPlan:
    """Ordered non-destructive transformation plan preserving source identity and projection."""

    sheet_name: str
    region: RegionInfo | None = None
    projection_mode: str = "typed_table"
    header_row_override: int | None = None
    steps: list[TransformStep] = field(default_factory=list)
    use_original_view: bool = False

    def clone(self) -> "TransformPlan":
        return TransformPlan(
            sheet_name=self.sheet_name,
            region=self.region,
            projection_mode=self.projection_mode,
            header_row_override=self.header_row_override,
            steps=[TransformStep(s.step_id, s.op, dict(s.params), s.enabled) for s in self.steps],
            use_original_view=self.use_original_view,
        )


class TransformHistory:
    """Undo/Redo/Reset stack over TransformPlan snapshots."""

    def __init__(self, initial: TransformPlan) -> None:
        self._base = initial.clone()
        self._stack: list[TransformPlan] = [initial.clone()]
        self._idx = 0

    @property
    def current(self) -> TransformPlan:
        return self._stack[self._idx].clone()

    def can_undo(self) -> bool:
        return self._idx > 0

    def can_redo(self) -> bool:
        return self._idx < len(self._stack) - 1

    def push(self, plan: TransformPlan) -> TransformPlan:
        self._stack = self._stack[: self._idx + 1]
        self._stack.append(plan.clone())
        self._idx = len(self._stack) - 1
        return self.current

    def undo(self) -> TransformPlan:
        if self.can_undo():
            self._idx -= 1
        return self.current

    def redo(self) -> TransformPlan:
        if self.can_redo():
            self._idx += 1
        return self.current

    def reset(self) -> TransformPlan:
        base = self._base.clone()
        base.steps.clear()
        base.use_original_view = False
        return self.push(base)


@dataclass(frozen=True, slots=True)
class TransformExecutionResult:
    """Paginated or full evaluated transformation result with provenance and validation telemetry."""

    sheet_name: str
    region_name: str
    projection_mode: str
    headers: tuple[str, ...]
    rows: tuple[tuple[CellInfo, ...], ...]
    source_row_numbers: tuple[int | None, ...]
    original_row_count: int
    result_row_count: int
    excluded_by_filters: int
    duplicates_removed: int
    conversion_failures: int
    join_warning: str
    affected_columns: tuple[str, ...]
    coverage_status: str
    scope_truncated: bool
    step_summaries: tuple[str, ...]
    page_index: int
    page_size: int
    total_pages: int
    column_ids: tuple[str, ...] = ()
    header_row: int | None = None


def _mk_val_cell(row: int, col: int, disp: str, val: Any, kind: str, v_state: str, orig: CellInfo | None = None) -> CellInfo:
    return CellInfo(
        row=orig.row if orig else row,
        col=orig.col if orig else col,
        coord=orig.coord if orig else cell_coord(row, col),
        display=disp,
        value=val,
        raw_value=(
            orig.raw_value if orig and v_state == "conversion_failed"
            else str(val) if val is not None else None
        ),
        formula=orig.formula if orig else None,
        has_cached_value=orig.has_cached_value if orig else True,
        kind=kind,
        value_state=v_state,
        style_id=orig.style_id if orig else None,
        number_format=orig.number_format if orig else "",
    )


def _cast_cell(cell: CellInfo, target_type: str) -> tuple[CellInfo, bool]:
    if cell.value_state in ("empty", "empty_string", "placeholder_text", "missing_formula_cache"):
        return cell, False
    raw = (cell.raw_value if cell.raw_value is not None else cell.display).strip()
    if target_type == "text":
        return _mk_val_cell(cell.row, cell.col, cell.display, cell.display, "text", "value" if cell.display else "empty_string", cell), False
    if target_type == "integer":
        try:
            if isinstance(cell.value, bool):
                iv = int(cell.value)
            else:
                d = Decimal(raw.replace(",", ""))
                if not d.is_finite() or d.adjusted() > 308 or d != d.to_integral_value():
                    raise ValueError("non-integer")
                iv = int(d)
            vs = "numeric_zero" if iv == 0 else "value"
            return _mk_val_cell(cell.row, cell.col, str(iv), iv, "number", vs, cell), False
        except (InvalidOperation, ValueError):
            return _mk_val_cell(cell.row, cell.col, cell.display, cell.value, cell.kind, "conversion_failed", cell), True
    if target_type == "decimal":
        try:
            d = Decimal(raw.replace(",", "").rstrip("%"))
            if not d.is_finite() or abs(d.adjusted()) > 324:
                raise ValueError("Invalid decimal")
            vs = "numeric_zero" if d == 0 else "value"
            return _mk_val_cell(cell.row, cell.col, format_cell_display("number", d, str(d)), d, "number", vs, cell), False
        except (InvalidOperation, ValueError):
            return _mk_val_cell(cell.row, cell.col, cell.display, cell.value, cell.kind, "conversion_failed", cell), True
    if target_type == "boolean":
        low = raw.casefold()
        if low in ("1", "true", "yes", "evet"):
            return _mk_val_cell(cell.row, cell.col, "TRUE", True, "boolean", "value", cell), False
        if low in ("0", "false", "no", "hayır"):
            return _mk_val_cell(cell.row, cell.col, "FALSE", False, "boolean", "value", cell), False
        return _mk_val_cell(cell.row, cell.col, cell.display, cell.value, cell.kind, "conversion_failed", cell), True
    if target_type == "date":
        if isinstance(cell.value, (date, datetime)):
            iso = cell.value.strftime("%Y-%m-%d")
            return _mk_val_cell(cell.row, cell.col, iso, cell.value, "date", "value", cell), False
        for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y"):
            try:
                dt = datetime.strptime(raw[:10], fmt).date()
                return _mk_val_cell(cell.row, cell.col, dt.isoformat(), dt, "date", "value", cell), False
            except ValueError:
                continue
        return _mk_val_cell(cell.row, cell.col, cell.display, cell.value, cell.kind, "conversion_failed", cell), True
    return cell, False


def _group_token(cell: CellInfo) -> str:
    if cell.kind == "text":
        return f"text:{cell.value_state}:{cell.value if cell.value is not None else cell.display}"
    return _norm_key_token(cell) or f"{cell.value_state}:{cell.display}"


def _sort_key_multi(row: list[CellInfo], col_specs: list[tuple[int, bool]]) -> tuple[Any, ...]:
    # Build deterministic sortable tuple for multi-column sorting (missing always last)
    keys: list[Any] = []
    for ci, asc in col_specs:
        c = row[ci]
        if c.value_state in ("empty", "empty_string", "placeholder_text", "missing_formula_cache"):
            keys.append((3, 0, 0))
            continue
        nv = _cell_numeric_val(c)
        if nv is not None:
            keys.append((0, 0, nv if asc else -nv))
            continue
        txt = c.display.casefold()
        if asc:
            keys.append((0, 1, txt))
        else:
            keys.append((0, 1, tuple(-ord(ch) for ch in txt) + (1,)))
    return tuple(keys)


def execute_transform_plan(
    session: WorkbookSession,
    sheet: SheetSummary,
    plan: TransformPlan,
    *,
    page_index: int = 0,
    page_size: int = 500,
    row_budget: int = 25_000,
    full_scope: bool = False,
    materialize_all: bool = False,
    cancel_event: threading.Event | None = None,
) -> TransformExecutionResult:
    """One committed result per session. Pagination never changes the query."""
    session.verify_source_unchanged()
    session._check_cancel(cancel_event)
    key = (sheet.index, repr(plan), full_scope, row_budget, repr(session.interpretation_overrides),
           repr(session.semantic_role_overrides), repr(session.manual_regions))
    cached = session._plan_cache
    if cached and cached[0] == key:
        result = cached[1]
    else:
        result = _materialize(session, sheet, plan, full_scope=full_scope,
                              row_budget=row_budget, cancel_event=cancel_event)
        session._check_cancel(cancel_event)
        session.verify_source_unchanged()
        estimate = sum(32 + len(row) * 256 for row in result.rows)
        if estimate <= session.resources.config.ram_budget_mb * (1 << 18):
            session._plan_cache = (key, result)
    if materialize_all:
        return replace(result, page_size=page_size)
    pages = max(1, (result.result_row_count + page_size - 1) // page_size)
    index = min(max(page_index, 0), pages - 1)
    page = slice(index * page_size, (index + 1) * page_size)
    return replace(result, rows=result.rows[page], source_row_numbers=result.source_row_numbers[page],
                   page_size=page_size, page_index=index, total_pages=pages)


def plan_dataset(session, sheet, plan, full_scope, cancel_event):
    """Keep the committed plan and physical row identities when profiling the result."""
    result = execute_transform_plan(session, sheet, plan, full_scope=full_scope,
                                    materialize_all=True, cancel_event=cancel_event)
    reg = plan.region
    return RegionDataset(
        workbook_sha=session.overview.sha256_prefix, file_name=session.path.name,
        sheet_name=sheet.name, region_id=reg.region_id if reg else "__sheet__",
        region_name=result.region_name, cell_range=reg.cell_range if reg else sheet.declared_dimension or "",
        headers=result.headers, col_indices=tuple(range(1, len(result.headers)+1)),
        row_numbers=result.source_row_numbers, rows=result.rows, header_row=result.header_row,
        detected_kind="transformed", projection_mode=result.projection_mode, interpretation_status="transformed",
        inspected_rows=result.result_row_count, total_rows_estimate=result.result_row_count,
        coverage_status=result.coverage_status, scope_truncated=result.scope_truncated,
        value_state_counts=dict(Counter(c.value_state for row in result.rows for c in row)),
    )


def _materialize(session, sheet, plan, *, row_budget, full_scope, cancel_event):
    """Execute an ordered non-destructive TransformPlan over a projected RegionDataset."""
    def checkpoint() -> None:
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)

    checkpoint()
    if plan.sheet_name != sheet.name:
        raise ValueError("Transformation belongs to a different sheet.")
    eff_budget = MAX_FULL_TRANSFORM_ROWS if full_scope else row_budget
    hdr_step = next((s for s in plan.steps if s.enabled and s.op == "select_header"), None)
    eff_hdr = hdr_step.params.get("header_row") if hdr_step else plan.header_row_override

    ds = project_region(
        session,
        sheet,
        region=plan.region,
        projection_mode=plan.projection_mode,
        header_row_override=eff_hdr,
        row_budget=eff_budget,
        cancel_event=cancel_event,
    )

    headers = list(ds.headers)
    # Coordinates remain stable when a visible field is moved or renamed.
    column_ids = [f"{sheet.alias}/{ds.region_id}/{ds.projection_mode}/{ci}" for ci in ds.col_indices]
    rows: list[list[CellInfo]] = [list(r) for r in ds.rows]
    src_rows: list[int | None] = list(ds.row_numbers)
    orig_count = len(rows)
    scope_truncated = ds.scope_truncated or ds.coverage_status != "exact"
    excluded_filters = 0
    dups_removed = 0
    conv_failures = 0
    join_warnings: list[str] = []
    affected_cols: list[str] = []
    summaries: list[str] = []

    if not plan.use_original_view:
        for step in plan.steps:
            checkpoint()
            if not step.enabled or step.op == "select_header":
                continue

            if step.op == "filter":
                col_name = str(step.params.get("column", ""))
                if col_name not in headers:
                    continue
                ci = headers.index(col_name)
                fspec = ColumnFilterSpec(
                    col_index=ci + 1,
                    text_query=str(step.params.get("text_query", "")),
                    numeric_expr=str(step.params.get("numeric_expr", "")),
                    date_from=str(step.params.get("date_from", "")),
                    date_to=str(step.params.get("date_to", "")),
                    allowed_states=frozenset(step.params["allowed_states"]) if step.params.get("allowed_states") is not None else None,
                    allowed_values=frozenset(step.params["allowed_values"]) if step.params.get("allowed_values") is not None else None,
                )
                new_rows: list[list[CellInfo]] = []
                new_src: list[int | None] = []
                for r_i, row in enumerate(rows):
                    checkpoint()
                    if matches_column_filter(row[ci], fspec):
                        new_rows.append(row)
                        new_src.append(src_rows[r_i])
                    else:
                        excluded_filters += 1
                rows, src_rows = new_rows, new_src
                affected_cols.append(col_name)
                summaries.append(f"Filter {col_name} -> {len(rows):,} rows")

            elif step.op == "sort":
                specs_raw = step.params.get("specs") or []
                col_specs = [(headers.index(c), bool(asc)) for c, asc in specs_raw if c in headers]
                if col_specs:
                    paired = sorted(zip(rows, src_rows), key=lambda pair: _sort_key_multi(pair[0], col_specs))
                    rows = [p[0] for p in paired]
                    src_rows = [p[1] for p in paired]
                    cols_s = ", ".join(f"{headers[i]} {'ASC' if a else 'DESC'}" for i, a in col_specs)
                    affected_cols.extend(headers[i] for i, _ in col_specs)
                    summaries.append(f"Sort ({cols_s})")

            elif step.op == "select_columns":
                keep = [c for c in (step.params.get("columns") or []) if c in headers]
                if keep:
                    idxs = [headers.index(c) for c in keep]
                    headers = [headers[i] for i in idxs]
                    column_ids = [column_ids[i] for i in idxs]
                    rows = [[r[i] for i in idxs] for r in rows]
                    affected_cols.extend(keep)
                    summaries.append(f"Select {len(keep)} column(s)")

            elif step.op == "rename_columns":
                mapping = step.params.get("mapping") or {}
                used: set[str] = set()
                new_hdrs: list[str] = []
                for h in headers:
                    nh = str(mapping.get(h, h)).strip() or h
                    base = nh
                    k = 2
                    while nh in used:
                        nh = f"{base}_{k}"
                        k += 1
                    used.add(nh)
                    if nh != h:
                        affected_cols.append(nh)
                    new_hdrs.append(nh)
                headers = new_hdrs
                summaries.append("Rename columns")

            elif step.op == "cast_type":
                col_name = str(step.params.get("column", ""))
                tgt = str(step.params.get("target_type", "text"))
                if col_name in headers:
                    ci = headers.index(col_name)
                    for row in rows:
                        checkpoint()
                        new_c, failed = _cast_cell(row[ci], tgt)
                        row[ci] = new_c
                        if failed:
                            conv_failures += 1
                    affected_cols.append(col_name)
                    summaries.append(f"Cast {col_name} -> {tgt}")

            elif step.op == "normalize_whitespace":
                cols_req = step.params.get("columns") or list(headers)
                trim = bool(step.params.get("trim", True))
                collapse = bool(step.params.get("collapse", True))
                idxs = [headers.index(c) for c in cols_req if c in headers]
                for row in rows:
                    checkpoint()
                    for ci in idxs:
                        c = row[ci]
                        if c.kind == "text" and c.display:
                            txt = c.display.strip() if trim else c.display
                            if collapse:
                                txt = " ".join(txt.split())
                            row[ci] = _mk_val_cell(c.row, c.col, txt, txt, "text", "value" if txt else "empty_string", c)
                affected_cols.extend(headers[i] for i in idxs)
                summaries.append(f"Normalize whitespace ({len(idxs)} col)")

            elif step.op == "map_placeholders":
                cols_req = step.params.get("columns") or list(headers)
                placeholders = {str(p).strip().casefold() for p in (step.params.get("placeholders") or ["-", "--", "n/a", "na", "tbd"])}
                repl = str(step.params.get("replacement", ""))
                idxs = [headers.index(c) for c in cols_req if c in headers]
                for row in rows:
                    checkpoint()
                    for ci in idxs:
                        c = row[ci]
                        if c.display.strip().casefold() in placeholders:
                            vs = "empty" if repl == "" else "value"
                            row[ci] = _mk_val_cell(c.row, c.col, repl, repl or None, "empty" if repl == "" else "text", vs, c)
                affected_cols.extend(headers[i] for i in idxs)
                summaries.append("Map placeholders")

            elif step.op == "deduplicate":
                subset = [c for c in (step.params.get("columns") or headers) if c in headers]
                idxs = [headers.index(c) for c in subset] if subset else list(range(len(headers)))
                seen_keys: set[tuple[str, ...]] = set()
                new_rows = []
                new_src = []
                for r_i, row in enumerate(rows):
                    checkpoint()
                    key = tuple(_group_token(row[ci]) for ci in idxs)
                    if key in seen_keys:
                        dups_removed += 1
                    else:
                        seen_keys.add(key)
                        new_rows.append(row)
                        new_src.append(src_rows[r_i])
                rows, src_rows = new_rows, new_src
                affected_cols.extend(subset)
                summaries.append(f"Deduplicate (-{dups_removed:,} rows)")

            elif step.op == "group_by":
                grp_cols = [c for c in (step.params.get("group_cols") or []) if c in headers]
                aggs = step.params.get("aggs") or []  # list of (col_name, func, alias)
                if not aggs:
                    aggs = [(headers[0], "count", "row_count")]
                g_idxs = [headers.index(c) for c in grp_cols]
                column_ids = [column_ids[i] for i in g_idxs] + [f"{step.step_id}/agg/{j}" for j in range(len(aggs))]
                groups: dict[tuple[str, ...], list[list[CellInfo]]] = defaultdict(list)
                for row in rows:
                    checkpoint()
                    gk = tuple(_group_token(row[gi]) for gi in g_idxs)
                    groups[gk].append(row)

                new_headers = list(grp_cols) + [alias or f"{fn}_{col}" for col, fn, alias in aggs]
                new_rows = []
                new_src = []
                for r_out_idx, (gk, g_rows) in enumerate(groups.items(), start=1):
                    checkpoint()
                    out_cells = [
                        g_rows[0][g_idxs[j]]
                        for j in range(len(grp_cols))
                    ]
                    for a_idx, (col_n, fn, _) in enumerate(aggs):
                        col_pos = len(grp_cols) + a_idx + 1
                        if col_n not in headers:
                            out_cells.append(_mk_val_cell(r_out_idx, col_pos, "0", 0, "number", "numeric_zero"))
                            continue
                        ci = headers.index(col_n)
                        if fn == "count":
                            v = len(g_rows)
                            out_cells.append(_mk_val_cell(r_out_idx, col_pos, str(v), v, "number", "numeric_zero" if v == 0 else "value"))
                        elif fn == "distinct_count":
                            v = len({r[ci].display for r in g_rows if r[ci].value_state not in ("empty", "empty_string")})
                            out_cells.append(_mk_val_cell(r_out_idx, col_pos, str(v), v, "number", "numeric_zero" if v == 0 else "value"))
                        else:
                            nums = [x for r in g_rows if (x := _cell_numeric_val(r[ci])) is not None]
                            if not nums:
                                out_cells.append(_mk_val_cell(r_out_idx, col_pos, "", None, "empty", "empty"))
                            else:
                                val = (
                                    sum(nums) if fn == "sum"
                                    else min(nums) if fn == "min"
                                    else max(nums) if fn == "max"
                                    else (sum(nums) / len(nums))
                                )
                                disp = format_cell_display("number", val)
                                out_cells.append(_mk_val_cell(r_out_idx, col_pos, disp, val, "number", "numeric_zero" if val == 0 else "value"))
                    new_rows.append(out_cells)
                    new_src.append(None)
                headers = new_headers
                rows, src_rows = new_rows, new_src
                affected_cols.extend(new_headers)
                summaries.append(f"Group By ({', '.join(grp_cols) or 'All'}) -> {len(rows):,} rows")

            elif step.op == "join":
                r_sheet_name = str(step.params.get("right_sheet", ""))
                r_reg_id = step.params.get("right_region_id")
                l_col = str(step.params.get("left_col", ""))
                r_col = str(step.params.get("right_col", ""))
                how = str(step.params.get("how", "left"))
                r_sh = session.get_sheet(r_sheet_name)
                if how not in ("left", "inner"):
                    raise ValueError("Choose a left or inner join.")
                if not r_sh or not r_sh.accessible or l_col not in headers:
                    raise ValueError("Unavailable join input or key.")
                r_reg = next((rg for rg in r_sh.regions if rg.region_id == r_reg_id), None) if r_reg_id else None
                if r_reg_id and not r_reg:
                    raise ValueError("Join region is no longer available.")
                right_ds = project_region(
                    session, r_sh, region=r_reg, projection_mode="typed_table",
                    row_budget=eff_budget, cancel_event=cancel_event,
                )
                if right_ds.scope_truncated or right_ds.coverage_status != "exact":
                    scope_truncated = True
                    join_warnings.append(f"Right input {r_sh.name}: inspected {len(right_ds.rows):,} data rows (bounded).")
                if r_col not in right_ds.headers:
                    raise ValueError("Right join key is unavailable.")
                l_ci = headers.index(l_col)
                r_ci = right_ds.headers.index(r_col)
                # Pre-flight multiplicity check
                left_ds_proxy = RegionDataset(
                    workbook_sha=ds.workbook_sha, file_name=ds.file_name, sheet_name=ds.sheet_name,
                    region_id=ds.region_id, region_name=ds.region_name, cell_range=ds.cell_range,
                    headers=tuple(headers), col_indices=tuple(range(1, len(headers) + 1)),
                    row_numbers=tuple(range(1, len(rows) + 1)), rows=tuple(tuple(r) for r in rows),
                    header_row=ds.header_row, detected_kind=ds.detected_kind,
                    projection_mode=ds.projection_mode, interpretation_status=ds.interpretation_status,
                    inspected_rows=len(rows), total_rows_estimate=len(rows),
                    coverage_status=ds.coverage_status, scope_truncated=scope_truncated,
                )
                j_stats = analyze_join_pair(left_ds_proxy, l_ci, right_ds, r_ci)
                if j_stats["large_join_warning"] or j_stats["cardinality"] == "many_to_many":
                    join_warnings.append(
                        f"Join {l_col}={r_col} ({j_stats['cardinality']}, est. {j_stats['estimated_join_rows']:,} rows, {j_stats['multiplication_factor']}x)"
                    )
                r_index: dict[str, list[tuple[CellInfo, ...]]] = defaultdict(list)
                for rr in right_ds.rows:
                    checkpoint()
                    rk = _norm_key_token(rr[r_ci])
                    if rk is not None:
                        r_index[rk].append(rr)
                r_extra_cols = [i for i in range(len(right_ds.headers)) if i != r_ci]
                used_h = set(headers)
                r_names: list[str] = []
                for i in r_extra_cols:
                    nm = right_ds.headers[i]
                    if nm in used_h:
                        nm = f"{r_sh.name}_{nm}"
                    used_h.add(nm)
                    r_names.append(nm)
                new_headers = list(headers) + r_names
                column_ids.extend(
                    f"{step.step_id}/{r_sh.alias}/{right_ds.region_id}/{right_ds.col_indices[i]}"
                    for i in r_extra_cols
                )
                new_rows = []
                new_src = []
                for r_i, l_row in enumerate(rows):
                    checkpoint()
                    lk = _norm_key_token(l_row[l_ci])
                    matches = r_index.get(lk, ()) if lk is not None else ()
                    if not matches and how == "inner":
                        continue
                    for mr in matches or (None,):
                        if len(new_rows) == MAX_JOIN_OUTPUT_ROWS:
                            scope_truncated = True
                            join_warnings.append(f"Join output capped at {MAX_JOIN_OUTPUT_ROWS:,} rows.")
                            break
                        extra = [mr[i] for i in r_extra_cols] if mr is not None else [
                            _mk_val_cell(r_i + 1, len(headers) + k + 1, "", None, "empty", "empty")
                            for k in range(len(r_extra_cols))
                        ]
                        new_rows.append(list(l_row) + extra)
                        new_src.append(src_rows[r_i])
                    else:
                        continue
                    break
                headers = new_headers
                rows, src_rows = new_rows, new_src
                affected_cols.extend([l_col] + r_names)
                summaries.append(
                    f"Join {r_sh.name} ({how}, {j_stats['cardinality']}) "
                    f"unmatched rows L/R {j_stats['unmatched_rows']}/{j_stats['right_unmatched_rows']}, "
                    f"distinct non-null keys {j_stats['unmatched_distinct']}/{j_stats['right_unmatched_distinct']}; "
                    f"{len(right_ds.rows)} right rows ({right_ds.coverage_status}), {len(rows)} output rows"
                )

            elif step.op == "unpivot":
                id_cols = [c for c in (step.params.get("id_cols") or []) if c in headers]
                val_cols = [c for c in (step.params.get("value_cols") or [h for h in headers if h not in id_cols]) if c in headers]
                var_name = str(step.params.get("var_name", "Attribute"))
                val_name = str(step.params.get("val_name", "Value"))
                if val_cols:
                    id_idxs = [headers.index(c) for c in id_cols]
                    val_idxs = [headers.index(c) for c in val_cols]
                    new_headers = list(id_cols) + [var_name, val_name]
                    column_ids = [column_ids[i] for i in id_idxs] + [f"{step.step_id}/attribute", f"{step.step_id}/value"]
                    new_rows = []
                    new_src = []
                    for r_i, row in enumerate(rows):
                        checkpoint()
                        id_part = [row[ii] for ii in id_idxs]
                        for vi in val_idxs:
                            vc = row[vi]
                            attr_cell = _mk_val_cell(vc.row, len(id_cols) + 1, headers[vi], headers[vi], "text", "value")
                            new_rows.append(id_part + [attr_cell, vc])
                            new_src.append(src_rows[r_i])
                    headers = new_headers
                    rows, src_rows = new_rows, new_src
                    summaries.append(f"Unpivot {len(val_cols)} col(s) -> {len(rows):,} rows")

            elif step.op == "pivot":
                idx_col = str(step.params.get("index_col", ""))
                piv_col = str(step.params.get("pivot_col", ""))
                val_col = str(step.params.get("value_col", ""))
                agg = str(step.params.get("agg", "sum"))
                if idx_col in headers and piv_col in headers and val_col in headers:
                    ii, pi, vi = headers.index(idx_col), headers.index(piv_col), headers.index(val_col)
                    piv_vals = sorted({r[pi].display for r in rows if r[pi].display})
                    if len(piv_vals) > 40:
                        scope_truncated = True
                        piv_vals = piv_vals[:40]
                    grid: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
                    cnt_grid: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
                    for row in rows:
                        checkpoint()
                        ik = row[ii].display
                        pk = row[pi].display
                        if not pk or pk not in piv_vals:
                            continue
                        cnt_grid[ik][pk] += 1
                        nv = _cell_numeric_val(row[vi])
                        if nv is not None:
                            grid[ik][pk].append(nv)
                    new_headers = [idx_col] + piv_vals
                    column_ids = [column_ids[ii]] + [f"{step.step_id}/pivot/{v}" for v in piv_vals]
                    new_rows = []
                    new_src = []
                    for r_out_i, ik in enumerate(sorted(cnt_grid.keys()), start=1):
                        r_cells = [_mk_val_cell(r_out_i, 1, ik, ik, "text", "value" if ik else "empty")]
                        for p_i, pk in enumerate(piv_vals, start=2):
                            if agg == "count":
                                cnt = cnt_grid[ik].get(pk, 0)
                                r_cells.append(_mk_val_cell(r_out_i, p_i, str(cnt), cnt, "number", "numeric_zero" if cnt == 0 else "value"))
                            else:
                                nums = grid[ik].get(pk, [])
                                if not nums:
                                    r_cells.append(_mk_val_cell(r_out_i, p_i, "", None, "empty", "empty"))
                                else:
                                    v = sum(nums) if agg == "sum" else min(nums) if agg == "min" else max(nums) if agg == "max" else (sum(nums) / len(nums))
                                    r_cells.append(_mk_val_cell(r_out_i, p_i, format_cell_display("number", v), v, "number", "numeric_zero" if v == 0 else "value"))
                        new_rows.append(r_cells)
                        new_src.append(None)
                    headers = new_headers
                    rows, src_rows = new_rows, new_src
                    summaries.append(f"Pivot {idx_col} x {piv_col} ({len(piv_vals)} cols)")

    checkpoint()
    total_res = len(rows)
    page_rows = tuple(tuple(r) for r in rows)
    page_src = tuple(src_rows)
    p_idx, page_size, total_pages = 0, 500, 1

    return TransformExecutionResult(
        sheet_name=sheet.name,
        region_name=ds.region_name,
        projection_mode=ds.projection_mode,
        headers=tuple(headers),
        column_ids=tuple(column_ids),
        header_row=ds.header_row,
        rows=page_rows,
        source_row_numbers=page_src,
        original_row_count=orig_count,
        result_row_count=total_res,
        excluded_by_filters=excluded_filters,
        duplicates_removed=dups_removed,
        conversion_failures=conv_failures,
        join_warning="; ".join(join_warnings),
        affected_columns=tuple(dict.fromkeys(affected_cols)),
        coverage_status="leading_region" if scope_truncated else ds.coverage_status,
        scope_truncated=scope_truncated,
        step_summaries=tuple(summaries),
        page_index=p_idx,
        page_size=page_size,
        total_pages=total_pages,
    )


def transform_plan_from_working_view(wv_state: WorkingViewState, sheet: SheetSummary) -> TransformPlan:
    """Convert an Explorer WorkingViewState into a reproducible Data Studio TransformPlan."""
    plan = TransformPlan(
        sheet_name=sheet.name,
        region=wv_state.region,
        projection_mode="typed_table",
        use_original_view=wv_state.use_original_view,
    )
    ds_cols = (
        wv_state.region.headers
        if (wv_state.region and wv_state.region.headers)
        else tuple(cp.header for cp in sheet.columns)
    )
    first_c = wv_state.region.first_col if wv_state.region else 1

    def _col_label(ex_col: int) -> str:
        idx = ex_col - first_c
        if 0 <= idx < len(ds_cols) and ds_cols[idx]:
            return ds_cols[idx]
        return f"col_{col_letter(ex_col)}"

    for ex_col, fspec in wv_state.filters.items():
        if fspec.is_active():
            plan.steps.append(
                TransformStep.create(
                    "filter",
                    column=_col_label(ex_col),
                    text_query=fspec.text_query,
                    numeric_expr=fspec.numeric_expr,
                    date_from=fspec.date_from,
                    date_to=fspec.date_to,
                    allowed_states=sorted(fspec.allowed_states) if fspec.allowed_states is not None else None,
                    allowed_values=sorted(fspec.allowed_values) if fspec.allowed_values is not None else None,
                )
            )
    if wv_state.sort is not None:
        plan.steps.append(
            TransformStep.create(
                "sort",
                specs=[(_col_label(wv_state.sort.col_index), wv_state.sort.ascending)],
            )
        )
    if wv_state.hidden_cols and ds_cols:
        kept = [
            ds_cols[i]
            for i in range(len(ds_cols))
            if (first_c + i) not in wv_state.hidden_cols
        ]
        if kept:
            plan.steps.append(TransformStep.create("select_columns", columns=kept))
    return plan
