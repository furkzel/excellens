"""Intelligent 4-mode read-only export engine: Canonical, Analytical, Relational, and Insight."""
from __future__ import annotations

from collections.abc import Callable
import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any
import uuid

from src.security import AuditError, local_path
from src.storage import network_output

from .export import (
    ExtractionTarget,
    _STATE_LEGEND,
    _check_cancel,
    _escape_csv_cell,
    _physical_names,
    _publish,
    _write_values_xlsx,
    _paths_collide,
    _sanitize_name,
    _working_view_cell_text,
    duckdb_available,
    parquet_available,
    xlsx_available,
)
from .intelligence import check_source_unchanged
from .models import CellInfo, RegionInfo, SheetSummary, WorkbookIntelligence, WorkbookOverview
from .relational import RelationalDiscoveryReport
from .session import WorkbookSession, col_letter
from .statistics import RegionProfileReport
from .transforms import TransformExecutionResult, TransformPlan, execute_transform_plan


@dataclass(frozen=True, slots=True)
class ExportResult:
    """Verified outcome metadata for every intelligent export operation."""

    output_path: Path
    companion_paths: tuple[Path, ...]
    mode: str  # "canonical" | "analytical" | "relational" | "insight"
    format: str
    exported_rows: int
    exported_tables: int
    scope_truncated: bool
    coverage_status: str
    warnings: tuple[str, ...] = ()


def _validate_dest(source_path: Path | None, dest: Path, allow_overwrite: bool, *, is_dir: bool = False) -> None:
    local_path(dest)
    if source_path is not None and _paths_collide(source_path, dest):
        raise AuditError("output_collision", 2)
    if not is_dir and dest.exists() and not allow_overwrite:
        raise AuditError("output_collision", 2)


def _infer_col_dict_type(rows: tuple[tuple[CellInfo, ...], ...], col_idx: int) -> str:
    kinds: set[str] = set()
    for r in rows[:500]:
        c = r[col_idx]
        if c.value_state in ("empty", "empty_string", "placeholder_text", "missing_formula_cache"):
            continue
        kinds.add(c.kind)
    if not kinds:
        return "empty"
    if len(kinds) == 1:
        return next(iter(kinds))
    if kinds <= {"number", "percent", "currency"}:
        return "number"
    return "mixed"


