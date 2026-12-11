"""Unified 5-workspace main window for ExcelLens 3.2.0."""
from __future__ import annotations

from pathlib import Path
import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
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
from ..formula_ast import explain_formula, format_ast_tree, parse_formula_ast
from ..i18n import tr
from ..intelligence import analyze_single_formula_for_inspector
from ..models import (
    CellInfo,
    ErrorReport,
    FindingItem,
    FormulaRefItem,
    LineageGraph,
    PivotDetail,
    RegionInfo,
    SearchHit,
    SheetPage,
    SheetSummary,
    WorkbookIntelligence,
    WorkbookObjectItem,
    WorkbookOverview,
)
from ..reader import DEFAULT_PAGE_SIZE
from ..worker import ExplorerController
from .data_studio_view import DataStudioView
from .dependencies_view import DependenciesView
from .drop_zone import DropZoneWidget
from .extract_dialog import ExtractDialog
from .overview_view import OverviewView
from .search_dialog import SearchDialog
from .settings_dialog import SettingsDialog
from .theme import build_qss
from .worksheet_view import WorksheetView
from .xray_view import XRayView

_COORD_RE = re.compile(r"^([A-Z]{1,3})([1-9]\d*)$")


def _parse_coord_str(coord_str: str) -> tuple[int, int] | None:
    m = _COORD_RE.match(coord_str.strip().upper())
    if not m:
        return None
    c_str, r_str = m.groups()
    col = 0
    for ch in c_str:
        col = col * 26 + (ord(ch) - 64)
    return int(r_str), col


