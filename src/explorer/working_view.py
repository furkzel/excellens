"""Non-destructive Explorer Working View engine: bounded streaming filters, typed sort, and column hiding."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import json
import tempfile
from decimal import Decimal
import re
import threading
from typing import Any

from src.extractor import MAX_COL, MAX_ROW, coord, hidden, integer, q
from src.security import AuditError

from .models import CellInfo, RegionInfo, SheetPage, SheetSummary
from .session import (
    DEFAULT_PAGE_SIZE,
    MAX_PREVIEW_COLS,
    WorkbookSession,
    cell_coord,
    classify_value_state,
    col_letter,
    format_cell_display,
)

WORKING_VIEW_ROW_BUDGET = 25_000
MAX_DISTINCT_SAMPLE = 200

_ALL_STATES: tuple[str, ...] = (
    "value",
    "numeric_zero",
    "empty",
    "empty_string",
    "placeholder_text",
    "excel_error",
    "missing_formula_cache",
)

_NUM_OP_RE = re.compile(r"^\s*(<=|>=|!=|=|<|>)?\s*([+-]?\d+(?:\.\d+)?)\s*$")
_NUM_RANGE_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*\.\.\s*([+-]?\d+(?:\.\d+)?)\s*$")


@dataclass(frozen=True, slots=True)
class ColumnFilterSpec:
    """Filter predicate for a single Excel column index (1-based)."""

    col_index: int
    text_query: str = ""
    numeric_expr: str = ""
    date_from: str = ""
    date_to: str = ""
    allowed_states: frozenset[str] | None = None
    allowed_values: frozenset[str] | None = None  # empty string "" represents blank/empty display

    def is_active(self) -> bool:
        return bool(
            self.text_query.strip()
            or self.numeric_expr.strip()
            or self.date_from.strip()
            or self.date_to.strip()
            or (self.allowed_states is not None and len(self.allowed_states) < len(_ALL_STATES))
            or self.allowed_values is not None
        )


@dataclass(frozen=True, slots=True)
class SortSpec:
    """Column sort definition preserving original row coordinate tie-breaker."""

    col_index: int  # 1-based original Excel column index
    ascending: bool = True


@dataclass(slots=True)
class WorkingViewState:
    """Session-only non-destructive Explorer Working View configuration."""

    sheet_name: str
    region: RegionInfo | None = None
    filters: dict[int, ColumnFilterSpec] = field(default_factory=dict)
    sort: SortSpec | None = None
    hidden_cols: frozenset[int] = field(default_factory=frozenset)
    use_original_view: bool = False
    full_scope: bool = False

    def has_transforms(self) -> bool:
        if self.use_original_view:
            return False
        return bool(self.sort is not None or self.hidden_cols or any(f.is_active() for f in self.filters.values()))


@dataclass(slots=True)
class DistinctValuesSample:
    """Bounded distinct display values & value states observed in a column."""

    col_index: int
    values: tuple[str, ...]
    states: tuple[str, ...]
    truncated: bool = False
    inspected_rows: int = 0
    scope_truncated: bool = False


@dataclass(slots=True)
class WorkingViewPageResult:
    """Evaluated Working View page + scope telemetry without mutating shared WorkbookSession."""

    page: SheetPage
    visible_cols: tuple[int, ...]
    inspected_rows: int
    matched_rows: int
    scope_truncated: bool
    pinned_header_row: int | None


def _blank_cell(row_num: int, col_idx: int) -> CellInfo:
    return CellInfo(
        row=row_num,
        col=col_idx,
        coord=cell_coord(row_num, col_idx),
        display="",
        value=None,
        raw_value=None,
        formula=None,
        has_cached_value=True,
        kind="empty",
        value_state="empty",
    )


def _cell_numeric_val(cell: CellInfo) -> float | None:
    if cell.formula is not None and not cell.has_cached_value:
        return None
    if isinstance(cell.value, bool):
        return None
    if isinstance(cell.value, (int, float)):
        return float(cell.value)
    if cell.raw_value is not None:
        try:
            return float(cell.raw_value)
        except ValueError:
            pass
    if cell.kind in ("number", "percent", "currency") and cell.display:
        try:
            return float(cell.display.replace(",", "").rstrip("%"))
        except ValueError:
            return None
    return None


def _cell_date_iso(cell: CellInfo) -> str | None:
    if isinstance(cell.value, datetime):
        return cell.value.strftime("%Y-%m-%d")
    if isinstance(cell.value, date):
        return cell.value.strftime("%Y-%m-%d")
    if cell.kind in ("date_serial", "date_fictitious") and len(cell.display) >= 10:
        return cell.display[:10]
    return None


def _matches_numeric_expr(num: float | None, expr: str) -> bool:
    s = expr.strip()
    if not s:
        return True
    if num is None:
        return False
    rm = _NUM_RANGE_RE.match(s)
    if rm:
        lo, hi = float(rm.group(1)), float(rm.group(2))
        if lo > hi:
            lo, hi = hi, lo
        return lo <= num <= hi
    om = _NUM_OP_RE.match(s)
    if om:
        op, rhs_s = om.groups()
        rhs = float(rhs_s)
        op = op or "="
        if op == "=":
            return abs(num - rhs) <= 1e-12
        if op == "!=":
            return abs(num - rhs) > 1e-12
        if op == ">":
            return num > rhs
        if op == ">=":
            return num >= rhs
        if op == "<":
            return num < rhs
        if op == "<=":
            return num <= rhs
    return False


def matches_column_filter(cell: CellInfo, fspec: ColumnFilterSpec) -> bool:
    """Evaluate a single ColumnFilterSpec deterministically against a CellInfo."""
    if fspec.allowed_states is not None and cell.value_state not in fspec.allowed_states:
        return False
    if fspec.allowed_values is not None and cell.display not in fspec.allowed_values:
        return False
    q_txt = fspec.text_query.strip()
    if q_txt:
        if q_txt.startswith("="):
            if cell.display.casefold() != q_txt[1:].strip().casefold():
                return False
        else:
            if q_txt.casefold() not in cell.display.casefold():
                return False
    if fspec.numeric_expr.strip():
        if not _matches_numeric_expr(_cell_numeric_val(cell), fspec.numeric_expr):
            return False
    if fspec.date_from.strip() or fspec.date_to.strip():
        iso = _cell_date_iso(cell)
        if iso is None:
            return False
        if fspec.date_from.strip() and iso < fspec.date_from.strip():
            return False
        if fspec.date_to.strip() and iso > fspec.date_to.strip():
            return False
    return True


def _sort_key_for_cell(cell: CellInfo, ascending: bool) -> tuple[Any, ...]:
    """Deterministic typed comparator keeping true blanks/placeholders/missing cache last cleanly."""
    vs = cell.value_state
    if vs == "empty":
        return (4, 0, cell.row)
    if vs in ("empty_string", "placeholder_text", "missing_formula_cache"):
        txt = cell.display.casefold()
        return (3, txt, cell.row)
    if vs == "excel_error" or cell.kind == "error":
        return (2, cell.display.casefold(), cell.row)

    num = _cell_numeric_val(cell)
    if num is not None:
        return (0, 0, num if ascending else -num, cell.row)
    iso = _cell_date_iso(cell)
    if iso is not None:
        return (0, 1, iso, cell.row)
    if isinstance(cell.value, bool):
        return (1, int(cell.value) if ascending else -int(cell.value), cell.row)
    # Plain text: invert lexicographic weight cleanly when descending via wrapper below
    return (0, 2, cell.display.casefold(), cell.row)


def _sort_rows(rows: list[dict[int, CellInfo]], row_nums: list[int], sort_spec: SortSpec, cancel_event=None) -> list[int]:
    """Return sorted row_nums keeping missing/empty last and tie-breaking on original Excel row."""
    col_i = sort_spec.col_index
    asc = sort_spec.ascending

    present: list[tuple[tuple[Any, ...], int]] = []
    trailing: list[tuple[int, str, int]] = []

    for r_num in row_nums:
        if cancel_event is not None and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        row_map = rows[r_num]
        cell = row_map.get(col_i)
        if cell is None or cell.value_state == "empty":
            trailing.append((4, "", r_num))
            continue
        if cell.value_state in ("empty_string", "placeholder_text", "missing_formula_cache"):
            trailing.append((3, cell.display.casefold(), r_num))
            continue
        if cell.value_state == "excel_error" or cell.kind == "error":
            trailing.append((2, cell.display.casefold(), r_num))
            continue
        k = _sort_key_for_cell(cell, asc)
        present.append((k, r_num))

    if asc:
        present.sort(key=lambda item: (item[0][0], item[0][1], item[0][2], item[1]))
    else:
        # Reverse value order cleanly for descending while preserving original row tie-break
        def _desc_key(item: tuple[tuple[Any, ...], int]) -> tuple[Any, ...]:
            k, r_num = item
            group, sub = k[0], k[1]
            val = k[2]
            if group == 0 and sub == 0:  # numeric already negated when asc=False
                return (group, sub, val, r_num)
            if group == 1:
                return (group, val, r_num)
            # For text/dates, negate codepoints
            rev = tuple(-ord(ch) for ch in str(val)) + (1,)
            return (group, sub, rev, r_num)

        present.sort(key=_desc_key)

    trailing.sort(key=lambda item: (item[0], item[1], item[2]))
    return [r for _, r in present] + [r for _, _, r in trailing]


class _Spool:
    """Private delete-on-close sparse records. Only offsets and ordering live in RAM."""
    def __init__(self, session):
        cfg = session.resources.config
        if not cfg.allow_temp_disk_cache:
            raise AuditError("temp_storage", 5)
        store = session.resources._temp_store
        if store is None:
            raise AuditError("temp_storage", 5)
        self.root = store.session_dir
        import weakref
        self.store = store
        self.reserved = [0]
        self.stream = tempfile.TemporaryFile(dir=self.root)
        weakref.finalize(self, _Spool._release, self.stream, store, self.reserved)
        self.offsets = {}
        self.has_formulas = False
        self.lock = threading.Lock()

    @staticmethod
    def _release(stream, store, reserved):
        try:
            stream.close()
        finally:
            store.release_spool(reserved[0])

    def __contains__(self, row):
        return row in self.offsets

    def __setitem__(self, row, cells):
        if any(cell.formula is not None for cell in cells.values()):
            self.has_formulas = True
        records = [(c.col, c.display, type(c.value).__name__,
                    c.value // timedelta(microseconds=1) if isinstance(c.value, timedelta) else c.value, c.raw_value, c.formula,
                    c.has_cached_value, c.kind, c.value_state, c.style_id, c.number_format)
                   for c in cells.values()]
        data = json.dumps(records, default=str, ensure_ascii=False, separators=(",", ":")).encode()
        pos = self.stream.tell()
        self.store.reserve_spool(len(data), len(self.offsets) % 256 == 0)
        self.reserved[0] += len(data)
        self.offsets[row] = (pos, len(data))
        self.stream.write(data)

    def __getitem__(self, row):
        with self.lock:
            pos, size = self.offsets[row]
            self.stream.seek(pos)
            data = self.stream.read(size)
        result = {}
        for col, label, kind, val, raw, formula, cached, typ, state, style, fmt in json.loads(data):
            if kind == "Decimal":
                val = Decimal(val)
            elif kind == "datetime":
                val = datetime.fromisoformat(val)
            elif kind == "time":
                val = time.fromisoformat(val)
            elif kind == "timedelta":
                val = timedelta(microseconds=val)
            elif kind == "date":
                val = date.fromisoformat(val)
            result[col] = CellInfo(row, col, cell_coord(row, col), label, val, raw, formula,
                                   cached, typ, state, style, fmt)
        return result


class _OutputRows:
    def __init__(self, rows, numbers, cols, header):
        self.rows, self.numbers, self.cols, self.header = rows, numbers, cols, header

    def __len__(self):
        return len(self.numbers) - int(self.header in self.numbers)

    def __iter__(self):
        for number in self.numbers:
            if number != self.header:
                cells = self.rows[number]
                yield [cells.get(col) or _blank_cell(number, col) for col in self.cols]


def _stream_sheet_rows(
    session: WorkbookSession,
    sheet: SheetSummary,
    *,
    region: RegionInfo | None,
    include_formulas: bool,
    row_budget: int,
    cancel_event: threading.Event | None = None,
) -> tuple[dict[int, dict[int, CellInfo]], list[int], int, int, bool, int | None]:
    """Stream authorized visible cells within WORKING_VIEW_ROW_BUDGET into sparse row maps."""
    if not sheet.accessible or session.reader is None:
        raise AuditError("sheet_metadata", 2)

    min_row = region.first_row if region else 1
    max_row = region.last_row if region else MAX_ROW
    min_col = region.first_col if region else 1
    max_col_bound = region.last_col if region else MAX_COL

    rows_by_num = _Spool(session) if row_budget == MAX_ROW else {}
    row_order: list[int] = []
    obs_max_col = min_col
    scope_truncated = False

    sheet_snap = session.snapshot.get_sheet(sheet.name) if session.snapshot is not None else None
    if sheet_snap is not None and sheet_snap.accessible:
        shared_anchors: dict[str, str] = {}
        for row_num, row_cells in sheet_snap.iter_rows(min_row, max_row):
            if cancel_event and cancel_event.is_set():
                raise AuditError("cancelled", 130)
            if len(row_order) >= row_budget:
                scope_truncated = True
                break
            row_map: dict[int, CellInfo] = {}
            for sc in row_cells:
                if sc.col < min_col or sc.col > max_col_bound:
                    continue
                if row_budget != MAX_ROW and sc.col - min_col + 1 > MAX_PREVIEW_COLS:
                    scope_truncated = True
                    continue
                ci = session._snapshot_cell_to_cell_info(
                    sc, shared_anchors, include_formulas=include_formulas, no_cache_prefix=False
                )
                row_map[sc.col] = ci
                if sc.col > obs_max_col:
                    obs_max_col = sc.col
            if row_map:
                rows_by_num[row_num] = row_map
                row_order.append(row_num)
    else:
        with session.borrow_reader("interactive") as reader:
            target_sh = reader.sheets[sheet.index]
            hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}
            last_row_seen = 0
            tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
            shared_anchors = {}

            for path_nodes, elem in reader.spreadsheet(
                target_sh.part,
                "worksheet",
                retain=("sheetData/row",),
                conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
            ):
                if cancel_event and cancel_event.is_set():
                    raise AuditError("cancelled", 130)
                row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row_seen + 1
                if row_num is None or not last_row_seen < row_num <= MAX_ROW:
                    raise AuditError("row_order", 2)
                last_row_seen = row_num
                if row_num < min_row:
                    continue
                if row_num > max_row:
                    break
                if hidden(elem.attrib):
                    continue

                if len(row_order) >= row_budget:
                    scope_truncated = True
                    break

                ns = path_nodes[-1][1:].split("}", 1)[0]
                tags = tags_by_ns.get(ns)
                if tags is None:
                    tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
                    tags_by_ns[ns] = tags
                c_tag, f_tag, v_tag, is_tag = tags

                row_map = {}
                prev_col = 0
                for child in elem:
                    if child.tag != c_tag:
                        continue
                    loc = coord(child.get("r")) if "r" in child.attrib else (row_num, prev_col + 1)
                    if not loc or loc[0] != row_num or not prev_col < loc[1] <= MAX_COL:
                        raise AuditError("cell_order", 2)
                    prev_col = loc[1]
                    if prev_col in hidden_cols or prev_col < min_col or prev_col > max_col_bound:
                        continue
                    if row_budget != MAX_ROW and prev_col - min_col + 1 > MAX_PREVIEW_COLS:
                        scope_truncated = True
                        continue

                    style_id = integer(child.get("s"))
                    c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
                    has_formula = c_obj.formula is not None
                    has_cache = bool(c_obj.cached) if has_formula else True
                    if c_obj.kind == "blank" and not has_formula:
                        continue

                    if has_formula:
                        raw_f = str(c_obj.formula or "")
                        if c_obj.formula_kind == "shared" and c_obj.shared_index:
                            if raw_f:
                                shared_anchors[c_obj.shared_index] = raw_f
                            elif c_obj.shared_index in shared_anchors:
                                raw_f = f"{shared_anchors[c_obj.shared_index]}  [shared #{c_obj.shared_index}]"
                            else:
                                raw_f = f"[shared formula #{c_obj.shared_index}]"
                        formula_txt = session.resources.intern_text(
                            raw_f if (raw_f.startswith("=") or raw_f.startswith("[")) else ("=" + raw_f)
                        )
                        if not include_formulas and has_cache and c_obj.value is not None:
                            disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        elif has_cache and c_obj.value is not None:
                            disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        elif has_cache and c_obj.kind == "text":
                            disp = str(c_obj.value or "")
                        else:
                            disp = formula_txt if include_formulas else ""
                        kind = "error" if c_obj.kind == "error" else "formula"
                    else:
                        formula_txt = None
                        disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        kind = c_obj.kind

                    v_state = classify_value_state(c_obj.kind, c_obj.value, c_obj.raw_numeric, formula_txt, has_cache)
                    s_desc = session.style_map.get(style_id) if style_id is not None else None
                    row_map[prev_col] = CellInfo(
                        row=row_num,
                        col=prev_col,
                        coord=cell_coord(row_num, prev_col),
                        display=disp,
                        value=c_obj.value,
                        raw_value=c_obj.raw_numeric,
                        formula=formula_txt,
                        has_cached_value=has_cache,
                        kind=kind,
                        value_state=v_state,
                        style_id=style_id,
                        number_format=s_desc.format_code if s_desc else "",
                    )
                    if prev_col > obs_max_col:
                        obs_max_col = prev_col

                if row_map:
                    rows_by_num[row_num] = row_map
                    row_order.append(row_num)

    # Detect header row so Working View sorting/filtering keeps header row intact at top
    pinned_hdr: int | None = None
    if region and region.header_row is not None and region.header_row in rows_by_num:
        pinned_hdr = region.header_row
    elif row_order and len(row_order) >= 2:
        r0 = row_order[0]
        r0_cells = rows_by_num[r0].values()
        txt_cnt = sum(1 for c in r0_cells if c.kind == "text" and c.formula is None)
        if txt_cnt >= max(1, len(rows_by_num[r0]) // 2):
            pinned_hdr = r0

    return rows_by_num, row_order, min_col, obs_max_col, scope_truncated, pinned_hdr


def collect_distinct_values(
    session: WorkbookSession,
    sheet: SheetSummary,
    col_index: int,
    *,
    region: RegionInfo | None = None,
    row_budget: int = WORKING_VIEW_ROW_BUDGET,
    cancel_event: threading.Event | None = None,
) -> DistinctValuesSample:
    """Collect bounded distinct values and observed value states for a column's filter popover (cache-aware & cancellable)."""
    session.verify_source_unchanged()
    reg_id = (id(session), repr(region))
    cache_key = ("distinct", sheet.name, col_index, reg_id, int(row_budget))
    cached = session.resources.observation_cache.get(cache_key)
    if isinstance(cached, DistinctValuesSample):
        return cached

    rows_by_num, row_order, _, _, scope_trunc, pinned_hdr = _stream_sheet_rows(
        session,
        sheet,
        region=region,
        include_formulas=True,
        row_budget=row_budget,
        cancel_event=cancel_event,
    )
    vals: list[str] = []
    seen_vals: set[str] = set()
    states_seen: set[str] = set()
    truncated = False

    for r_num in row_order:
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        if r_num == pinned_hdr:
            continue
        cell = rows_by_num[r_num].get(col_index) or _blank_cell(r_num, col_index)
        states_seen.add(cell.value_state)
        if cell.display not in seen_vals:
            if len(vals) >= MAX_DISTINCT_SAMPLE:
                truncated = True
            else:
                seen_vals.add(cell.display)
                vals.append(cell.display)

    sample = DistinctValuesSample(
        col_index=col_index,
        values=tuple(sorted(vals, key=lambda s: (s == "", s.casefold()))),
        states=tuple(st for st in _ALL_STATES if st in states_seen),
        truncated=truncated,
        inspected_rows=len(row_order),
        scope_truncated=scope_trunc,
    )
    session.resources.observation_cache.put(cache_key, sample, 1024 + len(sample.values) * 48)
    return sample


