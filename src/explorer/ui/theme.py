"""Precision Bento theme tokens (Glacier Light & Midnight Dark), QPalette sync, and clean QSS."""
from __future__ import annotations

from typing import Any

PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "name": "glacier",
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "surface_alt": "#F1F5F9",
        "border": "#E2E8F0",
        "border_strong": "#CBD5E1",
        "ink": "#0F172A",
        "muted": "#475569",
        "accent": "#4F46E5",
        "accent_hover": "#4338CA",
        "on_primary": "#FFFFFF",
        "accent_soft": "#E0E7FF",
        "ice_fill": "#BAE6FD",
        "cyan_ink": "#0E7490",
        "teal": "#0F766E",
        "lavender": "#7C3AED",
        "orange": "#F97316",
        "ok_bg": "#ECFDF5",
        "ok_fg": "#0F766E",
        "warn_bg": "#FFF7ED",
        "warn_fg": "#9A3412",
        "err_bg": "#FEF2F2",
        "err_fg": "#B91C1C",
        "grid_sel": "#E0E7FF",
        "grid_header": "#F1F5F9",
        "formula_fg": "#0E7490",
        "scroll_handle": "#94A3B8",
        "scroll_hover": "#64748B",
        "scroll_track": "#F1F5F9",
        # Semantic dependency graph roles
        "node_data_bg": "#E0F2FE",
        "node_data_fg": "#0E7490",
        "node_param_bg": "#EDE9FE",
        "node_param_fg": "#5B21B6",
        "node_calc_bg": "#E0E7FF",
        "node_calc_fg": "#3730A3",
        "node_summary_bg": "#CCFBF1",
        "node_summary_fg": "#0F766E",
        "node_pivot_bg": "#F3E8FF",
        "node_pivot_fg": "#7C3AED",
        "node_doc_bg": "#F1F5F9",
        "node_doc_fg": "#475569",
        "node_general_bg": "#F8FAFC",
        "node_general_fg": "#475569",
        "node_external_bg": "#FFF7ED",
        "node_external_fg": "#9A3412",
        "node_restricted_bg": "#FEF2F2",
        "node_restricted_fg": "#B91C1C",
        # Monotonic matrix density ramp
        "matrix_low": "#BAE6FD",
        "matrix_mid": "#38BDF8",
        "matrix_high": "#0E7490",
        # Health badges
        "health_good_bg": "#ECFDF5",
        "health_good_fg": "#0F766E",
        "health_mid_bg": "#FFF7ED",
        "health_mid_fg": "#9A3412",
        "health_low_bg": "#FEF2F2",
        "health_low_fg": "#B91C1C",
        "manual_badge": "#F97316",
        # X-Ray monotonic density ramp + semantic architectural anatomy
        "xray_d1": "#E0F2FE",
        "xray_d2": "#BAE6FD",
        "xray_d3": "#38BDF8",
        "xray_d4": "#0E7490",
        "xray_table": "#0E7490",
        "xray_header": "#0F766E",
        "xray_formula": "#7C3AED",
        "xray_param": "#4F46E5",
        "xray_summary": "#0F766E",
        "xray_pivot": "#7C3AED",
        "xray_object": "#F97316",
        "xray_manual": "#9A3412",
        "xray_error": "#B91C1C",
        "xray_missing_cache": "#F97316",
        "xray_uninspected": "#CBD5E1",
        "xray_neutral": "#CBD5E1",
    },
    "dark": {
        "name": "midnight",
        "bg": "#0B1120",
        "surface": "#162235",
        "surface_alt": "#1E293B",
        "border": "#334155",
        "border_strong": "#475569",
        "ink": "#F1F5F9",
        "muted": "#A8B8CC",
        "accent": "#38BDF8",
        "accent_hover": "#7DD3FC",
        "on_primary": "#0B1120",
        "accent_soft": "#233F59",
        "ice_fill": "#1E4964",
        "cyan_ink": "#7DD3FC",
        "teal": "#2DD4BF",
        "lavender": "#A78BFA",
        "orange": "#FDBA74",
        "ok_bg": "#0F2E2A",
        "ok_fg": "#2DD4BF",
        "warn_bg": "#3B2412",
        "warn_fg": "#FDBA74",
        "err_bg": "#3F1522",
        "err_fg": "#FB7185",
        "grid_sel": "#233F59",
        "grid_header": "#1E293B",
        "formula_fg": "#7DD3FC",
        "scroll_handle": "#64748B",
        "scroll_hover": "#94A3B8",
        "scroll_track": "#0F172A",
        # Semantic dependency graph roles
        "node_data_bg": "#1E4964",
        "node_data_fg": "#7DD3FC",
        "node_param_bg": "#2B2452",
        "node_param_fg": "#A78BFA",
        "node_calc_bg": "#1B3B5A",
        "node_calc_fg": "#38BDF8",
        "node_summary_bg": "#0F2E2A",
        "node_summary_fg": "#2DD4BF",
        "node_pivot_bg": "#2E224F",
        "node_pivot_fg": "#A78BFA",
        "node_doc_bg": "#1E293B",
        "node_doc_fg": "#A8B8CC",
        "node_general_bg": "#162235",
        "node_general_fg": "#A8B8CC",
        "node_external_bg": "#3B2412",
        "node_external_fg": "#FDBA74",
        "node_restricted_bg": "#3F1522",
        "node_restricted_fg": "#FB7185",
        # Monotonic matrix density ramp
        "matrix_low": "#1E4964",
        "matrix_mid": "#0284C7",
        "matrix_high": "#38BDF8",
        # Health badges
        "health_good_bg": "#0F2E2A",
        "health_good_fg": "#2DD4BF",
        "health_mid_bg": "#3B2412",
        "health_mid_fg": "#FDBA74",
        "health_low_bg": "#3F1522",
        "health_low_fg": "#FB7185",
        "manual_badge": "#FDBA74",
        # X-Ray monotonic density ramp + semantic architectural anatomy
        "xray_d1": "#153047",
        "xray_d2": "#1E4964",
        "xray_d3": "#0284C7",
        "xray_d4": "#38BDF8",
        "xray_table": "#7DD3FC",
        "xray_header": "#2DD4BF",
        "xray_formula": "#A78BFA",
        "xray_param": "#38BDF8",
        "xray_summary": "#2DD4BF",
        "xray_pivot": "#A78BFA",
        "xray_object": "#FDBA74",
        "xray_manual": "#FDBA74",
        "xray_error": "#FB7185",
        "xray_missing_cache": "#FDBA74",
        "xray_uninspected": "#475569",
        "xray_neutral": "#334155",
    },
}

