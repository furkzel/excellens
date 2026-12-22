"""Workspace 5: Data Studio — Profile, Relations, Transform, Export, and optional Read-Only SQL Explorer."""
from __future__ import annotations

from src.storage import is_network

from .extract_dialog import probe_paths, same_path, save_picture, suggested_path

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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..export import ExtractionTarget, _sanitize_name, duckdb_available, parquet_available, xlsx_available
from ..export_modes import ExportResult
from ..i18n import fmt_float, fmt_int, localize_cell_kind, localize_coverage, localize_region_kind, tr
from ..interpretation import PROJECTION_MODES, available_projections_for_region, default_projection_for_region
from ..models import CellInfo, RegionInfo, SheetSummary, WorkbookIntelligence, WorkbookOverview
from ..presentation import present
from ..relational import (
    CandidateKeyInfo,
    FunctionalDependencyInfo,
    InclusionDependencyInfo,
    RelationalDiscoveryReport,
    dataset_identity,
    relation_identity,
)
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


class _ProfileColumnsModel(QAbstractTableModel):
    """Virtualized table model for Data Studio column profiles."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._cols: tuple[ColumnStatProfile, ...] = ()

    def set_lang(self, lang: str) -> None:
        self._lang = lang
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 7)
        if self._cols:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._cols) - 1, 7))

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        if self._cols:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._cols) - 1, 7))

    def set_columns(self, cols: tuple[ColumnStatProfile, ...] | list[ColumnStatProfile]) -> None:
        self.beginResetModel()
        self._cols = tuple(cols)
        self.endResetModel()

    def clear(self) -> None:
        if not self._cols:
            return
        self.beginResetModel()
        self._cols = ()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._cols)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 8

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        headers = (
            ("Column", "Type", "Role", "Valid", "Missing", "Distinct", "Min", "Max")
            if self._lang != "tr"
            else ("Sütun", "Tür", "Rol", "Geçerli", "Eksik", "Tekil", "Min", "Maks")
        )
        return headers[section] if 0 <= section < len(headers) else ""

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if not (0 <= r < len(self._cols)):
            return None
        cp = self._cols[r]
        lang = self._lang
        if role == Qt.ItemDataRole.DisplayRole:
            if c == 0:
                return cp.header
            if c == 1:
                txt = " · ".join(f"{localize_cell_kind(lang, k)} {fmt_int(lang, v)}" for k, v in cp.type_distribution)
                if cp.numeric:
                    txt += f" (n={fmt_int(lang, cp.numeric.n)})"
                return txt
            if c == 2:
                role_txt = tr(lang, f"srole_{cp.semantic_role}")
                if cp.duplicate_count:
                    role_txt += f" · {cp.duplicate_count:,} " + ("tekrar" if lang == "tr" else "duplicates")
                if cp.semantic_role_source == "user_override":
                    role_txt += " *"
                return role_txt
            if c == 3:
                return fmt_int(lang, cp.valid_count)
            if c == 4:
                return fmt_int(lang, cp.missing_count)
            if c == 5:
                return fmt_int(lang, cp.distinct_count)
            if c == 6:
                return cp.min_display or "—"
            if c == 7:
                return cp.max_display or "—"
        if role == Qt.ItemDataRole.ToolTipRole and c == 1 and cp.is_mixed_type:
            return "Örnekler için çift tıklayın" if lang == "tr" else "Double-click for examples"
        if role == Qt.ItemDataRole.BackgroundRole and c == 1 and cp.is_mixed_type:
            return QColor(PALETTES.get(self._theme, PALETTES["light"])["warn_bg"])
        return None


class _RelationsTableModel(QAbstractTableModel):
    """Virtualized table model for discovered inclusion/join candidates."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._rows: tuple[InclusionDependencyInfo, ...] = ()

    def set_lang(self, lang: str) -> None:
        self._lang = lang
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 5)

    def set_rows(self, rows: tuple[InclusionDependencyInfo, ...] | list[InclusionDependencyInfo]) -> None:
        self.beginResetModel()
        self._rows = tuple(rows)
        self.endResetModel()

    def clear(self) -> None:
        if not self._rows:
            return
        self.beginResetModel()
        self._rows = ()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 6

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        headers = (
            ("Left", "Right", "Card.", "Left → Right", "Unmatched rows / keys (L · R)", "Status")
            if self._lang != "tr"
            else ("Sol", "Sağ", "Kard.", "Sol → Sağ", "Eşleşmeyen satır / anahtar (L · R)", "Durum")
        )
        return headers[section] if 0 <= section < len(headers) else ""

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
        r, c = index.row(), index.column()
        if not (0 <= r < len(self._rows)):
            return None
        rel = self._rows[r]
        if c == 0:
            return f"{rel.left_table}.{rel.left_col}"
        if c == 1:
            return f"{rel.right_table}.{rel.right_col}"
        if c == 2:
            return rel.cardinality.replace("_", " ")
        if c == 3:
            return f"{rel.inclusion_ratio:.0%}"
        if c == 4:
            return f"{rel.unmatched_rows} / {rel.unmatched_distinct}  ·  {rel.right_unmatched_rows} / {rel.right_unmatched_distinct}"
        if c == 5:
            return rel.confirmation_status
        return None


