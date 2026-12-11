"""Data models and P04 observation contracts for ExcelLens 3.2."""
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
    """Single cell representation preserving formula, cached value, and value-state distinctions."""

    row: int
    col: int
    coord: str
    display: str
    value: Any = None
    raw_value: str | None = None
    formula: str | None = None
    has_cached_value: bool = True
    kind: str = "empty"  # empty | text | number | date | boolean | error | formula
    value_state: str = "empty"  # empty | numeric_zero | empty_string | placeholder_text | excel_error | missing_formula_cache | value | restricted | uninspected
    style_id: int | None = None
    number_format: str = ""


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
    """Detected Excel Table, mechanical structural block, or session-scoped manual region."""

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
    source: str  # "excel_table" | "detected_block" | "manual"
    region_kind: str = "conventional_table"
    evidence_class: str = "inferred"  # observed | derived | inferred | manual
    interpretation_status: str = "inferred"  # confirmed | inferred | ambiguous | manual
    density: float = 0.0
    formula_ratio: float = 0.0
    supporting_observations: tuple[str, ...] = ()
    is_manual: bool = False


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
    coverage: str  # "exact" | "sampled" | "leading_region"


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
    coverage: str = "metadata"  # metadata | exact | leading_region | partial | restricted
    regions: list[RegionInfo] = field(default_factory=list)
    columns: list[ColumnProfile] = field(default_factory=list)
    object_counts: dict[str, int] = field(default_factory=dict)
    discovered: bool = False
    inspected_cell_budget: int = 0
    inconsistent_formula_count: int = 0
    scan_level: str = "metadata"  # metadata | quick | adaptive | deep
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)
    value_state_counts: dict[str, int] = field(default_factory=dict)
    distant_region_detected: bool = False
    uninspected_note: str = ""


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    """Static Precedent -> Dependent relationship, object link, or external/unresolved reference."""

    source_sheet: str
    target_sheet: str
    ref_count: int
    edge_kind: str  # "cross_sheet" | "named_range" | "structured_table" | "object_relationship" | "external_ref" | "unresolved_or_dynamic" | "restricted_ref"
    sample_refs: tuple[str, ...] = ()
    direction: str = "precedent_to_dependent"
    resolution_status: str = "resolved"  # "resolved" | "partial" | "external_unverified" | "unresolved" | "restricted"
    coverage: str = "exact"
    is_heuristic: bool = False


@dataclass(frozen=True, slots=True)
class FindingItem:
    """Concise, coverage-labeled workbook finding."""

    severity: str  # "error" | "warning" | "info"
    category: str
    sheet_name: str
    title: str
    detail: str
    coverage: str  # "exact" | "leading_region" | "sampled" | "metadata"
    coord: str | None = None
    is_heuristic: bool = False


@dataclass(frozen=True, slots=True)
class NamedRangeInfo:
    """Defined name entry discovered in workbook metadata."""

    name: str
    scope: str
    target: str


@dataclass(frozen=True, slots=True)
class FormulaRefItem:
    """Single parsed static formula reference preserving compact range bounds and status."""

    ref_kind: str
    source_sheet: str
    target_ref: str
    first: tuple[int, int] | None = None
    last: tuple[int, int] | None = None
    resolution_status: str = "resolved"
    external_workbook: str | None = None
    raw_token: str = ""


@dataclass(frozen=True, slots=True)
class FormulaRecord:
    """Bounded indexed formula record used for lineage and inspector analysis."""

    sheet_name: str
    row: int
    col: int
    coord: str
    formula: str
    cached_display: str
    has_cached_value: bool
    kind: str
    formula_kind: str
    functions: tuple[str, ...]
    depth: int
    signature_hex: str
    refs: tuple[FormulaRefItem, ...]
    unresolved_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExternalLinkItem:
    """Safely masked external workbook, connection, Power Query, or hyperlink reference."""

    workbook_identity: str
    masked_target: str
    link_type: str  # "external_workbook" | "external_connection" | "power_query" | "hyperlink" | "unresolved_external"
    referring_sheet: str
    ref_count: int
    sample_coords: tuple[str, ...] = ()
    resolution_status: str = "detected_unverified"
    detail: str = ""