def _order_matches(cache, key):
    if cache is None:
        return False
    old_key, result = cache
    if old_key == key:
        return True
    return (
        old_key[:3] == key[:3]
        and old_key[4] == key[4]
        and isinstance(result[0], _Spool)
        and getattr(result[0], "has_formulas", None) is False
    )

def _evaluate_rows(session, sheet, state, *, include_formulas, row_budget, cancel_event):
    import copy
    state = copy.deepcopy(state)
    if state.full_scope:
        row_budget = MAX_ROW
    key = (session.session_gen, sheet.index, repr(state), include_formulas, row_budget)
    with session._working_lock:
        session.verify_source_unchanged()
        session._check_cancel(cancel_event)
        if _order_matches(session._working_cache, key):
            session.working_hits += 1
            return session._working_cache[1]
        session._working_cache = None
        value = _build_order(session, sheet, state, include_formulas=include_formulas,
                             row_budget=row_budget, cancel_event=cancel_event)
        session.verify_source_unchanged()
        session._check_cancel(cancel_event)
        session.working_builds += 1
        session._working_cache = (key, value)
        return value


def _build_order(
    session: WorkbookSession,
    sheet: SheetSummary,
    state: WorkingViewState,
    *,
    include_formulas: bool,
    row_budget: int,
    cancel_event: threading.Event | None,
) -> tuple[dict[int, dict[int, CellInfo]], list[int], tuple[int, ...], int, bool, int | None]:
    session.verify_source_unchanged()
    rows_by_num, row_order, min_col, max_col, scope_trunc, pinned_hdr = _stream_sheet_rows(
        session,
        sheet,
        region=state.region,
        include_formulas=include_formulas,
        row_budget=row_budget,
        cancel_event=cancel_event,
    )

    all_cols = list(range(min_col, max_col + 1))
    vis_cols = tuple(c for c in all_cols if state.use_original_view or c not in state.hidden_cols)
    if not vis_cols:
        vis_cols = (min_col,)

    if state.use_original_view:
        matched_nums = list(row_order)
    else:
        active_filters = [f for f in state.filters.values() if f.is_active()]
        data_nums: list[int] = []
        for r_num in row_order:
            session._check_cancel(cancel_event)
            if r_num == pinned_hdr and (active_filters or state.sort is not None):
                continue
            if active_filters:
                r_map = rows_by_num[r_num]
                ok = True
                for fspec in active_filters:
                    c_obj = r_map.get(fspec.col_index) or _blank_cell(r_num, fspec.col_index)
                    if not matches_column_filter(c_obj, fspec):
                        ok = False
                        break
                if not ok:
                    continue
            data_nums.append(r_num)

        if state.sort is not None:
            data_nums = _sort_rows(rows_by_num, data_nums, state.sort, cancel_event)

        if pinned_hdr is not None and (active_filters or state.sort is not None):
            matched_nums = [pinned_hdr] + data_nums
        else:
            matched_nums = data_nums

    return rows_by_num, matched_nums, vis_cols, len(row_order), scope_trunc, pinned_hdr


