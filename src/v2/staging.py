"""Bounded staging, O(1) column type policy accumulation, and cleanup management."""
from contextlib import ExitStack
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from shutil import disk_usage
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any, Iterator

from src.capabilities import CapabilityEntry, CapabilityState
from src.contracts import (
    AuthorizationScope,
    CancellationToken,
    IngestionChunk,
    ProvenanceRef,
    StagedTableSpec,
    StagingQueryHandle,
    StagingReceipt,
    StagingStore,
    WorkbookEnvelope,
)
from src.exporter import INT64_SUM_BOUND, safe_sql_name
from src.models import Limits
from src.security import AuditError, local_path


@dataclass(frozen=True, slots=True)
class StagingConfig:
    """Explicit resource and authorization configuration for V2 staging."""

    memory_budget_bytes: int = 256 * 1024 * 1024
    batch_rows: int = 8192
    disk_budget_bytes: int = 1024**3
    threads: int = 4
    allow_temp_storage: bool = False
    temp_root: Path | None = None
    allow_persistent_export: bool = False


class StageTimer:
    """Lightweight stage-level duration recorder."""

    def __init__(self) -> None:
        self.durations: dict[str, float] = {}
        self._active: dict[str, float] = {}

    def start(self, name: str) -> None:
        self._active[name] = perf_counter()

    def stop(self, name: str) -> float:
        t0 = self._active.pop(name, None)
        if t0 is None:
            return 0.0
        dt = round(perf_counter() - t0, 6)
        self.durations[name] = round(self.durations.get(name, 0.0) + dt, 6)
        return dt


@dataclass(slots=True)
class ColumnPolicyAccumulator:
    """Streaming O(1)-memory analytical column type & scale accumulator (no abs_ints list!)."""

    index: int
    source_header: str
    kinds: set[str] = field(default_factory=set)
    formats: set[tuple[str, int | None, str | None]] = field(default_factory=set)
    has_formula: bool = False
    max_scale: int = 0
    max_int_digits: int = 0
    sum_abs: Decimal = field(default_factory=lambda: Decimal(0))
    invalid_dec: bool = False
    nonnull_count: int = 0

    def observe(
        self,
        kind: str,
        raw: str | None,
        fmt_id: int | None,
        fmt_code: str | None,
        has_formula: bool,
    ) -> None:
        if has_formula:
            self.has_formula = True
        if kind == "blank":
            return
        self.nonnull_count += 1
        self.kinds.add(kind)
        if kind in ("number", "currency", "percent"):
            self.formats.add((kind, fmt_id, fmt_code))
            if raw is None:
                self.invalid_dec = True
                return
            try:
                d = Decimal(raw)
                if not d.is_finite():
                    self.invalid_dec = True
                    return
                norm = d.normalize()
                tup = norm.as_tuple()
                exp = tup.exponent
                scale = max(0, -exp) if isinstance(exp, int) else 999
                int_digits = max(1, len(tup.digits) - scale)
                if scale > self.max_scale:
                    self.max_scale = scale
                if int_digits > self.max_int_digits:
                    self.max_int_digits = int_digits
                self.sum_abs += abs(d)
            except (InvalidOperation, TypeError, ValueError):
                self.invalid_dec = True

    def finalize(self, used_cols: set[str]) -> dict[str, object]:
        col_name = safe_sql_name(self.source_header, used_cols, f"col_{self.index:03}")
        policy = "text"
        scale = 0
        precision = 0
        scaled_name: str | None = None
        if (
            self.kinds
            and self.kinds <= {"number", "currency", "percent"}
            and not self.has_formula
            and len(self.formats) == 1
            and not self.invalid_dec
        ):
            if self.max_scale == 0:
                if self.sum_abs <= INT64_SUM_BOUND:
                    policy = "exact_integer"
                else:
                    policy = "exact_decimal_text"
            elif 1 <= self.max_scale <= 6:
                factor = Decimal(10) ** self.max_scale
                if self.sum_abs * factor <= INT64_SUM_BOUND:
                    policy = "scaled_integer_with_text"
                    scale = self.max_scale
                    precision = self.max_int_digits + scale
                    scaled_name = safe_sql_name(f"{col_name}_scaled_1e{scale}", used_cols, f"{col_name}_scaled")
                else:
                    policy = "exact_decimal_text"
            elif self.max_scale <= 18 and (self.max_int_digits + self.max_scale) <= 38:
                policy = "exact_decimal_text"
                scale = self.max_scale
                precision = self.max_int_digits + scale
            else:
                policy = "exact_decimal_text"
        elif self.kinds == {"date"} and not self.has_formula:
            policy = "iso_date_text"
        elif self.kinds == {"boolean"} and not self.has_formula:
            policy = "boolean_integer"
        return {
            "index": self.index,
            "source_header": self.source_header,
            "sql_name": col_name,
            "scaled_sql_name": scaled_name,
            "type_policy": policy,
            "scale_exponent": scale if policy == "scaled_integer_with_text" else 0,
            "divisor": (10 ** scale) if policy == "scaled_integer_with_text" else None,
            "decimal_precision": precision,
            "decimal_scale": scale,
        }