@dataclass(frozen=True, slots=True)
class PivotDetail:
    """Static pivot table metadata, fields, aggregations, and relationships without reading cache records."""

    pivot_id: str
    name: str
    sheet_name: str
    sheet_alias: str
    location_ref: str
    cache_id: str
    source_kind: str  # worksheet | table | external | consolidation | data_model | restricted | unresolved
    source_sheet: str | None
    source_ref: str | None
    source_table: str | None
    row_fields: tuple[str, ...] = ()
    col_fields: tuple[str, ...] = ()
    filter_fields: tuple[str, ...] = ()
    value_fields: tuple[tuple[str, str], ...] = ()  # (field_name, aggregation)
    grouping_fields: tuple[str, ...] = ()
    calculated_fields: tuple[tuple[str, str], ...] = ()  # (name, formula)
    shared_cache_peers: tuple[str, ...] = ()
    refresh_on_load: bool = False
    refreshed_by: str = ""
    refreshed_date_serial: str = ""
    record_count: int | None = None
    save_data: bool = True
    status: str = "parsed"  # parsed | detected_only | restricted | unresolved | unsupported
    status_note: str = ""
    upstream_refs: tuple[str, ...] = ()
    downstream_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkbookObjectItem:
    """Unified static inventory object with stable session ID and source location."""

    object_id: str
    category: str  # excel_table | pivot_table | named_range | chart | conditional_formatting | data_validation | comment | drawing | power_query | vba_module | external_connection | external_workbook | query_table
    name: str
    sheet_name: str
    location_ref: str
    status: str  # parsed | detected_only | partial | restricted | unresolved | unsupported
    evidence_class: str  # observed | derived | inferred | partial | unresolved | unavailable
    detail: str = ""
    upstream_refs: tuple[str, ...] = ()
    downstream_refs: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PackageFootprintItem:
    """Compressed and uncompressed OOXML part footprint summary."""

    part_path: str
    category: str
    compressed_bytes: int
    uncompressed_bytes: int


@dataclass(frozen=True, slots=True)
class FormulaFamilySummary:
    """Grouped formula pattern family across a sheet or workbook."""

    signature_hex: str
    sample_formula: str
    count: int
    sheets: tuple[str, ...]
    functions: tuple[str, ...]
    sample_coords: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FormulaReviewCandidate:
    """Heuristic review candidate (neighbor deviation, hardcoded value in formula region, wide range, redundant calc)."""

    candidate_kind: str  # neighbor_deviation | hardcoded_in_formula_region | wide_range_ref | redundant_calc | deep_nesting
    sheet_name: str
    coord: str
    detail: str
    evidence: str
    coverage: str


@dataclass(frozen=True, slots=True)
class RegionDependencyEdge:
    """Observed static Precedent -> Dependent relationship between regions."""

    source_sheet: str
    source_region: str
    target_sheet: str
    target_region: str
    ref_count: int
    edge_kind: str
    sample_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GraphPathResult:
    """Directed path search result between two sheets or nodes."""

    source: str
    target: str
    paths: tuple[tuple[str, ...], ...]
    shortest_hops: int | None
    coverage_warning: str = ""


@dataclass(frozen=True, slots=True)
class GraphBottleneckItem:
    """Structural connector/bottleneck sheet candidate ranked by unweighted betweenness and fan-in/out."""

    sheet_name: str
    betweenness: float
    in_degree: int
    out_degree: int
    weighted_flow: int


@dataclass(frozen=True, slots=True)
class ArchitectureCandidate:
    """Evidence-backed architectural role candidate for a region or sheet."""

    role_category: str  # source | intermediate_calc | parameter | aggregation | output | repeated_structure | manual_intervention | maintainability_risk
    sheet_name: str
    region_name: str
    cell_range: str
    evidence_class: str  # observed | derived | inferred | partial | unresolved | unavailable
    rationale: str


@dataclass(frozen=True, slots=True)
class ArchitectureSummary:
    """Workbook architectural interpretation and OOXML storage footprint."""

    candidates: tuple[ArchitectureCandidate, ...]
    complex_chains: tuple[tuple[str, ...], ...]
    footprints_by_category: tuple[tuple[str, int, int, int], ...]  # (category, part_count, compressed_bytes, uncompressed_bytes)
    total_compressed_bytes: int
    total_uncompressed_bytes: int
    storage_note: str


@dataclass(frozen=True, slots=True)
class HealthDimensionScore:
    """Explainable score for one workbook health dimension."""

    dimension_id: str  # structural | formula | traceability | technical_errors
    label_key: str
    base_weight: float
    effective_weight: float
    score: float | None  # None when non-applicable or withheld
    applicable: bool
    status: str  # scored | non_applicable | provisional | withheld
    coverage_note: str
    positives: tuple[str, ...] = ()
    negatives: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ImprovementRecommendation:
    """Actionable advisory review recommendation tied to a negative score contribution."""

    issue: str
    sheet_name: str
    location: str
    evidence: str
    dimension: str
    suggestion: str
    uncertainty: str
    coord: str | None = None


@dataclass(frozen=True, slots=True)
class HealthScoreReport:
    """Transparent, deterministic, versioned advisory structural health score (0-100)."""

    methodology_version: str
    overall_score: float | None
    status: str  # ready | provisional | withheld
    status_note: str
    disclaimer: str
    dimensions: tuple[HealthDimensionScore, ...]
    recommendations: tuple[ImprovementRecommendation, ...]


@dataclass(frozen=True, slots=True)
class SearchHit:
    """Unified Ctrl+F search result across workbook structures, formulas, values, and findings."""

    category: str  # cell_value | formula | function | reference | worksheet | named_range | object | region | finding
    sheet_name: str
    location: str
    title: str
    preview: str
    row: int | None = None
    col: int | None = None