# --------------------------------------------------------------------------------------------
# ExcelLens design system tokens (interaction states) layered on the Glacier / Midnight palettes.
# One accent, quiet neutral surfaces, semantic danger; no gradients or decorative shadows.
# --------------------------------------------------------------------------------------------
_STATE_TOKENS: dict[str, dict[str, str]] = {
    "light": {
        "hover": "#F1F5F9", "pressed": "#E2E8F0", "selected_bg": "#E0E7FF", "selected_fg": "#312E81",
        "focus": "#6366F1", "danger": "#DC2626", "danger_hover": "#B91C1C", "danger_soft": "#FEF2F2",
        "disabled_fg": "#94A3B8", "disabled_bg": "#F1F5F9", "input_bg": "#FFFFFF", "popup_bg": "#FFFFFF",
        "tooltip_bg": "#1E293B", "tooltip_fg": "#F8FAFC", "divider": "#E2E8F0", "row_hover": "#F8FAFC",
        "accent_pressed": "#3730A3",
    },
    "dark": {
        "hover": "#1E293B", "pressed": "#273449", "selected_bg": "#1E3A5F", "selected_fg": "#E0F2FE",
        "focus": "#7DD3FC", "danger": "#F87171", "danger_hover": "#FCA5A5", "danger_soft": "#3F1522",
        "disabled_fg": "#64748B", "disabled_bg": "#131D2E", "input_bg": "#0F1A2B", "popup_bg": "#162235",
        "tooltip_bg": "#E2E8F0", "tooltip_fg": "#0B1120", "divider": "#26354B", "row_hover": "#1A2638",
        "accent_pressed": "#0EA5E9",
    },
}
for _name, _tokens in _STATE_TOKENS.items():
    PALETTES[_name].update(_tokens)

