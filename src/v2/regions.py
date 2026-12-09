"""Manual region override contract, geometry/permission validation, and advanced matrix detectors."""
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from src.exporter import strict_json
from src.extractor import MAX_COL, MAX_ROW, integer, rectangle
from src.security import AuditError

OVERRIDE_SCHEMA = 1
ALLOWED_EXPECTED_TYPES = frozenset({
    "text", "number", "currency", "percent", "date", "boolean", "identifier", "unknown",
})
ALLOWED_GRAINS = frozenset({
    "navigation", "documentation", "configuration", "parameter_table", "raw_data",
    "fact_table", "dimension_table", "mapping_table", "reference_table", "calculation",
    "staging", "pivot_report", "dashboard", "draft_candidate", "unknown",
    "fact", "dimension", "reference", "mapping", "assumption", "KPI_report",
})

_MONTH_PATTERNS = (
    re.compile(r"^(?:19|20)\d{2}[-/](?:0?[1-9]|1[0-2])$"),
    re.compile(r"^m(?:0?[1-9]|1[0-2])(?:[-_ ]?\d{2,4})?$", re.I),
    re.compile(r"^q[1-4](?:[-_ ]?\d{2,4})?$", re.I),
    re.compile(
        r"^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
        r"january|february|march|april|june|july|august|september|october|november|december|"
        r"oca|ocak|sub|şub|subat|şubat|mart|nis|nisan|mayis|mayıs|haz|haziran|"
        r"tem|temmuz|agu|ağu|agustos|ağustos|eyl|eylül|eylul|eki|ekim|kas|kasım|kasim|ara|aralık|aralik)"
        r"(?:[-_ /]\d{2,4})?$",
        re.I,
    ),
)


@dataclass(frozen=True, slots=True)
class ManualRegionOverride:
    """User-specified manual region override validated before applying to Discovery."""

    sheet_ref: str
    cell_range: str
    first_row: int
    first_col: int
    last_row: int
    last_col: int
    header_rows: int = 1
    data_start_row: int | None = None
    data_end_row: int | None = None
    excluded_rows: tuple[int, ...] = ()
    column_names: tuple[str, ...] = ()
    intended_grain: str = "unknown"
    expected_types: tuple[str, ...] = ()
    name: str = ""

    @property
    def width(self) -> int:
        return self.last_col - self.first_col + 1

    @property
    def data_first(self) -> int:
        return self.data_start_row if self.data_start_row is not None else (self.first_row + self.header_rows)

    @property
    def data_last(self) -> int:
        return self.data_end_row if self.data_end_row is not None else self.last_row


@dataclass(frozen=True, slots=True)
class ValidatedOverride:
    """Override bound to an accessible sheet alias after permission/geometry checks."""

    sheet_alias: str
    override: ManualRegionOverride


