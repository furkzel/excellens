"""Session-backed background QThread worker orchestration with coalescing, yielding, and cancellation."""
from __future__ import annotations

from pathlib import Path
import threading
import time

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .diagnostics import classify_runtime_error
from .discovery import search_reverse_dependents
from .export import ExtractionTarget, export_selected_data, export_working_view
from .models import LineageGraph, RegionInfo, SearchHit, SheetPage, SheetSummary, WorkbookIntelligence, WorkbookOverview
from .resources import ResourceConfig, ResourceManager
from .scanner import discover_workbook_session, scan_sheet_mechanical
from .search import search_workbook
from .session import DEFAULT_PAGE_SIZE, WorkbookSession
from .working_view import WorkingViewState, evaluate_working_view


class _WorkerTask(QObject):
    """Runs one unit of ExcelLens background work off the GUI thread."""

    stage_changed = Signal(int, str)
    stage1_ready = Signal(int, object)
    sheet_page_ready = Signal(int, object)
    working_view_ready = Signal(int, object)
    sheet_discovered = Signal(int, object)
    insights_ready = Signal(int, object)
    intelligence_updated = Signal(int, object)
    lineage_ready = Signal(int, object)
    search_batch = Signal(int, object)
    search_finished = Signal(int, object)
    extract_progress = Signal(int, str)
    extract_finished = Signal(int, str)
    error_occurred = Signal(int, object)
    finished = Signal(int)

    def __init__(self, job_id: int, cancel_event: threading.Event, lang: str) -> None:
        super().__init__()
        self.job_id = job_id
        self.cancel_event = cancel_event
        self.lang = lang

    @Slot(object, object, object)
    def run_open_and_discover(
        self,
        session: WorkbookSession,
        yield_event: threading.Event,
    ) -> None:
        try:
            self.stage_changed.emit(self.job_id, "stage_opening")
            overview = session.overview
            if overview is None or self.cancel_event.is_set():
                return
            self.stage1_ready.emit(self.job_id, overview)

            # Quick Scan: immediately load page 0 of first accessible sheet so Explorer is usable right away
            first_accessible = next((s for s in overview.sheets if s.accessible), None)
            if first_accessible is not None and not self.cancel_event.is_set():
                self.stage_changed.emit(self.job_id, "stage_page")
                page = session.read_sheet_page(
                    first_accessible,
                    page_index=0,
                    page_size=DEFAULT_PAGE_SIZE,
                    include_formulas=True,
                    cancel_event=self.cancel_event,
                )
                if not self.cancel_event.is_set():
                    self.sheet_page_ready.emit(self.job_id, page)

            if self.cancel_event.is_set():
                return

            # Adaptive Scan: progressive discovery yielding to interactive GUI operations, throttled updates
            self.stage_changed.emit(self.job_id, "stage_discovering")
            last_emit_ts = 0.0

            def _on_sheet(sh: SheetSummary) -> None:
                nonlocal last_emit_ts
                if self.cancel_event.is_set():
                    return
                now = time.monotonic()
                if now - last_emit_ts >= 0.12 or sh.index == len(overview.sheets) - 1:
                    last_emit_ts = now
                    self.sheet_discovered.emit(self.job_id, sh)

            intel = discover_workbook_session(
                session,
                scan_level="adaptive",
                cancel_event=self.cancel_event,
                yield_event=yield_event,
                on_sheet_discovered=_on_sheet,
            )
            if not self.cancel_event.is_set():
                self.insights_ready.emit(self.job_id, intel)
                self.stage_changed.emit(
                    self.job_id,
                    "stage_partial" if overview.stage == "partial" else "stage_ready",
                )
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            self.finished.emit(self.job_id)

    @Slot(object, object, int, bool, object, object)
    def run_load_page(
        self,
        session: WorkbookSession,
        sheet: SheetSummary,
        page_index: int,
        include_formulas: bool,
        region: RegionInfo | None,
        yield_event: threading.Event,
    ) -> None:
        yield_event.set()
        try:
            self.stage_changed.emit(self.job_id, "stage_page")
            page = session.read_sheet_page(
                sheet,
                page_index=page_index,
                page_size=DEFAULT_PAGE_SIZE,
                include_formulas=include_formulas,
                region=region,
                cancel_event=self.cancel_event,
            )
            if not self.cancel_event.is_set():
                self.sheet_page_ready.emit(self.job_id, page)
                self.stage_changed.emit(self.job_id, "stage_ready")
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            yield_event.clear()
            self.finished.emit(self.job_id)

    @Slot(object, object)
    def run_deep_inspect(
        self,
        session: WorkbookSession,
        sheet_name: str | None,
    ) -> None:
        try:
            self.stage_changed.emit(self.job_id, "stage_deep_inspect")
            intel = discover_workbook_session(
                session,
                scan_level="deep",
                target_sheet_name=sheet_name,
                cancel_event=self.cancel_event,
                on_sheet_discovered=lambda sh: self.sheet_discovered.emit(self.job_id, sh)
                if not self.cancel_event.is_set()
                else None,
            )
            if not self.cancel_event.is_set() and session.overview is not None:
                self.intelligence_updated.emit(self.job_id, intel)
                self.stage_changed.emit(
                    self.job_id,
                    "stage_partial" if session.overview.stage == "partial" else "stage_ready",
                )
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            self.finished.emit(self.job_id)

    @Slot(object, object, object, str, int, int)
    def run_reverse_lineage(
        self,
        path: Path,
        overview: WorkbookOverview,
        intelligence: WorkbookIntelligence,
        target_sheet: str,
        target_row: int,
        target_col: int,
    ) -> None:
        try:
            self.stage_changed.emit(self.job_id, "stage_reverse_lineage")
            lineage = search_reverse_dependents(
                path,
                overview,
                intelligence,
                target_sheet,
                target_row,
                target_col,
                cancel_event=self.cancel_event,
            )
            if not self.cancel_event.is_set():
                self.lineage_ready.emit(self.job_id, lineage)
                self.stage_changed.emit(
                    self.job_id,
                    "stage_partial" if overview.stage == "partial" else "stage_ready",
                )
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            self.finished.emit(self.job_id)

    @Slot(object, object, str, str, object, object, object)
    def run_search(
        self,
        session: WorkbookSession,
        intelligence: WorkbookIntelligence | None,
        query: str,
        scope: str,
        active_sheet: str | None,
        categories: set[str] | None,
        yield_event: threading.Event,
    ) -> None:
        yield_event.set()
        try:
            results = search_workbook(
                session,
                intelligence,
                query,
                scope=scope,
                active_sheet=active_sheet,
                categories=categories,
                cancel_event=self.cancel_event,
                on_batch=lambda batch: self.search_batch.emit(self.job_id, batch)
                if not self.cancel_event.is_set()
                else None,
            )
            if not self.cancel_event.is_set():
                self.search_finished.emit(self.job_id, results)
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            yield_event.clear()
            self.finished.emit(self.job_id)

    @Slot(object, object, object, str, object, bool, bool)
    def run_extract(
        self,
        path: Path,
        overview: WorkbookOverview,
        targets: list[ExtractionTarget],
        fmt: str,
        destination: Path,
        allow_overwrite: bool,
        escape_csv_formulas: bool,
    ) -> None:
        try:
            out_path = export_selected_data(
                path,
                overview,
                targets,
                fmt,
                destination,
                allow_overwrite=allow_overwrite,
                escape_csv_formulas=escape_csv_formulas,
                cancel_event=self.cancel_event,
                progress_cb=lambda msg: self.extract_progress.emit(self.job_id, msg),
            )
            if not self.cancel_event.is_set():
                self.extract_finished.emit(self.job_id, str(out_path))
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            self.finished.emit(self.job_id)

    @Slot(object, object, object, int, bool, object)
    def run_working_view(
        self,
        session: WorkbookSession,
        sheet: SheetSummary,
        state: WorkingViewState,
        page_index: int,
        include_formulas: bool,
        yield_event: threading.Event,
    ) -> None:
        yield_event.set()
        try:
            self.stage_changed.emit(self.job_id, "stage_page")
            res = evaluate_working_view(
                session,
                sheet,
                state,
                page_index=page_index,
                page_size=DEFAULT_PAGE_SIZE,
                include_formulas=include_formulas,
                cancel_event=self.cancel_event,
            )
            if not self.cancel_event.is_set():
                self.working_view_ready.emit(self.job_id, res)
                self.stage_changed.emit(self.job_id, "stage_ready")
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            yield_event.clear()
            self.finished.emit(self.job_id)

    @Slot(object, object, object, object, str, object, bool, bool, bool)
    def run_export_working_view(
        self,
        session: WorkbookSession,
        overview: WorkbookOverview,
        sheet: SheetSummary,
        state: WorkingViewState,
        fmt: str,
        destination: Path,
        include_source_row: bool,
        allow_overwrite: bool,
        escape_csv_formulas: bool,
    ) -> None:
        try:
            out_path = export_working_view(
                session,
                overview,
                sheet,
                state,
                fmt,
                destination,
                include_source_row=include_source_row,
                allow_overwrite=allow_overwrite,
                escape_csv_formulas=escape_csv_formulas,
                cancel_event=self.cancel_event,
                progress_cb=lambda msg: self.extract_progress.emit(self.job_id, msg),
            )
            if not self.cancel_event.is_set():
                self.extract_finished.emit(self.job_id, str(out_path))
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.error_occurred.emit(self.job_id, classify_runtime_error(exc, self.lang))
        finally:
            self.finished.emit(self.job_id)


