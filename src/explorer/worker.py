"""Session-backed background QThread worker orchestration with generation IDs, lane coalescing, and non-blocking disposal."""
from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .diagnostics import classify_runtime_error
from .discovery import search_reverse_dependents
from .export import ExtractionTarget, export_selected_data, export_working_view
from .models import (
    LineageGraph,
    RegionInfo,
    SearchHit,
    SheetPage,
    SheetSummary,
    WorkbookIntelligence,
    WorkbookOverview,
)
from .resources import ResourceConfig, ResourceManager
from .scanner import discover_workbook_session
from .search import search_workbook
from .session import DEFAULT_PAGE_SIZE, WorkbookSession
from .working_view import WorkingViewState, collect_distinct_values, evaluate_working_view

_LANES = ("primary", "page", "distinct", "search", "analytics", "sql", "export")


class _WorkerTask(QObject):
    """Runs one unit of ExcelLens background work strictly inside its assigned QThread."""

    stage_changed = Signal(int, int, str)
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
    stage1_ready = Signal(object)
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
        self._session_gen = 0
        self._job_seq = 0
        self._lane_latest: dict[str, int] = {lane: 0 for lane in _LANES}
        self._active_jobs: dict[int, tuple[QThread, _WorkerTask, threading.Event, str, int]] = {}
        self._live_threads: set[QThread] = set()
        self._yield_event = threading.Event()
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

        return {
            "session_gen": self._session_gen,
            "current_stage": self._current_stage,
            "active_tasks": len(self._active_jobs),
            "active_lanes": active_lanes,
            "last_op_name": self._last_op_name,
            "last_op_duration_ms": round(self._last_op_duration_ms, 1),
            "cancelled_count": self._cancelled_count,
            "off_gui_verified": self._off_gui_verified,
            "coverage_summary": coverage_summary,
            **stats,
        }

    def close_session(self) -> WorkbookSession | None:
        self.cancel_all()
        old = self.session
        self.session = None
        self._last_page_request = None
        if old is not None:
            old.request_close()
        return old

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
        self._current_stage = "stage_cancelled"
        self.busy_changed.emit(False)

    def cancel_lane(self, lane: str) -> None:
        self._job_seq += 1
        self._lane_latest[lane] = self._job_seq
        for _, _, ev, job_lane, _ in list(self._active_jobs.values()):
            if job_lane == lane:
                if not ev.is_set():
                    self._cancelled_count += 1
                ev.set()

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
                self._yield_event.set()
            try:
                runner(task)
            finally:
                if yield_for_interactive:
                    self._yield_event.clear()

        task = _WorkerTask(gen, jid, lane, op_name, ev, lang, _wrapped)
        task.moveToThread(thread)

        task.stage_changed.connect(self._on_stage)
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
        self._live_threads.add(thread)
        self.busy_changed.emit(True)
        thread.start()
        return gen, jid, ev

    def open_workbook(self, path: Path, lang: str) -> None:
        self.close_session()
        self._current_stage = "stage_opening"
        self.stage_changed.emit("stage_opening")

        def _run(task: _WorkerTask) -> None:
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_opening")
            sess = WorkbookSession(
                path,
                lang=lang,
                resource_manager=self.resources,
                session_gen=task.session_gen,
                cancel_event=task.cancel_event,
            )
            overview = sess.overview
            if overview is None or task.cancel_event.is_set():
                sess.request_close()
                return
            task.session_ready.emit(task.session_gen, task.job_id, sess, overview)

            first_accessible = next((s for s in overview.sheets if s.accessible), None)
            if first_accessible is not None and not task.cancel_event.is_set():
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_page")
                page = sess.read_sheet_page(
                    first_accessible,
                    page_index=0,
                    page_size=DEFAULT_PAGE_SIZE,
                    include_formulas=True,
                    cancel_event=task.cancel_event,
                )
                if not task.cancel_event.is_set():
                    task.sheet_page_ready.emit(task.session_gen, task.job_id, page)

            if task.cancel_event.is_set():
                return

            task.stage_changed.emit(task.session_gen, task.job_id, "stage_discovering")
            last_emit_ts = 0.0

            def _on_sheet(sh: SheetSummary) -> None:
                nonlocal last_emit_ts
                if task.cancel_event.is_set():
                    return
                now = time.monotonic()
                if now - last_emit_ts >= 0.14 or sh.index == len(overview.sheets) - 1:
                    last_emit_ts = now
                    task.sheet_discovered.emit(task.session_gen, task.job_id, sh)

            intel = discover_workbook_session(
                sess,
                scan_level="adaptive",
                cancel_event=task.cancel_event,
                yield_event=self._yield_event,
                on_sheet_discovered=_on_sheet,
            )
            if not task.cancel_event.is_set():
                task.insights_ready.emit(task.session_gen, task.job_id, intel)
                task.stage_changed.emit(
                    task.session_gen,
                    task.job_id,
                    "stage_partial" if overview.stage == "partial" else "stage_ready",
                )

        self._spawn(lang, "primary", "open_and_discover", _run)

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
            self.session.verify_source_unchanged()
            cached = self.session.get_cached_page(sheet.name, max(0, page_index), include_formulas, region)
        except Exception as exc:
            self.error_occurred.emit(classify_runtime_error(exc, lang))
            return
        if cached is not None:
            self._job_seq += 1
            self._lane_latest["page"] = self._job_seq
            self.sheet_page_ready.emit(cached)
            self.stage_changed.emit("stage_ready")
            return

        req_sig = (sheet.name, page_index, include_formulas, region.region_id if region else "")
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

        def _run(task: _WorkerTask) -> None:
            task.stage_changed.emit(task.session_gen, task.job_id, "stage_page")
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
        reg_id = region.region_id if region else ""
        cached = self.session.resources.observation_cache.get(
            ("distinct", sheet.name, col_index, reg_id, 25_000)
        )
        if cached is not None:
            self.distinct_values_ready.emit(cached)
            return
        sess = self.session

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
                on_sheet_discovered=lambda sh: task.sheet_discovered.emit(task.session_gen, task.job_id, sh)
                if not task.cancel_event.is_set()
                else None,
            )
            if not task.cancel_event.is_set() and sess.overview is not None:
                task.intelligence_updated.emit(task.session_gen, task.job_id, intel)
                task.stage_changed.emit(
                    task.session_gen,
                    task.job_id,
                    "stage_partial" if sess.overview.stage == "partial" else "stage_ready",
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
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session

        def _run(task: _WorkerTask) -> None:
            from .interpretation import project_region
            from .statistics import profile_dataset

            task.stage_changed.emit(task.session_gen, task.job_id, "stage_profiling")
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
    ) -> None:
        if self.session is None or self.session.closed:
            return
        sess = self.session

        def _run(task: _WorkerTask) -> None:
            from .relational import discover_relations

            task.stage_changed.emit(task.session_gen, task.job_id, "stage_relations")
            report = discover_relations(
                sess,
                overview,
                target_regions=target_regions,
                cancel_event=task.cancel_event,
            )
            if not task.cancel_event.is_set():
                task.relations_ready.emit(task.session_gen, task.job_id, report)
                task.stage_changed.emit(task.session_gen, task.job_id, "stage_ready")

        self._spawn(lang, "analytics", "relational_discovery", _run, yield_for_interactive=True)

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

        self._spawn(lang, "page", "transform_preview", _run, yield_for_interactive=True)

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

    @Slot(int, int, object, object)
    def _on_session_ready(self, gen: int, jid: int, session: object, overview: object) -> None:
        if not isinstance(session, WorkbookSession):
            return
        if gen != self._session_gen or jid != self._lane_latest.get("primary", 0):
            session.request_close()
            return
        self.session = session
        self.stage1_ready.emit(overview)

    @Slot(int, int, object)
    def _on_page(self, gen: int, jid: int, page: object) -> None:
        if gen == self._session_gen and (
            jid == self._lane_latest.get("page", 0) or jid == self._lane_latest.get("primary", 0)
        ):
            self._last_page_request = None
            self.sheet_page_ready.emit(page)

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
            self.sheet_discovered.emit(sheet)

    @Slot(int, int, object)
    def _on_insights(self, gen: int, jid: int, intelligence: object) -> None:
        if self._is_valid_job(gen, jid, "primary"):
            self.insights_ready.emit(intelligence)

    @Slot(int, int, object)
    def _on_intel_updated(self, gen: int, jid: int, intelligence: object) -> None:
        if self._is_valid_job(gen, jid, "analytics"):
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
        if self._is_valid_job(gen, jid, "analytics"):
            self.relations_ready.emit(report)

    @Slot(int, int, object)
    def _on_transform_ready(self, gen: int, jid: int, res: object) -> None:
        if self._is_valid_job(gen, jid, "page"):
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
            self.error_occurred.emit(err)

    @Slot(int, int)
    def _on_finished(self, gen: int, jid: int) -> None:
        self._active_jobs.pop(jid, None)
        if not self._active_jobs:
            self.busy_changed.emit(False)
