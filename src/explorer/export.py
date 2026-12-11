"""Contextual, read-only data extraction to CSV, SQLite, and optional DuckDB."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import uuid

from src.extractor import MAX_COL, MAX_ROW, WorkbookReader, coord, hidden, integer, q
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, Package, local_path

from .intelligence import check_source_unchanged
from .models import CellInfo, RegionInfo, SheetSummary, WorkbookOverview
from .reader import col_letter, format_cell_display
from .working_view import WORKING_VIEW_ROW_BUDGET, WorkingViewState, collect_working_view_rows

_SAFE_IDENT = re.compile(r"[^A-Za-z0-9_]+")
_SIGNED_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_BATCH_SIZE = 2_000


@dataclass(frozen=True, slots=True)
class ExtractionTarget:
    """Single selected worksheet or region authorized for extraction."""

    sheet: SheetSummary
    region: RegionInfo | None = None

    @property
    def label(self) -> str:
        if self.region:
            return f"{self.sheet.name}__{self.region.name}"
        return self.sheet.name


def duckdb_available() -> bool:
    return importlib.util.find_spec("duckdb") is not None


def xlsx_available() -> bool:
    return importlib.util.find_spec("openpyxl") is not None


def parquet_available() -> bool:
    return (
        importlib.util.find_spec("pyarrow") is not None
        or importlib.util.find_spec("polars") is not None
    )


def _sanitize_name(raw: str, fallback: str) -> str:
    cleaned = _SAFE_IDENT.sub("_", raw).strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned[:64]


def _paths_collide(a: Path, b: Path) -> bool:
    """Check whether two local paths refer to the same file or alias."""
    try:
        if a.resolve(strict=False) == b.resolve(strict=False):
            return True
    except OSError:
        pass
    try:
        if a.exists() and b.exists() and os.path.samefile(a, b):
            return True
    except OSError:
        pass
    return False


def _escape_csv_cell(val: str | None, escape_formulas: bool) -> str:
    if val is None:
        return ""
    if not escape_formulas or not val:
        return val
    first = val[0]
    if first in ("=", "@", "\t", "\r"):
        return "'" + val
    if first in ("+", "-") and not _SIGNED_NUM_RE.fullmatch(val):
        return "'" + val
    return val


def _extract_cell_text(c_obj: object) -> str | None:
    """Preserve raw text, leading zeros, exact numeric text, and formula vs cached distinction."""
    kind = getattr(c_obj, "kind", "blank")
    formula = getattr(c_obj, "formula", None)
    if kind == "blank" and formula is None:
        return None
    value = getattr(c_obj, "value", None)
    raw_numeric = getattr(c_obj, "raw_numeric", None)
    cached = getattr(c_obj, "cached", False)

    if kind == "text":
        return str(value or "")
    if raw_numeric is not None:
        return raw_numeric
    if value is not None and (formula is None or cached):
        return format_cell_display(kind, value, raw_numeric)
    if formula is not None:
        f_str = str(formula)
        return f"={f_str}" if not f_str.startswith("=") else f_str
    return None


def _probe_target_schema(
    reader: WorkbookReader,
    target: ExtractionTarget,
    cancel_event: threading.Event | None,
) -> tuple[list[str], int, int, int | None]:
    """Scan only header/width bounds so rows can subsequently stream in bounded batches."""
    sh_obj = reader.sheets[target.sheet.index]
    if not reader.accessible(sh_obj) or not sh_obj.part:
        raise AuditError("sheet_metadata", 2)

    hidden_cols = {c for lo, hi in sh_obj.hidden_columns for c in range(lo, hi + 1)}
    min_row = target.region.first_row if target.region else 1
    max_row = target.region.last_row if target.region else MAX_ROW
    min_col = target.region.first_col if target.region else 1
    max_col = target.region.last_col if target.region else MAX_COL

    observed_max_col = min_col
    first_pop_row_num: int | None = None
    first_row_map: dict[int, str] = {}
    pop_row_count = 0
    last_row = 0
    tags_by_ns: dict[str, tuple[str, str, str, str]] = {}

    for path_nodes, elem in reader.spreadsheet(
        sh_obj.part,
        "worksheet",
        retain=("sheetData/row",),
        conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
    ):
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row + 1
        if row_num is None or not last_row < row_num <= MAX_ROW:
            raise AuditError("row_order", 2)
        last_row = row_num
        if row_num < min_row:
            continue
        if row_num > max_row:
            break
        if hidden(elem.attrib):
            continue

        ns = path_nodes[-1][1:].split("}", 1)[0]
        tags = tags_by_ns.get(ns)
        if tags is None:
            tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
            tags_by_ns[ns] = tags
        c_tag, f_tag, v_tag, is_tag = tags

        row_has_data = False
        prev_col = 0
        for child in elem:
            if child.tag != c_tag:
                continue
            loc = coord(child.get("r")) if "r" in child.attrib else (row_num, prev_col + 1)
            if not loc or loc[0] != row_num or not prev_col < loc[1] <= MAX_COL:
                raise AuditError("cell_order", 2)
            prev_col = loc[1]
            if prev_col in hidden_cols or prev_col < min_col or prev_col > max_col:
                continue

            if first_pop_row_num is None or row_num == first_pop_row_num:
                c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
                txt = _extract_cell_text(c_obj)
                if txt is None:
                    continue
                row_has_data = True
                first_row_map[prev_col] = txt
            else:
                # Only need populated column span after first row
                row_has_data = True
            if prev_col > observed_max_col:
                observed_max_col = prev_col

        if row_has_data:
            pop_row_count += 1
            if first_pop_row_num is None:
                first_pop_row_num = row_num

    width = max(1, observed_max_col - min_col + 1)
    headers = [f"col_{col_letter(min_col + idx)}" for idx in range(width)]
    skip_row_num: int | None = None

    if first_pop_row_num is not None:
        use_first_as_header = (
            (target.region is not None and target.region.header_row == first_pop_row_num)
            or (target.region is None and pop_row_count > 1)
        )
        if use_first_as_header:
            used_names: dict[str, int] = {}
            new_headers: list[str] = []
            for idx in range(width):
                raw_h = first_row_map.get(min_col + idx, "").strip()
                base = raw_h or col_letter(min_col + idx)
                cnt = used_names.get(base, 0) + 1
                used_names[base] = cnt
                new_headers.append(base if cnt == 1 else f"{base}_{cnt}")
            headers = new_headers
            skip_row_num = first_pop_row_num

    return headers, min_col, width, skip_row_num


def _iter_target_batches(
    reader: WorkbookReader,
    target: ExtractionTarget,
    min_col: int,
    width: int,
    skip_row_num: int | None,
    cancel_event: threading.Event | None,
    batch_size: int = _BATCH_SIZE,
) -> Iterator[list[list[str | None]]]:
    """Stream visible, authorized rows in bounded batches without buffering entire tables."""
    sh_obj = reader.sheets[target.sheet.index]
    hidden_cols = {c for lo, hi in sh_obj.hidden_columns for c in range(lo, hi + 1)}
    min_row = target.region.first_row if target.region else 1
    max_row = target.region.last_row if target.region else MAX_ROW
    max_col = min_col + width - 1

    last_row = 0
    tags_by_ns: dict[str, tuple[str, str, str, str]] = {}
    batch: list[list[str | None]] = []

    for path_nodes, elem in reader.spreadsheet(
        sh_obj.part,
        "worksheet",
        retain=("sheetData/row",),
        conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
    ):
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row + 1
        if row_num is None or not last_row < row_num <= MAX_ROW:
            raise AuditError("row_order", 2)
        last_row = row_num
        if row_num < min_row or row_num == skip_row_num:
            continue
        if row_num > max_row:
            break
        if hidden(elem.attrib):
            continue

        ns = path_nodes[-1][1:].split("}", 1)[0]
        tags = tags_by_ns.get(ns)
        if tags is None:
            tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
            tags_by_ns[ns] = tags
        c_tag, f_tag, v_tag, is_tag = tags

        row_map: dict[int, str] = {}
        prev_col = 0
        for child in elem:
            if child.tag != c_tag:
                continue
            loc = coord(child.get("r")) if "r" in child.attrib else (row_num, prev_col + 1)
            if not loc or loc[0] != row_num or not prev_col < loc[1] <= MAX_COL:
                raise AuditError("cell_order", 2)
            prev_col = loc[1]
            if prev_col in hidden_cols or prev_col < min_col or prev_col > max_col:
                continue

            c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
            txt = _extract_cell_text(c_obj)
            if txt is not None:
                row_map[prev_col] = txt

        if row_map:
            batch.append([row_map.get(min_col + idx) for idx in range(width)])
            if len(batch) >= batch_size:
                yield batch
                batch = []

    if batch:
        yield batch


def export_selected_data(
    source_path: Path,
    overview: WorkbookOverview,
    targets: list[ExtractionTarget],
    fmt: str,
    destination: Path,
    *,
    allow_overwrite: bool = False,
    escape_csv_formulas: bool = True,
    limits: Limits | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Safely stream authorized worksheets or regions to CSV, SQLite, or optional DuckDB."""
    if not targets:
        raise ValueError("No extraction targets selected")
    for tgt in targets:
        if not tgt.sheet.accessible:
            raise AuditError("sheet_metadata", 2)

    check_source_unchanged(source_path, overview)
    local_path(destination)
    if _paths_collide(source_path, destination):
        raise AuditError("output_collision", 2)

    eff_limits = limits or Limits.for_profile("standard")
    fmt_norm = fmt.lower()
    if fmt_norm not in ("csv", "sqlite", "duckdb"):
        raise ValueError(f"Unsupported export format: {fmt}")
    if fmt_norm == "duckdb" and not duckdb_available():
        raise ImportError("duckdb is not installed")

    if fmt_norm in ("sqlite", "duckdb") and destination.exists() and not allow_overwrite:
        raise AuditError("output_collision", 2)

    ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with source_path.open("rb") as stream:
        with Package(stream, eff_limits) as package, ExitStack() as stack:
            policy = Policy(
                mode="profile",
                report_policy="internal",
                allow_visible_shared_strings=True,
            )
            result = AnalysisResult(mode="profile", limits=eff_limits, report_policy="internal")
            reader = WorkbookReader(package, policy, result, stack)
            reader.load()

            if fmt_norm == "csv":
                destination.mkdir(parents=True, exist_ok=True)
                used_files: set[str] = set()
                staged_pairs: list[tuple[Path, Path]] = []
                try:
                    for idx, tgt in enumerate(targets, start=1):
                        base = _sanitize_name(tgt.label, f"sheet_{idx}")
                        fname = f"{base}.csv"
                        while fname.lower() in used_files:
                            fname = f"{base}_{idx}.csv"
                        used_files.add(fname.lower())
                        final_file = destination / fname
                        if _paths_collide(source_path, final_file):
                            raise AuditError("output_collision", 2)
                        if final_file.exists() and not allow_overwrite:
                            raise AuditError("output_collision", 2)

                        stage_file = destination / f".excellens_stage_{uuid.uuid4().hex[:10]}.csv.tmp"
                        staged_pairs.append((stage_file, final_file))
                        if progress_cb:
                            progress_cb(f"Streaming {fname} ({idx}/{len(targets)})...")

                        headers, min_col, width, skip_row = _probe_target_schema(reader, tgt, cancel_event)
                        with stage_file.open("w", encoding="utf-8-sig", newline="") as fh:
                            writer = csv.writer(fh)
                            writer.writerow([_escape_csv_cell(h, escape_csv_formulas) for h in headers])
                            for batch in _iter_target_batches(
                                reader, tgt, min_col, width, skip_row, cancel_event
                            ):
                                for row_vals in batch:
                                    writer.writerow([
                                        _escape_csv_cell(v, escape_csv_formulas) for v in row_vals
                                    ])

                    if cancel_event and cancel_event.is_set():
                        raise AuditError("cancelled", 130)
                    for stage_file, final_file in staged_pairs:
                        os.replace(stage_file, final_file)
                finally:
                    for stage_file, _ in staged_pairs:
                        if stage_file.exists():
                            try:
                                stage_file.unlink()
                            except OSError:
                                pass
                return destination

            # SQLite & DuckDB: atomic staged file publication
            destination.parent.mkdir(parents=True, exist_ok=True)
            stage_db = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.{fmt_norm}.tmp"
            conn = None
            try:
                if fmt_norm == "sqlite":
                    conn = sqlite3.connect(str(stage_db))
                    col_type = "TEXT"
                    count_type = "INTEGER"
                else:
                    import duckdb

                    conn = duckdb.connect(str(stage_db))
                    col_type = "VARCHAR"
                    count_type = "BIGINT"

                conn.execute(
                    f"CREATE TABLE _excellens_provenance ("
                    f"table_name {col_type}, source_file {col_type}, sheet_name {col_type}, "
                    f"cell_range {col_type}, extracted_rows {count_type}, "
                    f"schema_note {col_type}, extracted_at_utc {col_type})"
                )
                used_tables: set[str] = {"_excellens_provenance"}
                schema_note = (
                    f"Text-based ({col_type}) columns preserve identifiers, leading zeros, and exact numeric precision."
                )

                for idx, tgt in enumerate(targets, start=1):
                    tbl = _sanitize_name(tgt.label, f"sheet_{idx}")
                    while tbl.lower() in used_tables:
                        tbl = f"{tbl}_{idx}"
                    used_tables.add(tbl.lower())
                    if progress_cb:
                        progress_cb(f"Streaming table {tbl} ({idx}/{len(targets)})...")

                    headers, min_col, width, skip_row = _probe_target_schema(reader, tgt, cancel_event)
                    col_defs: list[str] = []
                    used_cols: set[str] = set()
                    for c_idx, h in enumerate(headers, start=1):
                        c_name = _sanitize_name(h, f"col_{c_idx}")
                        while c_name.lower() in used_cols:
                            c_name = f"{c_name}_{c_idx}"
                        used_cols.add(c_name.lower())
                        col_defs.append(f'"{c_name}" {col_type}')
                    conn.execute(f'CREATE TABLE "{tbl}" ({", ".join(col_defs)})')

                    placeholders = ", ".join(["?"] * len(col_defs))
                    insert_sql = f'INSERT INTO "{tbl}" VALUES ({placeholders})'
                    row_count = 0
                    for batch in _iter_target_batches(
                        reader, tgt, min_col, width, skip_row, cancel_event
                    ):
                        conn.executemany(insert_sql, batch)
                        row_count += len(batch)

                    rng = tgt.region.cell_range if tgt.region else (tgt.sheet.declared_dimension or "Full sheet")
                    conn.execute(
                        "INSERT INTO _excellens_provenance VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (tbl, overview.file_name, tgt.sheet.name, rng, row_count, schema_note, ts_utc),
                    )

                if hasattr(conn, "commit"):
                    conn.commit()
                conn.close()
                conn = None

                if cancel_event and cancel_event.is_set():
                    raise AuditError("cancelled", 130)
                os.replace(stage_db, destination)
                return destination
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                if stage_db.exists():
                    try:
                        stage_db.unlink()
                    except OSError:
                        pass