class MainWindow(QMainWindow):
    """ExcelLens 3.2.0 unified 5-workspace desktop application."""

    def __init__(self, initial_lang: str = "en") -> None:
        super().__init__()
        self._lang = initial_lang if initial_lang in ("en", "tr") else "en"
        self._theme = "light"
        self._overview: WorkbookOverview | None = None
        self._active_sheet: SheetSummary | None = None
        self._selected_cell: CellInfo | None = None
        self._intel: WorkbookIntelligence | None = None
        self._findings: list[FindingItem] = []
        self._pending_target_cell: tuple[int, str, int, int] | None = None  # (nav_seq, sheet, row, col)
        self._nav_seq = 0
        self._search_dlg: SearchDialog | None = None
        self._presentation_mode = False

        self.controller = ExplorerController(self)
        self.controller.stage_changed.connect(self._on_stage_changed)
        self.controller.stage1_ready.connect(self._on_stage1_ready)
        self.controller.sheet_page_ready.connect(self._on_sheet_page_ready)
        self.controller.sheet_discovered.connect(self._on_sheet_discovered)
        self.controller.insights_ready.connect(self._on_insights_ready)
        self.controller.intelligence_updated.connect(self._on_intelligence_updated)
        self.controller.lineage_ready.connect(self._on_lineage_ready)
        self.controller.search_batch.connect(self._on_search_batch)
        self.controller.search_finished.connect(self._on_search_finished)
        self.controller.extract_progress.connect(self._on_extract_progress)
        self.controller.extract_finished.connect(self._on_extract_finished)
        self.controller.error_occurred.connect(self._on_error)
        self.controller.busy_changed.connect(self._on_busy_changed)

        self.setAcceptDrops(True)
        self.resize(1380, 880)
        self.setMinimumSize(980, 640)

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
        tb.setSpacing(8)

        self.top_brand = QLabel("ExcelLens")
        self.top_brand.setObjectName("TopBrand")
        self.version_pill = QLabel(PRODUCT_VERSION)
        self.version_pill.setObjectName("VersionPill")

        self.workbook_lbl = QLabel("")
        self.workbook_lbl.setObjectName("Muted")

        self.open_btn = QPushButton()
        self.open_btn.clicked.connect(self._browse_open)

        self.search_btn = QPushButton()
        self.search_btn.setEnabled(False)
        self.search_btn.clicked.connect(self._open_search_dialog)

        self.extract_btn = QPushButton()
        self.extract_btn.setObjectName("PrimaryBtn")
        self.extract_btn.setEnabled(False)
        self.extract_btn.clicked.connect(self._open_extract_dialog)

        self.inspector_btn = QPushButton()
        self.inspector_btn.setCheckable(True)
        self.inspector_btn.setChecked(True)
        self.inspector_btn.toggled.connect(self._toggle_inspector)

        self.settings_btn = QPushButton()
        self.settings_btn.clicked.connect(self._open_settings_dialog)

        self.theme_btn = QPushButton()
        self.theme_btn.clicked.connect(self._toggle_theme)

        self.lang_btn = QPushButton()
        self.lang_btn.clicked.connect(self._toggle_lang)

        tb.addWidget(self.top_brand)
        tb.addWidget(self.version_pill)
        tb.addSpacing(6)
        tb.addWidget(self.workbook_lbl, 1)
        tb.addWidget(self.open_btn)
        tb.addWidget(self.search_btn)
        tb.addWidget(self.extract_btn)
        tb.addWidget(self.inspector_btn)
        tb.addWidget(self.settings_btn)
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
        self.sidebar.setMinimumWidth(190)
        self.sidebar.setMaximumWidth(300)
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

        # Central 5 Principal Workspaces
        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._on_main_tab_changed)

        # 0. Overview
        self.overview_view = OverviewView(self._lang)
        self.overview_view.dependencies_requested.connect(lambda: self.tabs.setCurrentIndex(3))
        self.overview_view.deep_scan_requested.connect(self._on_deep_scan_workbook)
        self.overview_view.finding_activated.connect(self._on_finding_activated)

        # 1. Explorer
        self.worksheet_view = WorksheetView(self._lang)
        self.worksheet_view.page_requested.connect(self._on_page_requested)
        self.worksheet_view.cell_selected.connect(self._on_cell_selected)
        self.worksheet_view.explore_lineage_requested.connect(self._on_explore_lineage_requested)
        self.worksheet_view.manual_region_requested.connect(self._on_add_manual_region)
        self.worksheet_view.deep_scan_sheet_requested.connect(self._on_inspect_further_requested)
        self.worksheet_view.xray_navigate_requested.connect(self._navigate_to_cell)

        # 2. X-Ray
        self.xray_view = XRayView(self._lang)
        self.xray_view.open_in_explorer_requested.connect(self._navigate_to_cell)
        self.xray_view.presentation_toggled.connect(self._set_presentation_mode)

        # 3. Dependencies
        self.dependencies_view = DependenciesView(self._lang)
        self.dependencies_view.navigate_to_sheet.connect(self._navigate_to_sheet)
        self.dependencies_view.navigate_to_cell.connect(self._navigate_to_cell)
        self.dependencies_view.reverse_lineage_requested.connect(self._on_reverse_lineage_requested)
        self.dependencies_view.inspect_further_requested.connect(self._on_inspect_further_requested)
        self.dependencies_view.presentation_toggled.connect(self._set_presentation_mode)

        # 4. Data Studio
        self.data_studio_view = DataStudioView(self._lang)
        self.data_studio_view.extract_requested.connect(self._open_extract_dialog)

        self.tabs.addTab(self.overview_view, "")
        self.tabs.addTab(self.worksheet_view, "")
        self.tabs.addTab(self.xray_view, "")
        self.tabs.addTab(self.dependencies_view, "")
        self.tabs.addTab(self.data_studio_view, "")
        self.splitter.addWidget(self.tabs)

        # Right Contextual Inspector Panel (Tabbed: Cell & Formula | Objects & Pivots | Sheet & Regions)
        self.inspector_panel = QFrame()
        self.inspector_panel.setObjectName("InspectorPanel")
        self.inspector_panel.setMinimumWidth(280)
        self.inspector_panel.setMaximumWidth(380)
        outer_insp = QVBoxLayout(self.inspector_panel)
        outer_insp.setContentsMargins(4, 4, 4, 4)

        self.insp_tabs = QTabWidget()
        outer_insp.addWidget(self.insp_tabs)

        # Inspector Tab 0: Cell & Formula
        cell_scroll = QScrollArea()
        cell_scroll.setWidgetResizable(True)
        cell_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        cell_scroll.setFrameShape(QFrame.Shape.NoFrame)
        cell_inner = QWidget()
        insp_lay = QVBoxLayout(cell_inner)
        insp_lay.setContentsMargins(10, 10, 10, 10)
        insp_lay.setSpacing(6)

        self.insp_cell_title = QLabel()
        self.insp_cell_title.setObjectName("SectionTitle")
        cell_form = QFormLayout()
        cell_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        cell_form.setSpacing(4)
        self.insp_coord_lbl = QLabel("—")
        self.insp_kind_lbl = QLabel("—")
        self.insp_vstate_lbl = QLabel("—")
        self.insp_region_lbl = QLabel("—")
        self.insp_region_lbl.setWordWrap(True)
        self.insp_disp_val = QTextEdit()
        self.insp_disp_val.setReadOnly(True)
        self.insp_disp_val.setMaximumHeight(48)
        self.insp_formula_val = QTextEdit()
        self.insp_formula_val.setReadOnly(True)
        self.insp_formula_val.setMaximumHeight(52)
        self.insp_cache_lbl = QLabel("—")
        self.insp_cache_lbl.setWordWrap(True)
        self.insp_raw_lbl = QLabel("—")
        self.insp_raw_lbl.setWordWrap(True)
        self.insp_fn_lbl = QLabel("—")
        self.insp_fn_lbl.setWordWrap(True)
        self.insp_cmp_lbl = QLabel("—")
        self.insp_cmp_lbl.setWordWrap(True)
        self.insp_expl_val = QTextEdit()
        self.insp_expl_val.setReadOnly(True)
        self.insp_expl_val.setMaximumHeight(68)
        self.insp_ast_toggle = QPushButton()
        self.insp_ast_toggle.setCheckable(True)
        self.insp_ast_toggle.toggled.connect(self._toggle_ast_box)
        self.insp_ast_box = QTextEdit()
        self.insp_ast_box.setReadOnly(True)
        self.insp_ast_box.setMaximumHeight(110)
        self.insp_ast_box.setVisible(False)

        self.lbl_coord = QLabel()
        self.lbl_kind = QLabel()
        self.lbl_vstate = QLabel()
        self.lbl_region = QLabel()
        self.lbl_disp = QLabel()
        self.lbl_formula = QLabel()
        self.lbl_cache = QLabel()
        self.lbl_raw = QLabel()
        self.lbl_fn = QLabel()
        self.lbl_cmp = QLabel()
        self.lbl_expl = QLabel()

        cell_form.addRow(self.lbl_coord, self.insp_coord_lbl)
        cell_form.addRow(self.lbl_kind, self.insp_kind_lbl)
        cell_form.addRow(self.lbl_vstate, self.insp_vstate_lbl)
        cell_form.addRow(self.lbl_region, self.insp_region_lbl)
        cell_form.addRow(self.lbl_disp, self.insp_disp_val)
        cell_form.addRow(self.lbl_formula, self.insp_formula_val)
        cell_form.addRow(self.lbl_cache, self.insp_cache_lbl)
        cell_form.addRow(self.lbl_raw, self.insp_raw_lbl)
        cell_form.addRow(self.lbl_fn, self.insp_fn_lbl)
        cell_form.addRow(self.lbl_cmp, self.insp_cmp_lbl)
        cell_form.addRow(self.lbl_expl, self.insp_expl_val)

        self.insp_precedents_lbl = QLabel()
        self.insp_precedents_lbl.setObjectName("KpiLabel")
        self.insp_precedents_list = QListWidget()
        self.insp_precedents_list.setMaximumHeight(95)
        self.insp_precedents_list.itemClicked.connect(self._on_precedent_clicked)

        insp_btn_row = QVBoxLayout()
        insp_btn_row.setSpacing(5)
        self.insp_lineage_btn = QPushButton()
        self.insp_lineage_btn.setObjectName("PrimaryBtn")
        self.insp_lineage_btn.setEnabled(False)
        self.insp_lineage_btn.clicked.connect(self._on_insp_explore_lineage)
        self.insp_impact_btn = QPushButton()
        self.insp_impact_btn.setEnabled(False)
        self.insp_impact_btn.clicked.connect(self._on_insp_what_depends)
        insp_btn_row.addWidget(self.insp_lineage_btn)
        insp_btn_row.addWidget(self.insp_impact_btn)

        insp_lay.addWidget(self.insp_cell_title)
        insp_lay.addLayout(cell_form)
        insp_lay.addWidget(self.insp_ast_toggle)
        insp_lay.addWidget(self.insp_ast_box)
        insp_lay.addWidget(self.insp_precedents_lbl)
        insp_lay.addWidget(self.insp_precedents_list)
        insp_lay.addLayout(insp_btn_row)
        insp_lay.addStretch(1)
        cell_scroll.setWidget(cell_inner)
        self.insp_tabs.addTab(cell_scroll, "")

        # Inspector Tab 1: Objects & Pivot Intelligence
        obj_tab = QWidget()
        obj_lay = QVBoxLayout(obj_tab)
        obj_lay.setContentsMargins(8, 8, 8, 8)
        obj_lay.setSpacing(6)
        self.obj_filter_edit = QLineEdit()
        self.obj_filter_edit.textChanged.connect(self._populate_object_inspector)
        self.obj_list = QListWidget()
        self.obj_list.currentRowChanged.connect(self._on_object_selected)
        self.obj_detail_box = QTextEdit()
        self.obj_detail_box.setReadOnly(True)
        self.obj_detail_box.setMinimumHeight(180)
        obj_lay.addWidget(self.obj_filter_edit)
        obj_lay.addWidget(self.obj_list, 1)
        obj_lay.addWidget(self.obj_detail_box, 1)
        self.insp_tabs.addTab(obj_tab, "")

        # Inspector Tab 2: Sheet Profile & Manual Regions
        sh_tab = QWidget()
        sh_lay = QVBoxLayout(sh_tab)
        sh_lay.setContentsMargins(10, 10, 10, 10)
        sh_lay.setSpacing(8)
        self.insp_sheet_title = QLabel()
        self.insp_sheet_title.setObjectName("SectionTitle")
        sh_form = QFormLayout()
        sh_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        sh_form.setSpacing(5)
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

        self.insp_deep_btn = QPushButton()
        self.insp_deep_btn.setVisible(False)
        self.insp_deep_btn.clicked.connect(self._on_insp_deep_inspect)

        self.manual_reg_title = QLabel()
        self.manual_reg_title.setObjectName("KpiLabel")
        self.manual_reg_list = QListWidget()
        self.manual_reg_list.setMaximumHeight(120)
        mr_btns = QHBoxLayout()
        self.mr_rename_btn = QPushButton()
        self.mr_rename_btn.clicked.connect(self._on_rename_manual_region)
        self.mr_remove_btn = QPushButton()
        self.mr_remove_btn.clicked.connect(self._on_remove_manual_region)
        mr_btns.addWidget(self.mr_rename_btn)
        mr_btns.addWidget(self.mr_remove_btn)

        sh_lay.addWidget(self.insp_sheet_title)
        sh_lay.addLayout(sh_form)
        sh_lay.addWidget(self.insp_deep_btn)
        sh_lay.addSpacing(8)
        sh_lay.addWidget(self.manual_reg_title)
        sh_lay.addWidget(self.manual_reg_list)
        sh_lay.addLayout(mr_btns)
        sh_lay.addStretch(1)
        self.insp_tabs.addTab(sh_tab, "")

        self.splitter.addWidget(self.inspector_panel)
        self.splitter.setSizes([200, 840, 320])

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

        # Ctrl+F Universal Search shortcut
        search_sc = QShortcut(QKeySequence.StandardKey.Find, self)
        search_sc.activated.connect(self._open_search_dialog)

        self._apply_theme()
        self.retranslate()

    def _apply_theme(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_qss(self._theme))
        self.overview_view.set_theme(self._theme)
        self.worksheet_view.set_theme(self._theme)
        self.xray_view.set_theme(self._theme)
        self.dependencies_view.set_theme(self._theme)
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

    def _set_presentation_mode(self, enabled: bool) -> None:
        self._presentation_mode = enabled
        self.sidebar.setVisible(not enabled)
        self.inspector_panel.setVisible((not enabled) and self.inspector_btn.isChecked())

    def _toggle_ast_box(self, checked: bool) -> None:
        self.insp_ast_box.setVisible(checked)

    def retranslate(self) -> None:
        lang = self._lang
        self.setWindowTitle(f"ExcelLens {PRODUCT_VERSION} — Universal Workbook Discovery")
        self.open_btn.setText(tr(lang, "open_file"))
        self.search_btn.setText(tr(lang, "search_btn"))
        self.extract_btn.setText(tr(lang, "extract_data"))
        self.inspector_btn.setText(tr(lang, "inspector_toggle"))
        self.settings_btn.setText(tr(lang, "settings_btn"))
        self.theme_btn.setText(tr(lang, "theme_dark" if self._theme == "light" else "theme_light"))
        self.lang_btn.setText("TR" if lang == "en" else "EN")
        self.sheets_hdr_lbl.setText(tr(lang, "sheets_header"))
        self.sheet_filter.setPlaceholderText(tr(lang, "sheets_filter"))
        self.cancel_btn.setText(tr(lang, "cancel"))

        # 5 Principal Workspaces
        self.tabs.setTabText(0, tr(lang, "tab_overview"))
        self.tabs.setTabText(1, tr(lang, "tab_worksheets"))
        self.tabs.setTabText(2, tr(lang, "tab_xray"))
        self.tabs.setTabText(3, tr(lang, "tab_dependencies"))
        self.tabs.setTabText(4, tr(lang, "tab_data_studio"))

        # Contextual Inspector tabs
        self.insp_tabs.setTabText(0, tr(lang, "insp_tab_cell"))
        self.insp_tabs.setTabText(1, tr(lang, "insp_tab_objects"))
        self.insp_tabs.setTabText(2, tr(lang, "insp_tab_sheet"))

        self.insp_cell_title.setText(tr(lang, "insp_cell_title"))
        self.insp_sheet_title.setText(tr(lang, "insp_sheet_title"))
        self.lbl_coord.setText(tr(lang, "insp_coord"))
        self.lbl_kind.setText(tr(lang, "insp_kind"))
        self.lbl_vstate.setText(tr(lang, "insp_value_state"))
        self.lbl_region.setText(tr(lang, "insp_region"))
        self.lbl_disp.setText(tr(lang, "insp_display"))
        self.lbl_formula.setText(tr(lang, "insp_formula"))
        self.lbl_cache.setText(tr(lang, "insp_cache"))
        self.lbl_raw.setText(tr(lang, "insp_raw"))
        self.lbl_fn.setText(tr(lang, "insp_functions"))
        self.lbl_cmp.setText(tr(lang, "insp_complexity"))
        self.lbl_expl.setText(tr(lang, "insp_explanation"))
        self.insp_ast_toggle.setText(tr(lang, "insp_ast"))
        self.insp_precedents_lbl.setText(tr(lang, "insp_precedents"))
        self.insp_lineage_btn.setText(tr(lang, "ws_explore_lineage"))
        self.insp_impact_btn.setText(tr(lang, "dep_what_depends"))
        self.insp_deep_btn.setText(tr(lang, "dep_inspect_further"))
        self.lbl_role.setText(tr(lang, "insp_role"))
        self.lbl_decl.setText(tr(lang, "insp_dim_decl"))
        self.lbl_obs.setText(tr(lang, "insp_dim_obs"))
        self.lbl_cov.setText(tr(lang, "insp_coverage"))
        self.lbl_ev.setText(tr(lang, "insp_evidence"))
        self.obj_filter_edit.setPlaceholderText(tr(lang, "insp_objects_filter"))
        self.manual_reg_title.setText(tr(lang, "manual_region_title"))
        self.mr_rename_btn.setText(tr(lang, "manual_region_rename"))
        self.mr_remove_btn.setText(tr(lang, "manual_region_remove"))

        self.drop_zone.retranslate(lang)
        self.overview_view.retranslate(lang)
        self.worksheet_view.retranslate(lang)
        self.xray_view.retranslate(lang)
        self.dependencies_view.retranslate(lang)
        self.data_studio_view.retranslate(lang)
        if self._active_sheet is not None:
            self._update_sheet_inspector(self._active_sheet)
        if self._selected_cell is not None:
            self._on_cell_selected(self._selected_cell)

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
        """Resolve and validate path, clear previous workbook state, and launch Quick + Adaptive Scan."""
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
        self._selected_cell = None
        self._intel = None
        self._findings = []
        self._pending_target_cell = None
        self.extract_btn.setEnabled(False)
        self.search_btn.setEnabled(False)
        self.sheet_list.clear()
        self.worksheet_view.clear()
        self.xray_view.set_xray_map(None)
        self.dependencies_view.clear()
        self.data_studio_view.clear()
        self.obj_list.clear()
        self.obj_detail_box.clear()
        self.manual_reg_list.clear()
        self._on_cell_selected(None)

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
        self.search_btn.setEnabled(True)
        self.workbook_lbl.setText(
            f"{overview.file_name}  ({overview.file_size_bytes / (1024 * 1024):.2f} MB)"
            if overview.file_size_bytes >= 1024 * 1024
            else f"{overview.file_name}  ({overview.file_size_bytes / 1024:.1f} KB)"
        )
        self._populate_sheet_list()
        self.overview_view.update_overview(overview, [], None)
        self.main_stack.setCurrentIndex(1)

        first_acc = next((i for i, s in enumerate(overview.sheets) if s.accessible), 0 if overview.sheets else -1)
        if first_acc >= 0:
            self.sheet_list.blockSignals(True)
            self.sheet_list.setCurrentRow(first_acc)
            self.sheet_list.blockSignals(False)
            self._active_sheet = overview.sheets[first_acc]
            self.worksheet_view.set_sheet(self._active_sheet)
            self._update_sheet_inspector(self._active_sheet)
            self.data_studio_view.set_context(self._overview, self._active_sheet)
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
        # Preserve current workspace if user is on X-Ray or Data Studio; otherwise switch to Explorer
        cur_tab = self.tabs.currentIndex()
        switch = cur_tab not in (1, 2, 4)
        self._select_and_load_sheet(sh, page_index=0, switch_tab=switch)

    def _on_main_tab_changed(self, tab_idx: int) -> None:
        # Switching tabs never restarts completed workbook analysis; reuse cached observations/X-Ray maps!
        if self._active_sheet is not None:
            if tab_idx == 2:
                self._sync_xray_for_active_sheet()
            elif tab_idx == 4:
                self.data_studio_view.set_context(self._overview, self._active_sheet)

    def _sync_xray_for_active_sheet(self) -> None:
        if self._active_sheet is None or self.controller.session is None:
            return
        xmap = self.controller.session.resources.xray_cache.get(self._active_sheet.name)
        if xmap is not None and self._intel is not None:
            # Enrich overlays with pivot & named range bounds if available
            self._attach_xray_overlays(self._active_sheet, xmap)
        self.xray_view.set_xray_map(xmap)
        self.worksheet_view.set_xray_map(xmap)

    def _attach_xray_overlays(self, sh: SheetSummary, xmap) -> None:
        from src.extractor import rectangle

        if not xmap.pivot_bounds and self._intel is not None:
            for pv in self._intel.pivots:
                if pv.sheet_name == sh.name and pv.location_ref:
                    b = rectangle(pv.location_ref)
                    if b:
                        xmap.pivot_bounds.append((pv.name, *b))
        if not xmap.named_bounds and self._overview is not None:
            for nr in self._overview.named_ranges:
                tgt = nr.target.lstrip("=")
                if "!" in tgt:
                    sh_part, _, ref_part = tgt.partition("!")
                    if sh_part.strip("'").casefold() == sh.name.casefold():
                        b = rectangle(ref_part)
                        if b:
                            xmap.named_bounds.append((nr.name, *b))
        xmap.regions = list(sh.regions)

    def _select_and_load_sheet(self, sh: SheetSummary, *, page_index: int = 0, switch_tab: bool = True) -> None:
        if self._overview is None:
            return
        self._active_sheet = sh
        for row in range(self.sheet_list.count()):
            item = self.sheet_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == sh.index:
                self.sheet_list.blockSignals(True)
                self.sheet_list.setCurrentRow(row)
                self.sheet_list.blockSignals(False)
                break
        self.worksheet_view.set_sheet(sh)
        self._update_sheet_inspector(sh)
        self._sync_xray_for_active_sheet()
        self.data_studio_view.set_context(self._overview, sh)
        if switch_tab:
            self.tabs.setCurrentIndex(1)
        if sh.accessible:
            self.controller.load_sheet_page(
                self._overview.source_path,
                self._overview,
                sh,
                page_index,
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
            if self._pending_target_cell is not None:
                seq, tgt_sh, r, c = self._pending_target_cell
                if seq == self._nav_seq and tgt_sh == page.sheet_name:
                    self._pending_target_cell = None
                    self.worksheet_view.select_cell_coord(r, c)
                elif seq < self._nav_seq:
                    self._pending_target_cell = None

    def _on_sheet_discovered(self, sheet: SheetSummary) -> None:
        if self._overview is None:
            return
        for idx in range(self.sheet_list.count()):
            item = self.sheet_list.item(idx)
            if item.data(Qt.ItemDataRole.UserRole) == sheet.index:
                badge = "🔒 " if not sheet.accessible else ""
                meta = f"{sheet.observed_rows:,}r" if sheet.accessible else sheet.visibility
                item.setText(f"{badge}{sheet.name}  [{meta}]")
                break
        if self._active_sheet and self._active_sheet.index == sheet.index:
            self.worksheet_view.update_sheet_metadata(sheet)
            self._update_sheet_inspector(sheet)
            self._sync_xray_for_active_sheet()
            self.data_studio_view.set_context(self._overview, sheet)
        self.overview_view.update_overview(self._overview, self._findings, self._intel)

    def _on_insights_ready(self, intelligence: WorkbookIntelligence) -> None:
        self._apply_intelligence(intelligence)

    def _on_intelligence_updated(self, intelligence: WorkbookIntelligence) -> None:
        self._apply_intelligence(intelligence)

    def _apply_intelligence(self, intelligence: WorkbookIntelligence) -> None:
        self._intel = intelligence
        self._findings = list(intelligence.findings)
        if self._overview is not None:
            self.overview_view.update_overview(self._overview, self._findings, intelligence)
            self.dependencies_view.set_intelligence(self._overview, intelligence)
        self._populate_object_inspector()
        if self._active_sheet is not None:
            self._update_sheet_inspector(self._active_sheet)
            self._sync_xray_for_active_sheet()
            self.data_studio_view.set_context(self._overview, self._active_sheet)
        if self._selected_cell is not None:
            self._on_cell_selected(self._selected_cell)

    def _on_lineage_ready(self, lineage: LineageGraph) -> None:
        self.dependencies_view.set_lineage_graph(lineage)
        self.tabs.setCurrentIndex(3)
        self.dependencies_view.subtabs.setCurrentIndex(1)

    def _on_cell_selected(self, cell: CellInfo | None) -> None:
        self._selected_cell = cell
        self.insp_precedents_list.clear()
        if cell is None:
            self.insp_coord_lbl.setText("—")
            self.insp_kind_lbl.setText("—")
            self.insp_vstate_lbl.setText("—")
            self.insp_region_lbl.setText("—")
            self.insp_disp_val.setPlainText("")
            self.insp_formula_val.setPlainText("")
            self.insp_cache_lbl.setText("—")
            self.insp_raw_lbl.setText("—")
            self.insp_fn_lbl.setText("—")
            self.insp_cmp_lbl.setText("—")
            self.insp_expl_val.setPlainText("")
            self.insp_ast_box.setPlainText("")
            self.insp_lineage_btn.setEnabled(False)
            self.insp_impact_btn.setEnabled(False)
            return

        self.insp_coord_lbl.setText(cell.coord)
        self.insp_kind_lbl.setText(cell.kind)
        self.insp_vstate_lbl.setText(cell.value_state)
        reg_name = "—"
        if self._active_sheet:
            for reg in self._active_sheet.regions:
                if reg.first_row <= cell.row <= reg.last_row and reg.first_col <= cell.col <= reg.last_col:
                    reg_name = f"{reg.name} [{reg.cell_range}]"
                    break
        self.insp_region_lbl.setText(reg_name)
        self.insp_disp_val.setPlainText(cell.display)
        self.insp_formula_val.setPlainText(cell.formula or "")
        if cell.formula is not None:
            self.insp_cache_lbl.setText(
                cell.display if cell.has_cached_value else tr(self._lang, "insp_no_cache")
            )
        else:
            self.insp_cache_lbl.setText("N/A" if cell.kind == "empty" else cell.display)
        self.insp_raw_lbl.setText(cell.raw_value or ("" if cell.value is None else str(cell.value)))

        can_lineage = bool(self._overview and self._intel and self._active_sheet and self._active_sheet.accessible)
        self.insp_lineage_btn.setEnabled(can_lineage and cell.formula is not None)
        self.insp_impact_btn.setEnabled(can_lineage)

        if cell.formula is not None and self._overview and self._active_sheet:
            rec = analyze_single_formula_for_inspector(cell, self._active_sheet, self._overview, self._intel)
            if rec is not None:
                self.insp_fn_lbl.setText(", ".join(rec.functions) if rec.functions else "—")
                resolved_cnt = sum(1 for r in rec.refs if r.resolution_status == "resolved")
                unres_cnt = len(rec.refs) - resolved_cnt
                self.insp_cmp_lbl.setText(
                    f"Depth {rec.depth} · {resolved_cnt} resolved / {unres_cnt} special"
                )
                for r in rec.refs[:25]:
                    prefix = "✓" if r.resolution_status == "resolved" else "⚠"
                    lbl = f"{prefix} {r.source_sheet}!{r.target_ref}" if r.source_sheet != r.target_ref else f"{prefix} {r.target_ref}"
                    it = QListWidgetItem(lbl)
                    it.setData(Qt.ItemDataRole.UserRole, r)
                    self.insp_precedents_list.addItem(it)

            ast_res = parse_formula_ast(cell.formula)
            expl = explain_formula(ast_res, self._lang)
            self.insp_expl_val.setPlainText(f"{expl.summary}\n[{expl.disclaimer}]")
            self.insp_ast_box.setPlainText("\n".join(format_ast_tree(ast_res.root)))
        else:
            self.insp_fn_lbl.setText("—")
            self.insp_cmp_lbl.setText("—")
            self.insp_expl_val.setPlainText("")
            self.insp_ast_box.setPlainText("")

    def _populate_object_inspector(self) -> None:
        self.obj_list.clear()
        if self._intel is None:
            return
        filt = self.obj_filter_edit.text().strip().casefold()
        for obj in self._intel.objects:
            if filt and filt not in obj.name.casefold() and filt not in obj.category.casefold() and filt not in obj.sheet_name.casefold():
                continue
            item = QListWidgetItem(f"[{obj.category}] {obj.sheet_name}: {obj.name}")
            item.setData(Qt.ItemDataRole.UserRole, obj)
            self.obj_list.addItem(item)

    def _on_object_selected(self, row: int) -> None:
        if row < 0:
            self.obj_detail_box.clear()
            return
        item = self.obj_list.item(row)
        obj = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(obj, WorkbookObjectItem):
            return
        lines = [
            f"ID: {obj.object_id}",
            f"Category: {obj.category}",
            f"Name: {obj.name}",
            f"Sheet: {obj.sheet_name}",
            f"Location: {obj.location_ref}",
            f"Status: {obj.status} (evidence: {obj.evidence_class})",
            f"Detail: {obj.detail}",
        ]
        if obj.upstream_refs:
            lines.append("Upstream: " + ", ".join(obj.upstream_refs[:6]))
        if obj.category == "pivot_table" and self._intel is not None:
            pv = next((p for p in self._intel.pivots if p.pivot_id == obj.object_id), None)
            if isinstance(pv, PivotDetail):
                lines.extend([
                    "",
                    "--- Pivot Intelligence (Static) ---",
                    f"Cache ID: {pv.cache_id} · Source kind: {pv.source_kind}",
                    f"Source: {pv.source_sheet or '—'} {pv.source_ref or pv.source_table or ''}",
                    f"Row fields: {', '.join(pv.row_fields) or 'None'}",
                    f"Col fields: {', '.join(pv.col_fields) or 'None'}",
                    f"Filter fields: {', '.join(pv.filter_fields) or 'None'}",
                    f"Value fields: {', '.join(f'{n} ({agg})' for n, agg in pv.value_fields) or 'None'}",
                    f"Groupings: {', '.join(pv.grouping_fields) or 'None'}",
                    f"Calculated fields: {', '.join(f'{n}={f}' for n, f in pv.calculated_fields) or 'None'}",
                    f"RefreshOnLoad: {pv.refresh_on_load} · RecordCount: {pv.record_count if pv.record_count is not None else '—'} · SaveData: {pv.save_data}",
                    f"Shared cache peers: {', '.join(pv.shared_cache_peers) or 'None'}",
                    pv.status_note or "Static metadata only; pivotCacheRecords never read.",
                ])
        self.obj_detail_box.setPlainText("\n".join(lines))

    def _on_add_manual_region(self, sheet_name: str, name: str, r1: int, c1: int, r2: int, c2: int) -> None:
        if self.controller.session is None or self._overview is None:
            return
        reg = self.controller.session.add_manual_region(sheet_name, name, r1, c1, r2, c2)
        sh = self.controller.session.get_sheet(sheet_name)
        if sh is not None:
            self.worksheet_view.update_sheet_metadata(sh)
            self._update_sheet_inspector(sh)
            self._sync_xray_for_active_sheet()
        self.status_lbl.setText(f"Added manual region: {reg.name} [{reg.cell_range}]")

    def _on_rename_manual_region(self) -> None:
        if self._active_sheet is None or self.controller.session is None:
            return
        item = self.manual_reg_list.currentItem()
        reg = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(reg, RegionInfo):
            return
        new_name, ok = QInputDialog.getText(self, tr(self._lang, "manual_region_rename"), "Name:", text=reg.name)
        if ok and new_name.strip():
            self.controller.session.rename_manual_region(self._active_sheet.name, reg.region_id, new_name.strip())
            self.worksheet_view.update_sheet_metadata(self._active_sheet)
            self._update_sheet_inspector(self._active_sheet)
            self._sync_xray_for_active_sheet()

    def _on_remove_manual_region(self) -> None:
        if self._active_sheet is None or self.controller.session is None:
            return
        item = self.manual_reg_list.currentItem()
        reg = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(reg, RegionInfo):
            return
        self.controller.session.remove_manual_region(self._active_sheet.name, reg.region_id)
        self.worksheet_view.update_sheet_metadata(self._active_sheet)
        self._update_sheet_inspector(self._active_sheet)
        self._sync_xray_for_active_sheet()

    def _on_precedent_clicked(self, item: QListWidgetItem) -> None:
        ref = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(ref, FormulaRefItem) or self._overview is None:
            return
        if ref.resolution_status == "resolved" and ref.first is not None:
            self._navigate_to_cell(ref.source_sheet, ref.first[0], ref.first[1])

    def _on_insp_explore_lineage(self) -> None:
        if self._active_sheet and self._selected_cell and self._selected_cell.formula is not None:
            self._on_explore_lineage_requested(
                self._active_sheet.name, self._selected_cell.row, self._selected_cell.col
            )

    def _on_insp_what_depends(self) -> None:
        if self._active_sheet and self._selected_cell:
            self._on_reverse_lineage_requested(
                self._active_sheet.name, self._selected_cell.row, self._selected_cell.col
            )

    def _on_explore_lineage_requested(self, sheet_name: str, row: int, col: int) -> None:
        if self._intel is None:
            return
        self.dependencies_view.focus_formula_lineage(sheet_name, row, col)
        self.tabs.setCurrentIndex(3)

    def _on_reverse_lineage_requested(self, sheet_name: str, row: int, col: int) -> None:
        if self._overview is None or self._intel is None:
            return
        self.controller.run_reverse_lineage(
            self._overview.source_path,
            self._overview,
            self._intel,
            sheet_name,
            row,
            col,
            self._lang,
        )

    def _on_deep_scan_workbook(self) -> None:
        if self._overview is None:
            return
        self.controller.deep_inspect_sheet(
            self._overview.source_path,
            self._overview,
            self._intel,
            None,
            self._lang,
        )

    def _on_inspect_further_requested(self, sheet_name: str) -> None:
        if self._overview is None:
            return
        self.controller.deep_inspect_sheet(
            self._overview.source_path,
            self._overview,
            self._intel,
            sheet_name,
            self._lang,
        )

    def _on_insp_deep_inspect(self) -> None:
        if self._active_sheet:
            self._on_inspect_further_requested(self._active_sheet.name)

    def _navigate_to_sheet(self, sheet_name: str) -> None:
        if self._overview is None:
            return
        sh = next((s for s in self._overview.sheets if s.name == sheet_name), None)
        if sh is not None:
            self._nav_seq += 1
            self._pending_target_cell = None
            self._select_and_load_sheet(sh, page_index=0, switch_tab=True)

    def _navigate_to_cell(self, sheet_name: str, row: int, col: int) -> None:
        if self._overview is None:
            return
        sh = next((s for s in self._overview.sheets if s.name == sheet_name and s.accessible), None)
        if sh is None:
            return
        self._nav_seq += 1
        seq = self._nav_seq
        target_page = max(0, (row - 1) // DEFAULT_PAGE_SIZE)
        self.tabs.setCurrentIndex(1)
        if (
            self._active_sheet is not None
            and self._active_sheet.name == sh.name
            and self.worksheet_view._page is not None
            and self.worksheet_view._page.page_index == target_page
            and self.worksheet_view._page.region_filter is None
        ):
            self._pending_target_cell = None
            self.worksheet_view.select_cell_coord(row, col)
        else:
            self._pending_target_cell = (seq, sh.name, row, col)
            self._select_and_load_sheet(sh, page_index=target_page, switch_tab=True)

    def _on_finding_activated(self, sheet_name: str, coord_str: str) -> None:
        if coord_str:
            pos = _parse_coord_str(coord_str)
            if pos:
                self._navigate_to_cell(sheet_name, pos[0], pos[1])
                return
        self._navigate_to_sheet(sheet_name)

    def _open_search_dialog(self) -> None:
        if self._overview is None:
            return
        if self._search_dlg is None:
            self._search_dlg = SearchDialog(self._lang, self)
            self._search_dlg.search_requested.connect(self._on_search_requested)
            self._search_dlg.cancel_requested.connect(self.controller.cancel_search)
            self._search_dlg.hit_activated.connect(self._on_search_hit_activated)
        self._search_dlg.focus_query()
        self._search_dlg.show()
        self._search_dlg.raise_()

    def _on_search_requested(self, query: str, scope: str, categories: object) -> None:
        cats = categories if isinstance(categories, set) else None
        active_nm = self._active_sheet.name if self._active_sheet else None
        self.controller.run_search(self._intel, query, scope, active_nm, cats, self._lang)

    def _on_search_batch(self, batch: list[SearchHit]) -> None:
        if self._search_dlg is not None:
            self._search_dlg.append_batch(batch)

    def _on_search_finished(self, results: list[SearchHit]) -> None:
        if self._search_dlg is not None:
            self._search_dlg.finish_search(results)

    def _on_search_hit_activated(self, hit: SearchHit) -> None:
        if hit.row is not None and hit.col is not None:
            self._navigate_to_cell(hit.sheet_name, hit.row, hit.col)
        elif hit.sheet_name and hit.sheet_name != "Workbook":
            self._navigate_to_sheet(hit.sheet_name)

    def _open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self.controller.resources, self._lang, self)
        if dlg.exec() == SettingsDialog.DialogCode.Accepted and dlg.result_config is not None:
            self.controller.update_resource_config(dlg.result_config)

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
        cov_key = f"coverage_{sh.coverage}"
        self.insp_cov_lbl.setText(tr(self._lang, cov_key) if sh.discovered else "…")
        self.insp_ev_lbl.setText("; ".join(sh.role_evidence) if sh.role_evidence else "—")
        self.insp_deep_btn.setVisible(
            sh.accessible and sh.discovered and sh.coverage in ("leading_region", "partial")
        )

        self.manual_reg_list.clear()
        for reg in sh.regions:
            if reg.is_manual:
                it = QListWidgetItem(f"{reg.name} [{reg.cell_range}]")
                it.setData(Qt.ItemDataRole.UserRole, reg)
                self.manual_reg_list.addItem(it)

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
                allow_overwrite=dlg.allow_overwrite,
                escape_csv_formulas=dlg.escape_csv_formulas,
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
        if err.code == "source_changed":
            self.controller.cancel_all()
            self._clear_workspace_state()
            self.main_stack.setCurrentIndex(0)
            self.drop_zone.show_error(err)
            return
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
