"""Sparse-tile spatial Workbook X-Ray model, unified coordinate transform, and SVG renderer."""
from __future__ import annotations

from dataclasses import dataclass, field
import html
import math

from .i18n import localize_coverage, localize_region_kind, tr
from .models import RegionInfo
from .ui.theme import PALETTES

XRAY_LAYERS: tuple[str, ...] = (
    "architecture",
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


def _col_letter_local(col_idx: int) -> str:
    if col_idx <= 0:
        return ""
    chars: list[str] = []
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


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
    col_widths: dict[int, float] = field(default_factory=dict)
    total_populated: int = 0
    total_formulas: int = 0
    total_errors: int = 0
    total_missing_cache: int = 0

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


@dataclass(frozen=True, slots=True)
class XRayTransform:
    """Consistent affine coordinate transform shared by Canvas, Minimap, PNG, and SVG."""

    origin_x: float
    origin_y: float
    sheet_w: float
    sheet_h: float
    sx: float
    sy: float
    max_row: int
    max_col: int
    x_compression: float
    y_compression: float

    def cell_to_px(self, row: int, col: int) -> tuple[float, float, float, float]:
        x = self.origin_x + (col - 1) * self.sx
        y = self.origin_y + (row - 1) * self.sy
        return x, y, self.sx, self.sy

    def rect_to_px(self, r1: int, c1: int, r2: int, c2: int) -> tuple[float, float, float, float]:
        rc1 = max(1, min(self.max_col, c1))
        rc2 = max(rc1, min(self.max_col, c2))
        rr1 = max(1, min(self.max_row, r1))
        rr2 = max(rr1, min(self.max_row, r2))
        x = self.origin_x + (rc1 - 1) * self.sx
        y = self.origin_y + (rr1 - 1) * self.sy
        w = max(2.0, (rc2 - rc1 + 1) * self.sx)
        h = max(2.0, (rr2 - rr1 + 1) * self.sy)
        return x, y, w, h

    def px_to_cell(self, x: float, y: float) -> tuple[int, int] | None:
        if x < self.origin_x or y < self.origin_y:
            return None
        if x > self.origin_x + self.sheet_w or y > self.origin_y + self.sheet_h:
            return None
        col = max(1, min(self.max_col, int((x - self.origin_x) / max(1e-9, self.sx)) + 1))
        row = max(1, min(self.max_row, int((y - self.origin_y) / max(1e-9, self.sy)) + 1))
        return row, col


def compute_xray_transform(
    xray_map: XRaySheetMap,
    plot_left: float,
    plot_top: float,
    plot_w: float,
    plot_h: float,
    *,
    zoom: float = 1.0,
    pan_x: float = 0.0,
    pan_y: float = 0.0,
) -> XRayTransform:
    """Compute centered, bounded-aspect coordinate transform avoiding giant solid slabs."""
    max_r = xray_map.display_max_row
    max_c = xray_map.display_max_col

    avg_col_units = 3.2
    if xray_map.col_widths:
        sample = [min(32.0, max(3.0, w)) * 0.28 for w in list(xray_map.col_widths.values())[:24]]
        if sample:
            avg_col_units = max(2.0, min(6.0, sum(sample) / len(sample)))

    logical_w = max_c * avg_col_units
    logical_h = max_r * 1.0
    raw_ar = logical_w / max(1e-6, logical_h)

    # Frame aspect honestly instead of stretching tall thin tables to 100% width;
    # clamp only extreme aspect ratios so distant strips stay visible & clickable.
    target_ar = max(0.32, min(3.2, raw_ar))
    avail_w = max(40.0, plot_w)
    avail_h = max(40.0, plot_h)

    if avail_w / avail_h >= target_ar:
        base_h = avail_h * 0.94
        base_w = base_h * target_ar
    else:
        base_w = avail_w * 0.94
        base_h = base_w / target_ar

    sheet_w = base_w * zoom
    sheet_h = base_h * zoom
    origin_x = plot_left + (avail_w - base_w) * 0.5 + pan_x
    origin_y = plot_top + (avail_h - base_h) * 0.5 + pan_y

    sx = sheet_w / max(1, max_c)
    sy = sheet_h / max(1, max_r)

    # Disclose honest axis compression relative to logical cell aspect
    px_per_unit_x = (base_w / max(1, max_c)) / avg_col_units
    px_per_unit_y = base_h / max(1, max_r)
    if px_per_unit_x >= px_per_unit_y:
        x_comp = 1.0
        y_comp = px_per_unit_x / max(1e-9, px_per_unit_y)
    else:
        y_comp = 1.0
        x_comp = px_per_unit_y / max(1e-9, px_per_unit_x)

    return XRayTransform(
        origin_x=origin_x,
        origin_y=origin_y,
        sheet_w=sheet_w,
        sheet_h=sheet_h,
        sx=sx,
        sy=sy,
        max_row=max_r,
        max_col=max_c,
        x_compression=round(x_comp, 1),
        y_compression=round(y_comp, 1),
    )


def choose_tile_step(max_row: int, max_col: int) -> tuple[int, int]:
    """Choose compact tile dimensions so tile count stays responsive even for 1M-row sheets."""
    if max_row <= 240 and max_col <= 80:
        return 1, 1
    tr_step = max(1, math.ceil(max(1, max_row) / 220))
    tc_step = max(1, math.ceil(max(1, max_col) / 140))
    return tr_step, tc_step


def region_role_color(pal: dict[str, str], reg: RegionInfo) -> str:
    """Return consistent semantic border/accent color for a region."""
    if reg.is_manual:
        return pal["xray_manual"]
    if reg.region_kind in ("formula_dense_region",):
        return pal["xray_formula"]
    if reg.region_kind in ("summary_region", "cross_tab_matrix"):
        return pal["xray_summary"]
    if reg.region_kind in ("parameter_region",):
        return pal["xray_param"]
    if reg.source == "excel_table":
        return pal["xray_table"]
    return pal["cyan_ink"]


def tile_color_hex(xray_map: XRaySheetMap, tile: XRayTile, layer: str, theme: str = "light") -> str:
    """Determine deterministic Glacier/Midnight layer color for a sparse X-Ray tile."""
    pal = PALETTES.get(theme, PALETTES["light"])
    cap = max(1, xray_map.tile_rows * xray_map.tile_cols)
    density = min(1.0, tile.count / cap)
    fam_palette = (
        pal["accent"],
        pal["cyan_ink"],
        pal["teal"],
        pal["lavender"],
        pal["orange"],
        pal["xray_d3"],
        pal["err_fg"],
        pal["warn_fg"],
    )

    if layer == "architecture":
        if tile.error_count > 0:
            return pal["xray_error"]
        if tile.missing_cache_count > 0 and tile.formula_count > 0 and tile.missing_cache_count == tile.formula_count:
            return pal["xray_missing_cache"]
        if tile.formula_count > tile.count * 0.45:
            return pal["lavender"] if density >= 0.5 else pal["xray_d3"]
        if tile.formula_count > 0:
            return pal["xray_d3"]
        if density >= 0.85:
            return pal["xray_d2"]
        if density >= 0.40:
            return pal["xray_d2"]
        return pal["xray_d1"]

    if layer == "occupancy":
        if density >= 0.85:
            return pal["xray_d4"]
        if density >= 0.55:
            return pal["xray_d3"]
        if density >= 0.25:
            return pal["xray_d2"]
        return pal["xray_d1"]

    if layer == "types":
        if tile.error_count > 0:
            return pal["xray_error"]
        if tile.formula_count > tile.count * 0.5:
            return pal["lavender"]
        if tile.date_count >= max(tile.number_count, tile.text_count):
            return pal["accent"]
        if tile.number_count >= tile.text_count:
            return pal["cyan_ink"]
        return pal["teal"]

    if layer == "formulas":
        if tile.formula_count == 0:
            return pal["xray_neutral"]
        if tile.missing_cache_count > 0:
            return pal["xray_missing_cache"]
        ratio = tile.formula_count / max(1, tile.count)
        return pal["lavender"] if ratio >= 0.65 else pal["xray_d3"]

    if layer == "families":
        if tile.family_id > 0:
            return fam_palette[(tile.family_id - 1) % len(fam_palette)]
        return pal["xray_neutral"]

    if layer == "styles":
        if tile.style_bucket > 0:
            return fam_palette[(tile.style_bucket - 1) % len(fam_palette)]
        return pal["xray_neutral"]

    if layer == "errors":
        if tile.error_count > 0:
            return pal["xray_error"]
        if tile.missing_cache_count > 0 or tile.placeholder_count > 0:
            return pal["orange"]
        return pal["xray_neutral"]

    if layer == "coverage":
        return pal["teal"]

    return pal["xray_d1"]


def layer_legend_items(theme: str, layer: str, lang: str = "en") -> list[tuple[str, str]]:
    """Return concise localized legend swatches (color_hex, label) for active X-Ray layer."""
    pal = PALETTES.get(theme, PALETTES["light"])
    is_tr = lang == "tr"
    if layer == "architecture":
        return [
            (pal["xray_d2"], "Gözlenen Veri / Tablo" if is_tr else "Observed Data / Table"),
            (pal["teal"], "Başlık / Özet" if is_tr else "Header / Summary"),
            (pal["lavender"], "Formül Ağırlıklı Blok" if is_tr else "Formula-Dense Block"),
            (pal["xray_table"], "Onaylı Tablo / Bölge" if is_tr else "Confirmed Table / Region"),
            (pal["orange"], "Pivot / Nesne / Eksik Önbellek" if is_tr else "Pivot / Object / Missing Cache"),
            (pal["xray_error"], "Excel Hatası (#REF!, #DIV/0!)" if is_tr else "Excel Error Cell"),
        ]
    if layer == "occupancy":
        return [
            (pal["xray_d1"], "Düşük yoğunluk (<%25)" if is_tr else "Low density (<25%)"),
            (pal["xray_d2"], "Orta (%25–%55)" if is_tr else "Moderate (25–55%)"),
            (pal["xray_d3"], "Yüksek (%55–%85)" if is_tr else "High (55–85%)"),
            (pal["xray_d4"], "Çok Yoğun (>=%85)" if is_tr else "Dense (>=85%)"),
        ]
    if layer == "formulas":
        return [
            (pal["lavender"], "Yoğun Formüller (önbellekli)" if is_tr else "Formula-dense (cached)"),
            (pal["xray_d3"], "Karma / Kısmi Formül" if is_tr else "Mixed / Partial formulas"),
            (pal["xray_missing_cache"], "Önbellek sonucu eksik" if is_tr else "Missing cached result"),
            (pal["xray_neutral"], "Sabit / Formülsüz" if is_tr else "Literal / No formulas"),
        ]
    if layer == "errors":
        return [
            (pal["xray_error"], "Excel Hata Değeri" if is_tr else "Excel Error Value"),
            (pal["orange"], "Eksik Önbellek / Yer Tutucu" if is_tr else "Missing Cache / Placeholder"),
            (pal["xray_neutral"], "Temiz" if is_tr else "Clean"),
        ]
    if layer == "types":
        return [
            (pal["cyan_ink"], "Sayısal" if is_tr else "Numeric"),
            (pal["teal"], "Metin" if is_tr else "Text"),
            (pal["accent"], "Tarih" if is_tr else "Date"),
            (pal["lavender"], "Formül" if is_tr else "Formula"),
            (pal["xray_error"], "Hata" if is_tr else "Error"),
        ]
    return [
        (pal["xray_d2"], "Gözlenen Alan" if is_tr else "Observed Area"),
        (pal["xray_table"], "Yapısal Sınır" if is_tr else "Structural Boundary"),
    ]


def render_xray_to_svg(
    xray_map: XRaySheetMap,
    layer: str = "architecture",
    theme: str = "light",
    lang: str = "en",
    width: int = 1240,
    height: int = 780,
    zoom: float = 1.0,
    pan_x: float = 0.0,
    pan_y: float = 0.0,
    scope_label: str = "Full Sheet",
) -> str:
    """Export the X-Ray sheet anatomy using unified coordinate transform and active Glacier/Midnight theme."""
    pal = PALETTES.get(theme, PALETTES["light"])
    margin_left, margin_top = 64, 72
    margin_right, margin_bottom = 28, 56
    plot_w = max(240.0, float(width - margin_left - margin_right))
    plot_h = max(200.0, float(height - margin_top - margin_bottom))

    tx = compute_xray_transform(
        xray_map,
        float(margin_left),
        float(margin_top),
        plot_w,
        plot_h,
        zoom=zoom,
        pan_x=pan_x,
        pan_y=pan_y,
    )

    cov_txt = localize_coverage(lang, xray_map.coverage_status)
    layer_txt = tr(lang, f"xray_layer_{layer}") if f"xray_layer_{layer}" in ("xray_layer_" + layer,) else layer
    try:
        layer_txt = tr(lang, f"xray_layer_{layer}")
    except Exception:
        layer_txt = layer

    axis_note = ""
    if tx.x_compression > 1.2 or tx.y_compression > 1.2:
        axis_note = f" · Axis scaled ({tx.x_compression:.1f}x H / {tx.y_compression:.1f}x V)"

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" fill="{pal["bg"]}"/>',
        f'<defs>'
        f'<clipPath id="plotClip"><rect x="{margin_left}" y="{margin_top}" width="{plot_w}" height="{plot_h}"/></clipPath>'
        f'<pattern id="uninsp" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
        f'<line x1="0" y1="0" x2="0" y2="8" stroke="{pal["xray_uninspected"]}" stroke-width="1.5"/></pattern>'
        f'</defs>',
        f'<text x="{margin_left}" y="26" font-family="Segoe UI, sans-serif" font-size="16" font-weight="700" fill="{pal["ink"]}">'
        f'ExcelLens X-Ray — {html.escape(xray_map.sheet_name)} ({html.escape(layer_txt)} · {html.escape(scope_label)})</text>',
        f'<text x="{margin_left}" y="44" font-family="Segoe UI, sans-serif" font-size="11" fill="{pal["muted"]}">'
        f'Inspected: {xray_map.inspected_max_row:,}r × {xray_map.inspected_max_col:,}c · '
        f'Declared: {xray_map.declared_max_row:,}r × {xray_map.declared_max_col:,}c · '
        f'Coverage: {html.escape(cov_txt)} · Tile: {xray_map.tile_rows}r×{xray_map.tile_cols}c{html.escape(axis_note)}</text>',
        f'<rect x="{margin_left}" y="{margin_top}" width="{plot_w}" height="{plot_h}" fill="{pal["bg"]}" stroke="{pal["border"]}"/>',
    ]

    # Column letter ticks along top ruler
    c_step = max(1, math.ceil(xray_map.display_max_col / max(4, int(tx.sheet_w / 52))))
    for c in range(1, xray_map.display_max_col + 1, c_step):
        cx, _, cw, _ = tx.cell_to_px(1, c)
        mid_x = cx + min(cw, 40.0) * 0.5
        if margin_left <= mid_x <= margin_left + plot_w:
            parts.append(
                f'<text x="{mid_x:.1f}" y="{margin_top - 6}" text-anchor="middle" '
                f'font-family="Cascadia Mono, Consolas, monospace" font-size="10" fill="{pal["muted"]}">{_col_letter_local(c)}</text>'
            )

    # Row ticks along left ruler
    r_step = max(1, math.ceil(xray_map.display_max_row / max(4, int(tx.sheet_h / 36))))
    for r in range(1, xray_map.display_max_row + 1, r_step):
        _, cy, _, _ = tx.cell_to_px(r, 1)
        if margin_top <= cy + 6 <= margin_top + plot_h:
            parts.append(
                f'<text x="{margin_left - 8}" y="{cy + 10:.1f}" text-anchor="end" '
                f'font-family="Cascadia Mono, Consolas, monospace" font-size="10" fill="{pal["muted"]}">{r:,}</text>'
            )

    # Inside clipped plot area
    parts.append('<g clip-path="url(#plotClip)">')
    parts.append(
        f'<rect x="{tx.origin_x:.1f}" y="{tx.origin_y:.1f}" width="{tx.sheet_w:.1f}" height="{tx.sheet_h:.1f}" '
        f'fill="{pal["surface"]}" stroke="{pal["border_strong"]}" stroke-width="1"/>'
    )

    # Hatch uninspected areas (both bottom and right if beyond inspected)
    uninsp_partial = xray_map.coverage_status in ("leading_region", "partial", "metadata")
    if (uninsp_partial or xray_map.declared_max_row > xray_map.inspected_max_row) and xray_map.inspected_max_row < xray_map.display_max_row:
        iy = tx.origin_y + xray_map.inspected_max_row * tx.sy
        ih = max(0.0, (tx.origin_y + tx.sheet_h) - iy)
        if ih > 1.0:
            parts.append(
                f'<rect x="{tx.origin_x:.1f}" y="{iy:.1f}" width="{tx.sheet_w:.1f}" height="{ih:.1f}" fill="url(#uninsp)" opacity="0.65"/>'
            )
    if (uninsp_partial or xray_map.declared_max_col > xray_map.inspected_max_col) and xray_map.inspected_max_col < xray_map.display_max_col:
        ix = tx.origin_x + xray_map.inspected_max_col * tx.sx
        iw = max(0.0, (tx.origin_x + tx.sheet_w) - ix)
        if iw > 1.0:
            parts.append(
                f'<rect x="{ix:.1f}" y="{tx.origin_y:.1f}" width="{iw:.1f}" height="{tx.sheet_h:.1f}" fill="url(#uninsp)" opacity="0.5"/>'
            )

    # Soft region backdrop fills in architecture/regions mode
    if layer in ("architecture", "regions"):
        for reg in xray_map.regions:
            rx, ry, rw, rh = tx.rect_to_px(reg.first_row, reg.first_col, reg.last_row, reg.last_col)
            rcol = region_role_color(pal, reg)
            parts.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="{rcol}" fill-opacity="0.11"/>')
            if reg.header_row is not None and reg.header_row >= reg.first_row:
                hx, hy, hw, hh = tx.rect_to_px(reg.header_row, reg.first_col, reg.header_row, reg.last_col)
                hh = min(max(3.0, hh), rh * 0.28)
                parts.append(f'<rect x="{hx:.1f}" y="{hy:.1f}" width="{hw:.1f}" height="{hh:.1f}" fill="{pal["teal"]}" fill-opacity="0.28"/>')

    # Sparse tiles clipped strictly inside sheet bounds
    for (tr_i, tc_i), tile in xray_map.tiles.items():
        r1 = tr_i * xray_map.tile_rows + 1
        c1 = tc_i * xray_map.tile_cols + 1
        r2 = min(xray_map.display_max_row, r1 + xray_map.tile_rows - 1)
        c2 = min(xray_map.display_max_col, c1 + xray_map.tile_cols - 1)
        x, y, w, h = tx.rect_to_px(r1, c1, r2, c2)
        col = tile_color_hex(xray_map, tile, layer, theme)
        fill_op = "0.78" if layer == "architecture" else "0.90"
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{col}" fill-opacity="{fill_op}"/>')

    # Region outlines + non-colliding labels
    if layer in ("architecture", "regions", "occupancy", "coverage"):
        placed_labels: list[tuple[float, float, float, float]] = []
        for reg in xray_map.regions:
            rx, ry, rw, rh = tx.rect_to_px(reg.first_row, reg.first_col, reg.last_row, reg.last_col)
            rcol = region_role_color(pal, reg)
            dash = ' stroke-dasharray="3,3"' if reg.is_manual else (' stroke-dasharray="6,3"' if reg.source != "excel_table" else "")
            parts.append(
                f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" '
                f'fill="none" stroke="{rcol}" stroke-width="2"{dash}/>'
            )
            if rw >= 48 and rh >= 18:
                lbl_txt = f"{reg.name} [{reg.cell_range}]"
                lw = min(rw - 4, max(60.0, len(lbl_txt) * 6.2 + 12))
                lh = 16.0
                if not any(
                    not (rx + lw < px1 or rx > px2 or ry + lh < py1 or ry > py2)
                    for px1, py1, px2, py2 in placed_labels
                ):
                    placed_labels.append((rx, ry, rx + lw, ry + lh))
                    parts.append(
                        f'<rect x="{rx + 3:.1f}" y="{ry + 3:.1f}" width="{lw:.1f}" height="{lh}" rx="4" '
                        f'fill="{pal["surface"]}" fill-opacity="0.92" stroke="{rcol}" stroke-width="1"/>'
                    )
                    parts.append(
                        f'<text x="{rx + 8:.1f}" y="{ry + 14:.1f}" font-family="Segoe UI, sans-serif" '
                        f'font-size="9.5" font-weight="600" fill="{pal["ink"]}">{html.escape(lbl_txt[:34])}</text>'
                    )

    if layer in ("architecture", "pivots"):
        for pname, r1, c1, r2, c2 in xray_map.pivot_bounds:
            rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
            parts.append(
                f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" '
                f'fill="{pal["xray_pivot"]}" fill-opacity="0.20" stroke="{pal["xray_pivot"]}" stroke-width="2"/>'
            )

    if layer in ("architecture", "objects"):
        for _, _, r1, c1, r2, c2 in xray_map.object_bounds:
            rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
            parts.append(
                f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" '
                f'fill="{pal["orange"]}" fill-opacity="0.18" stroke="{pal["orange"]}" stroke-width="1.5"/>'
            )

    if layer == "merges":
        for r1, c1, r2, c2 in xray_map.merges[:500]:
            rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
            parts.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="{pal["lavender"]}" fill-opacity="0.30" stroke="{pal["lavender"]}"/>')

    if layer == "named_ranges":
        for _, r1, c1, r2, c2 in xray_map.named_bounds:
            rx, ry, rw, rh = tx.rect_to_px(r1, c1, r2, c2)
            parts.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="{pal["teal"]}" fill-opacity="0.22" stroke="{pal["teal"]}" stroke-width="1.5"/>')

    parts.append("</g>")

    # Footer Legend
    lx = float(margin_left)
    ly = float(height - 24)
    for swatch, lbl in layer_legend_items(theme, layer, lang)[:6]:
        parts.append(f'<rect x="{lx:.1f}" y="{ly - 9:.1f}" width="10" height="10" rx="2" fill="{swatch}"/>')
        parts.append(
            f'<text x="{lx + 14:.1f}" y="{ly}" font-family="Segoe UI, sans-serif" font-size="10" fill="{pal["muted"]}">'
            f'{html.escape(lbl)}</text>'
        )
        lx += 16 + len(lbl) * 5.8 + 16
        if lx > width - 160:
            break

    parts.append("</svg>")
    return "\n".join(parts)
