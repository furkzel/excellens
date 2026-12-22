"""Shared read-only WorkbookSession, style descriptors, and P04 observation contracts."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import datetime as _dt
from decimal import Decimal as _Decimal
from .presentation import general_number
import os
from pathlib import Path
import threading
import time
from typing import Any
import uuid

from src.extractor import MAX_COL, MAX_ROW, WorkbookReader, coord, hidden, integer, local, q, rectangle
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, DefusedXMLParser, DefusedXmlException, Package, digest
from src.storage import SourceStats, SourceStream, explain, is_disconnected, is_network

from .models import (
    CellInfo,
    NamedRangeInfo,
    RegionInfo,
    SheetPage,
    SheetSummary,
    WorkbookOverview,
)
from .native_adapter import (
    NativeCapabilityStatus,
    SheetSnapshot,
    SnapshotCell,
    WorkbookSnapshot,
    SnapshotBudget,
    build_native_snapshot,
    build_python_snapshot,
    probe_native_engine,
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
    # Module-level aliases: a per-cell import pays the Shiboken import hook once PySide6 is loaded.
    date, datetime, time, timedelta, Decimal = _dt.date, _dt.datetime, _dt.time, _dt.timedelta, _Decimal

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
        # Excel General: 15 significant digits, so stored binary residue does not reach the UI.
        return general_number(value, raw_numeric) or "0"
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return general_number(value) or str(value)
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
        adaptive: bool = False,
        metadata_ready=None,
        priority_sheet: str | None = None,
        native_enabled: bool = True,
        progress_cb: Callable[[str, int, int, str], None] | None = None,
        defer_final_digest: bool = False,
    ) -> None:
        """defer_final_digest is for a caller that keeps a network session private and calls
        verify_digest itself before it publishes anything from the session."""
        self.path = path
        self.priority_sheet = priority_sheet
        self.adaptive = adaptive
        self._metadata_ready = metadata_ready
        self._native_enabled = native_enabled
        self._progress_cb = progress_cb
        self._session_id = uuid.uuid4().hex
        self.coverage_revision = 0
        self.relation_reports = {}
        self._relation_bytes = 0
        self.snapshot: WorkbookSnapshot | None = None
        self.snapshot_revision = 0
        self.backend_name = "python"
        self.backend_reason = "not_initialized"
        self.engine_version = ""
        self.capability_status: NativeCapabilityStatus | None = None
        from .singleflight import SingleFlight
        self._flights = SingleFlight()
        from .resources import automatic_limits
        self.remote = is_network(path)
        self.io_stats = SourceStats()
        self._private = self.remote and defer_final_digest
        self._source_stream: SourceStream | None = None
        self._opening_stat = path.stat() if self.remote and auto_open else None
        self.limits = limits or automatic_limits(
            path, resource_manager.config.resource_profile if resource_manager else "automatic",
            self._opening_stat.st_size if self._opening_stat else None)
        self._working_cache = None
        self._plan_cache = None
        self.working_hits = self.working_builds = 0
        self._working_lock = threading.Lock()
        self._source_invalid = False
        self.lang = lang
        self.resources = resource_manager or ResourceManager()
        self.session_gen = session_gen
        self._bg_lock = threading.RLock()
        self.lock = self._bg_lock  # backward-compatible alias
        self._interactive_lock = threading.RLock()
        self._analysis_lock = threading.RLock()
        self._analysis_reader = self._analysis_stack = None
        self._ref_lock = threading.Lock()
        self._active_borrows = 0
        self._closing = False
        self._disposed = False
        self._dispose_done = threading.Event()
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
        self.resources.register_session(self)
        if auto_open:
            try:
                self._open(cancel_event=cancel_event)
            except BaseException:
                self.closed = self._closing = True
                try:
                    if self.snapshot is not None:
                        self.snapshot.close()
                    self._stack.close()
                finally:
                    self._disposed = True
                    self.resources.retire_session(self)
                    self._dispose_done.set()
                raise

    def _emit_progress(self, stage: str, current: int, total: int, detail: str = "") -> None:
        if self._progress_cb is not None:
            try:
                self._progress_cb(stage, current, total, detail)
            except Exception:
                pass

    def _check_cancel(self, cancel_event: threading.Event | None) -> None:
        if self._closing or self.closed or (cancel_event is not None and cancel_event.is_set()):
            raise AuditError("cancelled", 130)

    def _open(self, cancel_event: threading.Event | None = None) -> None:
        self._check_cancel(cancel_event)
        began = time.monotonic()

        def mark(stage: str) -> None:
            nonlocal began
            now = time.monotonic()
            self.io_stats.stages[stage] = now - began
            began = now

        self._emit_progress("open", 0, 1, self.path.name)
        st = self._opening_stat or self.path.stat()
        stream = self._stack.enter_context(self.path.open("rb", buffering=0) if self.remote else self.path.open("rb"))
        self._source_id = os.fstat(stream.fileno())
        if not os.path.samestat(st, self._source_id):
            raise AuditError("source_changed", 2)
        self._check_cancel(cancel_event)
        mark("open")
        report = self._byte_progress("read")
        report(0, st.st_size)
        if self.remote:
            raw = stream
            stream = self._remote_stream(raw, self._source_id, self._stack)
            self._source_stream = stream
            self.source_digest = stream.load(lambda: self._check_cancel(cancel_event), report)
            self._same_version(self._source_id, os.fstat(raw.fileno()))
        else:
            self.source_digest = digest(stream, self.limits.archive_bytes, lambda: self._check_cancel(cancel_event),
                                        lambda done: report(done, st.st_size))
        self._stream = stream
        sha_prefix = self.source_digest[:6].hex()
        self._check_cancel(cancel_event)
        mark("read")
        self._emit_progress("zip", 0, 1, self.path.name)
        package = self._stack.enter_context(Package(stream, self.limits))
        self.package = package
        package.check = lambda: self._check_cancel(cancel_event)
        package.snapshot_budget = SnapshotBudget(self.resources)
        self._stack.callback(package.snapshot_budget.close)
        package.desktop = True
        package.adaptive = self.adaptive
        package.metadata_ready = self._metadata_ready
        if self.adaptive:
            package.priority_sheet = self.priority_sheet
        mark("zip")
        self._emit_progress("authorize", 0, 2, self.path.name)
        cap = probe_native_engine(native_enabled=self._native_enabled)
        self.capability_status = cap
        self.backend_name = cap.backend if not self.adaptive else "python"
        self.backend_reason = cap.reason if not self.adaptive else "legacy_adaptive"
        self.engine_version = cap.engine_version if not self.adaptive else "python-adaptive"

        policy = Policy(
            mode="architecture",
            report_policy="internal",
            allow_visible_shared_strings=True,
        )
        result = AnalysisResult(mode="architecture", limits=self.limits, report_policy="internal")
        reader = WorkbookReader(package, policy, result, self._stack)
        self._check_cancel(cancel_event)

        if cap.available and not self.adaptive:
            # The pinned fused engine validates complete worksheet streams before publication.
            reader.load_metadata(defer_names=True)
            package.metadata_ready = self._metadata_ready = None
            self.reader = reader
            mark("metadata")
            self._emit_progress("authorize", 2, 2, self.path.name)
            self._emit_progress("scan", 0, 1, self.path.name)
            self.snapshot = build_native_snapshot(
                package,
                reader,
                source_digest=self.source_digest,
                session_id=self._session_id,
                session_gen=self.session_gen,
                resources=self.resources,
                capability=cap,
                cancel_event=cancel_event,
                progress_cb=lambda done, tot, sname: self._emit_progress("scan", done, tot, sname),
            )
            self._emit_progress("publish", 1, 1, self.path.name)
            self.snapshot_revision = self.snapshot.revision
            self.backend_name = self.snapshot.backend
            self.backend_reason = self.snapshot.backend_reason
            self.engine_version = self.snapshot.engine_version
            package.check = lambda: self._check_cancel(None)
            self.strings_loaded = True
        else:
            reader.load()
            package.metadata_ready = self._metadata_ready = None
            package.check = lambda: self._check_cancel(None)
            if "shared_string_budget" in result.partial:
                raise AuditError("shared_string_budget")
            self.strings_loaded = True
            self.reader = reader
            self._emit_progress("authorize", 2, 2, self.path.name)
            if not self.adaptive:
                self._emit_progress("scan", 0, max(1, len(reader.sheets)), self.path.name)
                self.snapshot = build_python_snapshot(
                    package,
                    reader,
                    source_digest=self.source_digest,
                    session_id=self._session_id,
                    reason=self.backend_reason,
                    cancel_event=cancel_event,
                    progress_cb=lambda done, tot, sname: self._emit_progress("scan", done, tot, sname),
                )
                self.snapshot_revision = self.snapshot.revision

        self._check_cancel(cancel_event)
        mark("scan")
        if not self._private:
            self.verify_digest(cancel_event)
        self.style_map = _parse_style_descriptors(reader, self.resources)

        self.overview = self._summarize(reader, st, sha_prefix, cancel_event)
        self.resources.ensure_xray_capacity(len(self.overview.sheets))
        self.verify_source_unchanged()
        mark("inventory")

    def _remote_stream(self, raw, st, stack: ExitStack) -> SourceStream:
        if st.st_size > self.limits.archive_bytes:
            raise AuditError("archive_limit")
        stream = SourceStream(raw, st.st_size, self.resources, self.io_stats)
        stack.callback(stream.close)
        return stream

    @staticmethod
    def _same_version(before, after) -> None:
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise AuditError("source_changed", 2)

    def _byte_progress(self, stage: str) -> Callable[[int, int], None]:
        """Report consumed bytes at most ten times per second."""
        last = 0.0

        def report(done: int, total: int) -> None:
            nonlocal last
            now = time.monotonic()
            if done in (0, total) or now - last >= 0.1:
                last = now
                self._emit_progress(stage, done, total, self.path.name)

        return report

    def release_source_buffer(self) -> None:
        """Free the retained compressed bytes. Later readers use the original file."""
        if self._source_stream is not None:
            self._source_stream.release_backing()

    def _summarize(self, reader, st, sha_prefix, cancel_event):
        from src.v2.inventory import build_workbook_inventory
        package, result = reader.package, reader.result

        self._check_cancel(cancel_event)
        inv = build_workbook_inventory(reader, result=result)

        sheets: list[SheetSummary] = []
        total_tables = 0
        for idx, sh in enumerate(reader.sheets):
            acc = reader.accessible(sh)
            reason = "" if acc else _restriction_reason(reader.workbook_protected, sh, lang=self.lang)
            if sh.part in getattr(reader, "pending_parts", ()):
                reason = "validation_pending"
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

        return WorkbookOverview(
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
            has_external_connections=bool(reader.counts.get("connection_parts") or reader.counts.get("external_refs") or reader.counts.get("external_workbooks")),
            has_vba=bool(reader.counts.get("vba")),
            has_power_query=bool(reader.counts.get("power_query")),
            has_data_model=bool(reader.counts.get("data_model")),
            named_ranges=named_ranges,
            inventory_counts=dict(inv.status_counts),
            stage="partial" if getattr(reader, "pending_parts", None) else "opened",
            coverage_note=("Doğrulama bekleniyor" if self.lang == "tr" else "Validation pending")
                          if getattr(reader, "pending_parts", None) else "",
            source_mtime_ns=st.st_mtime_ns,
            source_size_snapshot=st.st_size,
        )

    def initial_sheet(self):
        from .admission import choose_first
        candidates = [(s.name, s.xml_size_bytes) for s in self.overview.sheets if s.accessible]
        name = choose_first(candidates, self.priority_sheet)
        return self.get_sheet(name) if name else None

    def complete_validation(self, cancel_event=None, yield_event=None, requested=None):
        """Build a private revision under the background lease, then swap both lanes."""
        from copy import copy, deepcopy
        from src.extractor import Strings
        with self.borrow_reader("background") as current:
            if not getattr(current, "pending_parts", None):
                return self.overview
            self.verify_source_unchanged()
            reader = copy(current)
            reader.sheets = deepcopy(current.sheets)
            reader.table_cache = dict(current.table_cache)
            reader.sheet_rules = dict(getattr(current, "sheet_rules", {}))
            reader.defined = []
            reader.counts = current.counts.copy()
            reader.result = copy(current.result)
            reader.result.partial = current.result.partial - {"pending_validation"}
            reader._visible_indices = copy(current._visible_indices)
            reader.strings = Strings(self.limits, reader.policy.scratch, self._stack, reader.result)
            package = reader.package
            previous = package.check
            def checkpoint():
                self._check_cancel(cancel_event)
                while yield_event is not None and yield_event.is_set():
                    self._check_cancel(cancel_event)
                    time.sleep(0.01)
            package.check = checkpoint
            try:
                reader._authorize(resume=True, requested=requested)
                if "shared_string_budget" in reader.result.partial:
                    raise AuditError("shared_string_budget")
                updated = self._summarize(reader, self._source_id, self.overview.sha256_prefix, cancel_event)
            finally:
                package.check = previous
                package.string_scope = None
            # Lock order on revision publication: background, analysis, page.
            with self._analysis_lock, self._interactive_lock:
                self._check_cancel(cancel_event)
                self.verify_source_unchanged()
                for old in self.overview.sheets:
                    if old.part not in current.pending_parts:
                        updated.sheets[old.index] = old
                for ir in (self._interactive_reader, self._analysis_reader):
                    if ir is None:
                        continue
                    ir.sheets, ir.strings = reader.sheets, reader.strings
                    ir.defined, ir.table_cache = reader.defined, reader.table_cache
                    ir.counts = reader.counts
                self.reader = reader
                self.overview = updated
                self.coverage_revision += 1
                return updated

    def _ensure_interactive_reader(self, analysis=False) -> WorkbookReader:
        """Return an independent read-only WorkbookReader sharing immutable metadata when safe."""
        if self.reader is None:
            raise AuditError("unsupported_workbook", 2)
        existing = self._analysis_reader if analysis else self._interactive_reader
        if existing is not None:
            return existing
        stack = ExitStack()
        try:
            stream = stack.enter_context(self.path.open("rb", buffering=0) if self.remote else self.path.open("rb"))
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(self._source_id, opened):
                raise AuditError("source_changed", 2)
            if self.remote:
                stream = self._remote_stream(stream, opened, stack)
            pkg = stack.enter_context(Package(stream, self.limits))
            # The two foreground lanes share the former foreground budget.
            def check_budget():
                self._check_cancel(None)
                peer = self._interactive_reader if analysis else self._analysis_reader
                if peer:
                    if pkg.read_bytes + peer.package.read_bytes > self.limits.read_bytes:
                        raise AuditError("read_limit")
                    if pkg.nodes + peer.package.nodes > self.limits.xml_nodes:
                        raise AuditError("xml_limit")
            pkg.check = check_budget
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
            if analysis:
                self._analysis_stack, self._analysis_reader = stack, ir
            else:
                self._interactive_stack, self._interactive_reader = stack, ir
            return ir
        except BaseException:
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
                analysis = lane == "analysis"
                with self._analysis_lock if analysis else self._interactive_lock:
                    self._check_cancel(None)
                    yield self._ensure_interactive_reader(analysis)
        finally:
            should_dispose = False
            with self._ref_lock:
                self._active_borrows = max(0, self._active_borrows - 1)
                if self._closing and self._active_borrows == 0 and not self._disposed:
                    should_dispose = True
            if should_dispose:
                self._dispose_async()

    def verify_digest(self, cancel_event=None):
        try:
            self._verify_digest(cancel_event)
        except OSError as exc:
            raise explain(exc, self.path)

    def _verify_digest(self, cancel_event):
        """Read the live original again. The retained buffer is never used here."""
        began = previous = time.monotonic()
        counted = 0
        report = self._byte_progress("final")

        def progress(done):
            nonlocal previous, counted
            self.io_stats.add(done - counted, previous)
            previous, counted = time.monotonic(), done
            report(done, max(done, self._source_id.st_size))

        with (self.path.open("rb", buffering=0) if self.remote else self.path.open("rb")) as stream:
            if (not os.path.samestat(self._source_id, os.fstat(stream.fileno()))
                    or digest(stream, self.limits.archive_bytes, lambda: self._check_cancel(cancel_event),
                              progress) != self.source_digest):
                self._source_invalid = True
                if self.snapshot is not None:
                    self.snapshot.invalidate()
                raise AuditError("source_changed", 2)
        self.io_stats.digests += 1
        self.io_stats.stages["final_digest"] = time.monotonic() - began
        self._private = False

    def remember_relations(self, key, report):
        """Session lifetime, charged to the existing aggregate snapshot budget."""
        if key not in self.relation_reports:
            size = 4096 + 4 * (len(repr(key)) + len(repr(report)))
            self.resources.adjust_usage("snapshot", size)
            self._relation_bytes += size
        self.relation_reports[key] = report

    def verify_source_unchanged(self, force: bool = False) -> None:
        if self.overview is None:
            return
        now = time.monotonic()
        if self._source_invalid:
            raise AuditError("source_changed", 2)
        if self._private and not force and now - self._last_stat_check_ts < 1.0:
            return  # Nothing is published before verify_digest, so adjacent checks share one query.
        try:
            st = self.path.stat()
        except OSError as exc:
            if is_disconnected(exc):
                # Unverifiable is not changed. Refuse this operation and keep the snapshot for a retry.
                raise AuditError("network_unavailable", 2) from exc
            self._source_invalid = True
            if self.snapshot is not None:
                self.snapshot.invalidate()
            self.resources.clear_workbook_caches()
            raise AuditError("source_changed", 2) from exc
        if (
            not os.path.samestat(self._source_id, st)
            or st.st_mtime_ns != self.overview.source_mtime_ns
            or st.st_size != self.overview.source_size_snapshot
        ):
            self._source_invalid = True
            if self.snapshot is not None:
                self.snapshot.invalidate()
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
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> SheetPage | None:
        key = (self.session_gen, id(self), sheet_name, page_index, page_size, include_formulas, repr(region))
        return self.resources.page_cache.get(key)

    def put_cached_page(
        self,
        sheet_name: str,
        page_index: int,
        include_formulas: bool,
        region: RegionInfo | None,
        page: SheetPage,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        key = (self.session_gen, id(self), sheet_name, page_index, page_size, include_formulas, repr(region))
        self.resources.page_cache.put(key, page, estimate_page_bytes(page))

    def _snapshot_cell_to_cell_info(
        self,
        sc: SnapshotCell,
        shared_anchors: dict[str, str],
        *,
        include_formulas: bool = True,
        no_cache_prefix: bool = False,
    ) -> CellInfo:
        has_formula = sc.formula is not None
        has_cache = sc.has_cached_value if has_formula else True
        if has_formula:
            raw_f = str(sc.formula or "")
            if sc.formula_kind == "shared" and sc.shared_index:
                if raw_f:
                    shared_anchors[sc.shared_index] = raw_f
                elif sc.anchor:
                    raw_f = f"{sc.anchor}  [shared #{sc.shared_index}]"
                elif sc.shared_index in shared_anchors:
                    raw_f = f"{shared_anchors[sc.shared_index]}  [shared #{sc.shared_index}]"
                else:
                    raw_f = f"[shared formula #{sc.shared_index}]"
            formula_txt = self.resources.intern_text(
                raw_f if (raw_f.startswith("=") or raw_f.startswith("[")) else ("=" + raw_f)
            )
            if has_cache and sc.value is not None:
                disp = format_cell_display(sc.kind, sc.value, sc.raw_numeric)
            elif has_cache and sc.kind == "text":
                disp = str(sc.value or "")
            elif no_cache_prefix:
                disp = f"[no cache] {formula_txt}"
            else:
                disp = formula_txt if include_formulas else ""
            kind = "error" if sc.kind == "error" else "formula"
        else:
            formula_txt = None
            disp = format_cell_display(sc.kind, sc.value, sc.raw_numeric)
            kind = sc.kind

        v_state = classify_value_state(sc.kind, sc.value, sc.raw_numeric, formula_txt, has_cache)
        s_desc = self.style_map.get(sc.style_id) if sc.style_id is not None else None
        return CellInfo(
            row=sc.row,
            col=sc.col,
            coord=cell_coord(sc.row, sc.col),
            display=disp,
            value=sc.value,
            raw_value=sc.raw_numeric,
            formula=formula_txt,
            has_cached_value=has_cache,
            kind=kind,
            value_state=v_state,
            style_id=sc.style_id,
            number_format=s_desc.format_code if s_desc else "",
        )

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
        """Read a bounded worksheet page using page cache first, then shared WorkbookSnapshot, else WorkbookReader."""
        if not sheet.accessible:
            raise AuditError("sheet_metadata", 2)
        if self.overview is None or self.reader is None:
            raise AuditError("unsupported_workbook", 2)

        self.verify_source_unchanged()
        page_idx = max(0, page_index)
        cached = self.get_cached_page(sheet.name, page_idx, include_formulas, region, page_size)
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

        sheet_snap = self.snapshot.get_sheet(sheet.name) if self.snapshot is not None else None
        if sheet_snap is not None and sheet_snap.accessible:
            raw_rows: dict[int, dict[int, CellInfo]] = {}
            max_col = min_col
            shared_anchors: dict[str, str] = {}
            # Native pages carry their own shared anchor, even after a random seek.
            if start_row > 1 and sheet_snap.native_rows is None:
                for _, row_cells in sheet_snap.iter_rows(1, start_row - 1):
                    self._check_cancel(cancel_event)
                    for sc in row_cells:
                        if sc.formula is not None and sc.formula_kind == "shared" and sc.shared_index and sc.formula:
                            shared_anchors[sc.shared_index] = sc.formula

            for row_num, row_cells in sheet_snap.iter_rows(start_row, end_row):
                self._check_cancel(cancel_event)
                row_map: dict[int, CellInfo] = {}
                for sc in row_cells:
                    if sc.col < min_col:
                        continue
                    if max_col_bound is not None and sc.col > max_col_bound:
                        continue
                    if sc.col > max_col:
                        max_col = sc.col
                    row_map[sc.col] = self._snapshot_cell_to_cell_info(
                        sc, shared_anchors, include_formulas=include_formulas, no_cache_prefix=True
                    )
                if row_map:
                    raw_rows[row_num] = row_map

            from .reader import _build_sheet_page_from_rows

            last_phys_row = sheet_snap.max_row
            reached_eof = end_row >= last_phys_row
            total_exact = (
                (region.last_row - region.first_row + 1)
                if region is not None
                else max(last_phys_row, sheet.observed_rows)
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
                total_rows_estimate=total_exact,
                total_rows_exact=total_exact,
                reader_used=f"{self.backend_name}_snapshot",
                formulas_loaded=True,
                region=region,
            )
            self.verify_source_unchanged()
            if not (cancel_event and cancel_event.is_set()):
                self.put_cached_page(sheet.name, page_idx, include_formulas, region, page, page_size)
            return page

        from src.security import FORMULA_PREFIX
        def retain_row(attrs):
            if hidden(attrs):
                return False
            if start_row > 1 and "r" in attrs and (integer(attrs["r"], 1, MAX_ROW) or MAX_ROW) < start_row:
                return FORMULA_PREFIX
            return True

        # Keep previews on the validated handle, including values-only pages.
        with self.borrow_reader("interactive") as reader:
            target_sh = reader.sheets[sheet.index]
            if not reader.accessible(target_sh) or not target_sh.part:
                raise AuditError("sheet_metadata", 2)

            hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}
            raw_rows = {}
            max_col = min_col
            last_row_seen = 0
            reached_eof = True
            tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
            shared_anchors = {}

            for path_nodes, elem in reader.spreadsheet(
                target_sh.part,
                "worksheet",
                retain=("sheetData/row",),
                conditional={"sheetData/row": retain_row},
            ):
                self._check_cancel(cancel_event)
                row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row_seen + 1
                if row_num is None or not last_row_seen < row_num <= MAX_ROW:
                    raise AuditError("row_order", 2)
                last_row_seen = row_num
                if row_num < start_row:
                    ns = path_nodes[-1][1:].split("}", 1)[0]
                    col = 0
                    for child in elem.iterfind(q(ns, "c")):
                        loc = coord(child.get("r")) if "r" in child.attrib else (row_num, col + 1)
                        if not loc or loc[0] != row_num or not col < loc[1] <= MAX_COL:
                            raise AuditError("cell_order", 2)
                        col = loc[1]
                        if col in hidden_cols or not len(child):
                            continue
                        f = child.find(q(ns, "f"))
                        if f is not None and f.get("t") == "shared" and f.get("si") and f.text:
                            shared_anchors[f.get("si")] = f.text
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
        self.verify_source_unchanged()
        if not (cancel_event and cancel_event.is_set()):
            self.put_cached_page(sheet.name, page_idx, include_formulas, region, page, page_size)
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

        sheet_snap = self.snapshot.get_sheet(sheet_name) if self.snapshot is not None else None
        if sheet_snap is not None and sheet_snap.accessible:
            shared_anchors: dict[str, str] = {}
            batch: list[CellObservation] = []
            for row_num, row_cells in sheet_snap.iter_rows(r_lo, r_hi):
                self._check_cancel(cancel_event)
                for sc in row_cells:
                    if sc.col < c_lo or sc.col > c_hi:
                        continue
                    has_formula = sc.formula is not None
                    if sc.kind == "blank" and not has_formula:
                        continue
                    ci = self._snapshot_cell_to_cell_info(
                        sc, shared_anchors, include_formulas=True, no_cache_prefix=False
                    )
                    has_cache = ci.has_cached_value
                    disp = format_cell_display(sc.kind, sc.value, sc.raw_numeric) if (not has_formula or has_cache) else ""
                    reg_ids = tuple(
                        r.region_id
                        for r in sh.regions
                        if r.first_row <= row_num <= r.last_row and r.first_col <= sc.col <= r.last_col
                    )
                    batch.append(
                        CellObservation(
                            workbook_sha=self.overview.sha256_prefix,
                            sheet_alias=sh.alias,
                            sheet_name=sh.name,
                            row=row_num,
                            col=sc.col,
                            coord=ci.coord,
                            raw_value=sc.raw_numeric if sc.raw_numeric is not None else (str(sc.value) if sc.value is not None else None),
                            display_value=disp,
                            data_type="error" if sc.kind == "error" else ("formula" if has_formula else sc.kind),
                            value_state=ci.value_state,
                            formula_text=ci.formula,
                            cached_state="not_formula" if not has_formula else ("cached" if has_cache else "missing_cache"),
                            style_id=ci.style_id,
                            number_format=ci.number_format,
                            region_ids=reg_ids,
                            object_ids=(),
                            provenance=f"{self.overview.file_name}!{sh.name}!{ci.coord}",
                            coverage_status=sh.coverage,
                            evidence_class="observed",
                            observed_value=sc.value,
                            cached_value=sc.value if (has_formula and has_cache) else None,
                        )
                    )
                    if len(batch) >= batch_size:
                        yield batch
                        batch = []
            if batch:
                yield batch
            return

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
        reg_id = region.region_id if region else "__sheet__"
        cache_key = ("region_ds_v2", self.source_digest, self.session_gen, id(self), sheet.part,
                     sheet.index, sheet.name, repr(region), header_row, int(row_budget), bool(include_formulas))
        def check():
            self._check_cancel(cancel_event)
            self.verify_source_unchanged()

        return self._flights.run(
            cache_key, lambda: self.resources.observation_cache.get(cache_key),
            lambda: self._materialize_region(sheet, region, header_row, row_budget,
                                             include_formulas, cancel_event, cache_key, reg_id), check)

    def _materialize_region(self, sheet, region, header_row, row_budget,
                            include_formulas, cancel_event, cache_key, reg_id):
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

        sheet_snap = self.snapshot.get_sheet(sheet.name) if self.snapshot is not None else None
        if sheet_snap is not None and sheet_snap.accessible:
            shared_anchors: dict[str, str] = {}
            cells_held = widest_row = 0
            cell_budget_bytes = self.resources.available_bytes()
            def plain(row, col, kind, value, raw, style_id):
                desc = self.style_map.get(style_id) if style_id is not None else None
                return CellInfo(row=row, col=col, coord=cell_coord(row, col), value=value, raw_value=raw,
                                kind=kind, display=format_cell_display(kind, value, raw), formula=None,
                                has_cached_value=True, value_state=classify_value_state(kind, value, raw, None, True),
                                style_id=style_id, number_format=desc.format_code if desc else "")

            source = (sheet_snap.native_rows(sheet_snap.sheet_alias, min_row, max_row,
                                             columns=(min_col, max_col_bound), plain=plain)
                      if sheet_snap.native_rows else sheet_snap.iter_rows(min_row, max_row))
            for row_num, row_cells in source:
                if cancel_event and cancel_event.is_set():
                    raise AuditError("cancelled", 130)
                if len(row_order) >= row_budget:
                    scope_truncated = True
                    break
                row_map: dict[int, CellInfo] = {}
                for sc in row_cells:
                    if sc.col < min_col or sc.col > max_col_bound:
                        continue
                    if sc.col - min_col + 1 > MAX_PREVIEW_COLS:
                        scope_truncated = True
                        continue
                    ci = sc if isinstance(sc, CellInfo) else self._snapshot_cell_to_cell_info(
                        sc, shared_anchors, include_formulas=include_formulas, no_cache_prefix=False
                    )
                    state_counts[ci.value_state] = state_counts.get(ci.value_state, 0) + 1
                    row_map[sc.col] = ci
                    if sc.col > obs_max_col:
                        obs_max_col = sc.col
                    if sc.col < obs_min_col:
                        obs_min_col = sc.col
                if row_map:
                    rows_by_num[row_num] = row_map
                    row_order.append(row_num)
                    cells_held += len(row_map)
                    widest_row = max(widest_row, len(row_map))
                    if (cells_held - widest_row) * 320 > cell_budget_bytes:
                        raise AuditError("cell_budget")
        else:
            with self.borrow_reader("analysis") as reader:
                target_sh = reader.sheets[sheet.index]
                if not reader.accessible(target_sh) or not target_sh.part:
                    raise AuditError("sheet_metadata", 2)
                hidden_cols = {c for lo, hi in target_sh.hidden_columns for c in range(lo, hi + 1)}
                last_row_seen = 0
                tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
                shared_anchors = {}
                cells_held = widest_row = 0
                cell_budget_bytes = self.resources.available_bytes()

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
                        if prev_col - min_col + 1 > MAX_PREVIEW_COLS:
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
                        cells_held += len(row_map)
                        widest_row = max(widest_row, len(row_map))
                        if (cells_held - widest_row) * 320 > cell_budget_bytes:
                            raise AuditError("cell_budget")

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
            while (base if cnt == 1 else f"{base}_{cnt}") in headers_out:
                cnt += 1
            used_hdrs[base] = cnt
            headers_out.append(base if cnt == 1 else f"{base}_{cnt}")

        data_row_nums = [r for r in row_order if r != eff_hdr]
        if len(data_row_nums) * len(col_indices) * 320 > cell_budget_bytes:
            raise AuditError("cell_budget")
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
            if scope_truncated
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
        self.verify_source_unchanged()
        self._check_cancel(cancel_event)
        est_bytes = 4096 + len(rows_out) * max(1, len(col_indices)) * 384
        if est_bytes <= 24 * 1024 * 1024:
            self.resources.observation_cache.put(cache_key, ds, est_bytes)
        return ds

    def _dispose_now(self) -> None:
        with self._ref_lock:
            if self._disposed:
                return
            self._disposed = True
        try:
            self._release_owned()
        finally:
            self.resources.retire_session(self)
            self._dispose_done.set()

    def _release_owned(self) -> None:
        with self._analysis_lock:
            if self._analysis_stack is not None:
                try:
                    self._analysis_stack.close()
                except Exception:
                    pass  # A handle on a lost share may fail to close. Continue with the reservations.
                self._analysis_stack = self._analysis_reader = None
        with self._interactive_lock:
            if self._interactive_stack is not None:
                try:
                    self._interactive_stack.close()
                except Exception:
                    pass
                self._interactive_stack = None
            self._interactive_reader = None
        with self._bg_lock:
            self._working_cache = None
            self._plan_cache = None
            self.relation_reports.clear()
            self.resources.adjust_usage("snapshot", -self._relation_bytes)
            self._relation_bytes = 0
            self.scan_outputs.clear()
            if self.snapshot is not None:
                self.snapshot.close()
                self.snapshot = None
            try:
                self._stack.close()
            except Exception:
                pass
            self._stream = self._source_stream = None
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
