"""Unified 5-workspace Precision Bento shell for ExcelLens v3.3.0."""
from __future__ import annotations

from pathlib import Path
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton,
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
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from src.version import PRODUCT_VERSION

from ..diagnostics import is_network_input, resolve_workbook_path
from ..export import ExtractionTarget
from ..export_modes import (
    ExportResult,
    export_analytical,
    export_canonical,
    export_insights,
    export_relational,
)
from ..formula_ast import explain_formula, format_ast_tree, parse_formula_ast
from ..i18n import (
    fmt_int,
    localize_cell_kind,
    localize_coverage,
    localize_object_category,
    localize_value_state,
    tr,
)
from ..intelligence import analyze_single_formula_for_inspector
from ..interpretation import project_region
from ..presentation import present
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
from ..reconstruction import BlueprintResult, export_blueprint
from ..transforms import transform_plan_from_working_view
from ..working_view import WorkingViewPageResult, WorkingViewState
from ..worker import ExplorerController, WorkbookReadyBundle
from .data_studio_view import DataStudioView
from .dependencies_view import DependenciesView
from .drop_zone import DropZoneWidget
from .blueprint_dialog import BlueprintDialog, show_blueprint_result
from .extract_dialog import ExportViewDialog, ExtractDialog
from .icons import make_icon
from .loading_view import LoadingScreenWidget
from .overview_view import OverviewView
from .search_dialog import SearchDialog
from .settings_dialog import SettingsDialog
from .sql_explorer_widget import SqlExplorerDialog
from .theme import PALETTES, apply_palette, apply_typography, base_app_qss, build_qss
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
    """ExcelLens v3.3.0 unified Precision Bento 5-workspace desktop application."""

    def __init__(self, initial_lang: str = "en") -> None:
        super().__init__()
        _app = QApplication.instance()
        if isinstance(_app, QApplication) and not _app.property("excellens_typography"):
            apply_typography(_app)  # once, before widgets exist
            _app.setProperty("excellens_typography", True)
        self._lang = initial_lang if initial_lang in ("en", "tr") else "en"
        self._stage = "footer_note"
        self._opening = self._stopping = False
        self._priority_sheet = None
        try:
            from importlib.resources import files as _pkg_files

            _icon_path = Path(str(_pkg_files("src") / "assets" / "excellens.svg"))
        except Exception:
            _icon_path = Path(__file__).resolve().parents[2] / "assets" / "excellens.svg"
        if not _icon_path.exists():
            _icon_path = Path(__file__).resolve().parents[2] / "assets" / "excellens.svg"
        self.setWindowIcon(QIcon(str(_icon_path)))
        self._theme = "light"
        self._overview: WorkbookOverview | None = None
        self._active_sheet: SheetSummary | None = None
        self._selected_cell: CellInfo | None = None
        self._intel: WorkbookIntelligence | None = None
        self._findings: list[FindingItem] = []
        self._pending_target_cell: tuple[int, str, int, int] | None = None
        self._nav_seq = 0
        self._search_dlg: SearchDialog | None = None
        self._sql_dlg: SqlExplorerDialog | None = None
        self._presentation_mode = False
        self._inspector_user_override: bool | None = None  # remembers manual toggle per session
        self._dirty_tabs: set[int] = set()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(150)
        self._refresh_timer.timeout.connect(self._flush_coalesced_updates)

        self._activity_timer = QTimer(self)
        self._activity_timer.setInterval(120)
        self._activity_timer.timeout.connect(self._refresh_action_state)
        self.controller = ExplorerController(self)
        self.controller.stage_changed.connect(self._on_stage_changed)
        self.controller.loading_progress.connect(self._on_loading_progress)
        self.controller.workbook_ready.connect(self._on_workbook_ready)
        self.controller.open_terminal.connect(self._on_open_terminal)
        self.controller.input_resolved.connect(self._on_input_resolved)
        self.controller.pending_names.connect(self._show_pending_names)
        self.controller.stage1_ready.connect(self._on_stage1_ready)
        self.controller.coverage_ready.connect(self._on_coverage_ready)
        self._pending_selection = None
        self.controller.sheet_page_ready.connect(self._on_sheet_page_ready)
        self.controller.working_view_ready.connect(self._on_working_view_ready)
        self.controller.distinct_values_ready.connect(self._on_distinct_values_ready)
        self.controller.sheet_discovered.connect(self._on_sheet_discovered)
        self.controller.insights_ready.connect(self._on_insights_ready)
        self.controller.intelligence_updated.connect(self._on_intelligence_updated)
        self.controller.lineage_ready.connect(self._on_lineage_ready)
        self.controller.search_batch.connect(self._on_search_batch)
        self.controller.search_finished.connect(self._on_search_finished)
        self.controller.profile_ready.connect(self._on_profile_ready)
        self.controller.multivariate_ready.connect(self._on_multivariate_ready)
        self.controller.relations_ready.connect(self._on_relations_ready)
        self.controller.transform_ready.connect(self._on_transform_ready)
        self.controller.sql_result_ready.connect(self._on_sql_result_ready)
        self.controller.extract_progress.connect(self._on_extract_progress)
        self.controller.extract_finished.connect(self._on_extract_finished)
        self.controller.export_result_ready.connect(self._on_export_result_ready)
        self.controller.error_occurred.connect(self._on_error)
        self.controller.busy_changed.connect(self._on_busy_changed)

        self.setAcceptDrops(True)
        self.resize(1366, 800)
        self.setMinimumSize(1024, 640)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Compact 48px Header
        self.top_bar = QFrame()
        self.top_bar.setObjectName("TopBar")
        self.top_bar.setFixedHeight(48)
        tb = QHBoxLayout(self.top_bar)
        tb.setContentsMargins(12, 6, 12, 6)
        tb.setSpacing(8)

        self.sidebar_btn = QPushButton()
        self.sidebar_btn.setProperty("variant", "icon")
        self.sidebar_btn.setCheckable(True)
        self.sidebar_btn.setChecked(True)
        self.sidebar_btn.toggled.connect(self._toggle_sidebar)

        self.top_brand = QLabel("ExcelLens")
        self.top_brand.setObjectName("TopBrand")
        self.version_pill = QLabel(PRODUCT_VERSION)
        self.version_pill.setObjectName("VersionPill")

        self.workbook_lbl = QLabel("")
        self.workbook_lbl.setObjectName("Muted")
        self.workbook_lbl.setMinimumWidth(60)

        self.open_btn = QPushButton()
        self.open_btn.setProperty("variant", "ghost")
        self.open_btn.clicked.connect(self._browse_open)

        self.search_btn = QPushButton()
        self.search_btn.setProperty("variant", "ghost")
        self.search_btn.setEnabled(False)
        self.search_btn.clicked.connect(self._open_search_dialog)

        self.extract_btn = QPushButton()
        self.extract_btn.setObjectName("PrimaryBtn")
        self.extract_btn.setEnabled(False)
        self.extract_btn.clicked.connect(self._open_extract_dialog)

        self.inspector_btn = QPushButton()
        self.inspector_btn.setProperty("variant", "ghost")
        self.inspector_btn.setCheckable(True)
        self.inspector_btn.setChecked(False)
        self.inspector_btn.toggled.connect(self._on_inspector_toggled)

        # Overflow menu consolidating Settings, Theme, and Language cleanly
        self.more_btn = QToolButton()
        self.more_btn.setProperty("variant", "icon")
        self.more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_menu = QMenu(self.more_btn)
        self.more_btn.setMenu(self.more_menu)
        self.act_theme = QAction(self)
        self.act_theme.triggered.connect(self._toggle_theme)
        self.act_lang = QAction(self)
        self.act_lang.triggered.connect(self._toggle_lang)
        self.act_settings = QAction(self)
        self.act_settings.triggered.connect(self._open_settings_dialog)
        self.more_menu.addAction(self.act_theme)
        self.more_menu.addAction(self.act_lang)
        self.more_menu.addSeparator()
        self.more_menu.addAction(self.act_settings)
        self.validate_all = self.more_menu.addAction("", lambda: self._validate_sheet("*"))
        self.validate_all.setVisible(False)

        tb.addWidget(self.sidebar_btn)
        self.about_action = self.more_menu.addAction("ExcelLens", self._show_about)
        brand = QLabel()
        brand.setPixmap(self.windowIcon().pixmap(28, 28))
        tb.addWidget(brand)
        tb.addWidget(self.top_brand)
        tb.addWidget(self.version_pill)
        tb.addSpacing(4)
        tb.addWidget(self.workbook_lbl, 1)
        tb.addWidget(self.open_btn)
        tb.addWidget(self.search_btn)
        tb.addWidget(self.extract_btn)
        tb.addWidget(self.inspector_btn)
        tb.addWidget(self.more_btn)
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
        ws_lay.setSpacing(6)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        ws_lay.addWidget(self.splitter, 1)

        # Left Worksheet Sidebar (collapsible, graceful elision, zero horizontal scrollbar)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setMinimumWidth(185)
        self.sidebar.setMaximumWidth(290)
        sb_lay = QVBoxLayout(self.sidebar)
        sb_lay.setContentsMargins(8, 10, 8, 8)
        sb_lay.setSpacing(6)

        self.sheets_hdr_lbl = QLabel()
        self.sheets_hdr_lbl.setObjectName("SectionTitle")
        self.sheet_filter = QLineEdit()
        self.sheet_filter.setClearButtonEnabled(True)
        self._sheet_filter_icon = self.sheet_filter.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition)
        self.sheet_filter.setClearButtonEnabled(True)
        self.sheet_filter.textChanged.connect(self._filter_sheet_list)
        self.sheet_list = QListWidget()
        self.sheet_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sheet_list.setTextElideMode(Qt.TextElideMode.ElideRight)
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
        self.overview_view.blueprint_requested.connect(self._open_blueprint_dialog)
        self.overview_view.finding_activated.connect(self._on_finding_activated)

        # 1. Explorer
        self.worksheet_view = WorksheetView(self._lang)
        self.worksheet_view.set_distinct_provider(self._collect_distinct_for_dialog)
        self.worksheet_view.distinct_values_requested.connect(self._on_distinct_values_requested)
        self.worksheet_view.distinct_values_cancelled.connect(self.controller.cancel_distinct)
        self.worksheet_view.page_requested.connect(self._on_page_requested)
        self.worksheet_view.working_view_requested.connect(self._on_working_view_requested)
        self.worksheet_view.export_view_requested.connect(self._on_export_view_requested)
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
        self.controller.relation_status.connect(self.data_studio_view.relation_status)
        self.data_studio_view.extract_requested.connect(self._open_extract_dialog)
        self.data_studio_view.profile_requested.connect(self._on_ds_profile_requested)
        self.data_studio_view.multivariate_requested.connect(self._on_ds_multivariate_requested)
        self.data_studio_view.relations_requested.connect(self._on_ds_relations_requested)
        self.data_studio_view.transform_requested.connect(self._on_ds_transform_requested)
        self.data_studio_view.export_mode_requested.connect(self._on_ds_export_requested)
        self.data_studio_view.sql_explorer_requested.connect(self._open_sql_explorer)
        self.data_studio_view.semantic_role_overridden.connect(self._on_ds_role_override)

        self.tabs.addTab(self.overview_view, "")
        self.tabs.addTab(self.worksheet_view, "")
        self.tabs.addTab(self.xray_view, "")
        self.tabs.addTab(self.dependencies_view, "")
        self.tabs.addTab(self.data_studio_view, "")
        self.splitter.addWidget(self.tabs)

        # Right Contextual Inspector Panel (hidden by default on Overview)
        self.inspector_panel = QFrame()
        self.inspector_panel.setObjectName("InspectorPanel")
        self.inspector_panel.setMinimumWidth(275)
        self.inspector_panel.setMaximumWidth(390)
        self.inspector_panel.setVisible(False)
        outer_insp = QVBoxLayout(self.inspector_panel)
        outer_insp.setContentsMargins(6, 6, 6, 6)

        self.insp_tabs = QTabWidget()
        outer_insp.addWidget(self.insp_tabs)

        # Inspector Tab 0: Contextual Cell Inspector
        cell_scroll = QScrollArea()
        cell_scroll.setWidgetResizable(True)
        cell_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        cell_scroll.setFrameShape(QFrame.Shape.NoFrame)
        cell_inner = QWidget()
        insp_lay = QVBoxLayout(cell_inner)
        insp_lay.setContentsMargins(10, 10, 10, 10)
        insp_lay.setSpacing(8)

        # Header Strip: Coord + Type Pill + Value State Pill + Copy
        hdr_strip = QHBoxLayout()
        hdr_strip.setSpacing(6)
        self.insp_coord_lbl = QLabel("—")
        self.insp_coord_lbl.setObjectName("CoordBadge")
        self.insp_kind_lbl = QLabel("—")
        self.insp_kind_lbl.setObjectName("BadgePill")
        self.insp_copy_btn = QPushButton()
        self.insp_copy_btn.setEnabled(False)
        self.insp_copy_btn.clicked.connect(self._copy_inspector_value)
        hdr_strip.addWidget(self.insp_coord_lbl)
        hdr_strip.addWidget(self.insp_kind_lbl)
        hdr_strip.addStretch(1)
        hdr_strip.addWidget(self.insp_copy_btn)
        insp_lay.addLayout(hdr_strip)

        self.insp_vstate_lbl = QLabel("—")
        self.insp_vstate_lbl.setObjectName("Muted")
        self.insp_empty_prompt = QLabel()
        self.insp_empty_prompt.setObjectName("Muted")
        self.insp_empty_prompt.setWordWrap(True)
        insp_lay.addWidget(self.insp_vstate_lbl)
        insp_lay.addWidget(self.insp_empty_prompt)

        # Value & Region Card
        self.insp_val_card = QFrame()
        self.insp_val_card.setObjectName("SubCard")
        vc_lay = QFormLayout(self.insp_val_card)
        vc_lay.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        vc_lay.setContentsMargins(10, 8, 10, 8)
        vc_lay.setSpacing(5)
        self.lbl_region = QLabel()
        self.insp_region_lbl = QLabel("—")
        self.insp_region_lbl.setWordWrap(True)
        self.insp_region_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_disp = QLabel()
        self.insp_disp_val = QLabel("—")
        self.insp_disp_val.setWordWrap(True)
        self.insp_disp_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_raw = QLabel()
        self.insp_raw_lbl = QLabel("—")
        self.insp_raw_lbl.setWordWrap(True)
        self.insp_raw_lbl.setObjectName("Mono")
        self.insp_raw_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        vc_lay.addRow(self.lbl_region, self.insp_region_lbl)
        vc_lay.addRow(self.lbl_disp, self.insp_disp_val)
        vc_lay.addRow(self.lbl_raw, self.insp_raw_lbl)
        insp_lay.addWidget(self.insp_val_card)

        # Formula-Only Section (hidden automatically when non-formula cell selected)
        self.insp_formula_section = QFrame()
        self.insp_formula_section.setObjectName("SubCard")
        self.insp_formula_section.setVisible(False)
        fs_lay = QVBoxLayout(self.insp_formula_section)
        fs_lay.setContentsMargins(10, 8, 10, 8)
        fs_lay.setSpacing(6)

        self.lbl_formula = QLabel()
        self.lbl_formula.setObjectName("KpiLabel")
        self.insp_formula_val = QPlainTextEdit()
        self.insp_formula_val.setObjectName("Mono")
        self.insp_formula_val.setReadOnly(True)
        self.insp_formula_val.setMaximumHeight(66)

        f_meta = QFormLayout()
        f_meta.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        f_meta.setSpacing(4)
        self.lbl_cache = QLabel()
        self.insp_cache_lbl = QLabel("—")
        self.insp_cache_lbl.setWordWrap(True)
        self.insp_cache_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_fn = QLabel()
        self.insp_fn_lbl = QLabel("—")
        self.insp_fn_lbl.setWordWrap(True)
        self.lbl_cmp = QLabel()
        self.insp_cmp_lbl = QLabel("—")
        self.insp_cmp_lbl.setWordWrap(True)
        f_meta.addRow(self.lbl_cache, self.insp_cache_lbl)
        f_meta.addRow(self.lbl_fn, self.insp_fn_lbl)
        f_meta.addRow(self.lbl_cmp, self.insp_cmp_lbl)

        self.lbl_expl = QLabel()
        self.lbl_expl.setObjectName("KpiLabel")
        self.insp_expl_val = QLabel("")
        self.insp_expl_val.setWordWrap(True)
        self.insp_expl_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.insp_ast_toggle = QPushButton()
        self.insp_ast_toggle.setCheckable(True)
        self.insp_ast_toggle.toggled.connect(self._toggle_ast_box)
        self.insp_ast_box = QPlainTextEdit()
        self.insp_ast_box.setObjectName("Mono")
        self.insp_ast_box.setReadOnly(True)
        self.insp_ast_box.setMaximumHeight(115)
        self.insp_ast_box.setVisible(False)

        self.insp_precedents_lbl = QLabel()
        self.insp_precedents_lbl.setObjectName("KpiLabel")
        self.insp_precedents_list = QListWidget()
        self.insp_precedents_list.setMaximumHeight(96)
        self.insp_precedents_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.insp_precedents_list.itemClicked.connect(self._on_precedent_clicked)

        fs_lay.addWidget(self.lbl_formula)
        fs_lay.addWidget(self.insp_formula_val)
        fs_lay.addLayout(f_meta)
        fs_lay.addWidget(self.lbl_expl)
        fs_lay.addWidget(self.insp_expl_val)
        fs_lay.addWidget(self.insp_ast_toggle)
        fs_lay.addWidget(self.insp_ast_box)
        fs_lay.addWidget(self.insp_precedents_lbl)
        fs_lay.addWidget(self.insp_precedents_list)
        insp_lay.addWidget(self.insp_formula_section)

        insp_btn_row = QVBoxLayout()
        insp_btn_row.setSpacing(6)
        self.insp_lineage_btn = QPushButton()
        self.insp_lineage_btn.setObjectName("PrimaryBtn")
        self.insp_lineage_btn.setVisible(False)
        self.insp_lineage_btn.clicked.connect(self._on_insp_explore_lineage)
        self.insp_impact_btn = QPushButton()
        self.insp_impact_btn.setVisible(False)
        self.insp_impact_btn.clicked.connect(self._on_insp_what_depends)
        insp_btn_row.addWidget(self.insp_lineage_btn)
        insp_btn_row.addWidget(self.insp_impact_btn)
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
        self.obj_filter_edit.setClearButtonEnabled(True)
        self.obj_filter_edit.textChanged.connect(self._populate_object_inspector)
        self.obj_list = QListWidget()
        self.obj_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.obj_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.obj_list.currentRowChanged.connect(self._on_object_selected)
        self.obj_detail_box = QPlainTextEdit()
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
        self.manual_reg_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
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
        sh_lay.addSpacing(6)
        sh_lay.addWidget(self.manual_reg_title)
        sh_lay.addWidget(self.manual_reg_list)
        sh_lay.addLayout(mr_btns)
        sh_lay.addStretch(1)
        self.insp_tabs.addTab(sh_tab, "")

        self.splitter.addWidget(self.inspector_panel)
        self.splitter.setSizes([205, 860, 300])

        self.main_stack.addWidget(ws_container)

        # Staged loading screen with truthful stage descriptions, determinate progress, and responsive Cancel.
        self.loading_view = LoadingScreenWidget(self._lang)
        self.loading_view.cancel_requested.connect(self._cancel_work)
        self.loading_page = self.loading_view
        self.loading_cancel = self.loading_view.cancel_btn
        self.main_stack.addWidget(self.loading_view)

        # Unobtrusive Status Bar
        status = QStatusBar()
        self.setStatusBar(status)
        self.status_lbl = QLabel(tr(self._lang, "footer_note"))
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(130)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(False)
        self.cancel_btn = QPushButton()
        self.cancel_btn.setProperty("variant", "danger")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel_work)
        status.addWidget(self.status_lbl, 1)
        status.addPermanentWidget(self.progress_bar)
        status.addPermanentWidget(self.cancel_btn)

        # Mouse clicks do not move keyboard focus onto buttons (no lingering focus rings, tables keep focus);
        # Tab navigation still reaches them and shows the focus state.
        for _btn in self.findChildren(QAbstractButton):
            if _btn.focusPolicy() == Qt.FocusPolicy.StrongFocus:
                _btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)

        # Keyboard Shortcuts
        QShortcut(QKeySequence.StandardKey.Find, self).activated.connect(self._open_search_dialog)
        QShortcut(QKeySequence.StandardKey.Open, self).activated.connect(self._browse_open)
        QShortcut(QKeySequence("Ctrl+B"), self).activated.connect(self.sidebar_btn.toggle)
        QShortcut(QKeySequence("Ctrl+I"), self).activated.connect(self.inspector_btn.toggle)

        self._apply_theme()
        self.retranslate()
        self.open_btn.setFocus()
        self.tabs.setEnabled(False)
        QShortcut(QKeySequence("Ctrl+G"), self).activated.connect(self._go_to)
        self.worksheet_view.go_btn.clicked.connect(self._go_to)

    def _show_about(self) -> None:
        msg = QMessageBox(self)
        msg.setWindowTitle(self.about_action.text())
        msg.setIconPixmap(self.windowIcon().pixmap(72, 72))
        msg.setText(f"ExcelLens {PRODUCT_VERSION}")
        msg.setInformativeText(tr(self._lang, "footer_note") +
            "\n\nUses Qt, PySide6 and Shiboken under LGPLv3. See THIRD_PARTY_NOTICES.txt.")
        msg.exec()

    def _go_to(self) -> None:
        sheet = self._active_sheet
        if not sheet or not sheet.accessible or self._stopping:
            return
        prompt = "Hücre veya satır (D42, 42)" if self._lang == "tr" else "Cell or row (D42, 42)"
        addr, ok = QInputDialog.getText(self, "Ctrl+G", prompt)
        if not ok:
            return
        addr = addr.strip().replace("$", "")
        pos = _parse_coord_str("A" + addr if addr.isdecimal() else addr) if len(addr) <= 10 else None
        if pos and pos[0] <= 1048576 and pos[1] <= 16384:
            self._navigate_to_cell(sheet.name, *pos)
        else:
            QMessageBox.warning(self, "Ctrl+G", "A1 – XFD1048576")

    def _apply_theme(self) -> None:
        """Bounded theme switch: palette + window-scoped component stylesheet; no data work is triggered.

        The component sheet is applied to this window (menus, popups and dialogs are parented here), not to
        the application: an application-wide sheet repolishes every widget in the process. Background analysis
        is held at its checkpoints meanwhile so repolish callbacks are not starved of the GIL.
        """
        app = QApplication.instance()
        with self.controller.ui_priority():
            self.setUpdatesEnabled(False)
            try:
                if isinstance(app, QApplication):
                    apply_palette(app, self._theme)
                    if app.styleSheet() != base_app_qss():
                        app.setStyleSheet(base_app_qss())
                self.setStyleSheet(build_qss(self._theme))
                self._apply_theme_icons()
            finally:
                self.setUpdatesEnabled(True)

    def _apply_theme_icons(self) -> None:
        pal = PALETTES.get(self._theme, PALETTES["light"])
        ic = pal["ink"]
        self.sidebar_btn.setIcon(make_icon("sidebar", ic))
        self.open_btn.setIcon(make_icon("open", ic))
        self.search_btn.setIcon(make_icon("search", ic))
        self.extract_btn.setIcon(make_icon("extract", pal["on_primary"]))
        self.inspector_btn.setIcon(make_icon("inspector", ic))
        self.more_btn.setIcon(make_icon("more", ic))
        self.act_theme.setIcon(make_icon("theme_dark" if self._theme == "light" else "theme_light", ic))
        self.act_settings.setIcon(make_icon("settings", ic))
        self.insp_copy_btn.setIcon(make_icon("copy", ic))
        self._sheet_filter_icon.setIcon(make_icon("search", pal["muted"]))

        self.overview_view.set_theme(self._theme)
        self.worksheet_view.set_theme(self._theme)
        self.xray_view.set_theme(self._theme)
        self.dependencies_view.set_theme(self._theme)
        self.data_studio_view.set_theme(self._theme)
        self.loading_view.set_theme(self._theme)

    def _toggle_theme(self) -> None:
        self._theme = "dark" if self._theme == "light" else "light"
        self._apply_theme()
        self._update_menu_texts()

    def _toggle_lang(self) -> None:
        self._lang = "tr" if self._lang == "en" else "en"
        self.retranslate()

    def _toggle_sidebar(self, visible: bool) -> None:
        self.sidebar.setVisible(visible and not self._presentation_mode)

    def _on_inspector_toggled(self, visible: bool) -> None:
        self._inspector_user_override = visible
        self.inspector_panel.setVisible(visible and not self._presentation_mode)

    def _sync_contextual_inspector(self, tab_idx: int) -> None:
        if not hasattr(self, "inspector_panel"):
            return
        if self._presentation_mode:
            self.inspector_panel.setVisible(False)
            return
        if self._inspector_user_override is not None:
            vis = self._inspector_user_override
        else:
            # Auto-hide on Overview/Dependencies/Data Studio; show in Explorer/X-Ray
            vis = tab_idx in (1, 2) and self.width() >= 1450
        self.inspector_btn.blockSignals(True)
        self.inspector_btn.setChecked(vis)
        self.inspector_btn.blockSignals(False)
        self.inspector_panel.setVisible(vis)

    def _set_presentation_mode(self, enabled: bool) -> None:
        self._presentation_mode = enabled
        self.sidebar.setVisible((not enabled) and self.sidebar_btn.isChecked())
        self.inspector_panel.setVisible((not enabled) and self.inspector_btn.isChecked())

    def _toggle_ast_box(self, checked: bool) -> None:
        self.insp_ast_box.setVisible(checked)

    def _update_menu_texts(self) -> None:
        lang = self._lang
        next_theme = tr(lang, "theme_dark" if self._theme == "light" else "theme_light")
        self.act_theme.setText(("Temayı değiştir → " if lang == "tr" else "Switch theme → ") + next_theme)
        self.act_lang.setText("Dili değiştir → English" if lang == "tr" else "Switch language → Türkçe")
        self.act_settings.setText(tr(lang, "settings_btn"))

    def retranslate(self) -> None:
        lang = self._lang
        self.setWindowTitle(f"ExcelLens {PRODUCT_VERSION} — Universal Workbook Discovery")
        self.sidebar_btn.setToolTip(tr(lang, "sidebar_toggle") + " (Ctrl+B)")
        self.open_btn.setText(tr(lang, "open_file"))
        self.open_btn.setToolTip(tr(lang, "open_file") + " (Ctrl+O)")
        self.search_btn.setText(tr(lang, "search_btn"))
        self.search_btn.setToolTip(tr(lang, "search_btn") + " (Ctrl+F)")
        self.extract_btn.setText(tr(lang, "extract_data"))
        self.inspector_btn.setText(tr(lang, "inspector_toggle"))
        self.inspector_btn.setToolTip(tr(lang, "inspector_toggle") + " (Ctrl+I)")
        self.more_btn.setToolTip(tr(lang, "more_actions"))
        self.more_btn.setAccessibleName(tr(lang, "more_actions"))
        self.sidebar_btn.setAccessibleName(tr(lang, "sidebar_toggle"))
        self.validate_all.setText("Tüm sayfaları doğrula" if lang == "tr" else "Validate all worksheets")
        self.about_action.setText("ExcelLens hakkında" if lang == "tr" else "About ExcelLens")
        self._on_stage_changed(self._stage)
        self._update_menu_texts()

        self.sheets_hdr_lbl.setText(tr(lang, "sheets_header"))
        self.sheet_filter.setPlaceholderText(tr(lang, "sheets_filter"))
        self.cancel_btn.setText(tr(lang, "cancel"))
        self.loading_cancel.setText(tr(lang, "cancel"))

        self.tabs.setTabText(0, tr(lang, "tab_overview"))
        self.tabs.setTabText(1, tr(lang, "tab_worksheets"))
        self.tabs.setTabText(2, tr(lang, "tab_xray"))
        self.tabs.setTabText(3, tr(lang, "tab_dependencies"))
        self.tabs.setTabText(4, tr(lang, "tab_data_studio"))

        self.insp_tabs.setTabText(0, tr(lang, "insp_tab_cell"))
        self.insp_tabs.setTabText(1, tr(lang, "insp_tab_objects"))
        self.insp_tabs.setTabText(2, tr(lang, "insp_tab_sheet"))

        self.insp_copy_btn.setText(tr(lang, "insp_copy_val"))
        self.insp_empty_prompt.setText(tr(lang, "insp_no_cell"))
        self.insp_sheet_title.setText(tr(lang, "insp_sheet_title"))
        self.lbl_region.setText(tr(lang, "insp_region"))
        self.lbl_disp.setText(tr(lang, "insp_display"))
        self.lbl_raw.setText(tr(lang, "insp_raw"))
        self.lbl_formula.setText(tr(lang, "insp_formula"))
        self.lbl_cache.setText(tr(lang, "insp_cache"))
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
        self.loading_view.retranslate(lang)
        self.overview_view.retranslate(lang)
        self.worksheet_view.retranslate(lang)
        self.xray_view.retranslate(lang)
        self.dependencies_view.retranslate(lang)
        self.data_studio_view.retranslate(lang)
        self._populate_sheet_list()
        self._populate_object_inspector()
        if self._active_sheet is not None:
            self._update_sheet_inspector(self._active_sheet)
        if self._selected_cell is not None:
            self._on_cell_selected(self._selected_cell)

    def _browse_open(self) -> None:
        if self._opening or self._stopping:
            return
        selected, _ = QFileDialog.getOpenFileName(
            self,
            tr(self._lang, "select_file"),
            "",
            "Excel Workbooks (*.xlsx *.xlsm);;All Files (*.*)",
        )
        if selected:
            self.open_input(selected)

    def _validate_sheet(self, name: str) -> None:
        if not self._overview or self._opening or self._stopping:
            return
        self._pending_selection = None if name == "*" else name
        self.status_lbl.setText("Doğrulama bekleniyor" if self._lang == "tr" else "Validation pending")
        self.controller.validate_pending(self._lang, name)

    def _on_coverage_ready(self, overview):
        self._overview = overview
        self.data_studio_view.set_context(overview, self._active_sheet, self._intel)
        self.validate_all.setVisible(
            any(sheet.restriction_reason == "validation_pending" for sheet in overview.sheets)
        )
        self.extract_btn.setEnabled(overview.visible_sheets > 0)
        self._populate_sheet_list()
        self.overview_view.update_overview(overview, self._findings, None)
        pending, self._pending_selection = self._pending_selection, None
        selected = self.controller.session.get_sheet(pending) if pending else None
        if selected is None and (not self._active_sheet or not self._active_sheet.accessible):
            selected = self.controller.session.initial_sheet()
        if selected and selected.accessible:
            self._select_and_load_sheet(selected, switch_tab=True)
        elif pending:
            self.status_lbl.setText(tr(self._lang, "coverage_restricted"))

    def open_input(self, raw_source: object, *, priority_sheet: str | None = None) -> None:
        """Resolve and validate path, clear previous workbook state, and launch Quick + Adaptive Scan."""
        if self._opening or self._stopping:
            return
        if is_network_input(raw_source):
            self._opening = True
            self._priority_sheet = priority_sheet
            self.open_btn.setEnabled(False)
            self.drop_zone.clear_error()
            self.loading_view.begin("")
            self.main_stack.setCurrentWidget(self.loading_page)
            self._on_stage_changed("loading_stage_verify")
            self.loading_view.update_progress({"detail": tr(self._lang, "loading_io_access"), "io": True})
            self.controller.resolve_input(raw_source, self._lang)
            return
        path, err = resolve_workbook_path(raw_source, lang=self._lang)
        if err is not None or path is None:
            if err is not None:
                self._present_error(err)
            return
        try:
            file_sz: int | None = path.stat().st_size
        except OSError:
            file_sz = None
        self._begin_open(path, file_sz, priority_sheet)

    def _on_input_resolved(self, path: object, file_sz: object, err: object) -> None:
        """Continue opening a network workbook, or return to the previous view with its error."""
        if not self._opening or self._stopping:
            return
        self._opening = False
        self.loading_view.stop()
        self.open_btn.setEnabled(True)
        if path is None:
            self.main_stack.setCurrentIndex(0 if self._overview is None else 1)
            self._refresh_action_state()
            if err is not None:
                self._present_error(err)
            return
        self._begin_open(path, file_sz, self._priority_sheet, resume=True)

    def _begin_open(
        self, path: Path, file_sz: int | None, priority_sheet: str | None, *, resume: bool = False,
    ) -> None:
        self.drop_zone.clear_error()
        self._opening = True
        self.open_btn.setEnabled(False)
        self._clear_workspace_state()
        self.loading_view.begin(path.name, file_sz, resume=resume)
        self.main_stack.setCurrentWidget(self.loading_page)
        self.workbook_lbl.setText(path.name)
        self.workbook_lbl.setToolTip(path.name)
        self._on_stage_changed("loading_stage_verify")
        self._pending_selection = None
        self._priority_sheet = priority_sheet
        if priority_sheet:
            self.controller.open_workbook(path, self._lang, priority_sheet=priority_sheet)
        else:
            self.controller.open_workbook(path, self._lang)

    def _clear_workspace_state(self) -> None:
        self._dirty_tabs.clear()
        self.validate_all.setVisible(False)
        self.sheet_filter.clear()
        self._refresh_timer.stop()
        self.tabs.setEnabled(False)
        self.workbook_lbl.clear()
        self.workbook_lbl.setToolTip("")
        for dialog in (self._search_dlg, self._sql_dlg):
            if dialog:
                dialog.close()
                dialog.deleteLater()
        self._search_dlg = self._sql_dlg = None
        self._overview = None
        self._active_sheet = None
        self._selected_cell = None
        self._intel = None
        self._findings = []
        self._pending_target_cell = None
        self._inspector_user_override = None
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
        if any(job[3] == "relations" for job in self.controller._active_jobs.values()):
            self.data_studio_view.relation_status(tr(self._lang, "stage_cancelled"))
        if self._stopping:
            return
        self._stopping = True
        self.tabs.setEnabled(False)
        self.open_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)
        self.loading_cancel.setEnabled(False)
        self.search_btn.setEnabled(False)
        self.extract_btn.setEnabled(False)
        self.sidebar.setEnabled(False)
        self.inspector_panel.setEnabled(False)
        self.controller.cancel_all()
        if self._opening:
            self.loading_view.set_cancelling()
        self._on_stage_changed("stage_cancelled")
        self._wait_for_stop()

    def _wait_for_stop(self) -> None:
        if self.controller._live_threads:
            QTimer.singleShot(30, self._wait_for_stop)
            return
        self._stopping = self._opening = False
        self.loading_view.stop()
        self.cancel_btn.setEnabled(True)
        self.sidebar.setEnabled(True)
        self.inspector_panel.setEnabled(True)
        self.open_btn.setEnabled(True)
        self._on_busy_changed(False)
        if self._sql_dlg is not None:
            self._sql_dlg.set_error(tr(self._lang, "stage_cancelled"))
        if self._overview is None:
            self._clear_workspace_state()
            self.main_stack.setCurrentIndex(0)
        else:
            self.main_stack.setCurrentIndex(1)
            self.tabs.setEnabled(True)
            self.search_btn.setEnabled(True)
            self.extract_btn.setEnabled(self._overview.visible_sheets > 0)
        self._on_stage_changed("stage_cancelled")

    def _on_busy_changed(self, busy: bool) -> None:
        busy = busy or self._stopping
        self.progress_bar.setVisible(busy)
        self.cancel_btn.setVisible(busy)
        self._refresh_action_state()
        if busy:
            self._activity_timer.start()
        else:
            self._activity_timer.stop()

    def _refresh_action_state(self) -> None:
        jobs = [(task.op_name, lane) for _, task, ev, lane, _ in self.controller._active_jobs.values()
                if not ev.is_set()]
        operations = {op for op, _ in jobs}
        lanes = {lane for _, lane in jobs}
        studio = self.data_studio_view
        ready = bool(self._overview and not self._opening and not self._stopping)
        can_export = ready and "export" not in lanes and bool(self._overview.visible_sheets)
        self.extract_btn.setEnabled(can_export)
        studio.extract_btn.setEnabled(can_export)
        self.overview_view.blueprint_btn.setEnabled(can_export)
        studio.exp_run_btn.setEnabled(can_export and "transform_preview" not in operations)
        self.worksheet_view.export_view_btn.setEnabled(can_export and "page" not in lanes)
        self.overview_view.deep_scan_btn.setEnabled(ready and "primary" not in lanes and "analytics" not in lanes)
        studio.prof_run_btn.setEnabled(ready and "analytics" not in lanes)
        studio.rel_discover_btn.setEnabled(ready and "relations" not in lanes)
        studio.apply_step.setEnabled(ready and bool(studio.column.count()) and "transform_preview" not in operations)
        studio.sql_btn.setEnabled(ready and "sql" not in lanes)
        self.act_settings.setEnabled(not lanes and not self._stopping)
        if (self._sql_dlg and self._sql_dlg.property("stopping") and
                not any(lane == "sql" for _, _, _, lane, _ in self.controller._active_jobs.values())):
            self._sql_dlg.setProperty("stopping", False)
            self._sql_dlg.set_error(tr(self._lang, "stage_cancelled"))

    def _on_stage_changed(self, stage_key: str) -> None:
        self._stage = stage_key
        text = tr(self._lang, stage_key)
        if self._stopping:
            text = tr(self._lang, "loading_cancelling")
        self.status_lbl.setText(text)

    def _on_loading_progress(self, payload: object) -> None:
        if self._opening and not self._stopping and isinstance(payload, dict):
            self.loading_view.update_progress(payload)

    def _on_open_terminal(self, state: str) -> None:
        if state == "cancelled" and self._opening and not self._stopping:
            self._stopping = True
            self._wait_for_stop()

    def _on_workbook_ready(self, bundle: WorkbookReadyBundle) -> None:
        if self._stopping:
            bundle.session.request_close()
            return
        self._opening = False
        self.loading_view.stop()
        overview = bundle.overview
        self._overview = overview
        self._intel = bundle.intelligence
        self._findings = list(bundle.intelligence.findings)
        self._active_sheet = bundle.initial_sheet

        self.open_btn.setEnabled(True)
        self.tabs.setEnabled(True)
        self.search_btn.setEnabled(True)
        self.extract_btn.setEnabled(overview.visible_sheets > 0)
        self.validate_all.setVisible(any(s.restriction_reason == "validation_pending" for s in overview.sheets))

        sz_txt = (
            f"{overview.file_size_bytes / (1024 * 1024):.2f} MB"
            if overview.file_size_bytes >= 1024 * 1024
            else f"{overview.file_size_bytes / 1024:.1f} KB"
        )
        self.workbook_lbl.setText(f"{overview.file_name} · {sz_txt}")
        self.workbook_lbl.setToolTip(
            f"{overview.file_name} ({sz_txt}) · backend={bundle.backend} ({bundle.backend_reason}) · rev={bundle.revision}"
        )

        # Eagerly populate all 5 workspaces on the shared snapshot revision before declaring Ready
        self._populate_sheet_list()
        self._populate_object_inspector()

        # Tab 0: Overview
        self.overview_view.update_overview(overview, self._findings, self._intel)

        # Tab 1: Explorer
        if self._active_sheet is not None:
            for row in range(self.sheet_list.count()):
                item = self.sheet_list.item(row)
                if item.data(Qt.ItemDataRole.UserRole) == self._active_sheet.index:
                    self.sheet_list.blockSignals(True)
                    self.sheet_list.setCurrentRow(row)
                    self.sheet_list.blockSignals(False)
                    break
            self.worksheet_view.set_sheet(self._active_sheet)
            self._update_sheet_inspector(self._active_sheet)
            if bundle.initial_page is not None and bundle.initial_page.sheet_name == self._active_sheet.name:
                self.worksheet_view.set_page(bundle.initial_page)

        # Tab 2: X-Ray
        self._sync_xray_for_active_sheet()

        # Tab 3: Dependencies
        self.dependencies_view.set_intelligence(overview, self._intel)

        # Tab 4: Data Studio
        self.data_studio_view.set_context(overview, self._active_sheet, self._intel)
        self.data_studio_view.apply_initial_preparation(
            bundle.initial_profile,
            bundle.initial_relations,
            bundle.eligible_datasets,
        )

        self._dirty_tabs.clear()
        target_tab = 1 if (self._priority_sheet and self._active_sheet is not None) else 0
        self.tabs.setCurrentIndex(target_tab)
        self._sync_contextual_inspector(target_tab)
        self.main_stack.setCurrentIndex(1)
        self._refresh_action_state()

    def _show_pending_names(self, names):
        return

    def _on_stage1_ready(self, overview: WorkbookOverview) -> None:
        self._opening = False
        self.open_btn.setEnabled(True)
        self.tabs.setEnabled(True)
        self._overview = overview
        self.extract_btn.setEnabled(overview.visible_sheets > 0)
        self.search_btn.setEnabled(True)
        sz_txt = (
            f"{overview.file_size_bytes / (1024 * 1024):.2f} MB"
            if overview.file_size_bytes >= 1024 * 1024
            else f"{overview.file_size_bytes / 1024:.1f} KB"
        )
        self.workbook_lbl.setText(f"{overview.file_name} · {sz_txt}")
        self.workbook_lbl.setToolTip(f"{overview.file_name} ({sz_txt})")
        self._populate_sheet_list()
        self.overview_view.update_overview(overview, [], None)
        self.main_stack.setCurrentIndex(1)

        self.validate_all.setVisible(any(s.restriction_reason == "validation_pending" for s in overview.sheets))
        initial = self.controller.session.initial_sheet() if self.controller.session else None
        requested = initial.index if initial else None
        first_acc = requested if requested is not None else next(
            (i for i, s in enumerate(overview.sheets) if s.accessible), 0 if overview.sheets else -1)
        if first_acc >= 0:
            self.sheet_list.blockSignals(True)
            self.sheet_list.setCurrentRow(first_acc)
            self.sheet_list.blockSignals(False)
            self._active_sheet = overview.sheets[first_acc]
            self.worksheet_view.set_sheet(self._active_sheet)
            self._update_sheet_inspector(self._active_sheet)
            self.data_studio_view.set_context(self._overview, self._active_sheet)
        if self._pending_selection:
            chosen = self.controller.session.get_sheet(self._pending_selection)
            if chosen and chosen.accessible:
                self._select_and_load_sheet(chosen, switch_tab=True)
            elif chosen and chosen.restriction_reason != "validation_pending":
                self._pending_selection = None
                self.status_lbl.setText(tr(self._lang, "coverage_restricted"))
        # Show the authorized initial page as soon as its model arrives.
        tab = 1 if requested is not None else 0
        self.tabs.setCurrentIndex(tab)
        self._sync_contextual_inspector(tab)
        self._refresh_action_state()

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
                f"{fmt_int(self._lang, sh.observed_rows)}r" if sh.discovered and sh.accessible
                else tr(self._lang, "coverage_restricted") if not sh.accessible
                else (sh.declared_dimension or "…")
            )
            pending = sh.restriction_reason == "validation_pending"
            if pending:
                badge = "◷ "
                meta = "Doğrula" if self._lang == "tr" else "Validate"
            item = QListWidgetItem(f"{badge}{sh.name}  [{meta}]")
            item.setData(Qt.ItemDataRole.UserRole, sh.index)
            if pending:
                item.setToolTip(f"{sh.name} · {meta}")
            elif sh.accessible:
                item.setToolTip(f"{sh.name} · {sh.declared_dimension or meta}")
            else:
                item.setToolTip(f"{sh.alias}: {sh.restriction_reason}")
            self.sheet_list.addItem(item)
            if self._active_sheet and self._active_sheet.index == sh.index:
                self.sheet_list.setCurrentItem(item)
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
        cur_tab = self.tabs.currentIndex()
        switch = cur_tab not in (1, 2, 4)
        self._select_and_load_sheet(sh, switch_tab=switch, restore=True)

    def _on_main_tab_changed(self, tab_idx: int) -> None:
        self._sync_contextual_inspector(tab_idx)
        if tab_idx == 4 and tab_idx not in self._dirty_tabs and self._active_sheet is not None:
            self.data_studio_view.set_context(self._overview, self._active_sheet, self._intel)
        self._flush_tab_if_dirty(tab_idx)

    def _sync_xray_for_active_sheet(self) -> None:
        if self._active_sheet is None or self.controller.session is None:
            return
        xmap = self.controller.session.resources.xray_cache.get(self._active_sheet.name)
        if xmap is not None:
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

    def _select_and_load_sheet(self, sh: SheetSummary, *, page_index: int = 0, switch_tab: bool = True, restore: bool = False) -> None:
        if self._overview is None:
            return
        if sh.restriction_reason == "validation_pending":
            self._validate_sheet(sh.name)
            return
        self._pending_selection = None
        if self._sql_dlg is not None and self._active_sheet is not sh:
            self.controller.cancel_lane("sql")
            self._sql_dlg.close()
            self._sql_dlg.deleteLater()
            self._sql_dlg = None
        self._on_cell_selected(None)
        self._active_sheet = sh
        for row in range(self.sheet_list.count()):
            item = self.sheet_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == sh.index:
                self.sheet_list.blockSignals(True)
                self.sheet_list.setCurrentRow(row)
                self.sheet_list.blockSignals(False)
                break
        self.controller.cancel_lane("page")
        self.worksheet_view.set_sheet(sh, restore=restore)
        self._update_sheet_inspector(sh)
        self._sync_xray_for_active_sheet()
        self.data_studio_view.set_context(self._overview, sh, self._intel)
        if switch_tab:
            self.tabs.setCurrentIndex(1)
        if sh.accessible and restore:
            self.worksheet_view._request_working_or_page(self.worksheet_view._page_index)
        elif sh.accessible:
            self.controller.load_sheet_page(
                self._overview.source_path,
                self._overview,
                sh,
                page_index,
                self.worksheet_view.formulas_chk.isChecked(),
                None,
                self._lang,
            )

    def _collect_distinct_for_dialog(self, sh: SheetSummary, col_index: int, region: RegionInfo | None):
        # Cache-only non-blocking lookup; misses are fetched asynchronously via _on_distinct_values_requested
        if self.controller.session is None or self.controller.session.closed:
            return None
        reg_id = region.region_id if region else ""
        return self.controller.session.resources.observation_cache.get(
            ("distinct", sh.name, col_index, reg_id, 25_000)
        )

    def _on_distinct_values_requested(self, sh: SheetSummary, col_index: int, region: RegionInfo | None) -> None:
        self.controller.request_distinct_values(sh, col_index, region, self._lang)

    def _on_distinct_values_ready(self, sample: object) -> None:
        self.worksheet_view.on_distinct_values_ready(sample)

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

    def _on_working_view_requested(
        self,
        sheet_name: str,
        state: object,
        page_index: int,
        include_formulas: bool,
    ) -> None:
        if self._overview is None or not isinstance(state, WorkingViewState):
            return
        sh = next((s for s in self._overview.sheets if s.name == sheet_name), None)
        if sh is None or not sh.accessible:
            return
        self.controller.load_working_view(sh, state, page_index, include_formulas, self._lang)

    def _on_working_view_ready(self, res: object) -> None:
        if isinstance(res, WorkingViewPageResult) and self._active_sheet and res.page.sheet_name == self._active_sheet.name:
            self.worksheet_view.set_working_view_result(res)

    def _on_export_view_requested(
        self,
        sheet_name: str,
        state: object,
        matched_rows: int,
        inspected_rows: int,
        scope_truncated: bool,
    ) -> None:
        if self._overview is None or not isinstance(state, WorkingViewState):
            return
        sh = next((s for s in self._overview.sheets if s.name == sheet_name), None)
        if sh is None or not sh.accessible:
            return
        dlg = ExportViewDialog(
            self._overview,
            sh,
            state,
            matched_rows,
            inspected_rows,
            scope_truncated,
            self._lang,
            self,
        )
        if dlg.exec() == ExportViewDialog.DialogCode.Accepted and dlg.selected_destination is not None:
            self.controller.export_current_working_view(
                self._overview,
                sh,
                state,
                dlg.selected_format,
                dlg.selected_destination,
                self._lang,
                include_source_row=dlg.include_source_row,
                allow_overwrite=dlg.allow_overwrite,
                escape_csv_formulas=dlg.escape_csv_formulas,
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

    def _flush_tab_if_dirty(self, tab_idx: int) -> None:
        if tab_idx not in self._dirty_tabs:
            return
        self._dirty_tabs.discard(tab_idx)
        if self._overview is None:
            return
        if tab_idx == 0:
            self.overview_view.update_overview(self._overview, self._findings, self._intel)
        elif tab_idx == 2:
            self._sync_xray_for_active_sheet()
        elif tab_idx == 3 and self._intel is not None:
            self.dependencies_view.set_intelligence(self._overview, self._intel)
        elif tab_idx == 4:
            self.data_studio_view.set_context(self._overview, self._active_sheet, self._intel)

    def _flush_coalesced_updates(self) -> None:
        self._flush_tab_if_dirty(self.tabs.currentIndex())

    def _on_sheet_discovered(self, sheet: SheetSummary) -> None:
        if self._overview is None or sheet.restriction_reason == "validation_pending":
            return
        for idx in range(self.sheet_list.count()):
            item = self.sheet_list.item(idx)
            if item.data(Qt.ItemDataRole.UserRole) == sheet.index:
                badge = "🔒 " if not sheet.accessible else ""
                meta = (
                    f"{fmt_int(self._lang, sheet.observed_rows)}r"
                    if sheet.accessible
                    else tr(self._lang, "coverage_restricted")
                )
                item.setText(f"{badge}{sheet.name}  [{meta}]")
                break
        if self._active_sheet and self._active_sheet.index == sheet.index:
            self.worksheet_view.update_sheet_metadata(sheet)
            self._update_sheet_inspector(sheet)
        self._dirty_tabs.update((0, 2, 4))
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _on_insights_ready(self, intelligence: WorkbookIntelligence) -> None:
        self._apply_intelligence(intelligence)

    def _on_intelligence_updated(self, intelligence: WorkbookIntelligence) -> None:
        self._apply_intelligence(intelligence)

    def _apply_intelligence(self, intelligence: WorkbookIntelligence) -> None:
        self._intel = intelligence
        self._findings = list(intelligence.findings)
        self._populate_sheet_list()
        self._populate_object_inspector()
        if self._active_sheet is not None:
            self._update_sheet_inspector(self._active_sheet)
        if self._selected_cell is not None:
            self._on_cell_selected(self._selected_cell)
        self._dirty_tabs.update((0, 2, 3, 4))
        self._flush_tab_if_dirty(self.tabs.currentIndex())

    # --- P04 Data Studio & SQL Explorer handlers ---

    def _on_ds_profile_requested(self, sheet: object, region: object, proj_mode: object, hdr_row: object) -> None:
        if isinstance(sheet, SheetSummary):
            self._profile_owner = self.data_studio_view._profile_key
            self.controller.run_statistical_profile(
                sheet,
                region if isinstance(region, RegionInfo) else None,
                str(proj_mode) if proj_mode else None,
                int(hdr_row) if isinstance(hdr_row, int) else None,
                self._intel,
                self._lang,
                committed=self.data_studio_view.committed_plan(),
            )

    def _on_profile_ready(self, payload: object) -> None:
        if isinstance(payload, tuple) and len(payload) == 2:
            self.data_studio_view.receive_analysis("profile", self._profile_owner, payload)

    def _on_ds_multivariate_requested(self, ds: object, prof: object) -> None:
        self._mv_owner = self.data_studio_view._profile_key
        self.controller.run_multivariate_analysis(ds, prof, self._lang)

    def _on_multivariate_ready(self, mv: object) -> None:
        self.data_studio_view.receive_analysis("multivariate", self._mv_owner, mv)

    def _on_ds_relations_requested(self, target_regions: object) -> None:
        if self._overview is not None:
            studio = self.data_studio_view
            spec = studio.relation_request(target_regions)
            if spec is None:
                studio.rel_cov_lbl.setText("No eligible partner")
                return
            targets, committed, exact = spec
            self.controller.run_relational_discovery(
                self._overview, targets, self._lang, committed=committed, exact=exact)

    def _on_relations_ready(self, report: object) -> None:
        self.data_studio_view.restore_relations()

    def _on_ds_transform_requested(self, sheet: object, plan: object, page_idx: int, full_scope: bool) -> None:
        if isinstance(sheet, SheetSummary):
            self._preview_owner = self.data_studio_view._profile_key
            self.controller.run_transform_preview(sheet, plan, page_idx, full_scope, self._lang)

    def _on_transform_ready(self, res: object) -> None:
        self.data_studio_view.receive_analysis("preview", self._preview_owner, res)

    def _on_ds_role_override(self, sheet_name: str, region_id: str, col_header: str, new_role: str) -> None:
        if self.controller.session is None or self._active_sheet is None:
            return
        self.controller.session.semantic_role_overrides[(sheet_name, region_id, col_header)] = new_role
        self.data_studio_view.set_context(self._overview, self._active_sheet, self._intel)
        self.data_studio_view._request_profile()

    def sync_working_view_to_studio(self) -> None:
        if self._active_sheet is None or self.worksheet_view._wv_state is None:
            return
        plan = transform_plan_from_working_view(self.worksheet_view._wv_state, self._active_sheet)
        self.data_studio_view.sync_plan_from_explorer(plan)

    def _on_ds_export_requested(self, spec: dict) -> None:
        if self.controller.session is None or self._overview is None:
            return
        sess = self.controller.session
        ov = self._overview
        intel = self._intel
        mode = spec["mode"]
        fmt = spec["format"]
        dest = spec["destination"]

        def _export_fn(cancel_ev, prog_cb):
            if mode == "canonical":
                return export_canonical(
                    sess, ov, ov.sheets, fmt, dest,
                    allow_overwrite=spec["allow_overwrite"],
                    escape_csv_formulas=spec["escape_csv_formulas"],
                    cancel_event=cancel_ev,
                    progress_cb=prog_cb,
                )
            if mode == "analytical":
                return export_analytical(
                    sess, ov, spec["sheet"], spec["plan"], fmt, dest,
                    full_scope=spec["full_scope"],
                    accept_partial=spec["accept_partial"],
                    include_source_row=spec["include_source_row"],
                    allow_overwrite=spec["allow_overwrite"],
                    escape_csv_formulas=spec["escape_csv_formulas"],
                    cancel_event=cancel_ev,
                    progress_cb=prog_cb,
                )
            if mode == "relational":
                targets = []
                for sh in ov.sheets:
                    if not sh.accessible:
                        continue
                    regs = [r for r in sh.regions if r.region_kind in ("conventional_table", "merged_header", "multi_level_header", "repeated_block", "manual")]
                    if regs:
                        for rg in regs:
                            targets.append(ExtractionTarget(sheet=sh, region=rg))
                    else:
                        targets.append(ExtractionTarget(sheet=sh, region=None))
                return export_relational(
                    sess, ov, targets, spec.get("relations"), fmt, dest,
                    full_scope=spec["full_scope"],
                    accept_partial=spec["accept_partial"],
                    allow_overwrite=spec["allow_overwrite"],
                    cancel_event=cancel_ev,
                    progress_cb=prog_cb,
                )
            return export_insights(
                ov, intel, spec.get("profile"), spec.get("relations"), fmt, dest,
                allow_overwrite=spec["allow_overwrite"],
                cancel_event=cancel_ev,
                progress_cb=prog_cb,
            )

        self.controller.run_intelligent_export(_export_fn, self._lang)

    def _on_export_result_ready(self, res: object) -> None:
        if isinstance(res, BlueprintResult):
            self.status_lbl.setText(tr(self._lang, "stage_ready"))
            show_blueprint_result(self, self._lang, res)
            return
        if isinstance(res, ExportResult):
            self.data_studio_view.set_export_result(res)
            self.status_lbl.setText(tr(self._lang, "stage_ready"))
            QMessageBox.information(
                self,
                tr(self._lang, "ext_title"),
                tr(self._lang, "ext_done", path=str(res.output_path)),
            )

    def _open_sql_explorer(self) -> None:
        if self.controller.session is None or self._overview is None:
            return
        if self._sql_dlg is None:
            self._sql_dlg = SqlExplorerDialog(self._lang, self)
            self._sql_dlg.query_requested.connect(
                lambda eng, sql, dbp, dss, mx: self.controller.run_sql_query(eng, sql, dbp, dss, mx, self._lang)
            )
            self._sql_dlg.cancel_requested.connect(lambda: self.controller.cancel_lane("sql"))
        if self._stopping:
            return
        active = self._active_sheet
        selected = self.data_studio_view._dataset
        session = self.controller.session
        sheets = sorted((sh for sh in self._overview.sheets if sh.accessible), key=lambda sh: sh is not active)
        self._sql_dlg.show()
        self._sql_dlg.raise_()
        self._sql_dlg.begin_loading()

        def _load(task):
            # Materialize the selected profile first. Only the worker reads additional scopes.
            datasets = {}
            session.verify_source_unchanged()
            if selected and active and selected.sheet_name == active.name:
                datasets[active.name] = selected
            for sh in sheets:
                if task.cancel_event.is_set() or len(datasets) >= 8:
                    break
                if selected and sh is active and sh.name in datasets:
                    continue
                regs = [r for r in sh.regions if r.region_kind in ("conventional_table", "merged_header", "manual")]
                for region in regs[:4] or [None]:
                    if task.cancel_event.is_set() or len(datasets) >= 8:
                        break
                    name = f"{sh.name}_{region.name}" if region else sh.name
                    if name not in datasets:
                        datasets[name] = project_region(session, sh, region=region, projection_mode="typed_table",
                                                        cancel_event=task.cancel_event)
            session.verify_source_unchanged()
            if not task.cancel_event.is_set():
                task.sql_result_ready.emit(task.session_gen, task.job_id, datasets)

        self.controller._spawn(self._lang, "sql", "sql_datasets", _load, yield_for_interactive=True)

    def _on_sql_result_ready(self, res: object) -> None:
        if self._sql_dlg is not None:
            if isinstance(res, dict):
                self._sql_dlg.set_datasets(res)
                return
            self._sql_dlg.set_result(res)  # type: ignore[arg-type]

    def _on_lineage_ready(self, lineage: LineageGraph) -> None:
        self.dependencies_view.set_lineage_graph(lineage)
        self.tabs.setCurrentIndex(3)
        self.dependencies_view.subtabs.setCurrentIndex(1)

    def _copy_inspector_value(self) -> None:
        if self._selected_cell is None:
            return
        txt = self._selected_cell.formula or self._selected_cell.display or ""
        if txt:
            QApplication.clipboard().setText(txt)

    def _on_cell_selected(self, cell: CellInfo | None) -> None:
        self._selected_cell = cell
        self.insp_precedents_list.clear()
        if cell is None:
            self.insp_coord_lbl.setText("—")
            self.insp_kind_lbl.setText("—")
            self.insp_vstate_lbl.setText("")
            self.insp_empty_prompt.setVisible(True)
            self.insp_val_card.setVisible(False)
            self.insp_formula_section.setVisible(False)
            self.insp_copy_btn.setEnabled(False)
            self.insp_lineage_btn.setVisible(False)
            self.insp_impact_btn.setVisible(False)
            return

        self.insp_empty_prompt.setVisible(False)
        self.insp_val_card.setVisible(True)
        self.insp_copy_btn.setEnabled(True)
        self.insp_coord_lbl.setText(cell.coord)
        self.insp_kind_lbl.setText(localize_cell_kind(self._lang, cell.kind))
        self.insp_vstate_lbl.setText(
            f"{tr(self._lang, 'insp_value_state')}: {localize_value_state(self._lang, cell.value_state)}"
        )

        reg_name = "—"
        if self._active_sheet:
            for reg in self._active_sheet.regions:
                if reg.first_row <= cell.row <= reg.last_row and reg.first_col <= cell.col <= reg.last_col:
                    reg_name = f"{reg.name} [{reg.cell_range}]"
                    break
        self.insp_region_lbl.setText(reg_name)

        shown = present(cell)
        self.insp_disp_val.setTextFormat(Qt.TextFormat.PlainText)
        self.insp_raw_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.insp_disp_val.setText(shown if shown else localize_value_state(self._lang, cell.value_state))
        raw_txt = cell.raw_value if cell.raw_value is not None else ("" if cell.value is None else str(cell.value))
        # Exact stored value stays visible whenever the presentation differs from it.
        show_raw = bool(raw_txt and raw_txt != shown)
        self.lbl_raw.setVisible(show_raw)
        self.insp_raw_lbl.setVisible(show_raw)
        if show_raw:
            self.insp_raw_lbl.setText(raw_txt)

        has_formula = cell.formula is not None
        self.insp_formula_section.setVisible(has_formula)
        can_lineage = bool(self._overview and self._intel and self._active_sheet and self._active_sheet.accessible)
        self.insp_lineage_btn.setVisible(has_formula and can_lineage)
        self.insp_impact_btn.setVisible(can_lineage)

        if has_formula:
            self.insp_formula_val.setPlainText(cell.formula or "")
            self.insp_cache_lbl.setText(
                cell.display if cell.has_cached_value else tr(self._lang, "insp_no_cache")
            )
            if self._overview and self._active_sheet:
                rec = analyze_single_formula_for_inspector(cell, self._active_sheet, self._overview, self._intel)
                if rec is not None:
                    self.insp_fn_lbl.setText(", ".join(rec.functions) if rec.functions else "—")
                    resolved_cnt = sum(1 for r in rec.refs if r.resolution_status == "resolved")
                    unres_cnt = len(rec.refs) - resolved_cnt
                    if self._lang == "tr":
                        self.insp_cmp_lbl.setText(f"Derinlik {rec.depth} · {resolved_cnt} çözüldü / {unres_cnt} özel")
                    else:
                        self.insp_cmp_lbl.setText(f"Depth {rec.depth} · {resolved_cnt} resolved / {unres_cnt} special")
                    for r in rec.refs[:25]:
                        prefix = "✓" if r.resolution_status == "resolved" else "⚠"
                        lbl = f"{prefix} {r.source_sheet}!{r.target_ref}" if r.source_sheet != r.target_ref else f"{prefix} {r.target_ref}"
                        it = QListWidgetItem(lbl)
                        it.setData(Qt.ItemDataRole.UserRole, r)
                        self.insp_precedents_list.addItem(it)

            ast_res = parse_formula_ast(cell.formula or "")
            expl = explain_formula(ast_res, self._lang)
            self.insp_expl_val.setText(f"{expl.summary}\n({expl.disclaimer})")
            self.insp_ast_box.setPlainText("\n".join(format_ast_tree(ast_res.root)))
        else:
            self.insp_formula_val.setPlainText("")
            self.insp_ast_box.setPlainText("")

    def _populate_object_inspector(self) -> None:
        self.obj_list.clear()
        if self._intel is None:
            return
        filt = self.obj_filter_edit.text().strip().casefold()
        for obj in self._intel.objects:
            cat_l = localize_object_category(self._lang, obj.category)
            if filt and filt not in obj.name.casefold() and filt not in cat_l.casefold() and filt not in obj.sheet_name.casefold():
                continue
            item = QListWidgetItem(f"[{cat_l}] {obj.sheet_name}: {obj.name}")
            item.setToolTip(f"{cat_l} · {obj.sheet_name}!{obj.location_ref}")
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
        cat_l = localize_object_category(self._lang, obj.category)
        if self._lang == "tr":
            lines = [
                f"Kimlik: {obj.object_id}",
                f"Kategori: {cat_l}",
                f"Ad: {obj.name}",
                f"Sayfa: {obj.sheet_name}",
                f"Konum: {obj.location_ref}",
                f"Durum: {obj.status.replace('_', ' ')}",
                f"Ayrıntı: {obj.detail}",
            ]
            if obj.upstream_refs:
                lines.append("Kaynaklar: " + ", ".join(obj.upstream_refs[:6]))
        else:
            lines = [
                f"ID: {obj.object_id}",
                f"Category: {cat_l}",
                f"Name: {obj.name}",
                f"Sheet: {obj.sheet_name}",
                f"Location: {obj.location_ref}",
                f"Status: {obj.status.replace('_', ' ')}",
                f"Detail: {obj.detail}",
            ]
            if obj.upstream_refs:
                lines.append("Upstream: " + ", ".join(obj.upstream_refs[:6]))
        if obj.category == "pivot_table" and self._intel is not None:
            pv = next((p for p in self._intel.pivots if p.pivot_id == obj.object_id), None)
            if isinstance(pv, PivotDetail):
                lines.extend(["", tr(self._lang, "insp_pivot_title")])
                if self._lang == "tr":
                    lines.extend([
                        f"Önbellek Kimliği: {pv.cache_id} · Tür: {pv.source_kind}",
                        f"Kaynak: {pv.source_sheet or '—'} {pv.source_ref or pv.source_table or ''}",
                        f"Satır alanları: {', '.join(pv.row_fields) or 'Yok'}",
                        f"Sütun alanları: {', '.join(pv.col_fields) or 'Yok'}",
                        f"Filtre alanları: {', '.join(pv.filter_fields) or 'Yok'}",
                        f"Değer alanları: {', '.join(f'{n} ({agg})' for n, agg in pv.value_fields) or 'Yok'}",
                        "Statik üstveri; önbellek kayıtları okunmaz veya yenilenmez.",
                    ])
                else:
                    lines.extend([
                        f"Cache ID: {pv.cache_id} · Source kind: {pv.source_kind}",
                        f"Source: {pv.source_sheet or '—'} {pv.source_ref or pv.source_table or ''}",
                        f"Row fields: {', '.join(pv.row_fields) or 'None'}",
                        f"Col fields: {', '.join(pv.col_fields) or 'None'}",
                        f"Filter fields: {', '.join(pv.filter_fields) or 'None'}",
                        f"Value fields: {', '.join(f'{n} ({agg})' for n, agg in pv.value_fields) or 'None'}",
                        f"Groupings: {', '.join(pv.grouping_fields) or 'None'}",
                        pv.status_note or "Static metadata only; pivot cache records never read or refreshed.",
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
            self.data_studio_view.set_context(self._overview, self._active_sheet, self._intel)
        self.status_lbl.setText(f"{reg.name} [{reg.cell_range}]")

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
            self.data_studio_view.set_context(self._overview, self._active_sheet, self._intel)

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
        self.data_studio_view.set_context(self._overview, self._active_sheet, self._intel)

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
        if self.worksheet_view.has_active_working_transforms():
            prompt = ("Kaynak konuma gitmek için çalışma görünümü sıfırlansın mı?" if self._lang == "tr"
                      else "Reset Working View and go to the original source coordinate?")
            if QMessageBox.question(self, "ExcelLens", prompt) != QMessageBox.StandardButton.Yes:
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
            and not self.worksheet_view.has_active_working_transforms()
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
        if self._overview is None or self._stopping:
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
        dlg = SettingsDialog(
            self.controller.resources,
            self._lang,
            self,
            diagnostics_provider=self.controller.get_diagnostics_snapshot,
        )
        if dlg.exec() == SettingsDialog.DialogCode.Accepted and dlg.result_config is not None:
            self.controller.update_resource_config(dlg.result_config)

    def _update_sheet_inspector(self, sh: SheetSummary) -> None:
        role_txt = tr(self._lang, f"role_{sh.role}")
        if sh.role_is_heuristic:
            role_txt += " (heuristic)" if self._lang == "en" else " (sezgisel)"
        self.insp_role_lbl.setText(role_txt)
        self.insp_decl_lbl.setText(sh.declared_dimension or "—")
        if sh.discovered:
            if self._lang == "tr":
                self.insp_obs_lbl.setText(
                    f"{fmt_int(self._lang, sh.observed_rows)} satır × {sh.observed_cols} sütun ({fmt_int(self._lang, sh.populated_cells)} hücre)"
                )
            else:
                self.insp_obs_lbl.setText(
                    f"{fmt_int(self._lang, sh.observed_rows)} rows × {sh.observed_cols} cols ({fmt_int(self._lang, sh.populated_cells)} cells)"
                )
        else:
            self.insp_obs_lbl.setText("…")
        self.insp_cov_lbl.setText(localize_coverage(self._lang, sh.coverage) if sh.discovered else "…")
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
        elif dlg.blueprint_requested:
            self._open_blueprint_dialog()

    def _open_blueprint_dialog(self) -> None:
        session, overview = self.controller.session, self._overview
        if overview is None or session is None or session.closed:
            return
        dlg = BlueprintDialog(overview.source_path, self._lang, self)
        if dlg.exec() != BlueprintDialog.DialogCode.Accepted or dlg.selected_destination is None:
            return
        if self.controller.session is not session:
            return
        lang, destination, related = self._lang, dlg.selected_destination, tuple(dlg.related)

        def run(cancel_event, progress):
            return export_blueprint(
                session, overview, destination, related=related, cancel_event=cancel_event,
                progress_cb=lambda stage, seconds: progress(
                    tr(lang, "bp_progress", stage=tr(lang, stage), seconds=int(seconds))),
            )

        self.controller.run_intelligent_export(run, lang)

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
        if self._opening:
            self._opening = False
            self.loading_view.stop()
            self.open_btn.setEnabled(True)
            self._clear_workspace_state()
        self.status_lbl.setText(err.title)
        if self._sql_dlg is not None and self._sql_dlg.isVisible():
            self._sql_dlg.set_error(err.summary)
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
        # Mirror the disabled Open button: a drop while opening/cancelling would be refused.
        if self._opening or self._stopping:
            event.ignore()
            return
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