class BoundedStagingContext:
    """Manages authorized memory/temp-disk budgets and guaranteed cleanup via ExitStack."""

    def __init__(self, config: StagingConfig) -> None:
        self.config = config
        self.stack = ExitStack()
        self.memory_used = 0
        self.temp_dir: Path | None = None
        self.tier = "persistent_export" if config.allow_persistent_export else (
            "authorized_temp" if config.allow_temp_storage else "memory"
        )

    def __enter__(self) -> "BoundedStagingContext":
        return self

    def __exit__(self, *exc) -> None:
        self.stack.close()

    def track_memory(self, delta_bytes: int) -> bool:
        """Reserve memory within budget; returns False if exceeded without authorized temp."""
        if self.memory_used + delta_bytes > self.config.memory_budget_bytes:
            return False
        self.memory_used += delta_bytes
        return True

    def ensure_temp_dir(self) -> Path:
        """Allocate an authorized local temp directory, failing closed if unauthorized."""
        if not self.config.allow_temp_storage or self.config.temp_root is None:
            raise AuditError("temp_storage", 5, ("temp_staging_unauthorized",))
        local_path(self.config.temp_root)
        if not self.config.temp_root.is_dir():
            raise AuditError("temp_storage", 5)
        if disk_usage(self.config.temp_root).free < min(32 * 1024**2, self.config.disk_budget_bytes):
            raise AuditError("temp_storage", 5)
        if self.temp_dir is None:
            created = self.stack.enter_context(
                TemporaryDirectory(dir=self.config.temp_root, prefix=".v2-stage-")
            )
            local_path(Path(created))
            self.temp_dir = Path(created)
        return self.temp_dir

    def dir_bytes(self) -> int:
        if self.temp_dir is None or not self.temp_dir.exists():
            return 0
        return sum(p.stat().st_size for p in self.temp_dir.rglob("*") if p.is_file())


