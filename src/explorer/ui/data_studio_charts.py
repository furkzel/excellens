"""Precision Bento native QPainter charts and interactive Entity-Relationship Diagram for Data Studio."""
from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QWidget,
)

from ..relational import InclusionDependencyInfo, RelationalDiscoveryReport, RelationalTableNode
from ..statistics import MultivariateReport, NumericStats
from .dependencies_view import ZoomableGraphView
from .theme import PALETTES


class HistogramBoxWidget(QWidget):
    """Compact histogram + horizontal box-and-whisker overlay for numerical profiling."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = "light"
        self._title = ""
        self._stats: NumericStats | None = None
        self.setMinimumHeight(210)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_data(self, title: str, stats: NumericStats | None) -> None:
        self._title = title
        self._stats = stats
        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = PALETTES.get(self._theme, PALETTES["light"])
        p.fillRect(self.rect(), QColor(pal["surface"]))

        w, h = self.width(), self.height()
        st = self._stats
        if st is None or st.n == 0 or not st.histogram_bins:
            p.setPen(QColor(pal["muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No numeric observations to chart.")
            p.end()
            return

        p.setPen(QColor(pal["ink"]))
        f_title = QFont(self.font())
        f_title.setBold(True)
        p.setFont(f_title)
        p.drawText(QRectF(12, 6, w - 24, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title)

        # Box plot band at top (y=32..64)
        left_m, right_m = 20.0, 20.0
        plot_w = max(40.0, w - left_m - right_m)
        vmin = st.minimum if st.minimum is not None else 0.0
        vmax = st.maximum if st.maximum is not None else 1.0
        span = (vmax - vmin) if vmax > vmin else 1.0

        def _x(val: float) -> float:
            return left_m + ((val - vmin) / span) * plot_w

        if st.q25 is not None and st.q50 is not None and st.q75 is not None:
            bx_y = 46.0
            x_min = _x(vmin)
            x_max = _x(vmax)
            x25 = _x(st.q25)
            x50 = _x(st.q50)
            x75 = _x(st.q75)
            p.setPen(QPen(QColor(pal["muted"]), 1.4))
            p.drawLine(QPointF(x_min, bx_y), QPointF(x25, bx_y))
            p.drawLine(QPointF(x75, bx_y), QPointF(x_max, bx_y))
            p.drawLine(QPointF(x_min, bx_y - 5), QPointF(x_min, bx_y + 5))
            p.drawLine(QPointF(x_max, bx_y - 5), QPointF(x_max, bx_y + 5))
            p.setBrush(QColor(pal["accent_soft"]))
            p.setPen(QPen(QColor(pal["accent"]), 1.5))
            p.drawRoundedRect(QRectF(x25, bx_y - 8, max(3.0, x75 - x25), 16.0), 3, 3)
            p.setPen(QPen(QColor(pal["cyan_ink"]), 2.2))
            p.drawLine(QPointF(x50, bx_y - 8), QPointF(x50, bx_y + 8))

        # Histogram bars (y=74 .. h-28)
        top_y = 74.0
        bot_y = max(top_y + 30.0, h - 28.0)
        bar_h_max = bot_y - top_y
        max_cnt = max((b[2] for b in st.histogram_bins), default=1) or 1
        n_bins = len(st.histogram_bins)
        bw = plot_w / max(1, n_bins)

        p.setPen(QPen(QColor(pal["surface"]), 1.0))
        p.setBrush(QColor(pal["accent"]))
        for idx, (_, _, cnt) in enumerate(st.histogram_bins):
            bh = (cnt / max_cnt) * bar_h_max
            rect = QRectF(left_m + idx * bw + 1.0, bot_y - bh, max(2.0, bw - 2.0), bh)
            p.drawRoundedRect(rect, 2, 2)

        # Axis labels
        f_sm = QFont(self.font())
        f_sm.setPointSize(max(7, f_sm.pointSize() - 1))
        p.setFont(f_sm)
        p.setPen(QColor(pal["muted"]))
        p.drawLine(QPointF(left_m, bot_y), QPointF(left_m + plot_w, bot_y))
        p.drawText(QRectF(left_m, bot_y + 3, 120, 18), Qt.AlignmentFlag.AlignLeft, f"{vmin:g}")
        p.drawText(QRectF(left_m + plot_w - 120, bot_y + 3, 120, 18), Qt.AlignmentFlag.AlignRight, f"{vmax:g}")
        if st.median is not None:
            p.drawText(QRectF(left_m, bot_y + 3, plot_w, 18), Qt.AlignmentFlag.AlignCenter, f"med {st.median:g}")
        p.end()


class BarFrequencyWidget(QWidget):
    """Horizontal bar frequency chart for categorical, temporal, and lexical pattern distributions."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = "light"
        self._title = ""
        self._items: list[tuple[str, int, str]] = []  # (label, count, right_text)
        self.setMinimumHeight(210)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_items(self, title: str, items: list[tuple[str, int, str]]) -> None:
        self._title = title
        self._items = items[:12]
        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = PALETTES.get(self._theme, PALETTES["light"])
        p.fillRect(self.rect(), QColor(pal["surface"]))

        w, h = self.width(), self.height()
        if not self._items:
            p.setPen(QColor(pal["muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No frequency items to display.")
            p.end()
            return

        p.setPen(QColor(pal["ink"]))
        ft = QFont(self.font())
        ft.setBold(True)
        p.setFont(ft)
        p.drawText(QRectF(12, 6, w - 24, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title)

        f_sm = QFont(self.font())
        f_sm.setPointSize(max(7, f_sm.pointSize() - 1))
        p.setFont(f_sm)

        max_c = max((it[1] for it in self._items), default=1) or 1
        y = 34.0
        row_h = max(16.0, min(24.0, (h - 42.0) / max(1, len(self._items))))
        lbl_w = min(145.0, w * 0.34)
        right_w = 82.0
        bar_w = max(30.0, w - lbl_w - right_w - 30.0)

        for lbl, cnt, rtxt in self._items:
            p.setPen(QColor(pal["ink"]))
            disp_l = lbl if len(lbl) <= 22 else (lbl[:19] + "…")
            p.drawText(QRectF(12, y, lbl_w, row_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, disp_l)

            bw = max(2.0, (cnt / max_c) * bar_w)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal["teal"]))
            p.drawRoundedRect(QRectF(16 + lbl_w, y + 3, bw, row_h - 6), 3, 3)

            p.setPen(QColor(pal["muted"]))
            p.drawText(QRectF(w - right_w - 10, y, right_w, row_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, rtxt)
            y += row_h
        p.end()


class CorrelationHeatmapWidget(QWidget):
    """Compact Pearson/Spearman correlation matrix heatmap."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = "light"
        self._cols: tuple[str, ...] = ()
        self._matrix: tuple[tuple[float | None, ...], ...] = ()
        self._mode = "pearson"
        self.setMinimumHeight(210)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_report(self, report: MultivariateReport | None, mode: str = "pearson") -> None:
        self._mode = mode
        if report is None:
            self._cols = ()
            self._matrix = ()
        else:
            self._cols = report.numeric_cols[:8]
            self._matrix = report.spearman_matrix if mode == "spearman" else report.pearson_matrix
        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = PALETTES.get(self._theme, PALETTES["light"])
        p.fillRect(self.rect(), QColor(pal["surface"]))

        k = len(self._cols)
        if k < 2:
            p.setPen(QColor(pal["muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Need >=2 numeric columns for correlation matrix.")
            p.end()
            return

        w, h = self.width(), self.height()
        left_m = 92.0
        top_m = 36.0
        cell_w = max(28.0, (w - left_m - 12.0) / k)
        cell_h = max(20.0, (h - top_m - 12.0) / k)

        f_sm = QFont(self.font())
        f_sm.setPointSize(max(7, f_sm.pointSize() - 1))
        p.setFont(f_sm)

        for i in range(k):
            lbl = self._cols[i][:12]
            p.setPen(QColor(pal["ink"]))
            p.drawText(QRectF(left_m + i * cell_w, 8, cell_w, 22), Qt.AlignmentFlag.AlignCenter, lbl)
            p.drawText(QRectF(6, top_m + i * cell_h, left_m - 10, cell_h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, lbl)
            for j in range(k):
                val = self._matrix[i][j] if (i < len(self._matrix) and j < len(self._matrix[i])) else None
                rect = QRectF(left_m + j * cell_w + 1, top_m + i * cell_h + 1, cell_w - 2, cell_h - 2)
                if val is None:
                    p.fillRect(rect, QColor(pal["surface_alt"]))
                    p.setPen(QColor(pal["muted"]))
                    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "—")
                else:
                    if val >= 0:
                        c = QColor(pal["accent"])
                        c.setAlphaF(min(0.85, 0.12 + abs(val) * 0.7))
                    else:
                        c = QColor(pal["orange"])
                        c.setAlphaF(min(0.85, 0.12 + abs(val) * 0.7))
                    p.fillRect(rect, c)
                    p.setPen(QColor(pal["ink"]))
                    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{val:.2f}")
        p.end()


class ScatterPlotWidget(QWidget):
    """Bounded numeric X/Y scatter plot."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = "light"
        self._title = ""
        self._points: tuple[tuple[float, float], ...] = ()
        self.setMinimumHeight(210)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_points(self, title: str, pts: tuple[tuple[float, float], ...]) -> None:
        self._title = title
        self._points = pts
        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = PALETTES.get(self._theme, PALETTES["light"])
        p.fillRect(self.rect(), QColor(pal["surface"]))

        if len(self._points) < 2:
            p.setPen(QColor(pal["muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Select a numeric pair to view scatter plot.")
            p.end()
            return

        w, h = self.width(), self.height()
        p.setPen(QColor(pal["ink"]))
        ft = QFont(self.font())
        ft.setBold(True)
        p.setFont(ft)
        p.drawText(QRectF(12, 6, w - 24, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title)

        xs = [pt[0] for pt in self._points]
        ys = [pt[1] for pt in self._points]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        dx = (x1 - x0) or 1.0
        dy = (y1 - y0) or 1.0
        lm, rm, tm, bm = 42.0, 16.0, 32.0, 24.0
        pw = max(40.0, w - lm - rm)
        ph = max(40.0, h - tm - bm)

        p.setPen(QPen(QColor(pal["border_strong"]), 1.0))
        p.drawRect(QRectF(lm, tm, pw, ph))

        dot_c = QColor(pal["accent"])
        dot_c.setAlpha(185)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot_c)
        for xv, yv in self._points:
            px = lm + ((xv - x0) / dx) * pw
            py = tm + ph - ((yv - y0) / dy) * ph
            p.drawEllipse(QPointF(px, py), 2.8, 2.8)
        p.end()


class _RelTableCard(QGraphicsRectItem):
    def __init__(self, node: RelationalTableNode, x: float, y: float, w: float, h: float, pal: dict[str, str], on_select: Any) -> None:
        super().__init__(0, 0, w, h)
        self.setPos(x, y)
        self.node = node
        self._on_select = on_select
        self._children_keepalive: list[Any] = []
        self.setBrush(QBrush(QColor(pal["surface"])))
        self.setPen(QPen(QColor(pal["border_strong"]), 1.5))
        self.setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)

        hdr_bar = QGraphicsRectItem(0, 0, w, 28, self)
        hdr_bar.setBrush(QBrush(QColor(pal["node_calc_bg"])))
        hdr_bar.setPen(QPen(Qt.PenStyle.NoPen))
        self._children_keepalive.append(hdr_bar)

        title = QGraphicsTextItem(f"{node.table_id[:26]} ({node.row_count:,}r)", self)
        title.setDefaultTextColor(QColor(pal["node_calc_fg"]))
        f_t = QFont()
        f_t.setBold(True)
        f_t.setPointSize(9)
        title.setFont(f_t)
        title.setPos(8, 3)
        self._children_keepalive.append(title)

        key_cols = {c for k in node.candidate_keys for c in k.columns}
        y_off = 32
        f_col = QFont()
        f_col.setPointSize(8)
        for cname, dtype, role in node.columns[:8]:
            prefix = "🔑 " if cname in key_cols else "· "
            line = f"{prefix}{cname[:18]}  [{dtype}]"
            t_item = QGraphicsTextItem(line, self)
            t_item.setDefaultTextColor(QColor(pal["ink"] if cname in key_cols else pal["muted"]))
            t_item.setFont(f_col)
            t_item.setPos(8, y_off)
            self._children_keepalive.append(t_item)
            y_off += 16
        if len(node.columns) > 8:
            more = QGraphicsTextItem(f"+{len(node.columns) - 8} more columns", self)
            more.setDefaultTextColor(QColor(pal["muted"]))
            more.setFont(f_col)
            more.setPos(8, y_off)
            self._children_keepalive.append(more)

    def mousePressEvent(self, event: Any) -> None:
        self._on_select(self.node.table_id)
        super().mousePressEvent(event)


class RelationalDiagramView(ZoomableGraphView):
    """Interactive entity-relationship canvas for discovered tables, candidate keys, and inclusions."""

    table_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        self._scene = QGraphicsScene()
        self._scene.setItemIndexMethod(QGraphicsScene.ItemIndexMethod.BspTreeIndex)
        super().__init__(self._scene, parent)
        self._theme = "light"
        self._report: RelationalDiscoveryReport | None = None
        self._svg_boxes: list[tuple[float, float, float, float, str, list[str]]] = []
        self._svg_edges: list[tuple[float, float, float, float, str, bool]] = []

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.render_report(self._report)

    def render_report(self, report: RelationalDiscoveryReport | None) -> None:
        self._report = report
        self._scene.clear()
        self._svg_boxes.clear()
        self._svg_edges.clear()
        pal = PALETTES.get(self._theme, PALETTES["light"])
        self._scene.setBackgroundBrush(QBrush(QColor(pal["bg"])))

        if report is None or not report.tables:
            txt = self._scene.addText("Run 'Discover Relations' to inspect tables, keys, and relationships.")
            txt.setDefaultTextColor(QColor(pal["muted"]))
            return

        cols_grid = max(1, min(3, int(math.ceil(math.sqrt(len(report.tables))))))
        card_w = 235.0
        h_gap = 75.0
        v_gap = 45.0
        centers: dict[str, tuple[float, float, float, float]] = {}

        row_y = 24.0
        for row_start in range(0, len(report.tables), cols_grid):
            row_nodes = report.tables[row_start : row_start + cols_grid]
            max_h = 0.0
            for c_i, node in enumerate(row_nodes):
                vis_cols = min(8, len(node.columns)) + (1 if len(node.columns) > 8 else 0)
                card_h = max(84.0, 40.0 + vis_cols * 16.0)
                x = 24.0 + c_i * (card_w + h_gap)
                y = row_y
                card = _RelTableCard(node, x, y, card_w, card_h, pal, self.table_selected.emit)
                self._scene.addItem(card)
                centers[node.table_id] = (x, y, card_w, card_h)
                col_lines = [f"{cn} [{dt}]" for cn, dt, _ in node.columns[:8]]
                self._svg_boxes.append((x, y, card_w, card_h, node.table_id, col_lines))
                max_h = max(max_h, card_h)
            row_y += max_h + v_gap

        pair_counts: dict[tuple[str, str], int] = {}
        active_rels = [r for r in report.inclusions if r.confirmation_status != "dismissed"]
        # Keep all candidates in the table. Draw one ranked link per pair.
        active_rels.sort(key=lambda r: (r.confirmation_status == "confirmed",
                                        r.left_col.casefold() == r.right_col.casefold(),
                                        r.inclusion_ratio, r.matched_distinct), reverse=True)
        pair_set = {(r.left_table, r.right_table) for r in active_rels}
        for rel in active_rels:
            b_l = centers.get(rel.left_table)
            b_r = centers.get(rel.right_table)
            if not b_l or not b_r:
                continue
            key = tuple(sorted((rel.left_table, rel.right_table)))
            occ = pair_counts.get(key, 0)
            if occ:
                continue
            pair_counts[key] = occ + 1
            y_stagger = (22.0 if occ % 2 == 1 else -22.0) if (rel.right_table, rel.left_table) in pair_set or occ > 0 else 0.0

            sx, sy = b_l[0] + b_l[2] / 2, b_l[1] + b_l[3] / 2 + y_stagger * 0.4
            tx, ty = b_r[0] + b_r[2] / 2, b_r[1] + b_r[3] / 2 + y_stagger * 0.4
            # Clip start/end to card border midpoints
            sx = b_l[0] + b_l[2] if tx >= sx else b_l[0]
            tx = b_r[0] if tx >= sx else b_r[0] + b_r[2]

            confirmed = rel.confirmation_status == "confirmed"
            color = QColor(pal["teal"] if confirmed else pal["accent"])
            pen = QPen(color, 2.0 if confirmed else 1.5)
            if not confirmed:
                pen.setStyle(Qt.PenStyle.DashLine)

            path = QPainterPath(QPointF(sx, sy))
            cx = (sx + tx) / 2.0
            cy1 = sy + y_stagger
            cy2 = ty + y_stagger
            path.cubicTo(QPointF(cx, cy1), QPointF(cx, cy2), QPointF(tx, ty))
            e_item = QGraphicsPathItem(path)
            e_item.setPen(pen)
            e_item.setZValue(-1)
            self._scene.addItem(e_item)

            # Arrowhead
            ang = math.atan2(ty - cy2, (tx - cx) or 1.0)
            sz = 7.0
            p1 = QPointF(tx - sz * math.cos(ang - 0.45), ty - sz * math.sin(ang - 0.45))
            p2 = QPointF(tx - sz * math.cos(ang + 0.45), ty - sz * math.sin(ang + 0.45))
            arrow = QGraphicsPolygonItem(QPolygonF([QPointF(tx, ty), p1, p2]))
            arrow.setBrush(QBrush(color))
            arrow.setPen(QPen(Qt.PenStyle.NoPen))
            self._scene.addItem(arrow)

            lbl_txt = f"{rel.left_col} → {rel.right_col} ({rel.cardinality.replace('_', ':')})"
            e_item.setToolTip(lbl_txt)
            self._svg_edges.append((sx, sy, tx, ty, lbl_txt, confirmed))

        self._scene.setSceneRect(self._scene.itemsBoundingRect().adjusted(-24, -24, 24, 24))

    def export_png(self, dest: Path) -> None:
        rect = self._scene.sceneRect()
        w = max(400, min(4096, int(rect.width())))
        h = max(300, min(4096, int(rect.height())))
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        pal = PALETTES.get(self._theme, PALETTES["light"])
        img.fill(QColor(pal["bg"]))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._scene.render(p)
        p.end()
        img.save(str(dest), "PNG")

    def export_svg(self, dest: Path) -> None:
        rect = self._scene.sceneRect()
        w = max(400, int(rect.width()))
        h = max(300, int(rect.height()))
        pal = PALETTES.get(self._theme, PALETTES["light"])
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="{rect.x():.1f} {rect.y():.1f} {w} {h}">',
            f'<rect x="{rect.x():.1f}" y="{rect.y():.1f}" width="{w}" height="{h}" fill="{pal["bg"]}"/>',
        ]
        for sx, sy, tx, ty, lbl, conf in self._svg_edges:
            dash = "" if conf else ' stroke-dasharray="6 4"'
            col = pal["teal"] if conf else pal["accent"]
            parts.append(f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{tx:.1f}" y2="{ty:.1f}" stroke="{col}" stroke-width="1.8"{dash}/>')
            parts.append(f'<text x="{(sx+tx)/2:.1f}" y="{(sy+ty)/2 - 6:.1f}" font-family="Segoe UI, sans-serif" font-size="10" fill="{col}">{html.escape(lbl)}</text>')
        for x, y, bw, bh, title, cols in self._svg_boxes:
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="6" fill="{pal["surface"]}" stroke="{pal["border_strong"]}"/>')
            parts.append(f'<text x="{x+8:.1f}" y="{y+18:.1f}" font-family="Segoe UI, sans-serif" font-size="11" font-weight="700" fill="{pal["ink"]}">{html.escape(title)}</text>')
            for idx, cl in enumerate(cols):
                parts.append(f'<text x="{x+8:.1f}" y="{y+36+idx*15:.1f}" font-family="Segoe UI, sans-serif" font-size="10" fill="{pal["muted"]}">{html.escape(cl)}</text>')
        parts.append("</svg>\n")
        dest.write_text("\n".join(parts), encoding="utf-8")