class ExplorerController(QObject):
    """Coordinates WorkbookSession, ResourceManager, job coalescing, and stale-result invalidation."""

    stage_changed = Signal(str)
    stage1_ready = Signal(object)
    sheet_page_ready = Signal(object)
    working_view_ready = Signal(object)
    sheet_discovered = Signal(object)
    insights_ready = Signal(object)
    intelligence_updated = Signal(object)
    lineage_ready = Signal(object)
    search_batch = Signal(object)
    search_finished = Signal(object)
    extract_progress = Signal(str)
    extract_finished = Signal(str)
    error_occurred = Signal(object)
    busy_changed = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.resources = ResourceManager()
        self.session: WorkbookSession | None = None
        self._job_seq = 0
        self._active_jobs: dict[int, tuple[QThread, _WorkerTask, threading.Event]] = {}
        self._live_threads: set[QThread] = set()
        self._primary_job_id = 0
        self._page_job_id = 0
        self._search_job_id = 0
        self._yield_event = threading.Event()
        self._last_page_request: tuple[str, int, bool, str] | None = None

    def update_resource_config(self, config: ResourceConfig) -> None:
        self.resources.reconfigure(config)

    def close_session(self) -> None:
        self.cancel_all()
        if self.session is not None:
            self.session.close()
            self.session = None
        self._last_page_request = None

    def cancel_all(self) -> None:
        self._job_seq += 1
        self._primary_job_id = self._job_seq
        self._page_job_id = self._job_seq
        self._search_job_id = self._job_seq
        self._yield_event.clear()
        for _, _, ev in list(self._active_jobs.values()):
            ev.set()
        self.busy_changed.emit(False)

    def cancel_search(self) -> None:
        if self._search_job_id in self._active_jobs:
            self._active_jobs[self._search_job_id][2].set()
        self._search_job_id = self._job_seq + 1

    def shutdown(self) -> None:
        self.close_session()
        for thread in list(self._live_threads):
            thread.quit()
            thread.wait(2500)
        self._active_jobs.clear()
        self._live_threads.clear()
        self.resources.close()

    def _spawn(self, lang: str, kind: str = "primary") -> tuple[int, QThread, _WorkerTask]:
        self._job_seq += 1
        jid = self._job_seq
        if kind == "primary":
            for old_id, (_, _, old_ev) in list(self._active_jobs.items()):
                if old_id < jid:
                    old_ev.set()
            self._primary_job_id = jid
            self._page_job_id = jid
            self._search_job_id = jid
        elif kind == "search":
            if self._search_job_id in self._active_jobs:
                self._active_jobs[self._search_job_id][2].set()
            self._search_job_id = jid
        else:
            if self._page_job_id in self._active_jobs and self._page_job_id != self._primary_job_id:
                self._active_jobs[self._page_job_id][2].set()
            self._page_job_id = jid

        ev = threading.Event()
        thread = QThread(self)
        task = _WorkerTask(jid, ev, lang)
        task.moveToThread(thread)

        task.stage_changed.connect(self._on_stage)
        task.stage1_ready.connect(self._on_stage1)
        task.sheet_page_ready.connect(self._on_page)
        task.working_view_ready.connect(self._on_working_view)
        task.sheet_discovered.connect(self._on_sheet)
        task.insights_ready.connect(self._on_insights)
        task.intelligence_updated.connect(self._on_intel_updated)
        task.lineage_ready.connect(self._on_lineage_ready)
        task.search_batch.connect(self._on_search_batch)
        task.search_finished.connect(self._on_search_finished)
        task.extract_progress.connect(self._on_extract_progress)
        task.extract_finished.connect(self._on_extract_finished)
        task.error_occurred.connect(self._on_error)
        task.finished.connect(self._on_finished)
        task.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread: self._live_threads.discard(t))
        thread.finished.connect(task.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._active_jobs[jid] = (thread, task, ev)
        self._live_threads.add(thread)
        self.busy_changed.emit(True)
        return jid, thread, task

    def open_workbook(self, path: Path, lang: str) -> None:
        self.close_session()
        try:
            self.session = WorkbookSession(path, lang=lang, resource_manager=self.resources)
        except Exception as exc:
            self.error_occurred.emit(classify_runtime_error(exc, lang))
            return
        sess = self.session
        _, thread, task = self._spawn(lang, kind="primary")
        thread.started.connect(lambda s=sess, y=self._yield_event: task.run_open_and_discover(s, y))
        thread.start()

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
        # Serve immediately from bounded RAM page cache if present!
        try:
            self.session.verify_source_unchanged()
            cached = self.session.get_cached_page(sheet.name, max(0, page_index), include_formulas, region)
        except Exception as exc:
            self.error_occurred.emit(classify_runtime_error(exc, lang))
            return
        if cached is not None:
            self._job_seq += 1
            self._page_job_id = self._job_seq
            self.sheet_page_ready.emit(cached)
            self.stage_changed.emit("stage_ready")
            return

        req_sig = (sheet.name, page_index, include_formulas, region.region_id if region else "")
        if req_sig == self._last_page_request and self._page_job_id in self._active_jobs:
            return
        self._last_page_request = req_sig

        sess = self.session
        _, thread, task = self._spawn(lang, kind="page")
        thread.started.connect(
            lambda s=sess, y=self._yield_event: task.run_load_page(
                s, sheet, page_index, include_formulas, region, y
            )
        )
        thread.start()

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
        _, thread, task = self._spawn(lang, kind="page")
        thread.started.connect(
            lambda s=sess, y=self._yield_event: task.run_working_view(
                s, sheet, state, page_index, include_formulas, y
            )
        )
        thread.start()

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
        _, thread, task = self._spawn(lang, kind="page")
        thread.started.connect(
            lambda s=sess: task.run_export_working_view(
                s,
                overview,
                sheet,
                state,
                fmt,
                destination,
                include_source_row,
                allow_overwrite,
                escape_csv_formulas,
            )
        )
        thread.start()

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
        _, thread, task = self._spawn(lang, kind="page")
        thread.started.connect(lambda s=sess: task.run_deep_inspect(s, sheet_name))
        thread.start()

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
        _, thread, task = self._spawn(lang, kind="search")
        thread.started.connect(
            lambda s=sess, y=self._yield_event: task.run_search(
                s, intelligence, query, scope, active_sheet, categories, y
            )
        )
        thread.start()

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
        _, thread, task = self._spawn(lang, kind="page")
        thread.started.connect(
            lambda: task.run_reverse_lineage(
                path, overview, intelligence, target_sheet, target_row, target_col
            )
        )
        thread.start()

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
        _, thread, task = self._spawn(lang, kind="page")
        thread.started.connect(
            lambda: task.run_extract(
                path, overview, targets, fmt, destination, allow_overwrite, escape_csv_formulas
            )
        )
        thread.start()

    def _valid_primary(self, jid: int) -> bool:
        return jid >= self._primary_job_id

    def _valid_page(self, jid: int) -> bool:
        return jid == self._page_job_id

    @Slot(int, str)
    def _on_stage(self, jid: int, stage_key: str) -> None:
        if self._valid_primary(jid):
            self.stage_changed.emit(stage_key)

    @Slot(int, object)
    def _on_stage1(self, jid: int, overview: object) -> None:
        if jid == self._primary_job_id:
            self.stage1_ready.emit(overview)

    @Slot(int, object)
    def _on_page(self, jid: int, page: object) -> None:
        if self._valid_page(jid):
            self._last_page_request = None
            self.sheet_page_ready.emit(page)

    @Slot(int, object)
    def _on_working_view(self, jid: int, res: object) -> None:
        if self._valid_page(jid):
            self._last_page_request = None
            self.working_view_ready.emit(res)

    @Slot(int, object)
    def _on_sheet(self, jid: int, sheet: object) -> None:
        if jid == self._primary_job_id or self._valid_page(jid):
            self.sheet_discovered.emit(sheet)

    @Slot(int, object)
    def _on_insights(self, jid: int, intelligence: object) -> None:
        if jid == self._primary_job_id:
            self.insights_ready.emit(intelligence)

    @Slot(int, object)
    def _on_intel_updated(self, jid: int, intelligence: object) -> None:
        if self._valid_page(jid):
            self.intelligence_updated.emit(intelligence)

    @Slot(int, object)
    def _on_lineage_ready(self, jid: int, lineage: object) -> None:
        if self._valid_page(jid):
            self.lineage_ready.emit(lineage)

    @Slot(int, object)
    def _on_search_batch(self, jid: int, batch: object) -> None:
        if jid == self._search_job_id:
            self.search_batch.emit(batch)

    @Slot(int, object)
    def _on_search_finished(self, jid: int, results: object) -> None:
        if jid == self._search_job_id:
            self.search_finished.emit(results)

    @Slot(int, str)
    def _on_extract_progress(self, jid: int, msg: str) -> None:
        if jid == self._page_job_id:
            self.extract_progress.emit(msg)

    @Slot(int, str)
    def _on_extract_finished(self, jid: int, out_path: str) -> None:
        if jid == self._page_job_id:
            self.extract_finished.emit(out_path)

    @Slot(int, object)
    def _on_error(self, jid: int, err: object) -> None:
        if self._valid_page(jid) or jid == self._primary_job_id or jid == self._search_job_id:
            self.error_occurred.emit(err)

    @Slot(int)
    def _on_finished(self, jid: int) -> None:
        self._active_jobs.pop(jid, None)
        if not self._active_jobs:
            self.busy_changed.emit(False)
