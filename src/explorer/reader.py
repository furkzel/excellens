"""Capability-aware, read-only Excel workbook reader for ExcelLens 3.0."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import importlib.util
from pathlib import Path
import threading
from typing import Any

from src.extractor import MAX_COL, MAX_ROW, WorkbookReader, coord, hidden, integer, local, q, rectangle
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, Package, digest
from src.v2.inventory import build_workbook_inventory

from .intelligence import check_source_unchanged
from .models import (
    CellInfo,
    NamedRangeInfo,
    RegionInfo,
    SheetPage,
    SheetSummary,
    WorkbookOverview,
)

CALAMINE_SAFE_XML_LIMIT = 12 * 1024 * 1024
DEFAULT_PAGE_SIZE = 500
MAX_PREVIEW_COLS = 256


def col_letter(col_idx: int) -> str:
    """Convert 1-based column index to Excel column letters (1 -> A)."""
    if col_idx <= 0:
        return ""
    chars: list[str] = []
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def cell_coord(row: int, col: int) -> str:
    return f"{col_letter(col)}{row}"


def format_cell_display(kind: str, value: Any, raw_numeric: str | None = None) -> str:
    """Format cell value cleanly without silently altering financial values."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0 and value.microsecond == 0:
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, Decimal):
        if raw_numeric is not None and "." not in raw_numeric and "e" not in raw_numeric.lower():
            return raw_numeric
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:g}"
    return str(value)


def _calamine_available() -> bool:
    return importlib.util.find_spec("python_calamine") is not None


def _openpyxl_available() -> bool:
    return importlib.util.find_spec("openpyxl") is not None


def _restriction_reason(workbook_protected: bool, sheet_obj: Any, lang: str = "en") -> str:
    if workbook_protected:
        return "Workbook structure is protected" if lang != "tr" else "Çalışma kitabı yapısı korumalı"
    if sheet_obj.visibility == "veryHidden":
        return "VeryHidden sheet" if lang != "tr" else "Çok gizli (veryHidden) sayfa"
    if sheet_obj.visibility == "hidden":
        return "Hidden sheet" if lang != "tr" else "Gizli sayfa"
    if sheet_obj.protected:
        return "Protected worksheet" if lang != "tr" else "Korumalı çalışma sayfası"
    if sheet_obj.kind != "worksheet":
        return f"Non-worksheet ({sheet_obj.kind})" if lang != "tr" else f"Sayfa türü ({sheet_obj.kind})"
    return "Restricted" if lang != "tr" else "Kısıtlı"


