"""Unified Ctrl+F incremental Universal Search dialog."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import SearchHit


class SearchDialog(QDialog):
    """Non-blocking Universal Search dialog supporting current-sheet and workbook-wide scopes."""

    search_requested = Signal(str, str, object)  # query, scope, set[str]|None
    cancel_requested = Signal()
    hit_activated = Signal(object)  # SearchHit

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._hits: list[SearchHit] = []
        self.setWindowTitle(tr(lang, "search_title"))
        self.resize(760, 480)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText(tr(lang, "search_placeholder"))
        self.query_edit.returnPressed.connect(self._run_search)

        self.scope_combo = QComboBox()
        self.scope_combo.addItem(tr(lang, "search_scope_wb"), "workbook")
        self.scope_combo.addItem(tr(lang, "search_scope_sheet"), "sheet")

        self.scope_combo.addItem("Tüm etkin sayfa · ilk 400" if lang == "tr" else "Entire active sheet · first 400", "full_sheet")
        self.cat_combo = QComboBox()
        self.cat_combo.addItem("All", None)
        for cat in ("cell_value", "formula", "function", "reference", "worksheet", "region", "named_range", "object", "finding"):
            self.cat_combo.addItem(cat, {cat})

        self.go_btn = QPushButton(tr(lang, "search_go"))
        self.go_btn.setObjectName("PrimaryBtn")
        self.go_btn.clicked.connect(self._run_search)

        self.stop_btn = QPushButton(tr(lang, "cancel"))
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._cancel)

        bar.addWidget(self.query_edit, 1)
        bar.addWidget(self.scope_combo)
        bar.addWidget(self.cat_combo)
        bar.addWidget(self.go_btn)
        bar.addWidget(self.stop_btn)
        lay.addLayout(bar)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("Muted")
        lay.addWidget(self.status_lbl)

        self.table = QTableWidget(0, 5)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setHorizontalHeaderLabels(["Category", "Sheet", "Location", "Match", "Context"])
        self.table.itemActivated.connect(self._on_activate)
        lay.addWidget(self.table, 1)

    def focus_query(self) -> None:
        self.query_edit.setFocus()
        self.query_edit.selectAll()

    def _run_search(self) -> None:
        q = self.query_edit.text().strip()
        if not q:
            return
        self._hits.clear()
        self.table.setRowCount(0)
        self.stop_btn.setEnabled(True)
        self.status_lbl.setText("Searching..." if self._lang != "tr" else "Aranıyor...")
        scope = self.scope_combo.currentData() or "workbook"
        cats = self.cat_combo.currentData()
        self._requested_scope = scope
        self.search_requested.emit(q, scope, cats)

    def _cancel(self) -> None:
        self.stop_btn.setEnabled(False)
        self.cancel_requested.emit()
        self.status_lbl.setText(tr(self._lang, "stage_cancelled"))

    def append_batch(self, hits: list[SearchHit]) -> None:
        start_r = len(self._hits)
        self._hits.extend(hits)
        self.table.setRowCount(len(self._hits))
        for offset, h in enumerate(hits):
            r = start_r + offset
            self.table.setItem(r, 0, QTableWidgetItem(h.category))
            self.table.setItem(r, 1, QTableWidgetItem(h.sheet_name))
            self.table.setItem(r, 2, QTableWidgetItem(h.location))
            self.table.setItem(r, 3, QTableWidgetItem(h.title))
            self.table.setItem(r, 4, QTableWidgetItem(h.preview))
        self.status_lbl.setText(f"{len(self._hits)} match(es)...")

    def finish_search(self, hits: list[SearchHit]) -> None:
        self.stop_btn.setEnabled(False)
        if not self._hits and hits:
            self.append_batch(hits)
        self.table.resizeColumnToContents(0)
        self.table.resizeColumnToContents(1)
        self.table.resizeColumnToContents(2)
        scope = "400" if len(self._hits) >= 400 else ("EOF" if self._requested_scope == "full_sheet" else "≤ 300,000")
        self.status_lbl.setText(
            f"{len(self._hits)} sonuç · tarama sınırı {scope}" if self._lang == "tr"
            else f"{len(self._hits)} results · scan limit {scope}"
        )

    def _on_activate(self, item: QTableWidgetItem) -> None:
        r = item.row()
        if 0 <= r < len(self._hits):
            self.hit_activated.emit(self._hits[r])
            self.accept()
