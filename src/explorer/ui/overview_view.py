"""Single-screen Precision Bento Executive Overview with drawers for full Findings & Health details."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..i18n import (
    fmt_float,
    fmt_int,
    localize_coverage,
    localize_finding,
    localize_health_disclaimer,
    localize_health_status_note,
    localize_recommendation_text,
    localize_severity,
    tr,
)
from ..models import FindingItem, ImprovementRecommendation, WorkbookIntelligence, WorkbookOverview
from .findings_view import FindingsView
from .icons import make_icon
from .theme import PALETTES


def _fmt_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


class HorizontalBarsWidget(QWidget):
    """Compact native Qt bar chart using centralized Glacier/Midnight tokens."""

    def __init__(self, row_height: int = 23, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[tuple[str, float, float, str]] = []
        self._theme = "light"
        self._row_h = row_height
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(92)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_items(self, items: list[tuple[str, float, float, str]]) -> None:
        """Each item: (label, primary_val, secondary_val, value_text)."""
        self._items = items[:6]
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = PALETTES.get(self._theme, PALETTES["light"])
        w = self.width()
        h = self.height()

        if not self._items:
            painter.setPen(QColor(pal["muted"]))
            painter.drawText(0, 0, w, h, Qt.AlignmentFlag.AlignCenter, "—")
            return

        max_total = max((a + b for _, a, b, _ in self._items), default=1.0) or 1.0
        n = len(self._items)
        row_h = min(self._row_h, max(18, (h - 6) // max(1, n)))
        label_w = min(185, max(110, int(w * 0.40)))
        val_w = 88
        bar_area = max(40, w - label_w - val_w - 14)
        y = max(2, (h - n * row_h) // 2)

        primary_c = QColor(pal["cyan_ink"])
        secondary_c = QColor(pal["teal"])
        track_c = QColor(pal["surface_alt"])
        ink_c = QColor(pal["ink"])
        muted_c = QColor(pal["muted"])

        font = QFont("Segoe UI", 9)
        painter.setFont(font)
        fm = QFontMetricsF(font)

        for label, primary, secondary, val_txt in self._items:
            painter.setPen(ink_c)
            elided = fm.elidedText(label, Qt.TextElideMode.ElideRight, label_w - 10)
            painter.drawText(2, y, label_w - 8, row_h, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

            bx = label_w
            bh = min(10, row_h - 8)
            by = y + (row_h - bh) // 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(track_c)
            painter.drawRoundedRect(bx, by, bar_area, bh, 4, 4)

            p_w = int(bar_area * (primary / max_total))
            s_w = int(bar_area * (secondary / max_total))
            if p_w > 0:
                painter.setBrush(primary_c)
                painter.drawRoundedRect(bx, by, max(4, p_w), bh, 4, 4)
            if s_w > 0:
                painter.setBrush(secondary_c)
                painter.drawRoundedRect(bx + p_w, by, max(4, s_w), bh, 4, 4)

            painter.setPen(muted_c)
            painter.drawText(bx + bar_area + 6, y, val_w - 6, row_h, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, val_txt)
            y += row_h


class _KpiCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(1)
        self.lbl = QLabel()
        self.lbl.setObjectName("KpiLabel")
        self.val = QLabel("—")
        self.val.setObjectName("KpiValue")
        self.sub = QLabel("")
        self.sub.setObjectName("Muted")
        lay.addWidget(self.lbl)
        lay.addWidget(self.val)
        lay.addWidget(self.sub)

    def set_data(self, title: str, value: str, subtitle: str = "") -> None:
        self.lbl.setText(title)
        self.val.setText(value)
        self.sub.setText(subtitle)


class _ArchTile(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SubCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(9, 6, 9, 6)
        lay.setSpacing(1)
        self.lbl = QLabel()
        self.lbl.setObjectName("KpiLabel")
        self.val = QLabel("—")
        self.val.setStyleSheet("font-size: 10.5pt; font-weight: 700;")
        self.val.setWordWrap(False)
        lay.addWidget(self.lbl)
        lay.addWidget(self.val)

    def set_data(self, title: str, value: str, tip: str = "") -> None:
        self.lbl.setText(title)
        self.val.setText(value)
        if tip:
            self.setToolTip(tip)


class HealthDetailsDialog(QDialog):
    """Contextual modal drawer displaying full Health Score Methodology v1.0.0 & Advisor items."""

    recommendation_activated = Signal(str, str)

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self.resize(740, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        self.header_lbl = QLabel()
        self.header_lbl.setObjectName("SectionTitle")
        self.summary_box = QTextEdit()
        self.summary_box.setReadOnly(True)
        self.summary_box.setMaximumHeight(220)

        self.adv_hdr = QLabel()
        self.adv_hdr.setObjectName("KpiLabel")
        self.adv_list = QListWidget()
        self.adv_list.itemDoubleClicked.connect(self._on_adv_clicked)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        self.close_btn = QPushButton(tr(lang, "close"))
        self.close_btn.clicked.connect(self.accept)
        close_row.addWidget(self.close_btn)

        lay.addWidget(self.header_lbl)
        lay.addWidget(self.summary_box)
        lay.addWidget(self.adv_hdr)
        lay.addWidget(self.adv_list, 1)
        lay.addLayout(close_row)

    def set_data(self, intel: WorkbookIntelligence | None, lang: str, workbook_protected: bool = False) -> None:
        self._lang = lang
        self.setWindowTitle(tr(lang, "health_title"))
        self.close_btn.setText(tr(lang, "close"))
        self.adv_hdr.setText(tr(lang, "health_advisor_title"))
        hs = intel.health_score if intel else None
        if hs is None:
            self.header_lbl.setText(tr(lang, "health_title"))
            self.summary_box.setPlainText(tr(lang, "stage_discovering"))
            self.adv_list.clear()
            return
        score_str = tr(lang, "health_withheld") if hs.overall_score is None else f"{hs.overall_score:.1f} / 100"
        st_lbl = tr(lang, f"health_{hs.status}") if hs.status in ("ready", "provisional", "withheld") else hs.status
        self.header_lbl.setText(f"{tr(lang, 'health_title')} — {score_str} ({st_lbl} · v{hs.methodology_version})")

        lines = [
            localize_health_status_note(lang, hs.status, workbook_protected),
            localize_health_disclaimer(lang, hs.methodology_version),
            "",
        ]
        for d in hs.dimensions:
            lbl = tr(lang, d.label_key)
            if d.applicable and d.score is not None:
                lines.append(f"• {lbl}: {d.score:.1f}/100 ({d.effective_weight:.0%})")
                for p in d.positives:
                    lines.append(f"   + {p}")
                for n in d.negatives:
                    lines.append(f"   - {n}")
            else:
                na_txt = "Uygulanamaz" if lang == "tr" else "Not applicable"
                lines.append(f"• {lbl}: {na_txt}")
        self.summary_box.setPlainText("\n".join(lines))

        self.adv_list.clear()
        if not hs.recommendations:
            self.adv_list.addItem(tr(lang, "health_advisor_empty"))
        else:
            for rec in hs.recommendations:
                dim_l, issue_l, sug_l = localize_recommendation_text(lang, rec)
                it = QListWidgetItem(f"[{dim_l}] {rec.sheet_name}!{rec.location}: {issue_l}\n   → {sug_l}")
                it.setData(Qt.ItemDataRole.UserRole, rec)
                self.adv_list.addItem(it)

    def _on_adv_clicked(self, item: QListWidgetItem) -> None:
        rec = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(rec, ImprovementRecommendation) and rec.sheet_name and rec.sheet_name != "Workbook":
            self.recommendation_activated.emit(rec.sheet_name, rec.coord or "")
            self.accept()


class FindingsDrawerDialog(QDialog):
    """Full searchable & filterable Findings drawer launched from single-screen Overview."""

    def __init__(self, findings_view: FindingsView, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self.resize(940, 580)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        self.title_lbl = QLabel(tr(lang, "tab_findings"))
        self.title_lbl.setObjectName("SectionTitle")
        lay.addWidget(self.title_lbl)
        lay.addWidget(findings_view, 1)

        row = QHBoxLayout()
        row.addStretch(1)
        self.close_btn = QPushButton(tr(lang, "close"))
        self.close_btn.clicked.connect(self.accept)
        row.addWidget(self.close_btn)
        lay.addLayout(row)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.setWindowTitle(tr(lang, "tab_findings"))
        self.title_lbl.setText(tr(lang, "tab_findings"))
        self.close_btn.setText(tr(lang, "close"))


class OverviewView(QWidget):
    """Single-screen Precision Bento Overview with zero outer scrollbars."""

    sheet_requested = Signal(str)
    dependencies_requested = Signal()
    deep_scan_requested = Signal()
    blueprint_requested = Signal()
    finding_activated = Signal(str, str)  # sheet_name, coord

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._overview: WorkbookOverview | None = None
        self._findings: list[FindingItem] = []
        self._intel: WorkbookIntelligence | None = None
        self._comp_mode = "size"  # size | df | ooxml

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Row 0: Compact Workbook & Coverage Strip
        self.coverage_banner = QFrame()
        self.coverage_banner.setObjectName("ContextStrip")
        cov_lay = QHBoxLayout(self.coverage_banner)
        cov_lay.setContentsMargins(12, 6, 12, 6)
        cov_lay.setSpacing(10)
        self.cov_pill = QLabel("—")
        self.cov_pill.setObjectName("BadgePill")
        self.coverage_lbl = QLabel()
        self.coverage_lbl.setObjectName("Muted")
        self.open_deps_btn = QPushButton()
        self.open_deps_btn.clicked.connect(self.dependencies_requested.emit)
        self.deep_scan_btn = QPushButton()
        self.deep_scan_btn.clicked.connect(self.deep_scan_requested.emit)
        cov_lay.addWidget(self.cov_pill)
        cov_lay.addWidget(self.coverage_lbl, 1)
        cov_lay.addWidget(self.open_deps_btn)
        self.blueprint_btn = QPushButton()
        self.blueprint_btn.setEnabled(False)
        self.blueprint_btn.clicked.connect(self.blueprint_requested.emit)
        cov_lay.addWidget(self.deep_scan_btn)
        cov_lay.addWidget(self.blueprint_btn)
        root.addWidget(self.coverage_banner)

        # Row 1: Primary Health Card (left) + 2x3 Compact KPI Bento (right)
        row1 = QHBoxLayout()
        row1.setSpacing(10)

        self.health_card = QFrame()
        self.health_card.setObjectName("Card")
        hc_lay = QVBoxLayout(self.health_card)
        hc_lay.setContentsMargins(14, 10, 14, 10)
        hc_lay.setSpacing(6)

        hc_hdr = QHBoxLayout()
        self.health_title = QLabel()
        self.health_title.setObjectName("SectionTitle")
        self.health_status_lbl = QLabel("")
        self.health_status_lbl.setObjectName("BadgePill")
        self.health_badge = QLabel("—")
        self.health_details_btn = QPushButton()
        self.health_details_btn.setObjectName("LinkBtn")
        self.health_details_btn.clicked.connect(self._open_health_details)
        hc_hdr.addWidget(self.health_title)
        hc_hdr.addWidget(self.health_status_lbl)
        hc_hdr.addStretch(1)
        hc_hdr.addWidget(self.health_details_btn)
        hc_hdr.addWidget(self.health_badge)
        hc_lay.addLayout(hc_hdr)

        self.health_bars = HorizontalBarsWidget(row_height=22)
        hc_lay.addWidget(self.health_bars, 1)

        self.health_note_lbl = QLabel("")
        self.health_note_lbl.setObjectName("Muted")
        hc_lay.addWidget(self.health_note_lbl)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(8)
        self.kpi_size = _KpiCard()
        self.kpi_sheets = _KpiCard()
        self.kpi_tables = _KpiCard()
        self.kpi_cells = _KpiCard()
        self.kpi_formulas = _KpiCard()
        self.kpi_objects = _KpiCard()
        for idx, card in enumerate((
            self.kpi_size, self.kpi_sheets, self.kpi_tables,
            self.kpi_cells, self.kpi_formulas, self.kpi_objects,
        )):
            kpi_grid.addWidget(card, idx // 3, idx % 3)

        row1.addWidget(self.health_card, 7)
        row1.addLayout(kpi_grid, 5)
        root.addLayout(row1, 4)

        # Row 2: Workbook Composition (toggleable chart) + Formula & Architecture Summary (2x3 tiles)
        row2 = QHBoxLayout()
        row2.setSpacing(10)

        comp_card = QFrame()
        comp_card.setObjectName("Card")
        cc_lay = QVBoxLayout(comp_card)
        cc_lay.setContentsMargins(14, 10, 14, 10)
        cc_lay.setSpacing(6)
        cc_hdr = QHBoxLayout()
        self.comp_title = QLabel()
        self.comp_title.setObjectName("SectionTitle")
        self.comp_seg_group = QButtonGroup(self)
        self.btn_comp_size = QPushButton()
        self.btn_comp_size.setObjectName("SegmentedBtn")
        self.btn_comp_size.setCheckable(True)
        self.btn_comp_size.setChecked(True)
        self.btn_comp_df = QPushButton()
        self.btn_comp_df.setObjectName("SegmentedBtn")
        self.btn_comp_df.setCheckable(True)
        self.btn_comp_ooxml = QPushButton()
        self.btn_comp_ooxml.setObjectName("SegmentedBtn")
        self.btn_comp_ooxml.setCheckable(True)
        for btn, mode in ((self.btn_comp_size, "size"), (self.btn_comp_df, "df"), (self.btn_comp_ooxml, "ooxml")):
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.comp_seg_group.addButton(btn)
            btn.clicked.connect(lambda _c, m=mode: self._set_comp_mode(m))
        cc_hdr.addWidget(self.comp_title)
        cc_hdr.addStretch(1)
        cc_hdr.addWidget(self.btn_comp_size)
        cc_hdr.addWidget(self.btn_comp_df)
        cc_hdr.addWidget(self.btn_comp_ooxml)
        cc_lay.addLayout(cc_hdr)
        self.comp_chart = HorizontalBarsWidget(row_height=22)
        cc_lay.addWidget(self.comp_chart, 1)

        arch_card = QFrame()
        arch_card.setObjectName("Card")
        ac_lay = QVBoxLayout(arch_card)
        ac_lay.setContentsMargins(14, 10, 14, 10)
        ac_lay.setSpacing(6)
        self.intel_title = QLabel()
        self.intel_title.setObjectName("SectionTitle")
        ac_lay.addWidget(self.intel_title)

        arch_grid = QGridLayout()
        arch_grid.setSpacing(7)
        self.t_patterns = _ArchTile()
        self.t_nesting = _ArchTile()
        self.t_refs = _ArchTile()
        self.t_chain = _ArchTile()
        self.t_functions = _ArchTile()
        self.t_ooxml = _ArchTile()
        for idx, tile in enumerate((
            self.t_patterns, self.t_nesting, self.t_refs,
            self.t_chain, self.t_functions, self.t_ooxml,
        )):
            arch_grid.addWidget(tile, idx // 3, idx % 3)
        ac_lay.addLayout(arch_grid, 1)

        row2.addWidget(comp_card, 6)
        row2.addWidget(arch_card, 6)
        self.technical_btn = QPushButton()
        self.technical_btn.setCheckable(True)
        self.technical_btn.toggled.connect(comp_card.setVisible)
        self.technical_btn.toggled.connect(arch_card.setVisible)
        comp_card.hide()
        arch_card.hide()
        cov_lay.addWidget(self.technical_btn)

        # Row 3: Priority Findings (top 4 + drawer) + Improvement Opportunities (top 3 + drawer)
        row3 = QHBoxLayout()
        row3.setSpacing(10)

        find_card = QFrame()
        find_card.setObjectName("Card")
        fc_lay = QVBoxLayout(find_card)
        fc_lay.setContentsMargins(14, 10, 14, 10)
        fc_lay.setSpacing(4)
        f_hdr = QHBoxLayout()
        self.top_findings_title = QLabel()
        self.top_findings_title.setObjectName("SectionTitle")
        self.view_all_findings_btn = QPushButton()
        self.view_all_findings_btn.setObjectName("LinkBtn")
        self.view_all_findings_btn.clicked.connect(self._open_findings_drawer)
        f_hdr.addWidget(self.top_findings_title, 1)
        f_hdr.addWidget(self.view_all_findings_btn)
        fc_lay.addLayout(f_hdr)

        self.priority_list = QListWidget()
        self.priority_list.setObjectName("CompactList")
        self.priority_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.priority_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.priority_list.itemClicked.connect(self._on_priority_finding_clicked)
        fc_lay.addWidget(self.priority_list, 1)

        adv_card = QFrame()
        adv_card.setObjectName("Card")
        ad_lay = QVBoxLayout(adv_card)
        ad_lay.setContentsMargins(14, 10, 14, 10)
        ad_lay.setSpacing(4)
        a_hdr = QHBoxLayout()
        self.advisor_title = QLabel()
        self.advisor_title.setObjectName("SectionTitle")
        self.adv_more_btn = QPushButton()
        self.adv_more_btn.setObjectName("LinkBtn")
        self.adv_more_btn.clicked.connect(self._open_health_details)
        a_hdr.addWidget(self.advisor_title, 1)
        a_hdr.addWidget(self.adv_more_btn)
        ad_lay.addLayout(a_hdr)

        self.advisor_list = QListWidget()
        self.advisor_list.setObjectName("CompactList")
        self.advisor_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.advisor_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.advisor_list.itemClicked.connect(self._on_advisor_clicked)
        ad_lay.addWidget(self.advisor_list, 1)

        row3.addWidget(find_card, 7)
        row3.addWidget(adv_card, 5)
        root.insertLayout(1, row3, 3)
        technical = QWidget()
        technical.setLayout(row2)
        technical.hide()
        self.technical_btn.toggled.connect(technical.setVisible)
        root.addWidget(technical, 3)

        # Contextual Drawers
        self.findings_view = FindingsView(lang)
        self.findings_view.finding_activated.connect(self._on_drawer_finding_activated)
        self._findings_dlg = FindingsDrawerDialog(self.findings_view, lang, self)
        self._health_dlg = HealthDetailsDialog(lang, self)
        self._health_dlg.recommendation_activated.connect(self.finding_activated.emit)

        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        pal = PALETTES.get(theme, PALETTES["light"])
        self.health_bars.set_theme(theme)
        self.comp_chart.set_theme(theme)
        self.findings_view.set_theme(theme)
        self.open_deps_btn.setIcon(make_icon("layers", pal["ink"]))
        self.deep_scan_btn.setIcon(make_icon("search", pal["accent"]))
        self.blueprint_btn.setIcon(make_icon("export", pal["accent"]))
        if self._overview is not None:
            self._update_health_card()

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.technical_btn.setText("Teknik ayrıntılar" if lang == "tr" else "Technical details")
        self.health_title.setText(tr(lang, "health_title"))
        self.health_details_btn.setText(tr(lang, "health_details_btn"))
        self.advisor_title.setText(tr(lang, "health_advisor_title"))
        self.adv_more_btn.setText(tr(lang, "health_details_btn"))
        self.deep_scan_btn.setText(tr(lang, "deep_scan_btn"))
        self.blueprint_btn.setText(tr(lang, "bp_action"))
        self.blueprint_btn.setToolTip(tr(lang, "bp_intro"))
        self.open_deps_btn.setText(tr(lang, "ov_open_deps"))
        self.comp_title.setText(tr(lang, "ov_comp_title"))
        self.btn_comp_size.setText(tr(lang, "ov_comp_size"))
        self.btn_comp_df.setText(tr(lang, "ov_comp_df"))
        self.btn_comp_ooxml.setText(tr(lang, "ov_comp_ooxml"))
        self.intel_title.setText(tr(lang, "arch_title"))
        self.top_findings_title.setText(tr(lang, "ov_priority_findings"))
        self.findings_view.retranslate(lang)
        self._findings_dlg.retranslate(lang)
        if self._overview is not None:
            self.update_overview(self._overview, self._findings, self._intel)
        else:
            self.view_all_findings_btn.setText(tr(lang, "ov_view_all"))

    def _set_comp_mode(self, mode: str) -> None:
        self._comp_mode = mode
        self._update_comp_chart()

    def _open_health_details(self) -> None:
        wb_prot = bool(self._overview and self._overview.workbook_protected)
        self._health_dlg.set_data(self._intel, self._lang, workbook_protected=wb_prot)
        self._health_dlg.exec()

    def _open_findings_drawer(self) -> None:
        self._findings_dlg.exec()

    def _on_drawer_finding_activated(self, sheet_name: str, coord: str) -> None:
        self._findings_dlg.accept()
        self.finding_activated.emit(sheet_name, coord)

    def _on_priority_finding_clicked(self, item: QListWidgetItem) -> None:
        f = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(f, FindingItem) and f.sheet_name and f.sheet_name != "Workbook":
            self.finding_activated.emit(f.sheet_name, f.coord or "")

    def _on_advisor_clicked(self, item: QListWidgetItem) -> None:
        rec = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(rec, ImprovementRecommendation) and rec.sheet_name and rec.sheet_name != "Workbook":
            self.finding_activated.emit(rec.sheet_name, rec.coord or "")

    def _update_health_card(self) -> None:
        pal = PALETTES.get(self._theme, PALETTES["light"])
        hs = self._intel.health_score if self._intel else None
        if hs is None:
            self.health_badge.setText("—")
            self.health_badge.setStyleSheet(
                f"font-size: 15pt; font-weight: 700; padding: 2px 10px; border-radius: 7px; "
                f"background: {pal['surface_alt']}; color: {pal['muted']};"
            )
            self.health_status_lbl.setText(tr(self._lang, "stage_discovering"))
            self.health_bars.set_items([])
            self.health_note_lbl.setText("")
            self.advisor_list.clear()
            return

        if hs.overall_score is None:
            self.health_badge.setText(tr(self._lang, "health_withheld"))
            bg, fg = pal["health_mid_bg"], pal["health_mid_fg"]
        else:
            self.health_badge.setText(f"{fmt_float(self._lang, hs.overall_score, 1)} / 100")
            if hs.overall_score >= 80:
                bg, fg = pal["health_good_bg"], pal["health_good_fg"]
            elif hs.overall_score >= 55:
                bg, fg = pal["health_mid_bg"], pal["health_mid_fg"]
            else:
                bg, fg = pal["health_low_bg"], pal["health_low_fg"]
        self.health_badge.setStyleSheet(
            f"font-size: 14pt; font-weight: 700; padding: 2px 10px; border-radius: 7px; "
            f"background: {bg}; color: {fg};"
        )
        st_lbl = tr(self._lang, f"health_{hs.status}") if hs.status in ("ready", "provisional", "withheld") else hs.status
        self.health_status_lbl.setText(f"{st_lbl} · v{hs.methodology_version}")

        dim_bars: list[tuple[str, float, float, str]] = []
        for dim in hs.dimensions:
            lbl = tr(self._lang, dim.label_key)
            if dim.applicable and dim.score is not None:
                dim_bars.append((lbl, dim.score, 0.0, f"{dim.score:.0f} ({dim.effective_weight:.0%})"))
            else:
                na_txt = "—" if self._lang == "tr" else "N/A"
                dim_bars.append((lbl, 0.0, 0.0, na_txt))
        self.health_bars.set_items(dim_bars)

        wb_prot = bool(self._overview and self._overview.workbook_protected)
        self.health_note_lbl.setText(localize_health_status_note(self._lang, hs.status, wb_prot))

        self.advisor_list.clear()
        if not hs.recommendations:
            it = QListWidgetItem(tr(self._lang, "health_advisor_empty"))
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.advisor_list.addItem(it)
        else:
            for rec in hs.recommendations[:3]:
                dim_l, issue_l, _ = localize_recommendation_text(self._lang, rec)
                it = QListWidgetItem(f"[{dim_l}] {rec.sheet_name}!{rec.location} — {issue_l}")
                it.setData(Qt.ItemDataRole.UserRole, rec)
                it.setToolTip(f"{rec.sheet_name}!{rec.location}: {issue_l}")
                self.advisor_list.addItem(it)

    def _update_comp_chart(self) -> None:
        if self._overview is None:
            self.comp_chart.set_items([])
            return
        items: list[tuple[str, float, float, str]] = []
        if self._comp_mode == "ooxml" and self._intel and self._intel.architecture:
            for cat, _cnt, _comp, uncomp in self._intel.architecture.footprints_by_category[:5]:
                items.append((cat, float(uncomp), 0.0, _fmt_bytes(uncomp)))
        elif self._comp_mode == "df":
            for s in sorted(
                (sh for sh in self._overview.sheets if sh.accessible),
                key=lambda x: x.populated_cells,
                reverse=True,
            )[:5]:
                vals = max(0, s.populated_cells - s.formula_cells)
                forms = s.formula_cells
                items.append((s.name, float(vals), float(forms), f"{fmt_int(self._lang, vals)} / {fmt_int(self._lang, forms)}"))
        else:
            for s in sorted(
                (sh for sh in self._overview.sheets if sh.accessible),
                key=lambda x: x.xml_size_bytes,
                reverse=True,
            )[:5]:
                items.append((s.name, float(s.xml_size_bytes), 0.0, _fmt_bytes(s.xml_size_bytes)))
        self.comp_chart.set_items(items)

    def update_overview(
        self,
        overview: WorkbookOverview,
        findings: list[FindingItem] | None = None,
        intelligence: WorkbookIntelligence | None = None,
    ) -> None:
        self._overview = overview
        if findings is not None:
            self._findings = findings
            self.findings_view.set_findings(self._findings)
        self._intel = intelligence
        lang = self._lang

        self._update_health_card()

        # Context strip
        any_leading = any(s.accessible and (not s.discovered or s.coverage != "exact") for s in overview.sheets)
        all_pending = all(not s.discovered for s in overview.sheets)
        cov_tag = (
            localize_coverage(lang, "metadata") if all_pending
            else localize_coverage(lang, "leading_region") if any_leading
            else localize_coverage(lang, "exact")
        )
        pending = sum(sh.restriction_reason == "validation_pending" for sh in overview.sheets)
        if pending:
            cov_tag = f"{pending} doğrulanmadı" if lang == "tr" else f"{pending} pending validation"
        self.cov_pill.setText(cov_tag)
        if overview.restricted_sheets > 0:
            restr_note = (
                f"{overview.visible_sheets} erişilebilir · {overview.restricted_sheets} kısıtlı/gizli"
                if lang == "tr"
                else f"{overview.visible_sheets} accessible · {overview.restricted_sheets} restricted/hidden"
            )
        else:
            restr_note = (
                f"{len(overview.sheets)} sayfa · Salt okunur çevrimdışı oturum"
                if lang == "tr"
                else f"{len(overview.sheets)} sheet(s) · Read-only offline session"
            )
        if pending:
            unavailable = sum(not sh.accessible for sh in overview.sheets) - pending
            restr_note = (f"{overview.visible_sheets} erişilebilir · {unavailable} kısıtlı" if lang == "tr"
                          else f"{overview.visible_sheets} accessible · {unavailable} restricted")
        scanned = sum(s.discovered and s.accessible for s in overview.sheets)
        errors = sum(s.error_cells for s in overview.sheets if s.accessible)
        failures = sum(s.value_state_counts.get("conversion_failed", 0) for s in overview.sheets if s.accessible)
        summary = (f"{scanned} tarandı · {errors} hata · {failures} okunamadı" if lang == "tr"
                   else f"{scanned} scanned · {errors} errors · {failures} unreadable")
        self.coverage_lbl.setText(f"{restr_note}  ·  {summary}")
        self.coverage_lbl.setWordWrap(True)
        self.coverage_lbl.setToolTip(overview.file_name)
        self.coverage_lbl.setStyleSheet("font-weight: 600" if failures or errors else "")

        # KPI Bento Grid
        self.kpi_size.set_data(
            tr(lang, "kpi_file_size"),
            _fmt_bytes(overview.file_size_bytes),
            f"{overview.file_type} · SHA {overview.sha256_prefix}",
        )
        self.kpi_sheets.set_data(
            tr(lang, "kpi_sheets"),
            fmt_int(lang, len(overview.sheets)),
            f"{overview.visible_sheets} / {overview.restricted_sheets}",
        )
        detected_blocks = sum(len(s.regions) for s in overview.sheets)
        reg_sub = (
            f"{overview.total_tables} Excel + {max(0, detected_blocks - overview.total_tables)} bölge"
            if lang == "tr"
            else f"{overview.total_tables} Excel + {max(0, detected_blocks - overview.total_tables)} regions"
        )
        self.kpi_tables.set_data(tr(lang, "kpi_tables"), fmt_int(lang, detected_blocks), reg_sub)

        obs_rows = sum(s.observed_rows for s in overview.sheets)
        pop_cells = sum(s.populated_cells for s in overview.sheets)
        self.kpi_cells.set_data(
            tr(lang, "kpi_rows_cells"),
            fmt_int(lang, pop_cells) if not all_pending else "…",
            (f"{fmt_int(lang, obs_rows)} satır" if lang == "tr" else f"{fmt_int(lang, obs_rows)} rows")
            if not all_pending else tr(lang, "stage_discovering"),
        )

        f_cells = sum(s.formula_cells for s in overview.sheets)
        miss_cache = sum(s.missing_cache_cells for s in overview.sheets)
        mc_sub = (
            (f"{fmt_int(lang, miss_cache)} önbelleksiz" if lang == "tr" else f"{fmt_int(lang, miss_cache)} without cache")
            if miss_cache
            else cov_tag
        )
        self.kpi_formulas.set_data(tr(lang, "kpi_formulas"), fmt_int(lang, f_cells) if not all_pending else "…", mc_sub)

        flags: list[str] = []
        if overview.has_external_connections:
            flags.append("Dış" if lang == "tr" else "External")
        if overview.has_vba:
            flags.append("VBA")
        if overview.has_power_query:
            flags.append("PowerQuery")
        if overview.has_data_model:
            flags.append("DataModel")
        self.kpi_objects.set_data(
            tr(lang, "kpi_objects"),
            f"{overview.total_named_ranges} / {overview.total_pivots} / {overview.total_charts}",
            ", ".join(flags) if flags else ("Yerel statik" if lang == "tr" else "Local static"),
        )

        # Composition chart
        self._update_comp_chart()

        # Formula & Architecture structured sub-cards
        fa = self._intel.formula_analytics if self._intel else None
        gm = self._intel.graph_metrics if self._intel else None
        arch = self._intel.architecture if self._intel else None
        self.t_patterns.set_data(tr(lang, "ov_metrics_patterns"), fmt_int(lang, fa.distinct_patterns) if fa else "—")
        self.t_nesting.set_data(
            tr(lang, "ov_metrics_nesting"),
            f"{fa.max_nesting_depth} / {fmt_float(lang, fa.avg_nesting_depth, 1)}" if fa else "—",
        )
        self.t_refs.set_data(
            tr(lang, "ov_metrics_refs"),
            f"{fmt_int(lang, fa.cross_sheet_ref_count)} / {fmt_int(lang, gm.edge_count)}" if (fa and gm) else "—",
        )
        cyc_cnt = len(gm.scc_groups) if gm else 0
        self.t_chain.set_data(
            tr(lang, "ov_metrics_chain"),
            f"{gm.longest_chain_length or 0} / {cyc_cnt}" if gm else "—",
        )
        top_fns = ", ".join(fn for fn, _ in fa.top_functions[:3]) if (fa and fa.top_functions) else "—"
        self.t_functions.set_data(tr(lang, "ov_metrics_functions"), top_fns)
        self.t_ooxml.set_data(
            tr(lang, "ov_metrics_ooxml"),
            f"{_fmt_bytes(arch.total_uncompressed_bytes)} / {_fmt_bytes(arch.total_compressed_bytes)}" if arch else "—",
            tr(lang, "ov_ooxml_note"),
        )

        # Priority Findings (top 4)
        self.priority_list.clear()
        self.view_all_findings_btn.setText(f"{tr(lang, 'ov_view_all')} ({len(self._findings)})")
        if not self._findings:
            it = QListWidgetItem(tr(lang, "ov_no_findings"))
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.priority_list.addItem(it)
        else:
            sev_order = {"error": 0, "warning": 1, "info": 2}
            top = sorted(self._findings, key=lambda x: sev_order.get(x.severity, 3))[:3]
            for f in top:
                loc_title, loc_detail = localize_finding(lang, f)
                sev_txt = localize_severity(lang, f.severity)
                where = f"{f.sheet_name}!{f.coord}" if f.coord else f.sheet_name
                it = QListWidgetItem(f"[{sev_txt}] {where} — {loc_title}")
                it.setData(Qt.ItemDataRole.UserRole, f)
                it.setToolTip(loc_detail)
                self.priority_list.addItem(it)
