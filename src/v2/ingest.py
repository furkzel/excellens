"""Single-pass, bounded, security-gated OpenXML ingestion and CanonicalBatch representation."""
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Iterator
from xml.etree.ElementTree import ParseError

from src.capabilities import CapabilityEntry, CapabilityState
from src.contracts import (
    CancellationToken,
    CellRecord,
    IngestionChunk,
    IngestionEngine,
    IngestionRequest,
    SheetDescriptor,
    SourceDigest,
    WorkbookEnvelope,
)
from src.extractor import (
    MAIN,
    MAX_COL,
    MAX_ROW,
    NUMERIC,
    REL,
    SHEET_FLAGS,
    WorkbookReader,
    coord,
    decode_date_serial,
    hidden,
    integer,
    protection_active,
    q,
    rectangle,
)
from src.models import AnalysisResult, Cell, Limits, Policy, Row, Sheet
from src.security import AuditError, DefusedXMLParser, DefusedXmlException, Package, digest

try:
    from xml.parsers.expat import ExpatError
except ImportError:  # pragma: no cover
    ExpatError = Exception


@dataclass(slots=True)
class IngestionCounters:
    """Six strictly separated accounting counters for R01 ingestion."""

    physical_positions_budgeted: int = 0
    authorized_cells_observed: int = 0
    cells_interpreted: int = 0
    cells_assigned_to_regions: int = 0
    cells_exported: int = 0
    restricted_scope_present: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "physical_positions_budgeted": self.physical_positions_budgeted,
            "authorized_cells_observed": self.authorized_cells_observed,
            "cells_interpreted": self.cells_interpreted,
            "cells_assigned_to_regions": self.cells_assigned_to_regions,
            "cells_exported": self.cells_exported,
            "restricted_scope_present": self.restricted_scope_present,
            "hidden_cell_count": "restricted_not_disclosed" if self.restricted_scope_present else 0,
        }


@dataclass(slots=True)
class CanonicalBatch:
    """Compact columnar cell batch preserving full source provenance without per-cell dataclasses."""

    source_sha256: str
    sheet_alias: str
    date1904: bool
    chunk_index: int
    row_numbers: list[int] = field(default_factory=list)
    row_slices: list[tuple[int, int]] = field(default_factory=list)  # (start_idx, end_idx) per row
    cols: list[int] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    values: list[object] = field(default_factory=list)
    raw_types: list[str] = field(default_factory=list)
    raw_values: list[str | None] = field(default_factory=list)
    styles: list[int | None] = field(default_factory=list)
    format_ids: list[int | None] = field(default_factory=list)
    format_codes: list[str | None] = field(default_factory=list)
    formulas: list[str | None] = field(default_factory=list)
    formula_kinds: list[str | None] = field(default_factory=list)
    shared_indices: list[str | None] = field(default_factory=list)
    formula_ranges: list[str | None] = field(default_factory=list)
    cached_flags: list[bool] = field(default_factory=list)
    formula_options: list[tuple] = field(default_factory=list)
    shared_string_indices: list[int | None] = field(default_factory=list)
    compact_mode: bool = False
    formula_cells_idx: dict[int, tuple] = field(default_factory=dict)

    @property
    def cell_count(self) -> int:
        return len(self.cols)

    @property
    def row_count(self) -> int:
        return len(self.row_numbers)

    def clear(self, chunk_index: int = 0) -> None:
        """Reset all columnar buffers in-place for zero-allocation batch reuse."""
        self.chunk_index = chunk_index
        self.row_numbers.clear()
        self.row_slices.clear()
        self.cols.clear()
        self.kinds.clear()
        self.values.clear()
        self.raw_types.clear()
        self.raw_values.clear()
        self.styles.clear()
        self.format_ids.clear()
        self.format_codes.clear()
        self.formulas.clear()
        self.formula_kinds.clear()
        self.shared_indices.clear()
        self.formula_ranges.clear()
        self.cached_flags.clear()
        self.formula_options.clear()
        self.shared_string_indices.clear()
        self.formula_cells_idx.clear()

    def to_ingestion_chunk(self) -> IngestionChunk:
        """Convert to public IngestionChunk contract on demand."""
        rows_out: list[tuple[CellRecord, ...]] = []
        for start, end in self.row_slices:
            row_idx = self.row_numbers[len(rows_out)]
            recs = tuple(
                CellRecord(
                    row=row_idx,
                    col=self.cols[i],
                    kind=self.kinds[i],
                    value=self.values[i],
                    raw_xml_type=self.raw_types[i],
                    raw_xml_value=self.raw_values[i],
                    style_id=self.styles[i],
                    format_id=self.format_ids[i],
                    format_code=self.format_codes[i],
                    formula_text=self.formulas[i],
                    formula_kind=self.formula_kinds[i],
                    cached_value_present=self.cached_flags[i],
                    cache_status=CapabilityState.NOT_EVALUATED,
                )
                for i in range(start, end)
            )
            rows_out.append(recs)
        return IngestionChunk(
            sheet_alias=self.sheet_alias,
            row_numbers=tuple(self.row_numbers),
            rows=tuple(rows_out),
            scanned_cell_count=self.cell_count,
        )


@dataclass(slots=True)
class SheetScanOutput:
    """Validated single-pass worksheet scan output (committed only if unprotected)."""

    sheet: Sheet
    layout: Counter
    restricted_rows: set[int]
    batches: list[CanonicalBatch]
    sst_indices_needed: set[int]
    scanned_rows: int = 0
    scanned_cells: int = 0
    interpreted_cells: int = 0
    first_row: int | None = None
    last_row: int | None = None
    first_col: int | None = None
    last_col: int | None = None
    sheet_table_ids: list[str] = field(default_factory=list)
    protected_aborted: bool = False
    formula_cells: list[Cell] = field(default_factory=list)
    hyperlinks: list[dict[str, str | None]] = field(default_factory=list)
    drawings: list[str] = field(default_factory=list)
    legacy_drawings: list[str] = field(default_factory=list)


class _NullTarget:
    def close(self) -> None:
        return None


def _build_col_prefix_map() -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx in range(1, MAX_COL + 1):
        n = idx
        chars = []
        while n:
            n, rem = divmod(n - 1, 26)
            chars.append(chr(65 + rem))
        mapping["".join(reversed(chars))] = idx
    return mapping


_COL_PREFIX_MAP = _build_col_prefix_map()
_COL_PREFIX_BY_IDX = ("",) + tuple(_COL_PREFIX_MAP.keys())
_COL_PREFIX_LEN = (0,) + tuple(len(k) for k in _COL_PREFIX_MAP.keys())
_COMMON_STYLE_INT = {str(i): i for i in range(64)}
_FAST_C_ATTRS = frozenset(("r", "t", "s"))
_FAST_ROW_ATTRS = frozenset(("r", "spans", "s", "customFormat", "ht", "customHeight", "hidden", "outlineLevel", "collapsed", "thickTop", "thickBot", "ph"))


