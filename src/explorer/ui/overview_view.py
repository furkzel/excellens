"""Executive Overview view with KPI strip, lightweight QPainter bars, and key findings."""
from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import FindingItem, WorkbookIntelligence, WorkbookOverview
from .theme import PALETTES


def _fmt_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


class HorizontalBarsWidget(QWidget):
    """Lightweight native Qt bar chart without external charting libraries."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[tuple[str, float, float, str]] = []
        self._theme = "light"
        self.setMinimumHeight(140)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_items(self, items: list[tuple[str, float, float, str]]) -> None:
        """Each item: (label, primary_val, secondary_val, value_text)."""
        self._items = items[:10]
        self.setMinimumHeight(max(110, 26 * max(1, len(self._items)) + 16))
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
        label_w = min(175, int(w * 0.38))
        val_w = 84
        bar_area = max(40, w - label_w - val_w - 16)
        row_h = 26
        y = 8

        accent_c = QColor(pal["accent"])
        teal_c = QColor(pal["teal"])
        track_c = QColor(pal["surface_alt"])
        ink_c = QColor(pal["ink"])
        muted_c = QColor(pal["muted"])

        for label, primary, secondary, val_txt in self._items:
            painter.setPen(ink_c)
            short_lbl = label if len(label) <= 22 else label[:20] + "…"
            painter.drawText(4, y, label_w - 8, row_h, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, short_lbl)

            bx = label_w
            by = y + 6
            bh = 12
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(track_c)
            painter.drawRoundedRect(bx, by, bar_area, bh, 4, 4)

            p_w = int(bar_area * (primary / max_total))
            s_w = int(bar_area * (secondary / max_total))
            if p_w > 0:
                painter.setBrush(accent_c)
                painter.drawRoundedRect(bx, by, max(3, p_w), bh, 4, 4)
            if s_w > 0:
                painter.setBrush(teal_c)
                painter.drawRoundedRect(bx + p_w, by, max(3, s_w), bh, 4, 4)

            painter.setPen(muted_c)
            painter.drawText(bx + bar_area + 8, y, val_w - 8, row_h, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, val_txt)
            y += row_h


class _KpiCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        self.lbl = QLabel()
        self.lbl.setObjectName("KpiLabel")
        self.val = QLabel("—")
        self.val.setObjectName("KpiValue")
        self.sub = QLabel("")
        self.sub.setObjectName("Muted")
        self.sub.setStyleSheet("font-size: 8pt;")
        lay.addWidget(self.lbl)
        lay.addWidget(self.val)
        lay.addWidget(self.sub)

    def set_data(self, title: str, value: str, subtitle: str = "") -> None:
        self.lbl.setText(title)
        self.val.setText(value)
        self.sub.setText(subtitle)


class OverviewView(QScrollArea):
    """Executive summary of workbook inventory, progressive stats, formula intelligence, and findings."""

    sheet_requested = Signal(str)
    dependencies_requested = Signal()

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._overview: WorkbookOverview | None = None
        self._findings: list[FindingItem] = []
        self._intel: WorkbookIntelligence | None = None
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        self.setWidget(container)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(14)

        # KPI Grid (6 crisp cards)
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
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
        layout.addLayout(kpi_grid)

        # Coverage / capability banner
        self.coverage_banner = QFrame()
        self.coverage_banner.setObjectName("DisclaimerBanner")
        cov_lay = QHBoxLayout(self.coverage_banner)
        cov_lay.setContentsMargins(12, 8, 12, 8)
        self.coverage_lbl = QLabel()
        self.coverage_lbl.setWordWrap(True)
        cov_lay.addWidget(self.coverage_lbl)
        layout.addWidget(self.coverage_banner)

        # Two-column visual summary cards
        charts_row = QHBoxLayout()
        charts_row.setSpacing(12)

        size_card = QFrame()
        size_card.setObjectName("Card")
        sc_lay = QVBoxLayout(size_card)
        sc_lay.setContentsMargins(14, 12, 14, 12)
        self.size_chart_title = QLabel()
        self.size_chart_title.setObjectName("SectionTitle")
        self.size_chart = HorizontalBarsWidget()
        sc_lay.addWidget(self.size_chart_title)
        sc_lay.addWidget(self.size_chart)

        df_card = QFrame()
        df_card.setObjectName("Card")
        df_lay = QVBoxLayout(df_card)
        df_lay.setContentsMargins(14, 12, 14, 12)
        self.df_chart_title = QLabel()
        self.df_chart_title.setObjectName("SectionTitle")
        self.df_chart = HorizontalBarsWidget()
        df_lay.addWidget(self.df_chart_title)
        df_lay.addWidget(self.df_chart)

        charts_row.addWidget(size_card, 1)
        charts_row.addWidget(df_card, 1)
        layout.addLayout(charts_row)

        # Bottom row: Sheet role distribution + Top findings
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        roles_card = QFrame()
        roles_card.setObjectName("Card")
        rl_lay = QVBoxLayout(roles_card)
        rl_lay.setContentsMargins(14, 12, 14, 12)
        self.roles_chart_title = QLabel()
        self.roles_chart_title.setObjectName("SectionTitle")
        self.roles_chart = HorizontalBarsWidget()
        rl_lay.addWidget(self.roles_chart_title)
        rl_lay.addWidget(self.roles_chart)

        find_card = QFrame()
        find_card.setObjectName("Card")
        fn_lay = QVBoxLayout(find_card)
        fn_lay.setContentsMargins(14, 12, 14, 12)
        self.top_findings_title = QLabel()
        self.top_findings_title.setObjectName("SectionTitle")
        self.top_findings_lbl = QLabel("—")
        self.top_findings_lbl.setWordWrap(True)
        self.top_findings_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        fn_lay.addWidget(self.top_findings_title)
        fn_lay.addWidget(self.top_findings_lbl, 1)

        bottom_row.addWidget(roles_card, 1)
        bottom_row.addWidget(find_card, 1)
        layout.addLayout(bottom_row)

        # Formula Intelligence & Architecture Summary Card
        intel_card = QFrame()
        intel_card.setObjectName("Card")
        ic_lay = QVBoxLayout(intel_card)
        ic_lay.setContentsMargins(14, 12, 14, 12)
        ic_lay.setSpacing(6)
        ic_hdr = QHBoxLayout()
        self.intel_title = QLabel()
        self.intel_title.setObjectName("SectionTitle")
        self.open_deps_btn = QPushButton()
        self.open_deps_btn.clicked.connect(self.dependencies_requested.emit)
        ic_hdr.addWidget(self.intel_title, 1)
        ic_hdr.addWidget(self.open_deps_btn)
        self.intel_body_lbl = QLabel("—")
        self.intel_body_lbl.setWordWrap(True)
        ic_lay.addLayout(ic_hdr)
        ic_lay.addWidget(self.intel_body_lbl)
        layout.addWidget(intel_card)

        layout.addStretch(1)

        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self.size_chart.set_theme(theme)
        self.df_chart.set_theme(theme)
        self.roles_chart.set_theme(theme)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.size_chart_title.setText(tr(lang, "chart_sheet_size"))
        self.df_chart_title.setText(tr(lang, "chart_data_formula"))
        self.roles_chart_title.setText(tr(lang, "chart_roles"))
        self.top_findings_title.setText(tr(lang, "top_findings"))
        self.intel_title.setText(tr(lang, "ov_formula_intel"))
        self.open_deps_btn.setText(tr(lang, "ov_open_deps"))
        if self._overview is not None:
            self.update_overview(self._overview, self._findings, self._intel)

    def update_overview(
        self,
        overview: WorkbookOverview,
        findings: list[FindingItem] | None = None,
        intelligence: WorkbookIntelligence | None = None,
    ) -> None:
        self._overview = overview
        if findings is not None:
            self._findings = findings
        if intelligence is not None:
            self._intel = intelligence
        lang = self._lang

        self.kpi_size.set_data(
            tr(lang, "kpi_file_size"),
            _fmt_bytes(overview.file_size_bytes),
            f"{overview.file_type} · SHA {overview.sha256_prefix}",
        )
        self.kpi_sheets.set_data(
            tr(lang, "kpi_sheets"),
            f"{len(overview.sheets)}",
            f"{overview.visible_sheets} / {overview.restricted_sheets}",
        )
        detected_blocks = sum(len(s.regions) for s in overview.sheets)
        self.kpi_tables.set_data(
            tr(lang, "kpi_tables"),
            f"{overview.total_tables}",
            f"+{max(0, detected_blocks - overview.total_tables)} blocks" if detected_blocks > overview.total_tables else "Excel tables",
        )

        obs_rows = sum(s.observed_rows for s in overview.sheets)
        pop_cells = sum(s.populated_cells for s in overview.sheets)
        any_leading = any(s.coverage in ("leading_region", "partial", "sampled") for s in overview.sheets)
        all_pending = all(not s.discovered for s in overview.sheets)
        cov_tag = (
            tr(lang, "coverage_metadata") if all_pending
            else tr(lang, "coverage_leading_region") if any_leading
            else tr(lang, "coverage_exact")
        )
        self.kpi_cells.set_data(
            tr(lang, "kpi_rows_cells"),
            f"{pop_cells:,}" if not all_pending else "…",
            f"{obs_rows:,} rows · {cov_tag}" if not all_pending else tr(lang, "stage_discovering"),
        )

        f_cells = sum(s.formula_cells for s in overview.sheets)
        miss_cache = sum(s.missing_cache_cells for s in overview.sheets)
        self.kpi_formulas.set_data(
            tr(lang, "kpi_formulas"),
            f"{f_cells:,}" if not all_pending else "…",
            f"{miss_cache:,} missing cache" if miss_cache else cov_tag,
        )

        flags: list[str] = []
        if overview.has_external_connections:
            flags.append("External")
        if overview.has_vba:
            flags.append("VBA")
        if overview.has_power_query:
            flags.append("PowerQuery")
        if overview.has_data_model:
            flags.append("DataModel")
        self.kpi_objects.set_data(
            tr(lang, "kpi_objects"),
            f"{overview.total_named_ranges} / {overview.total_pivots} / {overview.total_charts}",
            ", ".join(flags) if flags else "Static local workbook",
        )

        self.coverage_lbl.setText(overview.coverage_note or tr(lang, "stage_discovering"))

        # Chart 1: Sheet sizes (populated cells if discovered, else XML KiB)
        size_items: list[tuple[str, float, float, str]] = []
        for s in sorted(
            overview.sheets,
            key=lambda x: (x.populated_cells if x.discovered else x.xml_size_bytes),
            reverse=True,
        )[:8]:
            if s.discovered and s.accessible:
                size_items.append((s.name, float(s.populated_cells), 0.0, f"{s.populated_cells:,}"))
            else:
                kb = s.xml_size_bytes / 1024.0
                size_items.append((s.name, kb, 0.0, f"{kb:.0f} KB"))
        self.size_chart.set_items(size_items)

        # Chart 2: Data vs Formula split per accessible sheet
        df_items: list[tuple[str, float, float, str]] = []
        for s in overview.sheets[:8]:
            if not s.accessible:
                continue
            vals = max(0, s.populated_cells - s.formula_cells)
            forms = s.formula_cells
            df_items.append((s.name, float(vals), float(forms), f"{vals:,} / {forms:,}"))
        self.df_chart.set_items(df_items)

        # Chart 3: Heuristic roles
        role_counts = Counter(s.role for s in overview.sheets)
        role_items = [
            (tr(lang, f"role_{role}"), float(cnt), 0.0, str(cnt))
            for role, cnt in role_counts.most_common()
        ]
        self.roles_chart.set_items(role_items)

        # Top findings
        if not self._findings:
            self.top_findings_lbl.setText("No issues flagged." if lang != "tr" else "Önemli bir bulgu tespit edilmedi.")
        else:
            lines = [
                f"• [{f.severity.upper()}] {f.sheet_name}{('!' + f.coord) if f.coord else ''}: {f.title} ({tr(lang, f'coverage_{f.coverage}')})"
                for f in self._findings[:7]
            ]
            self.top_findings_lbl.setText("\n".join(lines))

        # Formula Intelligence & Architecture summary
        fa = self._intel.formula_analytics if self._intel else None
        gm = self._intel.graph_metrics if self._intel else None
        if fa is None or gm is None:
            self.intel_body_lbl.setText(tr(lang, "stage_discovering"))
        else:
            top_fns = ", ".join(f"{fn} ({cnt:,})" for fn, cnt in fa.top_functions[:6]) or "None"
            cyc_txt = f"{len(gm.scc_groups)} group(s)" if gm.scc_groups else "0 (DAG)"
            chain_txt = " → ".join(gm.longest_chain_path[:5]) if gm.longest_chain_path else "—"
            self.intel_body_lbl.setText(
                f"Distinct formula patterns: {fa.distinct_patterns:,}  ·  Max nesting depth: {fa.max_nesting_depth} "
                f"(avg {fa.avg_nesting_depth:.1f})  ·  Top functions: {top_fns}\n"
                f"References: {fa.internal_ref_count:,} internal · {fa.cross_sheet_ref_count:,} cross-sheet · "
                f"{fa.external_ref_count:,} external · {fa.dynamic_unresolved_count:,} dynamic/unresolved\n"
                f"Graph: {gm.node_count} sheets · {gm.edge_count} cross-sheet links · Cyclic groups (SCC): {cyc_txt} · "
                f"Longest chain ({gm.longest_chain_length or 0} hops): {chain_txt}"
            )
