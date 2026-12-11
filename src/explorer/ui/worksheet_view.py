"""Virtualized Worksheet Explorer using QTableView + QAbstractTableModel."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import CellInfo, RegionInfo, SheetPage, SheetSummary
from ..xray import XRaySheetMap
from .theme import PALETTES
from .xray_view import XRayMiniPreviewWidget


class SheetTableModel(QAbstractTableModel):
    """Virtual table model backed by bounded SheetPage rows."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._page: SheetPage | None = None
        self._theme = "light"
        self._search_term = ""

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.layoutChanged.emit()

    def set_search(self, term: str) -> None:
        self._search_term = term.strip().casefold()
        if self._page and self._page.rows and self._page.max_col:
            tl = self.index(0, 0)
            br = self.index(len(self._page.rows) - 1, self._page.max_col - 1)
            self.dataChanged.emit(tl, br, [Qt.ItemDataRole.BackgroundRole])

    def set_page(self, page: SheetPage | None) -> None:
        self.beginResetModel()
        self._page = page
        self.endResetModel()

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
            if 0 <= section < len(self._page.headers):
                return self._page.headers[section]
            return ""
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
            return cell.display
        if role == Qt.ItemDataRole.ToolTipRole:
            if cell.formula:
                cache_txt = cell.display if cell.has_cached_value else "No cached value"
                return f"{cell.coord} | Formula: {cell.formula} | Value: {cache_txt}"
            return f"{cell.coord} ({cell.kind})" if cell.display else cell.coord
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if cell.kind == "number":
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            if cell.kind == "error":
                return QColor(pal["err_fg"])
            if cell.formula is not None:
                return QColor(pal["formula_fg"])
            return None
        if role == Qt.ItemDataRole.BackgroundRole:
            if self._search_term and self._search_term in cell.display.casefold():
                return QColor(pal["warn_bg"])
            if cell.kind == "error":
                return QColor(pal["err_bg"])
            return None
        if role == Qt.ItemDataRole.FontRole and index.row() == 0 and cell.kind == "text":
            f = QFont()
            f.setBold(True)
            return f
        return None