def open_workbook_stage1(path: Path, limits: Limits | None = None, lang: str = "en") -> WorkbookOverview:
    """Stage 1 Open: validate ZIP/OOXML safely and build workbook & worksheet inventory."""
    eff_limits = limits or Limits.for_profile("standard")
    st = path.stat()
    file_size = st.st_size
    file_type = path.suffix.lower().lstrip(".").upper() or "XLSX"

    with path.open("rb") as stream:
        sha_prefix = digest(stream, eff_limits.archive_bytes)[:6].hex()
        with Package(stream, eff_limits) as package, ExitStack() as stack:
            policy = Policy(
                mode="structure",
                report_policy="internal",
                allow_visible_shared_strings=True,
            )
            result = AnalysisResult(mode="structure", limits=eff_limits, report_policy="internal")
            reader = WorkbookReader(package, policy, result, stack)
            reader.load()
            inv = build_workbook_inventory(reader, result=result)

            sheets: list[SheetSummary] = []
            total_tables = 0
            for idx, sh in enumerate(reader.sheets):
                acc = reader.accessible(sh)
                reason = "" if acc else _restriction_reason(reader.workbook_protected, sh, lang=lang)
                decl_rows, decl_cols = 0, 0
                if sh.dimension and acc:
                    bounds = rectangle(sh.dimension)
                    if bounds:
                        decl_rows = bounds[2]
                        decl_cols = bounds[3]
                xml_size = 0
                if sh.part and sh.part in package.members:
                    xml_size = package.members[sh.part].file_size

                regions: list[RegionInfo] = []
                if acc:
                    for t_idx, tbl in enumerate(reader.tables(sh), start=1):
                        rng = f"{cell_coord(tbl.first_row, tbl.first_col)}:{cell_coord(tbl.last_row, tbl.last_col)}"
                        regions.append(
                            RegionInfo(
                                region_id=f"{sh.alias}_T{t_idx}",
                                sheet_name=sh.name,
                                name=tbl.name or f"Table {t_idx}",
                                cell_range=rng,
                                first_row=tbl.first_row,
                                first_col=tbl.first_col,
                                last_row=tbl.last_row,
                                last_col=tbl.last_col,
                                header_row=tbl.first_row if tbl.headers else None,
                                headers=tbl.labels,
                                row_count=max(0, tbl.last_row - tbl.first_row + 1 - tbl.headers - tbl.totals),
                                col_count=max(0, tbl.last_col - tbl.first_col + 1),
                                source="excel_table",
                            )
                        )
                    total_tables += len(regions)

                obj_counts = dict(inv.sheet_object_counts.get(sh.alias, {}))
                sheets.append(
                    SheetSummary(
                        index=idx,
                        alias=sh.alias,
                        name=sh.name,
                        part=sh.part,
                        visibility=sh.visibility,
                        protected=sh.protected,
                        kind=sh.kind,
                        accessible=acc,
                        restriction_reason=reason,
                        declared_dimension=sh.dimension if acc else None,
                        declared_rows=decl_rows,
                        declared_cols=decl_cols,
                        xml_size_bytes=xml_size,
                        hidden_rows=sh.hidden_rows,
                        hidden_columns=list(sh.hidden_columns),
                        role="restricted" if not acc else "pending",
                        regions=regions,
                        object_counts=obj_counts,
                    )
                )

            named_ranges: list[NamedRangeInfo] = []
            for nm, scope, target in reader.defined:
                scope_label = "Workbook"
                if scope is not None:
                    sc_idx = integer(scope, 0, len(reader.sheets) - 1)
                    if sc_idx is not None:
                        scope_label = reader.sheets[sc_idx].name
                named_ranges.append(NamedRangeInfo(name=nm, scope=scope_label, target=target))

            visible_cnt = sum(1 for s in sheets if s.accessible)
            restricted_cnt = len(sheets) - visible_cnt
            total_pivots = len(inv.pivots)
            total_charts = sum(1 for o in inv.objects if o.category == "chart") or reader.counts.get("charts", 0)
            has_ext = bool(reader.counts.get("external_refs") or reader.counts.get("external_workbooks"))
            has_vba = bool(reader.counts.get("vba"))
            has_pq = bool(reader.counts.get("power_query"))
            has_dm = bool(reader.counts.get("data_model"))

            return WorkbookOverview(
                source_path=path,
                file_name=path.name,
                file_size_bytes=file_size,
                file_type=file_type,
                sha256_prefix=sha_prefix,
                workbook_protected=reader.workbook_protected,
                date1904=reader.date1904,
                sheets=sheets,
                visible_sheets=visible_cnt,
                restricted_sheets=restricted_cnt,
                total_tables=total_tables,
                total_pivots=total_pivots,
                total_charts=total_charts,
                total_named_ranges=len(named_ranges),
                has_external_connections=has_ext,
                has_vba=has_vba,
                has_power_query=has_pq,
                has_data_model=has_dm,
                named_ranges=named_ranges,
                inventory_counts=dict(inv.status_counts),
                stage="opened",
                source_mtime_ns=st.st_mtime_ns,
                source_size_snapshot=st.st_size,
            )


