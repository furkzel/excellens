"""Sheet-level formula dependency graph (QGraphicsView) and edge table."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHeaderView,
    QLabel,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import DependencyEdge, WorkbookOverview
from .theme import PALETTES


class DependenciesView(QWidget):
    """Native Qt graph visualization and table for static sheet formula references."""

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._edges: list[DependencyEdge] = []
        self._overview: WorkbookOverview | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        banner = QFrame()
        banner.setObjectName("DisclaimerBanner")
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(12, 8, 12, 8)
        self.disclaimer_lbl = QLabel()
        self.disclaimer_lbl.setWordWrap(True)
        b_lay.addWidget(self.disclaimer_lbl)
        lay.addWidget(banner)

        splitter = QSplitter(Qt.Orientation.Vertical)

        self.scene = QGraphicsScene(self)
        self.graph_view = QGraphicsView(self.scene)
        self.graph_view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.graph_view.setMinimumHeight(250)
        splitter.addWidget(self.graph_view)

        self.table = QTableWidget(0, 5)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        splitter.addWidget(self.table)
        splitter.setSizes([340, 220])

        lay.addWidget(splitter, 1)
        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self._render_graph()

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.disclaimer_lbl.setText(tr(lang, "dep_disclaimer"))
        self.table.setHorizontalHeaderLabels([
            tr(lang, "dep_source"),
            tr(lang, "dep_target"),
            tr(lang, "dep_kind"),
            tr(lang, "dep_count"),
            tr(lang, "dep_samples"),
        ])
        self._render_graph()

    def set_dependencies(self, overview: WorkbookOverview, edges: list[DependencyEdge]) -> None:
        self._overview = overview
        self._edges = edges
        self._populate_table()
        self._render_graph()

    def clear(self) -> None:
        self._overview = None
        self._edges = []
        self.scene.clear()
        self.table.setRowCount(0)

    def _populate_table(self) -> None:
        self.table.setRowCount(len(self._edges))
        for r, edge in enumerate(self._edges):
            self.table.setItem(r, 0, QTableWidgetItem(edge.source_sheet))
            self.table.setItem(r, 1, QTableWidgetItem(edge.target_sheet))
            self.table.setItem(r, 2, QTableWidgetItem(edge.edge_kind))
            self.table.setItem(r, 3, QTableWidgetItem(str(edge.ref_count)))
            self.table.setItem(r, 4, QTableWidgetItem(", ".join(edge.sample_refs)))

    def _render_graph(self) -> None:
        self.scene.clear()
        pal = PALETTES.get(self._theme, PALETTES["light"])
        self.scene.setBackgroundBrush(QBrush(QColor(pal["surface"])))

        if not self._edges:
            txt = self.scene.addText(tr(self._lang, "dep_empty"))
            txt.setDefaultTextColor(QColor(pal["muted"]))
            return

        nodes: list[str] = []
        seen: set[str] = set()
        for e in self._edges:
            for name in (e.source_sheet, e.target_sheet):
                if name not in seen:
                    seen.add(name)
                    nodes.append(name)

        # Clean circular/grid placement capped at readable density
        node_w, node_h = 156.0, 42.0
        n = len(nodes)
        radius = max(140.0, 42.0 * n / (2 * math.pi) + 95.0)
        centers: dict[str, tuple[float, float]] = {}
        for idx, name in enumerate(nodes):
            angle = (2 * math.pi * idx / max(1, n)) - math.pi / 2
            cx = radius * 1.35 * math.cos(angle)
            cy = radius * math.sin(angle)
            centers[name] = (cx, cy)

        # Draw directed edges first
        for e in self._edges[:80]:
            sx, sy = centers[e.source_sheet]
            tx, ty = centers[e.target_sheet]
            color_hex = (
                pal["err_fg"] if e.edge_kind == "external_ref"
                else pal["warn_fg"] if e.edge_kind == "unresolved_or_dynamic"
                else pal["accent"]
            )
            pen = QPen(QColor(color_hex), 1.6)
            if e.edge_kind != "formula_ref":
                pen.setStyle(Qt.PenStyle.DashLine)

            path = QPainterPath()
            path.moveTo(sx, sy)
            # Gentle quadratic curve offset so bidirectional edges do not overlap
            mx = (sx + tx) / 2.0 + (ty - sy) * 0.12
            my = (sy + ty) / 2.0 - (tx - sx) * 0.12
            path.quadTo(mx, my, tx, ty)
            item = QGraphicsPathItem(path)
            item.setPen(pen)
            item.setToolTip(f"{e.source_sheet} → {e.target_sheet} ({e.ref_count} refs, {e.edge_kind})")
            self.scene.addItem(item)

        # Draw sheet boxes
        for name, (cx, cy) in centers.items():
            is_special = any(
                e.target_sheet == name and e.edge_kind != "formula_ref"
                for e in self._edges
            )
            bg = QColor(pal["warn_bg"] if is_special else pal["accent_soft"])
            border = QColor(pal["warn_fg"] if is_special else pal["accent"])
            rect = QGraphicsRectItem(cx - node_w / 2, cy - node_h / 2, node_w, node_h)
            rect.setBrush(QBrush(bg))
            rect.setPen(QPen(border, 1.5))
            self.scene.addItem(rect)

            short = name if len(name) <= 19 else name[:17] + "…"
            lbl = QGraphicsTextItem(short)
            lbl.setDefaultTextColor(QColor(pal["ink"]))
            br = lbl.boundingRect()
            lbl.setPos(cx - br.width() / 2, cy - br.height() / 2)
            lbl.setToolTip(name)
            self.scene.addItem(lbl)

        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-30, -30, 30, 30))
