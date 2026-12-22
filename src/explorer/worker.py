"""Session-backed background QThread worker orchestration with generation IDs, lane coalescing, and non-blocking disposal."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from contextlib import contextmanager
import gc
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .diagnostics import classify_runtime_error, resolve_workbook_path
from .discovery import search_reverse_dependents
from .export import ExtractionTarget, export_selected_data, export_working_view
from .i18n import tr
from .models import (
    LineageGraph,
    RegionInfo,
    SearchHit,
    SheetPage,
    SheetSummary,
    WorkbookIntelligence,
    WorkbookOverview,
)
from .native_adapter import probe_native_engine
from .resources import ResourceConfig, ResourceManager
from .scanner import discover_workbook_session
from .search import search_workbook
from src.storage import explain, is_network
from .session import DEFAULT_PAGE_SIZE, WorkbookSession
from .working_view import WorkingViewState, collect_distinct_values, evaluate_working_view

_PREVIOUS_WAIT_S = 30.0
_LANES = ("primary", "page", "preview", "distinct", "search", "analytics", "relations", "validation", "sql", "export", "source")


@dataclass(slots=True)
class WorkbookReadyBundle:
    """Atomic ready payload bundling all prepared workspace data on a common snapshot revision."""

    session: WorkbookSession
    overview: WorkbookOverview
    intelligence: WorkbookIntelligence
    initial_sheet: SheetSummary | None
    initial_page: SheetPage | None
    initial_profile: tuple[Any, Any] | None
    initial_relations: Any | None
    eligible_datasets: tuple[dict[str, Any], ...]
    revision: int
    backend: str
    backend_reason: str


class _WorkerTask(QObject):
    """Runs one unit of ExcelLens background work strictly inside its assigned QThread."""

    stage_changed = Signal(int, int, str)
    loading_progress = Signal(int, int, object)
    workbook_ready = Signal(int, int, object)
    input_resolved = Signal(int, int, object, object, object)
    pending_names = Signal(int, int, object)
    session_ready = Signal(int, int, object, object)
    sheet_page_ready = Signal(int, int, object)
    working_view_ready = Signal(int, int, object)
    distinct_values_ready = Signal(int, int, object)
    sheet_discovered = Signal(int, int, object)
    insights_ready = Signal(int, int, object)
    intelligence_updated = Signal(int, int, object)
    lineage_ready = Signal(int, int, object)
    search_batch = Signal(int, int, object)
    search_finished = Signal(int, int, object)
    profile_ready = Signal(int, int, object)
    multivariate_ready = Signal(int, int, object)
    relations_ready = Signal(int, int, object)
    transform_ready = Signal(int, int, object)
    sql_result_ready = Signal(int, int, object)
    extract_progress = Signal(int, int, str)
    extract_finished = Signal(int, int, str)
    export_result_ready = Signal(int, int, object)
    op_timing = Signal(str, float, bool)
    error_occurred = Signal(int, int, str, object)
    finished = Signal(int, int)

    def __init__(
        self,
        session_gen: int,
        job_id: int,
        lane: str,
        op_name: str,
        cancel_event: threading.Event,
        lang: str,
        runner: Callable[["_WorkerTask"], None],
    ) -> None:
        super().__init__()
        self.session_gen = session_gen
        self.job_id = job_id
        self.lane = lane
        self.op_name = op_name
        self.cancel_event = cancel_event
        self.lang = lang
        self._runner = runner
        self.viewport_ready = threading.Event()

    @Slot()
    def execute(self) -> None:
        t0 = time.monotonic()
        off_gui = threading.current_thread() is not threading.main_thread()
        try:
            self._runner(self)
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(
                    self.session_gen,
                    self.job_id,
                    self.lane,
                    classify_runtime_error(exc, self.lang),
                )
        finally:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            self.op_timing.emit(self.op_name, elapsed_ms, off_gui)
            self.finished.emit(self.session_gen, self.job_id)


class ExplorerController(QObject):
    """Coordinates async WorkbookSession, lane coalescing, generation versioning, and diagnostics."""

    stage_changed = Signal(str)
    loading_progress = Signal(object)
    workbook_ready = Signal(object)
    open_terminal = Signal(str)  # success, error, cancelled
    input_resolved = Signal(object, object, object)  # path, size, error
    pending_names = Signal(object)
    stage1_ready = Signal(object)
    coverage_ready = Signal(object)
    sheet_page_ready = Signal(object)
    working_view_ready = Signal(object)
    distinct_values_ready = Signal(object)
    sheet_discovered = Signal(object)
    insights_ready = Signal(object)
    intelligence_updated = Signal(object)
    lineage_ready = Signal(object)
    search_batch = Signal(object)
    search_finished = Signal(object)
    profile_ready = Signal(object)
    multivariate_ready = Signal(object)
    relations_ready = Signal(object)
    relation_status = Signal(str)
    transform_ready = Signal(object)
    sql_result_ready = Signal(object)
    extract_progress = Signal(str)
    extract_finished = Signal(str)
    export_result_ready = Signal(object)
    error_occurred = Signal(object)
    busy_changed = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.resources = ResourceManager()
        self.session: WorkbookSession | None = None
        self._opening_job = None
        self._resolving_job = None
        self.relation_owner = self._relation_inputs = None
        self._session_gen = 0
        self._job_seq = 0
        self._lane_latest: dict[str, int] = {lane: 0 for lane in _LANES}
        self._active_jobs: dict[int, tuple[QThread, _WorkerTask, threading.Event, str, int]] = {}
        self._live_threads: set[QThread] = set()
        from .job_queue import Admission
        self._admission = Admission(_LANES)
        self._pending = set()
        # Counted UI-priority hold: interactive jobs and UI-critical work (theme switch) set it; background
        # analysis pauses at its checkpoints while it is held, so the GUI thread is not starved of the GIL.
        self._yield_event = threading.Event()
        self._priority_lock = threading.Lock()
        self._priority_holders = 0
        self._last_page_request: tuple[str, int, bool, str] | None = None

        # Lightweight performance diagnostics (zero workbook values or personal paths)
        self._current_stage = "idle"
        self._last_op_name = "none"
        self._last_op_duration_ms = 0.0
        self._off_gui_verified = True
        self._cancelled_count = 0

    def update_resource_config(self, config: ResourceConfig) -> None:
        self.resources.reconfigure(config)

    def get_diagnostics_snapshot(self) -> dict[str, Any]:
        """Return safe local performance and resource diagnostics without workbook values or personal paths."""
        stats = self.resources.summary_stats()
        active_lanes: dict[str, int] = {}
        for _, _, _, lane, _ in self._active_jobs.values():
            active_lanes[lane] = active_lanes.get(lane, 0) + 1

        coverage_summary = "none"
        if self.session is not None and self.session.overview is not None:
            sheets = self.session.overview.sheets
            acc = [s for s in sheets if s.accessible]
            exact_cnt = sum(1 for s in acc if s.coverage == "exact")
            part_cnt = sum(1 for s in acc if s.coverage in ("leading_region", "partial"))
            rest_cnt = len(sheets) - len(acc)
            coverage_summary = f"exact={exact_cnt}, partial={part_cnt}, restricted={rest_cnt}"

        backend_name = self.session.backend_name if self.session is not None else "none"
        backend_reason = self.session.backend_reason if self.session is not None else "no_session"
        engine_version = self.session.engine_version if self.session is not None else ""
        snapshot_revision = self.session.snapshot_revision if self.session is not None else 0

        return {
            "session_gen": self._session_gen,
            "current_stage": self._current_stage,
            "backend_name": backend_name,
            "backend_reason": backend_reason,
            "engine_version": engine_version,
            "snapshot_revision": snapshot_revision,
            "active_tasks": len(self._active_jobs),
            "active_lanes": active_lanes,
            "last_op_name": self._last_op_name,
            "last_op_duration_ms": round(self._last_op_duration_ms, 1),
            "cancelled_count": self._cancelled_count,
            "off_gui_verified": self._off_gui_verified,
            "coverage_summary": coverage_summary,
            "source_io": self.session.io_stats.snapshot() if self.session is not None else {},
            **stats,
        }

    def close_session(self) -> WorkbookSession | None:
        self.cancel_all()
        old = self.session
        self.session = None
        self.relation_owner = self._relation_inputs = None
        self._last_page_request = None
        if old is not None:
            old.request_close()
        return old

    def _finish_open(self, state):
        if self._opening_job is not None:
            self._opening_job = None
            self.open_terminal.emit(state)

    def cancel_all(self) -> None:
        self._session_gen += 1
        self._job_seq += 1
        for lane in _LANES:
            self._lane_latest[lane] = self._job_seq
        self._yield_event.clear()
        if self._active_jobs:
            self._cancelled_count += len(self._active_jobs)
        for _, _, ev, _, _ in list(self._active_jobs.values()):
            ev.set()
        self._resolving_job = None
        self._drop_cancelled()
        self._finish_open("cancelled")
        self._current_stage = "stage_cancelled"
        self.busy_changed.emit(False)

    def _acquire_priority(self) -> None:
        with self._priority_lock:
            self._priority_holders += 1
            self._yield_event.set()

    def _release_priority(self) -> None:
        with self._priority_lock:
            self._priority_holders = max(0, self._priority_holders - 1)
            if not self._priority_holders:
                self._yield_event.clear()

    @contextmanager
    def ui_priority(self):
        """Hold background analysis at its next checkpoint while UI-critical work runs on the GUI thread."""
        self._acquire_priority()
        try:
            yield
        finally:
            self._release_priority()

    def cancel_lane(self, lane: str) -> None:
        self._job_seq += 1
        self._lane_latest[lane] = self._job_seq
        for _, _, ev, job_lane, _ in list(self._active_jobs.values()):
            if job_lane == lane:
                if not ev.is_set():
                    self._cancelled_count += 1
                ev.set()

        if lane == "primary":
            self._finish_open("cancelled")
        self._drop_cancelled()

    def _drop_cancelled(self):
        for jid in tuple(self._pending):
            thread, task, ev, _, _ = self._active_jobs[jid]
            if ev.is_set():
                self._pending.remove(jid)
                self._admission.discard(jid)
                del self._active_jobs[jid]
                self._abandon_resolve(jid)
                task.deleteLater()
                thread.deleteLater()

    def _abandon_resolve(self, jid):
        """A superseded or silent probe still ends the loading screen exactly once."""
        if self._resolving_job == jid:
            self._resolving_job = None
            self.input_resolved.emit(None, None, None)

    def _admit(self):
        self._drop_cancelled()
        for jid in self._admission.admit():
            self._pending.remove(jid)
            thread, task, *_ = self._active_jobs[jid]
            task.moveToThread(thread)
            self._live_threads.add(thread)
            thread.start()

    def cancel_search(self) -> None:
        self.cancel_lane("search")

    def cancel_distinct(self) -> None:
        self.cancel_lane("distinct")

    def shutdown(self) -> None:
        old = self.close_session()
        deadline = time.monotonic() + 1.5
        for thread in list(self._live_threads):
            thread.quit()
        for thread in list(self._live_threads):
            rem_ms = max(50, int((deadline - time.monotonic()) * 1000))
            if not thread.wait(rem_ms):
                break
        if old is not None:
            old.wait_disposed(timeout=0.5)
        self._active_jobs.clear()
        self._live_threads.clear()
        self.resources.close()

    def _spawn(
        self,
        lang: str,
        lane: str,
        op_name: str,
        runner: Callable[[_WorkerTask], None],
        *,
        yield_for_interactive: bool = False,
    ) -> tuple[int, int, threading.Event]:
        self._job_seq += 1
        jid = self._job_seq
        gen = self._session_gen

        if lane == "primary":
            self._finish_open("cancelled")
            if op_name == "open_and_discover":
                self._opening_job = (gen, jid)
            for _, _, old_ev, _, _ in list(self._active_jobs.values()):
                old_ev.set()
            for l_name in _LANES:
                self._lane_latest[l_name] = jid
        else:
            for old_id, (_, _, old_ev, old_lane, _) in list(self._active_jobs.items()):
                if old_lane == lane and old_id < jid:
                    old_ev.set()
            self._lane_latest[lane] = jid

        ev = threading.Event()
        thread = QThread(self)

        def _wrapped(task: _WorkerTask) -> None:
            if yield_for_interactive:
                self._acquire_priority()
            try:
                runner(task)
            finally:
                if yield_for_interactive:
                    self._release_priority()

        task = _WorkerTask(gen, jid, lane, op_name, ev, lang, _wrapped)
        task.stage_changed.connect(self._on_stage)
        task.loading_progress.connect(self._on_loading_progress)
        task.workbook_ready.connect(self._on_workbook_ready)
        task.input_resolved.connect(self._on_input_resolved)
        task.pending_names.connect(self._on_pending_names)
        task.session_ready.connect(self._on_session_ready)
        task.sheet_page_ready.connect(self._on_page)
        task.working_view_ready.connect(self._on_working_view)
        task.distinct_values_ready.connect(self._on_distinct_ready)
        task.sheet_discovered.connect(self._on_sheet)
        task.insights_ready.connect(self._on_insights)
        task.intelligence_updated.connect(self._on_intel_updated)
        task.lineage_ready.connect(self._on_lineage_ready)
        task.search_batch.connect(self._on_search_batch)
        task.search_finished.connect(self._on_search_finished)
        task.profile_ready.connect(self._on_profile_ready)
        task.multivariate_ready.connect(self._on_multivariate_ready)
        task.relations_ready.connect(self._on_relations_ready)
        task.transform_ready.connect(self._on_transform_ready)
        task.sql_result_ready.connect(self._on_sql_result_ready)
        task.extract_progress.connect(self._on_extract_progress)
        task.extract_finished.connect(self._on_extract_finished)
        task.export_result_ready.connect(self._on_export_result_ready)
        task.op_timing.connect(self._on_op_timing)
        task.error_occurred.connect(self._on_error)
        task.finished.connect(self._on_finished)
        task.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread: self._live_threads.discard(t))
        thread.finished.connect(task.deleteLater)
        thread.finished.connect(thread.deleteLater)

        # Connect thread.started strictly to @Slot() on QObject moved to thread
        thread.started.connect(task.execute)

        self._active_jobs[jid] = (thread, task, ev, lane, gen)
        self._drop_cancelled()
        self._pending.add(jid)
        self._admission.submit(jid, lane, op_name)
        self._admit()
        self.busy_changed.emit(True)
        return gen, jid, ev

    def resolve_input(self, raw: object, lang: str) -> None:
        """Probe a network selection off the GUI thread. The open session stays untouched."""
        def _run(task: _WorkerTask) -> None:
            size = None
            try:
                path, err = resolve_workbook_path(raw, lang=lang)
                if path is not None:
                    size = path.stat().st_size
            except Exception as exc:
                path, err = None, classify_runtime_error(exc, lang)
            if not task.cancel_event.is_set():
                task.input_resolved.emit(task.session_gen, task.job_id, path, size, err)

        self._resolving_job = None
        _, jid, _ = self._spawn(lang, "source", "resolve_input", _run)
        self._resolving_job = jid
        self._report_queued(jid, lang)

    def _report_queued(self, jid: int, lang: str) -> None:
        if jid in self._pending:
            self.loading_progress.emit({
                "stage_id": "verify", "stage_index": 0, "stage_total": 6, "percent": 0,
                "detail": tr(lang, "loading_io_queued"),
            })

    def verify_source_async(self, lang: str) -> None:
        """Check a network source without a blocking stat on the GUI thread."""
        sess = self.session
        if sess is not None and not sess.closed and self._resolving_job is None:
            self._spawn(lang, "source", "verify_source", lambda task: sess.verify_source_unchanged())

    def open_workbook(
        self,
        path: Path,
        lang: str,
        priority_sheet: str | None = None,
        *,
        native_enabled: bool = True,
    ) -> None:
        previous = self.close_session() is not None
        self._current_stage = "stage_opening"
        self.stage_changed.emit("stage_opening")

        cap_preview = probe_native_engine(native_enabled=native_enabled)

        def _emit_prog(
            task: _WorkerTask,
            stage_id: str,
            stage_index: int,
            percent: int,
            detail: str = "",
            *,
            backend: str = cap_preview.backend,
            backend_reason: str = cap_preview.reason,
            sheet_done: int = 0,
            sheet_total: int = 0,
            io: bool = False,
        ) -> None:
            if task.cancel_event.is_set():
                return
            task.loading_progress.emit(
                task.session_gen,
                task.job_id,
                {
                    "stage_id": stage_id,
                    "stage_index": stage_index,
                    "stage_total": 6,
                    "percent": max(0, min(100, int(percent))),
                    "detail": detail,
                    "backend": backend,
                    "backend_reason": backend_reason,
                    "sheet_done": sheet_done,
                    "sheet_total": sheet_total,
                    "io": io and is_network(path),
                },
            )

        def _run(task: _WorkerTask) -> None:
            sess: WorkbookSession | None = None
            handed_off = finalizing = False
            try:
                task.stage_changed.emit(task.session_gen, task.job_id, "loading_stage_verify")
                began = time.monotonic()
                self._settle_previous(
                    task, previous, lambda: _emit_prog(task, "verify", 0, 1, tr(lang, "loading_io_previous")))
                settled = time.monotonic() - began
                if task.cancel_event.is_set():
                    return

                last_scan_pct = -1

                def _session_progress(st_id: str, cur: int, tot: int, det: str) -> None:
                    nonlocal last_scan_pct
                    frac = cur / max(1, tot)
                    sizes = {"done": f"{cur / 2**20:.1f}", "total": f"{tot / 2**20:.1f}"}
                    if st_id == "open":
                        _emit_prog(task, "verify", 0, 2, tr(lang, "loading_io_open"), io=True)
                    elif st_id == "read":
                        _emit_prog(task, "verify", 0, 2 + int(frac * 6), tr(lang, "loading_io_read", **sizes), io=True)
                    elif st_id == "zip":
                        _emit_prog(task, "verify", 0, 9, tr(lang, "loading_io_zip"), io=True)
                    elif st_id == "final":
                        text = tr(lang, "loading_io_final", **sizes)
                        if finalizing:
                            _emit_prog(task, "finalize", 5, 96 + int(frac * 3), text, io=True,
                                       backend=sess.backend_name, backend_reason=sess.backend_reason)
                        else:
                            _emit_prog(task, "scan", 2, 48, text, io=True)
                    elif st_id == "authorize":
                        task.stage_changed.emit(task.session_gen, task.job_id, "loading_stage_authorize")
                        _emit_prog(task, "authorize", 1, 10 + int(frac * 10), det or path.name)
                    elif st_id == "scan":
                        native = cap_preview.available
                        pct = 20 + int(frac * (27 if native else 30))
                        if last_scan_pct < 0:
                            task.stage_changed.emit(task.session_gen, task.job_id, "loading_stage_scan")
                        if native:
                            if cur == tot:
                                det = "Anlık görüntü hazır" if lang == "tr" else "Snapshot published"
                            if pct == last_scan_pct:
                                return
                            if tot > 1:
                                det = f"{det}   {cur / 2**20:.1f} / {tot / 2**20:.1f} MiB"
                        last_scan_pct = pct
                        _emit_prog(task, "scan", 2, pct, det, sheet_done=cur if not native else 0,
                                   sheet_total=tot if not native else 0)
                    elif st_id == "publish":
                        _emit_prog(task, "scan", 2, 48, det)

                sess = WorkbookSession(
                    path,
                    lang=lang,
                    resource_manager=self.resources,
                    priority_sheet=priority_sheet,
                    adaptive=False,
                    native_enabled=native_enabled,
                    progress_cb=_session_progress,
                    session_gen=task.session_gen,
                    cancel_event=task.cancel_event,
                    defer_final_digest=True,
                )
                stages = sess.io_stats.stages
                stages["previous_workbook"] = settled
                overview = sess.overview
                if overview is None or task.cancel_event.is_set():
                    return

                # Stage 4: Complete structure, X-Ray maps, formulas & dependencies from shared snapshot
                task.stage_changed.emit(task.session_gen, task.job_id, "loading_stage_analyze")
                _emit_prog(
                    task,
                    "analyze",
                    3,
                    50,
                    path.name,
                    backend=sess.backend_name,
                    backend_reason=sess.backend_reason,
                    sheet_done=0,
                    sheet_total=0,
                )

                def _analyze_progress(done: int, tot: int, sname: str) -> None:
                    pct = 50 + int((done / max(1, tot)) * 25)
                    unit = "hücre" if lang == "tr" else "cells"
                    _emit_prog(task, "analyze", 3, pct, f"{sname}   {done:,} / {tot:,} {unit}",
                               backend=sess.backend_name, backend_reason=sess.backend_reason)

                intel = discover_workbook_session(
                    sess,
                    scan_level="unified",
                    cancel_event=task.cancel_event,
                    yield_event=self._yield_event,
                    cell_progress=_analyze_progress,
                    isolated=False,
                )
                stages["analysis"] = time.monotonic() - began - sum(stages.values())
                # The snapshot now serves every reader, so return the source buffer to the budget.
                sess.release_source_buffer()
                if task.cancel_event.is_set():
                    return

                first_accessible = sess.initial_sheet()
                initial_page: SheetPage | None = None
                if first_accessible is not None:
                    initial_page = sess.read_sheet_page(
                        first_accessible,
                        page_index=0,
                        page_size=DEFAULT_PAGE_SIZE,
                        include_formulas=True,
                        cancel_event=task.cancel_event,
                    )
                if task.cancel_event.is_set():
                    return

                # Stage 5: Prepare Data Studio schemas, initial profile & relationship analysis
                task.stage_changed.emit(task.session_gen, task.job_id, "loading_stage_studio")
                _emit_prog(
                    task,
                    "studio",
                    4,
                    78,
                    first_accessible.name if first_accessible else "",
                    backend=sess.backend_name,
                    backend_reason=sess.backend_reason,
                )

                eligible_list: list[dict[str, Any]] = []
                for sh in overview.sheets:
                    if not sh.accessible:
                        continue
                    if sh.regions:
                        for reg in sh.regions:
                            if reg.row_count >= 1 and reg.col_count >= 1:
                                eligible_list.append(
                                    {
                                        "sheet_name": sh.name,
                                        "region_id": reg.region_id,
                                        "region_name": reg.name,
                                        "cell_range": reg.cell_range,
                                        "row_count": reg.row_count,
                                        "col_count": reg.col_count,
                                        "region_kind": reg.region_kind,
                                        "headers": reg.headers,
                                    }
                                )
                    elif sh.observed_rows >= 2 and sh.observed_cols >= 1:
                        eligible_list.append(
                            {
                                "sheet_name": sh.name,
                                "region_id": "__sheet__",
                                "region_name": sh.name,
                                "cell_range": sh.declared_dimension or "Full sheet",
                                "row_count": sh.observed_rows,
                                "col_count": sh.observed_cols,
                                "region_kind": "worksheet",
                                "headers": tuple(cp.header for cp in sh.columns),
                            }
                        )

                # These are bounded initial previews. Preserve exact on-demand requests.
                # Reserve room for the profile, relation rows and their token maps.
                preview_bytes = min(sess.resources.available_bytes(), 96 << 20)
                initial_profile: tuple[Any, Any] | None = None
                if first_accessible is not None and not task.cancel_event.is_set():
                    from .interpretation import default_projection_for_region, project_region
                    from .statistics import profile_dataset

                    def_reg = first_accessible.regions[0] if first_accessible.regions else None
                    def_proj = default_projection_for_region(def_reg) if def_reg is not None else "typed_table"
                    if def_proj == "canonical_coordinates" and def_reg and def_reg.headers:
                        def_proj = "typed_table"
                    profile_width = def_reg.col_count if def_reg else first_accessible.observed_cols
                    profile_rows = min(25_000, preview_bytes // (3 * 512 * max(1, profile_width)))
                    try:
                        if profile_rows < 2:
                            raise MemoryError("profile allowance")
                        ds = project_region(
                            sess,
                            first_accessible,
                            region=def_reg,
                            projection_mode=def_proj,
                            row_budget=profile_rows,
                            header_row_override=None,
                            intelligence=intel,
                            cancel_event=task.cancel_event,
                        )
                        if not task.cancel_event.is_set():
                            rep = profile_dataset(
                                ds,
                                role_overrides=sess.semantic_role_overrides,
                                cancel_event=task.cancel_event,
                            )
                            initial_profile = (ds, rep)
                    except Exception as exc:
                        if task.cancel_event.is_set() or getattr(exc, "code", "") in ("cancelled", "source_changed"):
                            raise
                        initial_profile = None

                if task.cancel_event.is_set():
                    return

                _emit_prog(
                    task,
                    "studio",
                    4,
                    86,
                    path.name,
                    backend=sess.backend_name,
                    backend_reason=sess.backend_reason,
                )
                initial_relations = None
                if overview.visible_sheets > 0 and not task.cancel_event.is_set():
                    from .relational import discover_relations

                    target_width = sum(item["col_count"] for item in eligible_list)
                    relation_rows = min(25_000, min(preview_bytes, sess.resources.available_bytes()) // (2 * 640 * max(1, target_width)))
                    try:
                        if relation_rows < 2:
                            raise MemoryError("relations allowance")
                        initial_relations = discover_relations(
                            sess,
                            overview,
                            target_regions=None,
                            row_budget=relation_rows,
                            cancel_event=task.cancel_event,
                        )
                    except Exception as exc:
                        if task.cancel_event.is_set() or getattr(exc, "code", "") in ("cancelled", "source_changed"):
                            raise
                        initial_relations = None

                if task.cancel_event.is_set():
                    return

                # Stage 6: Verify source integrity & finalize atomic ready bundle
                task.stage_changed.emit(task.session_gen, task.job_id, "loading_stage_finalize")
                _emit_prog(
                    task,
                    "finalize",
                    5,
                    96,
                    path.name,
                    backend=sess.backend_name,
                    backend_reason=sess.backend_reason,
                )
                stages["first_views"] = time.monotonic() - began - sum(stages.values())
                finalizing = True
                sess.verify_source_unchanged(force=True)
                sess.verify_digest(task.cancel_event)
                sess.verify_source_unchanged(force=True)
                gaps = []
                if first_accessible and initial_profile is None:
                    gaps.append("Initial profile unavailable.")
                if overview.visible_sheets and initial_relations is None:
                    gaps.append("Initial relations unavailable.")
                if sess.reader.result.partial or (sess.snapshot and sess.snapshot.warnings):
                    gaps.append("Workbook metadata or observations have warnings.")
                if gaps:
                    intel.coverage_status = "partial"
                    intel.coverage_note += " " + " ".join(gaps)
                overview.stage = "ready" if intel.coverage_status == "exact" else "partial"
                if initial_profile and initial_profile[0].scope_truncated:
                    intel.coverage_note += f" Initial profile covers {len(initial_profile[0].rows):,} rows."
                if initial_relations:
                    intel.coverage_note += " " + initial_relations.coverage_note
                overview.coverage_note = intel.coverage_note

                bundle = WorkbookReadyBundle(
                    session=sess,
                    overview=overview,
                    intelligence=intel,
                    initial_sheet=first_accessible,
                    initial_page=initial_page,
                    initial_profile=initial_profile,
                    initial_relations=initial_relations,
                    eligible_datasets=tuple(eligible_list),
                    revision=sess.snapshot_revision,
                    backend=sess.backend_name,
                    backend_reason=sess.backend_reason,
                )
                _emit_prog(
                    task,
                    "finalize",
                    5,
                    100,
                    path.name,
                    backend=sess.backend_name,
                    backend_reason=sess.backend_reason,
                )
                if not task.cancel_event.is_set():
                    handed_off = True
                    task.workbook_ready.emit(task.session_gen, task.job_id, bundle)
                    task.stage_changed.emit(
                        task.session_gen,
                        task.job_id,
                        "stage_ready" if intel.coverage_status == "exact" else "stage_partial",
                    )
            except OSError as exc:
                raise explain(exc, path)
            finally:
                if sess is not None and not handed_off:
                    sess.request_close()

        try:
            _, jid, _ = self._spawn(lang, "primary", "open_and_discover", _run)
            self._report_queued(jid, lang)
        except Exception as exc:
            self._finish_open("error")
            self.error_occurred.emit(classify_runtime_error(exc, lang))

    def _settle_previous(self, task, previous, notify) -> None:
        """Let a closing workbook return its memory before this one resolves its budget.

        The wait is bounded. A workbook that is still closing stays counted in the budget.
        """
        deadline = time.monotonic() + _PREVIOUS_WAIT_S
        if self.resources.closing_sessions():
            notify()
        while self.resources.closing_sessions() and time.monotonic() < deadline:
            if task.cancel_event.wait(0.01):
                return
        if previous:
            gc.collect()
        self.resources.refresh()

    def validate_pending(self, lang, name):
        session = self.session
        if session is None or session.closed:
            return
        self.cancel_lane("primary")

        def run(task):
            updated = session.complete_validation(
                cancel_event=task.cancel_event,
                yield_event=self._yield_event,
                requested=None if name == "*" else name,
            )
            if not task.cancel_event.is_set():
                task.session_ready.emit(task.session_gen, task.job_id, session, updated)

        self._spawn(lang, "validation", "validate_pending", run)

    def load_sheet_page(
        self,
        path: Path,
        overview: WorkbookOverview,
        sheet: SheetSummary,
        page_index: int,
        include_formulas: bool,
        region: RegionInfo | None,
        lang: str,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        try:
            cached = None  # A network source is verified on the worker, which also reuses cached pages.
            if not self.session.remote:
                self.session.verify_source_unchanged()
                cached = self.session.get_cached_page(sheet.name, max(0, page_index), include_formulas, region)
        except Exception as exc:
            self.error_occurred.emit(classify_runtime_error(exc, lang))
            return
        if cached is not None:
            self.cancel_lane("page")
            self._last_page_request = None
            self._job_seq += 1
            self._lane_latest["page"] = self._job_seq
            self.sheet_page_ready.emit(cached)
            self.stage_changed.emit("stage_ready")
            return

        req_sig = (sheet.name, page_index, include_formulas, repr(region))
        if req_sig == self._last_page_request and any(
            lane == "page" for _, _, _, lane, _ in self._active_jobs.values()
        ):
            return
        self._last_page_request = req_sig

        sess = self.session

        def _run(task: _WorkerTask) -> None:
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_page")
            page = sess.read_sheet_page(
                sheet,
                page_index=page_index,
                page_size=DEFAULT_PAGE_SIZE,
                include_formulas=include_formulas,
                region=region,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                task.sheet_page_ready.emit(task.session_gen, task.job_id, page)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "page", "load_sheet_page", _run, yield_for_interactive=True)

    def load_working_view(
        self,
        sheet: SheetSummary,
        state: WorkingViewState,
        page_index: int,
        include_formulas: bool,
        lang: str,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session

        from copy import deepcopy
        state = deepcopy(state)
        signature = (sheet.name, page_index, include_formulas, "working:" + repr(state))
        page_key = ("working", id(sess), sess.snapshot_revision, sheet.coverage, signature)
        cached = None
        if not sess.remote:
            try:
                sess.verify_source_unchanged()
            except Exception as exc:
                self.error_occurred.emit(classify_runtime_error(exc, lang))
                return
            cached = sess.resources.page_cache.get(page_key)
        if cached is not None:
            self.cancel_lane("page")
            self._last_page_request = None
            self.working_view_ready.emit(cached)
            return
        if signature == self._last_page_request and self._lane_latest["page"] in self._active_jobs:
            return
        self._last_page_request = signature

        def _run(task: _WorkerTask) -> None:
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_page")
            if sess.remote:
                sess.verify_source_unchanged()
                known = sess.resources.page_cache.get(page_key)
                if known is not None:
                    if not task.cancel_event.is_set():
                        task.working_view_ready.emit(task.session_gen, task.job_id, known)
                        task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")
                    return
            res = evaluate_working_view(
                sess,
                sheet,
                state,
                page_index=page_index,
                page_size=DEFAULT_PAGE_SIZE,
                include_formulas=include_formulas,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                size = 4096 + 384 * sum(len(row) for row in res.page.rows)
                sess.resources.page_cache.put(page_key, res, size)
                task.working_view_ready.emit(task.session_gen, task.job_id, res)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "page", "evaluate_working_view", _run, yield_for_interactive=True)

    def request_distinct_values(
        self,
        sheet: SheetSummary,
        col_index: int,
        region: RegionInfo | None,
        lang: str,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session
        if not sess.remote:
            try:
                sess.verify_source_unchanged()
            except Exception as exc:
                self.error_occurred.emit(classify_runtime_error(exc, lang))
                return
            cached = sess.resources.observation_cache.get(
                ("distinct", sheet.name, col_index, (id(sess), repr(region)), 25_000)
            )
            if cached is not None:
                self.distinct_values_ready.emit(cached)
                return

        def _run(task: _WorkerTask) -> None:
            sample = collect_distinct_values(
                sess,
                sheet,
                col_index,
                region=region,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                task.distinct_values_ready.emit(task.session_gen, task.job_id, sample)

        self._spawn(lang, "distinct", "collect_distinct_values", _run, yield_for_interactive=True)

    def export_current_working_view(
        self,
        overview: WorkbookOverview,
        sheet: SheetSummary,
        state: WorkingViewState,
        fmt: str,
        destination: Path,
        lang: str,
        *,
        include_source_row: bool = True,
        allow_overwrite: bool = False,
        escape_csv_formulas: bool = True,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session

        def _run(task: _WorkerTask) -> None:
            sess.verify_digest(task.cancel_event)
            out_path = export_working_view(
                sess,
                overview,
                sheet,
                state,
                fmt,
                destination,
                include_source_row=include_source_row,
                allow_overwrite=allow_overwrite,
                escape_csv_formulas=escape_csv_formulas,
                cancel_event=task.cancel_event,
                progress_cb=lambda msg: task.extract_progress.emit(task.session_gen, task.job_id, msg),
            )
            if not task.cancel_event.is_set():
                task.extract_finished.emit(task.session_gen, task.job_id, str(out_path))

        self._spawn(lang, "export", "export_working_view", _run)

    def deep_inspect_sheet(
        self,
        path: Path,
        overview: WorkbookOverview,
        intelligence: WorkbookIntelligence | None,
        sheet_name: str | None,
        lang: str,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session

        def _run(task: _WorkerTask) -> None:
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_deep_inspect")
            intel = discover_workbook_session(
                sess,
                scan_level="deep",
                target_sheet_name=sheet_name,
                cancel_event=task.cancel_event,
                isolated=True, on_sheet_discovered=lambda sh: task.sheet_discovered.emit(task.session_gen, task.job_id, sh)
                if not task.cancel_event.is_set()
                else None,
            )
            if not task.cancel_event.is_set() and sess.overview is not None:
                task.intelligence_updated.emit(task.session_gen, task.job_id, intel)
                task.stage_changed.emit(
                    task.session_gen,
                    task.job_id,
                    "stage_ready" if intel.coverage_status == "exact" else "stage_partial",
                )

        self._spawn(lang, "analytics", "deep_inspect", _run)

    def run_search(
        self,
        intelligence: WorkbookIntelligence | None,
        query: str,
        scope: str,
        active_sheet: str | None,
        categories: set[str] | None,
        lang: str,
    ) -> None:
        if self.session is None or self.session.closed:
            self.search_finished.emit([])
            return
        sess = self.session

        def _run(task: _WorkerTask) -> None:
            results = search_workbook(
                sess,
                intelligence,
                query,
                scope=scope,
                active_sheet=active_sheet,
                categories=categories,
                cancel_event=task.cancel_event,
                on_batch=lambda batch: task.search_batch.emit(task.session_gen, task.job_id, batch)
                if not task.cancel_event.is_set()
                else None,
            )
            if not task.cancel_event.is_set():
                task.search_finished.emit(task.session_gen, task.job_id, results)

        self._spawn(lang, "search", "search_workbook", _run, yield_for_interactive=True)

    def run_reverse_lineage(
        self,
        path: Path,
        overview: WorkbookOverview,
        intelligence: WorkbookIntelligence,
        target_sheet: str,
        target_row: int,
        target_col: int,
        lang: str,
    ) -> None:
        sess = self.session

        def _run(task: _WorkerTask) -> None:
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_reverse_lineage")
            lineage = search_reverse_dependents(
                path,
                overview,
                intelligence,
                target_sheet,
                target_row,
                target_col,
                cancel_event=task.cancel_event,
                session=sess,
            )
            if not task.cancel_event.is_set():
                task.lineage_ready.emit(task.session_gen, task.job_id, lineage)
                task.stage_changed.emit(
                    task.session_gen,
                    task.job_id,
                    "stage_partial" if overview.stage == "partial" else "stage_ready",
                )

        self._spawn(lang, "analytics", "reverse_lineage", _run)

    def extract_data(
        self,
        path: Path,
        overview: WorkbookOverview,
        targets: list[ExtractionTarget],
        fmt: str,
        destination: Path,
        lang: str,
        *,
        allow_overwrite: bool = False,
        escape_csv_formulas: bool = True,
    ) -> None:
        def _run(task: _WorkerTask) -> None:
            if self.session is not None:
                self.session.verify_digest(task.cancel_event)
            out_path = export_selected_data(
                path,
                overview,
                targets,
                fmt,
                destination,
                allow_overwrite=allow_overwrite,
                escape_csv_formulas=escape_csv_formulas,
                cancel_event=task.cancel_event,
                progress_cb=lambda msg: task.extract_progress.emit(task.session_gen, task.job_id, msg),
            )
            if not task.cancel_event.is_set():
                task.extract_finished.emit(task.session_gen, task.job_id, str(out_path))

        self._spawn(lang, "export", "extract_data", _run)

    # --- P04 Data Studio asynchronous workflows ---

    def run_statistical_profile(
        self,
        sheet: SheetSummary,
        region: RegionInfo | None,
        projection_mode: str | None,
        header_row: int | None,
        intelligence: WorkbookIntelligence | None,
        lang: str,
        committed=None,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session

        def _run(task: _WorkerTask) -> None:
            from .interpretation import project_region
            from .statistics import profile_dataset

            task.stage_changed.emit(task.session_gen, task.job_id, "stage_profiling")
            if committed and (committed[0].steps or committed[1]):
                from .transforms import plan_dataset
                ds = plan_dataset(sess, sheet, *committed, task.cancel_event)
            else:
                ds = project_region(
                    sess,
                    sheet,
                    region=region,
                    projection_mode=projection_mode,
                    header_row_override=header_row,
                    intelligence=intelligence,
                    cancel_event=task.cancel_event,
                )
            if task.cancel_event.is_set():
                return
            report = profile_dataset(
                ds,
                role_overrides=sess.semantic_role_overrides,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                task.profile_ready.emit(task.session_gen, task.job_id, (ds, report))
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "analytics", "statistical_profile", _run, yield_for_interactive=True)

    def run_multivariate_analysis(
        self,
        dataset: Any,
        profile: Any,
        lang: str,
    ) -> None:
        def _run(task: _WorkerTask) -> None:
            from .statistics import compute_multivariate

            task.stage_changed.emit(task.session_gen, task.job_id, "stage_profiling")
            mv = compute_multivariate(dataset, profile, cancel_event=task.cancel_event)
            if not task.cancel_event.is_set():
                task.multivariate_ready.emit(task.session_gen, task.job_id, mv)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "analytics", "multivariate_analysis", _run)

    def run_relational_discovery(
        self,
        overview: WorkbookOverview,
        target_regions: list[tuple[SheetSummary, RegionInfo | None]] | None,
        lang: str,
        committed=None,
        exact=False,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session
        from copy import deepcopy
        targets = None if target_regions is None else [(s, deepcopy(r)) for s, r in target_regions]
        from .relational import relation_identity
        committed = deepcopy(committed)
        key = relation_identity(sess, overview, targets, committed, exact)
        if self.relation_owner == key and self._lane_latest["relations"] in self._active_jobs:
            return
        cached = sess.relation_reports.get(key)
        if cached is not None and not sess.remote:
            try:
                sess.verify_source_unchanged()
            except Exception as exc:
                self.error_occurred.emit(classify_runtime_error(exc, lang))
                return
            self.relations_ready.emit(cached)
            return
        self.relation_owner = key
        self._relation_inputs = (overview, targets, committed, exact)
        self.relation_status.emit("Sırada" if lang == "tr" else "Queued")

        def _run(task: _WorkerTask) -> None:
            from .relational import discover_relations
            def progress(stage, count):
                task.relations_ready.emit(task.session_gen, task.job_id, f"{stage} · {count}")

            sess.verify_source_unchanged()
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_relations")
            if cached is not None:
                task.relations_ready.emit(task.session_gen, task.job_id, cached)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")
                return
            active = None
            if committed:
                from .transforms import plan_dataset
                source = sess.get_sheet(committed[0].sheet_name)
                if source and source.accessible:
                    plan, full = committed
                    dataset = None
                    if plan.steps or plan.use_original_view or plan.projection_mode != "typed_table" or full:
                        dataset = plan_dataset(sess, source, plan, full or exact, task.cancel_event)
                    active = (source, plan.region, dataset)
            report = discover_relations(
                sess,
                overview,
                target_regions=targets,
                active=active, exact=exact, progress=progress,
                row_budget=25000 if targets is None else 2500,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                sess.verify_source_unchanged()
                task.relations_ready.emit(task.session_gen, task.job_id, report)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "relations", "relational_discovery", _run, yield_for_interactive=True)

    def run_transform_preview(
        self,
        sheet: SheetSummary,
        plan: Any,
        page_index: int,
        full_scope: bool,
        lang: str,
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session

        plan = plan.clone()
        def _run(task: _WorkerTask) -> None:
            from .transforms import execute_transform_plan

            task.stage_changed.emit(task.session_gen, task.job_id, "stage_transforming")
            res = execute_transform_plan(
                sess,
                sheet,
                plan,
                page_index=page_index,
                page_size=DEFAULT_PAGE_SIZE,
                full_scope=full_scope,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                task.transform_ready.emit(task.session_gen, task.job_id, res)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "preview", "transform_preview", _run, yield_for_interactive=True)

    def run_sql_query(
        self,
        engine_kind: str,
        sql_text: str,
        db_path: Path | None,
        datasets: dict[str, Any] | None,
        max_rows: int,
        lang: str,
    ) -> None:
        def _run(task: _WorkerTask) -> None:
            from .sql_explorer import execute_readonly_sql

            task.stage_changed.emit(task.session_gen, task.job_id, "stage_sql")
            res = execute_readonly_sql(
                engine=engine_kind,
                sql=sql_text,
                datasets=datasets,
                db_path=db_path,
                max_rows=max_rows,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                task.sql_result_ready.emit(task.session_gen, task.job_id, res)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "sql", "sql_query", _run)

    def run_intelligent_export(
        self,
        export_fn: Callable[[threading.Event, Callable[[str], None]], Any],
        lang: str,
    ) -> None:
        def _run(task: _WorkerTask) -> None:
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_exporting")
            if self.session is not None:
                self.session.verify_digest(task.cancel_event)
            res = export_fn(
                task.cancel_event,
                lambda msg: task.extract_progress.emit(task.session_gen, task.job_id, msg),
            )
            if not task.cancel_event.is_set():
                task.export_result_ready.emit(task.session_gen, task.job_id, res)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "export", "intelligent_export", _run)

    def _is_valid_job(self, gen: int, jid: int, lane: str | None = None) -> bool:
        if gen != self._session_gen:
            return False
        if lane is not None:
            return jid == self._lane_latest.get(lane, 0)
        return jid >= self._lane_latest.get("primary", 0)

    @Slot(str, float, bool)
    def _on_op_timing(self, op_name: str, elapsed_ms: float, off_gui: bool) -> None:
        self._last_op_name = op_name
        self._last_op_duration_ms = elapsed_ms
        if not off_gui:
            self._off_gui_verified = False

    @Slot(int, int, str)
    def _on_stage(self, gen: int, jid: int, stage_key: str) -> None:
        if self._is_valid_job(gen, jid):
            self._current_stage = stage_key
            self.stage_changed.emit(stage_key)

    @Slot(int, int, object)
    def _on_loading_progress(self, gen: int, jid: int, payload: object) -> None:
        if self._is_valid_job(gen, jid, "primary"):
            self.loading_progress.emit(payload)

    @Slot(int, int, object)
    def _on_workbook_ready(self, gen: int, jid: int, bundle: object) -> None:
        if not isinstance(bundle, WorkbookReadyBundle):
            return
        if not self._is_valid_job(gen, jid, "primary"):
            bundle.session.request_close()
            return
        self.session = bundle.session
        self._finish_open("success")
        self.workbook_ready.emit(bundle)

    @Slot(int, int, object, object, object)
    def _on_input_resolved(self, gen: int, jid: int, path: object, size: object, err: object) -> None:
        if self._is_valid_job(gen, jid, "source") and self._resolving_job == jid:
            self._resolving_job = None
            self.input_resolved.emit(path, size, err)

    @Slot(int, int, object)
    def _on_pending_names(self, gen, jid, names):
        if self._is_valid_job(gen, jid, "primary"):
            self.pending_names.emit(names)

    @Slot(int, int, object, object)
    def _on_session_ready(self, gen: int, jid: int, session: object, overview: object) -> None:
        if not isinstance(session, WorkbookSession):
            return
        if gen != self._session_gen or jid not in (
            self._lane_latest.get("primary"),
            self._lane_latest.get("validation"),
        ):
            if session is not self.session:
                session.request_close()
            return
        if self.session is session:
            self.coverage_ready.emit(overview)
            return
        self.session = session
        self.stage1_ready.emit(overview)

    @Slot(int, int, object)
    def _on_page(self, gen: int, jid: int, page: object) -> None:
        if gen == self._session_gen and (
            jid == self._lane_latest.get("page", 0)
        ):
            self._last_page_request = None
            self.sheet_page_ready.emit(page)
            from PySide6.QtCore import QTimer

            job = self._active_jobs.get(jid)
            if job is not None:
                viewport_ready = job[1].viewport_ready
                QTimer.singleShot(35, viewport_ready.set)

    @Slot(int, int, object)
    def _on_working_view(self, gen: int, jid: int, res: object) -> None:
        if self._is_valid_job(gen, jid, "page"):
            self._last_page_request = None
            self.working_view_ready.emit(res)

    @Slot(int, int, object)
    def _on_distinct_ready(self, gen: int, jid: int, sample: object) -> None:
        if self._is_valid_job(gen, jid, "distinct"):
            self.distinct_values_ready.emit(sample)

    @Slot(int, int, object)
    def _on_sheet(self, gen: int, jid: int, sheet: object) -> None:
        if gen == self._session_gen and (
            jid == self._lane_latest.get("primary", 0) or jid == self._lane_latest.get("analytics", 0)
        ):
            if self.session is None or self.session.overview is None:
                return
            current = self.session.overview.sheets[sheet.index]
            if current.part != sheet.part or current.accessible != sheet.accessible:
                return
            from dataclasses import fields
            for field in fields(sheet):
                if field.name != "regions":
                    setattr(current, field.name, getattr(sheet, field.name))
            current.regions = [r for r in sheet.regions if not r.is_manual]
            self.session._sync_manual_regions_into_sheet(current)
            self.sheet_discovered.emit(current)

    @Slot(int, int, object)
    def _on_insights(self, gen: int, jid: int, intelligence: object) -> None:
        if self._is_valid_job(gen, jid, "primary"):
            if self.session and self.session.overview:
                self.session.overview.stage = "ready" if intelligence.coverage_status == "exact" else "partial"
                self.session.overview.coverage_note = intelligence.coverage_note
            self.insights_ready.emit(intelligence)

    @Slot(int, int, object)
    def _on_intel_updated(self, gen: int, jid: int, intelligence: object) -> None:
        if self._is_valid_job(gen, jid, "analytics"):
            if self.session and self.session.overview:
                self.session.overview.stage = "ready" if intelligence.coverage_status == "exact" else "partial"
                self.session.overview.coverage_note = intelligence.coverage_note
            self.intelligence_updated.emit(intelligence)

    @Slot(int, int, object)
    def _on_lineage_ready(self, gen: int, jid: int, lineage: object) -> None:
        if self._is_valid_job(gen, jid, "analytics"):
            self.lineage_ready.emit(lineage)

    @Slot(int, int, object)
    def _on_search_batch(self, gen: int, jid: int, batch: object) -> None:
        if self._is_valid_job(gen, jid, "search"):
            self.search_batch.emit(batch)

    @Slot(int, int, object)
    def _on_search_finished(self, gen: int, jid: int, results: object) -> None:
        if self._is_valid_job(gen, jid, "search"):
            self.search_finished.emit(results)

    @Slot(int, int, object)
    def _on_profile_ready(self, gen: int, jid: int, payload: object) -> None:
        if self._is_valid_job(gen, jid, "analytics"):
            self.profile_ready.emit(payload)

    @Slot(int, int, object)
    def _on_multivariate_ready(self, gen: int, jid: int, mv: object) -> None:
        if self._is_valid_job(gen, jid, "analytics"):
            self.multivariate_ready.emit(mv)

    @Slot(int, int, object)
    def _on_relations_ready(self, gen: int, jid: int, report: object) -> None:
        if self._is_valid_job(gen, jid, "relations") and self.session is not None:
            if isinstance(report, str):
                self.relation_status.emit(report)
                return
            try:
                if not self.session.remote:  # The worker verified a network source just before this signal.
                    self.session.verify_source_unchanged()
            except Exception as exc:
                self.relation_status.emit("Source changed")
                self.error_occurred.emit(classify_runtime_error(exc, self._active_jobs[jid][1].lang))
                return
            from .relational import relation_identity
            if self.relation_owner != relation_identity(self.session, *self._relation_inputs):
                self.relation_status.emit("Scope changed")
                return
            try:
                self.session.remember_relations(self.relation_owner, report)
            except Exception as exc:
                self.relation_status.emit("Memory limit")
                self.error_occurred.emit(classify_runtime_error(exc, self._active_jobs[jid][1].lang))
                return
            self.relations_ready.emit(report)

    @Slot(int, int, object)
    def _on_transform_ready(self, gen: int, jid: int, res: object) -> None:
        if self._is_valid_job(gen, jid, "preview"):
            self.transform_ready.emit(res)

    @Slot(int, int, object)
    def _on_sql_result_ready(self, gen: int, jid: int, res: object) -> None:
        if self._is_valid_job(gen, jid, "sql"):
            self.sql_result_ready.emit(res)

    @Slot(int, int, str)
    def _on_extract_progress(self, gen: int, jid: int, msg: str) -> None:
        if self._is_valid_job(gen, jid, "export"):
            self.extract_progress.emit(msg)

    @Slot(int, int, str)
    def _on_extract_finished(self, gen: int, jid: int, out_path: str) -> None:
        if self._is_valid_job(gen, jid, "export"):
            self.extract_finished.emit(out_path)

    @Slot(int, int, object)
    def _on_export_result_ready(self, gen: int, jid: int, res: object) -> None:
        if self._is_valid_job(gen, jid, "export"):
            self.export_result_ready.emit(res)

    @Slot(int, int, str, object)
    def _on_error(self, gen: int, jid: int, lane: str, err: object) -> None:
        if gen == self._session_gen and jid == self._lane_latest.get(lane, 0):
            if self._opening_job == (gen, jid):
                self._finish_open("error")
            if lane == "relations":
                self.relation_status.emit(f"Failed · {err.code}")
            self.error_occurred.emit(err)

    @Slot(int, int)
    def _on_finished(self, gen: int, jid: int) -> None:
        ended = self._active_jobs.pop(jid, None)
        # Queued ready/error notifications precede finished. A silent return must
        # never strand the loading screen, even if diagnostic classification failed.
        if self._opening_job == (gen, jid):
            if ended and ended[2].is_set():
                self._finish_open("cancelled")
            else:
                self._finish_open("error")
                self.error_occurred.emit(classify_runtime_error(
                    RuntimeError("open_incomplete"), ended[1].lang if ended else "en"))
        self._abandon_resolve(jid)
        self._admission.discard(jid)
        self._admit()
        if ended and ended[3] == "relations":
            self.busy_changed.emit(bool(self._active_jobs))
        if not self._active_jobs:
            self.busy_changed.emit(False)
