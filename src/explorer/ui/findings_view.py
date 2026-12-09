"""Actionable Findings view with severity and coverage filters."""
from __future__ import annotations

from PySide6.QtCore import Qt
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

from ..i18n import tr
from ..models import FindingItem
from .theme import PALETTES


class FindingsView(QWidget):
    """Filterable table of workbook and sheet findings with coverage labels."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._findings: list[FindingItem] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        self.sev_combo = QComboBox()
        self.sev_combo.currentIndexChanged.connect(self._apply_filter)
        self.search_edit = QLineEdit()
        self.search_edit.textChanged.connect(self._apply_filter)
        bar.addWidget(self.sev_combo)
        bar.addWidget(self.search_edit, 1)
        lay.addLayout(bar)

        self.table = QTableWidget(0, 6)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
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
            tr(lang, "find_coverage"),
            tr(lang, "find_summary"),
            tr(lang, "find_detail"),
        ])

    def set_findings(self, findings: list[FindingItem]) -> None:
        self._findings = list(findings)
        self._apply_filter()

    def clear(self) -> None:
        self._findings = []
        self.table.setRowCount(0)

    def _apply_filter(self) -> None:
        sev = self.sev_combo.currentData() or "all"
        term = self.search_edit.text().strip().casefold()
        filtered = [
            f for f in self._findings
            if (sev == "all" or f.severity == sev)
            and (
                not term
                or term in f.sheet_name.casefold()
                or term in f.category.casefold()
                or term in f.title.casefold()
                or term in f.detail.casefold()
            )
        ]

        pal = PALETTES.get(self._theme, PALETTES["light"])
        self.table.setRowCount(len(filtered))
        for r, item in enumerate(filtered):
            sev_item = QTableWidgetItem(item.severity.upper())
            if item.severity == "error":
                sev_item.setForeground(QColor(pal["err_fg"]))
                sev_item.setBackground(QColor(pal["err_bg"]))
            elif item.severity == "warning":
                sev_item.setForeground(QColor(pal["warn_fg"]))
                sev_item.setBackground(QColor(pal["warn_bg"]))
            else:
                sev_item.setForeground(QColor(pal["accent"]))

            self.table.setItem(r, 0, sev_item)
            self.table.setItem(r, 1, QTableWidgetItem(item.category))
            self.table.setItem(r, 2, QTableWidgetItem(item.sheet_name))
            self.table.setItem(r, 3, QTableWidgetItem(item.coverage.capitalize()))
            self.table.setItem(r, 4, QTableWidgetItem(item.title))
            self.table.setItem(r, 5, QTableWidgetItem(item.detail))

        self.table.resizeColumnToContents(0)
        self.table.resizeColumnToContents(1)
        self.table.resizeColumnToContents(2)
        self.table.resizeColumnToContents(3)
        self.table.setColumnWidth(4, max(230, self.table.columnWidth(4)))
