"""SYNTHETIC IN-PROCESS INTERFACE-V1 STUB (UX T01 harness only).

IMPORTANT:
- This module is a synthetic in-process fake aligned with CORE's proposed
  ``interface-v1.md`` and ``excellens_native.pyi`` (Revision 1, T01).
- It is NOT the compiled Rust ``excellens_native`` extension and does NOT
  execute native Rust code or establish native performance.
- Do not import from production ``src/`` paths.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import threading
import time
from typing import Any, Literal
import uuid
import xml.etree.ElementTree as ET

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring as defused_fromstring

ErrorCode = Literal[
    "UNSUPPORTED",
    "POLICY",
    "INVALID",
    "LIMIT",
    "CHANGED",
    "CANCELLED",
    "STALE",
    "INTERNAL",
]
Operation = Literal[
    "page",
    "observations",
    "regions",
    "objects",
    "lineage",
    "order",
    "relations",
]

VALID_ERROR_CODES: tuple[ErrorCode, ...] = (
    "UNSUPPORTED",
    "POLICY",
    "INVALID",
    "LIMIT",
    "CHANGED",
    "CANCELLED",
    "STALE",
    "INTERNAL",
)
VALID_OPERATIONS: tuple[Operation, ...] = (
    "page",
    "observations",
    "regions",
    "objects",
    "lineage",
    "order",
    "relations",
)
MAX_CHUNK_BYTES = 65_536
_SPREADSHEETML_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


class NativeError(Exception):
    """Fail-closed error matching CORE interface-v1.md (never leaks workbook data)."""

    def __init__(self, code: ErrorCode, stage: str, detail: str) -> None:
        if code not in VALID_ERROR_CODES:
            code = "INTERNAL"
        self.code: ErrorCode = code
        self.stage = str(stage)
        self.detail = str(detail)
        super().__init__(f"{self.code}@{self.stage}: {self.detail}")


@dataclass(frozen=True, slots=True)
class Source:
    session_id: str
    digest: bytes
    size: int
    members: Mapping[str, int]
    provider: Callable[[str], Iterator[bytes]]


@dataclass(frozen=True, slots=True)
class Policy:
    revision: int
    permitted_sheets: tuple[str, ...]
    limits: Mapping[str, int]
    allow_visible_shared_strings: bool


@dataclass(frozen=True, slots=True)
class Request:
    job_id: str
    generation: int
    revision: int
    batch_limit: int
    cursor: bytes | None = None


@dataclass(frozen=True, slots=True)
class Candidate:
    candidate_id: str
    sheet_id: str
    state: Literal["permitted", "restricted"]
    rows: int
    cells: int
    nodes: int
    hidden_rows: bool
    hidden_columns: tuple[tuple[int, int], ...]
    shared_refs: int
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Permit:
    candidate_id: str
    session_id: str
    digest: bytes
    policy_revision: int
    scope: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Result:
    job_id: str
    generation: int
    revision: int
    scope: str
    coverage: Literal["none", "preview", "partial", "exact"]
    inspected: int
    eligible: int | None
    truncation: str | None
    warnings: tuple[str, ...]
    data: Any
    next_cursor: bytes | None


class StubLease:
    """Read-only result lease with idempotent release()."""

    def __init__(
        self,
        result: Result,
        on_release: Callable[["StubLease"], None],
    ) -> None:
        self.result = result
        self._on_release = on_release
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._on_release(self)

    def __del__(self) -> None:
        try:
            self.release()
        except Exception:
            pass


def _local(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _parse_cell_ref(ref: str) -> tuple[int, int] | None:
    if not ref:
        return None
    i = 0
    while i < len(ref) and ref[i].isalpha():
        i += 1
    if i == 0 or i == len(ref):
        return None
    col_part = ref[:i].upper()
    row_part = ref[i:]
    if not row_part.isdigit():
        return None
    col = 0
    for ch in col_part:
        col = col * 26 + (ord(ch) - 64)
    row = int(row_part)
    if row <= 0 or col <= 0:
        return None
    return row, col


def _excel_serial_to_iso(serial_str: str, date1904: bool) -> tuple[str, str]:
    try:
        serial = float(serial_str)
    except ValueError:
        return "number", serial_str
    if not date1904 and 60.0 <= serial < 61.0:
        return "date_fictitious", serial_str
    base = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    if not date1904 and serial < 60.0:
        base = datetime(1899, 12, 31)
    dt = base + timedelta(days=serial)
    return "date", dt.strftime("%Y-%m-%dT%H:%M:%S")


def _as_dict_candidate(cand: Candidate, merges: tuple[tuple[int, int, int, int], ...] = ()) -> dict[str, Any]:
    return {
        "candidate_id": cand.candidate_id,
        "sheet_id": cand.sheet_id,
        "state": cand.state,
        "rows": cand.rows,
        "cells": cand.cells,
        "nodes": cand.nodes,
        "hidden_rows": cand.hidden_rows,
        "hidden_columns": cand.hidden_columns,
        "merges": merges,
        "shared_refs": cand.shared_refs,
        "warnings": cand.warnings,
    }


def capabilities(*, features: tuple[str, ...] = ()) -> dict[str, Any]:
    """Return synthetic capabilities matching CORE interface-v1.md."""
    return {
        "api": 1,
        "schema": 1,
        "engine_version": "4.0.0-t01.1-ux-stub",
        "build_id": "synthetic-ux-stub",
        "features": tuple(features),
        "limits": {
            "max_chunk_bytes": MAX_CHUNK_BYTES,
            "chunk_bytes": MAX_CHUNK_BYTES,
            "batch_limit": 10_000,
            "default_cells": 20_000_000,
            "default_xml_depth": 64,
        },
    }


def capabilities_core_abi() -> dict[str, Any]:
    """Return capabilities dict matching compiled `ExcelLens-Core/native/src/lib.rs`."""
    return capabilities(features=("scan", "publish", "observations"))


def _read_provider_bytes(
    source: Source,
    part: str,
    cancel: Any,
    stage: str,
) -> bytes | None:
    if part not in source.members:
        return None
    buf = bytearray()
    for chunk in source.provider(part):
        if cancel.is_set():
            raise NativeError("CANCELLED", stage, "cancelled")
        if not isinstance(chunk, (bytes, bytearray)) or len(chunk) == 0:
            raise NativeError("INVALID", stage, "invalid_chunk")
        if len(chunk) > MAX_CHUNK_BYTES:
            raise NativeError("LIMIT", stage, "chunk_limit")
        buf.extend(chunk)
    return bytes(buf)


def _parse_xml_strict(raw: bytes, stage: str, max_depth: int | None = None) -> ET.Element:
    try:
        root = defused_fromstring(
            raw,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except DefusedXmlException as exc:
        raise NativeError("POLICY", stage, "xml_forbidden") from exc
    except Exception as exc:
        raise NativeError("INVALID", stage, "xml_invalid") from exc
    if max_depth is not None:
        stack: list[tuple[ET.Element, int]] = [(root, 1)]
        while stack:
            el, depth = stack.pop()
            if depth > max_depth:
                raise NativeError("LIMIT", stage, "xml_limit")
            for child in el:
                stack.append((child, depth + 1))
    return root


class StubSession:
    """Synthetic interface-v1 session (in-process stub; not native Rust)."""

    def __init__(
        self,
        source: Source,
        policy: Policy,
        budget: Any,
        cancel: Any,
        *,
        features: tuple[str, ...] = (),
    ) -> None:
        self._source = source
        self._policy = policy
        self._budget = budget
        self._cancel = cancel
        self._features = tuple(features)
        self._lock = threading.RLock()
        self._closed = False
        self._tokens: list[object] = []
        self._candidates: dict[str, dict[str, Any]] = {}
        self._used_permits: set[str] = set()
        self._committed: dict[str, dict[str, Any]] = {}
        self._published_revision: int | None = None
        self._published_sheets: dict[str, dict[str, Any]] = {}
        self._active_leases: set[StubLease] = set()
        self._lease_cond = threading.Condition(self._lock)

    def _reserve(self, kind: Literal["memory", "disk", "workers"], amount: int, stage: str) -> object:
        try:
            tok = self._budget.reserve(kind, amount)
        except NativeError:
            raise
        except Exception as exc:
            raise NativeError("LIMIT", stage, "budget_refused") from exc
        self._tokens.append(tok)
        return tok

    def _check_open_and_cancel(self, stage: str) -> None:
        if self._closed or self._cancel.is_set():
            raise NativeError("CANCELLED", stage, "cancelled")

    def scan(
        self,
        sheet_id: str,
        chunks: Iterator[bytes],
        request: Request,
    ) -> Candidate:
        self._check_open_and_cancel("scan")
        buf = bytearray()
        try:
            for chunk in chunks:
                self._check_open_and_cancel("scan")
                if not isinstance(chunk, (bytes, bytearray)) or len(chunk) == 0:
                    raise NativeError("INVALID", "scan", "invalid_chunk")
                if len(chunk) > MAX_CHUNK_BYTES:
                    raise NativeError("LIMIT", "scan", "chunk_limit")
                buf.extend(chunk)
        except NativeError:
            raise
        except Exception as exc:
            raise NativeError("INVALID", "scan", type(exc).__name__) from exc

        self._check_open_and_cancel("scan")
        max_depth = self._policy.limits.get("xml_depth")
        max_cells = self._policy.limits.get("cells")
        root = _parse_xml_strict(bytes(buf), "scan", max_depth=max_depth)
        if _local(root.tag) != "worksheet":
            raise NativeError("INVALID", "scan", "xml_root")

        tok = self._reserve("memory", max(64, len(buf)), "scan")
        try:
            protected = False
            hidden_rows = False
            hidden_cols: list[tuple[int, int]] = []
            hidden_col_ranges: list[tuple[int, int]] = []
            raw_cells: list[tuple[int, int, str, Any, str | None, str | None, str]] = []
            nodes = 0
            last_row = 0
            shared_refs = 0

            for el in root.iter():
                nodes += 1
                tag = _local(el.tag)
                if tag == "sheetProtection":
                    if el.get("sheet", "1") not in ("0", "false"):
                        protected = True
                elif tag == "col":
                    if el.get("hidden") in ("1", "true"):
                        c_min = int(el.get("min", "0") or 0)
                        c_max = int(el.get("max", str(c_min)) or c_min)
                        if c_min > 0 and c_max >= c_min:
                            hidden_cols.append((c_min, c_max))
                            hidden_col_ranges.append((c_min, c_max))

            sheet_data = next((c for c in root if _local(c.tag) == "sheetData"), None)
            if sheet_data is not None:
                for row_el in sheet_data:
                    if _local(row_el.tag) != "row":
                        continue
                    r_attr = row_el.get("r")
                    r_num = int(r_attr) if r_attr and r_attr.isdigit() else (last_row + 1)
                    if r_num <= last_row:
                        raise NativeError("INVALID", "scan", "row_order")
                    last_row = r_num
                    row_hidden = row_el.get("hidden") in ("1", "true")
                    if row_hidden:
                        hidden_rows = True
                    last_col = 0
                    for c_el in row_el:
                        if _local(c_el.tag) != "c":
                            continue
                        ref = c_el.get("r", "")
                        parsed_rc = _parse_cell_ref(ref)
                        if parsed_rc is not None:
                            c_row, c_col = parsed_rc
                            if c_row != r_num:
                                raise NativeError("INVALID", "scan", "cell_order")
                        else:
                            c_row, c_col = r_num, last_col + 1
                        if c_col <= last_col:
                            raise NativeError("INVALID", "scan", "cell_order")
                        last_col = c_col
                        if max_cells is not None and len(raw_cells) + 1 > max_cells:
                            raise NativeError("LIMIT", "scan", "cell_budget")

                        if row_hidden or any(lo <= c_col <= hi for lo, hi in hidden_col_ranges):
                            continue

                        t_attr = c_el.get("t", "")
                        s_attr = c_el.get("s")
                        style_id = int(s_attr) if s_attr and s_attr.isdigit() else None
                        f_el = next((ch for ch in c_el if _local(ch.tag) == "f"), None)
                        v_el = next((ch for ch in c_el if _local(ch.tag) == "v"), None)
                        is_el = next((ch for ch in c_el if _local(ch.tag) == "is"), None)
                        formula_txt = (f_el.text or "") if f_el is not None else None
                        v_txt = v_el.text if v_el is not None else None

                        if formula_txt is not None:
                            cache_state = "cached" if v_el is not None else "missing"
                        else:
                            cache_state = "none"

                        if t_attr == "s":
                            shared_refs += 1
                            idx_val = int(v_txt) if v_txt and v_txt.isdigit() else None
                            raw_cells.append((c_row, c_col, "__sst__", idx_val, None, formula_txt, cache_state))
                        elif t_attr == "b":
                            val_b = v_txt in ("1", "true", "TRUE")
                            raw_cells.append((c_row, c_col, "boolean", val_b, None, formula_txt, cache_state))
                        elif t_attr == "e":
                            raw_cells.append((c_row, c_col, "error", v_txt or "#VALUE!", None, formula_txt, cache_state))
                        elif t_attr == "inlineStr":
                            txt = "".join(t.text or "" for t in is_el.iter() if _local(t.tag) == "t") if is_el is not None else ""
                            raw_cells.append((c_row, c_col, "text", txt, None, formula_txt, cache_state))
                        elif t_attr == "str":
                            raw_cells.append((c_row, c_col, "text", v_txt or "", None, formula_txt, cache_state))
                        else:
                            if v_txt is None:
                                raw_cells.append((c_row, c_col, "blank", None, None, formula_txt, cache_state))
                            else:
                                raw_cells.append((c_row, c_col, "__num__", v_txt, style_id, formula_txt, cache_state))

            # Explicit hidden/policy exclusion: workbook or sheet protection -> restricted, drop cells
            is_permitted_sheet = sheet_id in self._policy.permitted_sheets
            if protected or not is_permitted_sheet:
                state: Literal["permitted", "restricted"] = "restricted"
                staged_cells: list[Any] = []
                shared_refs = 0
            else:
                state = "permitted"
                staged_cells = raw_cells

            cand_id = f"cand-{uuid.uuid4().hex[:12]}"
            cand = Candidate(
                candidate_id=cand_id,
                sheet_id=sheet_id,
                state=state,
                rows=last_row,
                cells=len(staged_cells),
                nodes=nodes,
                hidden_rows=hidden_rows,
                hidden_columns=tuple(hidden_cols),
                shared_refs=shared_refs,
                warnings=(),
            )
            with self._lock:
                self._candidates[cand_id] = {
                    "candidate": cand,
                    "raw_cells": staged_cells,
                    "token": tok,
                }
            return cand
        except BaseException:
            try:
                self._budget.release(tok)
                if tok in self._tokens:
                    self._tokens.remove(tok)
            except Exception:
                pass
            raise

    def commit(self, candidate: Candidate, permit: Permit) -> int | None:
        self._check_open_and_cancel("commit")
        with self._lock:
            if (
                permit.candidate_id != candidate.candidate_id
                or permit.session_id != self._source.session_id
                or permit.digest != self._source.digest
                or permit.policy_revision != self._policy.revision
                or permit.candidate_id in self._used_permits
            ):
                raise NativeError("STALE", "commit", "permit_mismatch")
            staged = self._candidates.get(candidate.candidate_id)
            if staged is None:
                raise NativeError("STALE", "commit", "unknown_candidate")
            self._used_permits.add(permit.candidate_id)
            self._committed[candidate.sheet_id] = staged

            expected_sheets = set(self._policy.permitted_sheets) | set(permit.scope)
            if not expected_sheets.issubset(self._committed.keys()):
                return None

            # Finalize atomic publication on whole inventory completion
            self._check_open_and_cancel("commit")
            date1904, wb_protected, date_styles = self._load_workbook_metadata()
            sst = self._load_shared_strings() if (
                not wb_protected
                and any(
                    s["candidate"].state == "permitted" and s["candidate"].shared_refs > 0
                    for s in self._committed.values()
                )
            ) else []

            published: dict[str, dict[str, Any]] = {}
            for sid, item in self._committed.items():
                cand_obj: Candidate = item["candidate"]
                if wb_protected or cand_obj.state == "restricted":
                    published[sid] = {"state": "restricted", "cells": []}
                    continue
                resolved: list[list[Any]] = []
                for idx_row, cell in enumerate(item["raw_cells"]):
                    if idx_row % 4096 == 0:
                        self._check_open_and_cancel("commit")
                    row, col, kind, val_or_idx, style_or_none, formula, cache = cell
                    if kind == "__sst__":
                        if val_or_idx is None or not (0 <= val_or_idx < len(sst)):
                            raise NativeError("INVALID", "commit", "bad_sst_index")
                        resolved.append([row, col, "text", sst[val_or_idx], None, formula, cache])
                    elif kind == "__num__":
                        v_txt = str(val_or_idx)
                        if style_or_none is not None and style_or_none in date_styles:
                            d_kind, d_val = _excel_serial_to_iso(v_txt, date1904)
                            resolved.append([row, col, d_kind, d_val, v_txt, formula, cache])
                        else:
                            resolved.append([row, col, "number", v_txt, v_txt, formula, cache])
                    else:
                        resolved.append([row, col, kind, val_or_idx, None, formula, cache])
                published[sid] = {"state": "permitted", "cells": resolved}

            self._published_sheets = published
            self._published_revision = 1
            return self._published_revision

    def _load_workbook_metadata(self) -> tuple[bool, bool, set[int]]:
        date1904 = False
        wb_protected = False
        date_styles: set[int] = set()
        wb_raw = _read_provider_bytes(self._source, "xl/workbook.xml", self._cancel, "commit")
        if wb_raw:
            wb_root = _parse_xml_strict(wb_raw, "commit")
            for el in wb_root.iter():
                t = _local(el.tag)
                if t == "workbookPr" and el.get("date1904") in ("1", "true"):
                    date1904 = True
                elif t == "workbookProtection" and (
                    el.get("lockStructure") in ("1", "true")
                    or el.get("lockWindows") in ("1", "true")
                ):
                    wb_protected = True
        st_raw = _read_provider_bytes(self._source, "xl/styles.xml", self._cancel, "commit")
        if st_raw:
            st_root = _parse_xml_strict(st_raw, "commit")
            date_fmt_ids = set(range(14, 23)) | {45, 46, 47}
            for el in st_root.iter():
                if _local(el.tag) == "cellXfs":
                    for idx, xf in enumerate(el):
                        if _local(xf.tag) == "xf":
                            fid = int(xf.get("numFmtId", "0") or 0)
                            if fid in date_fmt_ids:
                                date_styles.add(idx)
        return date1904, wb_protected, date_styles

    def _load_shared_strings(self) -> list[str]:
        sst_raw = _read_provider_bytes(self._source, "xl/sharedStrings.xml", self._cancel, "commit")
        if not sst_raw:
            return []
        root = _parse_xml_strict(sst_raw, "commit")
        strings: list[str] = []
        for si in root:
            if _local(si.tag) != "si":
                continue
            parts = [el.text or "" for el in si.iter() if _local(el.tag) == "t"]
            strings.append("".join(parts))
        return strings

    def read(
        self,
        revision: int,
        operation: Operation,
        scope: str,
        request: Request,
    ) -> StubLease:
        self._check_open_and_cancel("read")
        if operation not in self._features:
            raise NativeError("UNSUPPORTED", "read", f"unsupported_op_{operation}")
        with self._lock:
            if self._published_revision is None or revision != self._published_revision:
                raise NativeError("STALE", "read", "revision_mismatch")
            sheet_entry = self._published_sheets.get(scope)
            if sheet_entry is None:
                raise NativeError("POLICY", "read", "unknown_scope")
            if sheet_entry["state"] == "restricted":
                raise NativeError("POLICY", "read", "sheet_restricted")
            cells = sheet_entry["cells"]
            start = int(request.cursor.decode("ascii")) if request.cursor else 0
            limit = max(1, int(request.batch_limit))
            batch = cells[start : start + limit]
            next_cur = str(start + limit).encode("ascii") if (start + limit) < len(cells) else None
            res = Result(
                job_id=request.job_id,
                generation=request.generation,
                revision=revision,
                scope=scope,
                coverage="exact",
                inspected=len(batch),
                eligible=len(cells),
                truncation=None,
                warnings=(),
                data=tuple(tuple(c) for c in batch),
                next_cursor=next_cur,
            )
            lease = StubLease(res, self._release_lease)
            self._active_leases.add(lease)
            return lease

    def _release_lease(self, lease: StubLease) -> None:
        with self._lock:
            self._active_leases.discard(lease)
            if not self._active_leases:
                self._lease_cond.notify_all()

    def invalidate(self) -> None:
        with self._lock:
            self._published_revision = None
            self._published_sheets.clear()

    def close(self) -> None:
        self._cancel.set()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            deadline = time.monotonic() + 2.0
            while self._active_leases and time.monotonic() < deadline:
                self._lease_cond.wait(timeout=0.05)
            self._candidates.clear()
            self._committed.clear()
            self._published_sheets.clear()
            for tok in self._tokens:
                try:
                    self._budget.release(tok)
                except Exception:
                    pass
            self._tokens.clear()


class StubCoreDictSession:
    """CORE `lib.rs`-compatible dict/8-tuple session wrapper (with `publish()`)."""

    def __init__(self, source: dict[str, Any], policy: dict[str, Any], budget: Any, cancel: Any) -> None:
        self._source_dict = dict(source)
        self._policy_dict = dict(policy)
        self._budget = budget
        self._cancel = cancel
        self._lock = threading.RLock()
        self._closed = False
        self._invalidated = False
        self._candidates: dict[str, dict[str, Any]] = {}
        self._committed: dict[str, dict[str, Any]] = {}
        self._published_revision: int | None = None
        self._published_sheets: dict[str, dict[str, Any]] = {}
        self._styles: list[str] = list(policy.get("styles") or ())

    def _check_ready(self, stage: str) -> None:
        if self._closed or self._cancel.is_set():
            raise NativeError("CANCELLED", stage, "cancelled")
        if self._invalidated:
            raise NativeError("CHANGED", stage, "invalidated")

    def scan(self, sheet_id: str, chunks: Iterator[bytes], request: dict[str, Any]) -> dict[str, Any]:
        self._check_ready("scan")
        _ = str(request["job_id"])
        buf = bytearray()
        for chunk in chunks:
            self._check_ready("scan")
            if not isinstance(chunk, (bytes, bytearray)) or len(chunk) == 0:
                raise NativeError("INVALID", "scan", "invalid_chunk")
            if len(chunk) > MAX_CHUNK_BYTES:
                raise NativeError("LIMIT", "scan", "chunk_limit")
            buf.extend(chunk)
        root = _parse_xml_strict(bytes(buf), "scan", max_depth=self._policy_dict.get("limits", {}).get("xml_depth"))
        if _local(root.tag) != "worksheet":
            raise NativeError("INVALID", "scan", "xml_root")

        tok = self._budget.reserve("memory", max(64, len(buf)))
        protected = False
        hidden_rows = False
        hidden_cols: list[tuple[int, int]] = []
        merges: list[tuple[int, int, int, int]] = []
        raw_cells: list[tuple[int, int, str, Any, str | None, str | None, str, Any]] = []
        nodes = 0
        last_row = 0
        shared_refs = 0
        try:
            for el in root.iter():
                nodes += 1
                tag = _local(el.tag)
                if tag == "sheetProtection" and el.get("sheet", "1") not in ("0", "false"):
                    protected = True
                elif tag == "col" and el.get("hidden") in ("1", "true"):
                    c_min = int(el.get("min", "0") or 0)
                    c_max = int(el.get("max", str(c_min)) or c_min)
                    if c_min > 0 and c_max >= c_min:
                        hidden_cols.append((c_min, c_max))
                elif tag == "mergeCell" and el.get("ref") and len(merges) < 2048:
                    a, _, b = (el.get("ref") or "").partition(":")
                    p1 = _parse_cell_ref(a.replace("$", ""))
                    p2 = _parse_cell_ref((b or a).replace("$", ""))
                    if p1 and p2:
                        merges.append((p1[0], p1[1], p2[0], p2[1]))

            sheet_data = next((c for c in root if _local(c.tag) == "sheetData"), None)
            if sheet_data is not None:
                for row_el in sheet_data:
                    if _local(row_el.tag) != "row":
                        continue
                    r_attr = row_el.get("r")
                    r_num = int(r_attr) if r_attr and r_attr.isdigit() else (last_row + 1)
                    last_row = r_num
                    row_hidden = row_el.get("hidden") in ("1", "true")
                    if row_hidden:
                        hidden_rows = True
                        continue
                    last_col = 0
                    for c_el in row_el:
                        if _local(c_el.tag) != "c":
                            continue
                        parsed_rc = _parse_cell_ref(c_el.get("r", "").replace("$", ""))
                        c_row, c_col = parsed_rc if parsed_rc is not None else (r_num, last_col + 1)
                        last_col = c_col
                        if any(lo <= c_col <= hi for lo, hi in hidden_cols):
                            continue
                        t_attr = c_el.get("t", "n")
                        s_attr = c_el.get("s")
                        style_id = int(s_attr) if s_attr and s_attr.isdigit() else 0
                        f_el = next((ch for ch in c_el if _local(ch.tag) == "f"), None)
                        v_el = next((ch for ch in c_el if _local(ch.tag) == "v"), None)
                        is_el = next((ch for ch in c_el if _local(ch.tag) == "is"), None)
                        formula_txt = (f_el.text or "") if f_el is not None else None
                        f_info = (f_el.get("t"), f_el.get("si"), f_el.get("ref")) if (f_el is not None and (f_el.get("t") or f_el.get("si") or f_el.get("ref"))) else None
                        v_txt = v_el.text if v_el is not None else None
                        cache_state = ("cached" if v_el is not None else "missing") if formula_txt is not None else "none"
                        if t_attr == "s":
                            shared_refs += 1
                            idx_val = int(v_txt) if v_txt and v_txt.isdigit() else None
                            raw_cells.append((c_row, c_col, "__sst__", idx_val, v_txt, formula_txt, cache_state, f_info))
                        elif t_attr == "b":
                            raw_cells.append((c_row, c_col, "boolean", v_txt in ("1", "true", "TRUE"), v_txt, formula_txt, cache_state, f_info))
                        elif t_attr == "e":
                            raw_cells.append((c_row, c_col, "error", v_txt or "#VALUE!", v_txt, formula_txt, cache_state, f_info))
                        elif t_attr == "inlineStr":
                            txt = "".join(t.text or "" for t in is_el.iter() if _local(t.tag) == "t") if is_el is not None else ""
                            raw_cells.append((c_row, c_col, "text", txt, None, formula_txt, cache_state, f_info))
                        elif t_attr == "str":
                            raw_cells.append((c_row, c_col, "text", v_txt or "", None, formula_txt, cache_state, f_info))
                        elif v_txt is None:
                            raw_cells.append((c_row, c_col, "blank", None, None, formula_txt, cache_state, f_info))
                        else:
                            n_kind = self._styles[style_id] if 0 <= style_id < len(self._styles) else "number"
                            raw_cells.append((c_row, c_col, n_kind, v_txt, v_txt, formula_txt, cache_state, f_info))

            is_perm = sheet_id in set(self._policy_dict.get("permitted_sheets") or ()) and not protected
            cand_id = f"cand-{uuid.uuid4().hex[:12]}"
            cand = {
                "candidate_id": cand_id,
                "sheet_id": sheet_id,
                "state": "permitted" if is_perm else "restricted",
                "rows": 0 if not is_perm else last_row,
                "cells": len(raw_cells) if is_perm else 0,
                "nodes": nodes,
                "hidden_rows": hidden_rows if is_perm else False,
                "hidden_columns": tuple(hidden_cols) if is_perm else (),
                "merges": tuple(merges) if is_perm else (),
                "shared_refs": shared_refs if is_perm else 0,
                "warnings": (),
            }
            self._candidates[cand_id] = {"cand": cand, "cells": raw_cells if is_perm else [], "token": tok}
            return cand
        except Exception:
            self._budget.release(tok)
            raise

    def commit(self, candidate: dict[str, Any], permit: dict[str, Any]) -> None:
        self._check_ready("commit")
        cid = candidate["candidate_id"]
        if permit.get("candidate_id") != cid or cid not in self._candidates:
            raise NativeError("STALE", "commit", "unknown_candidate")
        self._committed[candidate["sheet_id"]] = self._candidates[cid]

    def publish(self, shared_strings: Iterator[bytes] | None, request: dict[str, Any]) -> dict[str, Any]:
        self._check_ready("publish")
        _ = str(request["job_id"])
        sst: list[str] = []
        if shared_strings is not None:
            buf = bytearray()
            for chunk in shared_strings:
                self._check_ready("publish")
                buf.extend(chunk)
            if buf:
                root = _parse_xml_strict(bytes(buf), "publish")
                for si in root:
                    if _local(si.tag) == "si":
                        sst.append("".join(el.text or "" for el in si.iter() if _local(el.tag) == "t"))

        sheets_out: dict[str, dict[str, Any]] = {}
        total_nodes = 0
        total_cells = 0
        for sid, item in self._committed.items():
            cand = item["cand"]
            total_nodes += int(cand["nodes"])
            if cand["state"] == "restricted":
                self._published_sheets[sid] = {"state": "restricted", "cells": []}
                sheets_out[sid] = {"state": "restricted", "rows": 0, "cells": 0}
                continue
            resolved = []
            for row, col, kind, val, lex, form, cache, info in item["cells"]:
                if kind == "__sst__":
                    idx = val if isinstance(val, int) else None
                    txt = sst[idx] if (idx is not None and 0 <= idx < len(sst)) else None
                    resolved.append((row, col, "text" if txt is not None else "unavailable", txt, lex, form, cache, info))
                else:
                    resolved.append((row, col, kind, val, lex, form, cache, info))
            self._published_sheets[sid] = {"state": "permitted", "cells": resolved}
            sheets_out[sid] = {"state": "permitted", "rows": cand["rows"], "cells": len(resolved)}
            total_cells += len(resolved)

        self._published_revision = 1
        return {
            "revision": 1,
            "sheets": sheets_out,
            "inventory": "complete",
            "shared_strings": "resolved" if sst else "none",
            "nodes": total_nodes,
            "cells_inspected": total_cells,
        }

    def read(self, revision: int, operation: str, scope: str, request: dict[str, Any]) -> dict[str, Any]:
        self._check_ready("read")
        if operation != "observations":
            raise NativeError("UNSUPPORTED", "read", "operation")
        if self._published_revision != revision:
            raise NativeError("STALE", "read", "revision")
        entry = self._published_sheets.get(scope)
        if entry is None:
            raise NativeError("POLICY", "read", "scope")
        if entry["state"] == "restricted":
            raise NativeError("POLICY", "read", "restricted")
        cells = entry["cells"]
        cursor = request.get("cursor")
        start = int(cursor.decode("ascii")) if cursor else 0
        limit = max(1, int(request.get("batch_limit", 10_000)))
        batch = cells[start : start + limit]
        next_cur = str(start + limit).encode("ascii") if (start + limit) < len(cells) else None
        return {
            "job_id": request["job_id"],
            "generation": request["generation"],
            "revision": revision,
            "scope": scope,
            "coverage": "exact",
            "inspected": len(batch),
            "eligible": len(cells),
            "truncation": "batch_limit" if next_cur is not None else None,
            "warnings": (),
            "data": tuple(batch),
            "next_cursor": next_cur,
        }

    def invalidate(self) -> None:
        self._invalidated = True
        self._published_revision = None
        self._published_sheets.clear()

    def close(self) -> None:
        self._cancel.set()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for item in self._candidates.values():
                self._budget.release(item["token"])
            self._candidates.clear()
            self._committed.clear()
            self._published_sheets.clear()


def begin(
    source: Source | dict[str, Any],
    policy: Policy | dict[str, Any],
    budget: Any,
    cancel: Any,
    *,
    features: tuple[str, ...] = (),
) -> StubSession | StubCoreDictSession:
    if isinstance(source, dict) and isinstance(policy, dict):
        digest = source.get("digest")
        if not isinstance(digest, (bytes, bytearray)) or len(digest) != 32:
            raise NativeError("INVALID", "begin", "bad_digest")
        if cancel.is_set():
            raise NativeError("CANCELLED", "begin", "cancelled")
        return StubCoreDictSession(source, policy, budget, cancel)
    if not isinstance(source.digest, (bytes, bytearray)) or len(source.digest) != 32:
        raise NativeError("INVALID", "begin", "bad_digest")
    if source.size < 0 or not callable(source.provider):
        raise NativeError("INVALID", "begin", "bad_source")
    if cancel.is_set():
        raise NativeError("CANCELLED", "begin", "cancelled")
    return StubSession(source, policy, budget, cancel, features=features)
