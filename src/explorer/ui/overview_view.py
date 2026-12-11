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
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import FindingItem, ImprovementRecommendation, WorkbookIntelligence, WorkbookOverview
from .findings_view import FindingsView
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
    """Executive summary with Structural Health Score, KPIs, Architecture, and embedded Findings."""

    sheet_requested = Signal(str)
    dependencies_requested = Signal()
    deep_scan_requested = Signal()
    finding_activated = Signal(str, str)  # sheet_name, coord

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._overview: WorkbookOverview | None = None
        self._findings: list[FindingItem] = []
        self._intel: WorkbookIntelligence | None = None
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        self.setWidget(container)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        # Structural Health Score + Improvement Advisor Card
        self.health_card = QFrame()
        self.health_card.setObjectName("Card")
        hc_lay = QVBoxLayout(self.health_card)
        hc_lay.setContentsMargins(14, 12, 14, 12)
        hc_lay.setSpacing(8)

        hc_hdr = QHBoxLayout()
        self.health_title = QLabel()
        self.health_title.setObjectName("SectionTitle")
        self.health_badge = QLabel("—")
        self.health_badge.setStyleSheet("font-size: 13pt; font-weight: 700; padding: 3px 10px; border-radius: 6px;")
        self.health_status_lbl = QLabel("")
        self.health_status_lbl.setObjectName("Muted")
        hc_hdr.addWidget(self.health_title)
        hc_hdr.addStretch(1)
        hc_hdr.addWidget(self.health_status_lbl)
        hc_hdr.addWidget(self.health_badge)
        hc_lay.addLayout(hc_hdr)

        self.health_bars = HorizontalBarsWidget()
        self.health_bars.setMinimumHeight(115)
        hc_lay.addWidget(self.health_bars)

        self.health_details_lbl = QLabel("—")
        self.health_details_lbl.setObjectName("Muted")
        self.health_details_lbl.setWordWrap(True)
        hc_lay.addWidget(self.health_details_lbl)

        self.advisor_title = QLabel()
        self.advisor_title.setObjectName("KpiLabel")
        self.advisor_list = QListWidget()
        self.advisor_list.setMaximumHeight(110)
        self.advisor_list.itemDoubleClicked.connect(self._on_advisor_clicked)
        hc_lay.addWidget(self.advisor_title)
        hc_lay.addWidget(self.advisor_list)
        layout.addWidget(self.health_card)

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

        # Coverage / capability banner with Deep Scan trigger
        self.coverage_banner = QFrame()
        self.coverage_banner.setObjectName("DisclaimerBanner")
        cov_lay = QHBoxLayout(self.coverage_banner)
        cov_lay.setContentsMargins(12, 8, 12, 8)
        self.coverage_lbl = QLabel()
        self.coverage_lbl.setWordWrap(True)
        self.deep_scan_btn = QPushButton()
        self.deep_scan_btn.clicked.connect(self.deep_scan_requested.emit)
        cov_lay.addWidget(self.coverage_lbl, 1)
        cov_lay.addWidget(self.deep_scan_btn)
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

        # Bottom row: Sheet role distribution + Formula Intelligence / Architecture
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
        self.arch_body_lbl = QLabel("")
        self.arch_body_lbl.setObjectName("Muted")
        self.arch_body_lbl.setWordWrap(True)
        ic_lay.addLayout(ic_hdr)
        ic_lay.addWidget(self.intel_body_lbl)
        ic_lay.addWidget(self.arch_body_lbl)

        bottom_row.addWidget(roles_card, 1)
        bottom_row.addWidget(intel_card, 1)
        layout.addLayout(bottom_row)

        # Embedded Filterable & Searchable Findings Card (replaces separate Findings tab)
        findings_card = QFrame()
        findings_card.setObjectName("Card")
        fc_lay = QVBoxLayout(findings_card)
        fc_lay.setContentsMargins(10, 10, 10, 10)
        fc_lay.setSpacing(4)
        self.top_findings_title = QLabel()
        self.top_findings_title.setObjectName("SectionTitle")
        self.findings_view = FindingsView(lang)
        self.findings_view.setMinimumHeight(250)
        self.findings_view.finding_activated.connect(self.finding_activated.emit)
        fc_lay.addWidget(self.top_findings_title)
        fc_lay.addWidget(self.findings_view)
        layout.addWidget(findings_card)

        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.health_bars.set_theme(theme)
        self.size_chart.set_theme(theme)
        self.df_chart.set_theme(theme)
        self.roles_chart.set_theme(theme)
        self.findings_view.set_theme(theme)
        if self._overview is not None:
            self._update_health_card()

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.health_title.setText(tr(lang, "health_title"))
        self.advisor_title.setText(tr(lang, "health_advisor_title"))
        self.deep_scan_btn.setText(tr(lang, "deep_scan_btn"))
        self.size_chart_title.setText(tr(lang, "chart_sheet_size"))
        self.df_chart_title.setText(tr(lang, "chart_data_formula"))
        self.roles_chart_title.setText(tr(lang, "chart_roles"))
        self.top_findings_title.setText(tr(lang, "tab_findings"))
        self.intel_title.setText(tr(lang, "arch_title"))
        self.open_deps_btn.setText(tr(lang, "ov_open_deps"))
        self.findings_view.retranslate(lang)
        if self._overview is not None:
            self.update_overview(self._overview, self._findings, self._intel)

    def _on_advisor_clicked(self, item: QListWidgetItem) -> None:
        rec = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(rec, ImprovementRecommendation) and rec.sheet_name and rec.sheet_name != "Workbook":
            self.finding_activated.emit(rec.sheet_name, rec.coord or "")

    def _update_health_card(self) -> None:
        pal = PALETTES.get(self._theme, PALETTES["light"])
        hs = self._intel.health_score if self._intel else None
        if hs is None:
            self.health_badge.setText("…")
            self.health_badge.setStyleSheet(
                f"font-size: 13pt; font-weight: 700; padding: 3px 10px; border-radius: 6px; "
                f"background: {pal['surface_alt']}; color: {pal['muted']};"
            )
            self.health_status_lbl.setText(tr(self._lang, "stage_discovering"))
            self.health_bars.set_items([])
            self.health_details_lbl.setText("")
            self.advisor_list.clear()
            return

        if hs.overall_score is None:
            self.health_badge.setText(tr(self._lang, "health_withheld"))
            bg, fg = pal["health_mid_bg"], pal["health_mid_fg"]
        else:
            self.health_badge.setText(f"{hs.overall_score:.1f} / 100")
            if hs.overall_score >= 80:
                bg, fg = pal["health_good_bg"], pal["health_good_fg"]
            elif hs.overall_score >= 55:
                bg, fg = pal["health_mid_bg"], pal["health_mid_fg"]
            else:
                bg, fg = pal["health_low_bg"], pal["health_low_fg"]
        self.health_badge.setStyleSheet(
            f"font-size: 13pt; font-weight: 700; padding: 3px 10px; border-radius: 6px; "
            f"background: {bg}; color: {fg};"
        )
        st_lbl = tr(self._lang, f"health_{hs.status}") if hs.status in ("ready", "provisional", "withheld") else hs.status
        self.health_status_lbl.setText(f"{st_lbl} · v{hs.methodology_version}")

        dim_bars: list[tuple[str, float, float, str]] = []
        factor_lines: list[str] = [hs.status_note, hs.disclaimer]
        for dim in hs.dimensions:
            lbl = tr(self._lang, dim.label_key)
            if dim.applicable and dim.score is not None:
                dim_bars.append((lbl, dim.score, 0.0, f"{dim.score:.0f} ({dim.effective_weight:.0%})"))
                if dim.negatives:
                    factor_lines.append(f"• {lbl}: " + "; ".join(dim.negatives[:2]))
                elif dim.positives:
                    factor_lines.append(f"• {lbl}: " + dim.positives[0])
            else:
                dim_bars.append((lbl, 0.0, 0.0, "N/A"))
        self.health_bars.set_items(dim_bars)
        self.health_details_lbl.setText("\n".join(factor_lines))

        self.advisor_list.clear()
        if not hs.recommendations:
            self.advisor_list.addItem(tr(self._lang, "health_advisor_empty"))
        else:
            for rec in hs.recommendations:
                it = QListWidgetItem(
                    f"[{rec.dimension}] {rec.sheet_name}!{rec.location}: {rec.issue} → {rec.suggestion}"
                )
                it.setData(Qt.ItemDataRole.UserRole, rec)
                self.advisor_list.addItem(it)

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
        if intelligence is not None:
            self._intel = intelligence
        lang = self._lang

        self._update_health_card()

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

        # Chart 1: Sheet sizes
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

        # Chart 2: Data vs Formula split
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

        # Architecture & Formula Intelligence summary
        fa = self._intel.formula_analytics if self._intel else None
        gm = self._intel.graph_metrics if self._intel else None
        arch = self._intel.architecture if self._intel else None
        if fa is None or gm is None:
            self.intel_body_lbl.setText(tr(lang, "stage_discovering"))
            self.arch_body_lbl.setText("")
        else:
            top_fns = ", ".join(f"{fn} ({cnt:,})" for fn, cnt in fa.top_functions[:6]) or "None"
            cyc_txt = f"{len(gm.scc_groups)} group(s)" if gm.scc_groups else "0 (DAG)"
            chain_txt = " → ".join(gm.longest_chain_path[:5]) if gm.longest_chain_path else "—"
            self.intel_body_lbl.setText(
                f"Distinct formula patterns: {fa.distinct_patterns:,}  ·  Max nesting depth: {fa.max_nesting_depth} "
                f"(avg {fa.avg_nesting_depth:.1f})  ·  Top functions: {top_fns}\n"
                f"References: {fa.internal_ref_count:,} internal · {fa.cross_sheet_ref_count:,} cross-sheet · "
                f"{fa.external_ref_count:,} external · {fa.dynamic_unresolved_count:,} dynamic/unresolved\n"
                f"Graph: {gm.node_count} sheets · {gm.edge_count} links · Cyclic groups (SCC): {cyc_txt} · "
                f"Longest chain ({gm.longest_chain_length or 0} hops): {chain_txt}"
            )
            if arch is not None:
                fp_str = ", ".join(
                    f"{cat}: {_fmt_bytes(uncomp)}" for cat, _, _, uncomp in arch.footprints_by_category[:4]
                )
                self.arch_body_lbl.setText(
                    f"Candidates: {len(arch.candidates)} · OOXML Uncompressed: {_fmt_bytes(arch.total_uncompressed_bytes)} "
                    f"(Compressed: {_fmt_bytes(arch.total_compressed_bytes)}) [{fp_str}]\n{arch.storage_note}"
                )
            else:
                self.arch_body_lbl.setText("")