def _build_sheet_page_from_rows(
    sheet: SheetSummary,
    raw_rows: dict[int, dict[int, CellInfo]],
    page_index: int,
    page_size: int,
    start_row: int,
    end_row: int,
    min_col: int,
    max_col: int,
    total_rows_estimate: int,
    total_rows_exact: int | None,
    reader_used: str,
    formulas_loaded: bool,
    region: RegionInfo | None,
) -> SheetPage:
    capped_col = min(max(max_col, min_col), min_col + MAX_PREVIEW_COLS - 1)
    truncated_note = ""
    if max_col - min_col + 1 > MAX_PREVIEW_COLS:
        truncated_note = f"Showing columns {col_letter(min_col)}–{col_letter(capped_col)} (capped at {MAX_PREVIEW_COLS} columns)"

    headers = [col_letter(c) for c in range(min_col, capped_col + 1)]
    grid_rows: list[list[CellInfo]] = []
    # Display contiguous visible rows in range, or sparse non-empty rows if sheet starts far down
    row_numbers = sorted(r for r in raw_rows if start_row <= r <= end_row)
    if not row_numbers and raw_rows:
        row_numbers = sorted(raw_rows)[:page_size]
    if row_numbers:
        first_r = start_row if start_row in raw_rows or region is not None else min(row_numbers[0], start_row + 50)
        last_r = max(row_numbers)
        # Keep empty rows only within bounded window so small sheets feel spreadsheet-like
        if last_r - first_r <= page_size:
            target_rows = range(first_r, last_r + 1)
        else:
            target_rows = row_numbers
    else:
        target_rows = ()

    for r in target_rows:
        row_map = raw_rows.get(r, {})
        row_cells: list[CellInfo] = []
        for c in range(min_col, capped_col + 1):
            info = row_map.get(c)
            if info is None:
                info = CellInfo(row=r, col=c, coord=cell_coord(r, c), display="", kind="empty")
            row_cells.append(info)
        grid_rows.append(row_cells)

    return SheetPage(
        sheet_name=sheet.name,
        page_index=page_index,
        page_size=page_size,
        start_row=start_row,
        end_row=end_row,
        total_rows_estimate=max(total_rows_estimate, sheet.observed_rows, sheet.declared_rows),
        total_rows_exact=total_rows_exact,
        max_col=capped_col - min_col + 1,
        headers=headers,
        rows=grid_rows,
        reader_used=reader_used,
        formulas_loaded=formulas_loaded,
        truncated_note=truncated_note,
        region_filter=region.name if region else None,
    )


def _read_page_calamine(
    path: Path,
    sheet: SheetSummary,
    page_index: int,
    page_size: int,
    start_row: int,
    end_row: int,
    min_col: int,
    max_col_bound: int | None,
    region: RegionInfo | None,
    cancel_event: threading.Event | None,
) -> SheetPage:
    import python_calamine

    wb = python_calamine.CalamineWorkbook.from_path(str(path))
    try:
        cs = wb.get_sheet_by_name(sheet.name)
        data = cs.to_python(skip_empty_area=False)
    finally:
        wb.close()

    total_rows = len(data)
    raw_rows: dict[int, dict[int, CellInfo]] = {}
    max_col = min_col
    for r_idx in range(start_row - 1, min(end_row, total_rows)):
        if cancel_event and cancel_event.is_set():
            break
        row_vals = data[r_idx]
        r_num = r_idx + 1
        row_map: dict[int, CellInfo] = {}
        c_end = len(row_vals) if max_col_bound is None else min(len(row_vals), max_col_bound)
        for c_idx in range(min_col - 1, c_end):
            val = row_vals[c_idx]
            if val == "" or val is None:
                continue
            c_num = c_idx + 1
            if c_num > max_col:
                max_col = c_num
            if isinstance(val, bool):
                kind = "boolean"
            elif isinstance(val, (int, float)):
                kind = "number"
            elif isinstance(val, (datetime, date, time, timedelta)):
                kind = "date"
            else:
                kind = "text"
            disp = format_cell_display(kind, val)
            row_map[c_num] = CellInfo(
                row=r_num,
                col=c_num,
                coord=cell_coord(r_num, c_num),
                display=disp,
                value=val,
                raw_value=str(val),
                formula=None,
                has_cached_value=True,
                kind=kind,
            )
        if row_map:
            raw_rows[r_num] = row_map

    return _build_sheet_page_from_rows(
        sheet=sheet,
        raw_rows=raw_rows,
        page_index=page_index,
        page_size=page_size,
        start_row=start_row,
        end_row=end_row,
        min_col=min_col,
        max_col=max_col,
        total_rows_estimate=total_rows,
        total_rows_exact=total_rows,
        reader_used="calamine",
        formulas_loaded=False,
        region=region,
    )


