"""Workbook X-Ray spatial visualization workspace and compact collapsible mini-preview."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import RegionInfo
from ..session import cell_coord
from ..xray import XRAY_LAYERS, XRaySheetMap, render_xray_to_svg, tile_color_hex
from .theme import PALETTES


class XRayCanvasWidget(QWidget):
    """Single-widget QPainter sparse-tile X-Ray renderer with zoom, pan, selection, and uninspected hatching."""

    location_clicked = Signal(str, int, int, object)  # sheet_name, row, col, RegionInfo|None
    location_activated = Signal(str, int, int)  # double-click -> open in Explorer

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._map: XRaySheetMap | None = None
        self._layer: str = "occupancy"
        self._theme: str = "light"
        self._show_regions: bool = True
        self._zoom: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._dragging: bool = False
        self._drag_start: QPointF | None = None
        self._selected_cell: tuple[int, int] | None = None
        self._buffer: QImage | None = None
        self._buffer_dirty: bool = True
        self.setMouseTracking(True)
        self.setMinimumHeight(260)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self._buffer_dirty = True
        self.update()

    def set_map(self, xray_map: XRaySheetMap | None) -> None:
        self._map = xray_map
        self._selected_cell = None
        self.reset_view()

    def set_layer(self, layer: str) -> None:
        self._layer = layer
        self._buffer_dirty = True
        self.update()

    def set_show_regions(self, show: bool) -> None:
        self._show_regions = show
        self._buffer_dirty = True
        self.update()

    def release_buffers(self) -> None:
        self._buffer = None
        self._buffer_dirty = True

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._buffer_dirty = True
        self.update()

    def zoom_in(self) -> None:
        self._zoom = min(16.0, self._zoom * 1.25)
        self._buffer_dirty = True
        self.update()

    def zoom_out(self) -> None:
        self._zoom = max(0.35, self._zoom / 1.25)
        self._buffer_dirty = True
        self.update()

    def _plot_rect(self) -> QRectF:
        w = max(100, self.width())
        h = max(100, self.height())
        return QRectF(36.0, 26.0, max(40.0, w - 52.0), max(40.0, h - 46.0))

    def _coord_from_pos(self, pos: QPointF) -> tuple[int, int] | None:
        if self._map is None:
            return None
        pr = self._plot_rect()
        max_r = self._map.display_max_row
        max_c = self._map.display_max_col
        rx = (pos.x() - pr.left() - self._pan_x) / max(1e-6, pr.width() * self._zoom)
        ry = (pos.y() - pr.top() - self._pan_y) / max(1e-6, pr.height() * self._zoom)
        if rx < 0.0 or ry < 0.0 or rx > 1.0 or ry > 1.0:
            return None
        col = max(1, min(max_c, int(rx * max_c) + 1))
        row = max(1, min(max_r, int(ry * max_r) + 1))
        return row, col

    def _region_at(self, row: int, col: int) -> RegionInfo | None:
        if self._map is None:
            return None
        for reg in self._map.regions:
            if reg.first_row <= row <= reg.last_row and reg.first_col <= col <= reg.last_col:
                return reg
        return None

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.18 if delta > 0 else 1.0 / 1.18
        next_z = max(0.35, min(16.0, self._zoom * factor))
        if next_z != self._zoom:
            pos = event.position()
            pr = self._plot_rect()
            ratio = next_z / self._zoom
            self._pan_x = (pos.x() - pr.left()) - ((pos.x() - pr.left()) - self._pan_x) * ratio
            self._pan_y = (pos.y() - pr.top()) - ((pos.y() - pr.top()) - self._pan_y) * ratio
            self._zoom = next_z
            self._buffer_dirty = True
            self.update()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_start = event.position()
            self._press_pos = event.position()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and self._drag_start is not None:
            delta = event.position() - self._drag_start
            self._pan_x += delta.x()
            self._pan_y += delta.y()
            self._drag_start = event.position()
            self._buffer_dirty = True
            self.update()
            return
        if self._map is not None:
            loc = self._coord_from_pos(event.position())
            if loc is not None:
                r, c = loc
                tr_i = (r - 1) // self._map.tile_rows
                tc_i = (c - 1) // self._map.tile_cols
                tile = self._map.tiles.get((tr_i, tc_i))
                reg = self._region_at(r, c)
                tip = f"{self._map.sheet_name}!{cell_coord(r, c)}"
                if tile is not None:
                    tip += f" · Populated: {tile.count:,} · Formulas: {tile.formula_count:,} · Errors: {tile.error_count:,}"
                elif r > self._map.inspected_max_row:
                    tip += " · Uninspected area"
                else:
                    tip += " · Empty (inspected)"
                if reg is not None:
                    tip += f"\nRegion: {reg.name} [{reg.cell_range}]"
                self.setToolTip(tip)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            moved = (event.position() - getattr(self, "_press_pos", event.position())).manhattanLength()
            if moved < 5.0 and self._map is not None and self._map.accessible:
                loc = self._coord_from_pos(event.position())
                if loc is not None:
                    r, c = loc
                    self._selected_cell = loc
                    reg = self._region_at(r, c)
                    self._buffer_dirty = True
                    self.update()
                    self.location_clicked.emit(self._map.sheet_name, r, c, reg)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._map is not None and self._map.accessible:
            loc = self._coord_from_pos(event.position())
            if loc is not None:
                self.location_activated.emit(self._map.sheet_name, loc[0], loc[1])
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._buffer_dirty = True
        super().resizeEvent(event)

    def render_png(self, out_path: Path) -> None:
        img = QImage(self.size(), QImage.Format.Format_ARGB32)
        painter = QPainter(img)
        self._paint_to(painter, self.width(), self.height())
        painter.end()
        img.save(str(out_path), "PNG")

    def _paint_to(self, painter: QPainter, w: int, h: int) -> None:
        pal = PALETTES.get(self._theme, PALETTES["light"])
        painter.fillRect(0, 0, w, h, QColor(pal["bg"]))

        if self._map is None:
            painter.setPen(QColor(pal["muted"]))
            painter.drawText(0, 0, w, h, Qt.AlignmentFlag.AlignCenter, "—")
            return

        if not self._map.accessible:
            painter.setPen(QColor(pal["err_fg"]))
            painter.drawText(
                0, 0, w, h, Qt.AlignmentFlag.AlignCenter,
                f"🔒 {self._map.sheet_name}: {self._map.restriction_reason}",
            )
            return

        pr = self._plot_rect()
        # Axis labels
        painter.setPen(QColor(pal["muted"]))
        painter.drawText(int(pr.left()), 4, int(pr.width()), 18, Qt.AlignmentFlag.AlignLeft, f"Cols 1..{self._map.display_max_col:,}")
        painter.drawText(2, int(pr.top()), 32, 40, Qt.AlignmentFlag.AlignLeft, f"R1\n..\n{self._map.display_max_row:,}")

        # Canvas backdrop
        painter.save()
        painter.setClipRect(pr)
        painter.fillRect(pr, QColor(pal["surface"]))

        max_r = self._map.display_max_row
        max_c = self._map.display_max_col
        sx = (pr.width() * self._zoom) / max(1, max_c)
        sy = (pr.height() * self._zoom) / max(1, max_r)
        ox = pr.left() + self._pan_x
        oy = pr.top() + self._pan_y

        # Hatch uninspected region explicitly (never shown as confirmed empty!)
        if (
            self._map.coverage_status in ("leading_region", "partial", "metadata")
            or self._map.declared_max_row > self._map.inspected_max_row
        ):
            insp_y = oy + self._map.inspected_max_row * sy
            if insp_y < pr.bottom():
                uninsp_rect = QRectF(pr.left(), max(pr.top(), insp_y), pr.width(), pr.bottom() - max(pr.top(), insp_y))
                hatch_brush = QBrush(QColor(pal["border"]), Qt.BrushStyle.BDiagPattern)
                painter.fillRect(uninsp_rect, hatch_brush)

        # Visible tile bounds culling
        vis_c_min = max(1, int((pr.left() - ox) / max(1e-6, sx)) + 1)
        vis_c_max = min(max_c, int((pr.right() - ox) / max(1e-6, sx)) + 2)
        vis_r_min = max(1, int((pr.top() - oy) / max(1e-6, sy)) + 1)
        vis_r_max = min(max_r, int((pr.bottom() - oy) / max(1e-6, sy)) + 2)

        tw = max(2.0, self._map.tile_cols * sx)
        th = max(2.0, self._map.tile_rows * sy)
        color_cache: dict[str, QColor] = {}
        painter.setPen(Qt.PenStyle.NoPen)

        for (tr_i, tc_i), tile in self._map.tiles.items():
            r1 = tr_i * self._map.tile_rows + 1
            c1 = tc_i * self._map.tile_cols + 1
            r2 = r1 + self._map.tile_rows - 1
            c2 = c1 + self._map.tile_cols - 1
            if r2 < vis_r_min or r1 > vis_r_max or c2 < vis_c_min or c1 > vis_c_max:
                continue
            x = ox + (c1 - 1) * sx
            y = oy + (r1 - 1) * sy
            chex = tile_color_hex(self._map, tile, self._layer, self._theme)
            qc = color_cache.get(chex)
            if qc is None:
                qc = QColor(chex)
                color_cache[chex] = qc
            painter.setBrush(qc)
            painter.drawRect(QRectF(x, y, tw, th))

        # Vector overlays
        if self._show_regions or self._layer == "regions":
            for reg in self._map.regions:
                rx = ox + (reg.first_col - 1) * sx
                ry = oy + (reg.first_row - 1) * sy
                rw = max(4.0, (reg.last_col - reg.first_col + 1) * sx)
                rh = max(4.0, (reg.last_row - reg.first_row + 1) * sy)
                col = QColor(pal["manual_badge"]) if reg.is_manual else QColor(pal["accent"] if reg.source == "excel_table" else pal["teal"])
                pen = QPen(col, 1.8)
                if reg.is_manual:
                    pen.setStyle(Qt.PenStyle.DashLine)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(QRectF(rx, ry, rw, rh))

        if self._layer == "merges":
            m_pen = QPen(QColor("#7C3AED"), 1.2)
            m_brush = QBrush(QColor(124, 58, 237, 70))
            painter.setPen(m_pen)
            painter.setBrush(m_brush)
            for r1, c1, r2, c2 in self._map.merges[:500]:
                painter.drawRect(QRectF(ox + (c1 - 1) * sx, oy + (r1 - 1) * sy, max(3.0, (c2 - c1 + 1) * sx), max(3.0, (r2 - r1 + 1) * sy)))

        if self._layer == "pivots":
            painter.setPen(QPen(QColor("#9333EA"), 2.0))
            painter.setBrush(QBrush(QColor(147, 51, 234, 65)))
            for _, r1, c1, r2, c2 in self._map.pivot_bounds:
                painter.drawRect(QRectF(ox + (c1 - 1) * sx, oy + (r1 - 1) * sy, max(6.0, (c2 - c1 + 1) * sx), max(6.0, (r2 - r1 + 1) * sy)))

        if self._layer == "named_ranges":
            painter.setPen(QPen(QColor("#059669"), 1.6))
            painter.setBrush(QBrush(QColor(5, 150, 105, 55)))
            for _, r1, c1, r2, c2 in self._map.named_bounds:
                painter.drawRect(QRectF(ox + (c1 - 1) * sx, oy + (r1 - 1) * sy, max(4.0, (c2 - c1 + 1) * sx), max(4.0, (r2 - r1 + 1) * sy)))

        if self._layer == "objects":
            painter.setPen(QPen(QColor("#D97706"), 1.6))
            painter.setBrush(QBrush(QColor(217, 119, 6, 55)))
            for _, _, r1, c1, r2, c2 in self._map.object_bounds:
                painter.drawRect(QRectF(ox + (c1 - 1) * sx, oy + (r1 - 1) * sy, max(5.0, (c2 - c1 + 1) * sx), max(5.0, (r2 - r1 + 1) * sy)))

        if self._selected_cell is not None:
            sr, sc = self._selected_cell
            painter.setPen(QPen(QColor("#EF4444"), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(ox + (sc - 1) * sx, oy + (sr - 1) * sy, max(5.0, sx), max(5.0, sy)))

        painter.restore()
        painter.setPen(QPen(QColor(pal["border"]), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(pr)

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._buffer is None or self._buffer.size() != self.size() or self._buffer_dirty:
            self._buffer = QImage(self.size(), QImage.Format.Format_ARGB32)
            p = QPainter(self._buffer)
            self._paint_to(p, self.width(), self.height())
            p.end()
            self._buffer_dirty = False
        painter = QPainter(self)
        painter.drawImage(0, 0, self._buffer)


class XRayMiniPreviewWidget(QFrame):
    """Collapsible compact X-Ray preview inside Worksheet Explorer releasing buffers when collapsed."""

    navigate_requested = Signal(str, int, int)

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._map: XRaySheetMap | None = None
        self.setObjectName("Card")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        self.toggle_btn = QPushButton()
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setChecked(False)
        self.toggle_btn.toggled.connect(self._on_toggled)
        self.layer_combo = QComboBox()
        for lid in ("occupancy", "types", "formulas", "regions", "errors"):
            self.layer_combo.addItem(lid, lid)
        self.layer_combo.currentIndexChanged.connect(lambda: self.canvas.set_layer(self.layer_combo.currentData() or "occupancy"))
        self.layer_combo.setVisible(False)
        hdr.addWidget(self.toggle_btn)
        hdr.addStretch(1)
        hdr.addWidget(self.layer_combo)
        lay.addLayout(hdr)

        self.canvas = XRayCanvasWidget()
        self.canvas.setFixedHeight(135)
        self.canvas.setVisible(False)
        self.canvas.location_clicked.connect(lambda sh, r, c, _: self.navigate_requested.emit(sh, r, c))
        lay.addWidget(self.canvas)
        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self.canvas.set_theme(theme)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.toggle_btn.setText(tr(lang, "xray_mini_toggle") + (" ▾" if self.toggle_btn.isChecked() else " ▸"))
        for i in range(self.layer_combo.count()):
            lid = self.layer_combo.itemData(i)
            self.layer_combo.setItemText(i, tr(lang, f"xray_layer_{lid}"))

    def set_map(self, xray_map: XRaySheetMap | None) -> None:
        self._map = xray_map
        if self.toggle_btn.isChecked():
            self.canvas.set_map(xray_map)
        else:
            self.canvas.release_buffers()

    def _on_toggled(self, expanded: bool) -> None:
        self.canvas.setVisible(expanded)
        self.layer_combo.setVisible(expanded)
        self.retranslate(self._lang)
        if expanded:
            self.canvas.set_map(self._map)
        else:
            self.canvas.release_buffers()


class XRayView(QWidget):
    """Dedicated Workspace 3: Workbook X-Ray spatial analysis across 12 layers."""

    open_in_explorer_requested = Signal(str, int, int)
    presentation_toggled = Signal(bool)

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._last_loc: tuple[str, int, int] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        tb = QHBoxLayout()
        tb.setSpacing(6)
        self.layer_lbl = QLabel()
        self.layer_combo = QComboBox()
        for lid in XRAY_LAYERS:
            self.layer_combo.addItem(lid, lid)
        self.layer_combo.currentIndexChanged.connect(self._on_layer_changed)

        self.regions_chk = QCheckBox("Regions")
        self.regions_chk.setChecked(True)
        self.regions_chk.toggled.connect(lambda ch: self.canvas.set_show_regions(ch))

        self.zoom_in_btn = QPushButton("+")
        self.zoom_in_btn.setFixedWidth(30)
        self.zoom_in_btn.clicked.connect(self.canvas_zoom_in)
        self.zoom_out_btn = QPushButton("−")
        self.zoom_out_btn.setFixedWidth(30)
        self.zoom_out_btn.clicked.connect(self.canvas_zoom_out)
        self.fit_btn = QPushButton()
        self.fit_btn.clicked.connect(lambda: self.canvas.reset_view())
        self.pres_btn = QPushButton()
        self.pres_btn.setCheckable(True)
        self.pres_btn.toggled.connect(self.presentation_toggled.emit)
        self.png_btn = QPushButton()
        self.png_btn.clicked.connect(self._export_png)
        self.svg_btn = QPushButton()
        self.svg_btn.clicked.connect(self._export_svg)

        tb.addWidget(self.layer_lbl)
        tb.addWidget(self.layer_combo)
        tb.addWidget(self.regions_chk)
        tb.addStretch(1)
        tb.addWidget(self.zoom_in_btn)
        tb.addWidget(self.zoom_out_btn)
        tb.addWidget(self.fit_btn)
        tb.addWidget(self.pres_btn)
        tb.addWidget(self.png_btn)
        tb.addWidget(self.svg_btn)
        lay.addLayout(tb)

        self.canvas = XRayCanvasWidget()
        self.canvas.location_clicked.connect(self._on_location_clicked)
        self.canvas.location_activated.connect(self.open_in_explorer_requested.emit)
        lay.addWidget(self.canvas, 1)

        footer = QFrame()
        footer.setObjectName("Card")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(10, 6, 10, 6)
        self.sel_lbl = QLabel("—")
        self.sel_lbl.setWordWrap(True)
        self.legend_lbl = QLabel()
        self.legend_lbl.setObjectName("Muted")
        self.open_btn = QPushButton()
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self._on_open_clicked)
        fl.addWidget(self.sel_lbl, 1)
        fl.addWidget(self.legend_lbl)
        fl.addWidget(self.open_btn)
        lay.addWidget(footer)

        self.retranslate(lang)

    def canvas_zoom_in(self) -> None:
        self.canvas.zoom_in()

    def canvas_zoom_out(self) -> None:
        self.canvas.zoom_out()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.canvas.set_theme(theme)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.layer_lbl.setText(tr(lang, "xray_layer_lbl"))
        cur = self.layer_combo.currentData() or "occupancy"
        self.layer_combo.blockSignals(True)
        for i in range(self.layer_combo.count()):
            lid = self.layer_combo.itemData(i)
            self.layer_combo.setItemText(i, tr(lang, f"xray_layer_{lid}"))
            if lid == cur:
                self.layer_combo.setCurrentIndex(i)
        self.layer_combo.blockSignals(False)
        self.fit_btn.setText(tr(lang, "dep_reset"))
        self.pres_btn.setText(tr(lang, "presentation_mode"))
        self.png_btn.setText(tr(lang, "export_png"))
        self.svg_btn.setText(tr(lang, "export_svg"))
        self.open_btn.setText(tr(lang, "xray_open_explorer"))
        self.legend_lbl.setText(tr(lang, "xray_uninspected_legend"))

    def set_xray_map(self, xray_map: XRaySheetMap | None) -> None:
        self._last_loc = None
        self.open_btn.setEnabled(False)
        self.canvas.set_map(xray_map)
        if xray_map is None:
            self.sel_lbl.setText("—")
        else:
            self.sel_lbl.setText(
                f"{xray_map.sheet_name} · Inspected: {xray_map.inspected_max_row:,}r x {xray_map.inspected_max_col:,}c "
                f"· Declared: {xray_map.declared_max_row:,}r x {xray_map.declared_max_col:,}c · Coverage: {xray_map.coverage_status}"
            )

    def _on_layer_changed(self) -> None:
        self.canvas.set_layer(self.layer_combo.currentData() or "occupancy")

    def _on_location_clicked(self, sheet_name: str, row: int, col: int, region: object) -> None:
        self._last_loc = (sheet_name, row, col)
        self.open_btn.setEnabled(True)
        reg_txt = f" · Region: {region.name} [{region.cell_range}]" if isinstance(region, RegionInfo) else ""
        self.sel_lbl.setText(f"Selected: {sheet_name}!{cell_coord(row, col)}{reg_txt}")

    def _on_open_clicked(self) -> None:
        if self._last_loc is not None:
            self.open_in_explorer_requested.emit(*self._last_loc)

    def _export_png(self) -> None:
        if self.canvas._map is None:
            return
        dest, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "export_png"), f"{self.canvas._map.sheet_name}_xray.png", "PNG (*.png)")
        if dest:
            self.canvas.render_png(Path(dest))

    def _export_svg(self) -> None:
        if self.canvas._map is None:
            return
        dest, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "export_svg"), f"{self.canvas._map.sheet_name}_xray.svg", "SVG (*.svg)")
        if dest:
            svg = render_xray_to_svg(self.canvas._map, self.layer_combo.currentData() or "occupancy", self._theme)
            Path(dest).write_text(svg, encoding="utf-8")
