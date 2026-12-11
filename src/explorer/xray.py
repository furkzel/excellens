"""Sparse-tile spatial Workbook X-Ray model and pure-Python SVG renderer."""
from __future__ import annotations

from dataclasses import dataclass, field
import html
import math

from .models import RegionInfo

XRAY_LAYERS: tuple[str, ...] = (
    "occupancy",
    "types",
    "formulas",
    "families",
    "regions",
    "styles",
    "errors",
    "merges",
    "pivots",
    "named_ranges",
    "objects",
    "coverage",
)


@dataclass(slots=True)
class XRayTile:
    """Compact aggregated tile representing 1x1 or RxC worksheet cells."""

    tile_r: int
    tile_c: int
    count: int = 0
    text_count: int = 0
    number_count: int = 0
    date_count: int = 0
    bool_count: int = 0
    formula_count: int = 0
    error_count: int = 0
    missing_cache_count: int = 0
    placeholder_count: int = 0
    zero_count: int = 0
    family_id: int = 0
    style_bucket: int = 0


@dataclass(slots=True)
class XRaySheetMap:
    """Scale-aware sparse spatial map for a single worksheet."""

    sheet_name: str
    sheet_alias: str
    accessible: bool
    restriction_reason: str = ""
    tile_rows: int = 1
    tile_cols: int = 1
    inspected_max_row: int = 0
    inspected_max_col: int = 0
    declared_max_row: int = 0
    declared_max_col: int = 0
    coverage_status: str = "metadata"  # exact | leading_region | partial | metadata | restricted
    tiles: dict[tuple[int, int], XRayTile] = field(default_factory=dict)
    regions: list[RegionInfo] = field(default_factory=list)
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)
    pivot_bounds: list[tuple[str, int, int, int, int]] = field(default_factory=list)
    named_bounds: list[tuple[str, int, int, int, int]] = field(default_factory=list)
    object_bounds: list[tuple[str, str, int, int, int, int]] = field(default_factory=list)
    family_labels: dict[int, str] = field(default_factory=dict)
    style_labels: dict[int, str] = field(default_factory=dict)

    @property
    def display_max_row(self) -> int:
        return max(1, self.inspected_max_row, self.declared_max_row)

    @property
    def display_max_col(self) -> int:
        return max(1, self.inspected_max_col, self.declared_max_col)

    def tile_to_cell_bounds(self, tr: int, tc: int) -> tuple[int, int, int, int]:
        r1 = tr * self.tile_rows + 1
        c1 = tc * self.tile_cols + 1
        r2 = r1 + self.tile_rows - 1
        c2 = c1 + self.tile_cols - 1
        return r1, c1, r2, c2


def choose_tile_step(max_row: int, max_col: int) -> tuple[int, int]:
    """Choose compact tile dimensions so tile count stays responsive even for 1M-row sheets."""
    if max_row <= 240 and max_col <= 80:
        return 1, 1
    tr = max(1, math.ceil(max(1, max_row) / 220))
    tc = max(1, math.ceil(max(1, max_col) / 140))
    return tr, tc


_FAMILY_HEX = (
    "#0F6CBD", "#0E7490", "#7C3AED", "#D97706", "#059669",
    "#DB2777", "#2563EB", "#9333EA", "#EA580C", "#0D9488",
)


def tile_color_hex(xray_map: XRaySheetMap, tile: XRayTile, layer: str, theme: str = "light") -> str:
    """Determine deterministic layer color for a sparse X-Ray tile."""
    dark = theme == "dark"
    cap = max(1, xray_map.tile_rows * xray_map.tile_cols)
    density = min(1.0, tile.count / cap)

    if layer == "occupancy":
        if density >= 0.75:
            return "#2563EB" if not dark else "#3B82F6"
        if density >= 0.35:
            return "#60A5FA" if not dark else "#2563EB"
        return "#BFDBFE" if not dark else "#1E3A5F"

    if layer == "types":
        if tile.error_count > 0:
            return "#DC2626" if not dark else "#EF4444"
        if tile.formula_count > tile.count * 0.5:
            return "#0E7490" if not dark else "#22B8CF"
        if tile.date_count >= max(tile.number_count, tile.text_count):
            return "#7C3AED" if not dark else "#A78BFA"
        if tile.number_count >= tile.text_count:
            return "#0F6CBD" if not dark else "#3B9AE1"
        return "#059669" if not dark else "#34D399"

    if layer == "formulas":
        if tile.formula_count == 0:
            return "#CBD5E1" if not dark else "#334155"
        ratio = tile.formula_count / max(1, tile.count)
        if tile.missing_cache_count > 0:
            return "#D97706" if not dark else "#F59E0B"
        if ratio >= 0.7:
            return "#0E7490" if not dark else "#22D3EE"
        return "#38BDF8" if not dark else "#0284C7"

    if layer == "families":
        if tile.family_id > 0:
            return _FAMILY_HEX[(tile.family_id - 1) % len(_FAMILY_HEX)]
        return "#CBD5E1" if not dark else "#334155"

    if layer == "styles":
        if tile.style_bucket > 0:
            return _FAMILY_HEX[(tile.style_bucket - 1) % len(_FAMILY_HEX)]
        return "#E2E8F0" if not dark else "#334155"

    if layer == "errors":
        if tile.error_count > 0:
            return "#DC2626" if not dark else "#EF4444"
        if tile.missing_cache_count > 0 or tile.placeholder_count > 0:
            return "#F59E0B"
        return "#E2E8F0" if not dark else "#263241"

    if layer == "coverage":
        return "#16A34A" if not dark else "#22C55E"

    # Region/merge/pivot/named/object layers render base cells softly underneath vector overlays
    return "#CBD5E1" if not dark else "#334155"


