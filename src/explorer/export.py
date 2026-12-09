"""Contextual, read-only data extraction to CSV, SQLite, and optional DuckDB."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any

from src.extractor import MAX_COL, MAX_ROW, WorkbookReader, coord, hidden, integer, q
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, Package, local_path

from .models import RegionInfo, SheetSummary, WorkbookOverview
from .reader import col_letter, format_cell_display

_SAFE_IDENT = re.compile(r"[^A-Za-z0-9_]+")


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


def _sanitize_name(raw: str, fallback: str) -> str:
    cleaned = _SAFE_IDENT.sub("_", raw).strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned[:64]


def _stream_target_rows(
    reader: WorkbookReader,
    target: ExtractionTarget,
    cancel_event: threading.Event | None,
) -> tuple[list[str], list[list[str | None]]]:
    """Stream visible, unprotected cells preserving original text, leading zeros, and numeric precision."""
    sh_obj = reader.sheets[target.sheet.index]
    if not reader.accessible(sh_obj) or not sh_obj.part:
        raise AuditError("sheet_metadata", 2)

    hidden_cols = {c for lo, hi in sh_obj.hidden_columns for c in range(lo, hi + 1)}
    min_row = target.region.first_row if target.region else 1
    max_row = target.region.last_row if target.region else MAX_ROW
    min_col = target.region.first_col if target.region else 1
    max_col = target.region.last_col if target.region else MAX_COL

    raw_rows: list[tuple[int, dict[int, str]]] = []
    observed_max_col = min_col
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
            if c_obj.kind == "blank" and c_obj.formula is None:
                continue
            # Preserve raw_numeric text when available to avoid float rounding/loss of precision
            if c_obj.kind == "text":
                text_val = str(c_obj.value or "")
            elif c_obj.raw_numeric is not None:
                text_val = c_obj.raw_numeric
            elif c_obj.value is not None:
                text_val = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
            elif c_obj.formula is not None:
                text_val = f"={c_obj.formula}" if not str(c_obj.formula).startswith("=") else str(c_obj.formula)
            else:
                continue

            row_map[prev_col] = text_val
            if prev_col > observed_max_col:
                observed_max_col = prev_col

        if row_map:
            raw_rows.append((row_num, row_map))

    width = max(1, observed_max_col - min_col + 1)
    headers = [f"col_{col_letter(min_col + idx)}" for idx in range(width)]
    data_start_idx = 0
    if raw_rows:
        # Use first row as header if region defines a header row or first row is non-empty text headers
        first_num, first_map = raw_rows[0]
        use_first_as_header = (
            (target.region is not None and target.region.header_row == first_num)
            or (target.region is None and len(raw_rows) > 1)
        )
        if use_first_as_header:
            used_names: dict[str, int] = {}
            new_headers: list[str] = []
            for idx in range(width):
                raw_h = first_map.get(min_col + idx, "").strip()
                base = raw_h or col_letter(min_col + idx)
                cnt = used_names.get(base, 0) + 1
                used_names[base] = cnt
                new_headers.append(base if cnt == 1 else f"{base}_{cnt}")
            headers = new_headers
            data_start_idx = 1

    matrix: list[list[str | None]] = []
    for _, r_map in raw_rows[data_start_idx:]:
        matrix.append([r_map.get(min_col + idx) for idx in range(width)])
    return headers, matrix


def export_selected_data(
    source_path: Path,
    overview: WorkbookOverview,
    targets: list[ExtractionTarget],
    fmt: str,
    destination: Path,
    *,
    limits: Limits | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Export authorized worksheets or regions to CSV, SQLite, or DuckDB."""
    if not targets:
        raise ValueError("No extraction targets selected")
    for tgt in targets:
        if not tgt.sheet.accessible:
            raise AuditError("sheet_metadata", 2)

    local_path(destination)
    eff_limits = limits or Limits.for_profile("standard")
    fmt_norm = fmt.lower()
    if fmt_norm == "duckdb" and not duckdb_available():
        raise ImportError("duckdb is not installed")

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

            extracted: list[tuple[ExtractionTarget, list[str], list[list[str | None]]]] = []
            for idx, tgt in enumerate(targets, start=1):
                if progress_cb:
                    progress_cb(f"Reading {tgt.label} ({idx}/{len(targets)})...")
                headers, rows = _stream_target_rows(reader, tgt, cancel_event)
                extracted.append((tgt, headers, rows))

    ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if fmt_norm == "csv":
        destination.mkdir(parents=True, exist_ok=True)
        used_files: set[str] = set()
        for idx, (tgt, headers, rows) in enumerate(extracted, start=1):
            base = _sanitize_name(tgt.label, f"sheet_{idx}")
            fname = f"{base}.csv"
            while fname.lower() in used_files:
                fname = f"{base}_{idx}.csv"
            used_files.add(fname.lower())
            out_file = destination / fname
            if progress_cb:
                progress_cb(f"Writing {fname}...")
            with out_file.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(headers)
                for r in rows:
                    writer.writerow(["" if v is None else v for v in r])
        return destination

    if fmt_norm == "sqlite":
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            destination.unlink()
        conn = sqlite3.connect(str(destination))
        try:
            conn.execute(
                "CREATE TABLE _excellens_provenance ("
                "table_name TEXT, source_file TEXT, sheet_name TEXT, "
                "cell_range TEXT, extracted_rows INTEGER, extracted_at_utc TEXT)"
            )
            used_tables: set[str] = {"_excellens_provenance"}
            for idx, (tgt, headers, rows) in enumerate(extracted, start=1):
                tbl = _sanitize_name(tgt.label, f"sheet_{idx}")
                while tbl.lower() in used_tables:
                    tbl = f"{tbl}_{idx}"
                used_tables.add(tbl.lower())
                if progress_cb:
                    progress_cb(f"Writing table {tbl}...")
                col_defs = []
                used_cols: set[str] = set()
                for c_idx, h in enumerate(headers, start=1):
                    c_name = _sanitize_name(h, f"col_{c_idx}")
                    while c_name.lower() in used_cols:
                        c_name = f"{c_name}_{c_idx}"
                    used_cols.add(c_name.lower())
                    col_defs.append(f'"{c_name}" TEXT')
                conn.execute(f'CREATE TABLE "{tbl}" ({", ".join(col_defs)})')
                placeholders = ", ".join(["?"] * len(col_defs))
                conn.executemany(f'INSERT INTO "{tbl}" VALUES ({placeholders})', rows)
                rng = tgt.region.cell_range if tgt.region else (tgt.sheet.declared_dimension or "Full sheet")
                conn.execute(
                    "INSERT INTO _excellens_provenance VALUES (?, ?, ?, ?, ?, ?)",
                    (tbl, overview.file_name, tgt.sheet.name, rng, len(rows), ts_utc),
                )
            conn.commit()
        finally:
            conn.close()
        return destination

    if fmt_norm == "duckdb":
        import duckdb

        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            destination.unlink()
        conn = duckdb.connect(str(destination))
        try:
            conn.execute(
                "CREATE TABLE _excellens_provenance ("
                "table_name VARCHAR, source_file VARCHAR, sheet_name VARCHAR, "
                "cell_range VARCHAR, extracted_rows BIGINT, extracted_at_utc VARCHAR)"
            )
            used_tables = {"_excellens_provenance"}
            for idx, (tgt, headers, rows) in enumerate(extracted, start=1):
                tbl = _sanitize_name(tgt.label, f"sheet_{idx}")
                while tbl.lower() in used_tables:
                    tbl = f"{tbl}_{idx}"
                used_tables.add(tbl.lower())
                if progress_cb:
                    progress_cb(f"Writing DuckDB table {tbl}...")
                col_defs = []
                used_cols = set()
                for c_idx, h in enumerate(headers, start=1):
                    c_name = _sanitize_name(h, f"col_{c_idx}")
                    while c_name.lower() in used_cols:
                        c_name = f"{c_name}_{c_idx}"
                    used_cols.add(c_name.lower())
                    col_defs.append(f'"{c_name}" VARCHAR')
                conn.execute(f'CREATE TABLE "{tbl}" ({", ".join(col_defs)})')
                if rows:
                    placeholders = ", ".join(["?"] * len(col_defs))
                    conn.executemany(f'INSERT INTO "{tbl}" VALUES ({placeholders})', rows)
                rng = tgt.region.cell_range if tgt.region else (tgt.sheet.declared_dimension or "Full sheet")
                conn.execute(
                    "INSERT INTO _excellens_provenance VALUES (?, ?, ?, ?, ?, ?)",
                    (tbl, overview.file_name, tgt.sheet.name, rng, len(rows), ts_utc),
                )
        finally:
            conn.close()
        return destination

    raise ValueError(f"Unsupported export format: {fmt}")