@dataclass(frozen=True, slots=True)
class GraphMetrics:
    """Transparent graph-theoretic summary of observed internal sheet dependencies."""

    node_count: int
    edge_count: int
    total_ref_count: int
    in_degree: dict[str, int]
    out_degree: dict[str, int]
    weighted_in: dict[str, int]
    weighted_out: dict[str, int]
    scc_groups: tuple[tuple[str, ...], ...]
    longest_chain_length: int | None
    longest_chain_path: tuple[str, ...]
    most_referenced_sheet: tuple[str, int] | None
    most_dependent_sheet: tuple[str, int] | None
    downstream_reach: dict[str, int]
    top_influential: tuple[tuple[str, int, int], ...]  # (sheet, reach_count, weighted_out)
    layers: dict[str, int]
    coverage: str


@dataclass(frozen=True, slots=True)
class FormulaAnalyticsSummary:
    """Structural formula complexity and reference breakdown."""

    total_formulas: int
    distinct_patterns: int
    top_functions: tuple[tuple[str, int], ...]
    top_patterns: tuple[tuple[str, int, str], ...]  # (signature_hex, count, sample_formula)
    max_nesting_depth: int
    avg_nesting_depth: float
    internal_ref_count: int
    cross_sheet_ref_count: int
    external_ref_count: int
    dynamic_unresolved_count: int
    error_cell_count: int
    missing_cache_count: int
    formula_density_by_sheet: tuple[tuple[str, int, int, float], ...]
    inconsistent_candidates: tuple[tuple[str, str, str], ...]
    coverage: str


@dataclass(frozen=True, slots=True)
class LineageNode:
    """Single node in focused cell-level formula lineage."""

    node_id: str
    sheet_name: str
    coord_label: str
    display_label: str
    node_kind: str
    formula: str | None = None
    cached_display: str = ""
    has_cached_value: bool = True
    depth: int = 0
    is_focus: bool = False
    resolution_status: str = "resolved"


@dataclass(frozen=True, slots=True)
class LineageEdge:
    """Directed Precedent -> Dependent edge in focused cell lineage."""

    source_id: str
    target_id: str
    ref_kind: str
    label: str = ""
    resolution_status: str = "resolved"


@dataclass(frozen=True, slots=True)
class LineageGraph:
    """Bounded focused upstream/downstream lineage graph for a selected cell."""

    focus_sheet: str
    focus_coord: str
    focus_formula: str | None
    nodes: tuple[LineageNode, ...]
    edges: tuple[LineageEdge, ...]
    direct_precedents: tuple[FormulaRefItem, ...]
    direct_dependents: tuple[tuple[str, str, str], ...]
    impacted_sheets: tuple[str, ...]
    is_complete_reverse: bool
    coverage_note: str
    cell_cycle_detected: bool = False
    cell_cycle_path: tuple[str, ...] = ()


@dataclass(slots=True)
class WorkbookIntelligence:
    """Unified intelligence payload shared across Overview, Explorer, X-Ray, Dependencies, and Data Studio."""

    source_mtime_ns: int
    source_size: int
    sha256_prefix: str
    edges: list[DependencyEdge] = field(default_factory=list)
    external_links: list[ExternalLinkItem] = field(default_factory=list)
    external_index_map: dict[int, tuple[str, str]] = field(default_factory=dict)
    graph_metrics: GraphMetrics | None = None
    formula_analytics: FormulaAnalyticsSummary | None = None
    findings: list[FindingItem] = field(default_factory=list)
    formula_records: dict[tuple[str, int, int], FormulaRecord] = field(default_factory=dict)
    formula_index_truncated: bool = False
    reverse_index: dict[tuple[str, int, int], list[tuple[str, int, int]]] = field(default_factory=dict)
    range_reverse_index: dict[str, list[tuple[int, int, int, int, str, int, int]]] = field(default_factory=dict)
    coverage_status: str = "exact"
    coverage_note: str = ""
    pivots: list[PivotDetail] = field(default_factory=list)
    objects: list[WorkbookObjectItem] = field(default_factory=list)
    package_footprints: list[PackageFootprintItem] = field(default_factory=list)
    formula_families: list[FormulaFamilySummary] = field(default_factory=list)
    review_candidates: list[FormulaReviewCandidate] = field(default_factory=list)
    region_edges: list[RegionDependencyEdge] = field(default_factory=list)
    bottlenecks: list[GraphBottleneckItem] = field(default_factory=list)
    architecture: ArchitectureSummary | None = None
    health_score: HealthScoreReport | None = None
    _sheet_cache: dict[str, Any] = field(default_factory=dict, repr=False)
    _base_ext_links: list[ExternalLinkItem] = field(default_factory=list, repr=False)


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
    source_mtime_ns: int = 0
    source_size_snapshot: int = 0