def _decode_cell_value(
    source_type: str,
    raw: str | None,
    value_present: bool,
    inline_text: str | None,
    style: int | None,
    styles: list[str],
    date1904: bool,
    skip_numeric_decimal: bool = False,
    skip_date_decode: bool = False,
) -> tuple[str, object, int | None]:
    """Decode cell kind and value identically to WorkbookReader.value without Element allocations."""
    if source_type == "inlineStr":
        return ("text", inline_text or "", None) if inline_text is not None else ("blank", None, None)
    if source_type == "str" and value_present:
        return "text", raw or "", None
    if raw is None:
        return "blank", None, None
    if source_type == "s":
        idx = integer(raw)
        if idx is None:
            return "unavailable", None, None
        return "sst_ref", None, idx
    if source_type == "b":
        return ("boolean", raw == "1", None) if raw in ("0", "1") else ("unsupported", None, None)
    if source_type == "e":
        return "error", raw, None
    if source_type == "d":
        try:
            return "date", datetime.fromisoformat(raw), None
        except ValueError:
            return "unsupported", None, None
    if source_type != "n" or len(raw) > 128:
        return "unsupported", None, None
    if style == 0 and not styles:
        kind = "number"
    else:
        kind = styles[style] if style is not None and style < len(styles) else "unknown"
    stripped = raw.replace(".", "", 1).lstrip("+-")
    if stripped and stripped.isascii() and stripped.isdigit():
        if kind != "date_serial":
            return kind, None if skip_numeric_decimal else Decimal(raw), None
        if skip_date_decode and "." not in raw and not raw.startswith("-"):
            iv = int(raw)
            if 61 <= iv <= 2_958_465:
                return "date", None, None
            if not date1904 and iv == 0:
                return "date_fictitious", None, None
        dec_val = Decimal(raw)
    else:
        if not NUMERIC.fullmatch(raw):
            return "unsupported", None, None
        try:
            dec_val = Decimal(raw)
        except InvalidOperation:
            return "unsupported", None, None
        if not dec_val.is_finite() or abs(dec_val.adjusted()) > 308:
            return "unsupported", None, None
        if kind != "date_serial":
            return kind, dec_val, None
    dkind, dval = decode_date_serial(date1904, dec_val)
    return dkind, dval, None


def _decode_inline_str(
    source_type: str,
    raw: str | None,
    value_present: bool,
    inline_text: str | None,
    style: int | None,
    styles: list[str],
    date1904: bool,
    skip_numeric_decimal: bool = False,
    skip_date_decode: bool = False,
) -> tuple[str, object, int | None]:
    if source_type == "inlineStr":
        return ("text", inline_text or "", None) if inline_text is not None else ("blank", None, None)
    return _decode_cell_value(
        source_type, raw, value_present, inline_text, style, styles, date1904,
        skip_numeric_decimal=skip_numeric_decimal,
        skip_date_decode=skip_date_decode,
    )