def _read_page_ooxml(
    path: Path,
    sheet: SheetSummary,
    page_index: int,
    page_size: int,
    start_row: int,
    end_row: int,
    min_col: int,
    max_col_bound: int | None,
    region: RegionInfo | None,
    limits: Limits,
    cancel_event: threading.Event | None,
) -> SheetPage:
    """Read a single bounded page directly via secure defused OOXML streaming."""
    with path.open("rb") as stream:
        with Package(stream, limits) as package, ExitStack() as stack:
            policy = Policy(
                mode="profile",
                report_policy="internal",
                allow_visible_shared_strings=True,
            )
            result = AnalysisResult(mode="profile", limits=limits, report_policy="internal")
            reader = WorkbookReader(package, policy, result, stack)
            reader.load()
            target_sh = reader.sheets[sheet.index]
            if not reader.accessible(target_sh) or not target_sh.part:
                raise AuditError("sheet_metadata", 2)

            hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}
            raw_rows: dict[int, dict[int, CellInfo]] = {}
            max_col = min_col
            last_row_seen = 0
            reached_eof = True
            tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
            shared_anchors: dict[str, str] = {}

            for path_nodes, elem in reader.spreadsheet(
                target_sh.part,
                "worksheet",
                retain=("sheetData/row",),
                conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
            ):
                if cancel_event and cancel_event.is_set():
                    reached_eof = False
                    break
                row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row_seen + 1
                if row_num is None or not last_row_seen < row_num <= MAX_ROW:
                    raise AuditError("row_order", 2)
                last_row_seen = row_num
                if row_num < start_row:
                    continue
                if row_num > end_row:
                    reached_eof = False
                    break
                if hidden(elem.attrib):
                    continue

                ns = path_nodes[-1][1:].split("}", 1)[0]
                tags = tags_by_ns.get(ns)
                if tags is None:
                    tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
                    tags_by_ns[ns] = tags
                c_tag, f_tag, v_tag, is_tag = tags

                row_map: dict[int, CellInfo] = {}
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
                    if prev_col < min_col:
                        continue
                    if max_col_bound is not None and prev_col > max_col_bound:
                        continue
                    if prev_col > max_col:
                        max_col = prev_col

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
                        formula_txt = raw_f if (raw_f.startswith("=") or raw_f.startswith("[")) else ("=" + raw_f)
                        if has_cache and c_obj.value is not None:
                            disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        elif has_cache and c_obj.kind == "text":
                            disp = str(c_obj.value or "")
                        else:
                            disp = f"[no cache] {formula_txt}"
                        kind = "error" if c_obj.kind == "error" else "formula"
                    else:
                        formula_txt = None
                        disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        kind = c_obj.kind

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
                    )
                if row_map:
                    raw_rows[row_num] = row_map

    total_est = last_row_seen if reached_eof else max(sheet.declared_rows, sheet.observed_rows, end_row + 1)
    total_exact = last_row_seen if reached_eof and region is None else (
        (region.last_row - region.first_row + 1) if region else None
    )
    return _build_sheet_page_from_rows(
        sheet=sheet,
        raw_rows=raw_rows,
        page_index=page_index,
        page_size=page_size,
        start_row=start_row,
        end_row=end_row,
        min_col=min_col,
        max_col=max_col,
        total_rows_estimate=total_est,
        total_rows_exact=total_exact,
        reader_used="ooxml_stream",
        formulas_loaded=True,
        region=region,
    )