# Spacing / shape / type scale shared by every component.
RADIUS_SM, RADIUS, RADIUS_LG = 4, 6, 10
CONTROL_PAD_V, CONTROL_PAD_H = 5, 12
FONT_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "system-ui"]
FONT_PT = 9.5

def _resolve_ui_assets() -> Any:
    from pathlib import Path

    try:
        from importlib.resources import files as _pkg_files

        candidate = Path(str(_pkg_files("src") / "assets" / "ui"))
        if candidate.is_dir():
            return candidate
    except Exception:
        pass
    return Path(__file__).resolve().parents[2] / "assets" / "ui"


_ASSETS = _resolve_ui_assets()


def glyph(name: str, theme_name: str) -> str:
    """Absolute, QSS-safe path of a bundled indicator glyph (empty string if absent)."""
    path = _ASSETS / f"{name}-{theme_name}.svg"
    return path.as_posix() if path.exists() else ""


def apply_typography(app: Any) -> None:
    """Set the application font once; stylesheets never re-declare the family (keeps theme switches cheap)."""
    from PySide6.QtGui import QFont

    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSizeF(FONT_PT)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)


def apply_palette(app: Any, theme_name: str) -> None:
    """Align Qt's native QPalette with Glacier or Midnight tokens (cheap: no stylesheet repolish)."""
    from PySide6.QtGui import QColor, QPalette

    p = PALETTES.get(theme_name, PALETTES["light"])
    pal = app.palette()
    roles = {
        QPalette.ColorRole.Window: p["bg"], QPalette.ColorRole.WindowText: p["ink"],
        QPalette.ColorRole.Base: p["surface"], QPalette.ColorRole.AlternateBase: p["surface_alt"],
        QPalette.ColorRole.Text: p["ink"], QPalette.ColorRole.Button: p["surface"],
        QPalette.ColorRole.ButtonText: p["ink"], QPalette.ColorRole.Highlight: p["selected_bg"],
        QPalette.ColorRole.HighlightedText: p["selected_fg"], QPalette.ColorRole.ToolTipBase: p["tooltip_bg"],
        QPalette.ColorRole.ToolTipText: p["tooltip_fg"], QPalette.ColorRole.PlaceholderText: p["disabled_fg"],
        QPalette.ColorRole.Link: p["accent"], QPalette.ColorRole.Mid: p["border"],
        QPalette.ColorRole.Dark: p["border_strong"], QPalette.ColorRole.Light: p["surface"],
        QPalette.ColorRole.Midlight: p["surface_alt"], QPalette.ColorRole.Accent: p["accent"],
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(p["disabled_fg"]))
    app.setPalette(pal)


def base_app_qss() -> str:
    """Theme-independent application stylesheet, set once. Parentless popups resolve colours from the palette."""
    return f"""
    QToolTip {{
        background-color: palette(tooltip-base);
        color: palette(tooltip-text);
        border: none;
        border-radius: {RADIUS_SM}px;
        padding: 4px 8px;
    }}
    """