@network_output(csv_folder=True)
def export_canonical(
    session: WorkbookSession,
    overview: WorkbookOverview,
    sheets: list[SheetSummary],
    fmt: str,
    destination: Path,
    *,
    row_budget: int | None = None,
    allow_overwrite: bool = False,
    escape_csv_formulas: bool = True,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> ExportResult:
    """Export authorized observed cell coordinates, raw values, types, value states, formulas, and styles."""
    acc_sheets = [s for s in sheets if s.accessible]
    if not acc_sheets:
        raise AuditError("sheet_metadata", 2)
    check_source_unchanged(overview.source_path, overview)
    fmt_norm = fmt.lower()
    if fmt_norm not in ("sqlite", "csv", "json"):
        raise ValueError(f"Unsupported canonical format: {fmt}")

    is_dir = fmt_norm == "csv"
    _validate_dest(overview.source_path, destination, allow_overwrite, is_dir=is_dir)
    ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if row_budget is not None and not 1 <= row_budget <= 1_048_576:
        raise ValueError("Choose an ending row between 1 and 1,048,576.")
    _check_cancel(cancel_event)
    # iter_observations reads the requested rows independently of discovery coverage.
    requested = {
        "sheets": [sh.name for sh in acc_sheets],
        "excluded_restricted_count": len(sheets) - len(acc_sheets),
        "rows": {"first": 1, "last_inclusive": row_budget},
        "policy": "Visible observations in the selected accessible sheets only",
        "workbook_sha": overview.sha256_prefix,
        "date_system": "1904" if overview.date1904 else "1900",
        "discovery_coverage": {sh.name: sh.coverage for sh in acc_sheets},
    }
    any_partial = len(acc_sheets) != len(sheets)

    if fmt_norm == "sqlite":
        destination.parent.mkdir(parents=True, exist_ok=True)
        stage = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.sqlite.tmp"
        conn: sqlite3.Connection | None = None
        total_cells = 0
        try:
            conn = sqlite3.connect(str(stage))
            conn.execute(
                "CREATE TABLE _excellens_provenance ("
                "mode TEXT, source_file TEXT, workbook_sha TEXT, coverage_status TEXT, "
                "disclaimer TEXT, exported_at_utc TEXT)"
            )
            conn.execute(
                "INSERT INTO _excellens_provenance VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "canonical",
                    overview.file_name,
                    overview.sha256_prefix,
                    "partial" if any_partial else "exact",
                    "Canonical observation export preserves authorized cell observations; it does not reconstruct OOXML binary formatting or restricted sheets.",
                    ts_utc,
                ),
            )
            conn.execute(
                "CREATE TABLE sheets (sheet_index INTEGER, sheet_alias TEXT, sheet_name TEXT, "
                "accessible INTEGER, coverage TEXT, observed_rows INTEGER, observed_cols INTEGER)"
            )
            for sh in overview.sheets:
                conn.execute(
                    "INSERT INTO sheets VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (sh.index, sh.alias, sh.name, int(sh.accessible), sh.coverage, sh.observed_rows, sh.observed_cols),
                )
            conn.execute(
                "CREATE TABLE regions (region_id TEXT, sheet_name TEXT, region_name TEXT, cell_range TEXT, "
                "region_kind TEXT, interpretation_status TEXT, row_count INTEGER, col_count INTEGER)"
            )
            for sh in acc_sheets:
                for rg in sh.regions:
                    conn.execute(
                        "INSERT INTO regions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (rg.region_id, sh.name, rg.name, rg.cell_range, rg.region_kind, rg.interpretation_status, rg.row_count, rg.col_count),
                    )
            conn.execute(
                "CREATE TABLE styles (style_id INTEGER PRIMARY KEY, num_fmt_id INTEGER, format_code TEXT, num_kind TEXT, signature TEXT)"
            )
            for sid, sd in session.style_map.items():
                conn.execute(
                    "INSERT INTO styles VALUES (?, ?, ?, ?, ?)",
                    (sid, sd.num_fmt_id, sd.format_code, sd.num_kind, sd.signature),
                )
            conn.execute(
                "CREATE TABLE canonical_cells ("
                "workbook_sha TEXT, sheet_alias TEXT, sheet_name TEXT, row INTEGER, col INTEGER, coord TEXT, "
                "raw_value TEXT, display_value TEXT, data_type TEXT, value_state TEXT, formula_text TEXT, "
                "cached_state TEXT, style_id INTEGER, number_format TEXT, region_ids TEXT, provenance TEXT, coverage_status TEXT)"
            )
            ins_sql = "INSERT INTO canonical_cells VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"

            for sh in acc_sheets:
                if progress_cb:
                    progress_cb(f"Canonical streaming: {sh.name}...")
                rows_rem = row_budget
                for batch in session.iter_observations(
                    sh.name,
                    row_end=rows_rem,
                    batch_size=1000,
                    cancel_event=cancel_event,
                ):
                    conn.executemany(
                        ins_sql,
                        [
                            (
                                ob.workbook_sha, ob.sheet_alias, ob.sheet_name, ob.row, ob.col, ob.coord,
                                ob.raw_value, ob.display_value, ob.data_type, ob.value_state, ob.formula_text,
                                ob.cached_state, ob.style_id, ob.number_format, ",".join(ob.region_ids),
                                ob.provenance, ob.coverage_status,
                            )
                            for ob in batch
                        ],
                    )
                    total_cells += len(batch)

            conn.execute("CREATE TABLE _excellens_scope (requested_json TEXT, exported_cells INTEGER)")
            conn.execute("INSERT INTO _excellens_scope VALUES (?, ?)", (json.dumps(requested), total_cells))
            conn.commit()
            conn.close()
            conn = None
            if cancel_event and cancel_event.is_set():
                raise AuditError("cancelled", 130)
            _publish(overview, cancel_event, [(stage, destination)], allow_overwrite, session)
            return ExportResult(
                output_path=destination,
                companion_paths=(),
                mode="canonical",
                format="sqlite",
                exported_rows=total_cells,
                exported_tables=4,
                scope_truncated=any_partial,
                coverage_status="partial" if any_partial else "exact",
            )
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if stage.exists():
                try:
                    stage.unlink()
                except OSError:
                    pass

    if fmt_norm == "csv":
        destination.mkdir(parents=True, exist_ok=True)
        final_csv = destination / f"{_sanitize_name(overview.file_name, 'workbook')}_canonical.csv"
        final_meta = destination / f"{_sanitize_name(overview.file_name, 'workbook')}_canonical.provenance.json"
        _validate_dest(overview.source_path, final_csv, allow_overwrite)
        _validate_dest(overview.source_path, final_meta, allow_overwrite)
        st_csv = destination / f".excellens_stage_{uuid.uuid4().hex[:10]}.csv.tmp"
        st_meta = destination / f".excellens_stage_{uuid.uuid4().hex[:10]}.json.tmp"
        total_cells = 0
        try:
            with st_csv.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow([
                    "sheet_name", "row", "col", "coord", "raw_value", "display_value",
                    "data_type", "value_state", "formula_text", "cached_state", "number_format", "region_ids", "coverage_status",
                ])
                for sh in acc_sheets:
                    if progress_cb:
                        progress_cb(f"Canonical CSV: {sh.name}...")
                    for batch in session.iter_observations(sh.name, row_end=row_budget, batch_size=1000, cancel_event=cancel_event):
                        for ob in batch:
                            w.writerow([
                                _escape_csv_cell(ob.sheet_name, escape_csv_formulas),
                                ob.row, ob.col, ob.coord,
                                _escape_csv_cell(ob.raw_value, escape_csv_formulas),
                                _escape_csv_cell(ob.display_value, escape_csv_formulas),
                                ob.data_type, ob.value_state,
                                _escape_csv_cell(ob.formula_text, escape_csv_formulas),
                                ob.cached_state,
                                _escape_csv_cell(ob.number_format, escape_csv_formulas),
                                ",".join(ob.region_ids),
                                ob.coverage_status,
                            ])
                            total_cells += 1
            st_meta.write_text(
                json.dumps({
                    "mode": "canonical",
                    "source_file": overview.file_name,
                    "exported_cells": total_cells,
                    "requested_scope": requested,
                    "coverage_status": "partial" if any_partial else "exact",
                    "exported_at_utc": ts_utc,
                }, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            _publish(overview, cancel_event, [(st_csv, final_csv), (st_meta, final_meta)], allow_overwrite, session)
            return ExportResult(
                output_path=final_csv,
                companion_paths=(final_meta,),
                mode="canonical",
                format="csv",
                exported_rows=total_cells,
                exported_tables=1,
                scope_truncated=any_partial,
                coverage_status="partial" if any_partial else "exact",
            )
        finally:
            for sp in (st_csv, st_meta):
                if sp.exists():
                    try:
                        sp.unlink()
                    except OSError:
                        pass

    # JSON canonical
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage_json = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.json.tmp"
    total_cells = 0
    status = "partial" if any_partial else "exact"
    try:
        with stage_json.open("w", encoding="utf-8") as stream:
            stream.write('{"observations":[')
            for sh in acc_sheets:
                if progress_cb:
                    progress_cb(f"Canonical JSON: {sh.name}...")
                for batch in session.iter_observations(
                    sh.name, row_end=row_budget, batch_size=1000, cancel_event=cancel_event,
                ):
                    _check_cancel(cancel_event)
                    for ob in batch:
                        if total_cells:
                            stream.write(",")
                        json.dump({
                            "sheet_name": ob.sheet_name, "row": ob.row, "col": ob.col,
                            "coord": ob.coord, "raw_value": ob.raw_value, "display_value": ob.display_value,
                            "data_type": ob.data_type, "value_state": ob.value_state,
                            "formula_text": ob.formula_text, "cached_state": ob.cached_state,
                            "number_format": ob.number_format, "style_id": ob.style_id,
                            "region_ids": list(ob.region_ids),
                        }, stream, ensure_ascii=False)
                        total_cells += 1
            metadata = {
                "mode": "canonical", "source_file": overview.file_name,
                "workbook_sha": overview.sha256_prefix, "requested_scope": requested,
                "coverage_status": status, "scope_truncated": any_partial,
                "exported_cells": total_cells, "exported_at_utc": ts_utc,
            }
            stream.write("]," + json.dumps(metadata, ensure_ascii=False)[1:])
        _publish(overview, cancel_event, [(stage_json, destination)], allow_overwrite, session)
        return ExportResult(destination, (), "canonical", "json", total_cells, 1, any_partial, status)
    finally:
        if stage_json.exists():
            try:
                stage_json.unlink()
            except OSError:
                pass


def _encode_param(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    return str(value)


@network_output()
def export_analytical(
    session: WorkbookSession,
    overview: WorkbookOverview,
    sheet: SheetSummary,
    plan: TransformPlan,
    fmt: str,
    destination: Path,
    *,
    full_scope: bool = True,
    accept_partial: bool = False,
    include_source_row: bool = True,
    allow_overwrite: bool = False,
    escape_csv_formulas: bool = True,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> ExportResult:
    """Export transformed or projected analytical dataset with data dictionary and provenance."""
    if not sheet.accessible:
        raise AuditError("sheet_metadata", 2)
    check_source_unchanged(overview.source_path, overview)
    fmt_norm = fmt.lower()
    if fmt_norm not in ("csv", "xlsx", "sqlite", "json", "duckdb", "parquet"):
        raise ValueError(f"Unsupported analytical format: {fmt}")
    if fmt_norm == "duckdb" and not duckdb_available():
        raise ImportError("duckdb is not installed")
    if fmt_norm == "xlsx" and not xlsx_available():
        raise ImportError("openpyxl is not installed")
    if fmt_norm == "parquet" and not parquet_available():
        raise ImportError("pyarrow or polars is not installed")

    _validate_dest(overview.source_path, destination, allow_overwrite)
    if progress_cb:
        progress_cb(f"Preparing analytical dataset for {sheet.name}...")

    _check_cancel(cancel_event)
    res: TransformExecutionResult = execute_transform_plan(
        session,
        sheet,
        plan,
        full_scope=full_scope,
        materialize_all=True,
        cancel_event=cancel_event,
    )
    if res.scope_truncated and not accept_partial:
        raise ValueError(
            f"Export scope is truncated ({res.result_row_count:,} rows). Explicit acceptance of partial results is required."
        )

    ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    has_src_rows = include_source_row and any(sr is not None for sr in res.source_row_numbers)
    names = _physical_names(res.headers, database=fmt_norm in ("sqlite", "duckdb"))
    out_headers = (["_source_row"] if has_src_rows else []) + names
    data_dict = [
        {
            "column_name": names[idx],
            "label": h,
            "column_id": res.column_ids[idx],
            "observed_type": _infer_col_dict_type(res.rows, idx),
            "source_sheet": sheet.name,
            "projection_mode": res.projection_mode,
        }
        for idx, h in enumerate(res.headers)
    ]
    provenance = {
        "mode": "analytical",
        "source_file": overview.file_name,
        "sheet_name": sheet.name,
        "region": res.region_name,
        "projection_mode": res.projection_mode,
        "workbook_sha": overview.sha256_prefix,
        "date_system": "1904" if overview.date1904 else "1900",
        "date_representation": "ISO 8601",
        "source_row_field": "_source_row" if has_src_rows else None,
        "value_states": _STATE_LEGEND,
        "requested_range": plan.region.cell_range if plan.region else "All visible sheet data",
        "declared_dimension": sheet.declared_dimension,
        "full_scope_requested": full_scope,
        "header_row": res.header_row,
        "use_original_view": plan.use_original_view,
        "plan": json.loads(json.dumps([asdict(step) for step in plan.steps], default=_encode_param)),
        "steps": list(res.step_summaries),
        "original_row_count": res.original_row_count,
        "exported_rows": res.result_row_count,
        "excluded_by_filters": res.excluded_by_filters,
        "duplicates_removed": res.duplicates_removed,
        "conversion_failures": res.conversion_failures,
        "scope_truncated": res.scope_truncated,
        "coverage_status": res.coverage_status,
        "exported_at_utc": ts_utc,
        "data_dictionary": data_dict,
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    warnings = (res.join_warning,) if res.join_warning else ()

    if fmt_norm == "csv":
        manifest_path = destination.with_suffix(".provenance.json")
        _validate_dest(overview.source_path, manifest_path, allow_overwrite)
        st_csv = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.csv.tmp"
        st_man = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.json.tmp"
        try:
            with st_csv.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow([_escape_csv_cell(h, escape_csv_formulas) for h in out_headers])
                for r_i, r_cells in enumerate(res.rows):
                    if cancel_event and cancel_event.is_set():
                        raise AuditError("cancelled", 130)
                    vals = [str(res.source_row_numbers[r_i] or "")] if has_src_rows else []
                    vals.extend(_escape_csv_cell(_working_view_cell_text(c), escape_csv_formulas) for c in r_cells)
                    w.writerow(vals)
            st_man.write_text(json.dumps(provenance, indent=2, ensure_ascii=False), encoding="utf-8")
            _publish(overview, cancel_event, [(st_csv, destination), (st_man, manifest_path)], allow_overwrite, session)
            return ExportResult(destination, (manifest_path,), "analytical", "csv", res.result_row_count, 1, res.scope_truncated, res.coverage_status, warnings)
        finally:
            for sp in (st_csv, st_man):
                if sp.exists():
                    try:
                        sp.unlink()
                    except OSError:
                        pass

    if fmt_norm == "json":
        st_json = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.json.tmp"
        try:
            with st_json.open("w", encoding="utf-8") as stream:
                stream.write('{"provenance":')
                json.dump(provenance, stream, ensure_ascii=False)
                stream.write(',"records":[')
                for index, cells in enumerate(res.rows):
                    _check_cancel(cancel_event)
                    if index:
                        stream.write(",")
                    values = [res.source_row_numbers[index]] if has_src_rows else []
                    values.extend(_working_view_cell_text(c) for c in cells)
                    json.dump(dict(zip(out_headers, values, strict=True)), stream, ensure_ascii=False)
                stream.write("]}")
            _publish(overview, cancel_event, [(st_json, destination)], allow_overwrite, session)
            return ExportResult(destination, (), "analytical", "json", res.result_row_count, 1, res.scope_truncated, res.coverage_status, warnings)
        finally:
            if st_json.exists():
                try:
                    st_json.unlink()
                except OSError:
                    pass

    if fmt_norm == "xlsx":
        st_xlsx = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.xlsx.tmp"
        try:
            pairs = (([sr] if has_src_rows else [], row) for sr, row in zip(res.source_row_numbers, res.rows, strict=True))
            _write_values_xlsx(st_xlsx, sheet.name, out_headers, pairs, provenance, cancel_event, data_dict)
            _publish(overview, cancel_event, [(st_xlsx, destination)], allow_overwrite, session)
            return ExportResult(destination, (), "analytical", "xlsx", res.result_row_count, 1, res.scope_truncated, res.coverage_status, warnings)
        finally:
            st_xlsx.unlink(missing_ok=True)

    if fmt_norm == "parquet":
        import pyarrow as pa
        import pyarrow.parquet as pq

        st_pq = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.parquet.tmp"
        manifest_path = destination.with_suffix(".provenance.json")
        _validate_dest(overview.source_path, manifest_path, allow_overwrite)
        st_man = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.json.tmp"
        try:
            cols_data: dict[str, list[str | None]] = {h: [] for h in out_headers}
            for r_i, r_cells in enumerate(res.rows):
                if has_src_rows:
                    sr = res.source_row_numbers[r_i]
                    cols_data["_source_row"].append(str(sr) if sr is not None else None)
                _check_cancel(cancel_event)
                for c_i, h in enumerate(names):
                    cols_data[h].append(_working_view_cell_text(r_cells[c_i]))
            table = pa.table({k: pa.array(v, type=pa.string()) for k, v in cols_data.items()})
            pq.write_table(table, str(st_pq))
            st_man.write_text(json.dumps(provenance, indent=2, ensure_ascii=False), encoding="utf-8")
            _publish(overview, cancel_event, [(st_pq, destination), (st_man, manifest_path)], allow_overwrite, session)
            return ExportResult(destination, (manifest_path,), "analytical", "parquet", res.result_row_count, 1, res.scope_truncated, res.coverage_status, warnings)
        finally:
            for sp in (st_pq, st_man):
                if sp.exists():
                    try:
                        sp.unlink()
                    except OSError:
                        pass

    # SQLite or DuckDB analytical DB
    st_db = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.{fmt_norm}.tmp"
    conn = None
    try:
        if fmt_norm == "sqlite":
            conn = sqlite3.connect(str(st_db))
            col_t = "TEXT"
        else:
            import duckdb

            conn = duckdb.connect(str(st_db))
            col_t = "VARCHAR"

        tbl = _sanitize_name(f"{sheet.name}_{res.region_name}", "analytical_data")
        if tbl.lower().startswith("_excellens"):
            tbl = "analytical_data"
        col_defs = [f'"{name}" {col_t}' for name in out_headers]
        conn.execute(f'CREATE TABLE "{tbl}" ({", ".join(col_defs)})')
        ph = ", ".join(["?"] * len(col_defs))
        ins = f'INSERT INTO "{tbl}" VALUES ({ph})'
        batch: list[list[str | None]] = []
        for r_i, r_cells in enumerate(res.rows):
            _check_cancel(cancel_event)
            vals = [str(res.source_row_numbers[r_i]) if res.source_row_numbers[r_i] is not None else None] if has_src_rows else []
            vals.extend(_working_view_cell_text(c) for c in r_cells)
            batch.append(vals)
            if len(batch) >= 2000:
                conn.executemany(ins, batch)
                batch.clear()
        if batch:
            conn.executemany(ins, batch)

        conn.execute(f"CREATE TABLE _excellens_data_dictionary (column_name {col_t}, observed_type {col_t}, source_sheet {col_t}, projection_mode {col_t})")
        for dd in data_dict:
            conn.execute("INSERT INTO _excellens_data_dictionary VALUES (?, ?, ?, ?)", (dd["column_name"], dd["observed_type"], dd["source_sheet"], dd["projection_mode"]))
        conn.execute(f"CREATE TABLE _excellens_provenance (mode {col_t}, table_name {col_t}, metadata_json {col_t}, exported_at_utc {col_t})")
        conn.execute("INSERT INTO _excellens_provenance VALUES (?, ?, ?, ?)", ("analytical", tbl, json.dumps(provenance, ensure_ascii=False), ts_utc))
        if hasattr(conn, "commit"):
            conn.commit()
        conn.close()
        conn = None
        _publish(overview, cancel_event, [(st_db, destination)], allow_overwrite, session)
        return ExportResult(destination, (), "analytical", fmt_norm, res.result_row_count, 1, res.scope_truncated, res.coverage_status, warnings)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if st_db.exists():
            try:
                st_db.unlink()
            except OSError:
                pass


@network_output()
def export_relational(
    session: WorkbookSession,
    overview: WorkbookOverview,
    targets: list[ExtractionTarget],
    relational_report: RelationalDiscoveryReport | None,
    fmt: str,
    destination: Path,
    *,
    full_scope: bool = True,
    accept_partial: bool = False,
    allow_overwrite: bool = False,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> ExportResult:
    """Export multi-table analytical database with schema DDL docs, key metadata, and relationship warnings."""
    if not targets:
        raise ValueError("No tables/regions selected for relational export.")
    for t in targets:
        if not t.sheet.accessible:
            raise AuditError("sheet_metadata", 2)
    check_source_unchanged(overview.source_path, overview)
    fmt_norm = fmt.lower()
    if fmt_norm not in ("sqlite", "duckdb"):
        raise ValueError(f"Unsupported relational database format: {fmt}")
    if fmt_norm == "duckdb" and not duckdb_available():
        raise ImportError("duckdb is not installed")

    _validate_dest(overview.source_path, destination, allow_overwrite)
    schema_doc_path = destination.with_suffix(".schema.sql")
    _validate_dest(overview.source_path, schema_doc_path, allow_overwrite)
    destination.parent.mkdir(parents=True, exist_ok=True)

    st_db = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.{fmt_norm}.tmp"
    st_sql = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.sql.tmp"
    ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = None
    total_rows = 0
    any_truncated = False
    warnings: list[str] = []
    ddl_lines: list[str] = [
        f"-- ExcelLens Relational Export Schema ({overview.file_name})",
        f"-- Generated UTC: {ts_utc}",
        "-- NOTE: Primary/Foreign keys are documented as advisory metadata only unless fully verified; no enforced constraints are fabricated from partial observations.",
        "",
    ]

    try:
        if fmt_norm == "sqlite":
            conn = sqlite3.connect(str(st_db))
            col_t = "TEXT"
            int_t = "INTEGER"
        else:
            import duckdb

            conn = duckdb.connect(str(st_db))
            col_t = "VARCHAR"
            int_t = "BIGINT"

        conn.execute(f"CREATE TABLE _excellens_provenance (table_name {col_t}, source_sheet {col_t}, cell_range {col_t}, exported_rows {int_t}, coverage_status {col_t}, exported_at_utc {col_t}, metadata_json {col_t})")
        conn.execute(f"CREATE TABLE _excellens_data_dictionary (table_name {col_t}, column_name {col_t}, observed_type {col_t}, column_id {col_t}, label {col_t})")
        conn.execute(f"CREATE TABLE _excellens_keys (table_id {col_t}, columns_json {col_t}, uniqueness_ratio REAL, null_conflicts {int_t}, verification_status {col_t})")
        conn.execute(f"CREATE TABLE _excellens_relationships (rel_id {col_t}, left_table {col_t}, left_col {col_t}, right_table {col_t}, right_col {col_t}, cardinality {col_t}, inclusion_ratio REAL, unmatched_rows {int_t}, confirmation_status {col_t}, evidence {col_t})")

        used_tables: set[str] = {"_excellens_provenance", "_excellens_data_dictionary", "_excellens_keys", "_excellens_relationships"}
        for idx, tgt in enumerate(targets, start=1):
            if cancel_event and cancel_event.is_set():
                raise AuditError("cancelled", 130)
            if progress_cb:
                progress_cb(f"Relational table {idx}/{len(targets)}: {tgt.label}...")
            plan = TransformPlan(sheet_name=tgt.sheet.name, region=tgt.region, projection_mode="typed_table")
            res = execute_transform_plan(session, tgt.sheet, plan, full_scope=full_scope, materialize_all=True, cancel_event=cancel_event)
            if res.scope_truncated:
                any_truncated = True
                if not accept_partial:
                    raise ValueError(f"Relational export truncated on {tgt.label}; explicit partial acceptance required.")

            tbl = _sanitize_name(tgt.label, f"table_{idx}")
            while tbl.lower() in used_tables:
                tbl = f"{tbl}_{idx}"
            used_tables.add(tbl.lower())

            names = _physical_names(res.headers, database=True)
            col_defs = ['"_source_row" ' + int_t] + [f'"{name}" {col_t}' for name in names]
            for c_i, name in enumerate(names):
                conn.execute("INSERT INTO _excellens_data_dictionary VALUES (?, ?, ?, ?, ?)", (
                    tbl, name, _infer_col_dict_type(res.rows, c_i), res.column_ids[c_i], res.headers[c_i],
                ))

            ddl = f'CREATE TABLE "{tbl}" (\n  ' + ",\n  ".join(col_defs) + "\n);"
            ddl_lines.append(ddl)
            ddl_lines.append("")
            conn.execute(ddl)

            ph = ", ".join(["?"] * len(col_defs))
            ins = f'INSERT INTO "{tbl}" VALUES ({ph})'
            batch: list[list[str | None]] = []
            for sr, r_cells in zip(res.source_row_numbers, res.rows, strict=True):
                _check_cancel(cancel_event)
                batch.append([sr] + [_working_view_cell_text(c) for c in r_cells])
                if len(batch) >= 2000:
                    conn.executemany(ins, batch)
                    batch.clear()
            if batch:
                conn.executemany(ins, batch)
            total_rows += res.result_row_count
            rng = tgt.region.cell_range if tgt.region else (tgt.sheet.declared_dimension or "Full sheet")
            metadata = {
                "workbook_sha": overview.sha256_prefix,
                "source_file": overview.file_name,
                "source_row_field": "_source_row",
                "value_states": _STATE_LEGEND,
                "date_system": "1904" if overview.date1904 else "1900",
                "date_representation": "ISO 8601",
                "full_scope_requested": full_scope,
                "original_row_count": res.original_row_count,
                "header_row": res.header_row,
                "target_count": len(targets),
            }
            conn.execute("INSERT INTO _excellens_provenance VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (tbl, tgt.sheet.name, rng, res.result_row_count, res.coverage_status, ts_utc, json.dumps(metadata)))

        if relational_report is not None:
            for k in relational_report.keys:
                conn.execute("INSERT INTO _excellens_keys VALUES (?, ?, ?, ?, ?)", (k.table_id, json.dumps(list(k.columns)), k.uniqueness_ratio, k.null_conflicts, k.verification_status))
            unverified_cnt = 0
            for rel in relational_report.inclusions:
                if rel.confirmation_status == "dismissed":
                    continue
                if rel.confirmation_status != "confirmed":
                    unverified_cnt += 1
                conn.execute(
                    "INSERT INTO _excellens_relationships VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rel.rel_id, rel.left_table, rel.left_col, rel.right_table, rel.right_col, rel.cardinality, rel.inclusion_ratio, rel.unmatched_rows, rel.confirmation_status, rel.evidence),
                )
            if unverified_cnt:
                warnings.append(f"{unverified_cnt} unverified inclusion relationship(s) exported as advisory metadata (not enforced FKs).")

        if hasattr(conn, "commit"):
            conn.commit()
        conn.close()
        conn = None
        st_sql.write_text("\n".join(ddl_lines), encoding="utf-8")
        _publish(overview, cancel_event, [(st_db, destination), (st_sql, schema_doc_path)], allow_overwrite, session)
        return ExportResult(
            output_path=destination,
            companion_paths=(schema_doc_path,),
            mode="relational",
            format=fmt_norm,
            exported_rows=total_rows,
            exported_tables=len(targets),
            scope_truncated=any_truncated,
            coverage_status="partial" if any_truncated else "exact",
            warnings=tuple(warnings),
        )
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        for sp in (st_db, st_sql):
            if sp.exists():
                try:
                    sp.unlink()
                except OSError:
                    pass


@network_output(csv_folder=True)
def export_insights(
    overview: WorkbookOverview,
    intelligence: WorkbookIntelligence | None,
    profile_report: RegionProfileReport | None,
    relational_report: RelationalDiscoveryReport | None,
    fmt: str,
    destination: Path,
    *,
    allow_overwrite: bool = False,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> ExportResult:
    """Export concise structural, statistical, relational, health, and formula insight summaries (JSON or CSV dir)."""
    fmt_norm = fmt.lower()
    if fmt_norm not in ("json", "csv"):
        raise ValueError(f"Unsupported insight format: {fmt}")
    _validate_dest(overview.source_path, destination, allow_overwrite, is_dir=(fmt_norm == "csv"))
    ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    summary_payload: dict[str, Any] = {
        "mode": "insight",
        "exported_at_utc": ts_utc,
        "workbook": {
            "file_name": overview.file_name,
            "file_size_bytes": overview.file_size_bytes,
            "visible_sheets": overview.visible_sheets,
            "restricted_sheets": overview.restricted_sheets,
            "stage": overview.stage,
        },
        "sheets": [
            {
                "name": s.name,
                "accessible": s.accessible,
                "role": s.role,
                "coverage": s.coverage,
                "observed_rows": s.observed_rows,
                "observed_cols": s.observed_cols,
                "populated_cells": s.populated_cells,
                "formula_cells": s.formula_cells,
                "error_cells": s.error_cells,
                "missing_cache_cells": s.missing_cache_cells,
            }
            for s in overview.sheets
        ],
        "health_score": (
            {
                "methodology_version": intelligence.health_score.methodology_version,
                "overall_score": intelligence.health_score.overall_score,
                "status": intelligence.health_score.status,
                "status_note": intelligence.health_score.status_note,
                "dimensions": [
                    {
                        "id": d.dimension_id,
                        "score": d.score,
                        "weight": d.effective_weight,
                        "basis": d.coverage_note,
                        "status": d.status,
                    }
                    for d in intelligence.health_score.dimensions
                ],
                "recommendations": [
                    {"issue": r.issue, "sheet": r.sheet_name, "location": r.location, "suggestion": r.suggestion}
                    for r in intelligence.health_score.recommendations
                ],
            }
            if intelligence and intelligence.health_score
            else None
        ),
        "formula_summary": (
            {
                "total_formulas": intelligence.formula_analytics.total_formulas,
                "distinct_patterns": intelligence.formula_analytics.distinct_patterns,
                "top_functions": list(intelligence.formula_analytics.top_functions),
                "missing_cache_count": intelligence.formula_analytics.missing_cache_count,
                "coverage": intelligence.formula_analytics.coverage,
            }
            if intelligence and intelligence.formula_analytics
            else None
        ),
        "profile_summary": (
            {
                "sheet": profile_report.sheet_name,
                "region": profile_report.region_name,
                "projection_mode": profile_report.projection_mode,
                "coverage": profile_report.coverage_status,
                "columns": [
                    {
                        "header": c.header,
                        "dominant_type": c.dominant_type,
                        "type_counts": dict(c.type_distribution),
                        "numeric_count": c.numeric.n if c.numeric else None,
                        "semantic_role": c.semantic_role,
                        "valid_count": c.valid_count,
                        "missing_count": c.missing_count,
                        "distinct_count": c.distinct_count,
                        "min": c.min_display,
                        "max": c.max_display,
                        "mean": c.numeric.mean if c.numeric else None,
                        "median": c.numeric.median if c.numeric else None,
                        "sample_std": c.numeric.sample_std if c.numeric else None,
                    }
                    for c in profile_report.columns
                ],
            }
            if profile_report
            else None
        ),
        "relational_summary": (
            {
                "coverage_note": relational_report.coverage_note,
                "keys": [
                    {"table": k.table_id, "columns": list(k.columns), "uniqueness_ratio": k.uniqueness_ratio, "status": k.verification_status}
                    for k in relational_report.keys
                ],
                "relationships": [
                    {
                        "id": r.rel_id,
                        "left": f"{r.left_table}.{r.left_col}",
                        "right": f"{r.right_table}.{r.right_col}",
                        "cardinality": r.cardinality,
                        "inclusion_ratio": r.inclusion_ratio,
                        "unmatched_rows_left": r.unmatched_rows,
                        "unmatched_rows_right": r.right_unmatched_rows,
                        "unmatched_keys_left": r.unmatched_distinct,
                        "unmatched_keys_right": r.right_unmatched_distinct,
                        "status": r.confirmation_status,
                    }
                    for r in relational_report.inclusions
                ],
            }
            if relational_report
            else None
        ),
    }

    if fmt_norm == "json":
        destination.parent.mkdir(parents=True, exist_ok=True)
        st = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.json.tmp"
        try:
            st.write_text(json.dumps(summary_payload, indent=2, ensure_ascii=False), encoding="utf-8")
            _publish(overview, cancel_event, [(st, destination)], allow_overwrite)
            return ExportResult(destination, (), "insight", "json", len(overview.sheets), 1, False, "exact")
        finally:
            if st.exists():
                try:
                    st.unlink()
                except OSError:
                    pass

    # CSV bundle directory
    destination.mkdir(parents=True, exist_ok=True)
    files_to_write: dict[str, tuple[list[str], list[list[Any]]]] = {
        "sheets_summary.csv": (
            ["sheet_name", "accessible", "role", "coverage", "observed_rows", "observed_cols", "populated_cells", "formula_cells", "error_cells"],
            [[s["name"], s["accessible"], s["role"], s["coverage"], s["observed_rows"], s["observed_cols"], s["populated_cells"], s["formula_cells"], s["error_cells"]] for s in summary_payload["sheets"]],
        )
    }
    if summary_payload["profile_summary"]:
        cols = summary_payload["profile_summary"]["columns"]
        files_to_write["statistical_profile.csv"] = (
            ["header", "dominant_type", "semantic_role", "valid_count", "missing_count", "distinct_count", "min", "max", "mean", "median", "sample_std"],
            [[c["header"], c["dominant_type"], c["semantic_role"], c["valid_count"], c["missing_count"], c["distinct_count"], c["min"], c["max"], c["mean"], c["median"], c["sample_std"]] for c in cols],
        )
    if summary_payload["relational_summary"]:
        rels = summary_payload["relational_summary"]["relationships"]
        files_to_write["relationships.csv"] = (
            ["id", "left", "right", "cardinality", "inclusion_ratio", "status"],
            [[r["id"], r["left"], r["right"], r["cardinality"], r["inclusion_ratio"], r["status"]] for r in rels],
        )
    if summary_payload["health_score"]:
        dims = summary_payload["health_score"]["dimensions"]
        files_to_write["health_score.csv"] = (
            ["dimension", "score", "effective_weight", "status"],
            [[d["id"], d["score"], d["effective_weight"], d["status"]] for d in dims],
        )

    staged: list[tuple[Path, Path]] = []
    try:
        for fname, (hdrs, rows_d) in files_to_write.items():
            final_f = destination / fname
            _validate_dest(overview.source_path, final_f, allow_overwrite)
            st_f = destination / f".excellens_stage_{uuid.uuid4().hex[:10]}.csv.tmp"
            staged.append((st_f, final_f))
            with st_f.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(hdrs)
                for row_d in rows_d:
                    w.writerow([_escape_csv_cell("" if v is None else str(v), True) for v in row_d])
        _publish(overview, cancel_event, staged, allow_overwrite)
        written = tuple(f for _, f in staged)
        return ExportResult(written[0], written[1:], "insight", "csv", len(overview.sheets), len(written), False, "exact")
    finally:
        for st_f, _ in staged:
            if st_f.exists():
                try:
                    st_f.unlink()
                except OSError:
                    pass
