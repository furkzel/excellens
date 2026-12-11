"""Workspace 5: Data Studio — Profile, Relations, Transform, Export, and optional Read-Only SQL Explorer."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSplitter,
    QStackedWidget,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..export import ExtractionTarget, _sanitize_name, duckdb_available, parquet_available, xlsx_available
from ..export_modes import ExportResult
from ..i18n import fmt_float, fmt_int, localize_cell_kind, localize_coverage, localize_region_kind, tr
from ..interpretation import PROJECTION_MODES, available_projections_for_region, default_projection_for_region
from ..models import CellInfo, RegionInfo, SheetSummary, WorkbookIntelligence, WorkbookOverview
from ..relational import InclusionDependencyInfo, RelationalDiscoveryReport
from ..session import RegionDataset
from ..statistics import ColumnStatProfile, MultivariateReport, RegionProfileReport
from ..transforms import TransformExecutionResult, TransformHistory, TransformPlan, TransformStep
from .data_studio_charts import (
    BarFrequencyWidget,
    CorrelationHeatmapWidget,
    HistogramBoxWidget,
    RelationalDiagramView,
    ScatterPlotWidget,
)
from .icons import make_icon
from .theme import PALETTES

_SEMANTIC_ROLES = (
    "identifier",
    "category",
    "numeric_measure",
    "date",
    "boolean",
    "free_text",
    "parameter",
    "other_unknown",
)


class _TransformTableModel(QAbstractTableModel):
    """Virtualized table model for paginated Transform preview."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._res: TransformExecutionResult | None = None
        self._theme = "light"

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.layoutChanged.emit()

    def set_result(self, res: TransformExecutionResult | None) -> None:
        self.beginResetModel()
        self._res = res
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._res is None:
            return 0
        return len(self._res.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._res is None:
            return 0
        return len(self._res.headers)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole or self._res is None:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return self._res.headers[section] if 0 <= section < len(self._res.headers) else ""
        if 0 <= section < len(self._res.source_row_numbers):
            sr = self._res.source_row_numbers[section]
            return str(sr) if sr is not None else str(section + 1 + self._res.page_index * self._res.page_size)
        return str(section + 1)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or self._res is None:
            return None
        r, c = index.row(), index.column()
        if not (0 <= r < len(self._res.rows) and 0 <= c < len(self._res.rows[r])):
            return None
        cell: CellInfo = self._res.rows[r][c]
        pal = PALETTES.get(self._theme, PALETTES["light"])
        if role == Qt.ItemDataRole.DisplayRole:
            return cell.display
        if role == Qt.ItemDataRole.ForegroundRole:
            if cell.value_state == "conversion_failed" or cell.kind == "error":
                return QColor(pal["err_fg"])
            if cell.value_state == "missing_formula_cache":
                return QColor(pal["warn_fg"])
        if role == Qt.ItemDataRole.BackgroundRole and cell.value_state == "conversion_failed":
            return QColor(pal["err_bg"])
        return None


class DataStudioView(QWidget):
    """Precision Bento Data Studio with Profile, Relations, Transform, Export, and SQL Explorer."""

    extract_requested = Signal()
    profile_requested = Signal(object, object, object, object)  # sheet, region, projection_mode, header_row
    multivariate_requested = Signal(object, object)  # dataset, profile_report
    relations_requested = Signal(object)  # target_regions or None
    transform_requested = Signal(object, object, int, bool)  # sheet, plan, page_idx, full_scope
    export_mode_requested = Signal(dict)  # export request spec dict
    sql_explorer_requested = Signal()
    semantic_role_overridden = Signal(str, str, str, str)  # sheet_name, region_id, col_header, new_role

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._overview: WorkbookOverview | None = None
        self._sheet: SheetSummary | None = None
        self._intel: WorkbookIntelligence | None = None
        self._dataset: RegionDataset | None = None
        self._profile: RegionProfileReport | None = None
        self._multivar: MultivariateReport | None = None
        self._relations: RelationalDiscoveryReport | None = None
        self._tf_history: TransformHistory | None = None
        self._tf_result: TransformExecutionResult | None = None
        self._tf_page_index = 0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(8)

        # Compact Header Bar
        hdr = QFrame()
        hdr.setObjectName("Card")
        hc = QHBoxLayout(hdr)
        hc.setContentsMargins(12, 8, 12, 8)
        hc.setSpacing(8)
        left = QVBoxLayout()
        left.setSpacing(1)
        self.title_lbl = QLabel()
        self.title_lbl.setObjectName("SectionTitle")
        self.context_lbl = QLabel("—")
        self.context_lbl.setObjectName("Muted")
        left.addWidget(self.title_lbl)
        left.addWidget(self.context_lbl)

        self.sql_btn = QPushButton()
        self.sql_btn.setEnabled(False)
        self.sql_btn.clicked.connect(self.sql_explorer_requested.emit)
        self.extract_btn = QPushButton()
        self.extract_btn.setObjectName("PrimaryBtn")
        self.extract_btn.setEnabled(False)
        self.extract_btn.clicked.connect(self.extract_requested.emit)
        hc.addLayout(left, 1)
        hc.addWidget(self.sql_btn)
        hc.addWidget(self.extract_btn)
        lay.addWidget(hdr)

        # 4 Contextual Data Studio Views
        self.subtabs = QTabWidget()
        lay.addWidget(self.subtabs, 1)

        self._build_profile_tab()
        self._build_relations_tab()
        self._build_transform_tab()
        self._build_export_tab()

        self.retranslate(lang)

    # ------------------------------------------------------------------
    # Tab 0: Profile
    # ------------------------------------------------------------------
    def _build_profile_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.prof_region_combo = QComboBox()
        self.prof_region_combo.currentIndexChanged.connect(self._on_prof_region_changed)
        self.prof_kind_pill = QLabel("—")
        self.prof_kind_pill.setObjectName("BadgePill")
        self.prof_proj_combo = QComboBox()
        for m in PROJECTION_MODES:
            self.prof_proj_combo.addItem(m, m)
        self.prof_run_btn = QPushButton()
        self.prof_run_btn.setObjectName("PrimaryBtn")
        self.prof_run_btn.clicked.connect(self._request_profile)
        self.prof_mv_btn = QPushButton()
        self.prof_mv_btn.setEnabled(False)
        self.prof_mv_btn.clicked.connect(self._request_multivariate)

        ctrl.addWidget(QLabel("Scope:"))
        ctrl.addWidget(self.prof_region_combo, 1)
        ctrl.addWidget(self.prof_kind_pill)
        ctrl.addWidget(QLabel("Interpretation:"))
        ctrl.addWidget(self.prof_proj_combo)
        ctrl.addWidget(self.prof_run_btn)
        ctrl.addWidget(self.prof_mv_btn)
        lay.addLayout(ctrl)

        self.prof_states_lbl = QLabel("—")
        self.prof_states_lbl.setObjectName("Muted")
        self.prof_states_lbl.setWordWrap(True)
        lay.addWidget(self.prof_states_lbl)

        split = QSplitter(Qt.Orientation.Horizontal)

        # Left column summary table
        self.prof_col_table = QTableWidget(0, 8)
        self.prof_col_table.setAlternatingRowColors(True)
        self.prof_col_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.prof_col_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.prof_col_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.prof_col_table.customContextMenuRequested.connect(self._on_prof_col_context_menu)
        self.prof_col_table.currentCellChanged.connect(lambda r, *_: self._on_prof_col_selected(r))
        split.addWidget(self.prof_col_table)

        # Right adaptive chart + expandable technical details
        right = QFrame()
        right.setObjectName("Card")
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(10, 8, 10, 8)
        rlay.setSpacing(6)

        chart_hdr = QHBoxLayout()
        self.prof_chart_mode = QComboBox()
        self.prof_chart_mode.addItem("Selected Column", "col")
        self.prof_chart_mode.addItem("Pearson Matrix", "pearson")
        self.prof_chart_mode.addItem("Spearman Matrix", "spearman")
        self.prof_chart_mode.addItem("Scatter Pair", "scatter")
        self.prof_chart_mode.currentIndexChanged.connect(self._refresh_profile_chart)
        self.prof_scatter_combo = QComboBox()
        self.prof_scatter_combo.setVisible(False)
        self.prof_scatter_combo.currentIndexChanged.connect(self._refresh_profile_chart)
        chart_hdr.addWidget(self.prof_chart_mode)
        chart_hdr.addWidget(self.prof_scatter_combo, 1)
        rlay.addLayout(chart_hdr)

        self.chart_stack = QStackedWidget()
        self.hist_chart = HistogramBoxWidget()
        self.bar_chart = BarFrequencyWidget()
        self.heatmap_chart = CorrelationHeatmapWidget()
        self.scatter_chart = ScatterPlotWidget()
        self.chart_stack.addWidget(self.hist_chart)
        self.chart_stack.addWidget(self.bar_chart)
        self.chart_stack.addWidget(self.heatmap_chart)
        self.chart_stack.addWidget(self.scatter_chart)
        rlay.addWidget(self.chart_stack, 1)

        self.prof_tech_btn = QPushButton()
        self.prof_tech_btn.setCheckable(True)
        self.prof_tech_btn.toggled.connect(lambda ch: self.prof_tech_box.setVisible(ch))
        self.prof_tech_box = QPlainTextEdit()
        self.prof_tech_box.setObjectName("Mono")
        self.prof_tech_box.setReadOnly(True)
        self.prof_tech_box.setMaximumHeight(165)
        self.prof_tech_box.setVisible(False)
        rlay.addWidget(self.prof_tech_btn)
        rlay.addWidget(self.prof_tech_box)

        split.addWidget(right)
        split.setSizes([520, 440])
        lay.addWidget(split, 1)
        self.subtabs.addTab(w, "")

    # ------------------------------------------------------------------
    # Tab 1: Relations
    # ------------------------------------------------------------------
    def _build_relations_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        self.rel_discover_btn = QPushButton()
        self.rel_discover_btn.setObjectName("PrimaryBtn")
        self.rel_discover_btn.clicked.connect(lambda: self.relations_requested.emit(None))
        self.rel_png_btn = QPushButton()
        self.rel_png_btn.setEnabled(False)
        self.rel_png_btn.clicked.connect(self._export_erd_png)
        self.rel_svg_btn = QPushButton()
        self.rel_svg_btn.setEnabled(False)
        self.rel_svg_btn.clicked.connect(self._export_erd_svg)
        self.rel_cov_lbl = QLabel("—")
        self.rel_cov_lbl.setObjectName("Muted")
        bar.addWidget(self.rel_discover_btn)
        bar.addWidget(self.rel_png_btn)
        bar.addWidget(self.rel_svg_btn)
        bar.addWidget(self.rel_cov_lbl, 1)
        lay.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.erd_view = RelationalDiagramView()
        self.erd_view.table_selected.connect(self._on_erd_table_selected)
        split.addWidget(self.erd_view)

        insp = QTabWidget()
        # Sub-insp 0: Relationships / Inclusions
        rel_tab = QWidget()
        rt_lay = QVBoxLayout(rel_tab)
        self.rel_table = QTableWidget(0, 6)
        self.rel_table.setAlternatingRowColors(True)
        self.rel_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.rel_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.rel_table.setHorizontalHeaderLabels(["Left", "Right", "Card.", "Overlap", "Unmatched", "Status"])
        self.rel_table.currentCellChanged.connect(lambda r, *_: self._on_rel_row_selected(r))
        rt_lay.addWidget(self.rel_table, 1)
        self.rel_evidence_lbl = QLabel("—")
        self.rel_evidence_lbl.setWordWrap(True)
        self.rel_evidence_lbl.setObjectName("Muted")
        rt_lay.addWidget(self.rel_evidence_lbl)
        r_btns = QHBoxLayout()
        self.rel_confirm_btn = QPushButton()
        self.rel_confirm_btn.clicked.connect(lambda: self._set_rel_status("confirmed"))
        self.rel_dismiss_btn = QPushButton()
        self.rel_dismiss_btn.clicked.connect(lambda: self._set_rel_status("dismissed"))
        r_btns.addWidget(self.rel_confirm_btn)
        r_btns.addWidget(self.rel_dismiss_btn)
        r_btns.addStretch(1)
        rt_lay.addLayout(r_btns)
        insp.addTab(rel_tab, "Inclusions && Joins")

        # Sub-insp 1: Candidate Keys
        self.keys_table = QTableWidget(0, 5)
        self.keys_table.setAlternatingRowColors(True)
        self.keys_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.keys_table.setHorizontalHeaderLabels(["Table", "Columns", "Uniq.", "Nulls", "Status"])
        insp.addTab(self.keys_table, "Candidate Keys")

        # Sub-insp 2: Functional Deps
        self.fd_table = QTableWidget(0, 5)
        self.fd_table.setAlternatingRowColors(True)
        self.fd_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.fd_table.setHorizontalHeaderLabels(["Table", "Determinant → Dependent", "Violations", "Status", "Examples"])
        insp.addTab(self.fd_table, "Functional Deps")

        split.addWidget(insp)
        split.setSizes([450, 490])
        lay.addWidget(split, 1)
        self.subtabs.addTab(w, "")

    # ------------------------------------------------------------------
    # Tab 2: Transform
    # ------------------------------------------------------------------
    def _build_transform_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(5)
        self.tf_undo_btn = QPushButton()
        self.tf_undo_btn.clicked.connect(self._tf_undo)
        self.tf_redo_btn = QPushButton()
        self.tf_redo_btn.clicked.connect(self._tf_redo)
        self.tf_reset_btn = QPushButton()
        self.tf_reset_btn.clicked.connect(self._tf_reset)
        self.tf_orig_chk = QCheckBox("Original View")
        self.tf_orig_chk.toggled.connect(self._tf_toggle_original)
        self.tf_full_chk = QCheckBox()
        self.tf_full_chk.toggled.connect(lambda: self._run_transform(0))
        self.tf_sync_btn = QPushButton()
        self.tf_sync_btn.clicked.connect(self._tf_sync_from_explorer)
        bar.addWidget(self.tf_undo_btn)
        bar.addWidget(self.tf_redo_btn)
        bar.addWidget(self.tf_reset_btn)
        bar.addWidget(self.tf_orig_chk)
        bar.addWidget(self.tf_full_chk)
        bar.addStretch(1)
        bar.addWidget(self.tf_sync_btn)
        lay.addLayout(bar)

        ops = QHBoxLayout()
        ops.setSpacing(5)
        for label, op in (
            ("+ Filter", "filter"),
            ("+ Sort", "sort"),
            ("+ Columns", "select_columns"),
            ("+ Rename", "rename_columns"),
            ("+ Cast Type", "cast_type"),
            ("+ Trim/Clean", "normalize_whitespace"),
            ("+ Deduplicate", "deduplicate"),
            ("+ Group By", "group_by"),
            ("+ Join", "join"),
            ("+ Unpivot", "unpivot"),
            ("+ Pivot", "pivot"),
        ):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, o=op: self._add_transform_step_dialog(o))
            ops.addWidget(b)
        ops.addStretch(1)
        lay.addLayout(ops)

        split = QSplitter(Qt.Orientation.Horizontal)
        left_f = QFrame()
        left_f.setObjectName("Card")
        l_lay = QVBoxLayout(left_f)
        l_lay.setContentsMargins(8, 8, 8, 8)
        l_lay.addWidget(QLabel("Ordered Steps (non-destructive)"))
        self.tf_steps_list = QListWidget()
        l_lay.addWidget(self.tf_steps_list, 1)
        s_btns = QHBoxLayout()
        rm_btn = QPushButton("Remove Step")
        rm_btn.clicked.connect(self._tf_remove_selected_step)
        run_btn = QPushButton("Apply Preview")
        run_btn.setObjectName("PrimaryBtn")
        run_btn.clicked.connect(lambda: self._run_transform(0))
        s_btns.addWidget(rm_btn)
        s_btns.addWidget(run_btn)
        l_lay.addLayout(s_btns)
        split.addWidget(left_f)

        right_w = QWidget()
        r_lay = QVBoxLayout(right_w)
        r_lay.setContentsMargins(0, 0, 0, 0)
        self.tf_telemetry_lbl = QLabel("—")
        self.tf_telemetry_lbl.setObjectName("Muted")
        self.tf_telemetry_lbl.setWordWrap(True)
        r_lay.addWidget(self.tf_telemetry_lbl)

        self.tf_table = QTableView()
        self.tf_model = _TransformTableModel(self)
        self.tf_table.setModel(self.tf_model)
        self.tf_table.setAlternatingRowColors(True)
        self.tf_table.verticalHeader().setDefaultSectionSize(24)
        r_lay.addWidget(self.tf_table, 1)

        pg_row = QHBoxLayout()
        self.tf_prev_btn = QPushButton("◀")
        self.tf_prev_btn.clicked.connect(lambda: self._run_transform(max(0, self._tf_page_index - 1)))
        self.tf_next_btn = QPushButton("▶")
        self.tf_next_btn.clicked.connect(lambda: self._run_transform(self._tf_page_index + 1))
        self.tf_page_lbl = QLabel("—")
        pg_row.addWidget(self.tf_prev_btn)
        pg_row.addWidget(self.tf_next_btn)
        pg_row.addWidget(self.tf_page_lbl, 1)
        r_lay.addLayout(pg_row)

        split.addWidget(right_w)
        split.setSizes([260, 700])
        lay.addWidget(split, 1)
        self.subtabs.addTab(w, "")

    # ------------------------------------------------------------------
    # Tab 3: Export
    # ------------------------------------------------------------------
    def _build_export_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        card = QFrame()
        card.setObjectName("Card")
        form = QFormLayout(card)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setSpacing(8)

        self.exp_mode_combo = QComboBox()
        self.exp_mode_combo.addItem("Analytical Export", "analytical")
        self.exp_mode_combo.addItem("Canonical Export", "canonical")
        self.exp_mode_combo.addItem("Relational Export", "relational")
        self.exp_mode_combo.addItem("Insight Export", "insight")
        self.exp_mode_combo.currentIndexChanged.connect(self._refresh_export_formats)

        self.exp_fmt_combo = QComboBox()
        self.exp_scope_combo = QComboBox()

        self.exp_full_chk = QCheckBox("Execute full accessible scope (beyond 25k preview)")
        self.exp_full_chk.setChecked(True)
        self.exp_partial_chk = QCheckBox("Explicitly accept partial/bounded result if workbook exceeds resource limits")
        self.exp_src_row_chk = QCheckBox("Include _source_row provenance column")
        self.exp_src_row_chk.setChecked(True)
        self.exp_escape_csv_chk = QCheckBox("Escape CSV formula prefixes (=, +, -, @)")
        self.exp_escape_csv_chk.setChecked(True)

        self.exp_note_lbl = QLabel("")
        self.exp_note_lbl.setObjectName("Muted")
        self.exp_note_lbl.setWordWrap(True)

        form.addRow("Export Mode:", self.exp_mode_combo)
        form.addRow("Target Scope:", self.exp_scope_combo)
        form.addRow("Output Format:", self.exp_fmt_combo)
        form.addRow("", self.exp_full_chk)
        form.addRow("", self.exp_partial_chk)
        form.addRow("", self.exp_src_row_chk)
        form.addRow("", self.exp_escape_csv_chk)
        form.addRow("Provenance & Scope:", self.exp_note_lbl)
        lay.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.exp_run_btn = QPushButton()
        self.exp_run_btn.setObjectName("PrimaryBtn")
        self.exp_run_btn.clicked.connect(self._on_run_intelligent_export)
        btn_row.addWidget(self.exp_run_btn)
        lay.addLayout(btn_row)

        self.exp_status_lbl = QLabel("")
        self.exp_status_lbl.setObjectName("Muted")
        self.exp_status_lbl.setWordWrap(True)
        lay.addWidget(self.exp_status_lbl)
        lay.addStretch(1)
        self.subtabs.addTab(w, "")
        self._refresh_export_formats()

    # ------------------------------------------------------------------
    # Theme, Localization, Context Management
    # ------------------------------------------------------------------
    def set_theme(self, theme: str) -> None:
        self._theme = theme
        pal = PALETTES.get(theme, PALETTES["light"])
        self.extract_btn.setIcon(make_icon("extract", pal["on_primary"]))
        self.hist_chart.set_theme(theme)
        self.bar_chart.set_theme(theme)
        self.heatmap_chart.set_theme(theme)
        self.scatter_chart.set_theme(theme)
        self.erd_view.set_theme(theme)
        self.tf_model.set_theme(theme)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.title_lbl.setText(tr(lang, "ds_title"))
        self.sql_btn.setText(tr(lang, "ds_sql_btn"))
        self.extract_btn.setText(tr(lang, "extract_data"))

        self.subtabs.setTabText(0, tr(lang, "ds_tab_profile"))
        self.subtabs.setTabText(1, tr(lang, "ds_tab_relations"))
        self.subtabs.setTabText(2, tr(lang, "ds_tab_transform"))
        self.subtabs.setTabText(3, tr(lang, "ds_tab_export"))

        self.prof_run_btn.setText(tr(lang, "ds_run_profile"))
        self.prof_mv_btn.setText(tr(lang, "ds_run_multivar"))
        self.prof_tech_btn.setText(tr(lang, "ds_tech_details"))
        self.prof_col_table.setHorizontalHeaderLabels([
            "Column" if lang != "tr" else "Sütun",
            "Type" if lang != "tr" else "Tür",
            "Role" if lang != "tr" else "Rol",
            "Valid" if lang != "tr" else "Geçerli",
            "Missing" if lang != "tr" else "Eksik",
            "Distinct" if lang != "tr" else "Tekil",
            "Min",
            "Max",
        ])

        for i in range(self.prof_proj_combo.count()):
            m = self.prof_proj_combo.itemData(i)
            self.prof_proj_combo.setItemText(i, tr(lang, f"proj_{m}"))

        self.rel_discover_btn.setText(tr(lang, "ds_discover_rel"))
        self.rel_png_btn.setText(tr(lang, "ds_export_erd_png"))
        self.rel_svg_btn.setText(tr(lang, "ds_export_erd_svg"))
        self.rel_confirm_btn.setText(tr(lang, "ds_rel_confirm"))
        self.rel_dismiss_btn.setText(tr(lang, "ds_rel_dismiss"))

        self.tf_undo_btn.setText(tr(lang, "ds_tf_undo"))
        self.tf_redo_btn.setText(tr(lang, "ds_tf_redo"))
        self.tf_reset_btn.setText(tr(lang, "ds_tf_reset"))
        self.tf_full_chk.setText(tr(lang, "ds_tf_full_scope"))
        self.tf_sync_btn.setText(tr(lang, "ds_tf_sync_wv"))

        self.exp_mode_combo.setItemText(0, tr(lang, "ds_exp_mode_analytical"))
        self.exp_mode_combo.setItemText(1, tr(lang, "ds_exp_mode_canonical"))
        self.exp_mode_combo.setItemText(2, tr(lang, "ds_exp_mode_relational"))
        self.exp_mode_combo.setItemText(3, tr(lang, "ds_exp_mode_insight"))
        self.exp_run_btn.setText(tr(lang, "ds_exp_run"))

    def clear(self) -> None:
        self._overview = None
        self._sheet = None
        self._intel = None
        self._dataset = None
        self._profile = None
        self._multivar = None
        self._relations = None
        self._tf_history = None
        self._tf_result = None
        self.context_lbl.setText("—")
        self.extract_btn.setEnabled(False)
        self.sql_btn.setEnabled(False)
        self.prof_col_table.setRowCount(0)
        self.prof_tech_box.clear()
        self.erd_view.render_report(None)
        self.rel_table.setRowCount(0)
        self.keys_table.setRowCount(0)
        self.fd_table.setRowCount(0)
        self.tf_steps_list.clear()
        self.tf_model.set_result(None)
        self.exp_status_lbl.setText("")

    def set_context(
        self,
        overview: WorkbookOverview | None,
        sheet: SheetSummary | None,
        intelligence: WorkbookIntelligence | None = None,
    ) -> None:
        sheet_changed = (self._sheet is None and sheet is not None) or (
            self._sheet is not None and sheet is not None and self._sheet.name != sheet.name
        )
        self._overview = overview
        self._sheet = sheet
        if intelligence is not None:
            self._intel = intelligence
        has_wb = bool(overview and overview.visible_sheets > 0)
        self.extract_btn.setEnabled(has_wb)
        self.sql_btn.setEnabled(has_wb)

        if sheet is None or not sheet.accessible:
            self.context_lbl.setText(tr(self._lang, "ws_select_prompt"))
            return

        cov = localize_coverage(self._lang, sheet.coverage)
        self.context_lbl.setText(f"{sheet.name} ({cov}) · {fmt_int(self._lang, sheet.observed_rows)}r × {sheet.observed_cols}c")

        if sheet_changed or self.prof_region_combo.count() == 0:
            self._populate_region_combos(sheet)
            self._tf_history = TransformHistory(
                TransformPlan(
                    sheet_name=sheet.name,
                    region=self.prof_region_combo.currentData(),
                    projection_mode=self.prof_proj_combo.currentData() or "typed_table",
                )
            )
            self._refresh_transform_steps()

    def _populate_region_combos(self, sheet: SheetSummary) -> None:
        self.prof_region_combo.blockSignals(True)
        self.prof_region_combo.clear()
        self.exp_scope_combo.clear()
        for reg in sheet.regions:
            lbl = f"{reg.name} [{reg.cell_range}]"
            self.prof_region_combo.addItem(lbl, reg)
            self.exp_scope_combo.addItem(lbl, reg)
        self.prof_region_combo.addItem(tr(self._lang, "ws_region_all"), None)
        self.exp_scope_combo.addItem(tr(self._lang, "ws_region_all"), None)
        self.prof_region_combo.blockSignals(False)
        self._on_prof_region_changed()

    def _on_prof_region_changed(self) -> None:
        reg: RegionInfo | None = self.prof_region_combo.currentData()
        if reg is not None:
            self.prof_kind_pill.setText(localize_region_kind(self._lang, reg.region_kind))
            dflt = default_projection_for_region(reg)
        else:
            self.prof_kind_pill.setText("Worksheet")
            dflt = "typed_table" if (self._sheet and self._sheet.observed_cols >= 2) else "canonical_coordinates"
        idx = self.prof_proj_combo.findData(dflt)
        if idx >= 0:
            self.prof_proj_combo.setCurrentIndex(idx)

    # ------------------------------------------------------------------
    # Profile & Multivariate handlers
    # ------------------------------------------------------------------
    def _request_profile(self) -> None:
        if self._sheet is None or not self._sheet.accessible:
            return
        reg = self.prof_region_combo.currentData()
        mode = self.prof_proj_combo.currentData()
        self.profile_requested.emit(self._sheet, reg, mode, None)

    def _request_multivariate(self) -> None:
        if self._dataset is not None and self._profile is not None:
            self.multivariate_requested.emit(self._dataset, self._profile)

    def set_profile_result(self, dataset: RegionDataset, report: RegionProfileReport) -> None:
        self._dataset = dataset
        self._profile = report
        self._multivar = None
        self.prof_mv_btn.setEnabled(report.col_count >= 2)
        lang = self._lang
        self.prof_states_lbl.setText(
            f"{report.region_name} · {tr(lang, f'proj_{report.projection_mode}')} · "
            f"{fmt_int(lang, report.row_count)}r × {report.col_count}c · {localize_coverage(lang, report.coverage_status)}"
        )

        self.prof_col_table.setRowCount(len(report.columns))
        for r, cp in enumerate(report.columns):
            dtype_txt = "Mixed" if cp.is_mixed_type else localize_cell_kind(lang, cp.dominant_type)
            role_txt = tr(lang, f"srole_{cp.semantic_role}")
            if cp.semantic_role_source == "user_override":
                role_txt += " *"
            self.prof_col_table.setItem(r, 0, QTableWidgetItem(cp.header))
            self.prof_col_table.setItem(r, 1, QTableWidgetItem(dtype_txt))
            self.prof_col_table.setItem(r, 2, QTableWidgetItem(role_txt))
            self.prof_col_table.setItem(r, 3, QTableWidgetItem(fmt_int(lang, cp.valid_count)))
            self.prof_col_table.setItem(r, 4, QTableWidgetItem(fmt_int(lang, cp.missing_count)))
            self.prof_col_table.setItem(r, 5, QTableWidgetItem(fmt_int(lang, cp.distinct_count)))
            self.prof_col_table.setItem(r, 6, QTableWidgetItem(cp.min_display or "—"))
            self.prof_col_table.setItem(r, 7, QTableWidgetItem(cp.max_display or "—"))
        self.prof_col_table.resizeColumnsToContents()
        if report.columns:
            self.prof_col_table.selectRow(0)
            self._on_prof_col_selected(0)

    def _on_prof_col_context_menu(self, pos: Any) -> None:
        row = self.prof_col_table.rowAt(pos.y())
        if row < 0 or self._profile is None or row >= len(self._profile.columns):
            return
        cp = self._profile.columns[row]
        menu = QMenu(self)
        for role in _SEMANTIC_ROLES:
            act = menu.addAction(f"Set Role: {tr(self._lang, f'srole_{role}')}")
            act.triggered.connect(
                lambda _=False, r=role, h=cp.header: self.semantic_role_overridden.emit(
                    self._profile.sheet_name, self._profile.region_id, h, r
                )
            )
        menu.exec(self.prof_col_table.viewport().mapToGlobal(pos))

    def _on_prof_col_selected(self, row: int) -> None:
        if self._profile is None or not (0 <= row < len(self._profile.columns)):
            return
        cp = self._profile.columns[row]
        self._render_col_details(cp)
        if self.prof_chart_mode.currentData() == "col":
            self._render_col_chart(cp)

    def _render_col_chart(self, cp: ColumnStatProfile) -> None:
        if cp.numeric is not None and cp.numeric.n > 0:
            self.hist_chart.set_data(f"{cp.header} (n={cp.numeric.n:,})", cp.numeric)
            self.chart_stack.setCurrentWidget(self.hist_chart)
        elif cp.temporal is not None and cp.temporal.bucket_counts:
            items = [(k, c, str(c)) for k, c in cp.temporal.bucket_counts]
            self.bar_chart.set_items(f"{cp.header} — Observed Temporal Distribution", items)
            self.chart_stack.setCurrentWidget(self.bar_chart)
        elif cp.categorical is not None and cp.categorical.top_categories:
            items = [(k or "(Blank)", c, f"{share:.0%}") for k, c, share in cp.categorical.top_categories]
            self.bar_chart.set_items(f"{cp.header} — Top Categories", items)
            self.chart_stack.setCurrentWidget(self.bar_chart)
        elif cp.text is not None and cp.text.lexical_patterns:
            items = [(pat, c, str(c)) for pat, c in cp.text.lexical_patterns]
            self.bar_chart.set_items(f"{cp.header} — Lexical Patterns", items)
            self.chart_stack.setCurrentWidget(self.bar_chart)
        else:
            self.bar_chart.set_items(cp.header, [])
            self.chart_stack.setCurrentWidget(self.bar_chart)

    def _render_col_details(self, cp: ColumnStatProfile) -> None:
        lines = [
            f"Column: {cp.header} (Excel col {cp.col_index})",
            f"Coverage: {cp.coverage_status} · Count mode: {cp.count_mode}",
            f"Valid: {cp.valid_count:,} · Missing: {cp.missing_count:,} · Distinct: {cp.distinct_count:,} · Duplicates: {cp.duplicate_count:,}",
            f"Role: {cp.semantic_role} ({cp.semantic_role_source}) · Mixed: {cp.is_mixed_type}",
            f"Types: {dict(cp.type_distribution)}",
            f"States: {dict(cp.value_state_counts)}",
        ]
        if cp.numeric is not None:
            ns = cp.numeric
            lines.extend([
                "--- Numeric (sample std/var where n>=2; undefined omitted) ---",
                f"Mean: {ns.mean} · Median: {ns.median} · IQR: {ns.iqr} · MAD: {ns.mad}",
                f"Sample Std: {ns.sample_std} · Pop Std: {ns.pop_std} · CV: {ns.coeff_of_variation}",
                f"Q05/Q25/Q75/Q95: {ns.q05} / {ns.q25} / {ns.q75} / {ns.q95}",
                f"Skewness: {ns.skewness} · Excess Kurtosis: {ns.excess_kurtosis}",
                f"Outlier candidates (not confirmed errors): IQR={ns.iqr_outlier_count}, MAD={ns.mad_outlier_count}",
            ])
        if cp.categorical is not None:
            cs = cp.categorical
            lines.extend([
                "--- Categorical ---",
                f"Cardinality: {cs.cardinality} · Rare: {cs.rare_count} · Entropy: {cs.shannon_entropy}",
                f"Top1/Top3/HHI: {cs.top1_share} / {cs.top3_share} / {cs.hhi_concentration} · Case/WS variants: {cs.case_whitespace_variants}",
            ])
        if cp.temporal is not None:
            ts = cp.temporal
            lines.extend([
                "--- Temporal ---",
                f"Range: {ts.earliest_iso} .. {ts.latest_iso} ({ts.span_days} days)",
                f"Unique dates: {ts.unique_dates} · Repeated: {ts.repeated_dates} · Gaps (min/med/max): {ts.min_gap_days}/{ts.median_gap_days}/{ts.max_gap_days}",
                f"Note: {ts.note}",
            ])
        if cp.text is not None:
            tx = cp.text
            lines.extend([
                "--- Text / Identifier ---",
                f"Lengths min/mean/max: {tx.min_len} / {tx.mean_len} / {tx.max_len} · Leading zeros: {tx.leading_zero_count}",
                f"Uniqueness ratio: {tx.uniqueness_ratio} · ID candidate: {tx.identifier_candidate} · Case/WS vars: {tx.case_ws_variations}",
            ])
        self.prof_tech_box.setPlainText("\n".join(lines))

    def set_multivariate_result(self, mv: MultivariateReport) -> None:
        self._multivar = mv
        self.prof_scatter_combo.blockSignals(True)
        self.prof_scatter_combo.clear()
        for pair in mv.scatter_pairs.keys():
            self.prof_scatter_combo.addItem(f"{pair[0]} vs {pair[1]}", pair)
        self.prof_scatter_combo.blockSignals(False)
        idx = self.prof_chart_mode.findData("pearson")
        if idx >= 0:
            self.prof_chart_mode.setCurrentIndex(idx)
        self._refresh_profile_chart()

    def _refresh_profile_chart(self) -> None:
        mode = self.prof_chart_mode.currentData()
        self.prof_scatter_combo.setVisible(mode == "scatter")
        if mode == "col":
            r = self.prof_col_table.currentRow()
            if self._profile and 0 <= r < len(self._profile.columns):
                self._render_col_chart(self._profile.columns[r])
            return
        if mode in ("pearson", "spearman"):
            self.heatmap_chart.set_report(self._multivar, mode=mode)
            self.chart_stack.setCurrentWidget(self.heatmap_chart)
            return
        if mode == "scatter":
            pair = self.prof_scatter_combo.currentData()
            pts = self._multivar.scatter_pairs.get(pair, ()) if (self._multivar and pair) else ()
            self.scatter_chart.set_points(f"{pair[0]} vs {pair[1]}" if pair else "Scatter", pts)
            self.chart_stack.setCurrentWidget(self.scatter_chart)

    # ------------------------------------------------------------------
    # Relations handlers
    # ------------------------------------------------------------------
    def set_relations_result(self, report: RelationalDiscoveryReport) -> None:
        self._relations = report
        self.rel_cov_lbl.setText(f"{report.coverage_note} ({report.budget_note})")
        self.rel_png_btn.setEnabled(bool(report.tables))
        self.rel_svg_btn.setEnabled(bool(report.tables))
        self.erd_view.render_report(report)

        self.rel_table.setRowCount(len(report.inclusions))
        for r_i, rel in enumerate(report.inclusions):
            self.rel_table.setItem(r_i, 0, QTableWidgetItem(f"{rel.left_table}.{rel.left_col}"))
            self.rel_table.setItem(r_i, 1, QTableWidgetItem(f"{rel.right_table}.{rel.right_col}"))
            self.rel_table.setItem(r_i, 2, QTableWidgetItem(rel.cardinality))
            self.rel_table.setItem(r_i, 3, QTableWidgetItem(f"{rel.inclusion_ratio:.0%}"))
            self.rel_table.setItem(r_i, 4, QTableWidgetItem(fmt_int(self._lang, rel.unmatched_rows)))
            self.rel_table.setItem(r_i, 5, QTableWidgetItem(rel.confirmation_status))
        self.rel_table.resizeColumnsToContents()

        self.keys_table.setRowCount(len(report.keys))
        for k_i, k in enumerate(report.keys):
            self.keys_table.setItem(k_i, 0, QTableWidgetItem(k.table_id))
            self.keys_table.setItem(k_i, 1, QTableWidgetItem(", ".join(k.columns)))
            self.keys_table.setItem(k_i, 2, QTableWidgetItem(f"{k.uniqueness_ratio:.1%}"))
            self.keys_table.setItem(k_i, 3, QTableWidgetItem(str(k.null_conflicts)))
            self.keys_table.setItem(k_i, 4, QTableWidgetItem(k.verification_status))
        self.keys_table.resizeColumnsToContents()

        self.fd_table.setRowCount(len(report.functional_deps))
        for f_i, fd in enumerate(report.functional_deps):
            self.fd_table.setItem(f_i, 0, QTableWidgetItem(fd.table_id))
            self.fd_table.setItem(f_i, 1, QTableWidgetItem(f"{', '.join(fd.determinant_cols)} → {fd.dependent_col}"))
            self.fd_table.setItem(f_i, 2, QTableWidgetItem(f"{fd.violation_groups} grp / {fd.violation_rows} row"))
            self.fd_table.setItem(f_i, 3, QTableWidgetItem(fd.status))
            self.fd_table.setItem(f_i, 4, QTableWidgetItem("; ".join(fd.sample_violations)))
        self.fd_table.resizeColumnsToContents()

    def _on_erd_table_selected(self, table_id: str) -> None:
        if self._relations is None:
            return
        for r_i, rel in enumerate(self._relations.inclusions):
            if rel.left_table == table_id or rel.right_table == table_id:
                self.rel_table.selectRow(r_i)
                self._on_rel_row_selected(r_i)
                break

    def _on_rel_row_selected(self, row: int) -> None:
        if self._relations is None or not (0 <= row < len(self._relations.inclusions)):
            return
        rel = self._relations.inclusions[row]
        warn = " ⚠ Large join risk!" if rel.large_join_warning else ""
        self.rel_evidence_lbl.setText(f"{rel.evidence} · Multiplication: {rel.multiplication_factor}x{warn}")

    def _set_rel_status(self, new_status: str) -> None:
        row = self.rel_table.currentRow()
        if self._relations is None or not (0 <= row < len(self._relations.inclusions)):
            return
        old = self._relations.inclusions[row]
        updated = InclusionDependencyInfo(
            rel_id=old.rel_id, left_table=old.left_table, left_col=old.left_col,
            right_table=old.right_table, right_col=old.right_col,
            left_distinct=old.left_distinct, right_distinct=old.right_distinct,
            matched_distinct=old.matched_distinct, inclusion_ratio=old.inclusion_ratio,
            matched_rows=old.matched_rows, unmatched_rows=old.unmatched_rows,
            type_compatible=old.type_compatible, cardinality=old.cardinality,
            left_duplicate_keys=old.left_duplicate_keys, right_duplicate_keys=old.right_duplicate_keys,
            estimated_join_rows=old.estimated_join_rows, multiplication_factor=old.multiplication_factor,
            large_join_warning=old.large_join_warning, coverage_status=old.coverage_status,
            confirmation_status=new_status, evidence=old.evidence,
        )
        new_incls = list(self._relations.inclusions)
        new_incls[row] = updated
        self._relations = RelationalDiscoveryReport(
            tables=self._relations.tables,
            keys=self._relations.keys,
            inclusions=tuple(new_incls),
            functional_deps=self._relations.functional_deps,
            coverage_note=self._relations.coverage_note,
            budget_note=self._relations.budget_note,
        )
        self.set_relations_result(self._relations)

    def _export_erd_png(self) -> None:
        p, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ds_export_erd_png"), "excellens_erd.png", "PNG (*.png)")
        if p:
            self.erd_view.export_png(Path(p))

    def _export_erd_svg(self) -> None:
        p, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ds_export_erd_svg"), "excellens_erd.svg", "SVG (*.svg)")
        if p:
            self.erd_view.export_svg(Path(p))

    # ------------------------------------------------------------------
    # Transform handlers
    # ------------------------------------------------------------------
    def _refresh_transform_steps(self) -> None:
        self.tf_steps_list.clear()
        if self._tf_history is None:
            return
        plan = self._tf_history.current
        self.tf_undo_btn.setEnabled(self._tf_history.can_undo())
        self.tf_redo_btn.setEnabled(self._tf_history.can_redo())
        for st in plan.steps:
            it = QListWidgetItem(f"{st.op}: {st.params}")
            it.setData(Qt.ItemDataRole.UserRole, st.step_id)
            self.tf_steps_list.addItem(it)

    def _run_transform(self, page_index: int = 0) -> None:
        if self._sheet is None or not self._sheet.accessible or self._tf_history is None:
            return
        self._tf_page_index = max(0, page_index)
        plan = self._tf_history.current
        plan.region = self.prof_region_combo.currentData()
        plan.projection_mode = self.prof_proj_combo.currentData() or "typed_table"
        plan.use_original_view = self.tf_orig_chk.isChecked()
        self.transform_requested.emit(self._sheet, plan, self._tf_page_index, self.tf_full_chk.isChecked())

    def set_transform_result(self, res: TransformExecutionResult) -> None:
        self._tf_result = res
        self._tf_page_index = res.page_index
        self.tf_model.set_result(res)
        self.tf_prev_btn.setEnabled(res.page_index > 0)
        self.tf_next_btn.setEnabled(res.page_index + 1 < res.total_pages)
        self.tf_page_lbl.setText(f"Page {res.page_index + 1} / {res.total_pages}")
        warn = f" · ⚠ {res.join_warning}" if res.join_warning else ""
        trunc = " · [Bounded/Truncated]" if res.scope_truncated else ""
        self.tf_telemetry_lbl.setText(
            f"Original: {fmt_int(self._lang, res.original_row_count)} → Result: {fmt_int(self._lang, res.result_row_count)} · "
            f"Excluded: {res.excluded_by_filters:,} · Deduped: {res.duplicates_removed:,} · Conv. fails: {res.conversion_failures:,}{trunc}{warn}"
        )

    def sync_plan_from_explorer(self, plan: TransformPlan) -> None:
        if self._sheet is None:
            return
        self._tf_history = TransformHistory(plan)
        self._refresh_transform_steps()
        self._run_transform(0)

    def _tf_sync_from_explorer(self) -> None:
        # Ask MainWindow to sync or emit empty reset if none
        mw = self.window()
        if hasattr(mw, "sync_working_view_to_studio"):
            mw.sync_working_view_to_studio()

    def _tf_undo(self) -> None:
        if self._tf_history:
            self._tf_history.undo()
            self._refresh_transform_steps()
            self._run_transform(0)

    def _tf_redo(self) -> None:
        if self._tf_history:
            self._tf_history.redo()
            self._refresh_transform_steps()
            self._run_transform(0)

    def _tf_reset(self) -> None:
        if self._tf_history:
            self._tf_history.reset()
            self._refresh_transform_steps()
            self._run_transform(0)

    def _tf_toggle_original(self, checked: bool) -> None:
        if self._tf_history:
            self._run_transform(0)

    def _tf_remove_selected_step(self) -> None:
        if self._tf_history is None:
            return
        it = self.tf_steps_list.currentItem()
        if it is None:
            return
        sid = it.data(Qt.ItemDataRole.UserRole)
        plan = self._tf_history.current
        plan.steps = [s for s in plan.steps if s.step_id != sid]
        self._tf_history.push(plan)
        self._refresh_transform_steps()
        self._run_transform(0)

    def _available_transform_cols(self) -> list[str]:
        if self._tf_result is not None and self._tf_result.headers:
            return list(self._tf_result.headers)
        if self._dataset is not None and self._dataset.headers:
            return list(self._dataset.headers)
        if self._sheet is not None and self._sheet.columns:
            return [c.header for c in self._sheet.columns]
        return []

    def _add_transform_step_dialog(self, op: str) -> None:
        if self._tf_history is None or self._sheet is None:
            return
        cols = self._available_transform_cols()
        if not cols and op not in ("normalize_whitespace",):
            QMessageBox.information(self, "Transform", "Run 'Profile Scope' or 'Apply Preview' first to load column headers.")
            return

        step: TransformStep | None = None
        if op == "filter":
            col, ok = QInputDialog.getItem(self, "Add Filter", "Column:", cols, 0, False)
            if ok and col:
                txt, ok2 = QInputDialog.getText(self, "Filter Value", "Text contains (or leave blank):")
                num, ok3 = QInputDialog.getText(self, "Numeric Filter", "Numeric expr (e.g. >100, 10..50, or blank):")
                if ok2 or ok3:
                    step = TransformStep.create("filter", column=col, text_query=txt if ok2 else "", numeric_expr=num if ok3 else "")
        elif op == "sort":
            col, ok = QInputDialog.getItem(self, "Add Sort", "Column:", cols, 0, False)
            if ok and col:
                direction, ok2 = QInputDialog.getItem(self, "Sort Order", "Order:", ["Ascending", "Descending"], 0, False)
                if ok2:
                    step = TransformStep.create("sort", specs=[(col, direction == "Ascending")])
        elif op == "select_columns":
            raw, ok = QInputDialog.getText(self, "Select & Reorder Columns", "Comma-separated columns:", text=", ".join(cols))
            if ok and raw.strip():
                chosen = [c.strip() for c in raw.split(",") if c.strip() in cols]
                if chosen:
                    step = TransformStep.create("select_columns", columns=chosen)
        elif op == "rename_columns":
            col, ok = QInputDialog.getItem(self, "Rename Column", "Column:", cols, 0, False)
            if ok and col:
                new_n, ok2 = QInputDialog.getText(self, "New Name", "New column name:", text=col)
                if ok2 and new_n.strip():
                    step = TransformStep.create("rename_columns", mapping={col: new_n.strip()})
        elif op == "cast_type":
            col, ok = QInputDialog.getItem(self, "Cast Column Type", "Column:", cols, 0, False)
            if ok and col:
                tgt, ok2 = QInputDialog.getItem(self, "Target Type", "Type:", ["integer", "decimal", "date", "boolean", "text"], 0, False)
                if ok2:
                    step = TransformStep.create("cast_type", column=col, target_type=tgt)
        elif op == "normalize_whitespace":
            step = TransformStep.create("normalize_whitespace", columns=cols, trim=True, collapse=True)
        elif op == "deduplicate":
            raw, ok = QInputDialog.getText(self, "Deduplicate", "Key columns (comma-separated, blank = all):", text="")
            if ok:
                sub = [c.strip() for c in raw.split(",") if c.strip() in cols] if raw.strip() else cols
                step = TransformStep.create("deduplicate", columns=sub)
        elif op == "group_by":
            grp, ok = QInputDialog.getItem(self, "Group By", "Group column:", cols, 0, False)
            if ok and grp:
                val_c, ok2 = QInputDialog.getItem(self, "Aggregate Column", "Value column:", cols, 0, False)
                fn, ok3 = QInputDialog.getItem(self, "Aggregation", "Function:", ["count", "sum", "mean", "min", "max", "distinct_count"], 0, False)
                if ok2 and ok3:
                    step = TransformStep.create("group_by", group_cols=[grp], aggs=[(val_c, fn, f"{fn}_{val_c}")])
        elif op == "join" and self._overview is not None:
            acc_sheets = [s.name for s in self._overview.sheets if s.accessible]
            r_sh, ok = QInputDialog.getItem(self, "Join Sheet", "Right worksheet:", acc_sheets, 0, False)
            if ok and r_sh:
                l_col, ok2 = QInputDialog.getItem(self, "Left Join Key", "Left column:", cols, 0, False)
                r_col, ok3 = QInputDialog.getText(self, "Right Join Key", "Right column header:", text=l_col if ok2 else "")
                if ok2 and ok3 and r_col.strip():
                    step = TransformStep.create("join", right_sheet=r_sh, left_col=l_col, right_col=r_col.strip(), how="left")
        elif op == "unpivot":
            id_c, ok = QInputDialog.getItem(self, "Unpivot ID Column", "Keep ID column:", cols, 0, False)
            if ok and id_c:
                vals = [c for c in cols if c != id_c]
                if vals:
                    step = TransformStep.create("unpivot", id_cols=[id_c], value_cols=vals, var_name="Variable", val_name="Value")
        elif op == "pivot" and len(cols) >= 3:
            idx_c, ok1 = QInputDialog.getItem(self, "Pivot Index", "Row index column:", cols, 0, False)
            piv_c, ok2 = QInputDialog.getItem(self, "Pivot Column", "Pivot header column:", cols, min(1, len(cols) - 1), False)
            val_c, ok3 = QInputDialog.getItem(self, "Pivot Value", "Value column:", cols, min(2, len(cols) - 1), False)
            if ok1 and ok2 and ok3:
                step = TransformStep.create("pivot", index_col=idx_c, pivot_col=piv_c, value_col=val_c, agg="sum")

        if step is not None:
            plan = self._tf_history.current
            plan.steps.append(step)
            self._tf_history.push(plan)
            self._refresh_transform_steps()
            self._run_transform(0)

    # ------------------------------------------------------------------
    # Export Tab handlers
    # ------------------------------------------------------------------
    def _refresh_export_formats(self) -> None:
        mode = self.exp_mode_combo.currentData() or "analytical"
        self.exp_fmt_combo.clear()
        if mode == "canonical":
            self.exp_fmt_combo.addItem("SQLite (.sqlite — Recommended)", "sqlite")
            self.exp_fmt_combo.addItem("CSV Directory (.csv)", "csv")
            self.exp_fmt_combo.addItem("JSON (.json)", "json")
            self.exp_note_lbl.setText("Preserves authorized observed coordinates, raw values, value states, formulas, and styles.")
        elif mode == "analytical":
            self.exp_fmt_combo.addItem("CSV (.csv + .provenance.json)", "csv")
            if xlsx_available():
                self.exp_fmt_combo.addItem("Values-Only XLSX (.xlsx + _DataDictionary)", "xlsx")
            self.exp_fmt_combo.addItem("SQLite (.sqlite + Data Dictionary)", "sqlite")
            self.exp_fmt_combo.addItem("JSON (.json + Provenance)", "json")
            if duckdb_available():
                self.exp_fmt_combo.addItem("DuckDB (.duckdb)", "duckdb")
            if parquet_available():
                self.exp_fmt_combo.addItem("Parquet (.parquet)", "parquet")
            self.exp_note_lbl.setText("Exports current Transform / Projection result with data dictionary and provenance.")
        elif mode == "relational":
            self.exp_fmt_combo.addItem("SQLite (.sqlite + .schema.sql)", "sqlite")
            if duckdb_available():
                self.exp_fmt_combo.addItem("DuckDB (.duckdb + .schema.sql)", "duckdb")
            self.exp_note_lbl.setText("Exports multi-table analytical database; candidate keys & inclusions are stored as metadata without enforcing unverified constraints.")
        else:
            self.exp_fmt_combo.addItem("JSON Summary (.json)", "json")
            self.exp_fmt_combo.addItem("CSV Summary Bundle (folder)", "csv")
            self.exp_note_lbl.setText("Exports workbook structure, profiles, relationships, formula analytics, and Health Score summaries.")

    def _on_run_intelligent_export(self) -> None:
        if self._overview is None or self._sheet is None:
            return
        mode = self.exp_mode_combo.currentData()
        fmt = self.exp_fmt_combo.currentData()
        stem = _sanitize_name(Path(self._overview.file_name).stem, "excellens")
        is_dir = (mode in ("canonical", "insight") and fmt == "csv")
        if is_dir:
            dest_str = QFileDialog.getExistingDirectory(self, "Select Export Directory")
        else:
            ext_map = {"sqlite": "SQLite (*.sqlite)", "csv": "CSV (*.csv)", "xlsx": "Values-Only XLSX (*.xlsx)", "json": "JSON (*.json)", "duckdb": "DuckDB (*.duckdb)", "parquet": "Parquet (*.parquet)"}
            dest_str, _ = QFileDialog.getSaveFileName(self, "Save Export", f"{stem}_{mode}.{fmt}", ext_map.get(fmt, "All (*.*)"))
        if not dest_str:
            return
        dest = Path(dest_str)
        if dest.resolve(strict=False) == self._overview.source_path.resolve(strict=False):
            QMessageBox.warning(self, "Export", tr(self._lang, "ext_source_collision"))
            return
        allow_overwrite = False
        if not is_dir and dest.exists():
            ans = QMessageBox.question(self, "Export", tr(self._lang, "ext_overwrite_confirm", path=dest.name))
            if ans != QMessageBox.StandardButton.Yes:
                return
            allow_overwrite = True
        elif is_dir and dest.exists():
            allow_overwrite = True

        plan = self._tf_history.current if self._tf_history else TransformPlan(sheet_name=self._sheet.name, region=self.exp_scope_combo.currentData(), projection_mode=self.prof_proj_combo.currentData() or "typed_table")
        plan.region = self.exp_scope_combo.currentData()
        plan.projection_mode = self.prof_proj_combo.currentData() or "typed_table"

        self.export_mode_requested.emit({
            "mode": mode,
            "format": fmt,
            "destination": dest,
            "sheet": self._sheet,
            "region": self.exp_scope_combo.currentData(),
            "plan": plan,
            "full_scope": self.exp_full_chk.isChecked(),
            "accept_partial": self.exp_partial_chk.isChecked(),
            "include_source_row": self.exp_src_row_chk.isChecked(),
            "allow_overwrite": allow_overwrite,
            "escape_csv_formulas": self.exp_escape_csv_chk.isChecked(),
            "profile": self._profile,
            "relations": self._relations,
        })

    def set_export_result(self, res: ExportResult) -> None:
        warns = f" · Warnings: {'; '.join(res.warnings)}" if res.warnings else ""
        self.exp_status_lbl.setText(
            f"Completed ({res.mode}/{res.format}): {res.exported_rows:,} row(s), {res.exported_tables} table(s) -> {res.output_path}{warns}"
        )
