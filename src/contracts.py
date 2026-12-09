"""Stable R01+ interface contracts for ingestion, staging, discovery, validation, batch, and export."""
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Iterator, Protocol, runtime_checkable

from .capabilities import CapabilityEntry, CapabilityState
from .models import Limits
from .security import AuditError


@dataclass(frozen=True, slots=True)
class SourceDigest:
    """Pre- and post-operation cryptographic source identity."""

    sha256: str
    size_bytes: int
    algorithm: str = "sha256"


@dataclass(frozen=True, slots=True)
class ProvenanceRef:
    """Exact source coordinate lineage without leaking protected payloads."""

    source_sha256: str
    sheet_alias: str
    region_alias: str | None = None
    row: int | None = None
    col: int | None = None
    xml_part: str | None = None


@dataclass(frozen=True, slots=True)
class AuthorizationScope:
    """Explicit opt-in authorization scope; every sensitive capability defaults to False."""

    read_only_source: bool = False
    output_write: bool = False
    allow_temp_data: bool = False
    allow_visible_shared_strings: bool = False
    allow_internal_names: bool = False
    allow_data_export: bool = False
    allow_formula_data: bool = False
    allow_analytical_sql: bool = False
    approved_regions: tuple[str, ...] = ()
    approved_plan_path: Path | None = None


class CancellationToken:
    """Thread-safe cooperative cancellation token checked at bounded stage/chunk boundaries."""

    def __init__(self) -> None:
        self._event = Event()
        self._reason: str = ""

    def cancel(self, reason: str = "user_cancelled") -> None:
        self._reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        return self._reason

    def check(self) -> None:
        if self._event.is_set():
            raise AuditError("interrupted", 130, (self._reason,) if self._reason else ())


@dataclass(frozen=True, slots=True)
class SheetDescriptor:
    """Workbook sheet visibility and protection metadata prior to content opening."""

    alias: str
    visibility: str
    kind: str
    protected: bool
    part_path: str | None
    hidden_rows: bool = False
    hidden_columns: tuple[tuple[int, int], ...] = ()
    capability: CapabilityState = CapabilityState.NOT_EVALUATED