class WorksheetView(QWidget):
    """Responsive spreadsheet-like explorer with pagination, search, manual regions, and X-Ray preview."""

    page_requested = Signal(str, int, bool, object)  # sheet_name, page_index, include_formulas, RegionInfo|None
    cell_selected = Signal(object)  # CellInfo | None
    explore_lineage_requested = Signal(str, int, int)  # sheet_name, row, col
    manual_region_requested = Signal(str, str, int, int, int, int)  # sheet, name, r1, c1, r2, c2
    deep_scan_sheet_requested = Signal(str)
    xray_navigate_requested = Signal(str, int, int)

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._sheet: SheetSummary | None = None
        self._page: SheetPage | None = None
        self._page_index = 0
        self._matches: list[tuple[int, int]] = []
        self._match_cursor = -1

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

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

        # Toolbar: Region selector, Search, Formula toggle, Copy, Pagination
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self.region_combo = QComboBox()
        self.region_combo.setMinimumWidth(130)
        self.region_combo.setMaximumWidth(175)
        self.region_combo.currentIndexChanged.connect(self._on_region_changed)

        self.search_edit = QLineEdit()
        self.search_edit.setMinimumWidth(100)
        self.search_edit.setMaximumWidth(155)
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.search_next_btn = QPushButton("↓")
        self.search_next_btn.setFixedWidth(30)
        self.search_next_btn.clicked.connect(lambda: self._step_match(1))
        self.match_lbl = QLabel("")
        self.match_lbl.setObjectName("Muted")

        self.formulas_chk = QCheckBox("Formulas")
        self.formulas_chk.setChecked(True)
        self.formulas_chk.toggled.connect(self._on_formula_mode_toggled)

        self.copy_btn = QPushButton()
        self.copy_btn.clicked.connect(self.copy_selection)

        self.manual_reg_btn = QPushButton()
        self.manual_reg_btn.clicked.connect(self._on_add_manual_region)

        self.deep_sheet_btn = QPushButton()
        self.deep_sheet_btn.clicked.connect(self._on_deep_scan_sheet)

        self.prev_btn = QPushButton()
        self.prev_btn.clicked.connect(lambda: self._go_page(self._page_index - 1))
        self.page_info_lbl = QLabel("—")
        self.page_info_lbl.setObjectName("Muted")
        self.next_btn = QPushButton()
        self.next_btn.clicked.connect(lambda: self._go_page(self._page_index + 1))

        toolbar.addWidget(self.region_combo)
        toolbar.addWidget(self.search_edit)
        toolbar.addWidget(self.search_next_btn)
        toolbar.addWidget(self.match_lbl)
        toolbar.addStretch(1)
        toolbar.addWidget(self.formulas_chk)
        toolbar.addWidget(self.manual_reg_btn)
        toolbar.addWidget(self.deep_sheet_btn)
        toolbar.addWidget(self.copy_btn)
        toolbar.addWidget(self.prev_btn)
        toolbar.addWidget(self.page_info_lbl)
        toolbar.addWidget(self.next_btn)
        g_lay.addLayout(toolbar)

        # Formula & cell bar
        f_bar = QFrame()
        f_bar.setObjectName("DisclaimerBanner")
        fb_lay = QHBoxLayout(f_bar)
        fb_lay.setContentsMargins(10, 4, 10, 4)
        self.coord_badge = QLabel("—")
        self.coord_badge.setStyleSheet("font-weight: 700; min-width: 52px;")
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
        self.table.horizontalHeader().setDefaultSectionSize(118)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.selectionModel().currentChanged.connect(self._on_current_cell_changed)
        g_lay.addWidget(self.table, 1)

        # Column summary footer strip + collapsible X-Ray mini-preview
        self.col_summary_lbl = QLabel("")
        self.col_summary_lbl.setObjectName("Muted")
        g_lay.addWidget(self.col_summary_lbl)

        self.xray_mini = XRayMiniPreviewWidget(lang)
        self.xray_mini.navigate_requested.connect(self.xray_navigate_requested.emit)
        g_lay.addWidget(self.xray_mini)

        self.stack.addWidget(grid_page)

        copy_sc = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        copy_sc.activated.connect(self.copy_selection)

        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self.model.set_theme(theme)
        self.xray_mini.set_theme(theme)

    def set_xray_map(self, xray_map: XRaySheetMap | None) -> None:
        self.xray_mini.set_map(xray_map)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.prompt_lbl.setText(tr(lang, "ws_select_prompt"))
        self.restricted_title.setText(tr(lang, "ws_restricted_title"))
        self.restricted_body.setText(tr(lang, "ws_restricted_body"))
        self.search_edit.setPlaceholderText(tr(lang, "ws_search_placeholder"))
        self.manual_reg_btn.setText(tr(lang, "manual_region_add"))
        self.deep_sheet_btn.setText(tr(lang, "deep_scan_sheet"))
        self.copy_btn.setText(tr(lang, "ws_copy"))
        self.explore_lineage_btn.setText(tr(lang, "ws_explore_lineage"))
        self.prev_btn.setText(tr(lang, "ws_prev_page"))
        self.next_btn.setText(tr(lang, "ws_next_page"))
        self.xray_mini.retranslate(lang)
        if self._page is None:
            self.formula_bar_lbl.setText(tr(lang, "ws_formula_bar_empty"))
        self._refresh_region_combo()
        self._refresh_page_labels()

    def clear(self) -> None:
        self._sheet = None
        self._page = None
        self._page_index = 0
        self.model.set_page(None)
        self.stack.setCurrentIndex(0)

    def set_sheet(self, sheet: SheetSummary) -> None:
        self._sheet = sheet
        self._page_index = 0
        if not sheet.accessible:
            self.restricted_reason.setText(sheet.restriction_reason)
            self.stack.setCurrentIndex(1)
            return
        self._refresh_region_combo()
        self.stack.setCurrentIndex(2)

    def update_sheet_metadata(self, sheet: SheetSummary) -> None:
        if self._sheet and self._sheet.name == sheet.name:
            self._sheet = sheet
            self._refresh_region_combo()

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

    def set_page(self, page: SheetPage) -> None:
        self._page = page
        self._page_index = page.page_index
        self.model.set_page(page)
        self.stack.setCurrentIndex(2)
        self._refresh_page_labels()
        self._on_search_changed(self.search_edit.text())
        if page.rows and page.rows[0]:
            idx = self.model.index(0, 0)
            self.table.setCurrentIndex(idx)
            self._on_current_cell_changed(idx, QModelIndex())

    def select_cell_coord(self, row: int, col: int) -> bool:
        """Select and scroll to a cell coordinate inside the currently loaded page."""
        if self._page is None or not self._page.rows:
            return False
        for r_idx, row_cells in enumerate(self._page.rows):
            if row_cells and row_cells[0].row == row:
                c_idx = col - row_cells[0].col
                if 0 <= c_idx < len(row_cells):
                    idx = self.model.index(r_idx, c_idx)
                    self.table.setCurrentIndex(idx)
                    self.table.scrollTo(idx)
                    self._on_current_cell_changed(idx, QModelIndex())
                    return True
        return False

    def _refresh_page_labels(self) -> None:
        if self._page is None:
            self.page_info_lbl.setText("—")
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            self.reader_badge.setText("")
            return
        p = self._page
        total_txt = f"{p.total_rows_exact:,}" if p.total_rows_exact is not None else f"~{p.total_rows_estimate:,}"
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
        region = self.region_combo.currentData()
        self.page_requested.emit(self._sheet.name, new_idx, self.formulas_chk.isChecked(), region)

    def _on_region_changed(self) -> None:
        if self._sheet and self._sheet.accessible:
            region = self.region_combo.currentData()
            self.page_requested.emit(self._sheet.name, 0, self.formulas_chk.isChecked(), region)

    def _on_formula_mode_toggled(self, checked: bool) -> None:
        if self._sheet and self._sheet.accessible:
            region = self.region_combo.currentData()
            self.page_requested.emit(self._sheet.name, self._page_index, checked, region)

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
            return
        cell = self.model.cell_at(current.row(), current.column())
        self.cell_selected.emit(cell)
        if cell is None:
            self.explore_lineage_btn.setEnabled(False)
            return
        self.coord_badge.setText(cell.coord)
        self.explore_lineage_btn.setEnabled(cell.formula is not None)
        if cell.formula is not None:
            cache_note = cell.display if cell.has_cached_value else tr(self._lang, "insp_no_cache")
            self.formula_bar_lbl.setText(f"{cell.formula}   →   {cache_note}")
        else:
            self.formula_bar_lbl.setText(cell.display or f"({cell.kind})")

        # Column summary if discovery already profiled this column
        if self._sheet and self._sheet.columns:
            col_profile = next((c for c in self._sheet.columns if c.col_index == cell.col), None)
            if col_profile:
                self.col_summary_lbl.setText(
                    tr(
                        self._lang,
                        "ws_col_summary",
                        col=col_profile.col_letter,
                        header=col_profile.header,
                        dtype=col_profile.detected_type,
                        non_empty=col_profile.non_empty,
                        empty=col_profile.empty,
                        formulas=col_profile.formula_count,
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
        """Copy authorized selected grid cells to clipboard as TSV."""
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
