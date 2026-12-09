"""Separate restricted reader records from report-ready metrics."""
from dataclasses import dataclass, field, replace
from pathlib import Path
from collections.abc import Callable

@dataclass(frozen=True, slots=True)
class Limits:
    archive_bytes: int = 1024**3
    entries: int = 12_000
    central_bytes: int = 16 * 1024**2
    expanded_bytes: int = 3 * 1024**3
    part_bytes: int = 768 * 1024**2
    read_bytes: int = 8 * 1024**3
    ratio: int = 500
    xml_depth: int = 48
    xml_nodes: int = 60_000_000
    xml_names: int = 4_096
    record_nodes: int = 70_000
    record_chars: int = 4_000_000
    cells: int = 20_000_000
    strings_bytes: int = 8 * 1024**2
    disk_bytes: int = 128 * 1024**2
    graph_edges: int = 12_000
    shared_formulas: int = 2_000
    patterns: int = 3_000
    regions: int = 40
    columns: int = 48
    distinct: int = 2_000
    sample: int = 256
    min_group: int = 10
    report_rows: int = 12_000
    optional_bytes: int = 8 * 1024**2
    relation_rows: int = 512
    relation_pairs: int = 180
    relation_bytes: int = 24 * 1024**2
    export_rows: int = 3_000_000
    export_bytes: int = 1024**3

    @classmethod
    def for_profile(cls, name):
        limits = cls()
        if name == "large":
            return replace(limits, archive_bytes=2*1024**3, expanded_bytes=12*1024**3,
                           part_bytes=3*1024**3, read_bytes=40*1024**3, xml_nodes=420_000_000,
                           cells=75_000_000, graph_edges=24_000, regions=64, columns=96,
                           disk_bytes=512*1024**2, export_rows=10_000_000, export_bytes=6*1024**3)
        return limits

@dataclass(frozen=True, slots=True)
class Policy:
    mode: str = "metadata"
    scratch: Path | None = None
    report_policy: str = "redacted"
    lexicon: dict | None = None
    resource_profile: str = "standard"
    progress: Callable[[int], None] | None = None
    allow_visible_shared_strings: bool = False
    engine: str = "auto"
    cancellation: object | None = None
    memory_limit_mb: int | None = None
    threads: int | None = None
    stage_hook: Callable[[str], None] | None = None
    region_overrides: tuple | None = None
    staging_session: object | None = None

    @property
    def structure(self):
        return self.mode in ("structure", "profile", "architecture", "export")

    @property
    def values(self):
        return self.mode in ("profile", "architecture", "export")

    @property
    def architecture(self):
        return self.mode in ("architecture", "export")

    @property
    def restricted_cells(self):
        return self.structure

@dataclass(frozen=True, slots=True)
class Metric:
    scope: str
    label: str
    value: str | int | float | None
    state: str = "exact"
    n: int | None = None
    note: str = ""

SECTIONS = (
    "Summary", "Structure", "Data Profile", "Formulas", "Dependencies",
    "Macros", "Connections", "KPI Candidates", "Findings", "Methodology", "Audit Limits",
)
ARCH_SECTIONS = ("Regions", "Semantics", "Relationships", "AS-IS", "TO-BE", "Validation")

@dataclass(slots=True)
class AnalysisResult:
    mode: str
    limits: Limits
    rows: dict[str, list[Metric]] = field(default_factory=lambda: {key: [] for key in SECTIONS})
    partial: set[str] = field(default_factory=set)
    integrity: str = "pending"
    seconds: float = 0
    report_count: int = 0
    report_policy: str = "redacted"
    resource_profile: str = "standard"
    aliases: dict[str, str] = field(default_factory=dict)
    regions: list = field(default_factory=list)
    proposals: list = field(default_factory=list)
    joins: list = field(default_factory=list)
    export_blocks: set[str] = field(default_factory=set)
    coverage: dict = field(default_factory=dict)
    inventory: object | None = None
    sheet_classifications: dict = field(default_factory=dict)
    region_classifications: dict = field(default_factory=dict)
    lineage: object | None = None
    relational_report: object | None = None
    schema_advice: object | None = None
    stage_timings: dict = field(default_factory=dict)

    @property
    def sections(self):
        return (*SECTIONS, *ARCH_SECTIONS) if self.mode in ("architecture", "export") else SECTIONS

    def describe(self, alias, name):
        if self.report_policy == "internal" and name:
            self.aliases[alias] = name[:240]

    def add(self, section, scope, label, value=None, state="exact", n=None, note=""):
        if self.report_count >= self.limits.report_rows:
            self.partial.add("report_budget")
            return
        self.rows.setdefault(section, []).append(Metric(scope, label, value, state, n, note))
        self.report_count += 1

@dataclass(slots=True)
class Sheet:
    alias: str
    name: str
    part: str | None
    visibility: str
    protected: bool = False
    dimension: str | None = None
    kind: str = "unknown"
    table_ids: list[str] = field(default_factory=list)
    hidden_columns: list[tuple[int, int]] = field(default_factory=list)
    hidden_rows: bool = False
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)
    merge_limit: bool = False

@dataclass(frozen=True, slots=True)
class Cell:
    row: int
    col: int
    kind: str
    value: object = None
    raw_numeric: str | None = None
    formula: str | None = None
    formula_kind: str | None = None
    shared_index: str | None = None
    formula_range: str | None = None
    cached: bool = False
    source_type: str | None = None
    source_value: str | None = None
    style: int | None = None
    format_id: int | None = None
    format_code: str | None = None
    formula_options: tuple = ()

@dataclass(frozen=True, slots=True)
class Row:
    sheet: str
    number: int
    cells: tuple[Cell, ...]
    restricted: bool = False