@dataclass(frozen=True, slots=True)
class WorkbookEnvelope:
    """Validated OpenXML package preflight summary before any worksheet read."""

    source_digest: SourceDigest
    workbook_part: str
    date1904: bool
    workbook_protected: bool
    sheets: tuple[SheetDescriptor, ...]
    component_counts: dict[str, int]
    capabilities: tuple[CapabilityEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class IngestionRequest:
    """Bounded, authorized request to stream an OpenXML workbook."""

    source_path: Path
    limits: Limits
    authorization: AuthorizationScope
    scratch_dir: Path | None = None
    chunk_rows: int = 8192
    cancellation: CancellationToken | None = None


@dataclass(frozen=True, slots=True)
class CellRecord:
    """Canonical passive cell representation preserving exact text, types, and cache state."""

    row: int
    col: int
    kind: str
    value: object
    raw_xml_type: str | None
    raw_xml_value: str | None
    style_id: int | None
    format_id: int | None
    format_code: str | None
    formula_text: str | None = None
    formula_kind: str | None = None
    cached_value_present: bool = False
    cache_status: CapabilityState = CapabilityState.NOT_EVALUATED


@dataclass(frozen=True, slots=True)
class IngestionChunk:
    """Bounded row batch yielded from an authorized visible unprotected sheet."""

    sheet_alias: str
    row_numbers: tuple[int, ...]
    rows: tuple[tuple[CellRecord, ...], ...]
    scanned_cell_count: int


@dataclass(frozen=True, slots=True)
class IngestionReport:
    """Summary of completed workbook ingestion and explicit capability coverage."""

    envelope: WorkbookEnvelope
    scanned_rows: int
    scanned_cells: int
    hidden_cells_excluded: bool
    capabilities: tuple[CapabilityEntry, ...]
    partial_codes: tuple[str, ...] = ()


@runtime_checkable
class IngestionEngine(Protocol):
    """Protocol for security-gated hybrid OOXML/Calamine workbook ingestion."""

    def inspect_envelope(self, request: IngestionRequest) -> WorkbookEnvelope:
        """Validate ZIP/XML bounds and extract sheet visibility/protection metadata."""
        ...

    def stream_chunks(self, request: IngestionRequest, envelope: WorkbookEnvelope) -> Iterator[IngestionChunk]:
        """Yield visible unprotected cell chunks while respecting limits and cancellation."""
        ...


@dataclass(frozen=True, slots=True)
class StagedTableSpec:
    """Schema & provenance descriptor for a staged canonical or analytical table."""

    table_alias: str
    provenance: ProvenanceRef
    column_names: tuple[str, ...]
    type_policies: tuple[str, ...]
    row_count: int
    has_formulas: bool = False


@dataclass(frozen=True, slots=True)
class StagingReceipt:
    """Verification receipt for staged canonical and columnar analytical tables."""

    staging_dir: Path
    canonical_db_path: Path | None
    analytical_db_path: Path | None
    parquet_paths: tuple[Path, ...] = ()
    tables: tuple[StagedTableSpec, ...] = ()
    capabilities: tuple[CapabilityEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class StagingQueryHandle:
    """Read-only handle to query staged analytical tables offline."""

    engine_name: str
    database_path: Path
    table_names: tuple[str, ...]


@runtime_checkable
class StagingStore(Protocol):
    """Protocol for canonical lossless and DuckDB/Polars analytical staging."""

    def stage_workbook(
        self,
        envelope: WorkbookEnvelope,
        chunks: Iterator[IngestionChunk],
        staging_dir: Path,
        authorization: AuthorizationScope,
        limits: Limits,
        cancellation: CancellationToken | None = None,
    ) -> StagingReceipt:
        """Persist lossless canonical records and authorized analytical staging."""
        ...

    def open_readonly(self, receipt: StagingReceipt) -> StagingQueryHandle:
        """Open a hardened offline read-only query handle over staged tables."""
        ...


@dataclass(frozen=True, slots=True)
class KeyCandidate:
    """Observed single or composite key candidate with explicit coverage state."""

    region_alias: str
    column_aliases: tuple[str, ...]
    row_count: int
    distinct_count: int
    capability: CapabilityState


@dataclass(frozen=True, slots=True)
class ForeignKeyCandidate:
    """Observed inclusion dependency candidate between two authorized regions."""

    source_region: str
    source_column: str
    target_region: str
    target_column: str
    inclusion_ratio: float | None
    unmatched_count: int
    multiplicity: str
    capability: CapabilityState


@dataclass(frozen=True, slots=True)
class FunctionalDependencyFinding:
    """Observed functional dependency status across non-null determinant/dependent pairs."""

    region_alias: str
    determinant_columns: tuple[str, ...]
    dependent_column: str
    group_count: int
    violation_groups: int
    violation_rows: int
    capability: CapabilityState


@dataclass(frozen=True, slots=True)
class RelationshipDiscoveryResult:
    """All discovered key, FK, FD, and model proposals with capability metadata."""

    keys: tuple[KeyCandidate, ...] = ()
    foreign_keys: tuple[ForeignKeyCandidate, ...] = ()
    functional_dependencies: tuple[FunctionalDependencyFinding, ...] = ()
    proposals: tuple[dict[str, object], ...] = ()
    capabilities: tuple[CapabilityEntry, ...] = ()


@runtime_checkable
class RelationshipDiscoverer(Protocol):
    """Protocol for exact or bounded relationship discovery over staged tables."""

    def discover(
        self,
        handle: StagingQueryHandle,
        limits: Limits,
        cancellation: CancellationToken | None = None,
    ) -> RelationshipDiscoveryResult:
        """Discover keys, FKs, FDs, and conservative model proposals."""
        ...


@dataclass(frozen=True, slots=True)
class ColumnQualitySummary:
    """Per-column statistical and privacy-thresholded quality profile."""

    column_alias: str
    row_count: int
    nonnull_count: int
    distinct_count: int | None
    mean_text: str | None
    variance_text: str | None
    iqr_text: str | None
    mad_text: str | None
    capability: CapabilityState
    suppressed_metrics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReconciliationCheck:
    """Exact row, multiplicity, and decimal reconciliation check result."""

    check_name: str
    scope: str
    expected_value: str | int
    observed_value: str | int
    passed: bool
    capability: CapabilityState


@dataclass(frozen=True, slots=True)
class QualityValidationReport:
    """Aggregated quality profile, 6-bucket coverage accounting, and reconciliationchecks."""

    column_summaries: tuple[ColumnQualitySummary, ...]
    reconciliations: tuple[ReconciliationCheck, ...]
    coverage_buckets: dict[str, int]
    capabilities: tuple[CapabilityEntry, ...]


@runtime_checkable
class QualityValidator(Protocol):
    """Protocol for quality profiling and canonical-to-analytical reconciliation."""

    def validate(
        self,
        receipt: StagingReceipt,
        handle: StagingQueryHandle | None,
        limits: Limits,
        cancellation: CancellationToken | None = None,
    ) -> QualityValidationReport:
        """Compute quality metrics and verify canonical/analytical reconciliation."""
        ...


@dataclass(frozen=True, slots=True)
class BatchWorkbookItem:
    """Single workbook entry in an offline batch processing manifest."""

    item_id: str
    source_path: Path
    expected_sha256: str | None = None
    authorization: AuthorizationScope = field(default_factory=AuthorizationScope)


@dataclass(frozen=True, slots=True)
class BatchJobConfig:
    """Batch orchestration configuration bounded to approved local paths."""

    job_id: str
    output_root: Path
    items: tuple[BatchWorkbookItem, ...]
    limits: Limits
    max_workers: int = 1
    fail_fast: bool = False


@dataclass(frozen=True, slots=True)
class WorkbookJobOutcome:
    """Isolated per-workbook batch execution outcome."""

    item_id: str
    source_digest: SourceDigest | None
    status_code: int
    output_dir: Path | None
    capabilities: tuple[CapabilityEntry, ...] = ()
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class BatchRunReport:
    """Deterministic manifest-backed summary of an entire batch run."""

    job_id: str
    outcomes: tuple[WorkbookJobOutcome, ...]
    completed_count: int
    failed_count: int
    cancelled: bool = False


@runtime_checkable
class BatchOrchestrator(Protocol):
    """Protocol for isolated multi-workbook batch execution and checkpointing."""

    def run_batch(
        self,
        config: BatchJobConfig,
        cancellation: CancellationToken | None = None,
    ) -> BatchRunReport:
        """Execute workbooks sequentially or in bounded worker isolation."""
        ...


@dataclass(frozen=True, slots=True)
class ExportAuthorization:
    """Explicit opt-in authorization flags for export; never implicitly escalated."""

    allow_data_export: bool = False
    allow_formula_data: bool = False
    allow_analytical_sql: bool = False
    allow_internal_names: bool = False
    allow_visible_shared_strings: bool = False
    selected_regions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExportPlanRef:
    """Source-hash-bound approved transformation plan reference."""

    plan_path: Path
    source_sha256: str
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class ExportArtifactRef:
    """Sealed output artifact record with cryptographic checksum."""

    relative_path: str
    format_kind: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ExportReceipt:
    """Atomic, manifest-verified export output receipt."""

    output_dir: Path
    source_digest: SourceDigest
    artifacts: tuple[ExportArtifactRef, ...]
    validation_report: QualityValidationReport
    capabilities: tuple[CapabilityEntry, ...]
    manifest_sha256: str


@runtime_checkable
class ExportEngine(Protocol):
    """Protocol for authorized, verified, atomic export publication."""

    def export(
        self,
        receipt: StagingReceipt,
        validation: QualityValidationReport,
        output_dir: Path,
        authorization: ExportAuthorization,
        plan: ExportPlanRef | None = None,
        cancellation: CancellationToken | None = None,
    ) -> ExportReceipt:
        """Verify permissions, reconcile outputs, seal manifest.json, and publish atomically."""
        ...
