"""Workspace 5: Data Studio — safe extraction and observed worksheet/region summaries."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import SheetSummary, WorkbookOverview


class DataStudioView(QWidget):
    """Hosts safe extraction controls and observed value-state / column summaries."""

    extract_requested = Signal()

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._overview: WorkbookOverview | None = None
        self._sheet: SheetSummary | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        hdr_card = QFrame()
        hdr_card.setObjectName("Card")
        hc = QHBoxLayout(hdr_card)
        hc.setContentsMargins(14, 12, 14, 12)
        left = QVBoxLayout()
        self.title_lbl = QLabel()
        self.title_lbl.setObjectName("SectionTitle")
        self.note_lbl = QLabel()
        self.note_lbl.setObjectName("Muted")
        self.note_lbl.setWordWrap(True)
        left.addWidget(self.title_lbl)
        left.addWidget(self.note_lbl)
        self.extract_btn = QPushButton()
        self.extract_btn.setObjectName("PrimaryBtn")
        self.extract_btn.setEnabled(False)
        self.extract_btn.clicked.connect(self.extract_requested.emit)
        hc.addLayout(left, 1)
        hc.addWidget(self.extract_btn)
        lay.addWidget(hdr_card)

        self.states_banner = QFrame()
        self.states_banner.setObjectName("DisclaimerBanner")
        sb_lay = QVBoxLayout(self.states_banner)
        sb_lay.setContentsMargins(12, 8, 12, 8)
        self.summary_title = QLabel()
        self.summary_title.setObjectName("KpiLabel")
        self.states_lbl = QLabel("—")
        self.states_lbl.setWordWrap(True)
        sb_lay.addWidget(self.summary_title)
        sb_lay.addWidget(self.states_lbl)
        lay.addWidget(self.states_banner)

        self.col_table = QTableWidget(0, 7)
        self.col_table.setAlternatingRowColors(True)
        self.col_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.col_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.col_table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.col_table, 1)

        self.retranslate(lang)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.title_lbl.setText(tr(lang, "ds_title"))
        self.note_lbl.setText(tr(lang, "ds_p04_note"))
        self.extract_btn.setText(tr(lang, "extract_data"))
        self.summary_title.setText(tr(lang, "ds_summary_title"))
        self.col_table.setHorizontalHeaderLabels([
            "Col" if lang != "tr" else "Sütun",
            "Header" if lang != "tr" else "Başlık",
            "Detected Type" if lang != "tr" else "Tür",
            "Non-Empty" if lang != "tr" else "Dolu",
            "Formulas" if lang != "tr" else "Formül",
            "Errors" if lang != "tr" else "Hata",
            "Distinct (Sample)" if lang != "tr" else "Tekil (Örnek)",
        ])

    def clear(self) -> None:
        self._overview = None
        self._sheet = None
        self.extract_btn.setEnabled(False)
        self.states_lbl.setText("—")
        self.col_table.setRowCount(0)

    def set_context(self, overview: WorkbookOverview | None, sheet: SheetSummary | None) -> None:
        self._overview = overview
        self._sheet = sheet
        self.extract_btn.setEnabled(bool(overview and overview.visible_sheets > 0))
        if sheet is None or not sheet.accessible:
            self.states_lbl.setText("Select an accessible worksheet from the sidebar." if self._lang != "tr" else "Soldan erişilebilir bir sayfa seçin.")
            self.col_table.setRowCount(0)
            return

        vs = sheet.value_state_counts
        if vs:
            self.states_lbl.setText(
                f"{sheet.name} ({sheet.coverage}) — "
                f"Values: {vs.get('value', 0):,} · Numeric Zeros: {vs.get('numeric_zero', 0):,} · "
                f"Empty Strings: {vs.get('empty_string', 0):,} · Placeholders (-/N/A): {vs.get('placeholder_text', 0):,} · "
                f"Errors: {vs.get('excel_error', 0):,} · Missing Formula Cache: {vs.get('missing_formula_cache', 0):,}"
            )
        else:
            self.states_lbl.setText(f"{sheet.name} — {sheet.coverage}")

        self.col_table.setRowCount(len(sheet.columns))
        for r, cp in enumerate(sheet.columns):
            self.col_table.setItem(r, 0, QTableWidgetItem(cp.col_letter))
            self.col_table.setItem(r, 1, QTableWidgetItem(cp.header))
            self.col_table.setItem(r, 2, QTableWidgetItem(cp.detected_type))
            self.col_table.setItem(r, 3, QTableWidgetItem(f"{cp.non_empty:,}"))
            self.col_table.setItem(r, 4, QTableWidgetItem(f"{cp.formula_count:,}"))
            self.col_table.setItem(r, 5, QTableWidgetItem(f"{cp.error_count:,}"))
            self.col_table.setItem(r, 6, QTableWidgetItem(f"{cp.sample_distinct:,}"))
        self.col_table.resizeColumnsToContents()
