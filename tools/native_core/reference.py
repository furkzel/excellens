"""Matched Python reuse control: one checked pass per sheet, private staging, atomic publication.

Reuses PA01 Package, XML limits and value conversion unchanged. It covers validation, typed
cells and shared strings only. It builds no workspace index, so it is a lower bound on
"full initial analysis" and never evidence of readiness.
"""
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from decimal import Decimal
import os
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.extractor import (  # noqa: E402
    BOOK_FLAGS, MAX_COL, MAX_ROW, SHEET_FLAGS, WorkbookReader, coord, hidden, integer, local, q,
    protection_active, rectangle,
)
from src.models import AnalysisResult, Policy  # noqa: E402
from src.security import AuditError, Package, digest  # noqa: E402

ERRORS = {
    "UNSUPPORTED": "unsupported_workbook encrypted_or_legacy xml_dependency",
    "POLICY": "xml_forbidden relationship_path zip_path zip_duplicate zip_entry local_required",
    "INVALID": "bad_zip xml_invalid xml_root row_order cell_order missing_part sheet_metadata content_type relationship_id",
    "LIMIT": "archive_limit directory_limit expansion_limit ratio_limit read_limit xml_limit xml_record_limit "
             "style_budget shared_string_budget optional_limit temp_storage resource_headroom cell_budget",
    "CHANGED": "source_changed",
    "CANCELLED": "cancelled",
}
_CODES = {detail: code for code, details in ERRORS.items() for detail in details.split()}


def error_code(detail):
    return _CODES.get(detail, "INTERNAL")


def analyze(path, limits, *, cancel=None, retain=True, before_publish=None, stages=None):
    """Return an immutable-by-convention revision, or raise AuditError with nothing published."""
    path = Path(path)
    stages = {} if stages is None else stages
    mark = perf_counter()

    def lap(name):
        nonlocal mark
        now = perf_counter()
        stages[name] = now - mark
        mark = now

    def check():
        if cancel is not None and cancel.is_set():
            raise AuditError("cancelled", 130)

    with ExitStack() as stack:
        check()
        stream = stack.enter_context(path.open("rb"))
        identity = os.fstat(stream.fileno())
        source = digest(stream, limits.archive_bytes, check)
        lap("digest")
        package = stack.enter_context(Package(stream, limits))
        package.check = check
        package.desktop = True
        lap("admission")
        policy = Policy(mode="architecture", report_policy="internal", allow_visible_shared_strings=True)
        result = AnalysisResult(mode="architecture", limits=limits, report_policy="internal")
        reader = WorkbookReader(package, policy, result, stack)
        reader.load_metadata()
        lap("metadata")

        staged, referenced, counts = {}, bytearray(), {"rows": 0, "cells": 0, "parsed_cells": 0}
        for sheet in reader.sheets:
            check()
            if not reader.accessible(sheet) or not sheet.part:
                staged[sheet.name] = ("restricted", [])
                continue
            staged[sheet.name] = _scan(reader, sheet, referenced, counts, retain)
        lap("scan")

        reader._visible_indices = referenced
        if not reader.workbook_protected:
            reader.load_strings()
        if "shared_string_budget" in result.partial or "shared_strings_restricted" in result.partial:
            raise AuditError("shared_string_budget")
        lap("shared_strings")

        sheets = {}
        for name, (state, cells) in staged.items():
            check()
            sheets[name] = (state, tuple(_resolve(reader, cell) for cell in cells))
        lap("resolve")

        if before_publish:
            before_publish()
        now = os.stat(path)
        if (not os.path.samestat(identity, now) or now.st_size != identity.st_size
                or now.st_mtime_ns != identity.st_mtime_ns or digest(stream, limits.archive_bytes, check) != source):
            raise AuditError("source_changed", 2)
        check()
        lap("verify_source")
        return {"digest": source, "sheets": sheets, "rows": counts["rows"], "cells": counts["cells"],
                "parsed_cells": counts["parsed_cells"],
                "nodes": package.nodes, "read_bytes": package.read_bytes, "stages": stages,
                "inventory": len(reader.sheets)}