class _CandidateKeysModel(QAbstractTableModel):
    """Virtualized table model for candidate keys."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._rows: tuple[CandidateKeyInfo, ...] = ()

    def set_lang(self, lang: str) -> None:
        self._lang = lang
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 4)

    def set_rows(self, rows: tuple[CandidateKeyInfo, ...] | list[CandidateKeyInfo]) -> None:
        self.beginResetModel()
        self._rows = tuple(rows)
        self.endResetModel()

    def clear(self) -> None:
        if not self._rows:
            return
        self.beginResetModel()
        self._rows = ()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 5

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        headers = (
            ("Table", "Columns", "Uniq.", "Nulls", "Status")
            if self._lang != "tr"
            else ("Tablo", "Sütunlar", "Tekillik", "Boşlar", "Durum")
        )
        return headers[section] if 0 <= section < len(headers) else ""

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
        r, c = index.row(), index.column()
        if not (0 <= r < len(self._rows)):
            return None
        k = self._rows[r]
        if c == 0:
            return k.table_id
        if c == 1:
            return ", ".join(k.columns)
        if c == 2:
            return f"{k.uniqueness_ratio:.1%}"
        if c == 3:
            return str(k.null_conflicts)
        if c == 4:
            return k.verification_status
        return None


class _FunctionalDepsModel(QAbstractTableModel):
    """Virtualized table model for functional dependencies."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._rows: tuple[FunctionalDependencyInfo, ...] = ()

    def set_lang(self, lang: str) -> None:
        self._lang = lang
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 4)

    def set_rows(self, rows: tuple[FunctionalDependencyInfo, ...] | list[FunctionalDependencyInfo]) -> None:
        self.beginResetModel()
        self._rows = tuple(rows)
        self.endResetModel()

    def clear(self) -> None:
        if not self._rows:
            return
        self.beginResetModel()
        self._rows = ()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 5

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        headers = (
            ("Table", "Determinant → Dependent", "Violations", "Status", "Examples")
            if self._lang != "tr"
            else ("Tablo", "Belirleyici → Bağımlı", "İhlaller", "Durum", "Örnekler")
        )
        return headers[section] if 0 <= section < len(headers) else ""

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
        r, c = index.row(), index.column()
        if not (0 <= r < len(self._rows)):
            return None
        fd = self._rows[r]
        if c == 0:
            return fd.table_id
        if c == 1:
            return f"{', '.join(fd.determinant_cols)} → {fd.dependent_col}"
        if c == 2:
            return f"{fd.violation_groups} grp / {fd.violation_rows} row"
        if c == 3:
            return fd.status
        if c == 4:
            return "; ".join(fd.sample_violations)
        return None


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
            return present(cell)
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
        self._slot = self._profile_key = self._report_key = None
        self._sheet_choices = {}
        self._projections = {}
        self._plans = {}
        self._relation_status = {}
        self._initial_relations = self._initial_profile = None
        self._tf_page_index = 0
        self._eligible_datasets: tuple[dict[str, Any], ...] = ()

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
        self.context_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.context_lbl.setWordWrap(True)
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
        self.prof_proj_combo.currentIndexChanged.connect(self._selection_changed)
        self.exp_scope_combo.currentIndexChanged.connect(self.prof_region_combo.setCurrentIndex)
        self.prof_col_table.doubleClicked.connect(lambda idx: self._show_exceptions(idx.row(), idx.column()))
        self.prof_col_table.setToolTip("Double-click a mixed column to locate source examples.")
        self.chart_stack.hide()
        self.tf_table.doubleClicked.connect(self._go_to_transform_source)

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

        # Left virtualized column summary table
        self._prof_col_model = _ProfileColumnsModel(self._lang, self)
        self.prof_col_table = QTableView()
        self.prof_col_table.setModel(self._prof_col_model)
        self.prof_col_table.setAlternatingRowColors(True)
        self.prof_col_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.prof_col_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.prof_col_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.prof_col_table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.prof_col_table.verticalHeader().setDefaultSectionSize(26)
        self.prof_col_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.prof_col_table.customContextMenuRequested.connect(self._on_prof_col_context_menu)
        self.prof_col_table.selectionModel().currentRowChanged.connect(lambda cur, _prev: self._on_prof_col_selected(cur.row()))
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
        self.rel_mode = QComboBox()
        self.rel_mode.addItems(["Active + partners", "Workbook", "Exact pair"])
        self.rel_partner = QComboBox()
        self.rel_partner.hide()
        self.rel_mode.currentIndexChanged.connect(lambda i: self.rel_partner.setVisible(i == 2))
        self.rel_mode.currentIndexChanged.connect(self.restore_relations)
        self.rel_partner.currentIndexChanged.connect(self.restore_relations)
        self.rel_discover_btn.clicked.connect(lambda: self.relations_requested.emit(None))
        bar.addWidget(self.rel_mode)
        bar.addWidget(self.rel_partner)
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
        # Sub-insp 0: Relationships / Inclusions (virtualized)
        rel_tab = QWidget()
        rt_lay = QVBoxLayout(rel_tab)
        self._rel_table_model = _RelationsTableModel(self._lang, self)
        self.rel_table = QTableView()
        self.rel_table.setModel(self._rel_table_model)
        self.rel_table.setAlternatingRowColors(True)
        self.rel_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.rel_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.rel_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.rel_table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.rel_table.verticalHeader().setDefaultSectionSize(26)
        self.rel_table.selectionModel().currentRowChanged.connect(lambda cur, _prev: self._on_rel_row_selected(cur.row()))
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

        # Sub-insp 1: Candidate Keys (virtualized)
        self._keys_table_model = _CandidateKeysModel(self._lang, self)
        self.keys_table = QTableView()
        self.keys_table.setModel(self._keys_table_model)
        self.keys_table.setAlternatingRowColors(True)
        self.keys_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.keys_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.keys_table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.keys_table.verticalHeader().setDefaultSectionSize(26)
        insp.addTab(self.keys_table, "Candidate Keys")

        # Sub-insp 2: Functional Deps (virtualized)
        self._fd_table_model = _FunctionalDepsModel(self._lang, self)
        self.fd_table = QTableView()
        self.fd_table.setModel(self._fd_table_model)
        self.fd_table.setAlternatingRowColors(True)
        self.fd_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.fd_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.fd_table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.fd_table.verticalHeader().setDefaultSectionSize(26)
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
        self.operation = QComboBox()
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
            self.operation.addItem(label.lstrip("+ "), op)
        self.column = QComboBox()
        self.argument = QComboBox()
        self.option = QComboBox()
        self.input_text = QLineEdit()
        self.apply_step = QPushButton()
        for field in (self.operation, self.column, self.argument, self.option, self.input_text, self.apply_step):
            ops.addWidget(field)
        self.operation.currentIndexChanged.connect(self._update_editor)
        self.apply_step.clicked.connect(self._commit_editor)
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
        self.tf_remove_btn = rm_btn = QPushButton()
        rm_btn.clicked.connect(self._tf_remove_selected_step)
        self.tf_preview_btn = run_btn = QPushButton()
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
        self.exp_full_chk.setChecked(self.tf_full_chk.isChecked())
        self.exp_full_chk.toggled.connect(self.tf_full_chk.setChecked)
        self.tf_full_chk.toggled.connect(self.exp_full_chk.setChecked)
        self.exp_partial_chk = QCheckBox("Allow partial output at resource limits")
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
        self._prof_col_model.set_theme(theme)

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
        self._prof_col_model.set_lang(lang)
        self._rel_table_model.set_lang(lang)
        self._keys_table_model.set_lang(lang)
        self._fd_table_model.set_lang(lang)

        for i in range(self.prof_proj_combo.count()):
            m = self.prof_proj_combo.itemData(i)
            self.prof_proj_combo.setItemText(i, tr(lang, f"proj_{m}"))

        self.rel_discover_btn.setText(tr(lang, "ds_discover_rel"))
        for i, title in enumerate(("Etkin + adaylar", "Kitap", "Kesin çift") if lang == "tr"
                                  else ("Active + partners", "Workbook", "Exact pair")):
            self.rel_mode.setItemText(i, title)
        self.rel_png_btn.setText(tr(lang, "ds_export_erd_png"))
        self.rel_svg_btn.setText(tr(lang, "ds_export_erd_svg"))
        self.rel_confirm_btn.setText(tr(lang, "ds_rel_confirm"))
        self.rel_dismiss_btn.setText(tr(lang, "ds_rel_dismiss"))

        self.apply_step.setText("Ekle ve önizle" if lang == "tr" else "Add and preview")
        self.tf_remove_btn.setText("Adımı kaldır" if lang == "tr" else "Remove step")
        self.tf_preview_btn.setText("Önizlemeyi uygula" if lang == "tr" else "Apply preview")
        names = ("Filtrele", "Sırala", "Sütunlar", "Ad değiştir", "Tür değiştir", "Temizle", "Tekilleştir",
                 "Grupla", "Birleştir", "Özeti aç", "Özetle") if lang == "tr" else (
                 "Filter", "Sort", "Columns", "Rename", "Cast type", "Clean", "Deduplicate", "Group", "Join", "Unpivot", "Pivot")
        for i, name in enumerate(names):
            self.operation.setItemText(i, name)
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
        self._slot = self._profile_key = self._report_key = None
        self._plans.clear()
        self._sheet_choices.clear()
        self._projections.clear()
        self._relation_status.clear()
        self._eligible_datasets = ()
        self._initial_relations = self._initial_profile = None
        self._overview = None
        self._sheet = None
        self.prof_states_lbl.clear()
        self.prof_mv_btn.setEnabled(False)
        self.chart_stack.hide()
        self.prof_scatter_combo.clear()
        self.tf_page_lbl.clear()
        self.tf_telemetry_lbl.clear()
        self.rel_cov_lbl.clear()
        self.rel_evidence_lbl.clear()
        self.rel_cov_lbl.setToolTip("")
        self.rel_png_btn.setEnabled(False)
        self.rel_svg_btn.setEnabled(False)
        self.prof_region_combo.blockSignals(True)
        self.prof_region_combo.clear()
        self.prof_region_combo.blockSignals(False)
        self._intel = None
        self._dataset = None
        self._profile = None
        self._multivar = None
        self._relations = None
        self._tf_history = None
        self._tf_result = None
        self.tf_orig_chk.setChecked(False)
        self.tf_full_chk.setChecked(False)
        self.context_lbl.setText("—")
        self.extract_btn.setEnabled(False)
        self.sql_btn.setEnabled(False)
        self._prof_col_model.clear()
        self.prof_tech_box.clear()
        self.erd_view.render_report(None)
        self._rel_table_model.clear()
        self._keys_table_model.clear()
        self._fd_table_model.clear()
        self.tf_steps_list.clear()
        self.tf_model.set_result(None)
        self.exp_status_lbl.setText("")

    def apply_initial_preparation(
        self,
        profile_pair: tuple[RegionDataset, RegionProfileReport] | None,
        relations_report: RelationalDiscoveryReport | None,
        eligible_datasets: tuple[dict[str, Any], ...] = (),
    ) -> None:
        """Install pre-computed initial profile, schemas, and relations without resetting workbook readiness."""
        self._eligible_datasets = tuple(eligible_datasets or ())
        if isinstance(profile_pair, tuple) and len(profile_pair) == 2:
            self._initial_profile = (self._profile_key, profile_pair)
            self.set_profile_result(*profile_pair)
        if relations_report is not None:
            self.rel_mode.setCurrentIndex(1)
            self._initial_relations = (self._workbook_key(), relations_report)
            self.restore_relations()

    def set_context(
        self,
        overview: WorkbookOverview | None,
        sheet: SheetSummary | None,
        intelligence: WorkbookIntelligence | None = None,
    ) -> None:
        if overview is None:
            self.clear()
            return
        changed = self._sheet is None or sheet is None or self._sheet.name != sheet.name
        self._overview, self._sheet = overview, sheet
        if intelligence is not None:
            self._intel = intelligence
        if changed:
            self._save_plan()
            self._slot = self._tf_history = None
        self.refresh_partners(overview, sheet)
        self.subtabs.setEnabled(bool(sheet and sheet.accessible))
        self.extract_btn.setEnabled(overview.visible_sheets > 0)
        self.sql_btn.setEnabled(overview.visible_sheets > 0)
        if sheet is None or not sheet.accessible:
            self._save_plan()
            self._slot = self._tf_history = None
            self._clear_profile()
            self._clear_relations()
            self.context_lbl.setText(tr(self._lang, "ws_select_prompt"))
            return

        options = tuple(repr(r) for r in sheet.regions)
        if changed or options != getattr(self, "_options", None):
            self._options = options
            self._populate_region_combos(sheet)
        else:
            self._restore_profile()
            self.restore_relations()
        self._update_context()

    def refresh_partners(self, overview, sheet):
        current = self.rel_partner.currentData()
        self.rel_partner.blockSignals(True)
        self.rel_partner.clear()
        for other in overview.sheets if overview else ():
            if other.accessible and (sheet is None or other.index != sheet.index):
                self.rel_partner.addItem(other.name, other.index)
        self.rel_partner.setCurrentIndex(max(0, self.rel_partner.findData(current)))
        self.rel_partner.blockSignals(False)

    def _session(self):
        return getattr(getattr(self.window(), "controller", None), "session", None)

    def relation_request(self, target_regions=None):
        mode = self.rel_mode.currentIndex()
        committed = self.committed_plan()
        source = self._sheet
        if isinstance(target_regions, list):
            targets = target_regions
        elif mode == 1:
            targets = None
        elif source and source.accessible:
            targets = [(source, self.prof_region_combo.currentData())]
            partners = [sh for sh in self._overview.sheets if sh.accessible and sh.index != source.index]
            if mode == 2:
                partners = [sh for sh in partners if sh.index == self.rel_partner.currentData()]
                if not partners:
                    return None
            else:
                partners.sort(
                    key=lambda partner: (
                        not (
                            (partner.declared_cols or 0) >= 2
                            and (partner.declared_rows or 0) >= 2
                        ),
                        -(partner.xml_size_bytes or 0),
                        partner.index,
                    )
                )
            for sh in partners[:3]:
                targets.append((sh, next((r for r in sh.regions if r.source == "excel_table"), None)))
        else:
            targets = []
        return targets, committed if targets != [] else None, mode == 2

    def _workbook_key(self):
        session = self._session()
        if session:
            return relation_identity(session, self._overview, None, None, False)

    def relation_status(self, value):
        owner = self.window().controller.relation_owner
        self._relation_status[owner] = value
        if owner == self._request_key():
            self.rel_cov_lbl.setText(value)

    def _request_key(self):
        session = self._session()
        if not session or not self._sheet or not self._sheet.accessible:
            return None
        spec = self.relation_request()
        return relation_identity(session, self._overview, *spec) if spec else None

    def restore_relations(self):
        session = self._session()
        key = self._request_key()
        if not session or not key or session.closed or session._source_invalid:
            self._clear_relations()
            return
        try:
            if session.remote:
                self.window().controller.verify_source_async(self._lang)
            else:
                session.verify_source_unchanged()
        except Exception as exc:
            from ..diagnostics import classify_runtime_error
            self._clear_relations()
            self._clear_profile()
            self.window().controller.error_occurred.emit(classify_runtime_error(exc, self._lang))
            return
        report = session.relation_reports.get(key)
        status = self._relation_status.get(key)
        if report is not None:
            self._relation_status.pop(key, None)
            status = None
        elif self.rel_mode.currentIndex() == 1 and self._initial_relations:
            original, initial = self._initial_relations
            committed = self.committed_plan()
            if (original == self._workbook_key() and committed and not committed[0].steps
                    and not committed[1] and not committed[0].use_original_view):
                key, report = original, initial
        if report is not self._relations or key != self._report_key:
            self._clear_relations()
            self._report_key = key
            if report is not None:
                self.set_relations_result(report)
        if status:
            self.rel_cov_lbl.setText(status)

    def _clear_relations(self):
        self._report_key = None
        self._relations = None
        self.rel_cov_lbl.setText("Hazır" if self._lang == "tr" else "Not started")
        self.rel_evidence_lbl.clear()
        self.rel_cov_lbl.setToolTip("")
        self.rel_png_btn.setEnabled(False)
        self.rel_svg_btn.setEnabled(False)
        self.erd_view.render_report(None)
        self._rel_table_model.clear()
        self._keys_table_model.clear()
        self._fd_table_model.clear()

    def _update_context(self) -> None:
        if not self._sheet or not self._sheet.accessible:
            return
        n = len(self._tf_history.current.steps) if self._tf_history else 0
        reg = self.prof_region_combo.currentData()
        scope = reg.cell_range if reg else self.prof_region_combo.currentText()
        detail = (f"{self._sheet.observed_rows:,} taranan satır · {n} adım" if self._lang == "tr"
                  else f"{self._sheet.observed_rows:,} observed rows · {n} steps")
        self.context_lbl.setText(f"{self._sheet.name}  /  {scope}  ·  {self.prof_proj_combo.currentText()}  ·  "
                                 f"{localize_coverage(self._lang, self._sheet.coverage)}  ·  {detail}")

    def _save_plan(self):
        if self._slot and self._tf_history:
            self._plans[self._slot] = (self._tf_history, self.tf_orig_chk.isChecked(),
                                       self.tf_full_chk.isChecked(), self.rel_mode.currentIndex(),
                                       self.rel_partner.currentData())

    def _selection_changed(self):
        if not self._sheet or not self._sheet.accessible:
            return
        region = self.prof_region_combo.currentData()
        mode = self.prof_proj_combo.currentData() or "typed_table"
        slot = (self._sheet.name, repr(region), mode)
        region_id = region.region_id if region else None
        self._sheet_choices[self._sheet.name] = region_id
        self._projections[self._sheet.name, region_id] = mode
        if slot != self._slot:
            self._save_plan()
            self._slot = slot
            self._tf_history = None
            saved = self._plans.get(slot)
            history, original, full, scope, partner = saved or (
                TransformHistory(TransformPlan(sheet_name=self._sheet.name, region=region, projection_mode=mode)),
                False, False, self.rel_mode.currentIndex(), self.rel_partner.currentData())
            self.tf_orig_chk.setChecked(original)
            self.tf_full_chk.setChecked(full)
            self._tf_history = history
            for combo, index in ((self.rel_mode, scope),
                                 (self.rel_partner, max(0, self.rel_partner.findData(partner)))):
                combo.blockSignals(True)
                combo.setCurrentIndex(index)
                combo.blockSignals(False)
            self.rel_partner.setVisible(scope == 2)
            self._refresh_transform_steps()
            self._update_editor()
        self._restore_profile()
        self.restore_relations()

    def _show_exceptions(self, r: int, column: int) -> None:
        if not self._profile or not self._dataset or r < 0 or r >= len(self._profile.columns):
            return
        cp = self._profile.columns[r]
        cells = (row[r] for row in self._dataset.rows if r < len(row))
        examples = {}
        for cell in cells:
            if cell.kind not in (cp.dominant_type, "empty") or cell.value_state == "conversion_failed":
                examples[f"{cell.coord}  ·  {cell.display[:50]}"] = (cell.row, cell.col)
                if len(examples) >= 200:
                    break
        if examples:
            selected, ok = QInputDialog.getItem(self, cp.header, "Kaynak örnekleri" if self._lang == "tr"
                                              else "Source examples (up to 200)", list(examples), 0, False)
            if ok:
                self.window()._navigate_to_cell(self._sheet.name, *examples[selected])

    def _go_to_transform_source(self, index: QModelIndex) -> None:
        if self._tf_result and index.isValid():
            row = self._tf_result.source_row_numbers[index.row()]
            if row:
                self.window()._navigate_to_cell(self._sheet.name, row, 1)

    def _populate_region_combos(self, sheet: SheetSummary) -> None:
        self.prof_region_combo.blockSignals(True)
        self.prof_region_combo.clear()
        self.exp_scope_combo.blockSignals(True)
        self.exp_scope_combo.clear()
        for reg in sheet.regions:
            lbl = (f"≈ {reg.cell_range}" if reg.source == "detected_block" else f"{reg.name} [{reg.cell_range}]")
            self.prof_region_combo.addItem(lbl, reg)
            self.exp_scope_combo.addItem(lbl, reg)
        self.prof_region_combo.addItem(tr(self._lang, "ws_region_all"), None)
        self.exp_scope_combo.addItem(tr(self._lang, "ws_region_all"), None)
        choice = self._sheet_choices.get(sheet.name)
        if sheet.name in self._sheet_choices:
            for i in range(self.prof_region_combo.count()):
                item = self.prof_region_combo.itemData(i)
                if (item.region_id if item else None) == choice:
                    self.prof_region_combo.setCurrentIndex(i)
                    break
        self.exp_scope_combo.blockSignals(False)
        self.prof_region_combo.blockSignals(False)
        self._on_prof_region_changed()

    def _on_prof_region_changed(self) -> None:
        reg: RegionInfo | None = self.prof_region_combo.currentData()
        if reg is not None:
            label = localize_region_kind(self._lang, reg.region_kind)
            self.prof_kind_pill.setText(("≈ " if reg.source == "detected_block" else "") + label)
            dflt = default_projection_for_region(reg)
        else:
            self.prof_kind_pill.setText("Worksheet")
            dflt = "typed_table"
        if dflt == "canonical_coordinates" and reg and reg.headers:
            dflt = "typed_table"
        self.exp_scope_combo.setCurrentIndex(self.prof_region_combo.currentIndex())
        dflt = self._projections.get((self._sheet.name, reg.region_id if reg else None), dflt)
        idx = self.prof_proj_combo.findData(dflt)
        if idx >= 0:
            self.prof_proj_combo.blockSignals(True)
            self.prof_proj_combo.setCurrentIndex(idx)
            self.prof_proj_combo.blockSignals(False)
        self._selection_changed()

    # ------------------------------------------------------------------
    # Profile & Multivariate handlers
    # ------------------------------------------------------------------
    def committed_plan(self):
        if self._tf_history is None:
            return None
        plan = self._tf_history.current.clone()
        plan.region = self.prof_region_combo.currentData()
        plan.projection_mode = self.prof_proj_combo.currentData() or "typed_table"
        plan.use_original_view = self.tf_orig_chk.isChecked()
        return plan, self.tf_full_chk.isChecked()

    def _clear_profile(self):
        self._profile_key = None
        self.tf_prev_btn.setEnabled(False)
        self.tf_next_btn.setEnabled(False)
        self._dataset = self._profile = self._multivar = self._tf_result = None
        self._prof_col_model.clear()
        self.prof_mv_btn.setEnabled(False)
        self.prof_states_lbl.clear()
        self.prof_tech_box.clear()
        self.chart_stack.hide()
        self.prof_scatter_combo.clear()
        self.tf_model.set_result(None)
        self.tf_page_lbl.clear()
        self.tf_telemetry_lbl.clear()
        self.exp_status_lbl.clear()

    def _restore_profile(self):
        sess = self._session()
        if not sess or not self._sheet or not self._sheet.accessible or sess._source_invalid:
            self._clear_profile()
            return
        key = (id(sess), sess.snapshot_revision,
               dataset_identity(sess, self._sheet, self.prof_region_combo.currentData()),
               repr(self.committed_plan()))
        if self._profile_key == key:
            return
        self._clear_profile()
        self._profile_key = key
        cache = sess.resources.observation_cache
        pair = cache.get(("profile", key))
        if pair is None and self._initial_profile and self._initial_profile[0] == key:
            pair = self._initial_profile[1]
        if pair:
            self.set_profile_result(*pair)
            mv = cache.get(("multivariate", key))
            if mv:
                self.set_multivariate_result(mv)
        preview = cache.get(("preview", key))
        if preview:
            self.set_transform_result(preview)
        self._update_editor()

    def receive_analysis(self, kind, owner, result):
        sess = self._session()
        if not sess or not owner or owner[0] != id(sess) or sess._source_invalid:
            return
        cache = sess.resources.observation_cache
        if kind == "profile":
            ds, report = result
            size = 8192 + len(ds.rows) * max(1, len(ds.headers)) * 384 + len(report.columns) * 8192
            if self._initial_profile and self._initial_profile[0] == owner:
                self._initial_profile = None
            cache.put(("multivariate", owner), None, 64)
        elif kind == "preview":
            size = 8192 + len(result.headers) * len(result.rows) * 384
        else:
            size = (8192 + 160 * len(result.numeric_cols) ** 2 + 48 * len(result.missingness_cols) ** 2
                    + 160 * sum(map(len, result.scatter_pairs.values()))
                    + 384 * len(result.categorical_associations))
        cache.put((kind, owner), result, size)
        if owner == self._profile_key:
            if kind == "profile":
                self.set_profile_result(*result)
            elif kind == "preview":
                self.set_transform_result(result)
            else:
                self.set_multivariate_result(result)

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
        if not self._sheet or dataset.sheet_name != self._sheet.name:
            return
        self._dataset = dataset
        self.chart_stack.show()
        self.prof_chart_mode.setCurrentIndex(0)
        self._profile = report
        self._multivar = None
        self.prof_mv_btn.setEnabled(report.col_count >= 2)
        lang = self._lang
        self.prof_states_lbl.setText(
            f"{report.sheet_name} · {report.cell_range} · {tr(lang, f'proj_{report.projection_mode}')} · "
            f"{fmt_int(lang, report.row_count)}r × {report.col_count}c · {localize_coverage(lang, report.coverage_status)}"
        )

        self._prof_col_model.set_columns(report.columns)
        self.prof_col_table.resizeColumnsToContents()
        for i in range(self._prof_col_model.columnCount()):
            self.prof_col_table.setColumnWidth(i, min(380, self.prof_col_table.columnWidth(i) + 20))
        self._update_editor()
        if report.columns:
            self.prof_col_table.selectRow(0)
            self._on_prof_col_selected(0)

    def _on_prof_col_context_menu(self, pos: Any) -> None:
        row = self.prof_col_table.indexAt(pos).row()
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
            items = [(k or "(Blank)", c, f"{c:,} · {share:.2%}" if share >= 0.0001 else f"{c:,} · <0.01%") for k, c, share in cp.categorical.top_categories]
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
        if self._profile is None:
            return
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
            r = self.prof_col_table.currentIndex().row()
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
        self.rel_evidence_lbl.clear()
        note = ("Çift başına tek bağlantı · tüm adaylar tabloda" if self._lang == "tr"
                else "One link per table pair · all candidates listed")
        self.rel_cov_lbl.setWordWrap(True)
        outcome = (f"{len(report.inclusions)} links" if report.inclusions else
                   ("Eşleşme bulunamadı" if self._lang == "tr" else "No matches in inspected scope"))
        self.rel_cov_lbl.setText(f"{outcome} · {report.coverage_note} ({report.budget_note})")
        self.rel_cov_lbl.setToolTip(note + "\n" + "\n".join(f"{t.table_id}: {t.row_count}" for t in report.tables))
        self.rel_png_btn.setEnabled(bool(report.tables))
        self.rel_svg_btn.setEnabled(bool(report.tables))
        self.erd_view.render_report(report)

        self._rel_table_model.set_rows(report.inclusions)
        self.rel_table.resizeColumnsToContents()

        self._keys_table_model.set_rows(report.keys)
        self.keys_table.resizeColumnsToContents()

        self._fd_table_model.set_rows(report.functional_deps)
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
        row = self.rel_table.currentIndex().row()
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
        if self._initial_relations and self._report_key == self._initial_relations[0]:
            self._initial_relations = (self._report_key, self._relations)
        elif self._session() and self._report_key:
            self._session().relation_reports[self._report_key] = self._relations
        self.set_relations_result(self._relations)

    def _export_erd_png(self) -> None:
        p, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ds_export_erd_png"), suggested_path("excellens_erd.png"), "PNG (*.png)")
        if p:
            save_picture(self, self._lang, Path(p), self.erd_view.export_png)

    def _export_erd_svg(self) -> None:
        p, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ds_export_erd_svg"), suggested_path("excellens_erd.svg"), "SVG (*.svg)")
        if p:
            save_picture(self, self._lang, Path(p), self.erd_view.export_svg)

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
        self._update_context()
        for index, st in enumerate(plan.steps, 1):
            def describe(value):
                if isinstance(value, dict):
                    return ", ".join(f"{k} → {describe(v)}" for k, v in value.items())
                if isinstance(value, (tuple, list)):
                    return ", ".join(map(describe, value))
                return str(value)
            detail = " · ".join(f"{k.replace('_', ' ')} {describe(v)}" for k, v in st.params.items() if v != "")
            if st.op == "sort":
                labels = ("Azalan", "Artan") if self._lang == "tr" else ("Descending", "Ascending")
                detail = ", ".join(f"{col} {labels[int(asc)]}" for col, asc in st.params.get("specs", []))
            op_index = self.operation.findData(st.op)
            name = self.operation.itemText(op_index) if op_index >= 0 else st.op.replace("_", " ").title()
            it = QListWidgetItem(f"{index}. {name}  ·  {detail}")
            it.setToolTip(it.text())
            it.setData(Qt.ItemDataRole.UserRole, st.step_id)
            self.tf_steps_list.addItem(it)

    def _run_transform(self, page_index: int = 0) -> None:
        if self._sheet is None or not self._sheet.accessible or self._tf_history is None:
            return
        self._restore_profile()
        self.restore_relations()
        self._tf_result = None
        self._tf_page_index = max(0, page_index)
        plan = self._tf_history.current
        plan.region = self.prof_region_combo.currentData()
        plan.projection_mode = self.prof_proj_combo.currentData() or "typed_table"
        plan.use_original_view = self.tf_orig_chk.isChecked()
        self.tf_model.set_result(None)
        self.tf_telemetry_lbl.setText(tr(self._lang, "stage_transforming"))
        self.transform_requested.emit(self._sheet, plan, self._tf_page_index, self.tf_full_chk.isChecked())

    def set_transform_result(self, res: TransformExecutionResult) -> None:
        if not self._sheet or self._sheet.name != res.sheet_name:
            return
        self._tf_result = res
        if self.column.count() != len(res.headers) or any(
                self.column.itemText(i) != name for i, name in enumerate(res.headers)):
            self._update_editor()
        self._tf_page_index = res.page_index
        self.tf_model.set_result(res)
        fm = self.tf_table.fontMetrics()
        for i, name in enumerate(res.headers[:64]):
            self.tf_table.setColumnWidth(i, max(110, min(fm.horizontalAdvance(name) + 36, 300)))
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

    def _update_editor(self) -> None:
        op = self.operation.currentData()
        cols = self._available_transform_cols()
        prev = self.column.currentText()
        self.column.clear()
        self.column.addItems(cols)
        if prev in cols:
            self.column.setCurrentText(prev)
        self.column.setVisible(op not in ("normalize_whitespace", "deduplicate", "select_columns"))
        self.argument.clear()
        self.option.clear()
        self.argument.setVisible(op in ("cast_type", "sort", "group_by", "join", "pivot"))
        self.option.setVisible(op in ("group_by", "pivot"))
        self.input_text.clear()
        self.input_text.setVisible(op in ("filter", "rename_columns", "deduplicate", "select_columns", "join"))
        self.apply_step.setEnabled(bool(cols))
        if op == "sort":
            self.argument.addItems(["Artan", "Azalan"] if self._lang == "tr" else ["Ascending", "Descending"])
        elif op == "cast_type":
            self.argument.addItems(["integer", "decimal", "date", "boolean", "text"])
        elif op in ("group_by", "pivot"):
            self.argument.addItems(cols)
            self.argument.setCurrentIndex(min(1, len(cols) - 1))
            self.option.addItems(cols if op == "pivot" else ["count", "sum", "mean", "min", "max", "distinct_count"])
            if op == "pivot":
                self.option.setCurrentIndex(min(2, len(cols) - 1))
        elif op == "join" and self._overview:
            self.argument.addItems([sh.name for sh in self._overview.sheets if sh.accessible])
        if op in ("deduplicate", "select_columns"):
            self.input_text.setText(", ".join(cols))
        hints = {"join": ("Sağ anahtar", "Right key"), "filter": ("Metin veya >100", "Contains or >100"),
                 "rename_columns": ("Yeni ad", "New name")}
        hint = hints.get(op, ("Sütunlar", "Columns"))[self._lang != "tr"]
        self.input_text.setPlaceholderText(hint)
        for field, name in ((self.input_text, hint), (self.column, "Column"), (self.argument, "Argument"),
                            (self.option, "Value / aggregation")):
            field.setAccessibleName(name)
            field.setToolTip(name)

    def _commit_editor(self) -> None:
        if self._tf_history is None or self._sheet is None:
            return
        op = self.operation.currentData()
        cols = self._available_transform_cols()
        col, arg, opt = (field.currentText() for field in (self.column, self.argument, self.option))
        value = self.input_text.text().strip()
        if op in ("join", "filter", "rename_columns") and not value:
            self.input_text.setFocus()
            return
        if op == "sort":
            params = dict(specs=[(col, self.argument.currentIndex() == 0)])
        elif op == "filter":
            numeric = value.startswith((">", "<", "=")) or ".." in value
            params = dict(column=col, text_query="" if numeric else value, numeric_expr=value if numeric else "")
        elif op == "rename_columns":
            params = dict(mapping={col: value})
        elif op == "cast_type":
            params = dict(column=col, target_type=arg)
        elif op == "normalize_whitespace":
            params = dict(columns=cols, trim=True, collapse=True)
        elif op in ("deduplicate", "select_columns"):
            chosen = [v.strip() for v in value.split(",")]
            if not all(c in cols for c in chosen) or len(set(chosen)) != len(chosen):
                self.input_text.selectAll()
                self.input_text.setFocus()
                return
            params = dict(columns=chosen)
        elif op == "group_by":
            params = dict(group_cols=[col], aggs=[(arg, opt, f"{opt}_{arg}")])
        elif op == "join":
            params = dict(right_sheet=arg, left_col=col, right_col=value, how="left")
        elif op == "unpivot":
            params = dict(id_cols=[col], value_cols=[c for c in cols if c != col], var_name="Variable", val_name="Value")
        elif op == "pivot":
            if len({col, arg, opt}) < 3:
                self.tf_telemetry_lbl.setText("Select three different columns.")
                return
            params = dict(index_col=col, pivot_col=arg, value_col=opt, agg="sum")
        else:
            return
        plan = self._tf_history.current
        plan.steps.append(TransformStep.create(op, **params))
        self._tf_history.push(plan)
        self._refresh_transform_steps()
        self._run_transform(0)

    # ------------------------------------------------------------------
    # Export Tab handlers
    # ------------------------------------------------------------------
    def _refresh_export_formats(self) -> None:
        mode = self.exp_mode_combo.currentData() or "analytical"
        self.exp_scope_combo.setEnabled(mode == "analytical")
        self.exp_src_row_chk.setEnabled(mode == "analytical")
        self.exp_full_chk.setEnabled(mode in ("analytical", "relational"))
        self.exp_partial_chk.setEnabled(mode in ("analytical", "relational"))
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
            dest_str, _ = QFileDialog.getSaveFileName(self, "Save Export", suggested_path(f"{stem}_{mode}.{fmt}"), ext_map.get(fmt, "All (*.*)"))
        if not dest_str:
            return
        dest = Path(dest_str)
        if same_path(self._overview.source_path, dest):
            QMessageBox.warning(self, "Export", tr(self._lang, "ext_source_collision"))
            return
        allow_overwrite = False
        exists = probe_paths(dest.exists, dest)
        if not is_dir and exists and is_network(dest):
            QMessageBox.warning(self, "Export", tr(self._lang, "ext_network_exists"))
            return
        if not is_dir and exists:
            ans = QMessageBox.question(self, "Export", tr(self._lang, "ext_overwrite_confirm", path=dest.name))
            if ans != QMessageBox.StandardButton.Yes:
                return
            allow_overwrite = True
        elif is_dir and exists:
            allow_overwrite = True

        plan = self._tf_history.current if self._tf_history else TransformPlan(sheet_name=self._sheet.name, region=self.exp_scope_combo.currentData(), projection_mode=self.prof_proj_combo.currentData() or "typed_table")
        plan.region = self.exp_scope_combo.currentData()
        plan.projection_mode = self.prof_proj_combo.currentData() or "typed_table"

        plan.use_original_view = self.tf_orig_chk.isChecked()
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
