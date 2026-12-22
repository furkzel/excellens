"""Single UX boundary for CORE `excellens_native` integration and shared WorkbookSnapshot."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from xml.etree.ElementTree import Element
from decimal import Decimal, InvalidOperation
import os
import sys
import threading
from typing import Any

from src.extractor import (
    MAX_COL,
    MAX_ROW,
    NUMERIC,
    WorkbookReader,
    coord,
    decode_date_serial,
    hidden,
    integer,
    local,
    q,
)
from src.security import AuditError, Package

NATIVE_API_VERSION = 1
NATIVE_SCHEMA_VERSION = 1
APPROVED_NATIVE_BUILDS: dict[tuple[int, int], tuple[str, str]] = {
    (3, 13): ("4.0.0.dev4", "40516af3b888a726"),
    (3, 15): ("4.0.1", "01ab2ff5d10321c5"),
}
REQUIRED_NATIVE_FEATURES: tuple[str, ...] = ("scan", "commit", "styled_page", "fused_metadata", "discovery", "formula_page", "projection", "aggregate")
NATIVE_ENV_VAR = "EXCELLENS_NATIVE"
_DISABLED_ENV_VALUES = frozenset({"0", "false", "off", "no", "disable", "disabled"})
_DEFAULT_CHUNK_BYTES = 65_536
_DEFAULT_BATCH_LIMIT = 1024


def _cell_coord(row: int, col: int) -> str:
    n = col
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    return f"{''.join(reversed(chars))}{row}"


@dataclass(frozen=True, slots=True)
class NativeCapabilityStatus:
    """Pre-work capability probe result; never exposes paths or workbook values."""

    available: bool
    enabled: bool
    backend: str  # "native" | "python"
    reason: str
    engine_version: str = ""
    build_id: str = ""
    xml_engine: str = ""
    features: tuple[str, ...] = ()
    limits: dict[str, int] = field(default_factory=dict)


def probe_native_engine(*, native_enabled: bool = True) -> NativeCapabilityStatus:
    """Inspect whether `excellens_native` is enabled and ABI-compatible before starting work."""
    if not native_enabled:
        return NativeCapabilityStatus(
            available=False,
            enabled=False,
            backend="python",
            reason="disabled_by_config",
        )
    raw_env = (os.environ.get(NATIVE_ENV_VAR) or "").strip().casefold()
    if raw_env in _DISABLED_ENV_VALUES:
        return NativeCapabilityStatus(
            available=False,
            enabled=False,
            backend="python",
            reason="disabled_by_env",
        )
    try:
        import excellens_native  # type: ignore[import-not-found]
    except ImportError:
        return NativeCapabilityStatus(
            available=False,
            enabled=True,
            backend="python",
            reason="module_missing",
        )
    except Exception:
        return NativeCapabilityStatus(
            available=False,
            enabled=True,
            backend="python",
            reason="probe_failed",
        )

    try:
        caps = excellens_native.capabilities()
    except Exception:
        return NativeCapabilityStatus(
            available=False,
            enabled=True,
            backend="python",
            reason="probe_failed",
        )
    if not isinstance(caps, dict):
        return NativeCapabilityStatus(
            available=False,
            enabled=True,
            backend="python",
            reason="probe_failed",
        )

    api = caps.get("api")
    schema = caps.get("schema")
    raw_features = tuple(str(f) for f in (caps.get("features") or ()))
    raw_limits = caps.get("limits") or {}
    limits = {
        str(k): int(v)
        for k, v in raw_limits.items()
        if isinstance(v, int) and v > 0
    }
    engine_version = str(caps.get("engine_version") or "")
    build_id = str(caps.get("build_id") or "")
    xml_engine = str(caps.get("xml_engine") or "")

    if api != NATIVE_API_VERSION:
        return NativeCapabilityStatus(
            available=False,
            enabled=True,
            backend="python",
            reason="incompatible_api",
            engine_version=engine_version,
            build_id=build_id,
            xml_engine=xml_engine,
            features=raw_features,
            limits=limits,
        )
    if schema != NATIVE_SCHEMA_VERSION:
        return NativeCapabilityStatus(
            available=False,
            enabled=True,
            backend="python",
            reason="incompatible_schema",
            engine_version=engine_version,
            build_id=build_id,
            xml_engine=xml_engine,
            features=raw_features,
            limits=limits,
        )
    expected_build = APPROVED_NATIVE_BUILDS.get(sys.version_info[:2])
    if (not set(REQUIRED_NATIVE_FEATURES).issubset(raw_features) or
            expected_build is None or
            (engine_version, build_id) != expected_build):
        return NativeCapabilityStatus(
            available=False,
            enabled=True,
            backend="python",
            reason="incompatible_build_or_features",
            engine_version=engine_version,
            build_id=build_id,
            xml_engine=xml_engine,
            features=raw_features,
            limits=limits,
        )

    return NativeCapabilityStatus(
        available=True,
        enabled=True,
        backend="native",
        reason="ok",
        engine_version=engine_version,
        build_id=build_id,
        xml_engine=xml_engine,
        features=raw_features,
        limits=limits,
    )


class NativeBudgetBridge:
    """Thread-safe CORE budget bridge enforcing `ResourceManager` memory and worker caps."""

    def __init__(self, resources: Any, *, max_workers: int = 4) -> None:
        self._resources = resources
        self._max_workers = max(1, int(max_workers))
        self._lock = threading.Lock()
        self._next_token = 1
        self._tokens: dict[int, tuple[str, int]] = {}
        self._used_memory = 0
        self._used_workers = 0

    def reserve(self, kind: str, amount: int) -> int:
        if amount < 0:
            raise ValueError("budget reservation amount must be non-negative")
        with self._lock:
            if kind == "memory":
                self._resources.adjust_usage(kind, amount)
                self._used_memory += amount
            elif kind == "workers":
                if self._used_workers + amount > self._max_workers:
                    raise MemoryError("worker_limit")
                self._resources.adjust_usage(kind, amount)
                self._used_workers += amount
            else:
                raise ValueError(f"unsupported budget kind: {kind}")

            tok = self._next_token
            self._next_token += 1
            self._tokens[tok] = (kind, int(amount))
            return tok

    def release(self, token: int) -> None:
        with self._lock:
            entry = self._tokens.pop(token, None)
            if entry is None:
                return
            kind, amount = entry
            self._resources.adjust_usage(kind, -amount)
            if kind == "memory":
                self._used_memory = max(0, self._used_memory - amount)
            elif kind == "workers":
                self._used_workers = max(0, self._used_workers - amount)

    def active_memory_bytes(self) -> int:
        with self._lock:
            return self._used_memory

    def release_all(self) -> None:
        with self._lock:
            self._resources.adjust_usage("memory", -self._used_memory)
            self._resources.adjust_usage("workers", -self._used_workers)
            self._tokens.clear()
            self._used_memory = 0
            self._used_workers = 0


class SnapshotBudget:
    """Estimate retained rows and payloads in bounded increments, including during native ingestion."""

    def __init__(self, resources):
        self.resources = resources
        self.estimated = self.reserved = 0

    def charge(self, amount):
        self.estimated += amount
        if self.estimated > self.reserved:
            extra = ((self.estimated - self.reserved + 65535) // 65536) * 65536
            self.resources.adjust_usage("snapshot", extra)
            self.reserved += extra

    def cell(self, cell, first):
        payload = sum(len(x) for x in (cell.value, cell.raw_numeric, cell.formula) if isinstance(x, str))
        self.charge(320 + 4 * payload + (192 if first else 0))

    def close(self):
        self.resources.adjust_usage("snapshot", -self.reserved)
        self.reserved = 0


def map_native_error(exc: BaseException) -> AuditError:
    """Map `excellens_native.NativeError` fail-closed onto `AuditError` without downgrading."""
    if isinstance(exc, AuditError):
        return exc
    code = str(getattr(exc, "code", "") or "").upper()
    detail = str(getattr(exc, "detail", "") or "").casefold()

    if code == "CANCELLED":
        return AuditError("cancelled", 130)
    if code == "CHANGED":
        return AuditError("source_changed", 2)
    if code == "STALE":
        return AuditError("stale_snapshot", 2)
    if code == "POLICY" and detail == "xml_forbidden":
        return AuditError("xml_forbidden", 3)
    if code == "POLICY":
        return AuditError("native_policy_denied", 2)
    if code == "LIMIT":
        if "cell" in detail:
            return AuditError("cell_budget", 3)
        if "shared_string" in detail:
            return AuditError("shared_string_budget", 3)
        if "record" in detail:
            return AuditError("xml_record_limit", 3)
        if "xml" in detail:
            return AuditError("xml_limit", 3)
        if "budget" in detail or "memory" in detail:
            return AuditError("memory_limit", 3)
        return AuditError("native_limit", 3)
    if code == "INVALID":
        if "row_order" in detail:
            return AuditError("row_order", 2)
        if "cell_order" in detail:
            return AuditError("cell_order", 2)
        if "forbidden" in detail:
            return AuditError("xml_forbidden", 2)
        if "root" in detail:
            return AuditError("xml_root", 2)
        return AuditError("xml_invalid", 2)
    if code == "UNSUPPORTED":
        return AuditError("native_unsupported", 2)
    if code == "INTERNAL":
        return AuditError("native_internal", 4)
    return AuditError("native_internal", 4)


@dataclass(frozen=True, slots=True)
class SnapshotCell:
    """Normalized immutable visible cell shared across all UX workspaces."""

    row: int
    col: int
    kind: str
    value: Any
    raw_numeric: str | None
    formula: str | None
    formula_kind: str | None
    shared_index: str | None
    formula_range: str | None
    has_cached_value: bool
    style_id: int | None
    anchor: str | None = None


@dataclass(slots=True)
class SheetSnapshot:
    """Shared single-pass snapshot of one worksheet."""

    sheet_index: int
    sheet_alias: str
    sheet_name: str
    part: str | None
    accessible: bool
    restricted: bool
    hidden_rows: bool
    hidden_columns: tuple[tuple[int, int], ...]
    merges: tuple[tuple[int, int, int, int], ...]
    col_widths: dict[int, float]
    rows_by_num: dict[int, tuple[SnapshotCell, ...]]
    row_order: tuple[int, ...]
    max_row: int
    max_col: int
    cell_count: int
    warnings: tuple[str, ...] = ()
    native_rows: Callable | None = None

    def iter_rows(
        self,
        min_row: int = 1,
        max_row: int | None = None,
    ) -> Iterator[tuple[int, tuple[SnapshotCell, ...]]]:
        """Slice sorted populated rows within `[min_row, max_row]` in O(log R + K)."""
        if self.native_rows is not None:
            lo = max(1, min_row)
            hi = MAX_ROW if max_row is None else min(MAX_ROW, max_row)
            if lo <= hi:
                yield from self.native_rows(self.sheet_alias, lo, hi)
            return
        if not self.row_order:
            return
        hi = max_row if max_row is not None else MAX_ROW
        lo_idx = bisect_left(self.row_order, min_row)
        hi_idx = bisect_right(self.row_order, hi)
        for idx in range(lo_idx, hi_idx):
            r_num = self.row_order[idx]
            yield r_num, self.rows_by_num[r_num]


@dataclass(slots=True)
class WorkbookSnapshot:
    """Atomic immutable revision of an opened workbook shared across all consumers."""

    revision: int
    session_id: str
    source_digest: bytes
    backend: str
    backend_reason: str
    engine_version: str
    sheets_by_name: dict[str, SheetSnapshot]
    sheets_by_alias: dict[str, SheetSnapshot]
    total_cells: int
    total_nodes: int
    shared_strings_status: str
    warnings: tuple[str, ...] = ()
    _native_session: Any = None
    _budget_bridge: NativeBudgetBridge | None = None
    _closed: bool = False

    def get_sheet(self, sheet_name: str | None) -> SheetSnapshot | None:
        if not sheet_name:
            return None
        return self.sheets_by_name.get(sheet_name)

    def invalidate(self) -> None:
        ns = self._native_session
        if ns is not None and not self._closed:
            try:
                ns.invalidate()
            except Exception:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        ns = self._native_session
        self._native_session = None
        if ns is not None:
            try:
                ns.close()
            except Exception:
                pass
        # In-flight leases keep their own reservations until the final reader drops them.
        self._budget_bridge = None


def _decode_native_observation(
    row_tuple: tuple[Any, ...],
    *,
    date1904: bool,
    style_id: int | None = None,
    plain=None,
) -> Any:
    """Convert one 8-tuple from `excellens_native.Session.read('observations')` into `SnapshotCell`."""
    row, col, raw_kind, raw_val, lexeme, formula, cache_state, info = row_tuple
    row_i = int(row)
    col_i = int(col)
    kind_s = str(raw_kind or "blank")
    value: Any = raw_val
    raw_num: str | None = str(lexeme) if lexeme is not None else None

    if kind_s == "date_serial":
        num_txt = raw_num if raw_num is not None else (str(raw_val) if raw_val is not None else "")
        try:
            dec = Decimal(num_txt)
            kind_s, value = decode_date_serial(date1904, dec)
        except (InvalidOperation, ValueError, OverflowError):
            kind_s, value = "unsupported", None
    elif kind_s == "iso_date":
        if isinstance(raw_val, str):
            try:
                kind_s, value = "date", datetime.fromisoformat(raw_val)
            except ValueError:
                kind_s, value = "unsupported", None
        else:
            kind_s, value = "unsupported", None
    elif kind_s in ("number", "percent", "currency", "identifier_format", "unknown"):
        if raw_num is not None and len(raw_num) <= 128 and NUMERIC.fullmatch(raw_num):
            try:
                dec = Decimal(raw_num)
                if dec.is_finite() and abs(dec.adjusted()) <= 308:
                    value = dec
                else:
                    kind_s, value = "unsupported", None
            except InvalidOperation:
                kind_s, value = "unsupported", None
        else:
            kind_s, value = "unsupported", None

    if plain is not None and formula is None:
        return plain(row_i, col_i, kind_s, value, raw_num, style_id)
    f_txt = str(formula) if formula is not None else None
    has_cache = (cache_state == "cached") if f_txt is not None else True

    f_kind: str | None = None
    shared_idx: str | None = None
    f_range: str | None = None
    anchor = None
    if f_txt is not None:
        f_kind = "normal"
        if isinstance(info, tuple) and len(info) == 4:
            raw_t, raw_si, raw_ref, _anchor = info
            if _anchor and _anchor[3]:
                anchor = _anchor[0]
            if raw_t:
                f_kind = str(raw_t)
            if raw_si is not None:
                shared_idx = str(raw_si)
            if raw_ref:
                f_range = str(raw_ref)

    return SnapshotCell(
        row=row_i,
        col=col_i,
        kind=kind_s,
        value=value,
        raw_numeric=raw_num,
        formula=f_txt,
        formula_kind=f_kind,
        shared_index=shared_idx,
        formula_range=f_range,
        has_cached_value=has_cache,
        style_id=style_id,
        anchor=anchor,
    )


class NativeRows:
    """Use row bounds in the native index. Only one page and one in-progress row are retained."""

    def __init__(self, session, revision, generation, date1904, limit, resources):
        self.session = session
        self.revision = revision
        self.generation = generation
        self.date1904 = date1904
        self.limit = limit
        self.resources = resources

    def discover(self, alias, steps, styles, progress):
        from .session import format_cell_display, classify_value_state

        from functools import lru_cache

        @lru_cache(maxsize=256)
        def convert(kind, text, sample):
            raw = None if kind == "iso_date" else text
            cell = _decode_native_observation((1, 1, kind, text, raw, None, "none", None),
                                              date1904=self.date1904)
            state = classify_value_state(cell.kind, cell.value, raw, None, True)
            return (state != "conversion_failed", state == "numeric_zero",
                    format_cell_display(cell.kind, cell.value, raw) if sample else "")

        try:
            return self.summary("discovery", alias, steps=steps, style_ids=set(styles),
                                convert=convert, progress=progress)
        finally:
            convert.cache_clear()

    def summary(self, operation, alias, **params):
        request = dict(job_id=f"{operation}:{alias}", generation=self.generation, revision=self.revision,
                       batch_limit=1, cursor=None, **params)
        try:
            lease = self.session.read(self.revision, operation, alias, request)
            try:
                result = lease.result
                if (result.coverage != "exact" or result.scope != alias or result.revision != self.revision
                        or result.generation != self.generation or result.job_id != request["job_id"]):
                    raise AuditError("stale_snapshot", 2)
                return result.data
            finally:
                lease.release()
        except AuditError:
            raise
        except Exception as exc:
            raise map_native_error(exc) from exc

    def __call__(self, alias, lo, hi, *, columns=None, formulas=False, reverse=None, plain=None):
        scope = alias if formulas else f"{alias}!{lo}:{hi}"
        operation = "formula_page" if formulas else "styled_page"
        if reverse:
            target, r, c = reverse
            scope += f"?{target}!{_cell_coord(r, c)}:{hi}"
        if columns:
            operation = "projection"
            scope += f"!{columns[0]}:{columns[1]}"
        request = dict(job_id=f"page:{scope}", generation=self.generation, revision=self.revision,
                       batch_limit=self.limit, cursor=None)
        row = []
        held = SnapshotBudget(self.resources)
        try:
            while True:
                lease = self.session.read(self.revision, operation, scope, request)
                try:
                    result = lease.result
                    if (result.coverage != "exact" or result.scope != scope or result.revision != self.revision
                            or result.generation != self.generation or result.job_id != request["job_id"]):
                        raise AuditError("stale_snapshot", 2)
                    for raw in result.data:
                        if formulas:
                            raw, ordinal, direct = raw
                            if ordinal > hi:
                                return
                            cell = _decode_native_observation(raw[:8], date1904=self.date1904, style_id=raw[8])
                            yield cell, ordinal, direct
                            continue
                        if raw[2] == "blank" and raw[5] is None:
                            continue
                        if row and row[0].row != raw[0]:
                            yield row[0].row, tuple(row)
                            row.clear()
                            held.estimated = 0
                        cell = _decode_native_observation(raw[:8], date1904=self.date1904, style_id=raw[8], plain=plain)
                        if plain and raw[5] is None:
                            held.charge(384 + 4 * len(cell.display) + (192 if not row else 0))
                        else:
                            held.cell(cell, not row)
                        row.append(cell)
                    request["cursor"] = result.next_cursor
                    del result
                finally:
                    lease.release()
                    del lease
                if request["cursor"] is None:
                    break
            if row:
                yield row[0].row, tuple(row)
        except AuditError:
            raise
        except Exception as exc:
            raise map_native_error(exc) from exc
        finally:
            held.close()


class CheckedStreams:
    """Serialize ZIP access and accounting only. Expat runs outside this lock."""

    def __init__(self, package, cancel, chunk_size, parts, callback, shared):
        self.package = package
        self.cancel = cancel
        self.chunk_size = chunk_size
        self.lock = threading.Lock()
        self.callback = callback
        self.total = sum(package.members[p].file_size for p in parts)
        self.shared = shared
        self.done = self.reported = 0
        self.failure = None  # The engine reports a failed provider only as a generic error.

    def __call__(self, part):
        if not self.shared or part != self.shared:
            raise AuditError("native_policy_denied", 2)
        return self.chunks(part, "sharedStrings")

    def chunks(self, part, label):
        try:
            yield from self._chunks(part, label)
        except (OSError, AuditError) as exc:
            if self.failure is None:
                self.failure = exc
            raise

    def _chunks(self, part, label):
        with self.lock:
            context = self.package.open(part)
            stream = context.__enter__()
        try:
            while True:
                if self.cancel.is_set():
                    raise AuditError("cancelled", 130)
                with self.lock:
                    block = stream.read(self.chunk_size)
                if not block:
                    break
                yield block
                # The parser requested more input, so the previous block was consumed.
                with self.lock:
                    self.done += len(block)
                    if self.callback and self.done < self.total and self.done - self.reported >= 1024**2:
                        self.reported = self.done
                        self.callback(self.done, self.total, label)
        finally:
            with self.lock:
                context.__exit__(None, None, None)


def build_native_snapshot(
    package: Package,
    reader: WorkbookReader,
    *,
    source_digest: bytes,
    session_id: str,
    session_gen: int,
    resources: Any,
    capability: NativeCapabilityStatus,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> WorkbookSnapshot:
    """Ingest all permitted worksheets in a single pass via CORE `excellens_native`."""
    import excellens_native  # type: ignore[import-not-found]

    eff_cancel = cancel_event if cancel_event is not None else threading.Event()
    limits = package.limits
    cap_limits = capability.limits
    chunk_bytes = min(_DEFAULT_CHUNK_BYTES, cap_limits.get("chunk_bytes", _DEFAULT_CHUNK_BYTES))
    batch_limit = min(_DEFAULT_BATCH_LIMIT, cap_limits.get("batch_limit", _DEFAULT_BATCH_LIMIT))

    if not hasattr(reader, "pending_parts"):
        reader.pending_parts = set()
    if not hasattr(reader, "sheet_rules"):
        reader.sheet_rules = {}

    permitted_sheets: list[tuple[int, Any]] = []
    for idx, sh in enumerate(reader.sheets):
        is_vis_ws = (
            not reader.workbook_protected
            and sh.visibility == "visible"
            and sh.kind == "worksheet"
            and not sh.protected
            and sh.part is not None
            and reader.parts.get(sh.part) == "worksheets"
        )
        if is_vis_ws:
            permitted_sheets.append((idx, sh))
        else:
            if sh.visibility == "visible" and sh.kind == "worksheet" and sh.part and reader.parts.get(sh.part) != "worksheets":
                sh.protected = True

    parts = reader.linked("sharedStrings", "shared_strings") if permitted_sheets else []
    if len(parts) > 1:
        raise AuditError("relationship_id", 2)
    sst = parts[0] if parts else None
    remaining = limits.xml_nodes - package.nodes

    workers = min(2, os.cpu_count() or 1, max(1, len(permitted_sheets)))
    streams = CheckedStreams(package, eff_cancel, chunk_bytes,
                             [sh.part for _, sh in permitted_sheets] + ([sst] if sst else []),
                             progress_cb, sst)
    source = {
        "provider": streams,
        "session_id": session_id,
        "digest": bytes(source_digest),
    }
    policy = {
        "revision": 1,
        "permitted_sheets": [sh.alias for _, sh in permitted_sheets],
        "sheet_names": {sh.alias: sh.name for sh in reader.sheets},
        "shared_strings_part": sst,
        "limits": {
            "xml_depth": int(limits.xml_depth),
            "xml_nodes": remaining,
            "max_scans": workers,
            "regions": limits.regions,
            "xml_names": int(limits.xml_names),
            "record_nodes": int(limits.record_nodes),
            "record_chars": int(limits.record_chars),
            "cells": int(limits.cells),
            "strings_bytes": int(limits.strings_bytes),
        },
        "allow_visible_shared_strings": reader.policy.allow_visible_shared_strings,
        "styles": tuple(reader.styles),
    }

    budget = NativeBudgetBridge(resources, max_workers=2)
    native_sess: Any = None
    try:
        native_sess = excellens_native.begin(source, policy, budget, eff_cancel)

        def scan(sh):
            chunks = streams.chunks(sh.part, sh.name)
            try:
                return native_sess.scan(sh.alias, chunks, {"job_id": f"{session_id}:scan:{sh.alias}"})
            finally:
                chunks.close()

        # At most two submitted scans. Commit after every scan has returned so that
        # final publication cannot race another worker or its resource release.
        candidates = {}
        pending = iter(sh for _, sh in permitted_sheets)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ExcelLensScan") as pool:
            running = {}
            while True:
                while len(running) < workers and not eff_cancel.is_set():
                    sh = next(pending, None)
                    if sh is None:
                        break
                    running[pool.submit(scan, sh)] = sh
                if not running:
                    break
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in done:
                    sh = running.pop(future)
                    try:
                        cand = future.result()
                    except Exception:
                        # Stop sibling scans before joining the pool. This leaves the
                        # caller's cancellation token untouched and preserves the error.
                        native_sess.close()
                        raise
                    if cand.sheet_id != sh.alias or cand.state not in ("permitted", "restricted"):
                        raise AuditError("native_internal", 4)
                    candidates[sh.alias] = cand
        if eff_cancel.is_set():
            raise AuditError("cancelled", 130)

        rev = None
        for _, sh in permitted_sheets:
            cand = candidates[sh.alias]
            rev = native_sess.commit(cand, dict(candidate_id=cand.candidate_id, session_id=session_id,
                                               digest=bytes(source_digest), policy_revision=1, scope=[sh.alias]))
        if not permitted_sheets:
            rev = native_sess.publish()
        if rev is None:
            raise AuditError("native_internal", 4)
        package.nodes += native_sess.nodes()
        if package.nodes > limits.xml_nodes:
            raise AuditError("xml_limit", 3)
        if progress_cb:
            progress_cb(max(1, streams.total), max(1, streams.total), "snapshot")
        pages = NativeRows(native_sess, rev, session_gen, reader.date1904, batch_limit, resources)
        sheets_by_name = {}
        sheets_by_alias = {}
        warnings = set()
        total_cells = 0
        for idx, sh in enumerate(reader.sheets):
            cand = candidates.get(sh.alias)
            accessible = cand is not None and cand.state == "permitted" and reader.accessible(sh)
            notes = tuple(cand.warnings) if cand else ()
            warnings.update(notes)
            reader.result.partial.update(w for w in notes if w != "merge_limit")
            widths = {}
            if accessible:
                sh.hidden_rows = cand.hidden_rows
                sh.hidden_columns = list(cand.hidden_columns)
                sh.merges = list(cand.merges)
                sh.merge_limit = "merge_limit" in notes
                sh.table_ids = cand.tables
                sh.dimension = cand.dimension
                if not sh.dimension and cand.max_row and cand.max_col:
                    sh.dimension = f"A1:{_cell_coord(cand.max_row, cand.max_col)}"
                widths = cand.widths
                reader.sheet_rules[sh.part] = [
                    ((tag,), Element(tag, {"sqref": ref, "type": typ})) for tag, ref, typ in cand.rules
                ]
                package.snapshot_budget.charge(512 + 96*len(widths) + 160*len(sh.merges)
                    + 128*len(sh.hidden_columns) + 1500*len(reader.sheet_rules[sh.part])
                    + 600*len(sh.table_ids) + 4*len(sh.dimension or ""))
                total_cells += cand.populated
            elif cand is not None:
                sh.protected = True
            snap = SheetSnapshot(
                sheet_index=idx, sheet_alias=sh.alias, sheet_name=sh.name, part=sh.part,
                accessible=accessible, restricted=not accessible, hidden_rows=sh.hidden_rows,
                hidden_columns=tuple(sh.hidden_columns), merges=tuple(sh.merges), col_widths=widths,
                rows_by_num={}, row_order=(), max_row=cand.max_row if accessible else 0,
                max_col=cand.max_col if accessible else 0, cell_count=cand.populated if accessible else 0,
                warnings=notes, native_rows=pages if accessible else None,
            )
            sheets_by_name[sh.name] = sheets_by_alias[sh.alias] = snap
        if not reader.workbook_protected:
            reader.load_names()  # scope names only after late protection is final
        return WorkbookSnapshot(
            revision=rev, session_id=session_id, source_digest=bytes(source_digest), backend="native",
            backend_reason=capability.reason, engine_version=capability.engine_version,
            sheets_by_name=sheets_by_name, sheets_by_alias=sheets_by_alias, total_cells=total_cells,
            total_nodes=package.nodes, shared_strings_status="scoped" if sst else "none",
            warnings=tuple(sorted(warnings)), _native_session=native_sess, _budget_bridge=budget,
        )
    except Exception as exc:
        if native_sess is not None:
            native_sess.close()
        if isinstance(streams.failure, OSError) or getattr(streams.failure, "code", "") == "source_changed":
            raise streams.failure from None
        if isinstance(exc, AuditError):
            raise
        mapped = map_native_error(exc)
        if mapped.code == "memory_limit":
            mapped.details = resources.last_refusal
        raise mapped from exc
    finally:
        # Publication exhausts the provider. Never retain the package, callback or UI via Rust.
        streams.callback = streams.package = streams.failure = None


def build_python_snapshot(
    package: Package,
    reader: WorkbookReader,
    *,
    source_digest: bytes,
    session_id: str,
    reason: str,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> WorkbookSnapshot:
    """Single-pass Python fallback snapshot builder used ONLY when native is disabled or unavailable pre-work."""
    sheets_by_name: dict[str, SheetSnapshot] = {}
    sheets_by_alias: dict[str, SheetSnapshot] = {}
    total_cells = 0

    accessible_sheets = [(idx, sh) for idx, sh in enumerate(reader.sheets) if reader.accessible(sh) and sh.part]
    acc_total = max(1, len(accessible_sheets))
    acc_done = 0

    for idx, sh in enumerate(reader.sheets):
        if cancel_event is not None and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        if not reader.accessible(sh) or not sh.part:
            snap = SheetSnapshot(
                sheet_index=idx,
                sheet_alias=sh.alias,
                sheet_name=sh.name,
                part=sh.part,
                accessible=False,
                restricted=True,
                hidden_rows=False,
                hidden_columns=(),
                merges=(),
                col_widths={},
                rows_by_num={},
                row_order=(),
                max_row=0,
                max_col=0,
                cell_count=0,
            )
            sheets_by_name[sh.name] = snap
            sheets_by_alias[sh.alias] = snap
            continue

        if progress_cb is not None:
            progress_cb(acc_done, acc_total, sh.name)
        acc_done += 1

        hidden_cols = {c for lo, hi in sh.hidden_columns for c in range(lo, hi + 1)}
        rows_by_num: dict[int, tuple[SnapshotCell, ...]] = {}
        row_order: list[int] = []
        col_widths: dict[int, float] = {}
        max_row = 0
        max_col = 0
        cell_count = 0
        last_row_seen = 0
        tags_by_ns: dict[str, tuple[str, str, str, str]] = {}

        for path_nodes, elem in reader.spreadsheet(
            sh.part,
            "worksheet",
            retain=("sheetData/row",),
            track=("cols/col",),
            conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
        ):
            if cancel_event is not None and cancel_event.is_set():
                raise AuditError("cancelled", 130)
            if local(path_nodes[-1]) == "col":
                c_min = integer(elem.get("min"), 1, MAX_COL)
                c_max = integer(elem.get("max"), 1, MAX_COL)
                raw_w = elem.get("width")
                if c_min is not None and c_max is not None and raw_w is not None:
                    try:
                        w_val = max(2.0, min(60.0, float(raw_w)))
                        for ci in range(c_min, min(c_max, c_min + 64) + 1):
                            col_widths[ci] = w_val
                    except ValueError:
                        pass
                continue

            row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row_seen + 1
            if row_num is None or not last_row_seen < row_num <= MAX_ROW:
                raise AuditError("row_order", 2)
            last_row_seen = row_num
            if hidden(elem.attrib):
                continue

            ns = path_nodes[-1][1:].split("}", 1)[0]
            tags = tags_by_ns.get(ns)
            if tags is None:
                tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
                tags_by_ns[ns] = tags
            c_tag, f_tag, v_tag, is_tag = tags

            row_cells: list[SnapshotCell] = []
            prev_col = 0
            for child in elem:
                if child.tag != c_tag:
                    continue
                loc = coord(child.get("r")) if "r" in child.attrib else (row_num, prev_col + 1)
                if not loc or loc[0] != row_num or not prev_col < loc[1] <= MAX_COL:
                    raise AuditError("cell_order", 2)
                reader.budget_cells += 1
                if reader.budget_cells > package.limits.cells:
                    raise AuditError("cell_budget", 3)
                prev_col = loc[1]
                if prev_col in hidden_cols:
                    continue

                style_id = integer(child.get("s"))
                c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
                has_formula = c_obj.formula is not None
                if c_obj.kind == "blank" and not has_formula:
                    continue
                has_cache = bool(c_obj.cached) if has_formula else True
                package.snapshot_budget.cell(c_obj, not row_cells)
                row_cells.append(
                    SnapshotCell(
                        row=row_num,
                        col=prev_col,
                        kind=c_obj.kind,
                        value=c_obj.value,
                        raw_numeric=c_obj.raw_numeric,
                        formula=str(c_obj.formula) if has_formula else None,
                        formula_kind=c_obj.formula_kind if has_formula else None,
                        shared_index=c_obj.shared_index if has_formula else None,
                        formula_range=c_obj.formula_range if has_formula else None,
                        has_cached_value=has_cache,
                        style_id=style_id,
                    )
                )
                if row_num > max_row:
                    max_row = row_num
                if prev_col > max_col:
                    max_col = prev_col
                cell_count += 1

            if row_cells:
                rows_by_num[row_num] = tuple(row_cells)
                row_order.append(row_num)

        total_cells += cell_count
        snap = SheetSnapshot(
            sheet_index=idx,
            sheet_alias=sh.alias,
            sheet_name=sh.name,
            part=sh.part,
            accessible=True,
            restricted=False,
            hidden_rows=bool(sh.hidden_rows),
            hidden_columns=tuple(sh.hidden_columns),
            merges=tuple(sh.merges),
            col_widths=col_widths,
            rows_by_num=rows_by_num,
            row_order=tuple(row_order),
            max_row=max_row,
            max_col=max_col,
            cell_count=cell_count,
        )
        sheets_by_name[sh.name] = snap
        sheets_by_alias[sh.alias] = snap

    return WorkbookSnapshot(
        revision=1,
        session_id=session_id,
        source_digest=bytes(source_digest),
        backend="python",
        backend_reason=reason,
        engine_version="python-fallback",
        sheets_by_name=sheets_by_name,
        sheets_by_alias=sheets_by_alias,
        total_cells=total_cells,
        total_nodes=int(package.nodes),
        shared_strings_status="resolved" if reader.strings.available else "restricted",
        warnings=(),
        _native_session=None,
        _budget_bridge=None,
    )
