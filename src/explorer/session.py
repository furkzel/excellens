"""Shared read-only WorkbookSession, style descriptors, and P04 observation contracts."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import importlib.util
from pathlib import Path
import threading
import time
from typing import Any

from src.extractor import MAX_COL, MAX_ROW, WorkbookReader, coord, hidden, integer, local, q, rectangle
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, DefusedXMLParser, DefusedXmlException, Package, digest

from .models import (
    CellInfo,
    NamedRangeInfo,
    RegionInfo,
    SheetPage,
    SheetSummary,
    WorkbookOverview,
)
from .resources import ResourceConfig, ResourceManager, estimate_page_bytes

DEFAULT_PAGE_SIZE = 500
MAX_PREVIEW_COLS = 256
CALAMINE_SAFE_XML_LIMIT = 12 * 1024 * 1024

_PLACEHOLDER_TEXTS = frozenset({"-", "--", "---", "—", "–", "n/a", "na", "tbd", "."})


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
    from datetime import date, datetime, time, timedelta
    from decimal import Decimal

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


def classify_value_state(
    kind: str,
    value: Any,
    raw_numeric: str | None,
    formula: str | None,
    has_cached: bool,
) -> str:
    """Preserve explicit distinction between numeric zero, empty, empty string, placeholders, errors, missing cache, and failed/restricted states."""
    if kind == "unread":
        return "uninspected"
    if kind in ("unavailable", "unsupported"):
        return "conversion_failed"
    if formula is not None and not has_cached:
        return "missing_formula_cache"
    if kind == "error":
        return "excel_error"
    if kind == "blank" or (value is None and formula is None):
        return "empty"
    if kind == "text":
        txt = str(value or "")
        stripped = txt.strip()
        if stripped == "":
            return "empty_string"
        if stripped.casefold() in _PLACEHOLDER_TEXTS:
            return "placeholder_text"
        return "value"
    if kind in ("number", "percent", "currency", "date_serial", "date_fictitious"):
        if value == 0 or raw_numeric in ("0", "0.0", "-0"):
            return "numeric_zero"
        return "value"
    return "value"


@dataclass(frozen=True, slots=True)
class StyleDescriptor:
    """Compact shared cell style metadata extracted from styles.xml."""

    style_id: int
    num_fmt_id: int | None
    format_code: str
    num_kind: str
    font_bold: bool = False
    has_fill: bool = False
    fill_rgb: str = ""
    has_border: bool = False
    signature: str = ""


@dataclass(frozen=True, slots=True)
class CellObservation:
    """P04-ready bounded observation contract preserving provenance, coordinates, and states."""

    workbook_sha: str
    sheet_alias: str
    sheet_name: str
    row: int
    col: int
    coord: str
    raw_value: str | None
    display_value: str
    data_type: str
    value_state: str
    formula_text: str | None
    cached_state: str  # cached | missing_cache | not_formula
    style_id: int | None
    number_format: str
    region_ids: tuple[str, ...]
    object_ids: tuple[str, ...]
    provenance: str
    coverage_status: str
    evidence_class: str  # observed | derived | inferred
    observed_value: Any = None
    cached_value: Any = None


@dataclass(frozen=True, slots=True)
class RegionDataset:
    """Immutable canonical snapshot of an authorized sheet or region for profiling, transforms, and SQL."""

    workbook_sha: str
    file_name: str
    sheet_name: str
    region_id: str
    region_name: str
    cell_range: str
    headers: tuple[str, ...]
    col_indices: tuple[int, ...]
    row_numbers: tuple[int, ...]
    rows: tuple[tuple[CellInfo, ...], ...]
    header_row: int | None
    detected_kind: str
    projection_mode: str
    interpretation_status: str
    inspected_rows: int
    total_rows_estimate: int
    coverage_status: str
    scope_truncated: bool
    value_state_counts: dict[str, int] = field(default_factory=dict)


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


def _parse_style_descriptors(reader: WorkbookReader, resource_mgr: ResourceManager) -> dict[int, StyleDescriptor]:
    """Extract compact font/fill/border/number-format descriptors from xl/styles.xml once."""
    parts = reader.linked("styles", "styles")
    if not parts or DefusedXMLParser is None:
        return {}
    part = parts[0]
    try:
        raw = reader.package.binary(part)
    except AuditError:
        return {}
    if len(raw) > reader.package.limits.optional_bytes:
        return {}
    parser = DefusedXMLParser(forbid_dtd=True, forbid_entities=True, forbid_external=True)
    try:
        parser.feed(raw)
        root = parser.close()
    except (DefusedXmlException, Exception):
        return {}
    if root is None:
        return {}

    custom_fmts: dict[int, str] = {}
    fonts_bold: list[bool] = []
    fills: list[tuple[bool, str]] = []
    borders: list[bool] = []
    xfs: list[tuple[int, int, int, int]] = []

    for child in root:
        tag = local(child.tag)
        if tag == "numFmts":
            for nf in child:
                fid = integer(nf.get("numFmtId"))
                if fid is not None:
                    custom_fmts[fid] = resource_mgr.intern_text((nf.get("formatCode") or "")[:120])
        elif tag == "fonts":
            for f_el in child:
                is_b = any(local(sub.tag) == "b" and sub.get("val", "1") not in ("0", "false") for sub in f_el)
                fonts_bold.append(is_b)
        elif tag == "fills":
            for fl_el in child:
                has_fill = False
                rgb = ""
                for sub in fl_el:
                    if local(sub.tag) == "patternFill":
                        pt = sub.get("patternType", "none")
                        if pt not in ("none", ""):
                            has_fill = True
                        for c_el in sub:
                            if local(c_el.tag) == "fgColor":
                                rgb = c_el.get("rgb") or c_el.get("theme") or ""
                                if rgb:
                                    has_fill = True
                fills.append((has_fill, rgb[:16]))
        elif tag == "borders":
            for b_el in child:
                has_b = any(
                    sub.get("style") not in (None, "", "none") or len(list(sub)) > 0
                    for sub in b_el
                )
                borders.append(has_b)
        elif tag == "cellXfs":
            for xf in child:
                nf_id = integer(xf.get("numFmtId", "0")) or 0
                f_id = integer(xf.get("fontId", "0")) or 0
                fl_id = integer(xf.get("fillId", "0")) or 0
                b_id = integer(xf.get("borderId", "0")) or 0
                xfs.append((nf_id, f_id, fl_id, b_id))

    out: dict[int, StyleDescriptor] = {}
    for idx, (nf_id, f_id, fl_id, b_id) in enumerate(xfs):
        nkind = reader.styles[idx] if idx < len(reader.styles) else "number"
        fcode = custom_fmts.get(nf_id, "")
        if not fcode and nf_id:
            fcode = f"builtin:{nf_id}"
        is_bold = fonts_bold[f_id] if 0 <= f_id < len(fonts_bold) else False
        has_fill, fill_rgb = fills[fl_id] if 0 <= fl_id < len(fills) else (False, "")
        has_border = borders[b_id] if 0 <= b_id < len(borders) else False
        sig = resource_mgr.intern_text(f"{nkind}|b={int(is_bold)}|f={fill_rgb or int(has_fill)}|bd={int(has_border)}")
        out[idx] = StyleDescriptor(
            style_id=idx,
            num_fmt_id=nf_id,
            format_code=fcode,
            num_kind=nkind,
            font_bold=is_bold,
            has_fill=has_fill,
            fill_rgb=fill_rgb,
            has_border=has_border,
            signature=sig,
        )
    return out


class WorkbookSession:
    """Single shared read-only workbook session with dual-lane reader isolation and non-blocking disposal."""

    def __init__(
        self,
        path: Path,
        *,
        limits: Limits | None = None,
        lang: str = "en",
        resource_manager: ResourceManager | None = None,
        session_gen: int = 0,
        cancel_event: threading.Event | None = None,
        auto_open: bool = True,
    ) -> None:
        self.path = path
        self.limits = limits or Limits.for_profile("standard")
        self.lang = lang
        self.resources = resource_manager or ResourceManager()
        self.session_gen = session_gen
        self._bg_lock = threading.RLock()
        self.lock = self._bg_lock  # backward-compatible alias
        self._interactive_lock = threading.RLock()
        self._ref_lock = threading.Lock()
        self._active_borrows = 0
        self._closing = False
        self._disposed = False
        self._stack = ExitStack()
        self._interactive_stack: ExitStack | None = None
        self._stream = None
        self.package: Package | None = None
        self.reader: WorkbookReader | None = None
        self._interactive_reader: WorkbookReader | None = None
        self.overview: WorkbookOverview | None = None
        self.style_map: dict[int, StyleDescriptor] = {}
        self.manual_regions: dict[str, list[RegionInfo]] = {}
        self.interpretation_overrides: dict[tuple[str, str], dict[str, Any]] = {}
        self.semantic_role_overrides: dict[tuple[str, str, str], str] = {}
        self.scan_outputs: dict[str, Any] = {}
        self.strings_loaded = False
        self.closed = False
        self._last_stat_check_ts = 0.0
        if auto_open:
            self._open(cancel_event=cancel_event)

    def _check_cancel(self, cancel_event: threading.Event | None) -> None:
        if self._closing or self.closed or (cancel_event is not None and cancel_event.is_set()):
            raise AuditError("cancelled", 130)

    def _open(self, cancel_event: threading.Event | None = None) -> None:
        self._check_cancel(cancel_event)
        st = self.path.stat()
        stream = self._stack.enter_context(self.path.open("rb"))
        self._stream = stream
        self._check_cancel(cancel_event)
        sha_prefix = digest(stream, self.limits.archive_bytes)[:6].hex()
        self._check_cancel(cancel_event)
        package = self._stack.enter_context(Package(stream, self.limits))
        self.package = package

        policy = Policy(
            mode="architecture",
            report_policy="internal",
            allow_visible_shared_strings=True,
        )
        result = AnalysisResult(mode="architecture", limits=self.limits, report_policy="internal")
        reader = WorkbookReader(package, policy, result, self._stack)
        self._check_cancel(cancel_event)
        reader.load()
        self.strings_loaded = True
        self.reader = reader
        self._check_cancel(cancel_event)
        self.style_map = _parse_style_descriptors(reader, self.resources)

        from src.v2.inventory import build_workbook_inventory

        self._check_cancel(cancel_event)
        inv = build_workbook_inventory(reader, result=result)

        sheets: list[SheetSummary] = []
        total_tables = 0
        for idx, sh in enumerate(reader.sheets):
            acc = reader.accessible(sh)
            reason = "" if acc else _restriction_reason(reader.workbook_protected, sh, lang=self.lang)
            decl_rows, decl_cols = 0, 0
            if sh.dimension and acc:
                bounds = rectangle(sh.dimension)
                if bounds:
                    decl_rows = bounds[2]
                    decl_cols = bounds[3]
            xml_size = package.members[sh.part].file_size if (sh.part and sh.part in package.members) else 0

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
                            region_kind="conventional_table",
                            evidence_class="observed",
                            interpretation_status="confirmed",
                            supporting_observations=("OOXML table definition",),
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
                    merges=list(sh.merges) if acc else [],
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

        self.overview = WorkbookOverview(
            source_path=self.path,
            file_name=self.path.name,
            file_size_bytes=st.st_size,
            file_type=self.path.suffix.lower().lstrip(".").upper() or "XLSX",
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
            has_external_connections=bool(reader.counts.get("external_refs") or reader.counts.get("external_workbooks")),
            has_vba=bool(reader.counts.get("vba")),
            has_power_query=bool(reader.counts.get("power_query")),
            has_data_model=bool(reader.counts.get("data_model")),
            named_ranges=named_ranges,
            inventory_counts=dict(inv.status_counts),
            stage="opened",
            source_mtime_ns=st.st_mtime_ns,
            source_size_snapshot=st.st_size,
        )

        self._last_stat_check_ts = time.monotonic()

    def _ensure_interactive_reader(self) -> WorkbookReader:
        """Return an independent read-only WorkbookReader sharing immutable metadata when safe."""
        if self.reader is None:
            raise AuditError("unsupported_workbook", 2)
        if self._interactive_reader is not None:
            return self._interactive_reader
        stack = ExitStack()
        try:
            stream = stack.enter_context(self.path.open("rb"))
            pkg = stack.enter_context(Package(stream, self.limits))
            policy = Policy(
                mode="architecture",
                report_policy="internal",
                allow_visible_shared_strings=True,
            )
            result = AnalysisResult(mode="architecture", limits=self.limits, report_policy="internal")
            ir = WorkbookReader(pkg, policy, result, stack)
            if self.reader.strings.db is None:
                ir.parts = self.reader.parts
                ir.sheets = self.reader.sheets
                ir.defined = self.reader.defined
                ir.counts = self.reader.counts
                ir.workbook = self.reader.workbook
                ir.workbook_rels = self.reader.workbook_rels
                ir.workbook_protected = self.reader.workbook_protected
                ir.date1904 = self.reader.date1904
                ir.styles = self.reader.styles
                ir.formats = self.reader.formats
                ir.table_cache = self.reader.table_cache
                ir.strings = self.reader.strings
            else:
                ir.load()
            self._interactive_stack = stack
            self._interactive_reader = ir
            return ir
        except Exception:
            stack.close()
            raise

    @contextmanager
    def borrow_reader(self, lane: str = "interactive") -> Iterator[WorkbookReader]:
        """Borrow a lane-isolated WorkbookReader under reference-counted disposal protection."""
        with self._ref_lock:
            if self._closing or self.closed or self._disposed:
                raise AuditError("cancelled", 130)
            self._active_borrows += 1
        try:
            if lane == "background":
                with self._bg_lock:
                    if self._closing or self.closed or self.reader is None:
                        raise AuditError("cancelled", 130)
                    yield self.reader
            else:
                with self._interactive_lock:
                    if self._closing or self.closed:
                        raise AuditError("cancelled", 130)
                    yield self._ensure_interactive_reader()
        finally:
            should_dispose = False
            with self._ref_lock:
                self._active_borrows = max(0, self._active_borrows - 1)
                if self._closing and self._active_borrows == 0 and not self._disposed:
                    should_dispose = True
            if should_dispose:
                self._dispose_async()

    def verify_source_unchanged(self, force: bool = False) -> None:
        if self.overview is None:
            return
        now = time.monotonic()
        if not force and (now - self._last_stat_check_ts) < 0.25:
            return
        try:
            st = self.path.stat()
        except OSError as exc:
            self.resources.clear_workbook_caches()
            raise AuditError("source_changed", 2) from exc
        if (
            st.st_mtime_ns != self.overview.source_mtime_ns
            or st.st_size != self.overview.source_size_snapshot
        ):
            self.resources.clear_workbook_caches()
            raise AuditError("source_changed", 2)
        self._last_stat_check_ts = now

    def get_sheet(self, sheet_name: str) -> SheetSummary | None:
        if self.overview is None:
            return None
        return next((s for s in self.overview.sheets if s.name == sheet_name), None)

    def add_manual_region(
        self,
        sheet_name: str,
        name: str,
        r1: int,
        c1: int,
        r2: int,
        c2: int,
    ) -> RegionInfo:
        """Create a session-scoped manual region on an accessible worksheet without bypassing restrictions."""
        sh = self.get_sheet(sheet_name)
        if sh is None or not sh.accessible:
            raise AuditError("sheet_metadata", 2)
        lo_r, hi_r = max(1, min(r1, r2)), min(MAX_ROW, max(r1, r2))
        lo_c, hi_c = max(1, min(c1, c2)), min(MAX_COL, max(c1, c2))
        existing = self.manual_regions.setdefault(sheet_name, [])
        reg_id = f"{sh.alias}_M{len(existing) + 1}_{lo_r}_{lo_c}"
        rng = f"{cell_coord(lo_r, lo_c)}:{cell_coord(hi_r, hi_c)}"
        reg = RegionInfo(
            region_id=reg_id,
            sheet_name=sheet_name,
            name=(name or f"Manual {rng}")[:80],
            cell_range=rng,
            first_row=lo_r,
            first_col=lo_c,
            last_row=hi_r,
            last_col=hi_c,
            header_row=lo_r,
            headers=tuple(col_letter(c) for c in range(lo_c, min(hi_c + 1, lo_c + 64))),
            row_count=hi_r - lo_r + 1,
            col_count=hi_c - lo_c + 1,
            source="manual",
            region_kind="manual",
            evidence_class="manual",
            interpretation_status="manual",
            supporting_observations=("User-defined session region",),
            is_manual=True,
        )
        existing.append(reg)
        self._sync_manual_regions_into_sheet(sh)
        return reg

    def rename_manual_region(self, sheet_name: str, region_id: str, new_name: str) -> bool:
        sh = self.get_sheet(sheet_name)
        items = self.manual_regions.get(sheet_name, [])
        for idx, reg in enumerate(items):
            if reg.region_id == region_id:
                items[idx] = RegionInfo(
                    region_id=reg.region_id,
                    sheet_name=reg.sheet_name,
                    name=new_name.strip()[:80] or reg.name,
                    cell_range=reg.cell_range,
                    first_row=reg.first_row,
                    first_col=reg.first_col,
                    last_row=reg.last_row,
                    last_col=reg.last_col,
                    header_row=reg.header_row,
                    headers=reg.headers,
                    row_count=reg.row_count,
                    col_count=reg.col_count,
                    source="manual",
                    region_kind="manual",
                    evidence_class="manual",
                    interpretation_status="manual",
                    supporting_observations=reg.supporting_observations,
                    is_manual=True,
                )
                if sh:
                    self._sync_manual_regions_into_sheet(sh)
                return True
        return False

    def remove_manual_region(self, sheet_name: str, region_id: str) -> bool:
        sh = self.get_sheet(sheet_name)
        items = self.manual_regions.get(sheet_name, [])
        new_items = [r for r in items if r.region_id != region_id]
        if len(new_items) == len(items):
            return False
        self.manual_regions[sheet_name] = new_items
        if sh:
            self._sync_manual_regions_into_sheet(sh)
        return True

    def _sync_manual_regions_into_sheet(self, sh: SheetSummary) -> None:
        base = [r for r in sh.regions if not r.is_manual]
        sh.regions = base + list(self.manual_regions.get(sh.name, ()))

    def get_cached_page(
        self,
        sheet_name: str,
        page_index: int,
        include_formulas: bool,
        region: RegionInfo | None,
    ) -> SheetPage | None:
        key = (sheet_name, page_index, include_formulas, region.region_id if region else "")
        return self.resources.page_cache.get(key)

    def put_cached_page(
        self,
        sheet_name: str,
        page_index: int,
        include_formulas: bool,
        region: RegionInfo | None,
        page: SheetPage,
    ) -> None:
        key = (sheet_name, page_index, include_formulas, region.region_id if region else "")
        self.resources.page_cache.put(key, page, estimate_page_bytes(page))

    def read_sheet_page(
        self,
        sheet: SheetSummary,
        *,
        page_index: int = 0,
        page_size: int = DEFAULT_PAGE_SIZE,
        include_formulas: bool = True,
        region: RegionInfo | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SheetPage:
        """Read a bounded worksheet page using the page cache first, then shared open WorkbookReader."""
        if not sheet.accessible:
            raise AuditError("sheet_metadata", 2)
        if self.overview is None or self.reader is None:
            raise AuditError("unsupported_workbook", 2)

        self.verify_source_unchanged()
        page_idx = max(0, page_index)
        cached = self.get_cached_page(sheet.name, page_idx, include_formulas, region)
        if cached is not None:
            return cached

        if region is not None:
            start_row = region.first_row + page_idx * page_size
            end_row = min(region.last_row, start_row + page_size - 1)
            min_col = region.first_col
            max_col_bound: int | None = region.last_col
        else:
            start_row = 1 + page_idx * page_size
            end_row = start_row + page_size - 1
            min_col = 1
            max_col_bound = None

        # Use fast calamine value path when formulas are unchecked and sheet has no hidden rows/cols
        if (
            not include_formulas
            and importlib.util.find_spec("python_calamine") is not None
            and not self.overview.workbook_protected
            and not sheet.protected
            and not sheet.hidden_rows
            and not sheet.hidden_columns
            and sheet.xml_size_bytes <= CALAMINE_SAFE_XML_LIMIT
        ):
            try:
                from .reader import _read_page_calamine

                page = _read_page_calamine(
                    self.path,
                    sheet,
                    page_idx,
                    page_size,
                    start_row,
                    end_row,
                    min_col,
                    max_col_bound,
                    region,
                    cancel_event,
                )
                self.put_cached_page(sheet.name, page_idx, include_formulas, region, page)
                return page
            except Exception:
                pass

        with self.borrow_reader("interactive") as reader:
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
                    if prev_col in hidden_cols or prev_col < min_col:
                        continue
                    if max_col_bound is not None and prev_col > max_col_bound:
                        continue
                    if prev_col > max_col:
                        max_col = prev_col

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
                        formula_txt = self.resources.intern_text(
                            raw_f if (raw_f.startswith("=") or raw_f.startswith("[")) else ("=" + raw_f)
                        )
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

                    v_state = classify_value_state(c_obj.kind, c_obj.value, c_obj.raw_numeric, formula_txt, has_cache)
                    s_desc = self.style_map.get(style_id) if style_id is not None else None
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
                if row_map:
                    raw_rows[row_num] = row_map

        from .reader import _build_sheet_page_from_rows

        total_est = last_row_seen if reached_eof else max(sheet.declared_rows, sheet.observed_rows, end_row + 1)
        total_exact = (
            last_row_seen
            if reached_eof and region is None
            else ((region.last_row - region.first_row + 1) if region else None)
        )
        page = _build_sheet_page_from_rows(
            sheet=sheet,
            raw_rows=raw_rows,
            page_index=page_idx,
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
        if not (cancel_event and cancel_event.is_set()):
            self.put_cached_page(sheet.name, page_idx, include_formulas, region, page)
        return page

    def iter_observations(
        self,
        sheet_name: str,
        *,
        row_start: int = 1,
        row_end: int | None = None,
        region: RegionInfo | None = None,
        batch_size: int = 500,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[list[CellObservation]]:
        """Stream bounded batches of P04-ready CellObservation records without materializing all cells."""
        sh = self.get_sheet(sheet_name)
        if sh is None or not sh.accessible or self.overview is None:
            raise AuditError("sheet_metadata", 2)
        self.verify_source_unchanged()

        r_lo = max(row_start, region.first_row) if region else max(1, row_start)
        r_hi = min(row_end or MAX_ROW, region.last_row) if region else (row_end or MAX_ROW)
        c_lo = region.first_col if region else 1
        c_hi = region.last_col if region else MAX_COL

        with self.borrow_reader("interactive") as reader:
            target_sh = reader.sheets[sh.index]
            hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}
            last_row_seen = 0
            tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
            shared_anchors: dict[str, str] = {}
            batch: list[CellObservation] = []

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
                if row_num < r_lo:
                    continue
                if row_num > r_hi:
                    break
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
                    if prev_col in hidden_cols or prev_col < c_lo or prev_col > c_hi:
                        continue

                    style_id = integer(child.get("s"))
                    c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
                    has_formula = c_obj.formula is not None
                    if c_obj.kind == "blank" and not has_formula:
                        continue

                    has_cache = bool(c_obj.cached) if has_formula else True
                    disp = (
                        format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        if (not has_formula or has_cache)
                        else ""
                    )
                    raw_f = str(c_obj.formula or "") if has_formula else ""
                    if has_formula and c_obj.formula_kind == "shared" and c_obj.shared_index:
                        if raw_f:
                            shared_anchors[c_obj.shared_index] = raw_f
                        elif c_obj.shared_index in shared_anchors:
                            raw_f = f"{shared_anchors[c_obj.shared_index]}  [shared #{c_obj.shared_index}]"
                        else:
                            raw_f = f"[shared formula #{c_obj.shared_index}]"
                    f_txt = (
                        self.resources.intern_text(raw_f if (raw_f.startswith("=") or raw_f.startswith("[")) else ("=" + raw_f))
                        if has_formula
                        else None
                    )
                    v_state = classify_value_state(c_obj.kind, c_obj.value, c_obj.raw_numeric, f_txt, has_cache)
                    s_desc = self.style_map.get(style_id) if style_id is not None else None
                    reg_ids = tuple(
                        r.region_id
                        for r in sh.regions
                        if r.first_row <= row_num <= r.last_row and r.first_col <= prev_col <= r.last_col
                    )
                    batch.append(
                        CellObservation(
                            workbook_sha=self.overview.sha256_prefix,
                            sheet_alias=sh.alias,
                            sheet_name=sh.name,
                            row=row_num,
                            col=prev_col,
                            coord=cell_coord(row_num, prev_col),
                            raw_value=c_obj.raw_numeric if c_obj.raw_numeric is not None else (str(c_obj.value) if c_obj.value is not None else None),
                            display_value=disp,
                            data_type="error" if c_obj.kind == "error" else ("formula" if has_formula else c_obj.kind),
                            value_state=v_state,
                            formula_text=f_txt,
                            cached_state="not_formula" if not has_formula else ("cached" if has_cache else "missing_cache"),
                            style_id=style_id,
                            number_format=s_desc.format_code if s_desc else "",
                            region_ids=reg_ids,
                            object_ids=(),
                            provenance=f"{self.overview.file_name}!{sh.name}!{cell_coord(row_num, prev_col)}",
                            coverage_status=sh.coverage,
                            evidence_class="observed",
                            observed_value=c_obj.value,
                            cached_value=c_obj.value if (has_formula and has_cache) else None,
                        )
                    )
                    if len(batch) >= batch_size:
                        yield batch
                        batch = []

            if batch:
                yield batch

    def collect_region_dataset(
        self,
        sheet: SheetSummary,
        *,
        region: RegionInfo | None = None,
        header_row: int | None = None,
        row_budget: int = 25_000,
        include_formulas: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> RegionDataset:
        """Collect a bounded, immutable RegionDataset snapshot through the shared observation lane."""
        if not sheet.accessible or self.overview is None:
            raise AuditError("sheet_metadata", 2)
        self.verify_source_unchanged()

        reg_id = region.region_id if region else "__sheet__"
        cache_key = ("region_ds", sheet.name, reg_id, header_row, int(row_budget), bool(include_formulas))
        cached = self.resources.observation_cache.get(cache_key)
        if isinstance(cached, RegionDataset):
            return cached

        min_row = region.first_row if region else 1
        max_row = region.last_row if region else MAX_ROW
        min_col = region.first_col if region else 1
        max_col_bound = region.last_col if region else MAX_COL

        rows_by_num: dict[int, dict[int, CellInfo]] = {}
        row_order: list[int] = []
        obs_max_col = min_col
        obs_min_col = max_col_bound if region else MAX_COL + 1
        scope_truncated = False
        state_counts: dict[str, int] = {}

        with self.borrow_reader("interactive") as reader:
            target_sh = reader.sheets[sheet.index]
            if not reader.accessible(target_sh) or not target_sh.part:
                raise AuditError("sheet_metadata", 2)
            hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}
            last_row_seen = 0
            tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
            shared_anchors: dict[str, str] = {}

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

                row_map: dict[int, CellInfo] = {}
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
                    if prev_col - min_col + 1 > MAX_PREVIEW_COLS:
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
                        formula_txt = self.resources.intern_text(
                            raw_f if (raw_f.startswith("=") or raw_f.startswith("[")) else ("=" + raw_f)
                        )
                        if has_cache and c_obj.value is not None:
                            disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        elif has_cache and c_obj.kind == "text":
                            disp = str(c_obj.value or "")
                        else:
                            disp = (formula_txt if include_formulas else "")
                        kind = "error" if c_obj.kind == "error" else "formula"
                    else:
                        formula_txt = None
                        disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                        kind = c_obj.kind

                    v_state = classify_value_state(c_obj.kind, c_obj.value, c_obj.raw_numeric, formula_txt, has_cache)
                    state_counts[v_state] = state_counts.get(v_state, 0) + 1
                    s_desc = self.style_map.get(style_id) if style_id is not None else None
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
                    if prev_col < obs_min_col:
                        obs_min_col = prev_col

                if row_map:
                    rows_by_num[row_num] = row_map
                    row_order.append(row_num)

        if obs_min_col > obs_max_col:
            obs_min_col = min_col
        col_indices = tuple(range(min_col if region else obs_min_col, obs_max_col + 1))

        # Determine header row: explicit override -> region.header_row -> auto first text-dominant row
        eff_hdr: int | None = None
        if header_row is not None and header_row in rows_by_num:
            eff_hdr = header_row
        elif region is not None and region.header_row is not None and region.header_row in rows_by_num:
            eff_hdr = region.header_row
        elif len(row_order) >= 2:
            r0 = row_order[0]
            r0_cells = rows_by_num[r0].values()
            txt_cnt = sum(1 for c in r0_cells if c.kind == "text" and c.formula is None)
            if txt_cnt >= max(1, len(rows_by_num[r0]) // 2):
                eff_hdr = r0

        used_hdrs: dict[str, int] = {}
        headers_out: list[str] = []
        hdr_map = rows_by_num.get(eff_hdr, {}) if eff_hdr is not None else {}
        for c_idx in col_indices:
            if eff_hdr is not None and c_idx in hdr_map and hdr_map[c_idx].display.strip():
                base = hdr_map[c_idx].display.strip()[:80]
            elif region and region.headers and 0 <= (c_idx - region.first_col) < len(region.headers):
                base = region.headers[c_idx - region.first_col].strip()[:80] or col_letter(c_idx)
            else:
                base = f"col_{col_letter(c_idx)}"
            cnt = used_hdrs.get(base, 0) + 1
            used_hdrs[base] = cnt
            headers_out.append(base if cnt == 1 else f"{base}_{cnt}")

        data_row_nums = [r for r in row_order if r != eff_hdr]
        rows_out: list[tuple[CellInfo, ...]] = []
        for r_num in data_row_nums:
            rm = rows_by_num[r_num]
            rows_out.append(
                tuple(
                    rm.get(c)
                    or CellInfo(
                        row=r_num,
                        col=c,
                        coord=cell_coord(r_num, c),
                        display="",
                        value=None,
                        raw_value=None,
                        formula=None,
                        has_cached_value=True,
                        kind="empty",
                        value_state="empty",
                    )
                    for c in col_indices
                )
            )

        cov_status = (
            "leading_region"
            if (scope_truncated or sheet.coverage in ("leading_region", "partial", "metadata"))
            else "exact"
        )
        ds = RegionDataset(
            workbook_sha=self.overview.sha256_prefix,
            file_name=self.overview.file_name,
            sheet_name=sheet.name,
            region_id=reg_id,
            region_name=region.name if region else sheet.name,
            cell_range=region.cell_range if region else (sheet.declared_dimension or "Full sheet"),
            headers=tuple(headers_out),
            col_indices=col_indices,
            row_numbers=tuple(data_row_nums),
            rows=tuple(rows_out),
            header_row=eff_hdr,
            detected_kind=region.region_kind if region else "worksheet",
            projection_mode="raw_region",
            interpretation_status=region.interpretation_status if region else "observed",
            inspected_rows=len(data_row_nums),
            total_rows_estimate=max(len(data_row_nums), (region.row_count if region else sheet.observed_rows)),
            coverage_status=cov_status,
            scope_truncated=scope_truncated,
            value_state_counts=state_counts,
        )
        est_bytes = 4096 + len(rows_out) * max(1, len(col_indices)) * 128
        if est_bytes <= 24 * 1024 * 1024:
            self.resources.observation_cache.put(cache_key, ds, est_bytes)
        return ds

    def _dispose_now(self) -> None:
        with self._ref_lock:
            if self._disposed:
                return
            self._disposed = True
        with self._interactive_lock:
            if self._interactive_stack is not None:
                try:
                    self._interactive_stack.close()
                except Exception:
                    pass
                self._interactive_stack = None
            self._interactive_reader = None
        with self._bg_lock:
            self.scan_outputs.clear()
            self.resources.clear_workbook_caches()
            try:
                self._stack.close()
            except Exception:
                pass
            self._stream = None
            self.package = None
            self.reader = None

    def _dispose_async(self) -> None:
        t = threading.Thread(target=self._dispose_now, name="ExcelLens-SessionDispose", daemon=True)
        self._dispose_thread = t
        t.start()

    def wait_disposed(self, timeout: float = 1.0) -> None:
        t = getattr(self, "_dispose_thread", None)
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
        if not self._disposed and self._active_borrows == 0:
            self._dispose_now()

    def request_close(self) -> None:
        """Non-blocking session disposal safe to call from the GUI thread."""
        should_dispose = False
        with self._ref_lock:
            if self._disposed:
                self.closed = True
                self._closing = True
                return
            self._closing = True
            self.closed = True
            if self._active_borrows == 0:
                should_dispose = True
        if should_dispose:
            self._dispose_async()

    def close(self) -> None:
        """Close session resources safely without blocking if readers are still active."""
        should_sync = False
        with self._ref_lock:
            if self._disposed:
                self.closed = True
                self._closing = True
                return
            self._closing = True
            self.closed = True
            if self._active_borrows == 0:
                should_sync = True
        if should_sync:
            self._dispose_now()