def collect_working_view_rows(
    session: WorkbookSession,
    sheet: SheetSummary,
    state: WorkingViewState,
    *,
    include_formulas: bool = False,
    row_budget: int = WORKING_VIEW_ROW_BUDGET,
    cancel_event: threading.Event | None = None,
) -> tuple[list[list[CellInfo]], tuple[int, ...], list[str], int, bool, int | None]:
    """Collect full filtered/sorted Working View rows within budget for safe export."""
    rows_by_num, matched_nums, vis_cols, inspected_cnt, scope_trunc, pinned_hdr = _evaluate_rows(
        session,
        sheet,
        state,
        include_formulas=include_formulas,
        row_budget=row_budget,
        cancel_event=cancel_event,
    )
    stream = _OutputRows(rows_by_num, matched_nums, vis_cols, pinned_hdr)
    out_rows = stream if isinstance(rows_by_num, _Spool) else list(stream)

    if pinned_hdr is not None and pinned_hdr in rows_by_num:
        hdr_map = rows_by_num[pinned_hdr]
        used: dict[str, int] = {}
        headers: list[str] = []
        for c in vis_cols:
            raw_h = hdr_map[c].display.strip() if (c in hdr_map and hdr_map[c].display) else col_letter(c)
            cnt = used.get(raw_h, 0) + 1
            used[raw_h] = cnt
            headers.append(raw_h if cnt == 1 else f"{raw_h}_{cnt}")
    else:
        headers = [f"col_{col_letter(c)}" for c in vis_cols]

    return out_rows, vis_cols, headers, inspected_cnt, scope_trunc, pinned_hdr


