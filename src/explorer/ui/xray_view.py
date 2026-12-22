"""Redesigned Workbook X-Ray spatial anatomy workspace and architectural minimap."""
from __future__ import annotations

from .extract_dialog import save_picture, suggested_path

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n import fmt_int, localize_coverage, localize_region_kind, tr
from ..models import RegionInfo
from ..session import cell_coord, col_letter
from ..xray import (
    XRAY_LAYERS,
    XRaySheetMap,
    XRayTransform,
    compute_xray_transform,
    layer_legend_items,
    region_role_color,
    render_xray_to_svg,
    tile_color_hex,
)
from .icons import make_icon
from .theme import PALETTES


class XRayCanvasWidget(QWidget):
    """QPainter sparse-tile Architecture X-Ray canvas with adaptive rulers, pan/zoom, and selection."""

    location_clicked = Signal(str, int, int, object)  # sheet_name, row, col, RegionInfo|None
    location_activated = Signal(str, int, int)  # double-click -> open in Explorer
    view_changed = Signal(object)  # emits current XRayTransform | None

    def __init__(self, *, minimap: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._minimap = minimap
        self._map: XRaySheetMap | None = None
        self._layer: str = "architecture"
        self._theme: str = "light"
        self._lang: str = "en"
        self._show_regions: bool = True
        self._show_objects: bool = True
        self._show_labels: bool = True
        self._zoom: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._dragging: bool = False
        self._drag_start: QPointF | None = None
        self._press_pos: QPointF | None = None
        self._selected_cell: tuple[int, int] | None = None
        self._selected_region_id: str | None = None
        self._viewport_bounds: tuple[int, int, int, int] | None = None  # r1, r2, c1, c2 for minimap
        self._last_tx: XRayTransform | None = None
        self._buffer: QImage | None = None
        self._buffer_dirty: bool = True
        self.setMouseTracking(True)
        if not minimap:
            self.setMinimumHeight(280)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self._buffer_dirty = True
        self.update()

    def set_lang(self, lang: str) -> None:
        self._lang = lang
        self._buffer_dirty = True
        self.update()

    def set_map(self, xray_map: XRaySheetMap | None) -> None:
        self._map = xray_map
        self._selected_cell = None
        self._selected_region_id = None
        self.reset_view()

    def set_layer(self, layer: str) -> None:
        self._layer = layer if layer in XRAY_LAYERS else "architecture"
        self._buffer_dirty = True
        self.update()

    def set_show_regions(self, show: bool) -> None:
        self._show_regions = show
        self._buffer_dirty = True
        self.update()

    def set_show_objects(self, show: bool) -> None:
        self._show_objects = show
        self._buffer_dirty = True
        self.update()

    def set_show_labels(self, show: bool) -> None:
        self._show_labels = show
        self._buffer_dirty = True
        self.update()

    def set_selected_region(self, region_id: str | None) -> None:
        self._selected_region_id = region_id
        self._buffer_dirty = True
        self.update()

    def set_viewport_bounds(self, bounds: tuple[int, int, int, int] | None, selected: tuple[int, int] | None) -> None:
        self._viewport_bounds = bounds
        self._selected_cell = selected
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
        self._zoom = min(24.0, self._zoom * 1.28)
        self._buffer_dirty = True
        self.update()

    def zoom_out(self) -> None:
        self._zoom = max(0.5, self._zoom / 1.28)
        self._buffer_dirty = True
        self.update()

    def focus_bounds(self, r1: int, c1: int, r2: int, c2: int, region_id: str | None = None) -> None:
        """Center and zoom smoothly to a target cell range without distorting coordinate aspect."""
        if self._map is None:
            return
        self._selected_region_id = region_id
        self._selected_cell = (r1, c1)
        pr = self._plot_rect()
        base_tx = compute_xray_transform(self._map, pr.left(), pr.top(), pr.width(), pr.height())
        rw = max(1, c2 - c1 + 1) * base_tx.sx
        rh = max(1, r2 - r1 + 1) * base_tx.sy
        zoom_x = (pr.width() * 0.72) / max(1e-6, rw)
        zoom_y = (pr.height() * 0.72) / max(1e-6, rh)
        next_z = max(1.0, min(16.0, min(zoom_x, zoom_y)))
        mid_r = (r1 + r2) * 0.5 - 0.5
        mid_c = (c1 + c2) * 0.5 - 0.5
        base_sheet_x = pr.left() + (pr.width() - base_tx.sheet_w) * 0.5
        base_sheet_y = pr.top() + (pr.height() - base_tx.sheet_h) * 0.5
        self._zoom = next_z
        self._pan_x = pr.center().x() - (base_sheet_x + mid_c * base_tx.sx * next_z)
        self._pan_y = pr.center().y() - (base_sheet_y + mid_r * base_tx.sy * next_z)
        self._buffer_dirty = True
        self.update()

    def current_transform(self) -> XRayTransform | None:
        if self._map is None:
            return None
        pr = self._plot_rect()
        return compute_xray_transform(
            self._map,
            pr.left(),
            pr.top(),
            pr.width(),
            pr.height(),
            zoom=self._zoom,
            pan_x=self._pan_x,
            pan_y=self._pan_y,
        )

    def _plot_rect(self) -> QRectF:
        w = max(80, self.width())
        h = max(60, self.height())
        if self._minimap:
            return QRectF(6.0, 6.0, max(40.0, w - 12.0), max(36.0, h - 12.0))
        return QRectF(60.0, 28.0, max(40.0, w - 72.0), max(40.0, h - 40.0))

    def _coord_from_pos(self, pos: QPointF) -> tuple[int, int] | None:
        if self._map is None:
            return None
        pr = self._plot_rect()
        if not pr.contains(pos):
            return None
        tx = self.current_transform()
        if tx is None:
            return None
        return tx.px_to_cell(pos.x(), pos.y())

    def _region_at(self, row: int, col: int) -> RegionInfo | None:
        if self._map is None:
            return None
        matches = [
            reg for reg in self._map.regions
            if reg.first_row <= row <= reg.last_row and reg.first_col <= col <= reg.last_col
        ]
        if not matches:
            return None
        # Prefer smallest enclosing region (e.g., manual or sub-block inside full table)
        return min(matches, key=lambda r: (r.row_count * r.col_count))

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._minimap or self._map is None:
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.2 if delta > 0 else 1.0 / 1.2
        next_z = max(0.5, min(24.0, self._zoom * factor))
        if next_z != self._zoom:
            pos = event.position()
            pr = self._plot_rect()
            tx = self.current_transform()
            if tx is not None:
                ratio = next_z / self._zoom
                base_sheet_x = pr.left() + (pr.width() - (tx.sheet_w / self._zoom)) * 0.5
                base_sheet_y = pr.top() + (pr.height() - (tx.sheet_h / self._zoom)) * 0.5
                rel_x = pos.x() - (base_sheet_x + self._pan_x)
                rel_y = pos.y() - (base_sheet_y + self._pan_y)
                self._pan_x -= rel_x * (ratio - 1.0)
                self._pan_y -= rel_y * (ratio - 1.0)
            self._zoom = next_z
            self._buffer_dirty = True
            self.update()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = not self._minimap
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
        if self._map is not None and self._map.accessible:
            loc = self._coord_from_pos(event.position())
            if loc is not None:
                r, c = loc
                tr_i = (r - 1) // self._map.tile_rows
                tc_i = (c - 1) // self._map.tile_cols
                tile = self._map.tiles.get((tr_i, tc_i))
                reg = self._region_at(r, c)
                tip = f"{self._map.sheet_name}!{cell_coord(r, c)}"
                if tile is not None:
                    tip += (
                        f" · {fmt_int(self._lang, tile.count)} cells"
                        f" · {fmt_int(self._lang, tile.formula_count)} formulas"
                        if self._lang != "tr"
                        else f" · {fmt_int(self._lang, tile.count)} hücre · {fmt_int(self._lang, tile.formula_count)} formül"
                    )
                    if tile.error_count:
                        tip += f" · {tile.error_count} err"
                elif r > self._map.inspected_max_row or c > self._map.inspected_max_col:
                    tip += " · " + ("İncelenmemiş alan" if self._lang == "tr" else "Uninspected area")
                else:
                    tip += " · " + ("Boş (incelendi)" if self._lang == "tr" else "Empty (inspected)")
                if reg is not None:
                    tip += f"\n{localize_region_kind(self._lang, reg.region_kind)}: {reg.name} [{reg.cell_range}]"
                self.setToolTip(tip)
            else:
                self.setToolTip("")
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            moved = (event.position() - (self._press_pos or event.position())).manhattanLength()
            if moved < 5.0 and self._map is not None and self._map.accessible:
                loc = self._coord_from_pos(event.position())
                if loc is not None:
                    r, c = loc
                    self._selected_cell = loc
                    reg = self._region_at(r, c)
                    self._selected_region_id = reg.region_id if reg else None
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

    def render_png(self, out_path: Path, *, full_sheet: bool = False) -> None:
        w = min(2400, max(1200, self.width())) if full_sheet else min(2400, max(600, self.width()))
        h = min(1600, max(820, self.height())) if full_sheet else min(1600, max(400, self.height()))
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if full_sheet:
            saved = (self._zoom, self._pan_x, self._pan_y)
            self._zoom, self._pan_x, self._pan_y = 1.0, 0.0, 0.0
            try:
                self._paint_export_frame(painter, w, h, scope_full=True)
            finally:
                self._zoom, self._pan_x, self._pan_y = saved
        else:
            self._paint_export_frame(painter, w, h, scope_full=False)
        painter.end()
        img.save(str(out_path), "PNG")

    def _paint_export_frame(self, painter: QPainter, w: int, h: int, *, scope_full: bool) -> None:
        pal = PALETTES.get(self._theme, PALETTES["light"])
        painter.fillRect(0, 0, w, h, QColor(pal["bg"]))
        if self._map is None:
            return
        scope_lbl = ("Tam Sayfa" if scope_full else "Görünür Alan") if self._lang == "tr" else ("Full Sheet" if scope_full else "Visible Viewport")
        layer_lbl = tr(self._lang, f"xray_layer_{self._layer}")
        painter.setPen(QColor(pal["ink"]))
        painter.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
        painter.drawText(60, 24, f"ExcelLens X-Ray — {self._map.sheet_name} ({layer_lbl} · {scope_lbl})")
        painter.setPen(QColor(pal["muted"]))
        painter.setFont(QFont("Segoe UI", 9))
        cov_txt = localize_coverage(self._lang, self._map.coverage_status)
        painter.drawText(
            60,
            42,
            f"{self._map.inspected_max_row:,}r × {self._map.inspected_max_col:,}c / {self._map.declared_max_row:,}r × {self._map.declared_max_col:,}c · {cov_txt}",
        )
        pr = QRectF(60.0, 62.0, max(100.0, w - 88.0), max(100.0, h - 108.0))
        self._paint_plot_area(painter, pr)

        # Draw legend strip along bottom
        lx = 60.0
        ly = float(h - 18)
        painter.setFont(QFont("Segoe UI", 8))
        for swatch, lbl in layer_legend_items(self._theme, self._layer, self._lang)[:6]:
            painter.fillRect(QRectF(lx, ly - 9, 10, 10), QColor(swatch))
            painter.setPen(QColor(pal["muted"]))
            painter.drawText(QPointF(lx + 14, ly), lbl)
            lx += 18 + QFontMetricsF(painter.font()).horizontalAdvance(lbl) + 14
            if lx > w - 120:
                break

    def _paint_to(self, painter: QPainter, w: int, h: int) -> None:
        pal = PALETTES.get(self._theme, PALETTES["light"])
        painter.fillRect(0, 0, w, h, QColor(pal["bg"]))

        if self._map is None:
            painter.setPen(QColor(pal["muted"]))
            painter.drawText(0, 0, w, h, Qt.AlignmentFlag.AlignCenter, "—")
            self._last_tx = None
            return

        if not self._map.accessible:
            painter.setPen(QColor(pal["err_fg"]))
            painter.drawText(
                0, 0, w, h, Qt.AlignmentFlag.AlignCenter,
                f"🔒 {self._map.sheet_name}: {self._map.restriction_reason}",
            )
            self._last_tx = None
            return

        pr = self._plot_rect()
        tx = self._paint_plot_area(painter, pr)
        self._last_tx = tx

    def _paint_plot_area(self, painter: QPainter, pr: QRectF) -> XRayTransform:
        assert self._map is not None
        pal = PALETTES.get(self._theme, PALETTES["light"])
        tx = compute_xray_transform(
            self._map,
            pr.left(),
            pr.top(),
            pr.width(),
            pr.height(),
            zoom=self._zoom,
            pan_x=self._pan_x,
            pan_y=self._pan_y,
        )

        # Rulers (full canvas only, skipped on tiny minimap)
        if not self._minimap:
            painter.setFont(QFont("Cascadia Mono", 8))
            fm = QFontMetricsF(painter.font())
            painter.setPen(QColor(pal["muted"]))

            # Column letter ruler above plot
            c_step = max(1, math.ceil(self._map.display_max_col / max(4, int(tx.sheet_w / 56))))
            last_lbl_right = -1e9
            for c in range(1, self._map.display_max_col + 1, c_step):
                cx, _, cw, _ = tx.cell_to_px(1, c)
                mid_x = cx + min(cw, 48.0) * 0.5
                lbl = col_letter(c)
                tw = fm.horizontalAdvance(lbl) + 8.0
                if pr.left() <= mid_x <= pr.right() and mid_x - tw * 0.5 > last_lbl_right:
                    painter.drawText(
                        QRectF(mid_x - tw * 0.5, pr.top() - 22.0, tw, 18.0),
                        Qt.AlignmentFlag.AlignCenter,
                        lbl,
                    )
                    last_lbl_right = mid_x + tw * 0.5

            # Row number ruler to left of plot
            r_step = max(1, math.ceil(self._map.display_max_row / max(4, int(tx.sheet_h / 34))))
            last_lbl_bottom = -1e9
            row_ticks = list(range(1, self._map.display_max_row + 1, r_step))
            if row_ticks and row_ticks[-1] != self._map.display_max_row:
                row_ticks.append(self._map.display_max_row)
            for r in row_ticks:
                _, cy, _, _ = tx.cell_to_px(r, 1)
                if pr.top() - 4 <= cy <= pr.bottom() - 8 and cy > last_lbl_bottom + 14.0:
                    painter.drawText(
                        QRectF(2.0, cy - 2.0, pr.left() - 8.0, 16.0),
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        f"{r:,}",
                    )
                    last_lbl_bottom = cy + 12.0

        # Plot interior
        painter.save()
        painter.setClipRect(pr)
        painter.fillRect(pr, QColor(pal["bg"]))

        sheet_rect = QRectF(tx.origin_x, tx.origin_y, tx.sheet_w, tx.sheet_h)
        painter.fillRect(sheet_rect, QColor(pal["surface"]))

        # Explicitly hatch uninspected area (rows > inspected_max_row or cols > inspected_max_col)
        uninsp_partial = self._map.coverage_status in ("leading_region", "partial", "metadata")
        if (uninsp_partial or self._map.declared_max_row > self._map.inspected_max_row) and self._map.inspected_max_row < self._map.display_max_row:
            insp_y = tx.origin_y + self._map.inspected_max_row * tx.sy
            if insp_y < sheet_rect.bottom():
                uninsp_rect = QRectF(
                    sheet_rect.left(),
                    max(sheet_rect.top(), insp_y),
                    sheet_rect.width(),
                    sheet_rect.bottom() - max(sheet_rect.top(), insp_y),
                )
                painter.fillRect(uninsp_rect, QBrush(QColor(pal["xray_uninspected"]), Qt.BrushStyle.BDiagPattern))
        if (uninsp_partial or self._map.declared_max_col > self._map.inspected_max_col) and self._map.inspected_max_col < self._map.display_max_col:
            insp_x = tx.origin_x + self._map.inspected_max_col * tx.sx
            if insp_x < sheet_rect.right():
                uninsp_r = QRectF(
                    max(sheet_rect.left(), insp_x),
                    sheet_rect.top(),
                    sheet_rect.right() - max(sheet_rect.left(), insp_x),
                    sheet_rect.height(),
                )
                painter.fillRect(uninsp_r, QBrush(QColor(pal["xray_uninspected"]), Qt.BrushStyle.BDiagPattern))

        # Viewport coordinate window for spatial culling
        vis_c_min = max(1, int((pr.left() - tx.origin_x) / max(1e-6, tx.sx)) + 1)
        vis_c_max = min(tx.max_col, int((pr.right() - tx.origin_x) / max(1e-6, tx.sx)) + 2)
        vis_r_min = max(1, int((pr.top() - tx.origin_y) / max(1e-6, tx.sy)) + 1)
        vis_r_max = min(tx.max_row, int((pr.bottom() - tx.origin_y) / max(1e-6, tx.sy)) + 2)

        def _in_view(r1: int, c1: int, r2: int, c2: int) -> bool:
            return not (r2 < vis_r_min or r1 > vis_r_max or c2 < vis_c_min or c1 > vis_c_max)

        # Soft region role fills & header accents in architecture / regions modes
        if (self._layer in ("architecture", "regions") or self._minimap) and self._show_regions:
            for reg in self._map.regions:
                if not _in_view(reg.first_row, reg.first_col, reg.last_row, reg.last_col):
                    continue
                rx, ry, rw, rh = tx.rect_to_px(reg.first_row, reg.first_col, reg.last_row, reg.last_col)
                rcol = QColor(region_role_color(pal, reg))
                fill_c = QColor(rcol)
                fill_c.setAlpha(28 if self._theme == "light" else 42)
                painter.fillRect(QRectF(rx, ry, rw, rh), fill_c)
                if reg.header_row is not None and reg.header_row >= reg.first_row:
                    hx, hy, hw, hh = tx.rect_to_px(reg.header_row, reg.first_col, reg.header_row, reg.last_col)
                    hh = min(max(3.0, hh), rh * 0.28)
                    hdr_c = QColor(pal["teal"])
                    hdr_c.setAlpha(70)
                    painter.fillRect(QRectF(hx, hy, hw, hh), hdr_c)

        color_cache: dict[str, QColor] = {}
        painter.setPen(Qt.PenStyle.NoPen)
        eff_layer = "architecture" if self._minimap else self._layer
        alpha_val = 205 if eff_layer == "architecture" else 230

        for (tr_i, tc_i), tile in self._map.tiles.items():
            r1 = tr_i * self._map.tile_rows + 1
            c1 = tc_i * self._map.tile_cols + 1
            r2 = min(tx.max_row, r1 + self._map.tile_rows - 1)
            c2 = min(tx.max_col, c1 + self._map.tile_cols - 1)
            if r2 < vis_r_min or r1 > vis_r_max or c2 < vis_c_min or c1 > vis_c_max:
                continue
            x, y, tw, th = tx.rect_to_px(r1, c1, r2, c2)
            chex = tile_color_hex(self._map, tile, eff_layer, self._theme)
            qc = color_cache.get(chex)
            if qc is None:
                qc = QColor(chex)
                qc.setAlpha(alpha_val)
                color_cache[chex] = qc
            painter.setBrush(qc)
            painter.drawRect(QRectF(x, y, tw, th))

        # Subtle cell gridlines only when zoomed in meaningfully
        if not self._minimap and tx.sx >= 16.0 and tx.sy >= 12.0:
            grid_pen = QPen(QColor(pal["border"]), 0.7)
            painter.setPen(grid_pen)
            for c in range(vis_c_min, min(vis_c_max + 1, tx.max_col + 2)):
                gx = tx.origin_x + (c - 1) * tx.sx
                painter.drawLine(QPointF(gx, pr.top()), QPointF(gx, pr.bottom()))
            for r in range(vis_r_min, min(vis_r_max + 1, tx.max_row + 2)):
                gy = tx.origin_y + (r - 1) * tx.sy
                painter.drawLine(QPointF(pr.left(), gy), QPointF(pr.right(), gy))

        # Region boundaries + collision-free labels
        if (self._show_regions or eff_layer == "regions") and not (eff_layer in ("merges", "pivots", "named_ranges", "objects") and not self._show_regions):
            placed_rects: list[QRectF] = []
            lbl_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
            fm_lbl = QFontMetricsF(lbl_font)
            for reg in self._map.regions:
                if not _in_view(reg.first_row, reg.first_col, reg.last_row, reg.last_col):
                    continue
                rx, ry, rw, rh = tx.rect_to_px(reg.first_row, reg.first_col, reg.last_row, reg.last_col)
                rcol = QColor(region_role_color(pal, reg))
                is_sel = reg.region_id == self._selected_region_id
                pen = QPen(QColor(pal["accent"]) if is_sel else rcol, 2.6 if is_sel else (1.7 if not self._minimap else 1.2))
                if reg.is_manual:
                    pen.setStyle(Qt.PenStyle.DotLine)
                elif reg.source != "excel_table":
                    pen.setStyle(Qt.PenStyle.DashLine)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(QRectF(rx, ry, rw, rh))

                if not self._minimap and self._show_labels and rw >= 54.0 and rh >= 20.0:
                    lbl = f"≈ {reg.cell_range}" if reg.source == "detected_block" else f"{reg.name} [{reg.cell_range}]"
                    if fm_lbl.horizontalAdvance(lbl) > rw - 10.0:
                        lbl = reg.name
                    tw_txt = min(rw - 8.0, fm_lbl.horizontalAdvance(lbl) + 12.0)
                    if tw_txt >= 36.0:
                        pill = QRectF(rx + 4.0, ry + 4.0, tw_txt, 18.0)
                        if not any(pill.intersects(existing) for existing in placed_rects):
                            placed_rects.append(pill)
                            bg_pill = QColor(pal["surface"])
                            bg_pill.setAlpha(232)
                            painter.setPen(QPen(rcol, 1.0))
                            painter.setBrush(bg_pill)
                            painter.drawRoundedRect(pill, 4.0, 4.0)
                            painter.setPen(QColor(pal["ink"]))
                            painter.setFont(lbl_font)
                            elided = fm_lbl.elidedText(lbl, Qt.TextElideMode.ElideRight, tw_txt - 10.0)
                            painter.drawText(pill.adjusted(5.0, 0.0, -5.0, 0.0), Qt.AlignmentFlag.AlignVCenter, elided)

        # Overlays (Pivots, Objects, Merges, Named Ranges)
        if self._show_objects or eff_layer in ("pivots", "objects"):
            if eff_layer in ("architecture", "pivots"):
                pv_c = QColor(pal["xray_pivot"])
                pv_fill = QColor(pv_c)
                pv_fill.setAlpha(42)
                painter.setPen(QPen(pv_c, 1.8))
                painter.setBrush(pv_fill)
                for _, r1, c1, r2, c2 in self._map.pivot_bounds:
                    if not _in_view(r1, c1, r2, c2):
                        continue
                    rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
                    painter.drawRect(QRectF(rx, ry, rw, rh))

            if eff_layer in ("architecture", "objects"):
                ob_c = QColor(pal["orange"])
                ob_fill = QColor(ob_c)
                ob_fill.setAlpha(38)
                painter.setPen(QPen(ob_c, 1.5))
                painter.setBrush(ob_fill)
                for _, _, r1, c1, r2, c2 in self._map.object_bounds:
                    if not _in_view(r1, c1, r2, c2):
                        continue
                    rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
                    painter.drawRect(QRectF(rx, ry, rw, rh))

        if eff_layer == "merges":
            m_c = QColor(pal["lavender"])
            m_fill = QColor(m_c)
            m_fill.setAlpha(60)
            painter.setPen(QPen(m_c, 1.2))
            painter.setBrush(m_fill)
            drawn_merges = 0
            for r1, c1, r2, c2 in self._map.merges:
                if not _in_view(r1, c1, r2, c2):
                    continue
                rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
                painter.drawRect(QRectF(rx, ry, rw, rh))
                drawn_merges += 1
                if drawn_merges >= 1500:
                    break

        if eff_layer == "named_ranges":
            n_c = QColor(pal["teal"])
            n_fill = QColor(n_c)
            n_fill.setAlpha(48)
            painter.setPen(QPen(n_c, 1.5))
            painter.setBrush(n_fill)
            for _, r1, c1, r2, c2 in self._map.named_bounds:
                if not _in_view(r1, c1, r2, c2):
                    continue
                rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
                painter.drawRect(QRectF(rx, ry, rw, rh))

        # Active Explorer viewport rectangle (in minimap mode)
        if self._minimap and self._viewport_bounds is not None:
            vr1, vr2, vc1, vc2 = self._viewport_bounds
            vx, vy, vw, vh = tx.rect_to_px(vr1, vc1, vr2, vc2)
            vp_fill = QColor(pal["accent"])
            vp_fill.setAlpha(32)
            painter.setPen(QPen(QColor(pal["accent"]), 1.6))
            painter.setBrush(vp_fill)
            painter.drawRect(QRectF(vx, vy, vw, vh))

        # Selected cell highlight
        if self._selected_cell is not None:
            sr, sc = self._selected_cell
            cx, cy, cw, ch = tx.rect_to_px(sr, sc, sr, sc)
            painter.setPen(QPen(QColor(pal["err_fg"]), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(cx, cy, max(6.0, cw), max(6.0, ch)))

        # Crisp sheet boundary
        painter.setPen(QPen(QColor(pal["border_strong"]), 1.1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(sheet_rect)
        painter.restore()
        return tx

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._buffer is None or self._buffer.size() != self.size() or self._buffer_dirty:
            self._buffer = QImage(self.size(), QImage.Format.Format_ARGB32)
            p = QPainter(self._buffer)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            self._paint_to(p, self.width(), self.height())
            p.end()
            self._buffer_dirty = False
            self.view_changed.emit(self._last_tx)
        painter = QPainter(self)
        painter.drawImage(0, 0, self._buffer)


class XRayMiniPreviewWidget(QFrame):
    """Collapsible compact architectural minimap synced with Explorer viewport & selection."""

    navigate_requested = Signal(str, int, int)

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._map: XRaySheetMap | None = None
        self.setObjectName("Card")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.toggle_btn = QPushButton()
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setChecked(False)
        self.toggle_btn.setMinimumWidth(185)
        self.toggle_btn.toggled.connect(self._on_toggled)
        self.summary_lbl = QLabel("")
        self.summary_lbl.setObjectName("Muted")
        hdr.addWidget(self.toggle_btn)
        hdr.addWidget(self.summary_lbl, 1)
        lay.addLayout(hdr)

        self.canvas = XRayCanvasWidget(minimap=True)
        self.canvas.setFixedHeight(138)
        self.canvas.setVisible(False)
        self.canvas.location_clicked.connect(lambda sh, r, c, _: self.navigate_requested.emit(sh, r, c))
        lay.addWidget(self.canvas)
        self.retranslate(lang)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.canvas.set_theme(theme)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.canvas.set_lang(lang)
        self.toggle_btn.setText(tr(lang, "xray_mini_toggle") + (" ▾" if self.toggle_btn.isChecked() else " ▸"))
        self._refresh_summary()

    def set_map(self, xray_map: XRaySheetMap | None) -> None:
        self._map = xray_map
        self._refresh_summary()
        if self.toggle_btn.isChecked():
            self.canvas.set_map(xray_map)
        else:
            self.canvas.release_buffers()

    def set_viewport(self, bounds: tuple[int, int, int, int] | None, selected: tuple[int, int] | None) -> None:
        self.canvas.set_viewport_bounds(bounds, selected)

    def _refresh_summary(self) -> None:
        if self._map is None:
            self.summary_lbl.setText("")
            return
        if not self._map.accessible:
            self.summary_lbl.setText(self._map.restriction_reason)
            return
        cov = localize_coverage(self._lang, self._map.coverage_status)
        if self._lang == "tr":
            self.summary_lbl.setText(
                f"{len(self._map.regions)} bölge · {fmt_int(self._lang, self._map.total_formulas)} formül · {cov}"
            )
        else:
            self.summary_lbl.setText(
                f"{len(self._map.regions)} region(s) · {fmt_int(self._lang, self._map.total_formulas)} formulas · {cov}"
            )

    def _on_toggled(self, expanded: bool) -> None:
        self.canvas.setVisible(expanded)
        self.retranslate(self._lang)
        if expanded:
            self.canvas.set_map(self._map)
        else:
            self.canvas.release_buffers()


class XRayView(QWidget):
    """Dedicated Workspace 3: Automatic Architecture X-Ray + Optional Layers + Structure Sidecar."""

    open_in_explorer_requested = Signal(str, int, int)
    presentation_toggled = Signal(bool)

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._current_layer: str = "architecture"
        self._last_loc: tuple[str, int, int] | None = None
        self._last_reg: RegionInfo | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        # Compact Precision Toolbar
        tb = QHBoxLayout()
        tb.setSpacing(6)

        self.layers_btn = QToolButton()
        self.layers_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.layers_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.layers_menu = QMenu(self.layers_btn)
        self.layers_btn.setMenu(self.layers_menu)

        self.zoom_out_btn = QPushButton()
        self.zoom_out_btn.setFixedWidth(32)
        self.zoom_out_btn.clicked.connect(self.canvas_zoom_out)
        self.zoom_in_btn = QPushButton()
        self.zoom_in_btn.setFixedWidth(32)
        self.zoom_in_btn.clicked.connect(self.canvas_zoom_in)
        self.fit_btn = QPushButton()
        self.fit_btn.clicked.connect(lambda: self.canvas.reset_view())
        self.focus_btn = QPushButton()
        self.focus_btn.setEnabled(False)
        self.focus_btn.clicked.connect(self._on_focus_region)

        self.axis_badge = QLabel("")
        self.axis_badge.setObjectName("BadgePill")
        self.axis_badge.setVisible(False)

        self.side_toggle_btn = QPushButton()
        self.side_toggle_btn.setCheckable(True)
        self.side_toggle_btn.setChecked(True)
        self.side_toggle_btn.toggled.connect(lambda vis: self.side_card.setVisible(vis))

        self.pres_btn = QPushButton()
        self.pres_btn.setCheckable(True)
        self.pres_btn.toggled.connect(self.presentation_toggled.emit)

        self.export_btn = QToolButton()
        self.export_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.export_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.export_menu = QMenu(self.export_btn)
        self.export_btn.setMenu(self.export_menu)

        tb.addWidget(self.layers_btn)
        tb.addWidget(self.axis_badge)
        tb.addStretch(1)
        tb.addWidget(self.zoom_out_btn)
        tb.addWidget(self.zoom_in_btn)
        tb.addWidget(self.fit_btn)
        tb.addWidget(self.focus_btn)
        tb.addWidget(self.side_toggle_btn)
        tb.addWidget(self.pres_btn)
        tb.addWidget(self.export_btn)
        lay.addLayout(tb)

        # Canvas + Restrained Legend & Regions Sidecar
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.canvas = XRayCanvasWidget()
        self.canvas.location_clicked.connect(self._on_location_clicked)
        self.canvas.location_activated.connect(self.open_in_explorer_requested.emit)
        self.canvas.view_changed.connect(self._on_view_changed)
        splitter.addWidget(self.canvas)

        self.side_card = QFrame()
        self.side_card.setObjectName("Card")
        self.side_card.setMinimumWidth(210)
        self.side_card.setMaximumWidth(270)
        sc = QVBoxLayout(self.side_card)
        sc.setContentsMargins(10, 10, 10, 10)
        sc.setSpacing(6)

        self.side_title = QLabel()
        self.side_title.setObjectName("KpiLabel")
        self.legend_list = QVBoxLayout()
        self.legend_list.setSpacing(4)
        self.legend_host = QWidget()
        self.legend_host.setLayout(self.legend_list)

        self.hatch_note_lbl = QLabel()
        self.hatch_note_lbl.setObjectName("Muted")
        self.hatch_note_lbl.setWordWrap(True)

        self.regions_hdr = QLabel()
        self.regions_hdr.setObjectName("KpiLabel")
        self.regions_list = QListWidget()
        self.regions_list.itemClicked.connect(self._on_region_item_clicked)
        self.regions_list.itemDoubleClicked.connect(self._on_region_item_double_clicked)

        sc.addWidget(self.side_title)
        sc.addWidget(self.legend_host)
        sc.addWidget(self.hatch_note_lbl)
        sc.addSpacing(4)
        sc.addWidget(self.regions_hdr)
        sc.addWidget(self.regions_list, 1)

        splitter.addWidget(self.side_card)
        splitter.setSizes([860, 230])
        lay.addWidget(splitter, 1)

        # Clean Footer Strip
        footer = QFrame()
        footer.setObjectName("Card")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(12, 6, 12, 6)
        self.sel_lbl = QLabel("—")
        self.sel_lbl.setWordWrap(True)
        self.open_btn = QPushButton()
        self.open_btn.setObjectName("PrimaryBtn")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self._on_open_clicked)
        fl.addWidget(self.sel_lbl, 1)
        fl.addWidget(self.open_btn)
        lay.addWidget(footer)

        self._build_menus()
        self.retranslate(lang)
        self._apply_icons()

    def _build_menus(self) -> None:
        self.layers_menu.clear()
        self._layer_group = QActionGroup(self)
        self._layer_group.setExclusive(True)
        self._layer_actions: dict[str, QAction] = {}

        groups: list[tuple[str | None, tuple[str, ...]]] = [
            (None, ("architecture",)),
            ("Structure", ("occupancy", "regions", "types", "styles")),
            ("Formulas", ("formulas", "families")),
            ("Risks & Coverage", ("errors", "coverage")),
            ("Objects", ("merges", "pivots", "named_ranges", "objects")),
        ]
        for grp_name, lids in groups:
            if grp_name:
                self.layers_menu.addSeparator()
            for lid in lids:
                act = QAction(tr(self._lang, f"xray_layer_{lid}"), self)
                act.setCheckable(True)
                act.setChecked(lid == self._current_layer)
                act.triggered.connect(lambda _chk, l=lid: self._select_layer(l))
                self._layer_group.addAction(act)
                self._layer_actions[lid] = act
                self.layers_menu.addAction(act)

        self.layers_menu.addSeparator()
        self.act_ov_regions = QAction(tr(self._lang, "xray_overlay_regions"), self)
        self.act_ov_regions.setCheckable(True)
        self.act_ov_regions.setChecked(True)
        self.act_ov_regions.toggled.connect(self.canvas.set_show_regions)
        self.act_ov_objects = QAction(tr(self._lang, "xray_overlay_objects"), self)
        self.act_ov_objects.setCheckable(True)
        self.act_ov_objects.setChecked(True)
        self.act_ov_objects.toggled.connect(self.canvas.set_show_objects)
        self.act_ov_labels = QAction(tr(self._lang, "xray_overlay_labels"), self)
        self.act_ov_labels.setCheckable(True)
        self.act_ov_labels.setChecked(True)
        self.act_ov_labels.toggled.connect(self.canvas.set_show_labels)
        self.layers_menu.addAction(self.act_ov_regions)
        self.layers_menu.addAction(self.act_ov_objects)
        self.layers_menu.addAction(self.act_ov_labels)

        self.layers_menu.addSeparator()
        self.act_reset_layer = QAction(tr(self._lang, "xray_reset_default"), self)
        self.act_reset_layer.triggered.connect(self._reset_to_architecture)
        self.layers_menu.addAction(self.act_reset_layer)

        self.export_menu.clear()
        self.act_exp_png_vis = QAction(tr(self._lang, "export_png"), self)
        self.act_exp_png_vis.triggered.connect(lambda: self._export_png(full_sheet=False))
        self.act_exp_png_full = QAction(tr(self._lang, "export_png_full"), self)
        self.act_exp_png_full.triggered.connect(lambda: self._export_png(full_sheet=True))
        self.act_exp_svg = QAction(tr(self._lang, "export_svg"), self)
        self.act_exp_svg.triggered.connect(self._export_svg)
        self.export_menu.addAction(self.act_exp_png_vis)
        self.export_menu.addAction(self.act_exp_png_full)
        self.export_menu.addAction(self.act_exp_svg)

    def _apply_icons(self) -> None:
        pal = PALETTES.get(self._theme, PALETTES["light"])
        ic_fg = pal["ink"]
        self.layers_btn.setIcon(make_icon("layers", pal["accent"]))
        self.zoom_in_btn.setIcon(make_icon("zoom_in", ic_fg))
        self.zoom_out_btn.setIcon(make_icon("zoom_out", ic_fg))
        self.fit_btn.setIcon(make_icon("fit", ic_fg))
        self.export_btn.setIcon(make_icon("export", ic_fg))

    def canvas_zoom_in(self) -> None:
        self.canvas.zoom_in()

    def canvas_zoom_out(self) -> None:
        self.canvas.zoom_out()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.canvas.set_theme(theme)
        self._apply_icons()
        self._rebuild_legend()

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.canvas.set_lang(lang)
        cur_name = tr(lang, f"xray_layer_{self._current_layer}")
        self.layers_btn.setText(f"{tr(lang, 'xray_layer_lbl')}: {cur_name} ▾")
        for lid, act in self._layer_actions.items():
            act.setText(tr(lang, f"xray_layer_{lid}"))
        self.act_ov_regions.setText(tr(lang, "xray_overlay_regions"))
        self.act_ov_objects.setText(tr(lang, "xray_overlay_objects"))
        self.act_ov_labels.setText(tr(lang, "xray_overlay_labels"))
        self.act_reset_layer.setText(tr(lang, "xray_reset_default"))
        self.act_exp_png_vis.setText(tr(lang, "export_png"))
        self.act_exp_png_full.setText(tr(lang, "export_png_full"))
        self.act_exp_svg.setText(tr(lang, "export_svg"))

        self.fit_btn.setText(tr(lang, "dep_fit"))
        self.focus_btn.setText(tr(lang, "xray_focus_region"))
        self.side_toggle_btn.setText(tr(lang, "xray_side_toggle"))
        self.pres_btn.setText(tr(lang, "presentation_mode"))
        self.export_btn.setText(("Dışa Aktar" if lang == "tr" else "Export") + " ▾")
        self.open_btn.setText(tr(lang, "xray_open_explorer"))
        self.side_title.setText(tr(lang, "xray_side_title"))
        self.regions_hdr.setText(tr(lang, "xray_regions_hdr"))
        self.hatch_note_lbl.setText(tr(lang, "xray_uninspected_legend"))
        self._rebuild_legend()
        self._populate_regions_list()

    def _rebuild_legend(self) -> None:
        while self.legend_list.count():
            it = self.legend_list.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for swatch, text in layer_legend_items(self._theme, self._current_layer, self._lang):
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)
            box = QFrame()
            box.setFixedSize(11, 11)
            box.setStyleSheet(f"background: {swatch}; border-radius: 3px;")
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size: 8.5pt;")
            rl.addWidget(box)
            rl.addWidget(lbl, 1)
            self.legend_list.addWidget(row_w)

    def _select_layer(self, layer: str) -> None:
        self._current_layer = layer
        self.canvas.set_layer(layer)
        self.retranslate(self._lang)

    def _reset_to_architecture(self) -> None:
        self._current_layer = "architecture"
        if "architecture" in self._layer_actions:
            self._layer_actions["architecture"].setChecked(True)
        self.act_ov_regions.setChecked(True)
        self.act_ov_objects.setChecked(True)
        self.act_ov_labels.setChecked(True)
        self.canvas.set_layer("architecture")
        self.canvas.reset_view()
        self.retranslate(self._lang)

    def set_xray_map(self, xray_map: XRaySheetMap | None) -> None:
        if xray_map is not None and self.canvas._map is xray_map:
            self._populate_regions_list()
            self.canvas.release_buffers()
            self.canvas.update()
            return
        self._last_loc = None
        self._last_reg = None
        self.open_btn.setEnabled(False)
        self.focus_btn.setEnabled(False)
        self.canvas.set_map(xray_map)
        self._populate_regions_list()
        if xray_map is None:
            self.sel_lbl.setText("—")
            self.axis_badge.setVisible(False)
        else:
            cov_txt = localize_coverage(self._lang, xray_map.coverage_status)
            self.sel_lbl.setText(
                f"{xray_map.sheet_name} · {fmt_int(self._lang, xray_map.inspected_max_row)}×{fmt_int(self._lang, xray_map.inspected_max_col)} "
                f"/ {fmt_int(self._lang, xray_map.declared_max_row)}×{fmt_int(self._lang, xray_map.declared_max_col)} · {cov_txt}"
            )

    def _populate_regions_list(self) -> None:
        self.regions_list.clear()
        xmap = self.canvas._map
        if xmap is None:
            return
        if not xmap.regions and not xmap.pivot_bounds and not xmap.object_bounds:
            empty_it = QListWidgetItem(tr(self._lang, "xray_empty_regions"))
            empty_it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.regions_list.addItem(empty_it)
            return
        for reg in xmap.regions:
            kind_txt = localize_region_kind(self._lang, reg.region_kind)
            title = f"≈ {reg.cell_range}" if reg.source == "detected_block" else f"{reg.name} [{reg.cell_range}]"
            item = QListWidgetItem(f"{title}\n{kind_txt}")
            item.setData(Qt.ItemDataRole.UserRole, reg)
            item.setToolTip(f"{reg.name} [{reg.cell_range}] — {kind_txt}")
            self.regions_list.addItem(item)
        for pname, r1, c1, r2, c2 in xmap.pivot_bounds:
            rng = f"{cell_coord(r1, c1)}:{cell_coord(r2, c2)}"
            item = QListWidgetItem(f"Pivot: {pname} [{rng}]")
            item.setData(Qt.ItemDataRole.UserRole, (r1, c1, r2, c2))
            self.regions_list.addItem(item)

    def _on_view_changed(self, tx: object) -> None:
        if isinstance(tx, XRayTransform) and (tx.x_compression > 1.2 or tx.y_compression > 1.2):
            self.axis_badge.setText(
                tr(self._lang, "xray_axis_note", rx=f"{tx.x_compression:.1f}×", ry=f"{tx.y_compression:.1f}×")
            )
            self.axis_badge.setVisible(True)
        else:
            self.axis_badge.setVisible(False)

    def _on_location_clicked(self, sheet_name: str, row: int, col: int, region: object) -> None:
        self._last_loc = (sheet_name, row, col)
        self._last_reg = region if isinstance(region, RegionInfo) else None
        self.open_btn.setEnabled(True)
        self.focus_btn.setEnabled(self._last_reg is not None)
        reg_txt = f" · {self._last_reg.name} [{self._last_reg.cell_range}]" if self._last_reg else ""
        self.sel_lbl.setText(f"{sheet_name}!{cell_coord(row, col)}{reg_txt}")

    def _on_region_item_clicked(self, item: QListWidgetItem) -> None:
        if self.canvas._map is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, RegionInfo):
            self._last_reg = data
            self._last_loc = (self.canvas._map.sheet_name, data.first_row, data.first_col)
            self.open_btn.setEnabled(True)
            self.focus_btn.setEnabled(True)
            self.canvas.focus_bounds(data.first_row, data.first_col, data.last_row, data.last_col, region_id=data.region_id)
            self.sel_lbl.setText(
                f"{self.canvas._map.sheet_name}!{data.cell_range} · {localize_region_kind(self._lang, data.region_kind)}"
            )
        elif isinstance(data, tuple) and len(data) == 4:
            r1, c1, r2, c2 = data
            self._last_loc = (self.canvas._map.sheet_name, r1, c1)
            self.open_btn.setEnabled(True)
            self.canvas.focus_bounds(r1, c1, r2, c2)

    def _on_region_item_double_clicked(self, item: QListWidgetItem) -> None:
        if self.canvas._map is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, RegionInfo):
            self.open_in_explorer_requested.emit(self.canvas._map.sheet_name, data.first_row, data.first_col)
        elif isinstance(data, tuple) and len(data) == 4:
            self.open_in_explorer_requested.emit(self.canvas._map.sheet_name, data[0], data[1])

    def _on_focus_region(self) -> None:
        if self._last_reg is not None:
            self.canvas.focus_bounds(
                self._last_reg.first_row,
                self._last_reg.first_col,
                self._last_reg.last_row,
                self._last_reg.last_col,
                region_id=self._last_reg.region_id,
            )

    def _on_open_clicked(self) -> None:
        if self._last_loc is not None:
            self.open_in_explorer_requested.emit(*self._last_loc)

    def _export_png(self, *, full_sheet: bool) -> None:
        if self.canvas._map is None:
            return
        suffix = "full" if full_sheet else "visible"
        dest, _ = QFileDialog.getSaveFileName(
            self,
            tr(self._lang, "export_png_full" if full_sheet else "export_png"),
            suggested_path(f"{self.canvas._map.sheet_name}_xray_{suffix}.png"),
            "PNG (*.png)",
        )
        if dest:
            save_picture(self, self._lang, Path(dest),
                         lambda path: self.canvas.render_png(path, full_sheet=full_sheet))

    def _export_svg(self) -> None:
        if self.canvas._map is None:
            return
        dest, _ = QFileDialog.getSaveFileName(
            self,
            tr(self._lang, "export_svg"),
            suggested_path(f"{self.canvas._map.sheet_name}_xray.svg"),
            "SVG (*.svg)",
        )
        if dest:
            svg = render_xray_to_svg(
                self.canvas._map,
                self._current_layer,
                self._theme,
                self._lang,
            )
            save_picture(self, self._lang, Path(dest), lambda path: path.write_text(svg, encoding="utf-8"))