def render_xray_to_svg(
    xray_map: XRaySheetMap,
    layer: str = "occupancy",
    theme: str = "light",
    width: int = 1200,
    height: int = 760,
) -> str:
    """Export the active X-Ray sheet visualization as a crisp standalone SVG document."""
    dark = theme == "dark"
    bg = "#11161D" if dark else "#F8FAFC"
    card = "#18202A" if dark else "#FFFFFF"
    border = "#2D3A4A" if dark else "#CBD5E1"
    ink = "#E6EDF3" if dark else "#162230"
    muted = "#93A3B5" if dark else "#5A6B7C"

    margin_x, margin_y = 48, 56
    plot_w = max(200, width - margin_x * 2)
    plot_h = max(200, height - margin_y - 36)

    max_r = xray_map.display_max_row
    max_c = xray_map.display_max_col
    sx = plot_w / max(1, max_c)
    sy = plot_h / max(1, max_r)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" fill="{bg}"/>',
        f'<text x="{margin_x}" y="28" font-family="Segoe UI, sans-serif" font-size="16" font-weight="700" fill="{ink}">'
        f'ExcelLens X-Ray — {html.escape(xray_map.sheet_name)} ({html.escape(layer)})</text>',
        f'<text x="{margin_x}" y="46" font-family="Segoe UI, sans-serif" font-size="11" fill="{muted}">'
        f'Extent: {max_r:,} rows x {max_c:,} cols · Coverage: {html.escape(xray_map.coverage_status)} · Tile: {xray_map.tile_rows}r x {xray_map.tile_cols}c</text>',
        f'<defs><pattern id="uninsp" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
        f'<line x1="0" y1="0" x2="0" y2="8" stroke="{border}" stroke-width="1.5"/></pattern></defs>',
        f'<rect x="{margin_x}" y="{margin_y}" width="{plot_w}" height="{plot_h}" fill="{card}" stroke="{border}"/>',
    ]

    # Mark uninspected area explicitly if declared > inspected or partial coverage
    if xray_map.coverage_status in ("leading_region", "partial", "metadata") or xray_map.declared_max_row > xray_map.inspected_max_row:
        insp_y = margin_y + min(plot_h, xray_map.inspected_max_row * sy)
        if insp_y < margin_y + plot_h:
            parts.append(
                f'<rect x="{margin_x}" y="{insp_y:.1f}" width="{plot_w}" height="{margin_y + plot_h - insp_y:.1f}" '
                f'fill="url(#uninsp)" opacity="0.55"/>'
            )

    # Render sparse tiles
    tw = max(2.0, xray_map.tile_cols * sx)
    th = max(2.0, xray_map.tile_rows * sy)
    for (tr, tc), tile in xray_map.tiles.items():
        r1 = tr * xray_map.tile_rows + 1
        c1 = tc * xray_map.tile_cols + 1
        x = margin_x + (c1 - 1) * sx
        y = margin_y + (r1 - 1) * sy
        col = tile_color_hex(xray_map, tile, layer, theme)
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{tw:.1f}" height="{th:.1f}" fill="{col}"/>')

    # Vector overlays for regions, merges, pivots, named ranges
    if layer in ("regions", "occupancy", "coverage"):
        for reg in xray_map.regions:
            rx = margin_x + (reg.first_col - 1) * sx
            ry = margin_y + (reg.first_row - 1) * sy
            rw = max(4.0, (reg.last_col - reg.first_col + 1) * sx)
            rh = max(4.0, (reg.last_row - reg.first_row + 1) * sy)
            stroke = "#D97706" if reg.is_manual else ("#0F6CBD" if reg.source == "excel_table" else "#0E7490")
            dash = ' stroke-dasharray="5,3"' if reg.is_manual else ""
            parts.append(
                f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" '
                f'fill="none" stroke="{stroke}" stroke-width="2"{dash}/>'
            )
    if layer == "merges":
        for r1, c1, r2, c2 in xray_map.merges[:500]:
            rx = margin_x + (c1 - 1) * sx
            ry = margin_y + (r1 - 1) * sy
            rw = max(3.0, (c2 - c1 + 1) * sx)
            rh = max(3.0, (r2 - r1 + 1) * sy)
            parts.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="#7C3AED" fill-opacity="0.35" stroke="#7C3AED"/>')
    if layer == "pivots":
        for name, r1, c1, r2, c2 in xray_map.pivot_bounds:
            rx = margin_x + (c1 - 1) * sx
            ry = margin_y + (r1 - 1) * sy
            rw = max(6.0, (c2 - c1 + 1) * sx)
            rh = max(6.0, (r2 - r1 + 1) * sy)
            parts.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="#9333EA" fill-opacity="0.3" stroke="#9333EA" stroke-width="2"/>')
    if layer == "named_ranges":
        for name, r1, c1, r2, c2 in xray_map.named_bounds:
            rx = margin_x + (c1 - 1) * sx
            ry = margin_y + (r1 - 1) * sy
            rw = max(4.0, (c2 - c1 + 1) * sx)
            rh = max(4.0, (r2 - r1 + 1) * sy)
            parts.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="#059669" fill-opacity="0.25" stroke="#059669" stroke-width="1.5"/>')

    parts.append("</svg>")
    return "\n".join(parts)