def evaluate_working_view(
    session: WorkbookSession,
    sheet: SheetSummary,
    state: WorkingViewState,
    *,
    page_index: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
    include_formulas: bool = True,
    row_budget: int = WORKING_VIEW_ROW_BUDGET,
    cancel_event: threading.Event | None = None,
) -> WorkingViewPageResult:
    """Evaluate filters, typed sorting, and column visibility non-destructively within budget."""
    rows_by_num, matched_nums, vis_cols, inspected_cnt, scope_trunc, pinned_hdr = _evaluate_rows(
        session,
        sheet,
        state,
        include_formulas=include_formulas,
        row_budget=row_budget,
        cancel_event=cancel_event,
    )

    total_matched = len(matched_nums)
    p_idx = max(0, page_index)
    start_off = p_idx * page_size
    if start_off >= total_matched and total_matched > 0:
        p_idx = max(0, (total_matched - 1) // page_size)
        start_off = p_idx * page_size
    slice_nums = matched_nums[start_off : start_off + page_size]

    page_rows: list[list[CellInfo]] = []
    for r_num in slice_nums:
        r_map = rows_by_num[r_num]
        page_rows.append([r_map.get(c) or _blank_cell(r_num, c) for c in vis_cols])

    headers = [col_letter(c) for c in vis_cols]
    if pinned_hdr is not None and pinned_hdr in rows_by_num:
        hdr_map = rows_by_num[pinned_hdr]
        headers = [
            f"{col_letter(c)} · {hdr_map[c].display[:20]}"
            if (c in hdr_map and hdr_map[c].display)
            else col_letter(c)
            for c in vis_cols
        ]

    end_r_num = start_off + len(slice_nums)
    page = SheetPage(
        sheet_name=sheet.name,
        page_index=p_idx,
        page_size=page_size,
        start_row=start_off + 1 if slice_nums else 0,
        end_row=end_r_num,
        total_rows_estimate=total_matched,
        total_rows_exact=total_matched if not scope_trunc else None,
        max_col=len(vis_cols),
        headers=headers,
        rows=page_rows,
        reader_used="ooxml_stream",
        formulas_loaded=include_formulas,
        region_filter=state.region,
    )
    return WorkingViewPageResult(
        page=page,
        visible_cols=vis_cols,
        inspected_rows=inspected_cnt,
        matched_rows=total_matched,
        scope_truncated=scope_trunc,
        pinned_header_row=pinned_hdr,
    )