def build_qss(theme_name: str) -> str:
    """ExcelLens component system. Applied to the main window (not the application) so switches stay bounded."""
    p = PALETTES.get(theme_name, PALETTES["light"])
    chevron = glyph("chevron-down", theme_name)
    chevron_off = glyph("chevron-down-disabled", theme_name)
    chevron_up = glyph("chevron-up", theme_name)
    chevron_right = glyph("chevron-right", theme_name)
    check = glyph("check", theme_name)
    check_accent = glyph("check-accent", theme_name)
    switch_on = glyph("switch-on", theme_name)
    switch_off = glyph("switch-off", theme_name)
    r, rs, rl = RADIUS, RADIUS_SM, RADIUS_LG
    pv, ph = CONTROL_PAD_V, CONTROL_PAD_H
    return f"""
    /* ---------- surfaces ---------- */
    QMainWindow, QDialog, QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget {{
        background-color: {p['bg']};
        color: {p['ink']};
    }}
    QDialog {{ background-color: {p['surface']}; }}
    QFrame#TopBar {{
        background-color: {p['surface']};
        border: none;
        border-bottom: 1px solid {p['divider']};
    }}
    QFrame#Card, QFrame#DropCard, QFrame#InspectorPanel, QFrame#Sidebar, QFrame#LoadingCard {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: {rl}px;
    }}
    QFrame#SubCard {{
        background-color: {p['surface_alt']};
        border: 1px solid {p['divider']};
        border-radius: {r + 2}px;
    }}
    QFrame#DropCard {{ border: 1.5px dashed {p['border_strong']}; border-radius: {rl + 2}px; }}
    QFrame#DropCard[dragActive="true"] {{ border: 1.5px solid {p['accent']}; background-color: {p['selected_bg']}; }}
    QFrame#ErrorBanner {{
        background-color: {p['err_bg']};
        border: 1px solid {p['err_fg']};
        border-radius: {r + 2}px;
    }}
    QFrame#ErrorBanner QLabel {{ background: transparent; color: {p['err_fg']}; }}
    QFrame#DisclaimerBanner, QFrame#ContextStrip {{
        background-color: {p['surface']};
        border: 1px solid {p['divider']};
        border-radius: {r + 2}px;
    }}
    QFrame#WorkingViewBar {{
        background-color: {p['selected_bg']};
        border: 1px solid {p['accent']};
        border-radius: {r + 2}px;
    }}
    QStatusBar {{
        background-color: {p['surface']};
        border-top: 1px solid {p['divider']};
        color: {p['muted']};
    }}
    QStatusBar::item {{ border: none; }}

    /* ---------- typography ---------- */
    QLabel {{ background: transparent; color: {p['ink']}; }}
    QLabel:disabled {{ color: {p['disabled_fg']}; }}
    QLabel#Muted {{ color: {p['muted']}; font-size: 9pt; }}
    QLabel#Mono, QPlainTextEdit#Mono, QTextEdit#Mono, QLineEdit#Mono {{
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 9pt;
    }}
    QLabel#BrandTitle {{ font-size: 22pt; font-weight: 700; }}
    QLabel#TopBrand {{ font-size: 11pt; font-weight: 700; }}
    QLabel#SectionTitle {{ font-size: 11pt; font-weight: 600; }}
    QLabel#LoadingTitle {{ font-size: 12pt; font-weight: 600; }}
    QLabel#KpiValue {{ font-size: 16pt; font-weight: 700; }}
    QLabel#KpiLabel {{ font-size: 8.5pt; color: {p['muted']}; font-weight: 600; }}
    QLabel#VersionPill, QLabel#BadgePill, QLabel#BackendBadge {{
        background-color: {p['selected_bg']};
        color: {p['selected_fg']};
        border: none;
        border-radius: {rs}px;
        padding: 2px 7px;
        font-size: 8.5pt;
        font-weight: 600;
    }}
    QLabel#StageActive {{ color: {p['accent']}; font-weight: 600; }}
    QLabel#StageDone {{ color: {p['teal']}; font-weight: 500; }}
    QLabel#StagePending {{ color: {p['muted']}; }}
    QLabel#CoordBadge {{
        background-color: {p['surface_alt']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: {rs}px;
        padding: 2px 8px;
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 9pt;
        font-weight: 600;
    }}

    /* ---------- buttons: secondary (default), primary, ghost, danger, icon ---------- */
    QPushButton, QToolButton {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: {r}px;
        padding: {pv}px {ph}px;
        min-height: 18px;
        font-weight: 500;
    }}
    QPushButton:hover, QToolButton:hover {{ background-color: {p['hover']}; border-color: {p['border_strong']}; }}
    QPushButton:pressed, QToolButton:pressed {{ background-color: {p['pressed']}; }}
    QPushButton:focus, QToolButton:focus {{ border-color: {p['focus']}; }}
    QPushButton:checked, QToolButton:checked {{
        background-color: {p['selected_bg']};
        border-color: {p['accent']};
        color: {p['selected_fg']};
    }}
    QPushButton:disabled, QToolButton:disabled {{
        background-color: {p['disabled_bg']};
        border-color: {p['divider']};
        color: {p['disabled_fg']};
    }}
    QToolButton::menu-indicator {{ image: none; width: 0px; }}
    QPushButton::menu-indicator {{
        image: url("{chevron}");
        subcontrol-origin: padding;
        subcontrol-position: center right;
        right: 4px;
        width: 14px;
    }}
    QPushButton#PrimaryBtn, QPushButton[variant="primary"] {{
        background-color: {p['accent']};
        color: {p['on_primary']};
        border: 1px solid {p['accent']};
        font-weight: 600;
    }}
    QPushButton#PrimaryBtn:hover, QPushButton[variant="primary"]:hover {{
        background-color: {p['accent_hover']};
        border-color: {p['accent_hover']};
    }}
    QPushButton#PrimaryBtn:pressed, QPushButton[variant="primary"]:pressed {{
        background-color: {p['accent_pressed']};
        border-color: {p['accent_pressed']};
    }}
    QPushButton#PrimaryBtn:focus, QPushButton[variant="primary"]:focus {{ border: 1px solid {p['focus']}; }}
    QPushButton#PrimaryBtn:disabled, QPushButton[variant="primary"]:disabled {{
        background-color: {p['disabled_bg']};
        color: {p['disabled_fg']};
        border-color: {p['divider']};
    }}
    QPushButton[variant="ghost"], QToolButton[variant="ghost"] {{
        background-color: transparent;
        border: 1px solid transparent;
    }}
    QPushButton[variant="ghost"]:hover, QToolButton[variant="ghost"]:hover {{ background-color: {p['hover']}; }}
    QPushButton[variant="ghost"]:pressed, QToolButton[variant="ghost"]:pressed {{ background-color: {p['pressed']}; }}
    QPushButton[variant="ghost"]:focus, QToolButton[variant="ghost"]:focus {{ border-color: {p['focus']}; }}
    QPushButton[variant="ghost"]:checked, QToolButton[variant="ghost"]:checked {{
        background-color: {p['selected_bg']};
        color: {p['selected_fg']};
        border-color: transparent;
    }}
    QPushButton[variant="ghost"]:disabled, QToolButton[variant="ghost"]:disabled {{
        background-color: transparent;
        border-color: transparent;
        color: {p['disabled_fg']};
    }}
    QPushButton[variant="icon"], QToolButton[variant="icon"] {{
        background-color: transparent;
        border: 1px solid transparent;
        padding: 6px;
        min-width: 18px;
        min-height: 18px;
    }}
    QPushButton[variant="icon"]:hover, QToolButton[variant="icon"]:hover {{ background-color: {p['hover']}; }}
    QPushButton[variant="icon"]:pressed, QToolButton[variant="icon"]:pressed {{ background-color: {p['pressed']}; }}
    QPushButton[variant="icon"]:checked, QToolButton[variant="icon"]:checked {{
        background-color: {p['selected_bg']};
        border-color: transparent;
    }}
    QPushButton[variant="icon"]:focus, QToolButton[variant="icon"]:focus {{ border-color: {p['focus']}; }}
    QPushButton[variant="danger"] {{
        background-color: transparent;
        color: {p['danger']};
        border: 1px solid {p['danger']};
    }}
    QPushButton[variant="danger"]:hover {{ background-color: {p['danger_soft']}; color: {p['danger_hover']}; border-color: {p['danger_hover']}; }}
    QPushButton[variant="danger"]:pressed {{ background-color: {p['danger_soft']}; }}
    QPushButton[variant="danger"]:disabled {{ color: {p['disabled_fg']}; border-color: {p['divider']}; }}
    QPushButton#SegmentedBtn {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: {rs + 1}px;
        padding: 4px 10px;
        font-weight: 600;
        color: {p['muted']};
    }}
    QPushButton#SegmentedBtn:hover {{ color: {p['ink']}; background-color: {p['hover']}; }}
    QPushButton#SegmentedBtn:checked {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        color: {p['ink']};
    }}
    QPushButton#LinkBtn {{
        background: transparent;
        border: none;
        color: {p['accent']};
        padding: 2px 4px;
        font-weight: 600;
    }}
    QPushButton#LinkBtn:hover {{ text-decoration: underline; background: transparent; }}
    QPushButton#LinkBtn:disabled {{ color: {p['disabled_fg']}; background: transparent; }}

    /* ---------- inputs, search fields, selectors ---------- */
    QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox {{
        background-color: {p['input_bg']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: {r}px;
        padding: {pv}px 9px;
        selection-background-color: {p['selected_bg']};
        selection-color: {p['selected_fg']};
    }}
    QLineEdit {{ min-height: 18px; }}
    QLineEdit:hover, QPlainTextEdit:hover, QTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
        border-color: {p['border_strong']};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {p['focus']};
    }}
    QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
        background-color: {p['disabled_bg']};
        color: {p['disabled_fg']};
        border-color: {p['divider']};
    }}
    QLineEdit:read-only, QPlainTextEdit:read-only, QTextEdit:read-only {{ background-color: {p['surface']}; }}
    QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
        width: 18px;
        border: none;
        background: transparent;
    }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{chevron_up}"); width: 12px; height: 12px; }}
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
    QComboBox {{
        background-color: {p['input_bg']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: {r}px;
        padding: {pv}px 26px {pv}px 10px;
        min-height: 18px;
        combobox-popup: 0;
    }}
    QComboBox:hover {{ border-color: {p['border_strong']}; }}
    QComboBox:focus {{ border-color: {p['focus']}; }}
    QComboBox:on {{ border-color: {p['accent']}; }}
    QComboBox:disabled {{ background-color: {p['disabled_bg']}; color: {p['disabled_fg']}; border-color: {p['divider']}; }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: center right;
        width: 22px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{ image: url("{chevron}"); width: 14px; height: 14px; }}
    QComboBox::down-arrow:disabled {{ image: url("{chevron_off}"); }}
    QComboBox::down-arrow:on {{ image: url("{chevron_up}"); }}
    QComboBox QAbstractItemView {{
        background-color: {p['popup_bg']};
        color: {p['ink']};
        border: 1px solid {p['border_strong']};
        border-radius: {r}px;
        padding: 4px;
        outline: none;
        selection-background-color: {p['selected_bg']};
        selection-color: {p['selected_fg']};
    }}
    QComboBox QAbstractItemView::item {{
        min-height: 26px;
        padding: 2px 8px;
        border-radius: {rs}px;
        color: {p['ink']};
    }}
    QComboBox QAbstractItemView::item:hover {{ background-color: {p['hover']}; }}
    QComboBox QAbstractItemView::item:selected {{ background-color: {p['selected_bg']}; color: {p['selected_fg']}; }}

    /* ---------- checkbox, radio, switch ---------- */
    QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; color: {p['ink']}; }}
    QCheckBox:disabled, QRadioButton:disabled {{ color: {p['disabled_fg']}; }}
    QCheckBox::indicator, QRadioButton::indicator {{
        width: 16px;
        height: 16px;
        background-color: {p['input_bg']};
        border: 1px solid {p['border_strong']};
    }}
    QCheckBox::indicator {{ border-radius: {rs}px; }}
    QRadioButton::indicator {{ border-radius: 9px; }}
    QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {p['accent']}; }}
    QCheckBox::indicator:checked {{
        background-color: {p['accent']};
        border-color: {p['accent']};
        image: url("{check}");
    }}
    QCheckBox::indicator:indeterminate {{ background-color: {p['accent']}; border-color: {p['accent']}; }}
    QRadioButton::indicator:checked {{
        background-color: {p['input_bg']};
        border: 5px solid {p['accent']};
    }}
    QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
        background-color: {p['disabled_bg']};
        border-color: {p['divider']};
    }}
    QCheckBox[switch="true"]::indicator {{
        width: 32px;
        height: 18px;
        border: none;
        border-radius: 9px;
        background: transparent;
        image: url("{switch_off}");
    }}
    QCheckBox[switch="true"]::indicator:checked {{ image: url("{switch_on}"); background: transparent; }}

    /* ---------- menus ---------- */
    QMenuBar {{ background-color: {p['surface']}; border-bottom: 1px solid {p['divider']}; }}
    QMenuBar::item {{ padding: 5px 10px; border-radius: {rs}px; background: transparent; }}
    QMenuBar::item:selected {{ background-color: {p['hover']}; }}
    QMenu {{
        background-color: {p['popup_bg']};
        color: {p['ink']};
        border: 1px solid {p['border_strong']};
        border-radius: {r + 2}px;
        padding: 4px;
    }}
    QMenu::item {{
        padding: 6px 24px 6px 10px;
        border-radius: {rs}px;
        background: transparent;
        min-width: 140px;
    }}
    QMenu::item:selected {{ background-color: {p['hover']}; color: {p['ink']}; }}
    QMenu::item:disabled {{ color: {p['disabled_fg']}; }}
    QMenu::icon {{ padding-left: 8px; }}
    QMenu::indicator {{ width: 14px; height: 14px; left: 6px; }}
    QMenu::indicator:checked {{ image: url("{check_accent}"); }}
    QMenu::right-arrow {{ image: url("{chevron_right}"); width: 14px; height: 14px; right: 6px; }}
    QMenu::separator {{ height: 1px; background: {p['divider']}; margin: 4px 6px; }}

    /* ---------- tabs and navigation ---------- */
    QTabWidget::pane {{
        border: none;
        border-top: 1px solid {p['divider']};
        background-color: transparent;
        top: -1px;
    }}
    QTabBar {{ background: transparent; qproperty-drawBase: 0; }}
    QTabBar::tab {{
        background: transparent;
        color: {p['muted']};
        border: none;
        border-bottom: 2px solid transparent;
        padding: 7px 14px 6px 14px;
        margin-right: 2px;
        font-weight: 500;
    }}
    QTabBar::tab:hover {{ color: {p['ink']}; border-bottom-color: {p['border_strong']}; }}
    QTabBar::tab:selected {{
        color: {p['ink']};
        border-bottom: 2px solid {p['accent']};
        font-weight: 600;
    }}
    QTabBar::tab:disabled {{ color: {p['disabled_fg']}; }}
    QTabBar::scroller {{ width: 22px; }}
    QListWidget, QListView, QTreeView, QTreeWidget {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: none;
        outline: none;
    }}
    QListWidget::item, QListView::item {{
        padding: 5px 8px;
        border-radius: {r}px;
        margin: 1px 2px;
        color: {p['ink']};
    }}
    QListWidget::item:hover, QListView::item:hover {{ background-color: {p['hover']}; }}
    QListWidget::item:selected, QListView::item:selected {{
        background-color: {p['selected_bg']};
        color: {p['selected_fg']};
        font-weight: 600;
    }}
    QListWidget::item:selected:!active {{ background-color: {p['selected_bg']}; color: {p['selected_fg']}; }}
    QListWidget#CompactList::item {{ padding: 3px 6px; font-size: 9pt; margin: 1px 0px; }}
    QTreeView::item, QTreeWidget::item {{ padding: 3px 4px; }}
    QTreeView::item:hover, QTreeWidget::item:hover {{ background-color: {p['hover']}; }}
    QTreeView::item:selected, QTreeWidget::item:selected {{ background-color: {p['selected_bg']}; color: {p['selected_fg']}; }}

    /* ---------- tables ---------- */
    QTableView, QTableWidget {{
        background-color: {p['surface']};
        alternate-background-color: {p['row_hover']};
        color: {p['ink']};
        gridline-color: {p['divider']};
        border: 1px solid {p['border']};
        border-radius: {r + 2}px;
        selection-background-color: {p['selected_bg']};
        selection-color: {p['selected_fg']};
        outline: none;
    }}
    QTableView:focus, QTableWidget:focus {{ border-color: {p['focus']}; }}
    QTableView::item {{ padding: 0px 6px; }}
    QTableView::item:hover {{ background-color: {p['row_hover']}; }}
    QTableView::item:selected {{ background-color: {p['selected_bg']}; color: {p['selected_fg']}; }}
    QTableCornerButton::section {{
        background-color: {p['grid_header']};
        border: none;
        border-right: 1px solid {p['divider']};
        border-bottom: 1px solid {p['border']};
    }}
    QHeaderView {{ background-color: {p['grid_header']}; border: none; }}
    QHeaderView::section {{
        background-color: {p['grid_header']};
        color: {p['muted']};
        border: none;
        border-right: 1px solid {p['divider']};
        border-bottom: 1px solid {p['border']};
        padding: 5px 8px;
        font-weight: 600;
        font-size: 9pt;
    }}
    QHeaderView::section:hover {{ background-color: {p['hover']}; color: {p['ink']}; }}
    QHeaderView::section:checked {{ color: {p['ink']}; }}
    QHeaderView::up-arrow {{ image: url("{chevron_up}"); width: 12px; height: 12px; }}
    QHeaderView::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}

    /* ---------- progress, splitters, group boxes ---------- */
    QProgressBar {{
        background-color: {p['surface_alt']};
        border: none;
        border-radius: 2px;
        max-height: 4px;
        min-height: 4px;
        text-align: center;
        color: transparent;
    }}
    QProgressBar::chunk {{ background-color: {p['accent']}; border-radius: 2px; }}
    QProgressBar#LoadingProgress {{
        background-color: {p['surface_alt']};
        border: 1px solid {p['divider']};
        border-radius: 4px;
        max-height: 8px;
        min-height: 8px;
    }}
    QProgressBar#LoadingProgress::chunk {{
        background-color: {p['accent']};
        border-radius: 3px;
    }}
    QSplitter::handle {{ background-color: transparent; }}
    QSplitter::handle:horizontal {{ width: 6px; }}
    QSplitter::handle:vertical {{ height: 6px; }}
    QSplitter::handle:hover, QSplitter::handle:pressed {{ background-color: {p['selected_bg']}; }}
    QGroupBox {{
        border: 1px solid {p['divider']};
        border-radius: {r + 2}px;
        margin-top: 14px;
        padding: 10px 8px 8px 8px;
        font-weight: 600;
    }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {p['muted']}; }}
    QDialogButtonBox QPushButton {{ min-width: 72px; }}
    QMessageBox QLabel {{ color: {p['ink']}; }}

    /* ---------- scrollbars: slim, no arrows ---------- */
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 1px; border: none; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 1px 2px; border: none; }}
    QScrollBar::handle:vertical {{ background: {p['scroll_handle']}; min-height: 32px; border-radius: 4px; margin: 0 1px; }}
    QScrollBar::handle:horizontal {{ background: {p['scroll_handle']}; min-width: 32px; border-radius: 4px; margin: 1px 0; }}
    QScrollBar::handle:hover, QScrollBar::handle:pressed {{ background: {p['scroll_hover']}; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::up-arrow, QScrollBar::down-arrow,
    QScrollBar::left-arrow, QScrollBar::right-arrow {{ width: 0px; height: 0px; background: none; border: none; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    QAbstractScrollArea::corner {{ background: transparent; border: none; }}
    """
