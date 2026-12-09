"""Background QThread worker orchestration with cancellation and stale-job invalidation."""
from __future__ import annotations

from pathlib import Path
import threading

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .diagnostics import classify_runtime_error
from .discovery import deep_inspect_sheet, discover_workbook, search_reverse_dependents
from .export import ExtractionTarget, export_selected_data
from .models import LineageGraph, RegionInfo, SheetSummary, WorkbookIntelligence, WorkbookOverview
from .reader import DEFAULT_PAGE_SIZE, open_workbook_stage1, read_sheet_page


class _WorkerTask(QObject):
    """Runs one unit of ExcelLens background work off the GUI thread."""

    stage_changed = Signal(int, str)
    stage1_ready = Signal(int, object)
    sheet_page_ready = Signal(int, object)
    sheet_discovered = Signal(int, object)
    insights_ready = Signal(int, object)
    intelligence_updated = Signal(int, object)
    lineage_ready = Signal(int, object)
    extract_progress = Signal(int, str)
    extract_finished = Signal(int, str)
    error_occurred = Signal(int, object)
    finished = Signal(int)

    def __init__(self, job_id: int, cancel_event: threading.Event, lang: str) -> None:
        super().__init__()
        self.job_id = job_id
        self.cancel_event = cancel_event
        self.lang = lang

    @Slot(object)
    def run_open_and_discover(self, path: Path) -> None:
        try:
            self.stage_changed.emit(self.job_id, "stage_opening")
            overview = open_workbook_stage1(path, lang=self.lang)
            if self.cancel_event.is_set():
                return
            self.stage1_ready.emit(self.job_id, overview)

            # Immediately load page 0 of first accessible sheet so data is visible right away
            first_accessible = next((s for s in overview.sheets if s.accessible), None)
            if first_accessible is not None and not self.cancel_event.is_set():
                self.stage_changed.emit(self.job_id, "stage_page")
                page = read_sheet_page(
                    path,
                    overview,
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
            self.stage_changed.emit(self.job_id, "stage_discovering")
            intel = discover_workbook(
                path,
                overview,
                cancel_event=self.cancel_event,
                on_sheet_discovered=lambda sh: self.sheet_discovered.emit(self.job_id, sh)
                if not self.cancel_event.is_set()
                else None,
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

    @Slot(object, object, object, int, bool, object)
    def run_load_page(
        self,
        path: Path,
        overview: WorkbookOverview,
        sheet: SheetSummary,
        page_index: int,
        include_formulas: bool,
        region: RegionInfo | None,
    ) -> None:
        try:
            self.stage_changed.emit(self.job_id, "stage_page")
            page = read_sheet_page(
                path,
                overview,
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
            self.finished.emit(self.job_id)

    @Slot(object, object, object, str)
    def run_deep_inspect(
        self,
        path: Path,
        overview: WorkbookOverview,
        intelligence: WorkbookIntelligence,
        sheet_name: str,
    ) -> None:
        try:
            self.stage_changed.emit(self.job_id, "stage_deep_inspect")
            sh, new_intel = deep_inspect_sheet(
                path,
                overview,
                intelligence,
                sheet_name,
                cancel_event=self.cancel_event,
            )
            if not self.cancel_event.is_set():
                self.sheet_discovered.emit(self.job_id, sh)
                self.intelligence_updated.emit(self.job_id, new_intel)
                self.stage_changed.emit(
                    self.job_id,
                    "stage_partial" if overview.stage == "partial" else "stage_ready",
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


class ExplorerController(QObject):
    """Coordinates background jobs, stale-result invalidation, and clean shutdown."""

    stage_changed = Signal(str)
    stage1_ready = Signal(object)
    sheet_page_ready = Signal(object)
    sheet_discovered = Signal(object)
    insights_ready = Signal(object)
    intelligence_updated = Signal(object)
    lineage_ready = Signal(object)
    extract_progress = Signal(str)
    extract_finished = Signal(str)
    error_occurred = Signal(object)
    busy_changed = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._job_seq = 0
        self._active_jobs: dict[int, tuple[QThread, _WorkerTask, threading.Event]] = {}
        self._live_threads: set[QThread] = set()
        self._primary_job_id = 0
        self._page_job_id = 0

    def cancel_all(self) -> None:
        self._job_seq += 1
        self._primary_job_id = self._job_seq
        self._page_job_id = self._job_seq
        for _, _, ev in list(self._active_jobs.values()):
            ev.set()
        self.busy_changed.emit(False)

    def shutdown(self) -> None:
        self.cancel_all()
        for thread in list(self._live_threads):
            thread.quit()
            thread.wait(2500)
        self._active_jobs.clear()
        self._live_threads.clear()

    def _spawn(self, lang: str, is_primary: bool = True) -> tuple[int, QThread, _WorkerTask]:
        self._job_seq += 1
        jid = self._job_seq
        if is_primary:
            # Cancel any previous workbook or primary job
            for old_id, (_, _, old_ev) in list(self._active_jobs.items()):
                if old_id < jid:
                    old_ev.set()
            self._primary_job_id = jid
            self._page_job_id = jid
        else:
            # Cancel any previous page-fetch job while letting discovery continue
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
        task.sheet_discovered.connect(self._on_sheet)
        task.insights_ready.connect(self._on_insights)
        task.intelligence_updated.connect(self._on_intel_updated)
        task.lineage_ready.connect(self._on_lineage_ready)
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
        _, thread, task = self._spawn(lang, is_primary=True)
        thread.started.connect(lambda p=path: task.run_open_and_discover(p))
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
        _, thread, task = self._spawn(lang, is_primary=False)
        thread.started.connect(
            lambda: task.run_load_page(path, overview, sheet, page_index, include_formulas, region)
        )
        thread.start()

    def deep_inspect_sheet(
        self,
        path: Path,
        overview: WorkbookOverview,
        intelligence: WorkbookIntelligence,
        sheet_name: str,
        lang: str,
    ) -> None:
        _, thread, task = self._spawn(lang, is_primary=False)
        thread.started.connect(
            lambda: task.run_deep_inspect(path, overview, intelligence, sheet_name)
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
        _, thread, task = self._spawn(lang, is_primary=False)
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
        _, thread, task = self._spawn(lang, is_primary=False)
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
            self.sheet_page_ready.emit(page)

    @Slot(int, object)
    def _on_sheet(self, jid: int, sheet: object) -> None:
        if jid == self._primary_job_id:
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
        if self._valid_page(jid):
            self.error_occurred.emit(err)

    @Slot(int)
    def _on_finished(self, jid: int) -> None:
        self._active_jobs.pop(jid, None)
        if not self._active_jobs:
            self.busy_changed.emit(False)
