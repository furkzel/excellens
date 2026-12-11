"""Locally rendered 16px crisp vector line icons (zero external font/web assets)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def make_icon(name: str, color_hex: str, size: int = 16) -> QIcon:
    """Render and cache a crisp line icon using QPainter primitives."""
    key = (name, color_hex, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color_hex), 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    s = float(size)
    u = s / 16.0

    if name == "sidebar":
        p.drawRoundedRect(QRectF(2 * u, 2.5 * u, 12 * u, 11 * u), 1.8 * u, 1.8 * u)
        p.drawLine(QPointF(6 * u, 2.5 * u), QPointF(6 * u, 13.5 * u))
    elif name == "inspector":
        p.drawRoundedRect(QRectF(2 * u, 2.5 * u, 12 * u, 11 * u), 1.8 * u, 1.8 * u)
        p.drawLine(QPointF(10 * u, 2.5 * u), QPointF(10 * u, 13.5 * u))
    elif name == "search":
        p.drawEllipse(QRectF(2.5 * u, 2.5 * u, 8.2 * u, 8.2 * u))
        p.drawLine(QPointF(9.6 * u, 9.6 * u), QPointF(13.5 * u, 13.5 * u))
    elif name == "open":
        p.drawRoundedRect(QRectF(2 * u, 4 * u, 12 * u, 9.5 * u), 1.5 * u, 1.5 * u)
        p.drawLine(QPointF(2 * u, 6.2 * u), QPointF(6.5 * u, 6.2 * u))
        p.drawLine(QPointF(6.5 * u, 6.2 * u), QPointF(8 * u, 4 * u))
    elif name == "extract" or name == "export":
        p.drawLine(QPointF(8 * u, 2.5 * u), QPointF(8 * u, 10.5 * u))
        p.drawLine(QPointF(5 * u, 7.5 * u), QPointF(8 * u, 10.5 * u))
        p.drawLine(QPointF(11 * u, 7.5 * u), QPointF(8 * u, 10.5 * u))
        p.drawLine(QPointF(3 * u, 13.2 * u), QPointF(13 * u, 13.2 * u))
    elif name == "settings":
        p.drawEllipse(QRectF(5.5 * u, 5.5 * u, 5 * u, 5 * u))
        for ang_x, ang_y in ((8, 2), (8, 14), (2, 8), (14, 8), (3.8, 3.8), (12.2, 12.2), (12.2, 3.8), (3.8, 12.2)):
            p.drawPoint(QPointF(ang_x * u, ang_y * u))
    elif name == "more":
        p.setBrush(QColor(color_hex))
        for cx in (3.5, 8.0, 12.5):
            p.drawEllipse(QPointF(cx * u, 8 * u), 1.05 * u, 1.05 * u)
    elif name == "theme_dark":
        p.drawArc(QRectF(3.5 * u, 2.5 * u, 10 * u, 10.5 * u), 50 * 16, 210 * 16)
        p.drawArc(QRectF(6 * u, 2.5 * u, 7.5 * u, 8 * u), 65 * 16, 175 * 16)
    elif name == "theme_light":
        p.drawEllipse(QRectF(5.2 * u, 5.2 * u, 5.6 * u, 5.6 * u))
        for x1, y1, x2, y2 in (
            (8, 1.8, 8, 3.4), (8, 12.6, 8, 14.2), (1.8, 8, 3.4, 8), (12.6, 8, 14.2, 8),
            (3.6, 3.6, 4.7, 4.7), (11.3, 11.3, 12.4, 12.4), (12.4, 3.6, 11.3, 4.7), (4.7, 11.3, 3.6, 12.4),
        ):
            p.drawLine(QPointF(x1 * u, y1 * u), QPointF(x2 * u, y2 * u))
    elif name == "layers":
        for dy in (4.0, 8.0, 12.0):
            p.drawLine(QPointF(2.5 * u, dy * u), QPointF(8 * u, (dy - 2.0) * u))
            p.drawLine(QPointF(8 * u, (dy - 2.0) * u), QPointF(13.5 * u, dy * u))
            if dy == 4.0:
                p.drawLine(QPointF(2.5 * u, dy * u), QPointF(8 * u, (dy + 2.0) * u))
                p.drawLine(QPointF(8 * u, (dy + 2.0) * u), QPointF(13.5 * u, dy * u))
    elif name == "filter":
        p.drawLine(QPointF(2.5 * u, 3.2 * u), QPointF(13.5 * u, 3.2 * u))
        p.drawLine(QPointF(2.5 * u, 3.2 * u), QPointF(6.5 * u, 8.2 * u))
        p.drawLine(QPointF(13.5 * u, 3.2 * u), QPointF(9.5 * u, 8.2 * u))
        p.drawLine(QPointF(6.5 * u, 8.2 * u), QPointF(6.5 * u, 13.0 * u))
        p.drawLine(QPointF(9.5 * u, 8.2 * u), QPointF(9.5 * u, 12.0 * u))
        p.drawLine(QPointF(6.5 * u, 13.0 * u), QPointF(9.5 * u, 12.0 * u))
    elif name == "sort_asc":
        p.drawLine(QPointF(5 * u, 13 * u), QPointF(5 * u, 3 * u))
        p.drawLine(QPointF(3 * u, 5.5 * u), QPointF(5 * u, 3 * u))
        p.drawLine(QPointF(7 * u, 5.5 * u), QPointF(5 * u, 3 * u))
        p.drawLine(QPointF(9.5 * u, 5 * u), QPointF(13.5 * u, 5 * u))
        p.drawLine(QPointF(9.5 * u, 8.5 * u), QPointF(12.5 * u, 8.5 * u))
        p.drawLine(QPointF(9.5 * u, 12 * u), QPointF(11.5 * u, 12 * u))
    elif name == "sort_desc":
        p.drawLine(QPointF(5 * u, 3 * u), QPointF(5 * u, 13 * u))
        p.drawLine(QPointF(3 * u, 10.5 * u), QPointF(5 * u, 13 * u))
        p.drawLine(QPointF(7 * u, 10.5 * u), QPointF(5 * u, 13 * u))
        p.drawLine(QPointF(9.5 * u, 4 * u), QPointF(11.5 * u, 4 * u))
        p.drawLine(QPointF(9.5 * u, 7.5 * u), QPointF(12.5 * u, 7.5 * u))
        p.drawLine(QPointF(9.5 * u, 11 * u), QPointF(13.5 * u, 11 * u))
    elif name == "reset":
        p.drawArc(QRectF(2.8 * u, 2.8 * u, 10.4 * u, 10.4 * u), 30 * 16, 285 * 16)
        p.drawLine(QPointF(10.5 * u, 3.0 * u), QPointF(13.5 * u, 3.5 * u))
        p.drawLine(QPointF(13.5 * u, 3.5 * u), QPointF(12.8 * u, 6.2 * u))
    elif name == "fit":
        for x1, y1, x2, y2, x3, y3 in (
            (5.5, 2.5, 2.5, 2.5, 2.5, 5.5),
            (10.5, 2.5, 13.5, 2.5, 13.5, 5.5),
            (2.5, 10.5, 2.5, 13.5, 5.5, 13.5),
            (13.5, 10.5, 13.5, 13.5, 10.5, 13.5),
        ):
            p.drawLine(QPointF(x1 * u, y1 * u), QPointF(x2 * u, y2 * u))
            p.drawLine(QPointF(x2 * u, y2 * u), QPointF(x3 * u, y3 * u))
    elif name == "zoom_in":
        p.drawLine(QPointF(8 * u, 3.5 * u), QPointF(8 * u, 12.5 * u))
        p.drawLine(QPointF(3.5 * u, 8 * u), QPointF(12.5 * u, 8 * u))
    elif name == "zoom_out":
        p.drawLine(QPointF(3.5 * u, 8 * u), QPointF(12.5 * u, 8 * u))
    elif name == "copy":
        p.drawRoundedRect(QRectF(5.2 * u, 5.2 * u, 8.2 * u, 8.5 * u), 1.3 * u, 1.3 * u)
        p.drawLine(QPointF(3 * u, 10.5 * u), QPointF(3 * u, 2.8 * u))
        p.drawLine(QPointF(3 * u, 2.8 * u), QPointF(10.5 * u, 2.8 * u))
    elif name == "columns" or name == "table":
        p.drawRoundedRect(QRectF(2.2 * u, 2.8 * u, 11.6 * u, 10.4 * u), 1.4 * u, 1.4 * u)
        p.drawLine(QPointF(2.2 * u, 6.2 * u), QPointF(13.8 * u, 6.2 * u))
        p.drawLine(QPointF(6.2 * u, 2.8 * u), QPointF(6.2 * u, 13.2 * u))
        p.drawLine(QPointF(10.0 * u, 2.8 * u), QPointF(10.0 * u, 13.2 * u))
    elif name == "close":
        p.drawLine(QPointF(4 * u, 4 * u), QPointF(12 * u, 12 * u))
        p.drawLine(QPointF(12 * u, 4 * u), QPointF(4 * u, 12 * u))
    elif name == "check":
        p.drawLine(QPointF(3.0 * u, 8.5 * u), QPointF(6.4 * u, 11.8 * u))
        p.drawLine(QPointF(6.4 * u, 11.8 * u), QPointF(13.0 * u, 4.5 * u))
    elif name == "warning":
        p.drawLine(QPointF(8 * u, 2.4 * u), QPointF(13.8 * u, 13.2 * u))
        p.drawLine(QPointF(13.8 * u, 13.2 * u), QPointF(2.2 * u, 13.2 * u))
        p.drawLine(QPointF(2.2 * u, 13.2 * u), QPointF(8 * u, 2.4 * u))
        p.drawLine(QPointF(8 * u, 6.5 * u), QPointF(8 * u, 9.6 * u))
        p.drawPoint(QPointF(8 * u, 11.5 * u))
    elif name == "lock":
        p.drawRoundedRect(QRectF(3.4 * u, 7.0 * u, 9.2 * u, 6.5 * u), 1.4 * u, 1.4 * u)
        p.drawArc(QRectF(5.0 * u, 2.8 * u, 6.0 * u, 6.5 * u), 0, 180 * 16)

    p.end()
    icon = QIcon(pm)
    _ICON_CACHE[key] = icon
    return icon