def _working_view_cell_text(cell: CellInfo) -> str | None:
    """Return literal display/value text without inventing missing cached formula results."""
    if cell.value_state == "empty":
        return None
    if cell.value_state == "missing_formula_cache":
        return None
    if cell.formula is not None and not cell.has_cached_value:
        return None
    if cell.kind == "error" or cell.value_state == "excel_error":
        return cell.display
    if cell.raw_value is not None:
        return cell.raw_value
    return cell.display


def _working_view_xlsx_value(cell: CellInfo) -> tuple[object, str | None]:
    """Convert CellInfo into (xlsx_python_value, forced_data_type) for values-only XLSX without formulas."""
    if cell.value_state == "empty" or (cell.formula is not None and not cell.has_cached_value):
        return None, None
    if cell.kind == "error" or cell.value_state == "excel_error":
        return str(cell.display or ""), "s"
    val = cell.value
    if isinstance(val, bool):
        return val, "b"
    if isinstance(val, int):
        # Preserve >15 digit precision cleanly as literal text
        if abs(val) > 999_999_999_999_999:
            return cell.raw_value or str(val), "s"
        return val, "n"
    if isinstance(val, float):
        return val, "n"
    from decimal import Decimal

    if isinstance(val, Decimal):
        raw_s = cell.raw_value or format(val, "f")
        digits = raw_s.lstrip("+-").replace(".", "")
        if len(digits) > 15:
            return raw_s, "s"
        try:
            f_v = float(val)
            return (int(val), "n") if f_v.is_integer() and abs(f_v) <= 999_999_999_999_999 else (f_v, "n")
        except (ValueError, OverflowError):
            return raw_s, "s"
    from datetime import date, datetime, time

    if isinstance(val, (datetime, date, time)):
        return val, None
    txt = cell.display if cell.display is not None else ""
    return txt, "s"