class StagedWorkbookStore(StagingStore):
    """R01 implementation of contracts.StagingStore supporting bounded staging + DuckDB."""

    def __init__(self, config: StagingConfig | None = None) -> None:
        self.config = config or StagingConfig()

    def stage_workbook(
        self,
        envelope: WorkbookEnvelope,
        chunks: Iterator[IngestionChunk],
        staging_dir: Path,
        authorization: AuthorizationScope,
        limits: Limits,
        cancellation: CancellationToken | None = None,
    ) -> StagingReceipt:
        from src.v2.duckdb_engine import DuckDBEngine
        import polars as pl

        if not authorization.allow_data_export and not authorization.allow_temp_data:
            raise AuditError("temp_storage", 5, ("staging_not_authorized",))
        local_path(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)
        duckdb_path = staging_dir / "staged.duckdb"
        temp_dir = staging_dir / ".ducktmp"
        temp_dir.mkdir(exist_ok=True)

        # Group chunks by sheet_alias and materialize bounded columnar tables
        by_sheet: dict[str, list[IngestionChunk]] = {}
        mem_used = 0
        for chunk in chunks:
            if cancellation is not None:
                cancellation.check()
            mem_used += chunk.scanned_cell_count * 96
            if mem_used > self.config.memory_budget_bytes and not authorization.allow_temp_data:
                raise AuditError("temp_storage", 5, ("memory_budget_exceeded",))
            by_sheet.setdefault(chunk.sheet_alias, []).append(chunk)

        specs: list[StagedTableSpec] = []
        with DuckDBEngine(
            duckdb_path,
            threads=self.config.threads,
            memory_limit_mb=max(128, self.config.memory_budget_bytes // (1024 * 1024)),
            temp_directory=temp_dir,
            max_temp_mb=max(256, limits.export_bytes // (1024 * 1024)),
            read_only=False,
        ) as engine:
            for sheet_alias, sheet_chunks in by_sheet.items():
                max_col = max(
                    (c.col for ch in sheet_chunks for row in ch.rows for c in row),
                    default=0,
                )
                if max_col == 0:
                    continue
                col_names = [f"C{i:03}" for i in range(1, max_col + 1)]
                rows_data: dict[str, list[object]] = {"_source_row": [], **{cn: [] for cn in col_names}}
                has_formulas = False
                row_count = 0
                for ch in sheet_chunks:
                    for r_num, row_cells in zip(ch.row_numbers, ch.rows, strict=True):
                        if cancellation is not None:
                            cancellation.check()
                        rows_data["_source_row"].append(r_num)
                        by_c = {c.col: c for c in row_cells}
                        for c_idx, cn in enumerate(col_names, 1):
                            cell = by_c.get(c_idx)
                            if cell is None or cell.kind == "blank":
                                rows_data[cn].append(None)
                            else:
                                if cell.formula_text is not None:
                                    has_formulas = True
                                val = cell.value if cell.kind == "text" else (
                                    cell.raw_xml_value if cell.raw_xml_value is not None else str(cell.value)
                                )
                                rows_data[cn].append(None if val is None else str(val))
                        row_count += 1
                tbl_name = f"stg_{sheet_alias}"
                df = pl.DataFrame(rows_data, strict=False)
                col_defs = [("_source_row", "BIGINT PRIMARY KEY")] + [(cn, "VARCHAR") for cn in col_names]
                engine.create_typed_table(tbl_name, col_defs)
                engine.insert_polars(tbl_name, df)
                specs.append(
                    StagedTableSpec(
                        table_alias=tbl_name,
                        provenance=ProvenanceRef(envelope.source_digest.sha256, sheet_alias),
                        column_names=tuple(col_names),
                        type_policies=tuple("text" for _ in col_names),
                        row_count=row_count,
                        has_formulas=has_formulas,
                    )
                )
            engine.commit()

        return StagingReceipt(
            staging_dir=staging_dir,
            canonical_db_path=None,
            analytical_db_path=duckdb_path,
            parquet_paths=(),
            tables=tuple(specs),
            capabilities=(
                CapabilityEntry(
                    capability="workbook_staging",
                    state=CapabilityState.VERIFIED,
                    scope="Workbook",
                    evidence="duckdb_hardened_staging",
                ),
            ),
        )

    def open_readonly(self, receipt: StagingReceipt) -> StagingQueryHandle:
        if receipt.analytical_db_path is None:
            raise AuditError("export_storage", 5)
        return StagingQueryHandle(
            engine_name="duckdb",
            database_path=receipt.analytical_db_path,
            table_names=tuple(t.table_alias for t in receipt.tables),
        )


class AuthorizedStagingSession:
    """Reusable ExitStack-managed staging lifecycle shared across analysis, relational verification, and export."""

    def __init__(
        self,
        config: StagingConfig,
        *,
        source_sha256: str = "",
        allow_canonical_cache: bool = False,
        limits: Limits | None = None,
    ) -> None:
        self.config = config
        self.source_sha256 = source_sha256
        self.allow_canonical_cache = bool(allow_canonical_cache and config.allow_temp_storage and config.temp_root is not None)
        self.limits = limits or Limits()
        self._ctx = BoundedStagingContext(config)
        self._duck = None
        self.staged_regions: dict[str, dict[str, object]] = {}
        self.canonical_ipc_paths: dict[str, Path] = {}
        self.canonical_sheet_meta: dict[str, dict[str, object]] = {}
        self.memory_budget_exceeded: bool = False
        self.disk_budget_exceeded: bool = False
        self._region_buffers: dict[str, dict[str, list]] = {}
        self._region_widths: dict[str, int] = {}
        self._region_drop: set[str] = set()
        self._canon_writers: dict[str, tuple[Any, Any]] = {}
        self.canonical_present_rows: dict[str, list[int]] = {}
        self.canonical_styles: list[str] = []
        self.canonical_formats: list[tuple[int | None, str | None]] = []
        self.canonical_date1904: bool = False

    def __enter__(self) -> "AuthorizedStagingSession":
        self._ctx.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        try:
            self.close_canonical_writers()
        finally:
            if self._duck is not None:
                try:
                    self._duck.close()
                finally:
                    self._duck = None
            self._region_buffers.clear()
            self._ctx.__exit__(*exc)

    def ensure_temp_dir(self) -> Path:
        return self._ctx.ensure_temp_dir()

    def get_duckdb(self):
        """Return lazily opened hardened DuckDBEngine (strictly :memory: unless temp storage authorized)."""
        if self._duck is not None:
            return self._duck
        from src.v2.duckdb_engine import DuckDBEngine

        mem_mb = max(64, int(self.config.memory_budget_bytes // (1024 * 1024)))
        if self.config.allow_temp_storage and self.config.temp_root is not None:
            tdir = self.ensure_temp_dir()
            duck_tmp = tdir / ".ducktmp"
            duck_tmp.mkdir(exist_ok=True)
            self._duck = DuckDBEngine(
                tdir / "session_stage.duckdb",
                threads=self.config.threads,
                memory_limit_mb=mem_mb,
                temp_directory=duck_tmp,
                max_temp_mb=max(128, int(self.config.disk_budget_bytes // (1024 * 1024))),
                read_only=False,
            )
        else:
            self._duck = DuckDBEngine(
                ":memory:",
                threads=self.config.threads,
                memory_limit_mb=min(512, mem_mb),
                temp_directory=None,
                read_only=False,
            )
        return self._duck

    def init_region_table(self, region_alias: str, width: int) -> str:
        """Create or return the DuckDB table name for an authorized resolved region."""
        if region_alias in self.staged_regions:
            return str(self.staged_regions[region_alias]["table_name"])
        tbl_name = f"stg_{region_alias.replace('/', '_')}"
        eng = self.get_duckdb()
        cols = [("_source_row", "BIGINT PRIMARY KEY")] + [(f"C{i:03}", "VARCHAR") for i in range(1, width + 1)]
        eng.create_typed_table(tbl_name, cols)
        self.staged_regions[region_alias] = {"table_name": tbl_name, "width": width, "row_count": 0}
        self._region_widths[region_alias] = width
        buf: dict[str, list] = {"_source_row": []}
        for i in range(1, width + 1):
            buf[f"C{i:03}"] = []
        self._region_buffers[region_alias] = buf
        return tbl_name

    def append_region_rows(
        self,
        region_alias: str,
        width: int,
        rows_batch: dict[str, list[object]],
        cancellation: CancellationToken | None = None,
    ) -> bool:
        """Append buffered region rows and flush chunked batches into DuckDB."""
        if region_alias in self._region_drop:
            return False
        if cancellation is not None:
            cancellation.check()
        n = len(rows_batch.get("_source_row", ()))
        if n == 0:
            return True
        est_bytes = max(256, n * max(1, width) * 32)
        if not self.config.allow_temp_storage and not self._ctx.track_memory(est_bytes):
            self.memory_budget_exceeded = True
            self._region_drop.add(region_alias)
            self._region_buffers.pop(region_alias, None)
            if region_alias in self.staged_regions:
                tbl = str(self.staged_regions.pop(region_alias)["table_name"])
                try:
                    self.get_duckdb().conn.execute(f'DROP TABLE IF EXISTS "{tbl}"')
                except Exception:
                    pass
            return False
        tbl_name = self.init_region_table(region_alias, width)
        buf = self._region_buffers[region_alias]
        for k, vals in rows_batch.items():
            buf[k].extend(vals)
        if len(buf["_source_row"]) >= self.config.batch_rows:
            self.flush_region(region_alias)
        return True

    def flush_region(self, region_alias: str) -> None:
        buf = self._region_buffers.get(region_alias)
        if not buf or not buf["_source_row"]:
            return
        import polars as pl

        tbl_name = str(self.staged_regions[region_alias]["table_name"])
        width = self._region_widths[region_alias]
        schema = {"_source_row": pl.Int64, **{f"C{i:03}": pl.String for i in range(1, width + 1)}}
        df = pl.DataFrame(buf, schema=schema)
        self.get_duckdb().insert_polars(tbl_name, df)
        self.staged_regions[region_alias]["row_count"] = int(self.staged_regions[region_alias]["row_count"]) + df.height
        for lst in buf.values():
            lst.clear()

    def flush_all_regions(self) -> None:
        for alias in list(self._region_buffers):
            self.flush_region(alias)

    def stage_canonical_batch(self, sheet_alias: str, batch: Any) -> bool:
        """Persist an authorized CanonicalBatch shard as uncompressed Arrow IPC for export reuse."""
        if not self.allow_canonical_cache or self.disk_budget_exceeded or batch.row_count == 0:
            return False
        import json as _json
        import pyarrow as pa
        import pyarrow.ipc as pa_ipc

        tdir = self.ensure_temp_dir()
        if self._ctx.dir_bytes() > self.config.disk_budget_bytes:
            self.disk_budget_exceeded = True
            return False

        self.canonical_present_rows.setdefault(sheet_alias, []).extend(batch.row_numbers)

        # Serialize columnar cell arrays without pickle
        n_cells = batch.cell_count
        if n_cells:
            n_rows_arr = []
            for r_num, (s_i, e_i) in zip(batch.row_numbers, batch.row_slices, strict=True):
                if e_i > s_i:
                    n_rows_arr.extend([r_num] * (e_i - s_i))
            b_vals = batch.values
            b_kinds = batch.kinds
            val_strs: list[str | None] = []
            for i in range(n_cells):
                k = b_kinds[i]
                v = b_vals[i]
                if k == "text":
                    val_strs.append("" if v is None else str(v))
                elif k == "blank":
                    val_strs.append(None)
                else:
                    rv = batch.raw_values[i]
                    val_strs.append(rv if rv is not None else (None if v is None else str(v)))
            if batch.compact_mode and batch.formula_cells_idx:
                f_texts: list[str | None] = [None] * n_cells
                f_kinds: list[str | None] = [None] * n_cells
                f_sis: list[str | None] = [None] * n_cells
                f_refs: list[str | None] = [None] * n_cells
                f_cached: list[bool] = [False] * n_cells
                f_opts: list[str | None] = [None] * n_cells
                for idx, (ft, fk, fsi, fr, fc, fo) in batch.formula_cells_idx.items():
                    f_texts[idx] = ft
                    f_kinds[idx] = fk
                    f_sis[idx] = fsi
                    f_refs[idx] = fr
                    f_cached[idx] = bool(fc)
                    if fo:
                        f_opts[idx] = _json.dumps(list(fo), ensure_ascii=False, separators=(",", ":"))
            else:
                f_texts = batch.formulas if batch.formulas else [None] * n_cells
                f_kinds = batch.formula_kinds if batch.formula_kinds else [None] * n_cells
                f_sis = batch.shared_indices if batch.shared_indices else [None] * n_cells
                f_refs = batch.formula_ranges if batch.formula_ranges else [None] * n_cells
                f_cached = batch.cached_flags if batch.cached_flags else [False] * n_cells
                f_opts = [
                    _json.dumps(list(opt), ensure_ascii=False, separators=(",", ":")) if opt else None
                    for opt in batch.formula_options
                ] if batch.formula_options else [None] * n_cells
            tbl = pa.table({
                "row": pa.array(n_rows_arr, type=pa.int32()),
                "col": pa.array(batch.cols, type=pa.int32()),
                "kind": pa.array(b_kinds, type=pa.string()),
                "value": pa.array(val_strs, type=pa.string()),
                "raw_type": pa.array(batch.raw_types, type=pa.string()),
                "raw_value": pa.array(batch.raw_values, type=pa.string()),
                "style": pa.array(batch.styles, type=pa.int32()),
                "fmt_id": pa.array(batch.format_ids if batch.format_ids else [None] * n_cells, type=pa.int32()),
                "fmt_code": pa.array(batch.format_codes if batch.format_codes else [None] * n_cells, type=pa.string()),
                "formula": pa.array(f_texts, type=pa.string()),
                "formula_kind": pa.array(f_kinds, type=pa.string()),
                "shared_index": pa.array(f_sis, type=pa.string()),
                "formula_range": pa.array(f_refs, type=pa.string()),
                "cached": pa.array(f_cached, type=pa.bool_()),
                "formula_options": pa.array(f_opts, type=pa.string()),
                "sst_index": pa.array(batch.shared_string_indices if batch.shared_string_indices else [None] * n_cells, type=pa.int32()),
            })
        else:
            return True

        writer_pair = self._canon_writers.get(sheet_alias)
        if writer_pair is None:
            ipc_path = tdir / f"canon_{sheet_alias}.arrow"
            sink = pa.OSFile(str(ipc_path), "wb")
            writer = pa_ipc.new_file(sink, tbl.schema)
            self._canon_writers[sheet_alias] = (writer, sink)
            self.canonical_ipc_paths[sheet_alias] = ipc_path
        else:
            writer, _ = writer_pair
        writer.write_table(tbl)
        return True

    def close_canonical_writers(self) -> None:
        for alias, (writer, sink) in list(self._canon_writers.items()):
            try:
                writer.close()
            finally:
                try:
                    sink.close()
                except Exception:
                    pass
        self._canon_writers.clear()

    def iter_canonical_batches(self, sheet_alias: str, source_sha256: str, date1904: bool):
        """Yield reconstructed CanonicalBatch chunks from staged Arrow IPC."""
        import json as _json
        import pyarrow as pa
        import pyarrow.ipc as pa_ipc
        from src.v2.ingest import CanonicalBatch

        self.close_canonical_writers()
        ipc_path = self.canonical_ipc_paths.get(sheet_alias)
        present_rows = self.canonical_present_rows.get(sheet_alias, ())
        p_idx = 0
        p_len = len(present_rows)
        if ipc_path is None or not ipc_path.is_file():
            if present_rows:
                empty_b = CanonicalBatch(source_sha256, sheet_alias, date1904, 0)
                empty_b.row_numbers = list(present_rows)
                empty_b.row_slices = [(0, 0)] * p_len
                yield empty_b
            return
        with pa.memory_map(str(ipc_path), "rb") as source:
            reader = pa_ipc.open_file(source)
            last_idx = 0
            for b_idx in range(reader.num_record_batches):
                last_idx = b_idx
                rb = reader.get_batch(b_idx)
                rows_col = rb.column("row").to_pylist()
                if not rows_col:
                    continue
                batch = CanonicalBatch(
                    source_sha256=source_sha256,
                    sheet_alias=sheet_alias,
                    date1904=date1904,
                    chunk_index=b_idx,
                    cols=rb.column("col").to_pylist(),
                    kinds=rb.column("kind").to_pylist(),
                    values=rb.column("value").to_pylist(),
                    raw_types=rb.column("raw_type").to_pylist(),
                    raw_values=rb.column("raw_value").to_pylist(),
                    styles=rb.column("style").to_pylist(),
                    format_ids=rb.column("fmt_id").to_pylist(),
                    format_codes=rb.column("fmt_code").to_pylist(),
                    formulas=rb.column("formula").to_pylist(),
                    formula_kinds=rb.column("formula_kind").to_pylist(),
                    shared_indices=rb.column("shared_index").to_pylist(),
                    formula_ranges=rb.column("formula_range").to_pylist(),
                    cached_flags=rb.column("cached").to_pylist(),
                    formula_options=[
                        tuple(tuple(pair) for pair in _json.loads(s)) if s else ()
                        for s in rb.column("formula_options").to_pylist()
                    ],
                    shared_string_indices=rb.column("sst_index").to_pylist(),
                )
                row_nums: list[int] = []
                row_slices: list[tuple[int, int]] = []
                cur_r = rows_col[0]
                start = 0
                for idx, rv in enumerate(rows_col):
                    if rv != cur_r:
                        while p_idx < p_len and present_rows[p_idx] < cur_r:
                            row_nums.append(present_rows[p_idx])
                            row_slices.append((start, start))
                            p_idx += 1
                        if p_idx < p_len and present_rows[p_idx] == cur_r:
                            p_idx += 1
                        row_nums.append(cur_r)
                        row_slices.append((start, idx))
                        cur_r = rv
                        start = idx
                while p_idx < p_len and present_rows[p_idx] < cur_r:
                    row_nums.append(present_rows[p_idx])
                    row_slices.append((start, start))
                    p_idx += 1
                if p_idx < p_len and present_rows[p_idx] == cur_r:
                    p_idx += 1
                row_nums.append(cur_r)
                row_slices.append((start, len(rows_col)))
                batch.row_numbers = row_nums
                batch.row_slices = row_slices
                yield batch
            if p_idx < p_len:
                empty_b = CanonicalBatch(source_sha256, sheet_alias, date1904, last_idx + 1)
                empty_b.row_numbers = list(present_rows[p_idx:])
                empty_b.row_slices = [(0, 0)] * len(empty_b.row_numbers)
                yield empty_b