def scan_worksheet_single_pass(
    package: Package,
    sheet: Sheet,
    policy: Policy,
    result: AnalysisResult,
    counters: IngestionCounters,
    styles: list[str],
    formats: list[tuple[int | None, str | None]],
    date1904: bool,
    source_sha256: str = "",
    chunk_rows: int = 8192,
    cancellation: CancellationToken | None = None,
    collect_batches: bool = True,
    on_row=None,
    on_batch=None,
    strings=None,
    collect_formulas: bool = False,
    skip_numeric_decimal: bool = False,
    skip_date_decode: bool = False,
    compact_batch: bool = False,
) -> SheetScanOutput:
    """Stream a worksheet XML part in ONE DefusedXMLParser expat pass with zero Element allocations.

    Security invariants:
    - Enforces xml_depth, xml_nodes, xml_names, record_chars, read_bytes, row_order, cell_order, limits.cells.
    - Never exposes data if <sheetProtection> is active anywhere in the sheet.
    - Never reads or buffers cells in hidden columns or hidden rows.
    """
    if DefusedXMLParser is None:
        raise AuditError("xml_dependency", 3)

    limits = package.limits
    want_values = policy.values
    want_arch = policy.architecture
    want_restricted = policy.restricted_cells

    # Qualified tag lookup sets for both strict and transitional OOXML namespaces
    ws_roots = {f"{ns}}}worksheet" for ns in MAIN}
    row_tags = {f"{ns}}}row" for ns in MAIN}
    c_tags = {f"{ns}}}c" for ns in MAIN}
    f_tags = {f"{ns}}}f" for ns in MAIN}
    v_tags = {f"{ns}}}v" for ns in MAIN}
    is_tags = {f"{ns}}}is" for ns in MAIN}
    t_tags = {f"{ns}}}t" for ns in MAIN}
    r_tags = {f"{ns}}}r" for ns in MAIN}
    col_tags = {f"{ns}}}col" for ns in MAIN}
    cols_tags = {f"{ns}}}cols" for ns in MAIN}
    dim_tags = {f"{ns}}}dimension" for ns in MAIN}
    prot_tags = {f"{ns}}}sheetProtection" for ns in MAIN}
    merge_tags = {f"{ns}}}mergeCell" for ns in MAIN}
    merges_tags = {f"{ns}}}mergeCells" for ns in MAIN}
    cf_tags = {f"{ns}}}conditionalFormatting" for ns in MAIN}
    dv_tags = {f"{ns}}}dataValidation" for ns in MAIN}
    dvs_tags = {f"{ns}}}dataValidations" for ns in MAIN}
    draw_tags = {f"{ns}}}drawing" for ns in MAIN}
    pt_tags = {f"{ns}}}pivotTablePart" for ns in MAIN}
    pts_tags = {f"{ns}}}pivotTableParts" for ns in MAIN}
    tp_tags = {f"{ns}}}tablePart" for ns in MAIN}
    tps_tags = {f"{ns}}}tableParts" for ns in MAIN}
    hl_tags = {f"{ns}}}hyperlink" for ns in MAIN}
    hls_tags = {f"{ns}}}hyperlinks" for ns in MAIN}
    ldraw_tags = {f"{ns}}}legacyDrawing" for ns in MAIN}
    sd_tags = {f"{ns}}}sheetData" for ns in MAIN}
    rel_id_keys = tuple(f"{ns}}}id" for ns in REL)

    layout = Counter()
    restricted_rows: set[int] = set()
    sst_needed: set[int] = set()
    batches: list[CanonicalBatch] = []
    cur_batch = (
        CanonicalBatch(source_sha256, sheet.alias, date1904, 0, compact_mode=compact_batch)
        if (collect_batches or on_batch is not None)
        else None
    )

    # Active namespace fast-path exact tag names (set once on root <worksheet>)
    active_c_tag = ""
    active_v_tag = ""
    active_f_tag = ""
    active_row_tag = ""
    active_is_tag = ""

    hidden_cols: set[int] = set()
    sheet_dim: str | None = None
    sheet_hidden_cols: list[tuple[int, int]] = []
    sheet_hidden_rows = False
    sheet_merges: list[tuple[int, int, int, int]] = []
    sheet_merge_limit = False
    sheet_table_ids: list[str] = []
    sheet_hyperlinks: list[dict[str, str | None]] = []
    sheet_drawings: list[str] = []
    sheet_legacy_drawings: list[str] = []
    sheet_protected = False

    # Parser state
    depth = 0
    root_seen = False
    distinct_names: set[str] = set()
    cur_text_chars = 0
    had_event = False
    stalled = 0
    node_count = 0
    max_nodes_for_sheet = limits.xml_nodes - package.nodes
    max_depth = limits.xml_depth
    max_record_chars = limits.record_chars
    max_cells_global = limits.cells
    styles_len = len(styles)
    formats_len = len(formats)
    uninterp_set = frozenset(("unknown", "unsupported", "unavailable", "date_fictitious", "date_serial"))
    cur_c_attrs: dict[str, str] | None = None

    # Structural stack flags
    in_sheet_data = False
    in_cols = False
    in_merges = False
    in_dvs = False
    in_pts = False
    in_tps = False
    in_hls = False

    # Active row/cell state
    last_row_num = 0
    cur_row_num = 0
    cur_row_str = "0"
    cur_row_str_len = 1
    cur_row_hidden = False
    cur_row_active = False
    prev_col = 0
    cur_row_cell_start = 0

    in_cell = False
    skip_cell = False
    cur_col = 0
    cur_t = "n"
    cur_s_raw: str | None = None
    in_f = False
    has_f = False
    f_parts: list[str] = []
    f_kind = "normal"
    f_si: str | None = None
    f_ref: str | None = None
    f_opts: tuple = ()
    in_v = False
    has_v = False
    has_v_text = False
    v_parts: list[str] = []
    in_is = False
    has_is = False
    in_is_direct_t = False
    in_is_r = False
    in_is_r_t = False
    is_parts: list[str] = []

    read_limit_hit = False
    scanned_rows = 0
    scanned_cells = 0
    interpreted_cells = 0
    first_row: int | None = None
    last_row_obs: int | None = None
    first_col: int | None = None
    last_col_obs: int | None = None
    phys_budgeted = counters.physical_positions_budgeted
    auth_observed = counters.authorized_cells_observed
    progress_at = (phys_budgeted // 500_000 + 1) * 500_000
    formula_cells: list[Cell] = []
    char_on = want_values
    col_by_idx = _COL_PREFIX_BY_IDX
    col_len_by_idx = _COL_PREFIX_LEN
    has_hidden_cols = bool(hidden_cols)
    row_first_col = 0
    progress_cb = policy.progress

    # Row-level callback buffer when on_row is used without CanonicalBatch
    row_cells_buf: list[Cell] = []

    def note_name(name: str) -> None:
        if name in distinct_names:
            return
        if len(name) > 512 or len(distinct_names) >= limits.xml_names:
            raise AuditError("xml_limit")
        distinct_names.add(name)

    def start_ns(prefix: str | None, uri: str | None) -> None:
        note_name(prefix or "")
        note_name(uri or "")

    def flush_batch() -> None:
        nonlocal cur_batch, b_cols_app, b_kinds_app, b_vals_app, b_rtypes_app, b_rvals_app
        nonlocal b_styles_app, b_fids_app, b_fcodes_app, b_forms_app, b_fkinds_app
        nonlocal b_sis_app, b_franges_app, b_cflags_app, b_fopts_app, b_sst_app
        if cur_batch is not None and cur_batch.row_count:
            if on_batch is not None:
                on_batch(cur_batch)
                cur_batch.clear(cur_batch.chunk_index + 1)
            else:
                batches.append(cur_batch)
                cur_batch = CanonicalBatch(source_sha256, sheet.alias, date1904, len(batches))
                b_cols_app = cur_batch.cols.append
                b_kinds_app = cur_batch.kinds.append
                b_vals_app = cur_batch.values.append
                b_rtypes_app = cur_batch.raw_types.append
                b_rvals_app = cur_batch.raw_values.append
                b_styles_app = cur_batch.styles.append
                b_fids_app = cur_batch.format_ids.append
                b_fcodes_app = cur_batch.format_codes.append
                b_forms_app = cur_batch.formulas.append
                b_fkinds_app = cur_batch.formula_kinds.append
                b_sis_app = cur_batch.shared_indices.append
                b_franges_app = cur_batch.formula_ranges.append
                b_cflags_app = cur_batch.cached_flags.append
                b_fopts_app = cur_batch.formula_options.append
                b_sst_app = cur_batch.shared_string_indices.append

    if cur_batch is not None:
        b_cols_app = cur_batch.cols.append
        b_kinds_app = cur_batch.kinds.append
        b_vals_app = cur_batch.values.append
        b_rtypes_app = cur_batch.raw_types.append
        b_rvals_app = cur_batch.raw_values.append
        b_styles_app = cur_batch.styles.append
        b_fids_app = cur_batch.format_ids.append
        b_fcodes_app = cur_batch.format_codes.append
        b_forms_app = cur_batch.formulas.append
        b_fkinds_app = cur_batch.formula_kinds.append
        b_sis_app = cur_batch.shared_indices.append
        b_franges_app = cur_batch.formula_ranges.append
        b_cflags_app = cur_batch.cached_flags.append
        b_fopts_app = cur_batch.formula_options.append
        b_sst_app = cur_batch.shared_string_indices.append
    else:
        b_cols_app = b_kinds_app = b_vals_app = b_rtypes_app = b_rvals_app = None
        b_styles_app = b_fids_app = b_fcodes_app = b_forms_app = b_fkinds_app = None
        b_sis_app = b_franges_app = b_cflags_app = b_fopts_app = b_sst_app = None

    def start_handler(tag: str, attrs: dict[str, str]) -> None:
        nonlocal depth, root_seen, had_event, cur_batch, cur_text_chars, node_count
        nonlocal active_c_tag, active_v_tag, active_f_tag, active_row_tag, active_is_tag
        nonlocal in_sheet_data, in_cols, in_merges, in_dvs, in_pts, in_tps, in_hls
        nonlocal sheet_dim, sheet_hidden_rows, sheet_merge_limit, sheet_protected
        nonlocal last_row_num, cur_row_num, cur_row_str, cur_row_str_len, cur_row_hidden, cur_row_active, prev_col, cur_row_cell_start
        nonlocal in_cell, skip_cell, cur_col, cur_t, cur_s_raw, cur_c_attrs
        nonlocal in_f, has_f, f_kind, f_si, f_ref, f_opts
        nonlocal in_v, has_v, has_v_text, in_is, has_is, in_is_direct_t, in_is_r, in_is_r_t
        nonlocal read_limit_hit, progress_at, phys_budgeted, auth_observed, char_on, row_first_col, has_hidden_cols

        if sheet_protected or read_limit_hit:
            return

        if not had_event:
            had_event = True
        node_count += 1
        depth += 1
        if depth > max_depth or node_count > max_nodes_for_sheet:
            raise AuditError("xml_limit")

        if not root_seen:
            root_seen = True
            if tag not in ws_roots:
                raise AuditError("xml_root", 2)
            note_name(tag)
            ns_prefix = tag[: tag.rfind("}") + 1]
            active_c_tag = ns_prefix + "c"
            active_v_tag = ns_prefix + "v"
            active_f_tag = ns_prefix + "f"
            active_row_tag = ns_prefix + "row"
            active_is_tag = ns_prefix + "is"
            for kt in (active_c_tag, active_v_tag, active_f_tag, active_row_tag, active_is_tag, "r", "t", "s"):
                note_name(kt)
        elif (
            tag != active_v_tag
            and tag != active_c_tag
            and tag != active_row_tag
            and tag != active_is_tag
            and tag != active_f_tag
            and tag not in distinct_names
        ):
            note_name(tag)

        if not in_is:
            cur_text_chars = 0

        # Ultra-fast-path inside sheetData/row/c
        if in_cell:
            if attrs:
                size = 0
                for k, val in attrs.items():
                    if k not in distinct_names:
                        note_name(k)
                    size += len(k) + len(val)
                if size > max_record_chars:
                    raise AuditError("xml_record_limit")
            if skip_cell:
                return
            if (tag == active_v_tag or tag in v_tags) and not has_v:
                in_v = True
                has_v = True
                if want_values:
                    v_parts.clear()
                elif has_f and not char_on:
                    expat.CharacterDataHandler = data_handler
                    char_on = True
            elif (tag == active_f_tag or tag in f_tags) and not has_f:
                in_f = True
                has_f = True
                f_parts.clear()
                f_kind = attrs.get("t", "normal")
                f_si = attrs.get("si")
                f_ref = attrs.get("ref")
                f_opts = tuple(sorted(attrs.items())) if want_arch else ()
                if not char_on:
                    expat.CharacterDataHandler = data_handler
                    char_on = True
            elif (tag == active_is_tag or tag in is_tags) and not has_is:
                in_is = True
                has_is = True
                if want_values:
                    is_parts.clear()
            elif in_is and want_values:
                if depth == 6 and tag in t_tags:
                    in_is_direct_t = True
                elif depth == 6 and tag in r_tags:
                    in_is_r = True
                elif in_is_r and depth == 7 and tag in t_tags:
                    in_is_r_t = True
            return

        if cur_row_active and (tag == active_c_tag or tag in c_tags):
            n_attrs = len(attrs)
            if n_attrs and not (
                (n_attrs == 1 and "r" in attrs)
                or (n_attrs == 2 and "r" in attrs and ("s" in attrs or "t" in attrs))
                or (n_attrs == 3 and "r" in attrs and "s" in attrs and "t" in attrs)
            ):
                if n_attrs > 3 or not _FAST_C_ATTRS.issuperset(attrs):
                    size = 0
                    for k, val in attrs.items():
                        if k not in distinct_names:
                            note_name(k)
                        size += len(k) + len(val)
                    if size > max_record_chars:
                        raise AuditError("xml_record_limit")
            if phys_budgeted >= max_cells_global:
                read_limit_hit = True
                result.partial.add("cell_budget")
                return
            r_attr = attrs.get("r")
            if r_attr is not None:
                exp_c = prev_col + 1
                if (
                    exp_c <= MAX_COL
                    and r_attr.endswith(cur_row_str)
                    and r_attr[:-cur_row_str_len] == col_by_idx[exp_c]
                ):
                    cur_col = exp_c
                elif (
                    r_attr.endswith(cur_row_str)
                    and (fast_col := _COL_PREFIX_MAP.get(r_attr[:-cur_row_str_len])) is not None
                    and prev_col < fast_col <= MAX_COL
                ):
                    cur_col = fast_col
                else:
                    loc = coord(r_attr)
                    if not loc or loc[0] != cur_row_num or not prev_col < loc[1] <= MAX_COL:
                        raise AuditError("cell_order", 2)
                    cur_col = loc[1]
            else:
                cur_col = prev_col + 1
                if cur_col > MAX_COL:
                    raise AuditError("cell_order", 2)
            prev_col = cur_col
            phys_budgeted += 1
            in_cell = True
            if has_hidden_cols and cur_col in hidden_cols:
                skip_cell = True
                return
            skip_cell = False
            if want_values:
                cur_t = attrs.get("t", "n")
                cur_s_raw = attrs.get("s")
            else:
                cur_c_attrs = attrs
            has_f = in_f = False
            has_v = in_v = has_v_text = False
            has_is = in_is = in_is_direct_t = in_is_r = in_is_r_t = False
            if progress_cb and phys_budgeted >= progress_at:
                counters.physical_positions_budgeted = phys_budgeted
                counters.authorized_cells_observed = auth_observed
                progress_cb(auth_observed)
                progress_at += 500_000
            return

        if attrs:
            size = 0
            for k, val in attrs.items():
                if k not in distinct_names:
                    note_name(k)
                size += len(k) + len(val)
            if size > limits.record_chars:
                raise AuditError("xml_record_limit")

        if in_sheet_data and depth == 3 and (tag == active_row_tag or tag in row_tags):
            if cancellation is not None:
                cancellation.check()
            r_attr = attrs.get("r")
            if r_attr is not None:
                row_num = integer(r_attr, 1, MAX_ROW)
                if row_num is None or not last_row_num < row_num <= MAX_ROW:
                    raise AuditError("row_order", 2)
                cur_row_str = r_attr
                cur_row_str_len = len(r_attr)
            else:
                row_num = last_row_num + 1
                if row_num > MAX_ROW:
                    raise AuditError("row_order", 2)
                cur_row_str = str(row_num)
                cur_row_str_len = len(cur_row_str)
            last_row_num = row_num
            cur_row_num = row_num
            if want_restricted and hidden(attrs):
                sheet_hidden_rows = True
                cur_row_hidden = True
                cur_row_active = False
                restricted_rows.add(row_num)
                if on_row is not None:
                    on_row(Row(sheet.alias, row_num, (), True))
            else:
                cur_row_hidden = False
                cur_row_active = True
                prev_col = 0
                row_first_col = 0
                if cur_batch is not None:
                    cur_row_cell_start = cur_batch.cell_count
                if on_row is not None:
                    row_cells_buf.clear()
            return

        if depth == 2:
            if tag in sd_tags:
                in_sheet_data = True
            elif tag in cols_tags:
                in_cols = True
            elif tag in merges_tags:
                in_merges = True
            elif tag in dvs_tags:
                in_dvs = True
            elif tag in pts_tags:
                in_pts = True
            elif tag in tps_tags:
                in_tps = True
            elif tag in hls_tags:
                in_hls = True
            elif tag in dim_tags:
                sheet_dim = attrs.get("ref")
            elif tag in prot_tags:
                if protection_active(attrs, SHEET_FLAGS):
                    sheet_protected = True
                    sheet_dim = None
                    sheet_table_ids.clear()
                    if cur_batch is not None:
                        cur_batch = None
                    batches.clear()
                    restricted_rows.clear()
                    sst_needed.clear()
            elif tag in cf_tags:
                layout["conditionalFormatting"] += 1
            elif tag in draw_tags:
                layout["drawing"] += 1
                ref = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                if ref and len(sheet_drawings) < 64:
                    sheet_drawings.append(ref)
            elif tag in ldraw_tags:
                layout["legacyDrawing"] += 1
                ref = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                if ref and len(sheet_legacy_drawings) < 64:
                    sheet_legacy_drawings.append(ref)
            return

        if depth == 3:
            if in_cols and want_restricted and tag in col_tags and hidden(attrs):
                lo, hi = integer(attrs.get("min"), 1, MAX_COL), integer(attrs.get("max"), 1, MAX_COL)
                if lo is None or hi is None or lo > hi or len(sheet_hidden_cols) >= 2048:
                    sheet_protected = True
                    result.partial.add("hidden_scope")
                    if cur_batch is not None:
                        cur_batch = None
                    batches.clear()
                    return
                sheet_hidden_cols.append((lo, hi))
                hidden_cols.update(range(lo, hi + 1))
                has_hidden_cols = True
            elif in_hls and tag in hl_tags:
                layout["hyperlinks"] += 1
                if len(sheet_hyperlinks) < 512:
                    rid = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                    sheet_hyperlinks.append({
                        "ref": attrs.get("ref"),
                        "rid": rid,
                        "location": attrs.get("location"),
                    })
            elif in_merges and tag in merge_tags:
                layout["mergeCell"] += 1
                if want_arch:
                    bounds = rectangle(attrs.get("ref"))
                    if bounds is None or len(sheet_merges) >= 2048:
                        sheet_merge_limit = True
                    else:
                        sheet_merges.append(bounds)
            elif in_dvs and tag in dv_tags:
                layout["dataValidation"] += 1
            elif in_pts and tag in pt_tags:
                layout["pivotTablePart"] += 1
            elif in_tps and tag in tp_tags:
                layout["tablePart"] += 1
                if len(sheet_table_ids) < limits.regions:
                    ref = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                    if ref and len(ref) <= 128 and ref not in sheet_table_ids:
                        sheet_table_ids.append(ref)
                    else:
                        result.partial.add("table_unavailable")
                else:
                    result.partial.add("region_budget")

    def data_handler(text: str) -> None:
        nonlocal had_event, has_v_text, cur_text_chars
        if sheet_protected or read_limit_hit:
            return
        if not had_event:
            had_event = True
        cur_text_chars += len(text)
        if cur_text_chars > max_record_chars:
            raise AuditError("xml_record_limit")
        if not in_cell or skip_cell:
            return
        if in_f:
            f_parts.append(text)
        elif in_v:
            has_v_text = True
            if want_values:
                v_parts.append(text)
        elif want_values and (in_is_direct_t or in_is_r_t):
            is_parts.append(text)

    def end_handler(tag: str) -> None:
        nonlocal depth, had_event, cur_text_chars, cur_t
        nonlocal in_sheet_data, in_cols, in_merges, in_dvs, in_pts, in_tps, in_hls
        nonlocal cur_row_hidden, cur_row_active, in_cell, skip_cell
        nonlocal in_f, in_v, in_is, in_is_direct_t, in_is_r, in_is_r_t
        nonlocal scanned_rows, scanned_cells, interpreted_cells, auth_observed, char_on, row_first_col
        nonlocal first_row, last_row_obs, first_col, last_col_obs, row_first_col

        if not had_event:
            had_event = True
        d = depth
        depth = d - 1
        if sheet_protected:
            return

        if in_cell:
            if d == 5 and (in_v or in_f or in_is):
                in_v = False
                in_f = False
                in_is = False
                if char_on and not want_values:
                    expat.CharacterDataHandler = None
                    char_on = False
                return
            if in_is:
                if d == 6:
                    in_is_direct_t = False
                    in_is_r = False
                    return
                if d == 7:
                    in_is_r_t = False
                    return
            if d == 4:
                in_cell = False
                if skip_cell or read_limit_hit:
                    skip_cell = False
                    return
                auth_observed += 1
                scanned_cells += 1
                if row_first_col == 0:
                    row_first_col = cur_col
                if not want_values and not has_f and cur_batch is None and on_row is None:
                    return
                raw_str = (
                    (v_parts[0] if len(v_parts) == 1 else "".join(v_parts))
                    if (has_v_text and want_values)
                    else None
                )
                val_present = has_v
                f_text = (f_parts[0] if len(f_parts) == 1 else "".join(f_parts)) if has_f else None
                f_k = f_kind if has_f else None
                f_s = f_si if has_f else None
                f_r = f_ref if has_f else None
                f_o = f_opts if has_f else ()
                cached_flag = False
                if not want_values:
                    cur_t = cur_c_attrs.get("t", "n") if cur_c_attrs is not None else "n"
                    if has_f:
                        cached_flag = bool(has_v and (has_v_text or cur_t == "str"))
                    kind = "unread"
                    val = None
                    sst_idx = None
                    style_id = None
                    fmt_id = None
                    fmt_code = None
                else:
                    if has_f:
                        cached_flag = bool(has_v and (has_v_text or cur_t == "str"))
                    if cur_s_raw is None or cur_s_raw == "0":
                        style_id = 0
                    elif cur_s_raw in _COMMON_STYLE_INT:
                        style_id = _COMMON_STYLE_INT[cur_s_raw]
                    else:
                        style_id = integer(cur_s_raw)
                    sst_idx = None
                    if cur_t == "inlineStr":
                        if has_is:
                            kind = "text"
                            val = is_parts[0] if len(is_parts) == 1 else "".join(is_parts)
                        else:
                            kind = "blank"
                            val = None
                    elif cur_t == "n" and skip_numeric_decimal and raw_str is not None and len(raw_str) <= 128:
                        stripped = raw_str.replace(".", "", 1).lstrip("+-")
                        if stripped and stripped.isascii() and stripped.isdigit():
                            if style_id == 0 and not styles_len:
                                kind = "number"
                            else:
                                kind = styles[style_id] if (style_id is not None and style_id < styles_len) else "unknown"
                            if kind != "date_serial":
                                val = None
                            elif skip_date_decode and "." not in raw_str and not raw_str.startswith("-"):
                                iv = int(raw_str)
                                if 61 <= iv <= 2_958_465:
                                    kind = "date"
                                    val = None
                                elif not date1904 and iv == 0:
                                    kind = "date_fictitious"
                                    val = Decimal(0)
                                else:
                                    kind, val = decode_date_serial(date1904, Decimal(raw_str))
                            else:
                                kind, val = decode_date_serial(date1904, Decimal(raw_str))
                        else:
                            kind, val, sst_idx = _decode_cell_value(
                                cur_t, raw_str, val_present, None, style_id, styles, date1904,
                                skip_numeric_decimal=skip_numeric_decimal,
                                skip_date_decode=skip_date_decode,
                            )
                    elif cur_t == "s" and raw_str is not None:
                        s_i = _COMMON_STYLE_INT.get(raw_str)
                        if s_i is None:
                            s_i = integer(raw_str)
                        if s_i is None:
                            kind = "unavailable"
                            val = None
                        elif strings is not None:
                            txt = strings.get(s_i)
                            if txt is not None:
                                kind = "text"
                                val = txt
                            else:
                                kind = "unavailable"
                                val = None
                        else:
                            kind = "sst_ref"
                            val = None
                            sst_idx = s_i
                            sst_needed.add(s_i)
                    else:
                        kind, val, sst_idx = _decode_cell_value(
                            cur_t, raw_str, val_present, None, style_id, styles, date1904,
                            skip_numeric_decimal=skip_numeric_decimal,
                            skip_date_decode=skip_date_decode,
                        )
                        if sst_idx is not None:
                            if strings is not None:
                                txt = strings.get(sst_idx)
                                if txt is not None:
                                    kind = "text"
                                    val = txt
                                else:
                                    kind = "unavailable"
                                    val = None
                                sst_idx = None
                            else:
                                sst_needed.add(sst_idx)
                    if kind not in uninterp_set:
                        interpreted_cells += 1
                        counters.cells_interpreted += 1
                    if want_arch:
                        fmt_id, fmt_code = (
                            formats[style_id] if style_id is not None and style_id < formats_len
                            else (0, None) if style_id == 0 and not formats_len else (None, None)
                        )
                    else:
                        fmt_id = fmt_code = None

                if cur_batch is not None:
                    cell_pos = len(cur_batch.cols)
                    b_cols_app(cur_col)
                    b_kinds_app(kind)
                    b_vals_app(val)
                    b_rtypes_app(cur_t)
                    b_rvals_app((raw_str or "") if has_v else None)
                    b_styles_app(style_id)
                    if compact_batch:
                        if has_f:
                            cur_batch.formula_cells_idx[cell_pos] = (f_text, f_k, f_s, f_r, cached_flag, f_o)
                        if want_arch:
                            b_fids_app(fmt_id)
                            b_fcodes_app(fmt_code)
                    else:
                        b_fids_app(fmt_id)
                        b_fcodes_app(fmt_code)
                        b_forms_app(f_text)
                        b_fkinds_app(f_k)
                        b_sis_app(f_s)
                        b_franges_app(f_r)
                        b_cflags_app(cached_flag)
                        b_fopts_app(f_o)
                        b_sst_app(sst_idx)
                cell_obj = None
                if on_row is not None or (collect_formulas and has_f):
                    cell_obj = Cell(
                        cur_row_num, cur_col, kind, val,
                        raw_str if (want_values and cur_t == "n") else None,
                        f_text, f_k, f_s, f_r, cached_flag,
                        cur_t if want_arch else None,
                        (raw_str or "") if (want_arch and has_v) else None,
                        style_id if want_arch else None,
                        fmt_id, fmt_code, f_o,
                    )
                if on_row is not None:
                    row_cells_buf.append(cell_obj)
                if collect_formulas and has_f and cell_obj is not None:
                    formula_cells.append(cell_obj)
                return
            return

        if d == 3 and cur_row_active:
            cur_row_active = False
            scanned_rows += 1
            if row_first_col:
                if first_col is None or row_first_col < first_col:
                    first_col = row_first_col
                if last_col_obs is None or prev_col > last_col_obs:
                    last_col_obs = prev_col
            if first_row is None:
                first_row = cur_row_num
            last_row_obs = cur_row_num
            if cur_batch is not None:
                cur_batch.row_numbers.append(cur_row_num)
                cur_batch.row_slices.append((cur_row_cell_start, cur_batch.cell_count))
                if cur_batch.row_count >= chunk_rows:
                    flush_batch()
            if on_row is not None:
                on_row(Row(sheet.alias, cur_row_num, tuple(row_cells_buf)))
                row_cells_buf.clear()
            return

        if d == 2:
            in_sheet_data = in_cols = in_merges = in_dvs = in_pts = in_tps = in_hls = False

    def struct_start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal depth, root_seen, had_event, cur_text_chars, node_count
        nonlocal active_c_tag, active_v_tag, active_f_tag, active_row_tag
        nonlocal in_sheet_data, in_cols, in_merges, in_dvs, in_pts, in_tps, in_hls
        nonlocal sheet_dim, sheet_hidden_rows, sheet_merge_limit, sheet_protected
        nonlocal last_row_num, cur_row_num, cur_row_str, cur_row_str_len, cur_row_active, prev_col, row_first_col
        nonlocal in_cell, skip_cell, cur_col, cur_t
        nonlocal in_f, has_f, f_kind, f_si, f_ref, f_opts, in_v, has_v, has_v_text, char_on
        nonlocal phys_budgeted, auth_observed, read_limit_hit, progress_at, has_hidden_cols

        if sheet_protected or read_limit_hit:
            return
        if not had_event:
            had_event = True
        node_count += 1
        depth += 1
        if depth > max_depth or node_count > max_nodes_for_sheet:
            raise AuditError("xml_limit")

        if not root_seen:
            root_seen = True
            if tag not in ws_roots:
                raise AuditError("xml_root", 2)
            note_name(tag)
            ns_prefix = tag[: tag.rfind("}") + 1]
            active_c_tag = ns_prefix + "c"
            active_v_tag = ns_prefix + "v"
            active_f_tag = ns_prefix + "f"
            active_row_tag = ns_prefix + "row"
            for kt in (active_c_tag, active_v_tag, active_f_tag, active_row_tag, "r", "t", "s"):
                note_name(kt)
        elif (
            tag != active_v_tag
            and tag != active_c_tag
            and tag != active_row_tag
            and tag != active_f_tag
            and tag not in distinct_names
        ):
            note_name(tag)

        cur_text_chars = 0

        if in_cell:
            if attrs:
                size = 0
                for k, val in attrs.items():
                    if k not in distinct_names:
                        note_name(k)
                    size += len(k) + len(val)
                if size > max_record_chars:
                    raise AuditError("xml_record_limit")
            if skip_cell:
                return
            if (tag == active_v_tag or tag in v_tags) and not has_v:
                in_v = True
                has_v = True
                if has_f and not char_on:
                    expat.CharacterDataHandler = data_handler
                    char_on = True
            elif (tag == active_f_tag or tag in f_tags) and not has_f:
                in_f = True
                has_f = True
                f_parts.clear()
                f_kind = attrs.get("t", "normal")
                f_si = attrs.get("si")
                f_ref = attrs.get("ref")
                f_opts = ()
                if not char_on:
                    expat.CharacterDataHandler = data_handler
                    char_on = True
            return

        if cur_row_active and (tag == active_c_tag or tag in c_tags):
            n_attrs = len(attrs)
            if n_attrs and not (
                (n_attrs == 1 and "r" in attrs)
                or (n_attrs == 2 and "r" in attrs and ("s" in attrs or "t" in attrs))
                or (n_attrs == 3 and "r" in attrs and "s" in attrs and "t" in attrs)
            ):
                if n_attrs > 3 or not _FAST_C_ATTRS.issuperset(attrs):
                    size = 0
                    for k, val in attrs.items():
                        if k not in distinct_names:
                            note_name(k)
                        size += len(k) + len(val)
                    if size > max_record_chars:
                        raise AuditError("xml_record_limit")
            if phys_budgeted >= max_cells_global:
                read_limit_hit = True
                result.partial.add("cell_budget")
                return
            r_attr = attrs.get("r")
            if r_attr is not None:
                exp_c = prev_col + 1
                if (
                    exp_c <= MAX_COL
                    and r_attr.endswith(cur_row_str)
                    and r_attr[:-cur_row_str_len] == col_by_idx[exp_c]
                ):
                    cur_col = exp_c
                elif (
                    r_attr.endswith(cur_row_str)
                    and (fast_col := _COL_PREFIX_MAP.get(r_attr[:-cur_row_str_len])) is not None
                    and prev_col < fast_col <= MAX_COL
                ):
                    cur_col = fast_col
                else:
                    loc = coord(r_attr)
                    if not loc or loc[0] != cur_row_num or not prev_col < loc[1] <= MAX_COL:
                        raise AuditError("cell_order", 2)
                    cur_col = loc[1]
            else:
                cur_col = prev_col + 1
                if cur_col > MAX_COL:
                    raise AuditError("cell_order", 2)
            prev_col = cur_col
            phys_budgeted += 1
            in_cell = True
            if has_hidden_cols and cur_col in hidden_cols:
                skip_cell = True
                return
            skip_cell = False
            if n_attrs:
                cur_t = attrs.get("t", "n")
            else:
                cur_t = "n"
            has_f = in_f = False
            has_v = in_v = has_v_text = False
            if progress_cb and phys_budgeted >= progress_at:
                counters.physical_positions_budgeted = phys_budgeted
                counters.authorized_cells_observed = auth_observed
                progress_cb(auth_observed)
                progress_at += 500_000
            return

        if attrs:
            size = 0
            for k, val in attrs.items():
                if k not in distinct_names:
                    note_name(k)
                size += len(k) + len(val)
            if size > max_record_chars:
                raise AuditError("xml_record_limit")

        if in_sheet_data and depth == 3 and (tag == active_row_tag or tag in row_tags):
            if cancellation is not None:
                cancellation.check()
            r_attr = attrs.get("r")
            if r_attr is not None:
                row_num = integer(r_attr, 1, MAX_ROW)
                if row_num is None or not last_row_num < row_num <= MAX_ROW:
                    raise AuditError("row_order", 2)
                cur_row_str = r_attr
                cur_row_str_len = len(r_attr)
            else:
                row_num = last_row_num + 1
                if row_num > MAX_ROW:
                    raise AuditError("row_order", 2)
                cur_row_str = str(row_num)
                cur_row_str_len = len(cur_row_str)
            last_row_num = row_num
            cur_row_num = row_num
            if want_restricted and hidden(attrs):
                sheet_hidden_rows = True
                cur_row_active = False
                restricted_rows.add(row_num)
            else:
                cur_row_active = True
                prev_col = 0
                row_first_col = 0
            return

        if depth == 2:
            if tag in sd_tags:
                in_sheet_data = True
            elif tag in cols_tags:
                in_cols = True
            elif tag in merges_tags:
                in_merges = True
            elif tag in dvs_tags:
                in_dvs = True
            elif tag in pts_tags:
                in_pts = True
            elif tag in tps_tags:
                in_tps = True
            elif tag in hls_tags:
                in_hls = True
            elif tag in dim_tags:
                sheet_dim = attrs.get("ref")
            elif tag in prot_tags:
                if protection_active(attrs, SHEET_FLAGS):
                    sheet_protected = True
                    sheet_dim = None
                    sheet_table_ids.clear()
                    restricted_rows.clear()
            elif tag in cf_tags:
                layout["conditionalFormatting"] += 1
            elif tag in draw_tags:
                layout["drawing"] += 1
                ref = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                if ref and len(sheet_drawings) < 64:
                    sheet_drawings.append(ref)
            elif tag in ldraw_tags:
                layout["legacyDrawing"] += 1
                ref = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                if ref and len(sheet_legacy_drawings) < 64:
                    sheet_legacy_drawings.append(ref)
            return

        if depth == 3:
            if in_cols and want_restricted and tag in col_tags and hidden(attrs):
                lo, hi = integer(attrs.get("min"), 1, MAX_COL), integer(attrs.get("max"), 1, MAX_COL)
                if lo is None or hi is None or lo > hi or len(sheet_hidden_cols) >= 2048:
                    sheet_protected = True
                    result.partial.add("hidden_scope")
                    return
                sheet_hidden_cols.append((lo, hi))
                hidden_cols.update(range(lo, hi + 1))
                has_hidden_cols = True
            elif in_hls and tag in hl_tags:
                layout["hyperlinks"] += 1
                if len(sheet_hyperlinks) < 512:
                    rid = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                    sheet_hyperlinks.append({"ref": attrs.get("ref"), "rid": rid, "location": attrs.get("location")})
            elif in_merges and tag in merge_tags:
                layout["mergeCell"] += 1
            elif in_dvs and tag in dv_tags:
                layout["dataValidation"] += 1
            elif in_pts and tag in pt_tags:
                layout["pivotTablePart"] += 1
            elif in_tps and tag in tp_tags:
                layout["tablePart"] += 1
                if len(sheet_table_ids) < limits.regions:
                    ref = next((attrs[k] for k in rel_id_keys if k in attrs), None)
                    if ref and len(ref) <= 128 and ref not in sheet_table_ids:
                        sheet_table_ids.append(ref)
                    else:
                        result.partial.add("table_unavailable")
                else:
                    result.partial.add("region_budget")

    def struct_end(tag: str) -> None:
        nonlocal depth, had_event, in_sheet_data, in_cols, in_merges, in_dvs, in_pts, in_tps, in_hls
        nonlocal cur_row_active, in_cell, skip_cell, in_f, in_v, char_on
        nonlocal scanned_rows, scanned_cells, auth_observed
        nonlocal first_row, last_row_obs, first_col, last_col_obs, row_first_col

        if not had_event:
            had_event = True
        d = depth
        depth = d - 1
        if sheet_protected:
            return
        if in_cell:
            if d == 5 and (in_v or in_f):
                in_v = False
                in_f = False
                if char_on:
                    expat.CharacterDataHandler = None
                    char_on = False
                return
            if d == 4:
                in_cell = False
                if skip_cell or read_limit_hit:
                    skip_cell = False
                    return
                auth_observed += 1
                scanned_cells += 1
                if row_first_col == 0:
                    row_first_col = cur_col
                if collect_formulas and has_f:
                    f_text = f_parts[0] if len(f_parts) == 1 else "".join(f_parts)
                    cached_flag = bool(has_v and (has_v_text or cur_t == "str"))
                    formula_cells.append(Cell(
                        cur_row_num, cur_col, "unread", None, None,
                        f_text, f_kind, f_si, f_ref, cached_flag,
                        None, None, None, None, None, f_opts,
                    ))
                return
            return
        if d == 3 and cur_row_active:
            cur_row_active = False
            scanned_rows += 1
            if row_first_col:
                if first_col is None or row_first_col < first_col:
                    first_col = row_first_col
                if last_col_obs is None or prev_col > last_col_obs:
                    last_col_obs = prev_col
            if first_row is None:
                first_row = cur_row_num
            last_row_obs = cur_row_num
            return
        if d == 2:
            in_sheet_data = in_cols = in_merges = in_dvs = in_pts = in_tps = in_hls = False

    parser = DefusedXMLParser(
        target=_NullTarget(),
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )
    expat = parser.parser
    expat.ordered_attributes = False
    expat.buffer_text = True
    use_struct_fast = not want_values and cur_batch is None and on_row is None
    expat.StartElementHandler = struct_start if use_struct_fast else start_handler
    expat.EndElementHandler = struct_end if use_struct_fast else end_handler
    expat.CharacterDataHandler = data_handler if want_values else None
    expat.StartNamespaceDeclHandler = start_ns
    expat.EndNamespaceDeclHandler = None
    expat.DefaultHandler = None
    expat.DefaultHandlerExpand = None

    try:
        with package.open(sheet.part) as stream:
            while block := stream.read():
                if cancellation is not None:
                    cancellation.check()
                had_event = False
                parser.feed(block)
                stalled = 0 if had_event else stalled + len(block)
                if stalled > max_record_chars:
                    raise AuditError("xml_record_limit")
                if sheet_protected or read_limit_hit:
                    break
            if not sheet_protected and not read_limit_hit:
                parser.close()
    except DefusedXmlException:
        raise AuditError("xml_forbidden") from None
    except (ParseError, ExpatError):
        raise AuditError("xml_invalid", 2) from None
    finally:
        counters.physical_positions_budgeted = phys_budgeted
        counters.authorized_cells_observed = auth_observed
        package.nodes += node_count

    if sheet_protected:
        sheet.protected = True
        sheet.dimension = None
        sheet.table_ids.clear()
        counters.restricted_scope_present = True
        return SheetScanOutput(
            sheet=sheet,
            layout=Counter(),
            restricted_rows=set(),
            batches=[],
            sst_indices_needed=set(),
            protected_aborted=True,
        )

    flush_batch()
    sheet.dimension = sheet_dim
    sheet.hidden_columns = sheet_hidden_cols
    sheet.hidden_rows = sheet_hidden_rows
    sheet.merges = sheet_merges
    sheet.merge_limit = sheet_merge_limit
    sheet.table_ids = sheet_table_ids
    if sheet.hidden_rows or sheet.hidden_columns:
        counters.restricted_scope_present = True

    return SheetScanOutput(
        sheet=sheet,
        layout=layout,
        restricted_rows=restricted_rows,
        batches=batches,
        sst_indices_needed=sst_needed,
        scanned_rows=scanned_rows,
        scanned_cells=scanned_cells,
        interpreted_cells=interpreted_cells,
        first_row=first_row,
        last_row=last_row_obs,
        first_col=first_col,
        last_col=last_col_obs,
        protected_aborted=False,
        formula_cells=formula_cells,
        hyperlinks=sheet_hyperlinks,
        drawings=sheet_drawings,
        legacy_drawings=sheet_legacy_drawings,
    )


def resolve_batch_shared_strings(batches: list[CanonicalBatch], strings, counters: IngestionCounters | None = None) -> None:
    """Resolve deferred 'sst_ref' shared-string references across CanonicalBatch objects in-place."""
    for batch in batches:
        kinds = batch.kinds
        values = batch.values
        sst_idxs = batch.shared_string_indices
        for i, k in enumerate(kinds):
            if k == "sst_ref":
                txt = strings.get(sst_idxs[i])
                if txt is not None:
                    kinds[i] = "text"
                    values[i] = txt
                    if counters is not None:
                        counters.cells_interpreted += 1
                else:
                    kinds[i] = "unavailable"
                    values[i] = None


class SecureExpatIngestionEngine(IngestionEngine):
    """R01 implementation of contracts.IngestionEngine backed by single-pass defused expat."""

    def inspect_envelope(self, request: IngestionRequest) -> WorkbookEnvelope:
        with ExitStack() as stack:
            stream = stack.enter_context(request.source_path.open("rb"))
            src_hash = digest(stream, request.limits.archive_bytes).hex()
            size_bytes = request.source_path.stat().st_size
            package = stack.enter_context(Package(stream, request.limits))
            res = AnalysisResult("metadata", request.limits)
            reader = WorkbookReader(package, Policy("metadata"), res, stack)
            reader.load()
            descriptors = tuple(
                SheetDescriptor(
                    alias=s.alias,
                    visibility=s.visibility,
                    kind=s.kind,
                    protected=bool(reader.workbook_protected or s.protected),
                    part_path=s.part,
                    capability=(
                        CapabilityState.RESTRICTED
                        if (reader.workbook_protected or s.protected or s.visibility != "visible")
                        else CapabilityState.NOT_EVALUATED
                    ),
                )
                for s in reader.sheets
            )
            return WorkbookEnvelope(
                source_digest=SourceDigest(src_hash, size_bytes),
                workbook_part=reader.workbook or "",
                date1904=reader.date1904,
                workbook_protected=reader.workbook_protected,
                sheets=descriptors,
                component_counts=dict(reader.counts),
                capabilities=(
                    CapabilityEntry(
                        capability="workbook_envelope",
                        state=CapabilityState.RESTRICTED if reader.workbook_protected else CapabilityState.VERIFIED,
                        scope="Workbook",
                    ),
                ),
            )

    def stream_chunks(self, request: IngestionRequest, envelope: WorkbookEnvelope) -> Iterator[IngestionChunk]:
        if envelope.workbook_protected:
            return
        with ExitStack() as stack:
            stream = stack.enter_context(request.source_path.open("rb"))
            package = stack.enter_context(Package(stream, request.limits))
            policy = Policy(
                "architecture",
                scratch=request.scratch_dir if request.authorization.allow_temp_data else None,
                allow_visible_shared_strings=request.authorization.allow_visible_shared_strings,
            )
            res = AnalysisResult("architecture", request.limits)
            reader = WorkbookReader(package, policy, res, stack)
            reader.content_types()
            root_rels = reader.relationships("")
            roots = [r.target for r in root_rels.values() if r.kind == "officeDocument"]
            reader.workbook = roots[0]
            reader.workbook_rels = reader.relationships(reader.workbook)
            # Load styles/formats via WorkbookReader metadata pass
            reader.sheets = [
                Sheet(d.alias, "", d.part_path, d.visibility, d.protected, kind=d.kind)
                for d in envelope.sheets
            ]
            reader.load_styles()
            counters = IngestionCounters()
            outputs: list[SheetScanOutput] = []
            for s in reader.sheets:
                if s.visibility != "visible" or s.kind != "worksheet" or s.protected:
                    counters.restricted_scope_present = True
                    continue
                out = scan_worksheet_single_pass(
                    package, s, policy, res, counters, reader.styles, reader.formats,
                    envelope.date1904, envelope.source_digest.sha256, request.chunk_rows,
                    cancellation=request.cancellation, collect_batches=True,
                )
                if not out.protected_aborted:
                    outputs.append(out)
            # Resolve shared strings if present
            if outputs and reader.linked("sharedStrings", "shared_strings"):
                reader.sheets = [o.sheet for o in outputs]
                reader.load_strings()
                for out in outputs:
                    resolve_batch_shared_strings(out.batches, reader.strings, counters)
            for out in outputs:
                for batch in out.batches:
                    if request.cancellation is not None:
                        request.cancellation.check()
                    yield batch.to_ingestion_chunk()
