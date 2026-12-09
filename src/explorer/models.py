"""Data models for ExcelLens 3.0 Workbook Explorer."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ErrorReport:
    """User-facing error explanation paired with sanitized diagnostics."""

    code: str
    title: str
    summary: str
    corrective_action: str
    basic_inspection_possible: bool = False
    sanitized_details: str = ""


@dataclass(frozen=True, slots=True)
class CellInfo:
    """Single cell representation preserving formula vs cached value distinction."""

    row: int
    col: int
    coord: str
    display: str
    value: Any = None
    raw_value: str | None = None
    formula: str | None = None
    has_cached_value: bool = True
    kind: str = "empty"  # empty | text | number | date | boolean | error | formula


@dataclass(slots=True)
class SheetPage:
    """Bounded page of worksheet rows ready for QAbstractTableModel display."""

    sheet_name: str
    page_index: int
    page_size: int
    start_row: int
    end_row: int
    total_rows_estimate: int
    total_rows_exact: int | None
    max_col: int
    headers: list[str]
    rows: list[list[CellInfo]]
    reader_used: str
    formulas_loaded: bool = True
    truncated_note: str = ""
    region_filter: str | None = None


@dataclass(frozen=True, slots=True)
class RegionInfo:
    """Detected Excel Table or contiguous tabular block."""

    region_id: str
    sheet_name: str
    name: str
    cell_range: str
    first_row: int
    first_col: int
    last_row: int
    last_col: int
    header_row: int | None
    headers: tuple[str, ...]
    row_count: int
    col_count: int
    source: str  # "excel_table" | "detected_block"


@dataclass(frozen=True, slots=True)
class ColumnProfile:
    """Observed or sampled column profile inside a worksheet."""

    col_index: int
    col_letter: str
    header: str
    detected_type: str
    non_empty: int
    empty: int
    formula_count: int
    error_count: int
    sample_distinct: int
    coverage: str  # "exact" | "sampled"


@dataclass(slots=True)
class SheetSummary:
    """Progressive metadata, discovery, and role summary for a single worksheet."""

    index: int
    alias: str
    name: str
    part: str | None
    visibility: str  # visible | hidden | veryHidden | unknown
    protected: bool
    kind: str  # worksheet | chartsheet | other
    accessible: bool
    restriction_reason: str = ""
    declared_dimension: str | None = None
    declared_rows: int = 0
    declared_cols: int = 0
    xml_size_bytes: int = 0
    hidden_rows: bool = False
    hidden_columns: list[tuple[int, int]] = field(default_factory=list)
    observed_rows: int = 0
    observed_cols: int = 0
    populated_cells: int = 0
    formula_cells: int = 0
    missing_cache_cells: int = 0
    error_cells: int = 0
    role: str = "pending"
    role_is_heuristic: bool = True
    role_evidence: list[str] = field(default_factory=list)
    coverage: str = "metadata"  # metadata | exact | sampled
    regions: list[RegionInfo] = field(default_factory=list)
    columns: list[ColumnProfile] = field(default_factory=list)
    object_counts: dict[str, int] = field(default_factory=dict)
    discovered: bool = False


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    """Static sheet-level reference or unresolved/external formula reference."""

    source_sheet: str
    target_sheet: str
    ref_count: int
    edge_kind: str  # "formula_ref" | "external_ref" | "unresolved_or_dynamic"
    sample_refs: tuple[str, ...] = ()
    is_heuristic: bool = False


@dataclass(frozen=True, slots=True)
class FindingItem:
    """Concise, coverage-labeled workbook finding."""

    severity: str  # "error" | "warning" | "info"
    category: str
    sheet_name: str
    title: str
    detail: str
    coverage: str  # "exact" | "sampled" | "metadata"


@dataclass(frozen=True, slots=True)
class NamedRangeInfo:
    """Defined name entry discovered in workbook metadata."""

    name: str
    scope: str
    target: str


@dataclass(slots=True)
class WorkbookOverview:
    """Complete Stage 1+ workbook state shared across Explorer views."""

    source_path: Path
    file_name: str
    file_size_bytes: int
    file_type: str
    sha256_prefix: str
    workbook_protected: bool
    date1904: bool
    sheets: list[SheetSummary] = field(default_factory=list)
    visible_sheets: int = 0
    restricted_sheets: int = 0
    total_tables: int = 0
    total_pivots: int = 0
    total_charts: int = 0
    total_named_ranges: int = 0
    has_external_connections: bool = False
    has_vba: bool = False
    has_power_query: bool = False
    has_data_model: bool = False
    named_ranges: list[NamedRangeInfo] = field(default_factory=list)
    inventory_counts: dict[str, int] = field(default_factory=dict)
    coverage_note: str = ""
    stage: str = "opened"  # opened | discovering | ready | partial