def read_region_overrides(path: Path) -> tuple[str | None, tuple[ManualRegionOverride, ...]]:
    """Strictly parse a manual region override JSON document."""
    data = strict_json(path, "invalid_override")
    if not isinstance(data, dict) or data.get("schema") != OVERRIDE_SCHEMA:
        raise AuditError("invalid_override", 2)
    source_sha = data.get("source_sha256")
    if source_sha is not None and (not isinstance(source_sha, str) or len(source_sha) != 64):
        raise AuditError("invalid_override", 2)
    raw_items = data.get("overrides")
    if not isinstance(raw_items, list) or not raw_items or len(raw_items) > 64:
        raise AuditError("invalid_override", 2)

    parsed: list[ManualRegionOverride] = []
    for item in raw_items:
        if not isinstance(item, dict):
            raise AuditError("invalid_override", 2)
        sheet_ref = item.get("sheet")
        rng_str = item.get("range")
        if not isinstance(sheet_ref, str) or not sheet_ref.strip() or len(sheet_ref) > 128:
            raise AuditError("invalid_override", 2)
        bounds = rectangle(rng_str) if isinstance(rng_str, str) else None
        if bounds is None:
            raise AuditError("invalid_override", 2)
        r1, c1, r2, c2 = bounds
        width = c2 - c1 + 1
        hdr_rows = item.get("header_rows", 1)
        if type(hdr_rows) is not int or not 0 <= hdr_rows <= min(8, r2 - r1 + 1):
            raise AuditError("invalid_override", 2)

        data_start: int | None = None
        data_end: int | None = None
        data_rows = item.get("data_rows")
        if data_rows is not None:
            if (
                not isinstance(data_rows, list)
                or len(data_rows) != 2
                or any(type(x) is not int for x in data_rows)
            ):
                raise AuditError("invalid_override", 2)
            data_start, data_end = data_rows[0], data_rows[1]
            if not (r1 + hdr_rows <= data_start <= data_end <= r2):
                raise AuditError("invalid_override", 2)
        elif r1 + hdr_rows > r2:
            raise AuditError("invalid_override", 2)

        excl_raw = item.get("excluded_rows", [])
        if not isinstance(excl_raw, list) or len(excl_raw) > 4096 or any(type(x) is not int for x in excl_raw):
            raise AuditError("invalid_override", 2)
        for er in excl_raw:
            if not r1 <= er <= r2:
                raise AuditError("invalid_override", 2)

        col_names_raw = item.get("column_names", [])
        if (
            not isinstance(col_names_raw, list)
            or (col_names_raw and len(col_names_raw) != width)
            or any(not isinstance(cn, str) or not cn.strip() or len(cn) > 255 for cn in col_names_raw)
        ):
            raise AuditError("invalid_override", 2)

        grain = item.get("intended_grain", "unknown")
        if not isinstance(grain, str) or grain not in ALLOWED_GRAINS:
            raise AuditError("invalid_override", 2)

        exp_types_raw = item.get("expected_types", [])
        if (
            not isinstance(exp_types_raw, list)
            or (exp_types_raw and len(exp_types_raw) != width)
            or any(not isinstance(et, str) or et not in ALLOWED_EXPECTED_TYPES for et in exp_types_raw)
        ):
            raise AuditError("invalid_override", 2)

        name = item.get("name", "")
        if not isinstance(name, str) or len(name) > 128:
            raise AuditError("invalid_override", 2)

        parsed.append(
            ManualRegionOverride(
                sheet_ref=sheet_ref.strip(),
                cell_range=rng_str,
                first_row=r1,
                first_col=c1,
                last_row=r2,
                last_col=c2,
                header_rows=hdr_rows,
                data_start_row=data_start,
                data_end_row=data_end,
                excluded_rows=tuple(sorted(set(excl_raw))),
                column_names=tuple(cn.strip() for cn in col_names_raw),
                intended_grain=grain,
                expected_types=tuple(exp_types_raw),
                name=name.strip(),
            )
        )
    return source_sha, tuple(parsed)


def validate_and_bind_overrides(
    source_sha: str | None,
    overrides: tuple[ManualRegionOverride, ...],
    reader: Any,
    actual_source_hash: str | None = None,
) -> dict[str, list[ManualRegionOverride]]:
    """Bind validated overrides to accessible visible sheets; fail-closed on stale SHA or restricted data."""
    if source_sha and actual_source_hash and source_sha.casefold() != actual_source_hash.casefold():
        raise AuditError("stale_plan", 4, ("override_sha256_mismatch",))
    if reader.workbook_protected:
        raise AuditError("restricted_override", 4, ("workbook_protected",))

    by_alias = {s.alias.casefold(): s for s in reader.sheets}
    by_name = {s.name.casefold(): s for s in reader.sheets}
    bound: dict[str, list[ManualRegionOverride]] = {}

    for ov in overrides:
        sheet = by_alias.get(ov.sheet_ref.casefold()) or by_name.get(ov.sheet_ref.casefold())
        if sheet is None:
            raise AuditError("invalid_override", 2, (ov.sheet_ref,))
        if not reader.accessible(sheet):
            raise AuditError("restricted_override", 4, (sheet.alias,))
        if any(ov.first_col <= hi and ov.last_col >= lo for lo, hi in sheet.hidden_columns):
            raise AuditError("restricted_override", 4, (f"{sheet.alias}:hidden_column",))
        if ov.last_row > MAX_ROW or ov.last_col > MAX_COL:
            raise AuditError("invalid_override", 2)
        bound.setdefault(sheet.alias, []).append(ov)
    return bound


def detect_wide_monthly_matrix(labels: tuple[str, ...]) -> tuple[bool, int, tuple[str, ...]]:
    """Detect >=3 consecutive month/period columns indicating a wide temporal matrix."""
    if len(labels) < 4:
        return False, -1, ()
    matches = [any(p.match(lbl.strip()) for p in _MONTH_PATTERNS) for lbl in labels]
    best_run = 0
    best_start = -1
    cur_run = 0
    cur_start = -1
    for idx, ok in enumerate(matches):
        if ok:
            if cur_run == 0:
                cur_start = idx
            cur_run += 1
            if cur_run > best_run:
                best_run = cur_run
                best_start = cur_start
        else:
            cur_run = 0
    if best_run >= 3:
        return True, best_start, labels[best_start : best_start + best_run]
    return False, -1, ()