def export_working_view(
    session: object,
    overview: WorkbookOverview,
    sheet: SheetSummary,
    state: WorkingViewState,
    fmt: str,
    destination: Path,
    *,
    include_source_row: bool = True,
    allow_overwrite: bool = False,
    escape_csv_formulas: bool = True,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Export current authorized Working View snapshot cleanly to CSV, Values-Only XLSX, SQLite, or DuckDB."""
    if not sheet.accessible:
        raise AuditError("sheet_metadata", 2)

    check_source_unchanged(overview.source_path, overview)
    local_path(destination)
    if _paths_collide(overview.source_path, destination):
        raise AuditError("output_collision", 2)

    fmt_norm = fmt.lower()
    if fmt_norm not in ("csv", "xlsx", "sqlite", "duckdb"):
        raise ValueError(f"Unsupported export format: {fmt}")
    if fmt_norm == "duckdb" and not duckdb_available():
        raise ImportError("duckdb is not installed")
    if fmt_norm == "xlsx" and not xlsx_available():
        raise ImportError("openpyxl is not installed")
    if destination.exists() and not allow_overwrite:
        raise AuditError("output_collision", 2)

    if progress_cb:
        progress_cb("Collecting current Working View rows...")

    out_rows, vis_cols, headers, inspected_cnt, scope_trunc, _ = collect_working_view_rows(
        session,  # type: ignore[arg-type]
        sheet,
        state,
        include_formulas=False,
        row_budget=WORKING_VIEW_ROW_BUDGET,
        cancel_event=cancel_event,
    )

    missing_cache_cnt = sum(
        1 for row in out_rows for cell in row if cell.value_state == "missing_formula_cache"
    )
    ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    export_headers = (["_source_row"] + headers) if include_source_row else list(headers)

    provenance_meta = {
        "source_file": overview.file_name,
        "sheet_name": sheet.name,
        "region": state.region.cell_range if state.region else (sheet.declared_dimension or "Full sheet"),
        "working_view_active": state.has_transforms(),
        "visible_columns": [col_letter(c) for c in vis_cols],
        "hidden_columns": sorted(col_letter(c) for c in state.hidden_cols) if not state.use_original_view else [],
        "active_filters": len([f for f in state.filters.values() if f.is_active()]) if not state.use_original_view else 0,
        "sort": (
            f"{col_letter(state.sort.col_index)} {'ASC' if state.sort.ascending else 'DESC'}"
            if (state.sort and not state.use_original_view)
            else "Original order"
        ),
        "inspected_rows": inspected_cnt,
        "exported_rows": len(out_rows),
        "scope_truncated": scope_trunc,
        "row_budget": WORKING_VIEW_ROW_BUDGET,
        "missing_formula_cache_cells_blanked": missing_cache_cnt,
        "values_only_safety": "No formulas executed or emitted; formula-like text stored strictly as literal strings.",
        "exported_at_utc": ts_utc,
    }

    destination.parent.mkdir(parents=True, exist_ok=True)
    stage_path = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.{fmt_norm}.tmp"

    if fmt_norm == "csv":
        manifest_path = destination.with_suffix(".provenance.json")
        if _paths_collide(overview.source_path, manifest_path):
            raise AuditError("output_collision", 2)
        stage_manifest = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.json.tmp"
        try:
            with stage_path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow([_escape_csv_cell(h, escape_csv_formulas) for h in export_headers])
                for r_cells in out_rows:
                    if cancel_event and cancel_event.is_set():
                        raise AuditError("cancelled", 130)
                    row_vals: list[str] = []
                    if include_source_row:
                        row_vals.append(str(r_cells[0].row) if r_cells else "")
                    for cell in r_cells:
                        row_vals.append(_escape_csv_cell(_working_view_cell_text(cell), escape_csv_formulas))
                    writer.writerow(row_vals)
            stage_manifest.write_text(json.dumps(provenance_meta, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(stage_path, destination)
            os.replace(stage_manifest, manifest_path)
            return destination
        finally:
            for sp in (stage_path, stage_manifest):
                if sp.exists():
                    try:
                        sp.unlink()
                    except OSError:
                        pass

    if fmt_norm == "xlsx":
        import openpyxl
        from openpyxl.cell import WriteOnlyCell

        wb = openpyxl.Workbook(write_only=True)
        ws_title = _sanitize_name(sheet.name, "WorkingView")[:31]
        ws = wb.create_sheet(title=ws_title)
        hdr_cells = []
        for h_txt in export_headers:
            hc = WriteOnlyCell(ws, value=str(h_txt))
            hc.data_type = "s"
            hdr_cells.append(hc)
        ws.append(hdr_cells)

        for r_cells in out_rows:
            if cancel_event and cancel_event.is_set():
                raise AuditError("cancelled", 130)
            row_items: list[WriteOnlyCell] = []
            if include_source_row:
                rc = WriteOnlyCell(ws, value=r_cells[0].row if r_cells else None)
                row_items.append(rc)
            for cell in r_cells:
                val, forced_dt = _working_view_xlsx_value(cell)
                wc = WriteOnlyCell(ws)
                if val is None:
                    wc.value = None
                elif forced_dt == "s":
                    s_val = str(val)
                    wc.value = s_val
                    # Force string type AFTER setting value so formula prefixes (=, +, -) never serialize as <f>
                    wc.data_type = "s"
                else:
                    wc.value = val
                    if forced_dt == "n":
                        wc.data_type = "n"
                    elif forced_dt == "b":
                        wc.data_type = "b"
                row_items.append(wc)
            ws.append(row_items)

        ws_prov = wb.create_sheet(title="_Provenance")
        for k, v in provenance_meta.items():
            kc = WriteOnlyCell(ws_prov, value=str(k))
            kc.data_type = "s"
            vc = WriteOnlyCell(ws_prov, value=json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else str(v))
            vc.data_type = "s"
            ws_prov.append([kc, vc])

        try:
            wb.save(str(stage_path))
            os.replace(stage_path, destination)
            return destination
        finally:
            if stage_path.exists():
                try:
                    stage_path.unlink()
                except OSError:
                    pass

    # SQLite or DuckDB Working View snapshot
    conn = None
    try:
        if fmt_norm == "sqlite":
            conn = sqlite3.connect(str(stage_path))
            col_type = "TEXT"
            count_type = "INTEGER"
        else:
            import duckdb

            conn = duckdb.connect(str(stage_path))
            col_type = "VARCHAR"
            count_type = "BIGINT"

        conn.execute(
            f"CREATE TABLE _excellens_provenance ("
            f"table_name {col_type}, source_file {col_type}, sheet_name {col_type}, "
            f"cell_range {col_type}, exported_rows {count_type}, "
            f"metadata_json {col_type}, exported_at_utc {col_type})"
        )
        tbl = _sanitize_name(sheet.name, "working_view")
        if tbl.lower() == "_excellens_provenance":
            tbl = "working_view_data"
        col_defs: list[str] = []
        used_cols: set[str] = set()
        for c_idx, h in enumerate(export_headers, start=1):
            c_name = _sanitize_name(h, f"col_{c_idx}")
            while c_name.lower() in used_cols:
                c_name = f"{c_name}_{c_idx}"
            used_cols.add(c_name.lower())
            col_defs.append(f'"{c_name}" {col_type}')
        conn.execute(f'CREATE TABLE "{tbl}" ({", ".join(col_defs)})')
        placeholders = ", ".join(["?"] * len(col_defs))
        insert_sql = f'INSERT INTO "{tbl}" VALUES ({placeholders})'

        batch: list[list[str | None]] = []
        for r_cells in out_rows:
            if cancel_event and cancel_event.is_set():
                raise AuditError("cancelled", 130)
            vals: list[str | None] = []
            if include_source_row:
                vals.append(str(r_cells[0].row) if r_cells else None)
            for cell in r_cells:
                vals.append(_working_view_cell_text(cell))
            batch.append(vals)
            if len(batch) >= _BATCH_SIZE:
                conn.executemany(insert_sql, batch)
                batch.clear()
        if batch:
            conn.executemany(insert_sql, batch)

        conn.execute(
            "INSERT INTO _excellens_provenance VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                tbl,
                overview.file_name,
                sheet.name,
                provenance_meta["region"],
                len(out_rows),
                json.dumps(provenance_meta, ensure_ascii=False),
                ts_utc,
            ),
        )
        if hasattr(conn, "commit"):
            conn.commit()
        conn.close()
        conn = None
        os.replace(stage_path, destination)
        return destination
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if stage_path.exists():
            try:
                stage_path.unlink()
            except OSError:
                pass