def _read_page_openpyxl(
    path: Path,
    sheet: SheetSummary,
    page_index: int,
    page_size: int,
    start_row: int,
    end_row: int,
    min_col: int,
    max_col_bound: int | None,
    region: RegionInfo | None,
    cancel_event: threading.Event | None,
) -> SheetPage:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        ws = wb[sheet.name]
        raw_rows: dict[int, dict[int, CellInfo]] = {}
        max_col = min_col
        last_seen = 0
        for r_idx, row in enumerate(
            ws.iter_rows(
                min_row=start_row,
                max_row=end_row,
                min_col=min_col,
                max_col=max_col_bound,
                values_only=True,
            ),
            start=start_row,
        ):
            if cancel_event and cancel_event.is_set():
                break
            last_seen = r_idx
            row_map: dict[int, CellInfo] = {}
            for offset, val in enumerate(row):
                if val is None:
                    continue
                c_num = min_col + offset
                if c_num > max_col:
                    max_col = c_num
                if isinstance(val, str) and val.startswith("="):
                    row_map[c_num] = CellInfo(
                        row=r_idx,
                        col=c_num,
                        coord=cell_coord(r_idx, c_num),
                        display=val,
                        value=None,
                        raw_value=val,
                        formula=val,
                        has_cached_value=False,
                        kind="formula",
                    )
                else:
                    kind = "boolean" if isinstance(val, bool) else "number" if isinstance(val, (int, float)) else "date" if isinstance(val, (datetime, date)) else "text"
                    row_map[c_num] = CellInfo(
                        row=r_idx,
                        col=c_num,
                        coord=cell_coord(r_idx, c_num),
                        display=format_cell_display(kind, val),
                        value=val,
                        raw_value=str(val),
                        formula=None,
                        has_cached_value=True,
                        kind=kind,
                    )
            if row_map:
                raw_rows[r_idx] = row_map
    finally:
        wb.close()

    return _build_sheet_page_from_rows(
        sheet=sheet,
        raw_rows=raw_rows,
        page_index=page_index,
        page_size=page_size,
        start_row=start_row,
        end_row=end_row,
        min_col=min_col,
        max_col=max_col,
        total_rows_estimate=max(sheet.declared_rows, last_seen),
        total_rows_exact=None,
        reader_used="openpyxl_readonly",
        formulas_loaded=True,
        region=region,
    )


def read_sheet_page(
    path: Path,
    overview: WorkbookOverview,
    sheet: SheetSummary,
    *,
    page_index: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
    include_formulas: bool = True,
    region: RegionInfo | None = None,
    limits: Limits | None = None,
    cancel_event: threading.Event | None = None,
) -> SheetPage:
    """Read a bounded page of rows from an accessible worksheet using capability-aware reader selection."""
    if not sheet.accessible:
        raise AuditError("sheet_metadata", 2)

    check_source_unchanged(path, overview)
    eff_limits = limits or Limits.for_profile("standard")
    page_idx = max(0, page_index)
    if region is not None:
        base_row = region.first_row
        start_row = base_row + page_idx * page_size
        end_row = min(region.last_row, start_row + page_size - 1)
        min_col = region.first_col
        max_col_bound = region.last_col
    else:
        start_row = 1 + page_idx * page_size
        end_row = start_row + page_size - 1
        min_col = 1
        max_col_bound = None

    # Always validate ZIP/OOXML security envelope first before any optional fast reader
    with path.open("rb") as probe:
        with Package(probe, eff_limits):
            pass

    can_use_calamine = (
        not include_formulas
        and _calamine_available()
        and not overview.workbook_protected
        and not sheet.protected
        and not sheet.hidden_rows
        and not sheet.hidden_columns
        and sheet.xml_size_bytes <= CALAMINE_SAFE_XML_LIMIT
    )
    if can_use_calamine:
        try:
            return _read_page_calamine(
                path, sheet, page_idx, page_size, start_row, end_row,
                min_col, max_col_bound, region, cancel_event,
            )
        except Exception:
            pass

    try:
        return _read_page_ooxml(
            path, sheet, page_idx, page_size, start_row, end_row,
            min_col, max_col_bound, region, eff_limits, cancel_event,
        )
    except AuditError:
        raise
    except Exception:
        if (
            _openpyxl_available()
            and not overview.workbook_protected
            and not sheet.protected
            and not sheet.hidden_rows
            and not sheet.hidden_columns
        ):
            return _read_page_openpyxl(
                path, sheet, page_idx, page_size, start_row, end_row,
                min_col, max_col_bound, region, cancel_event,
            )
        raise
