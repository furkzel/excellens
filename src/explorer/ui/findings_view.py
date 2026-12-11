"""Filterable and searchable Findings table using Glacier/Midnight tokens and full EN/TR localization."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..i18n import (
    localize_coverage,
    localize_finding,
    localize_finding_category,
    localize_severity,
    tr,
)
from ..models import FindingItem
from .theme import PALETTES


class FindingsView(QWidget):
    """Filterable table of workbook and sheet findings with localized labels and navigation."""

    finding_activated = Signal(str, str)  # sheet_name, coord

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._findings: list[FindingItem] = []
        self._filtered: list[FindingItem] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.sev_combo = QComboBox()
        self.sev_combo.setMinimumWidth(145)
        self.sev_combo.currentIndexChanged.connect(self._apply_filter)
        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)
        bar.addWidget(self.sev_combo)
        bar.addWidget(self.search_edit, 1)
        lay.addLayout(bar)

        self.table = QTableWidget(0, 7)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemDoubleClicked.connect(self._on_row_double_clicked)
        lay.addWidget(self.table, 1)

        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self._apply_filter()

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        cur = self.sev_combo.currentData() or "all"
        self.sev_combo.blockSignals(True)
        self.sev_combo.clear()
        for key, label_key in (
            ("all", "find_filter_all"),
            ("error", "find_filter_error"),
            ("warning", "find_filter_warning"),
            ("info", "find_filter_info"),
        ):
            self.sev_combo.addItem(tr(lang, label_key), key)
            if key == cur:
                self.sev_combo.setCurrentIndex(self.sev_combo.count() - 1)
        self.sev_combo.blockSignals(False)

        self.search_edit.setPlaceholderText(tr(lang, "find_search"))
        self.table.setHorizontalHeaderLabels([
            tr(lang, "find_severity"),
            tr(lang, "find_category"),
            tr(lang, "find_sheet"),
            tr(lang, "find_coord"),
            tr(lang, "find_coverage"),
            tr(lang, "find_summary"),
            tr(lang, "find_detail"),
        ])
        self._apply_filter()

    def set_findings(self, findings: list[FindingItem]) -> None:
        self._findings = list(findings)
        self._apply_filter()

    def clear(self) -> None:
        self._findings = []
        self._filtered = []
        self.table.setRowCount(0)

    def _on_row_double_clicked(self, item: QTableWidgetItem) -> None:
        r = item.row()
        if 0 <= r < len(self._filtered):
            f = self._filtered[r]
            if f.sheet_name and f.sheet_name != "Workbook":
                self.finding_activated.emit(f.sheet_name, f.coord or "")

    def _apply_filter(self) -> None:
        sev = self.sev_combo.currentData() or "all"
        term = self.search_edit.text().strip().casefold()
        filtered: list[FindingItem] = []
        for f in self._findings:
            if sev != "all" and f.severity != sev:
                continue
            loc_title, loc_detail = localize_finding(self._lang, f)
            if term:
                hay = " ".join((f.sheet_name, f.category, loc_title, loc_detail, f.coord or "")).casefold()
                if term not in hay:
                    continue
            filtered.append(f)
        self._filtered = filtered

        pal = PALETTES.get(self._theme, PALETTES["light"])
        self.table.setRowCount(len(filtered))
        for r, item in enumerate(filtered):
            sev_txt = localize_severity(self._lang, item.severity)
            sev_item = QTableWidgetItem(sev_txt)
            if item.severity == "error":
                sev_item.setForeground(QColor(pal["err_fg"]))
                sev_item.setBackground(QColor(pal["err_bg"]))
            elif item.severity == "warning":
                sev_item.setForeground(QColor(pal["warn_fg"]))
                sev_item.setBackground(QColor(pal["warn_bg"]))
            else:
                sev_item.setForeground(QColor(pal["cyan_ink"]))
                sev_item.setBackground(QColor(pal["surface_alt"]))

            cov_label = localize_coverage(self._lang, item.coverage)
            cat_label = localize_finding_category(self._lang, item.category)
            loc_title, loc_detail = localize_finding(self._lang, item)
            heur_tag = (" [Sezgisel]" if self._lang == "tr" else " [Heuristic]") if item.is_heuristic else ""

            self.table.setItem(r, 0, sev_item)
            self.table.setItem(r, 1, QTableWidgetItem(cat_label))
            self.table.setItem(r, 2, QTableWidgetItem(item.sheet_name))
            self.table.setItem(r, 3, QTableWidgetItem(item.coord or "—"))
            self.table.setItem(r, 4, QTableWidgetItem(cov_label))
            self.table.setItem(r, 5, QTableWidgetItem(loc_title + heur_tag))
            self.table.setItem(r, 6, QTableWidgetItem(loc_detail))

        self.table.resizeColumnToContents(0)
        self.table.resizeColumnToContents(1)
        self.table.resizeColumnToContents(2)
        self.table.resizeColumnToContents(3)
        self.table.resizeColumnToContents(4)
        self.table.setColumnWidth(5, max(230, min(340, self.table.columnWidth(5))))