def _scan(reader, sheet, referenced, counts, retain):
    """Parse one sheet once. Values stay private until protection and the last byte are checked."""
    tracked = ("sheetProtection", "cols/col", "mergeCells/mergeCell", "sheetData/row")
    cells, refs, tags_by_ns, last = [], [], {}, 0
    rows, per_column = 0, Counter()
    protected = False
    for path, e in reader.spreadsheet(
        sheet.part, "worksheet", retain=("sheetData/row",), track=tracked,
        conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
        track_conditional={"sheetData/row": hidden, "cols/col": hidden},
    ):
        key = local(path[-1])
        if key == "sheetProtection":
            protected |= protection_active(e.attrib, SHEET_FLAGS)
            continue
        if key == "col":
            lo, hi = integer(e.get("min"), 1, MAX_COL), integer(e.get("max"), 1, MAX_COL)
            if lo is None or hi is None or lo > hi or len(sheet.hidden_columns) >= 2048:
                protected = True
            else:
                sheet.hidden_columns.append((lo, hi))
            continue
        if key == "mergeCell":
            bounds = rectangle(e.get("ref"))
            if bounds is None or len(sheet.merges) >= 2048:
                sheet.merge_limit = True
            else:
                sheet.merges.append(bounds)
            continue
        row = integer(e.get("r"), 1, MAX_ROW) if "r" in e.attrib else last + 1
        if row is None or not last < row <= MAX_ROW:
            raise AuditError("row_order", 2)
        last = row
        if hidden(e.attrib):
            sheet.hidden_rows = True
            continue
        ns = path[-1][1:].split("}", 1)[0]
        tags = tags_by_ns.get(ns)
        if tags is None:
            tags = tags_by_ns[ns] = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
        c_tag, f_tag, v_tag, is_tag = tags
        previous = 0
        for child in e:
            if child.tag != c_tag:
                continue
            location = coord(child.get("r")) if "r" in child.attrib else (row, previous + 1)
            if not location or location[0] != row or not previous < location[1] <= MAX_COL:
                raise AuditError("cell_order", 2)
            previous = location[1]
            reader.budget_cells += 1
            if reader.budget_cells > reader.package.limits.cells:
                raise AuditError("cell_budget")
            cell = reader.cell(ns, child, row, previous, f_tag, v_tag, is_tag)
            shared = None
            if cell.source_type == "s":
                shared = integer(cell.source_value)
                if shared is not None:
                    refs.append((previous, shared))
            per_column[previous] += 1
            if retain:
                cells.append((cell, shared))
        rows += 1
    counts["parsed_cells"] += per_column.total()
    if protected:
        sheet.protected = True
        return "restricted", []
    hidden_columns = {c for lo, hi in sheet.hidden_columns for c in range(lo, hi + 1)}
    for col, index in refs:
        if col not in hidden_columns:
            if index >= 8_000_000:
                raise AuditError("shared_string_budget")
            if index >= len(referenced):
                referenced.extend(bytes(index + 1 - len(referenced)))
            referenced[index] = 1
    if hidden_columns:
        cells = [item for item in cells if item[0].col not in hidden_columns]
    counts["rows"] += rows
    counts["cells"] += sum(n for col, n in per_column.items() if col not in hidden_columns)
    return "permitted", cells


def _resolve(reader, item):
    cell, shared = item
    kind, value = cell.kind, cell.value
    if cell.source_type == "s":
        text = reader.strings.get(shared)
        kind, value = ("text", text) if text is not None else ("unavailable", None)
    if isinstance(value, Decimal) or kind == "date_fictitious":
        value = cell.raw_numeric
    elif isinstance(value, datetime):
        value = value.isoformat()
    cache = "none" if cell.formula is None else "cached" if cell.cached else "missing"
    return (cell.row, cell.col, kind, value, cell.raw_numeric, cell.formula, cache)
