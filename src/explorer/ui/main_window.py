"""Unified main window for ExcelLens 3.0 Workbook Explorer."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.version import PRODUCT_VERSION

from ..diagnostics import resolve_workbook_path
from ..i18n import tr
from ..models import (
    CellInfo,
    DependencyEdge,
    ErrorReport,
    FindingItem,
    RegionInfo,
    SheetPage,
    SheetSummary,
    WorkbookOverview,
)
from ..worker import ExplorerController
from .dependencies_view import DependenciesView
from .drop_zone import DropZoneWidget
from .extract_dialog import ExtractDialog
from .findings_view import FindingsView
from .overview_view import OverviewView
from .theme import build_qss
from .worksheet_view import WorksheetView


class MainWindow(QMainWindow):
    """ExcelLens 3.0 unified desktop workspace."""

    def __init__(self, initial_lang: str = "en") -> None:
        super().__init__()
        self._lang = initial_lang if initial_lang in ("en", "tr") else "en"
        self._theme = "light"
        self._overview: WorkbookOverview | None = None
        self._active_sheet: SheetSummary | None = None
        self._findings: list[FindingItem] = []
        self._edges: list[DependencyEdge] = []

        self.controller = ExplorerController(self)
        self.controller.stage_changed.connect(self._on_stage_changed)
        self.controller.stage1_ready.connect(self._on_stage1_ready)
        self.controller.sheet_page_ready.connect(self._on_sheet_page_ready)
        self.controller.sheet_discovered.connect(self._on_sheet_discovered)
        self.controller.insights_ready.connect(self._on_insights_ready)
        self.controller.extract_progress.connect(self._on_extract_progress)
        self.controller.extract_finished.connect(self._on_extract_finished)
        self.controller.error_occurred.connect(self._on_error)
        self.controller.busy_changed.connect(self._on_busy_changed)

        self.setAcceptDrops(True)
        self.resize(1320, 840)
        self.setMinimumSize(960, 620)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Compact Top Bar
        self.top_bar = QFrame()
        self.top_bar.setObjectName("TopBar")
        self.top_bar.setFixedHeight(50)
        tb = QHBoxLayout(self.top_bar)
        tb.setContentsMargins(14, 6, 14, 6)
        tb.setSpacing(10)

        self.top_brand = QLabel("ExcelLens")
        self.top_brand.setObjectName("TopBrand")
        self.version_pill = QLabel(PRODUCT_VERSION)
        self.version_pill.setObjectName("VersionPill")

        self.workbook_lbl = QLabel("")
        self.workbook_lbl.setObjectName("Muted")

        self.open_btn = QPushButton()
        self.open_btn.clicked.connect(self._browse_open)

        self.extract_btn = QPushButton()
        self.extract_btn.setObjectName("PrimaryBtn")
        self.extract_btn.setEnabled(False)
        self.extract_btn.clicked.connect(self._open_extract_dialog)

        self.inspector_btn = QPushButton()
        self.inspector_btn.setCheckable(True)
        self.inspector_btn.setChecked(True)
        self.inspector_btn.toggled.connect(self._toggle_inspector)

        self.theme_btn = QPushButton()
        self.theme_btn.clicked.connect(self._toggle_theme)

        self.lang_btn = QPushButton()
        self.lang_btn.clicked.connect(self._toggle_lang)

        tb.addWidget(self.top_brand)
        tb.addWidget(self.version_pill)
        tb.addSpacing(8)
        tb.addWidget(self.workbook_lbl, 1)
        tb.addWidget(self.open_btn)
        tb.addWidget(self.extract_btn)
        tb.addWidget(self.inspector_btn)
        tb.addWidget(self.theme_btn)
        tb.addWidget(self.lang_btn)
        root.addWidget(self.top_bar)

        # Main Stack: 0 = Drop Zone, 1 = Workspace
        self.main_stack = QStackedWidget()
        root.addWidget(self.main_stack, 1)

        self.drop_zone = DropZoneWidget(self._lang)
        self.drop_zone.file_submitted.connect(self.open_input)
        self.main_stack.addWidget(self.drop_zone)

        # Workspace Splitter
        ws_container = QWidget()
        ws_lay = QHBoxLayout(ws_container)
        ws_lay.setContentsMargins(8, 8, 8, 8)
        ws_lay.setSpacing(8)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        ws_lay.addWidget(self.splitter, 1)

        # Left Worksheet Sidebar
        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setMinimumWidth(200)
        self.sidebar.setMaximumWidth(320)
        sb_lay = QVBoxLayout(self.sidebar)
        sb_lay.setContentsMargins(8, 10, 8, 8)
        sb_lay.setSpacing(6)

        self.sheets_hdr_lbl = QLabel()
        self.sheets_hdr_lbl.setObjectName("SectionTitle")
        self.sheet_filter = QLineEdit()
        self.sheet_filter.textChanged.connect(self._filter_sheet_list)
        self.sheet_list = QListWidget()
        self.sheet_list.currentRowChanged.connect(self._on_sheet_row_selected)

        sb_lay.addWidget(self.sheets_hdr_lbl)
        sb_lay.addWidget(self.sheet_filter)
        sb_lay.addWidget(self.sheet_list, 1)
        self.splitter.addWidget(self.sidebar)

        # Central 4-View Tabs
        self.tabs = QTabWidget()
        self.overview_view = OverviewView(self._lang)
        self.worksheet_view = WorksheetView(self._lang)
        self.worksheet_view.page_requested.connect(self._on_page_requested)
        self.worksheet_view.cell_selected.connect(self._on_cell_selected)
        self.dependencies_view = DependenciesView(self._lang)
        self.findings_view = FindingsView(self._lang)

        self.tabs.addTab(self.overview_view, "")
        self.tabs.addTab(self.worksheet_view, "")
        self.tabs.addTab(self.dependencies_view, "")
        self.tabs.addTab(self.findings_view, "")
        self.splitter.addWidget(self.tabs)

        # Right Contextual Inspector Panel
        self.inspector_panel = QFrame()
        self.inspector_panel.setObjectName("InspectorPanel")
        self.inspector_panel.setMinimumWidth(230)
        self.inspector_panel.setMaximumWidth(340)
        insp_lay = QVBoxLayout(self.inspector_panel)
        insp_lay.setContentsMargins(12, 12, 12, 12)
        insp_lay.setSpacing(10)

        self.insp_cell_title = QLabel()
        self.insp_cell_title.setObjectName("SectionTitle")
        cell_form = QFormLayout()
        cell_form.setSpacing(4)
        self.insp_coord_lbl = QLabel("—")
        self.insp_kind_lbl = QLabel("—")
        self.insp_disp_val = QTextEdit()
        self.insp_disp_val.setReadOnly(True)
        self.insp_disp_val.setMaximumHeight(64)
        self.insp_formula_val = QTextEdit()
        self.insp_formula_val.setReadOnly(True)
        self.insp_formula_val.setMaximumHeight(60)
        self.insp_cache_lbl = QLabel("—")
        self.insp_cache_lbl.setWordWrap(True)
        self.insp_raw_lbl = QLabel("—")
        self.insp_raw_lbl.setWordWrap(True)

        self.lbl_coord = QLabel()
        self.lbl_kind = QLabel()
        self.lbl_disp = QLabel()
        self.lbl_formula = QLabel()
        self.lbl_cache = QLabel()
        self.lbl_raw = QLabel()
        cell_form.addRow(self.lbl_coord, self.insp_coord_lbl)
        cell_form.addRow(self.lbl_kind, self.insp_kind_lbl)
        cell_form.addRow(self.lbl_disp, self.insp_disp_val)
        cell_form.addRow(self.lbl_formula, self.insp_formula_val)
        cell_form.addRow(self.lbl_cache, self.insp_cache_lbl)
        cell_form.addRow(self.lbl_raw, self.insp_raw_lbl)

        self.insp_sheet_title = QLabel()
        self.insp_sheet_title.setObjectName("SectionTitle")
        sh_form = QFormLayout()
        sh_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        sh_form.setSpacing(6)
        self.insp_role_lbl = QLabel("—")
        self.insp_role_lbl.setWordWrap(True)
        self.insp_decl_lbl = QLabel("—")
        self.insp_decl_lbl.setWordWrap(True)
        self.insp_obs_lbl = QLabel("—")
        self.insp_obs_lbl.setWordWrap(True)
        self.insp_cov_lbl = QLabel("—")
        self.insp_ev_lbl = QLabel("—")
        self.insp_ev_lbl.setWordWrap(True)

        self.lbl_role = QLabel()
        self.lbl_decl = QLabel()
        self.lbl_obs = QLabel()
        self.lbl_cov = QLabel()
        self.lbl_ev = QLabel()
        sh_form.addRow(self.lbl_role, self.insp_role_lbl)
        sh_form.addRow(self.lbl_decl, self.insp_decl_lbl)
        sh_form.addRow(self.lbl_obs, self.insp_obs_lbl)
        sh_form.addRow(self.lbl_cov, self.insp_cov_lbl)
        sh_form.addRow(self.lbl_ev, self.insp_ev_lbl)

        insp_lay.addWidget(self.insp_cell_title)
        insp_lay.addLayout(cell_form)
        insp_lay.addSpacing(8)
        insp_lay.addWidget(self.insp_sheet_title)
        insp_lay.addLayout(sh_form)
        insp_lay.addStretch(1)
        self.splitter.addWidget(self.inspector_panel)
        self.splitter.setSizes([215, 815, 290])

        self.main_stack.addWidget(ws_container)

        # Compact Status Bar
        status = QStatusBar()
        self.setStatusBar(status)
        self.status_lbl = QLabel(tr(self._lang, "footer_note"))
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(140)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(False)
        self.cancel_btn = QPushButton()
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel_work)
        status.addWidget(self.status_lbl, 1)
        status.addPermanentWidget(self.progress_bar)
        status.addPermanentWidget(self.cancel_btn)

        self._apply_theme()
        self.retranslate()

    def _apply_theme(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_qss(self._theme))
        self.overview_view.set_theme(self._theme)
        self.worksheet_view.set_theme(self._theme)
        self.dependencies_view.set_theme(self._theme)
        self.findings_view.set_theme(self._theme)
        self.theme_btn.setText(
            tr(self._lang, "theme_dark" if self._theme == "light" else "theme_light")
        )

    def _toggle_theme(self) -> None:
        self._theme = "dark" if self._theme == "light" else "light"
        self._apply_theme()

    def _toggle_lang(self) -> None:
        self._lang = "tr" if self._lang == "en" else "en"
        self.retranslate()

    def _toggle_inspector(self, visible: bool) -> None:
        self.inspector_panel.setVisible(visible)

    def retranslate(self) -> None:
        lang = self._lang
        self.setWindowTitle(f"ExcelLens {PRODUCT_VERSION} — Workbook Explorer")
        self.open_btn.setText(tr(lang, "open_file"))
        self.extract_btn.setText(tr(lang, "extract_data"))
        self.inspector_btn.setText(tr(lang, "inspector_toggle"))
        self.theme_btn.setText(tr(lang, "theme_dark" if self._theme == "light" else "theme_light"))
        self.lang_btn.setText("TR" if lang == "en" else "EN")
        self.sheets_hdr_lbl.setText(tr(lang, "sheets_header"))
        self.sheet_filter.setPlaceholderText(tr(lang, "sheets_filter"))
        self.cancel_btn.setText(tr(lang, "cancel"))

        self.tabs.setTabText(0, tr(lang, "tab_overview"))
        self.tabs.setTabText(1, tr(lang, "tab_worksheets"))
        self.tabs.setTabText(2, tr(lang, "tab_dependencies"))
        self.tabs.setTabText(3, tr(lang, "tab_findings"))

        self.insp_cell_title.setText(tr(lang, "insp_cell_title"))
        self.insp_sheet_title.setText(tr(lang, "insp_sheet_title"))
        self.lbl_coord.setText(tr(lang, "insp_coord"))
        self.lbl_kind.setText(tr(lang, "insp_kind"))
        self.lbl_disp.setText(tr(lang, "insp_display"))
        self.lbl_formula.setText(tr(lang, "insp_formula"))
        self.lbl_cache.setText(tr(lang, "insp_cache"))
        self.lbl_raw.setText(tr(lang, "insp_raw"))
        self.lbl_role.setText(tr(lang, "insp_role"))
        self.lbl_decl.setText(tr(lang, "insp_dim_decl"))
        self.lbl_obs.setText(tr(lang, "insp_dim_obs"))
        self.lbl_cov.setText(tr(lang, "insp_coverage"))
        self.lbl_ev.setText(tr(lang, "insp_evidence"))

        self.drop_zone.retranslate(lang)
        self.overview_view.retranslate(lang)
        self.worksheet_view.retranslate(lang)
        self.dependencies_view.retranslate(lang)
        self.findings_view.retranslate(lang)
        if self._active_sheet is not None:
            self._update_sheet_inspector(self._active_sheet)

    def _browse_open(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            tr(self._lang, "select_file"),
            "",
            "Excel Workbooks (*.xlsx *.xlsm);;All Files (*.*)",
        )
        if selected:
            self.open_input(selected)

    def open_input(self, raw_source: object) -> None:
        """Resolve and validate path, clear previous workbook state, and launch Stage 1."""
        path, err = resolve_workbook_path(raw_source, lang=self._lang)
        if err is not None or path is None:
            if err is not None:
                self._present_error(err)
            return

        self.drop_zone.clear_error()
        self.controller.cancel_all()
        self._clear_workspace_state()
        self.workbook_lbl.setText(path.name)
        self.status_lbl.setText(tr(self._lang, "stage_opening"))
        self.controller.open_workbook(path, self._lang)

    def _clear_workspace_state(self) -> None:
        self._overview = None
        self._active_sheet = None
        self._findings = []
        self._edges = []
        self.extract_btn.setEnabled(False)
        self.sheet_list.clear()
        self.worksheet_view.clear()
        self.dependencies_view.clear()
        self.findings_view.clear()

    def _cancel_work(self) -> None:
        self.controller.cancel_all()
        self.status_lbl.setText(tr(self._lang, "stage_cancelled"))

    def _on_busy_changed(self, busy: bool) -> None:
        self.progress_bar.setVisible(busy)
        self.cancel_btn.setVisible(busy)

    def _on_stage_changed(self, stage_key: str) -> None:
        self.status_lbl.setText(tr(self._lang, stage_key))

    def _on_stage1_ready(self, overview: WorkbookOverview) -> None:
        self._overview = overview
        self.extract_btn.setEnabled(overview.visible_sheets > 0)
        self.workbook_lbl.setText(
            f"{overview.file_name}  ({overview.file_size_bytes / (1024 * 1024):.2f} MB)"
            if overview.file_size_bytes >= 1024 * 1024
            else f"{overview.file_name}  ({overview.file_size_bytes / 1024:.1f} KB)"
        )
        self._populate_sheet_list()
        self.overview_view.update_overview(overview, [])
        self.main_stack.setCurrentIndex(1)

        # Highlight first accessible sheet without triggering a duplicate page load
        first_acc = next((i for i, s in enumerate(overview.sheets) if s.accessible), 0 if overview.sheets else -1)
        if first_acc >= 0:
            self.sheet_list.blockSignals(True)
            self.sheet_list.setCurrentRow(first_acc)
            self.sheet_list.blockSignals(False)
            self._active_sheet = overview.sheets[first_acc]
            self.worksheet_view.set_sheet(self._active_sheet)
            self._update_sheet_inspector(self._active_sheet)
            self.tabs.setCurrentIndex(1 if self._active_sheet.accessible else 0)

    def _populate_sheet_list(self) -> None:
        self.sheet_list.blockSignals(True)
        self.sheet_list.clear()
        if self._overview is None:
            self.sheet_list.blockSignals(False)
            return
        filt = self.sheet_filter.text().strip().casefold()
        for sh in self._overview.sheets:
            if filt and filt not in sh.name.casefold():
                continue
            badge = "🔒 " if not sh.accessible else ""
            meta = (
                f"{sh.observed_rows:,}r" if sh.discovered and sh.accessible
                else sh.visibility if not sh.accessible
                else (sh.declared_dimension or "…")
            )
            item = QListWidgetItem(f"{badge}{sh.name}  [{meta}]")
            item.setData(Qt.ItemDataRole.UserRole, sh.index)
            self.sheet_list.addItem(item)
        self.sheet_list.blockSignals(False)

    def _filter_sheet_list(self) -> None:
        self._populate_sheet_list()

    def _on_sheet_row_selected(self, row: int) -> None:
        if row < 0 or self._overview is None:
            return
        item = self.sheet_list.item(row)
        if item is None:
            return
        sh_idx = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(sh_idx, int) or not (0 <= sh_idx < len(self._overview.sheets)):
            return
        sh = self._overview.sheets[sh_idx]
        self._active_sheet = sh
        self.worksheet_view.set_sheet(sh)
        self._update_sheet_inspector(sh)
        self.tabs.setCurrentIndex(1)
        if sh.accessible:
            self.controller.load_sheet_page(
                self._overview.source_path,
                self._overview,
                sh,
                0,
                self.worksheet_view.formulas_chk.isChecked(),
                None,
                self._lang,
            )

    def _on_page_requested(
        self,
        sheet_name: str,
        page_index: int,
        include_formulas: bool,
        region: RegionInfo | None,
    ) -> None:
        if self._overview is None:
            return
        sh = next((s for s in self._overview.sheets if s.name == sheet_name), None)
        if sh is None or not sh.accessible:
            return
        self.controller.load_sheet_page(
            self._overview.source_path,
            self._overview,
            sh,
            page_index,
            include_formulas,
            region,
            self._lang,
        )

    def _on_sheet_page_ready(self, page: SheetPage) -> None:
        if self._active_sheet and page.sheet_name == self._active_sheet.name:
            self.worksheet_view.set_page(page)

    def _on_sheet_discovered(self, sheet: SheetSummary) -> None:
        if self._overview is None:
            return
        # Update sidebar label & overview progressively
        for idx in range(self.sheet_list.count()):
            item = self.sheet_list.item(idx)
            if item.data(Qt.ItemDataRole.UserRole) == sheet.index:
                badge = "🔒 " if not sheet.accessible else ""
                meta = (
                    f"{sheet.observed_rows:,}r" if sheet.accessible
                    else sheet.visibility
                )
                item.setText(f"{badge}{sheet.name}  [{meta}]")
                break
        if self._active_sheet and self._active_sheet.index == sheet.index:
            self.worksheet_view.update_sheet_metadata(sheet)
            self._update_sheet_inspector(sheet)
        self.overview_view.update_overview(self._overview, self._findings)

    def _on_insights_ready(self, edges: list[DependencyEdge], findings: list[FindingItem]) -> None:
        self._edges = edges
        self._findings = findings
        if self._overview is not None:
            self.overview_view.update_overview(self._overview, findings)
            self.dependencies_view.set_dependencies(self._overview, edges)
        self.findings_view.set_findings(findings)

    def _on_cell_selected(self, cell: CellInfo | None) -> None:
        if cell is None:
            self.insp_coord_lbl.setText("—")
            self.insp_kind_lbl.setText("—")
            self.insp_disp_val.setPlainText("")
            self.insp_formula_val.setPlainText("")
            self.insp_cache_lbl.setText("—")
            self.insp_raw_lbl.setText("—")
            return
        self.insp_coord_lbl.setText(cell.coord)
        self.insp_kind_lbl.setText(cell.kind)
        self.insp_disp_val.setPlainText(cell.display)
        self.insp_formula_val.setPlainText(cell.formula or "")
        if cell.formula is not None:
            self.insp_cache_lbl.setText(
                cell.display if cell.has_cached_value else tr(self._lang, "insp_no_cache")
            )
        else:
            self.insp_cache_lbl.setText("N/A" if cell.kind == "empty" else cell.display)
        self.insp_raw_lbl.setText(cell.raw_value or ("" if cell.value is None else str(cell.value)))

    def _update_sheet_inspector(self, sh: SheetSummary) -> None:
        role_txt = tr(self._lang, f"role_{sh.role}")
        if sh.role_is_heuristic:
            role_txt += " (heuristic)" if self._lang == "en" else " (sezgisel)"
        self.insp_role_lbl.setText(role_txt)
        self.insp_decl_lbl.setText(sh.declared_dimension or "—")
        self.insp_obs_lbl.setText(
            f"{sh.observed_rows:,} rows x {sh.observed_cols} cols ({sh.populated_cells:,} cells)"
            if sh.discovered else "…"
        )
        self.insp_cov_lbl.setText(sh.coverage.capitalize())
        self.insp_ev_lbl.setText("; ".join(sh.role_evidence) if sh.role_evidence else "—")

    def _open_extract_dialog(self) -> None:
        if self._overview is None:
            return
        dlg = ExtractDialog(self._overview, self._lang, self)
        if dlg.exec() == ExtractDialog.DialogCode.Accepted and dlg.selected_destination is not None:
            self.controller.extract_data(
                self._overview.source_path,
                self._overview,
                dlg.selected_targets,
                dlg.selected_format,
                dlg.selected_destination,
                self._lang,
            )

    def _on_extract_progress(self, msg: str) -> None:
        self.status_lbl.setText(msg)

    def _on_extract_finished(self, out_path: str) -> None:
        self.status_lbl.setText(tr(self._lang, "stage_ready"))
        QMessageBox.information(
            self,
            tr(self._lang, "ext_title"),
            tr(self._lang, "ext_done", path=out_path),
        )

    def _on_error(self, err: ErrorReport) -> None:
        self._present_error(err)

    def _present_error(self, err: ErrorReport) -> None:
        self.status_lbl.setText(err.title)
        if self._overview is None:
            self.main_stack.setCurrentIndex(0)
            self.drop_zone.show_error(err)
        else:
            QMessageBox.warning(
                self,
                err.title,
                f"{err.summary}\n\n{err.corrective_action}\n\n[{err.sanitized_details}]",
            )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                self.open_input(url)
                event.acceptProposedAction()
                return
        if mime.hasText():
            self.open_input(mime.text())
            event.acceptProposedAction()
            return
        event.ignore()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.controller.shutdown()
        super().closeEvent(event)
