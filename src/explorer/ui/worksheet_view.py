"""Virtualized Worksheet Explorer with non-destructive Working View (sort, filter, columns, export)."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStackedWidget,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n import fmt_int, localize_cell_kind, localize_value_state, tr
from ..models import CellInfo, RegionInfo, SheetPage, SheetSummary
from ..presentation import present
from ..session import col_letter
from ..working_view import (
    _ALL_STATES,
    ColumnFilterSpec,
    DistinctValuesSample,
    SortSpec,
    WorkingViewPageResult,
    WorkingViewState,
    collect_distinct_values,
)
from ..xray import XRaySheetMap
from .icons import make_icon
from .theme import PALETTES
from .xray_view import XRayMiniPreviewWidget


class SheetTableModel(QAbstractTableModel):
    """Virtual table model backed by bounded SheetPage rows preserving original Excel coordinates."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._page: SheetPage | None = None
        self._lang = "en"
        self._theme = "light"
        self._search_term = ""
        self._visible_cols: tuple[int, ...] = ()
        self._sort_col: int | None = None
        self._sort_asc: bool = True
        self._filtered_cols: set[int] = set()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.layoutChanged.emit()

    def set_search(self, term: str) -> None:
        self._search_term = term.strip().casefold()
        if self._page and self._page.rows and self._page.max_col:
            tl = self.index(0, 0)
            br = self.index(len(self._page.rows) - 1, self._page.max_col - 1)
            self.dataChanged.emit(tl, br, [Qt.ItemDataRole.BackgroundRole])

    def set_working_indicators(
        self,
        visible_cols: tuple[int, ...],
        sort: SortSpec | None,
        filtered_cols: set[int],
    ) -> None:
        self._visible_cols = visible_cols
        self._sort_col = sort.col_index if sort else None
        self._sort_asc = sort.ascending if sort else True
        self._filtered_cols = set(filtered_cols)
        if self._page:
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, max(0, self.columnCount() - 1))

    def set_page(self, page: SheetPage | None) -> None:
        self.beginResetModel()
        self._page = page
        if page and page.rows and page.rows[0]:
            self._visible_cols = tuple(c.col for c in page.rows[0])
        elif page:
            self._visible_cols = tuple(range(1, page.max_col + 1))
        else:
            self._visible_cols = ()
        self.endResetModel()

    def excel_col_for_section(self, section: int) -> int:
        if 0 <= section < len(self._visible_cols):
            return self._visible_cols[section]
        return section + 1

    def cell_at(self, row: int, col: int) -> CellInfo | None:
        if self._page is None or not (0 <= row < len(self._page.rows)):
            return None
        r = self._page.rows[row]
        if not (0 <= col < len(r)):
            return None
        return r[col]

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._page is None:
            return 0
        return len(self._page.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._page is None:
            return 0
        return self._page.max_col

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole or self._page is None:
            return None
        if orientation == Qt.Orientation.Horizontal:
            base = self._page.headers[section] if 0 <= section < len(self._page.headers) else ""
            ex_col = self.excel_col_for_section(section)
            badges: list[str] = []
            if self._sort_col == ex_col:
                badges.append("▲" if self._sort_asc else "▼")
            if ex_col in self._filtered_cols:
                badges.append("⧩")
            return f"{base} {' '.join(badges)}".strip() if badges else base
        if 0 <= section < len(self._page.rows) and self._page.rows[section]:
            return str(self._page.rows[section][0].row)
        return str(self._page.start_row + section)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self._page is None:
            return None
        cell = self.cell_at(index.row(), index.column())
        if cell is None:
            return None
        pal = PALETTES.get(self._theme, PALETTES["light"])

        if role == Qt.ItemDataRole.DisplayRole:
            if cell.value_state in ("conversion_failed", "conversion_failure"):
                return "⚠ " + localize_value_state(self._lang, cell.value_state)
            if cell.value_state == "empty_string":
                return '""'
            return present(cell)
        if role == Qt.ItemDataRole.ToolTipRole:
            shown = present(cell)
            raw = f" | Raw: {cell.raw_value}" if cell.raw_value and cell.raw_value != shown else ""
            if cell.formula:
                cache_txt = shown if cell.has_cached_value else "No cached value"
                return f"{cell.coord} | Formula: {cell.formula} | Value: {cache_txt}{raw}"
            return f"{cell.coord} | {shown}{raw}"
        if role == Qt.ItemDataRole.TextAlignmentRole:
            numeric = isinstance(cell.value, (int, float, Decimal)) and not isinstance(cell.value, bool)
            if cell.kind in ("number", "percent", "currency") or (numeric and cell.value_state in ("value", "numeric_zero")):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            if cell.kind == "error":
                return QColor(pal["err_fg"])
            if cell.value_state == "missing_formula_cache":
                return QColor(pal["warn_fg"])
            if cell.formula is not None:
                return QColor(pal["formula_fg"])
            return None
        if role == Qt.ItemDataRole.BackgroundRole:
            if self._search_term and self._search_term in cell.display.casefold():
                return QColor(pal["warn_bg"])
            if cell.kind == "error":
                return QColor(pal["err_bg"])
            return None
        if role == Qt.ItemDataRole.FontRole and cell.row == 1 and cell.kind == "text":
            f = QFont()
            f.setBold(True)
            return f
        return None


class ColumnFilterDialog(QDialog):
    """Per-column sort, text/numeric/date filters, explicit value-state checkboxes, and distinct list."""

    def __init__(
        self,
        col_index: int,
        col_label: str,
        current_filter: ColumnFilterSpec | None,
        current_sort: SortSpec | None,
        distinct_sample: DistinctValuesSample | None,
        lang: str = "en",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._col_index = col_index
        self._lang = lang
        self._current_filter = current_filter
        self.sort_action: str | None = None  # "asc" | "desc" | "clear" | None
        self.hide_requested: bool = False
        self.result_filter: ColumnFilterSpec | None = None

        self.setWindowTitle(tr(lang, "wv_filter_title", col=col_label))
        self.resize(440, 560)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        # Quick sort & hide row
        sort_row = QHBoxLayout()
        btn_asc = QPushButton(tr(lang, "wv_sort_asc"))
        btn_asc.clicked.connect(lambda: self._choose_sort("asc"))
        btn_desc = QPushButton(tr(lang, "wv_sort_desc"))
        btn_desc.clicked.connect(lambda: self._choose_sort("desc"))
        btn_clr_s = QPushButton(tr(lang, "wv_sort_clear"))
        btn_clr_s.setEnabled(bool(current_sort and current_sort.col_index == col_index))
        btn_clr_s.clicked.connect(lambda: self._choose_sort("clear"))
        btn_hide = QPushButton(tr(lang, "wv_hide_col"))
        btn_hide.clicked.connect(self._choose_hide)
        sort_row.addWidget(btn_asc)
        sort_row.addWidget(btn_desc)
        sort_row.addWidget(btn_clr_s)
        sort_row.addWidget(btn_hide)
        lay.addLayout(sort_row)

        # Text / numeric / date filters
        self.text_edit = QLineEdit(current_filter.text_query if current_filter else "")
        self.text_edit.setPlaceholderText(tr(lang, "wv_text_filter"))
        self.num_edit = QLineEdit(current_filter.numeric_expr if current_filter else "")
        self.num_edit.setPlaceholderText(tr(lang, "wv_num_filter"))

        date_row = QHBoxLayout()
        self.date_from_edit = QLineEdit(current_filter.date_from if current_filter else "")
        self.date_from_edit.setPlaceholderText("YYYY-MM-DD (from)")
        self.date_to_edit = QLineEdit(current_filter.date_to if current_filter else "")
        self.date_to_edit.setPlaceholderText("YYYY-MM-DD (to)")
        date_row.addWidget(self.date_from_edit)
        date_row.addWidget(self.date_to_edit)

        lay.addWidget(self.text_edit)
        lay.addWidget(self.num_edit)
        lay.addLayout(date_row)

        # Value states
        st_lbl = QLabel(tr(lang, "wv_states_hdr"))
        st_lbl.setObjectName("KpiLabel")
        lay.addWidget(st_lbl)
        self.state_checks: dict[str, QCheckBox] = {}
        allowed_st = current_filter.allowed_states if current_filter else None
        st_grid = QVBoxLayout()
        st_grid.setSpacing(2)
        for st in _ALL_STATES:
            chk = QCheckBox(localize_value_state(lang, st))
            chk.setChecked(True if allowed_st is None else (st in allowed_st))
            self.state_checks[st] = chk
            st_grid.addWidget(chk)
        lay.addLayout(st_grid)

        # Distinct values checklist (bounded sample)
        d_hdr = QHBoxLayout()
        d_lbl = QLabel(tr(lang, "wv_distinct_hdr"))
        d_lbl.setObjectName("KpiLabel")
        btn_all = QPushButton(tr(lang, "wv_select_all"))
        btn_none = QPushButton(tr(lang, "wv_select_none"))
        btn_all.clicked.connect(lambda: self._set_all_distinct(True))
        btn_none.clicked.connect(lambda: self._set_all_distinct(False))
        d_hdr.addWidget(d_lbl, 1)
        d_hdr.addWidget(btn_all)
        d_hdr.addWidget(btn_none)
        lay.addLayout(d_hdr)

        self.distinct_list = QListWidget()
        self._distinct_truncated = False
        self.distinct_note_lbl = QLabel("")
        self.distinct_note_lbl.setObjectName("Muted")
        lay.addWidget(self.distinct_note_lbl)
        lay.addWidget(self.distinct_list, 1)

        if distinct_sample is not None:
            self.populate_distinct_values(distinct_sample)
        else:
            self.distinct_note_lbl.setText(tr(lang, "wv_distinct_loading"))
            self.distinct_note_lbl.setVisible(True)

        btn_row = QHBoxLayout()
        clear_btn = QPushButton(tr(lang, "clear"))
        clear_btn.clicked.connect(self._on_clear_filter)
        cancel_btn = QPushButton(tr(lang, "cancel"))
        cancel_btn.clicked.connect(self.reject)
        apply_btn = QPushButton(tr(lang, "apply"))
        apply_btn.setObjectName("PrimaryBtn")
        apply_btn.clicked.connect(self._on_apply)
        btn_row.addWidget(clear_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(apply_btn)
        lay.addLayout(btn_row)

    def populate_distinct_values(self, distinct_sample: DistinctValuesSample) -> None:
        """Populate distinct values progressively without blocking dialog startup."""
        if distinct_sample.col_index != self._col_index:
            return
        self.distinct_list.clear()
        self._distinct_truncated = bool(distinct_sample.truncated)
        allowed_vals = self._current_filter.allowed_values if self._current_filter else None
        for val in distinct_sample.values:
            disp = val if val != "" else ("(Boş)" if self._lang == "tr" else "(Blank)")
            it = QListWidgetItem(disp)
            it.setData(Qt.ItemDataRole.UserRole, val)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(
                Qt.CheckState.Checked if (allowed_vals is None or val in allowed_vals) else Qt.CheckState.Unchecked
            )
            self.distinct_list.addItem(it)
        if distinct_sample.truncated or distinct_sample.scope_truncated:
            self.distinct_note_lbl.setText(
                f"Sample bounded ({len(distinct_sample.values)} distinct / {fmt_int(self._lang, distinct_sample.inspected_rows)} rows)"
            )
            self.distinct_note_lbl.setVisible(True)
        else:
            self.distinct_note_lbl.setVisible(False)

    def _set_all_distinct(self, checked: bool) -> None:
        st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.distinct_list.count()):
            self.distinct_list.item(i).setCheckState(st)

    def _choose_sort(self, action: str) -> None:
        self.sort_action = action
        self._collect_filter_spec()
        self.accept()

    def _choose_hide(self) -> None:
        self.hide_requested = True
        self._collect_filter_spec()
        self.accept()

    def _on_clear_filter(self) -> None:
        self.result_filter = None
        self.accept()

    def _collect_filter_spec(self) -> None:
        sel_states = frozenset(st for st, chk in self.state_checks.items() if chk.isChecked())
        allowed_st = None if len(sel_states) == len(_ALL_STATES) else sel_states

        sel_vals: set[str] = set()
        total_d = self.distinct_list.count()
        for i in range(total_d):
            it = self.distinct_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                sel_vals.add(it.data(Qt.ItemDataRole.UserRole))
        allowed_vals = None if (total_d == 0 or len(sel_vals) == total_d) else frozenset(sel_vals)

        spec = ColumnFilterSpec(
            col_index=self._col_index,
            text_query=self.text_edit.text().strip(),
            numeric_expr=self.num_edit.text().strip(),
            date_from=self.date_from_edit.text().strip(),
            date_to=self.date_to_edit.text().strip(),
            allowed_states=allowed_st,
            allowed_values=allowed_vals,
        )
        self.result_filter = spec if spec.is_active() else None

    def _on_apply(self) -> None:
        self._collect_filter_spec()
        self.accept()


class WorksheetView(QWidget):
    """Responsive spreadsheet Explorer with Working View sorting/filtering, X-Ray minimap, and export."""

    page_requested = Signal(str, int, bool, object)  # sheet_name, page_index, include_formulas, RegionInfo|None
    working_view_requested = Signal(str, object, int, bool)  # sheet_name, WorkingViewState, page_index, include_formulas
    export_view_requested = Signal(str, object, int, int, bool)  # sheet, WorkingViewState, matched, inspected, truncated
    cell_selected = Signal(object)  # CellInfo | None
    explore_lineage_requested = Signal(str, int, int)  # sheet_name, row, col
    manual_region_requested = Signal(str, str, int, int, int, int)  # sheet, name, r1, c1, r2, c2
    deep_scan_sheet_requested = Signal(str)
    xray_navigate_requested = Signal(str, int, int)
    distinct_values_requested = Signal(object, int, object)  # sheet, col_index, region
    distinct_values_cancelled = Signal()

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._sheet: SheetSummary | None = None
        self._page: SheetPage | None = None
        self._page_index = 0
        self._matches: list[tuple[int, int]] = []
        self._match_cursor = -1
        self._wv_state: WorkingViewState | None = None
        self._sheet_views = {}
        self._wv_matched: int = 0
        self._wv_inspected: int = 0
        self._wv_truncated: bool = False
        self._distinct_provider = None  # optional cache-only callable (sheet, col_index, region) -> DistinctValuesSample | None
        self._active_filter_dlg: ColumnFilterDialog | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # Page 0: Empty prompt
        self.prompt_lbl = QLabel()
        self.prompt_lbl.setObjectName("Muted")
        self.prompt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self.prompt_lbl)

        # Page 1: Restricted sheet notice
        restricted_card = QFrame()
        restricted_card.setObjectName("Card")
        r_lay = QVBoxLayout(restricted_card)
        r_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r_lay.setSpacing(8)
        self.restricted_title = QLabel()
        self.restricted_title.setObjectName("SectionTitle")
        self.restricted_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.restricted_body = QLabel()
        self.restricted_body.setObjectName("Muted")
        self.restricted_body.setWordWrap(True)
        self.restricted_body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.restricted_reason = QLabel()
        self.restricted_reason.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r_lay.addWidget(self.restricted_title)
        r_lay.addWidget(self.restricted_body)
        r_lay.addWidget(self.restricted_reason)
        self.stack.addWidget(restricted_card)

        # Page 2: Active spreadsheet grid
        grid_page = QWidget()
        g_lay = QVBoxLayout(grid_page)
        g_lay.setContentsMargins(0, 0, 0, 0)
        g_lay.setSpacing(6)

        # Compact Responsive Toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self.region_combo = QComboBox()
        self.region_combo.setMinimumWidth(145)
        self.region_combo.setMaximumWidth(210)
        self.region_combo.currentIndexChanged.connect(self._on_region_changed)

        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self._search_icon = self.search_edit.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition)
        self.search_edit.setMinimumWidth(110)
        self.search_edit.setMaximumWidth(170)
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.search_next_btn = QPushButton("↓")
        self.search_next_btn.setFixedWidth(28)
        self.search_next_btn.clicked.connect(lambda: self._step_match(1))
        self.match_lbl = QLabel("")
        self.match_lbl.setObjectName("Muted")

        self.cols_btn = QToolButton()
        self.cols_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.cols_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.cols_menu = QMenu(self.cols_btn)
        self.cols_btn.setMenu(self.cols_menu)

        self.export_view_btn = QPushButton()
        self.export_view_btn.clicked.connect(self._on_export_view_clicked)

        # Compat formula toggle (inside More menu + accessible programmatically)
        self.formulas_chk = QCheckBox("Formulas")
        self.formulas_chk.setChecked(True)
        self.formulas_chk.toggled.connect(self._on_formula_mode_toggled)

        self.more_btn = QToolButton()
        self.more_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_menu = QMenu(self.more_btn)
        self.more_btn.setMenu(self.more_menu)

        self.act_formulas = QAction(self)
        self.act_formulas.setCheckable(True)
        self.act_formulas.setChecked(True)
        self.act_formulas.toggled.connect(self.formulas_chk.setChecked)
        self.act_manual_reg = QAction(self)
        self.act_manual_reg.triggered.connect(self._on_add_manual_region)
        self.act_deep_sheet = QAction(self)
        self.act_deep_sheet.triggered.connect(self._on_deep_scan_sheet)
        self.act_copy = QAction(self)
        self.act_copy.triggered.connect(self.copy_selection)
        self.act_full = self.more_menu.addAction("")
        self.act_full.setCheckable(True)
        self.act_full.toggled.connect(self._scope_changed)
        self.more_menu.addAction(self.act_formulas)
        self.more_menu.addSeparator()
        self.more_menu.addAction(self.act_manual_reg)
        self.more_menu.addAction(self.act_deep_sheet)
        self.more_menu.addAction(self.act_copy)

        self.prev_btn = QPushButton()
        self.prev_btn.clicked.connect(lambda: self._go_page(self._page_index - 1))
        self.page_info_lbl = QLabel("—")
        self.page_info_lbl.setObjectName("Muted")
        self.next_btn = QPushButton()
        self.next_btn.clicked.connect(lambda: self._go_page(self._page_index + 1))

        self.go_btn = QPushButton()
        toolbar.addWidget(self.go_btn)
        toolbar.addWidget(self.region_combo)
        toolbar.addWidget(self.search_edit)
        toolbar.addWidget(self.search_next_btn)
        toolbar.addWidget(self.match_lbl)
        toolbar.addStretch(1)
        toolbar.addWidget(self.cols_btn)
        toolbar.addWidget(self.export_view_btn)
        toolbar.addWidget(self.more_btn)
        g_lay.addLayout(toolbar)
        toolbar = QHBoxLayout()
        toolbar.addStretch(1)
        toolbar.addWidget(self.prev_btn)
        toolbar.addWidget(self.page_info_lbl)
        toolbar.addWidget(self.next_btn)
        g_lay.addLayout(toolbar)

        # Active Working View Bar (hidden until user filters/sorts/hides columns)
        self.wv_bar = QFrame()
        self.wv_bar.setObjectName("WorkingViewBar")
        self.wv_bar.setVisible(False)
        wvl = QHBoxLayout(self.wv_bar)
        wvl.setContentsMargins(10, 4, 10, 4)
        wvl.setSpacing(8)
        self.wv_mode_badge = QLabel()
        self.wv_mode_badge.setObjectName("BadgePill")
        self.wv_summary_lbl = QLabel("")
        self.wv_summary_lbl.setWordWrap(False)
        self.wv_toggle_btn = QPushButton()
        self.wv_toggle_btn.clicked.connect(self._on_toggle_original_view)
        self.wv_reset_btn = QPushButton()
        self.wv_reset_btn.clicked.connect(self.reset_working_view)
        wvl.addWidget(self.wv_mode_badge)
        wvl.addWidget(self.wv_summary_lbl, 1)
        wvl.addWidget(self.wv_toggle_btn)
        wvl.addWidget(self.wv_reset_btn)
        g_lay.addWidget(self.wv_bar)

        # Formula & cell bar
        f_bar = QFrame()
        f_bar.setObjectName("DisclaimerBanner")
        fb_lay = QHBoxLayout(f_bar)
        fb_lay.setContentsMargins(10, 4, 10, 4)
        self.coord_badge = QLabel("—")
        self.coord_badge.setObjectName("CoordBadge")
        self.formula_bar_lbl = QLabel()
        self.formula_bar_lbl.setWordWrap(False)
        self.formula_bar_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.explore_lineage_btn = QPushButton()
        self.explore_lineage_btn.setEnabled(False)
        self.explore_lineage_btn.clicked.connect(self._on_explore_lineage_clicked)
        self.reader_badge = QLabel("")
        self.reader_badge.setObjectName("VersionPill")
        fb_lay.addWidget(self.coord_badge)
        fb_lay.addWidget(self.formula_bar_lbl, 1)
        fb_lay.addWidget(self.explore_lineage_btn)
        fb_lay.addWidget(self.reader_badge)
        g_lay.addWidget(f_bar)

        # QTableView
        self.model = SheetTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setDefaultSectionSize(124)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.table.selectionModel().currentChanged.connect(self._on_current_cell_changed)
        g_lay.addWidget(self.table, 1)

        # Column summary footer strip + collapsible Architectural Minimap
        self.col_summary_lbl = QLabel("")
        self.col_summary_lbl.setObjectName("Muted")
        g_lay.addWidget(self.col_summary_lbl)

        self.xray_mini = XRayMiniPreviewWidget(lang)
        self.xray_mini.navigate_requested.connect(self.xray_navigate_requested.emit)
        g_lay.addWidget(self.xray_mini)
        self.mini_action = self.more_menu.addAction("X-Ray")
        self.mini_action.setCheckable(True)
        self.mini_action.setChecked(True)
        self.mini_action.toggled.connect(self.xray_mini.setVisible)

        self.stack.addWidget(grid_page)

        copy_sc = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        copy_sc.activated.connect(self.copy_selection)

        self.retranslate(lang)
        self.set_theme("light")

    def set_distinct_provider(self, fn) -> None:
        self._distinct_provider = fn

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        pal = PALETTES.get(theme, PALETTES["light"])
        self.cols_btn.setIcon(make_icon("columns", pal["ink"]))
        self.export_view_btn.setIcon(make_icon("export", pal["accent"]))
        self.more_btn.setIcon(make_icon("more", pal["ink"]))
        self._search_icon.setIcon(make_icon("search", pal["muted"]))
        self.model.set_theme(theme)
        self.xray_mini.set_theme(theme)

    def set_xray_map(self, xray_map: XRaySheetMap | None) -> None:
        self.xray_mini.set_map(xray_map)

    def retranslate(self, lang: str) -> None:
        self.model._lang = lang
        self.go_btn.setText("Git" if lang == "tr" else "Go to")
        self.go_btn.setToolTip("Ctrl+G · A1 / 200000")
        self.act_full.setText("Tüm kapsamda filtrele ve sırala" if lang == "tr" else "Filter and sort entire selected scope")
        self.search_next_btn.setAccessibleName("Sonraki eşleşme" if lang == "tr" else "Next match")
        self._lang = lang
        self.prompt_lbl.setText(tr(lang, "ws_select_prompt"))
        self.restricted_title.setText(tr(lang, "ws_restricted_title"))
        self.restricted_body.setText(tr(lang, "ws_restricted_body"))
        self.search_edit.setPlaceholderText(tr(lang, "ws_search_placeholder"))
        self.cols_btn.setText(tr(lang, "wv_columns") + " ▾")
        self.export_view_btn.setText(tr(lang, "wv_export_view"))
        self.more_btn.setText(tr(lang, "more_actions") + " ▾")
        self.act_formulas.setText("Formüller" if lang == "tr" else "Formulas")
        self.act_manual_reg.setText(tr(lang, "manual_region_add"))
        self.act_deep_sheet.setText(tr(lang, "deep_scan_sheet"))
        self.act_copy.setText(tr(lang, "ws_copy"))
        self.wv_reset_btn.setText(tr(lang, "wv_reset"))
        self.explore_lineage_btn.setText(tr(lang, "ws_explore_lineage"))
        self.prev_btn.setText(tr(lang, "ws_prev_page"))
        self.next_btn.setText(tr(lang, "ws_next_page"))
        self.xray_mini.retranslate(lang)
        if self._page is None:
            self.formula_bar_lbl.setText(tr(lang, "ws_formula_bar_empty"))
        self._refresh_region_combo()
        self._refresh_page_labels()
        self._refresh_working_bar()

    def clear(self) -> None:
        self._sheet = None
        self._page = None
        self._page_index = 0
        self._wv_state = None
        self._sheet_views.clear()
        self.model.set_page(None)
        self.wv_bar.setVisible(False)
        self.stack.setCurrentIndex(0)

    def set_sheet(self, sheet: SheetSummary, *, restore=False) -> None:
        if self._sheet and self._sheet.accessible and self._wv_state:
            self._sheet_views[self._sheet.name] = (self._wv_state, self._page_index)
        self._sheet = sheet
        self._page = None
        self.model.set_page(None)
        self._fitted = False
        self._refresh_page_labels()
        self.region_combo.blockSignals(True)
        self.region_combo.clear()
        self.region_combo.blockSignals(False)
        self.act_full.blockSignals(True)
        self.act_full.setChecked(False)
        self.act_full.blockSignals(False)
        self._page_index = 0
        self._wv_state = WorkingViewState(sheet_name=sheet.name)
        self.wv_bar.setVisible(False)
        if not sheet.accessible:
            self.restricted_reason.setText(sheet.restriction_reason)
            self.stack.setCurrentIndex(1)
            return
        self._refresh_region_combo()
        if restore and sheet.name in self._sheet_views:
            state, page = self._sheet_views[sheet.name]
            index = next((i for i in range(self.region_combo.count())
                          if self.region_combo.itemData(i) == state.region), -1)
            if index >= 0:
                self._wv_state, self._page_index = state, page
                self.region_combo.blockSignals(True)
                self.region_combo.setCurrentIndex(index)
                self.region_combo.blockSignals(False)
                self.act_full.blockSignals(True)
                self.act_full.setChecked(state.full_scope)
                self.act_full.blockSignals(False)
        self._rebuild_columns_menu()
        self.stack.setCurrentIndex(2)

    def update_sheet_metadata(self, sheet: SheetSummary) -> None:
        if self._sheet and self._sheet.name == sheet.name:
            self._sheet = sheet
            self._refresh_region_combo()
            self._rebuild_columns_menu()

    def active_working_state(self) -> WorkingViewState | None:
        return self._wv_state

    def has_active_working_transforms(self) -> bool:
        return bool(self._wv_state and (self._wv_state.has_transforms() or self._wv_state.use_original_view))

    def _refresh_region_combo(self) -> None:
        current_id = self.region_combo.currentData().region_id if isinstance(self.region_combo.currentData(), RegionInfo) else None
        self.region_combo.blockSignals(True)
        self.region_combo.clear()
        self.region_combo.addItem(tr(self._lang, "ws_region_all"), None)
        if self._sheet:
            for reg in self._sheet.regions:
                self.region_combo.addItem(f"{reg.name} ({reg.cell_range})", reg)
                if reg.region_id == current_id:
                    self.region_combo.setCurrentIndex(self.region_combo.count() - 1)
        self.region_combo.blockSignals(False)

    def _rebuild_columns_menu(self) -> None:
        self.cols_menu.clear()
        if self._sheet is None:
            return
        show_all = QAction(tr(self._lang, "wv_show_all_cols"), self)
        show_all.triggered.connect(self._show_all_columns)
        self.cols_menu.addAction(show_all)
        self.cols_menu.addSeparator()
        hidden_set = self._wv_state.hidden_cols if self._wv_state else frozenset()
        max_c = max(self._sheet.observed_cols, self._page.max_col if self._page else 0, 1)
        if self._sheet.columns:
            for cp in self._sheet.columns[:40]:
                act = QAction(f"{cp.col_letter} · {cp.header[:24]}", self)
                act.setCheckable(True)
                act.setChecked(cp.col_index not in hidden_set)
                act.toggled.connect(lambda ch, c=cp.col_index: self._set_column_visible(c, ch))
                self.cols_menu.addAction(act)
        else:
            for ci in range(1, min(max_c, 30) + 1):
                act = QAction(col_letter(ci), self)
                act.setCheckable(True)
                act.setChecked(ci not in hidden_set)
                act.toggled.connect(lambda ch, c=ci: self._set_column_visible(c, ch))
                self.cols_menu.addAction(act)

    def _show_all_columns(self) -> None:
        if self._wv_state is None:
            return
        self._wv_state.hidden_cols = frozenset()
        self._wv_state.use_original_view = False
        self._rebuild_columns_menu()
        self._request_working_or_page(0)

    def _set_column_visible(self, col_index: int, visible: bool) -> None:
        if self._wv_state is None or self._sheet is None:
            return
        cur = set(self._wv_state.hidden_cols)
        if visible:
            cur.discard(col_index)
        else:
            cur.add(col_index)
        self._wv_state.hidden_cols = frozenset(cur)
        self._wv_state.use_original_view = False
        self._request_working_or_page(0)

    def set_page(self, page: SheetPage) -> None:
        self._page = page
        self._page_index = page.page_index
        self._wv_matched = page.total_rows_exact if page.total_rows_exact is not None else page.total_rows_estimate
        self._wv_inspected = self._wv_matched
        self._wv_truncated = False
        self.model.set_page(page)
        if page.rows and not getattr(self, "_fitted", False):
            self._fitted = True
            fm = self.table.fontMetrics()
            for c in range(min(self.model.columnCount(), 40)):
                width = max((fm.horizontalAdvance(row[c].display[:70]) for row in page.rows[:20] if c < len(row)), default=0)
                self.table.setColumnWidth(c, min(320, max(96, width + 30)))
        self.model.set_working_indicators(
            tuple(c.col for c in page.rows[0]) if page.rows else (),
            None,
            set(),
        )
        self.stack.setCurrentIndex(2)
        self._refresh_page_labels()
        self._refresh_working_bar()
        self._on_search_changed(self.search_edit.text())
        if page.rows and page.rows[0]:
            idx = self.model.index(0, 0)
            self.table.setCurrentIndex(idx)
            self._on_current_cell_changed(idx, QModelIndex())
        self._sync_minimap_viewport()

    def set_working_view_result(self, res: WorkingViewPageResult) -> None:
        self._page = res.page
        self._page_index = res.page.page_index
        self._wv_matched = res.matched_rows
        self._wv_inspected = res.inspected_rows
        self._wv_truncated = res.scope_truncated
        self.model.set_page(res.page)
        if self._wv_state and not self._wv_state.use_original_view:
            self.model.set_working_indicators(
                res.visible_cols,
                self._wv_state.sort,
                {k for k, f in self._wv_state.filters.items() if f.is_active()},
            )
        else:
            self.model.set_working_indicators(res.visible_cols, None, set())
        self.stack.setCurrentIndex(2)
        self._refresh_page_labels()
        self._refresh_working_bar()
        self._on_search_changed(self.search_edit.text())
        if res.page.rows and res.page.rows[0]:
            idx = self.model.index(0, 0)
            self.table.setCurrentIndex(idx)
            self._on_current_cell_changed(idx, QModelIndex())
        self._sync_minimap_viewport()

    def _sync_minimap_viewport(self) -> None:
        if self._page is None or not self._page.rows:
            self.xray_mini.set_viewport(None, None)
            return
        r_min = min(r[0].row for r in self._page.rows if r)
        r_max = max(r[0].row for r in self._page.rows if r)
        c_min = min(c.col for r in self._page.rows for c in r)
        c_max = max(c.col for r in self._page.rows for c in r)
        cur = self.table.currentIndex()
        sel = None
        if cur.isValid():
            cell = self.model.cell_at(cur.row(), cur.column())
            if cell:
                sel = (cell.row, cell.col)
        self.xray_mini.set_viewport((r_min, r_max, c_min, c_max), sel)

    def select_cell_coord(self, row: int, col: int) -> bool:
        """Select and scroll to a cell coordinate inside the currently loaded page."""
        if self._page is None or not self._page.rows:
            return False
        for r_idx, row_cells in enumerate(self._page.rows):
            if row_cells and row_cells[0].row == row:
                for c_idx, cell in enumerate(row_cells):
                    if cell.col == col:
                        idx = self.model.index(r_idx, c_idx)
                        self.table.setCurrentIndex(idx)
                        self.table.scrollTo(idx)
                        self._on_current_cell_changed(idx, QModelIndex())
                        return True
        return False

    def reset_working_view(self) -> None:
        if self._sheet is None:
            return
        self._wv_state = WorkingViewState(
            full_scope=self.act_full.isChecked(),
            sheet_name=self._sheet.name,
            region=self.region_combo.currentData(),
        )
        self._rebuild_columns_menu()
        self.wv_bar.setVisible(False)
        self.page_requested.emit(self._sheet.name, 0, self.formulas_chk.isChecked(), self._wv_state.region)

    def _on_toggle_original_view(self) -> None:
        if self._wv_state is None or self._sheet is None:
            return
        self._wv_state.use_original_view = not self._wv_state.use_original_view
        self._request_working_or_page(0)

    def _refresh_working_bar(self) -> None:
        if self._wv_state is None:
            self.wv_bar.setVisible(False)
            return
        any_saved = bool(
            self._wv_state.sort is not None
            or self._wv_state.hidden_cols
            or any(f.is_active() for f in self._wv_state.filters.values())
        )
        self.wv_bar.setVisible(any_saved)
        if not any_saved:
            return
        is_orig = self._wv_state.use_original_view
        self.wv_mode_badge.setText(tr(self._lang, "wv_orig_badge" if is_orig else "wv_badge"))
        self.wv_toggle_btn.setText(tr(self._lang, "wv_toggle_working" if is_orig else "wv_toggle_orig"))

        parts: list[str] = [
            tr(
                self._lang,
                "wv_showing_counts",
                shown=fmt_int(self._lang, self._wv_matched),
                inspected=fmt_int(self._lang, self._wv_inspected),
            )
        ]
        if self._wv_state.sort and not is_orig:
            arrow = "▲" if self._wv_state.sort.ascending else "▼"
            parts.append(f"{col_letter(self._wv_state.sort.col_index)} {arrow}")
        active_f = [col_letter(k) for k, f in self._wv_state.filters.items() if f.is_active()]
        if active_f and not is_orig:
            parts.append("⧩ " + ", ".join(active_f[:5]))
        if self._wv_state.hidden_cols and not is_orig:
            parts.append(f"-{len(self._wv_state.hidden_cols)} col(s)")
        if self._wv_truncated:
            parts.append(tr(self._lang, "wv_truncated_note", limit=fmt_int(self._lang, self._wv_inspected)))
        if self.act_full.isChecked() and not is_orig:
            parts.append("Tam kapsam" if self._lang == "tr" else "Full request")
        self.wv_summary_lbl.setText("  ·  ".join(parts))

    def on_distinct_values_ready(self, sample: DistinctValuesSample) -> None:
        if self._active_filter_dlg is not None:
            self._active_filter_dlg.populate_distinct_values(sample)

    def _on_header_clicked(self, section: int) -> None:
        if self._sheet is None or not self._sheet.accessible or self._wv_state is None:
            return
        ex_col = self.model.excel_col_for_section(section)
        col_lbl = self.model.headerData(section, Qt.Orientation.Horizontal) or col_letter(ex_col)
        distinct_sample = None
        if self._distinct_provider is not None:
            try:
                distinct_sample = self._distinct_provider(self._sheet, ex_col, self._wv_state.region)
            except Exception:
                distinct_sample = None

        dlg = ColumnFilterDialog(
            col_index=ex_col,
            col_label=str(col_lbl),
            current_filter=self._wv_state.filters.get(ex_col),
            current_sort=self._wv_state.sort,
            distinct_sample=distinct_sample,
            lang=self._lang,
            parent=self,
        )
        self._active_filter_dlg = dlg
        if distinct_sample is None:
            self.distinct_values_requested.emit(self._sheet, ex_col, self._wv_state.region)
        res_code = dlg.exec()
        self._active_filter_dlg = None
        if res_code != QDialog.DialogCode.Accepted:
            self.distinct_values_cancelled.emit()
            return

        self._wv_state.use_original_view = False
        if dlg.result_filter is None:
            self._wv_state.filters.pop(ex_col, None)
        else:
            self._wv_state.filters[ex_col] = dlg.result_filter

        if dlg.sort_action == "asc":
            self._wv_state.sort = SortSpec(col_index=ex_col, ascending=True)
        elif dlg.sort_action == "desc":
            self._wv_state.sort = SortSpec(col_index=ex_col, ascending=False)
        elif dlg.sort_action == "clear":
            self._wv_state.sort = None

        if dlg.hide_requested:
            cur = set(self._wv_state.hidden_cols)
            cur.add(ex_col)
            self._wv_state.hidden_cols = frozenset(cur)
            self._rebuild_columns_menu()

        self._request_working_or_page(0)

    def _request_working_or_page(self, page_index: int) -> None:
        if self._sheet is None or not self._sheet.accessible:
            return
        region = self.region_combo.currentData()
        if self._wv_state is not None:
            self._wv_state.region = region
        if self._wv_state is not None and self._wv_state.has_transforms():
            self.working_view_requested.emit(
                self._sheet.name,
                deepcopy(self._wv_state),
                page_index,
                self.formulas_chk.isChecked(),
            )
        else:
            self._refresh_working_bar()
            self.page_requested.emit(self._sheet.name, page_index, self.formulas_chk.isChecked(), region)

    def _refresh_page_labels(self) -> None:
        if self._page is None:
            self.page_info_lbl.setText("—")
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            self.reader_badge.setText("")
            return
        p = self._page
        total_txt = fmt_int(self._lang, p.total_rows_exact) if p.total_rows_exact is not None else f"~{fmt_int(self._lang, p.total_rows_estimate)}"
        self.page_info_lbl.setText(
            tr(
                self._lang,
                "ws_page_info",
                page=p.page_index + 1,
                start=p.start_row,
                end=min(p.end_row, max(p.start_row, p.total_rows_estimate)),
                total=total_txt,
            )
        )
        # Honest coverage: the 256-column preview cap must be visible, not silent.
        if p.truncated_note and p.rows and p.rows[0]:
            capped = tr(self._lang, "ws_cols_capped", last=col_letter(max(c.col for c in p.rows[0])), limit=fmt_int(self._lang, len(p.rows[0])))
            self.page_info_lbl.setText(self.page_info_lbl.text() + "  ·  ⚠ " + capped)
            self.page_info_lbl.setToolTip(capped)
        else:
            self.page_info_lbl.setToolTip("")
        self.prev_btn.setEnabled(p.page_index > 0)
        has_more = (
            p.total_rows_exact is None and len(p.rows) >= p.page_size
        ) or (
            p.total_rows_exact is not None and p.end_row < p.total_rows_exact
        )
        self.next_btn.setEnabled(bool(has_more))
        r_key = (
            "ws_reader_fast" if p.reader_used == "calamine"
            else "ws_reader_openpyxl" if p.reader_used == "openpyxl_readonly"
            else "ws_reader_ooxml"
        )
        self.reader_badge.setText(tr(self._lang, r_key))

    def _go_page(self, new_idx: int) -> None:
        if not self._sheet or not self._sheet.accessible or new_idx < 0:
            return
        self._request_working_or_page(new_idx)

    def _scope_changed(self, full: bool) -> None:
        if self._wv_state is not None:
            self._wv_state.full_scope = full
            if self._wv_state.has_transforms():
                self._request_working_or_page(0)

    def _on_region_changed(self) -> None:
        if self._sheet and self._sheet.accessible:
            self._request_working_or_page(0)

    def _on_formula_mode_toggled(self, checked: bool) -> None:
        self.act_formulas.blockSignals(True)
        self.act_formulas.setChecked(checked)
        self.act_formulas.blockSignals(False)
        if self._sheet and self._sheet.accessible:
            self._request_working_or_page(self._page_index)

    def _on_export_view_clicked(self) -> None:
        if self._sheet and self._sheet.accessible and self._wv_state is not None:
            self.export_view_requested.emit(
                self._sheet.name,
                deepcopy(self._wv_state),
                self._wv_matched,
                self._wv_inspected,
                self._wv_truncated,
            )

    def _on_search_changed(self, text: str) -> None:
        term = text.strip().casefold()
        self.model.set_search(term)
        self._matches.clear()
        self._match_cursor = -1
        if not term or self._page is None:
            self.match_lbl.setText("")
            return
        for r_idx, row in enumerate(self._page.rows):
            for c_idx, cell in enumerate(row):
                if term in cell.display.casefold():
                    self._matches.append((r_idx, c_idx))
                    if len(self._matches) >= 500:
                        break
            if len(self._matches) >= 500:
                break
        if self._matches:
            self.match_lbl.setText(f"{len(self._matches)}+")
            self._step_match(1)
        else:
            self.match_lbl.setText("0")

    def _step_match(self, delta: int) -> None:
        if not self._matches:
            return
        self._match_cursor = (self._match_cursor + delta) % len(self._matches)
        r_idx, c_idx = self._matches[self._match_cursor]
        idx = self.model.index(r_idx, c_idx)
        self.table.setCurrentIndex(idx)
        self.table.scrollTo(idx)
        self.match_lbl.setText(f"{self._match_cursor + 1}/{len(self._matches)}")

    def _on_current_cell_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if not current.isValid():
            self.coord_badge.setText("—")
            self.formula_bar_lbl.setText(tr(self._lang, "ws_formula_bar_empty"))
            self.col_summary_lbl.setText("")
            self.explore_lineage_btn.setEnabled(False)
            self.cell_selected.emit(None)
            self._sync_minimap_viewport()
            return
        cell = self.model.cell_at(current.row(), current.column())
        self.cell_selected.emit(cell)
        self._sync_minimap_viewport()
        if cell is None:
            self.explore_lineage_btn.setEnabled(False)
            return
        self.coord_badge.setText(cell.coord)
        self.explore_lineage_btn.setEnabled(cell.formula is not None)
        if cell.formula is not None:
            cache_note = cell.display if cell.has_cached_value else tr(self._lang, "insp_no_cache")
            self.formula_bar_lbl.setText(f"{cell.formula}   →   {cache_note}")
        else:
            self.formula_bar_lbl.setText(cell.display or f"({localize_value_state(self._lang, cell.value_state)})")

        if self._sheet and self._sheet.columns:
            col_profile = next((c for c in self._sheet.columns if c.col_index == cell.col), None)
            if col_profile:
                dtype_txt = (
                    ("Karma" if self._lang == "tr" else "Mixed")
                    if col_profile.detected_type == "mixed"
                    else localize_cell_kind(self._lang, col_profile.detected_type)
                )
                self.col_summary_lbl.setText(
                    tr(
                        self._lang,
                        "ws_col_summary",
                        col=col_profile.col_letter,
                        header=col_profile.header,
                        dtype=dtype_txt,
                        non_empty=fmt_int(self._lang, col_profile.non_empty),
                        empty=fmt_int(self._lang, col_profile.empty),
                        formulas=fmt_int(self._lang, col_profile.formula_count),
                    )
                )
            else:
                self.col_summary_lbl.setText("")

    def _on_explore_lineage_clicked(self) -> None:
        if not self._sheet or not self._sheet.accessible:
            return
        cur = self.table.currentIndex()
        if not cur.isValid():
            return
        cell = self.model.cell_at(cur.row(), cur.column())
        if cell is not None and cell.formula is not None:
            self.explore_lineage_requested.emit(self._sheet.name, cell.row, cell.col)

    def copy_selection(self) -> None:
        """Copy authorized selected grid cells to clipboard as TSV preserving Working View order."""
        if not self._sheet or not self._sheet.accessible or self._page is None:
            return
        sel = self.table.selectionModel().selectedIndexes()
        if not sel:
            return
        rows_map: dict[int, dict[int, str]] = {}
        min_c, max_c = 10**9, -1
        for idx in sel:
            cell = self.model.cell_at(idx.row(), idx.column())
            val = cell.display if cell else ""
            rows_map.setdefault(idx.row(), {})[idx.column()] = val
            min_c = min(min_c, idx.column())
            max_c = max(max_c, idx.column())
        lines = [
            "\t".join(rows_map[r].get(c, "") for c in range(min_c, max_c + 1))
            for r in sorted(rows_map)
        ]
        QApplication.clipboard().setText("\n".join(lines))

    def _on_deep_scan_sheet(self) -> None:
        if self._sheet and self._sheet.accessible:
            self.deep_scan_sheet_requested.emit(self._sheet.name)

    def _on_add_manual_region(self) -> None:
        if not self._sheet or not self._sheet.accessible or self._page is None:
            return
        sel = self.table.selectionModel().selectedIndexes()
        if sel:
            r1 = min((self.model.cell_at(i.row(), i.column()).row for i in sel if self.model.cell_at(i.row(), i.column())), default=1)
            c1 = min((self.model.cell_at(i.row(), i.column()).col for i in sel if self.model.cell_at(i.row(), i.column())), default=1)
            r2 = max((self.model.cell_at(i.row(), i.column()).row for i in sel if self.model.cell_at(i.row(), i.column())), default=r1)
            c2 = max((self.model.cell_at(i.row(), i.column()).col for i in sel if self.model.cell_at(i.row(), i.column())), default=c1)
        else:
            r1, c1, r2, c2 = 1, 1, max(1, self._sheet.observed_rows), max(1, self._sheet.observed_cols)
        from ..session import cell_coord

        default_name = f"Manual {cell_coord(r1, c1)}:{cell_coord(r2, c2)}"
        name, ok = QInputDialog.getText(self, tr(self._lang, "manual_region_title"), "Region name:", text=default_name)
        if ok and name.strip():
            self.manual_region_requested.emit(self._sheet.name, name.strip(), r1, c1, r2, c2)
