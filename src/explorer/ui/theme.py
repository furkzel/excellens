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


def apply_palette(app: Any, theme_name: str) -> None:
    """Align Qt's native QPalette with Glacier or Midnight tokens."""
    from PySide6.QtGui import QColor, QPalette

    p = PALETTES.get(theme_name, PALETTES["light"])
    pal = app.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(p["bg"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(p["ink"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(p["surface"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(p["surface_alt"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(p["ink"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(p["surface"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(p["ink"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(p["grid_sel"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(p["ink"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(p["surface_alt"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(p["ink"]))
    app.setPalette(pal)


def build_qss(theme_name: str) -> str:
    """Return Precision Bento QSS stylesheet with modern slim scrollbars and clean popups."""
    p = PALETTES.get(theme_name, PALETTES["light"])
    return f"""
    QWidget {{
        background-color: {p['bg']};
        color: {p['ink']};
        font-family: "Segoe UI", system-ui, sans-serif;
        font-size: 10pt;
    }}
    QMainWindow, QDialog {{
        background-color: {p['bg']};
    }}
    QFrame#TopBar {{
        background-color: {p['surface']};
        border-bottom: 1px solid {p['border']};
    }}
    QFrame#Card, QFrame#DropCard, QFrame#InspectorPanel, QFrame#Sidebar {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 10px;
    }}
    QFrame#SubCard {{
        background-color: {p['surface_alt']};
        border: 1px solid {p['border']};
        border-radius: 8px;
    }}
    QFrame#DropCard {{
        border: 2px dashed {p['border_strong']};
        border-radius: 12px;
    }}
    QFrame#DropCard[dragActive="true"] {{
        border: 2px solid {p['accent']};
        background-color: {p['accent_soft']};
    }}
    QFrame#ErrorBanner {{
        background-color: {p['err_bg']};
        border: 1px solid {p['err_fg']};
        border-radius: 8px;
    }}
    QFrame#ErrorBanner QLabel {{
        background: transparent;
        color: {p['err_fg']};
    }}
    QFrame#DisclaimerBanner, QFrame#ContextStrip, QFrame#WorkingViewBar {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 8px;
    }}
    QFrame#WorkingViewBar {{
        background-color: {p['accent_soft']};
        border: 1px solid {p['accent']};
    }}
    QLabel {{
        background: transparent;
    }}
    QLabel#Muted {{
        color: {p['muted']};
        font-size: 9pt;
    }}
    QLabel#Mono {{
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 9.5pt;
    }}
    QLabel#BrandTitle {{
        font-size: 24pt;
        font-weight: 700;
        letter-spacing: -0.5px;
    }}
    QLabel#TopBrand {{
        font-size: 11.5pt;
        font-weight: 700;
    }}
    QLabel#VersionPill, QLabel#BadgePill {{
        background-color: {p['accent_soft']};
        color: {p['accent']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        padding: 2px 8px;
        font-size: 8.5pt;
        font-weight: 600;
    }}
    QLabel#CoordBadge {{
        background-color: {p['accent_soft']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        padding: 2px 8px;
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 9.5pt;
        font-weight: 700;
    }}
    QLabel#SectionTitle {{
        font-size: 11.5pt;
        font-weight: 600;
    }}
    QLabel#KpiValue {{
        font-size: 16pt;
        font-weight: 700;
    }}
    QLabel#KpiLabel {{
        font-size: 8.5pt;
        color: {p['muted']};
        font-weight: 600;
    }}
    QPushButton, QToolButton {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: 7px;
        padding: 5px 11px;
        min-height: 20px;
        font-weight: 500;
    }}
    QToolButton::menu-indicator {{
        image: none;
        width: 0px;
    }}
    QPushButton:hover, QToolButton:hover {{
        background-color: {p['surface_alt']};
        border-color: {p['border_strong']};
    }}
    QPushButton:checked, QToolButton:checked {{
        background-color: {p['accent_soft']};
        border-color: {p['accent']};
        color: {p['ink']};
        font-weight: 600;
    }}
    QPushButton:disabled, QToolButton:disabled {{
        color: {p['muted']};
        background-color: {p['surface_alt']};
    }}
    QPushButton#PrimaryBtn {{
        background-color: {p['accent']};
        color: {p['on_primary']};
        border: 1px solid {p['accent']};
        font-weight: 600;
        padding: 6px 14px;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {p['accent_hover']};
        border-color: {p['accent_hover']};
    }}
    QPushButton#PrimaryBtn:disabled {{
        background-color: {p['surface_alt']};
        color: {p['muted']};
        border-color: {p['border']};
    }}
    QPushButton#SegmentedBtn {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 4px 11px;
        font-weight: 600;
        color: {p['muted']};
    }}
    QPushButton#SegmentedBtn:checked {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        color: {p['ink']};
    }}
    QPushButton#LinkBtn {{
        background: transparent;
        border: none;
        color: {p['accent']};
        padding: 2px 6px;
        font-weight: 600;
    }}
    QPushButton#LinkBtn:hover {{
        text-decoration: underline;
        background-color: {p['accent_soft']};
    }}
    QLineEdit, QPlainTextEdit, QTextEdit {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: 7px;
        padding: 5px 9px;
        selection-background-color: {p['grid_sel']};
        selection-color: {p['ink']};
    }}
    QPlainTextEdit#Mono, QTextEdit#Mono, QLineEdit#Mono {{
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 9pt;
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus {{
        border: 1.5px solid {p['accent']};
    }}
    QComboBox {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: 7px;
        padding: 5px 28px 5px 10px;
        min-height: 20px;
    }}
    QComboBox:hover {{
        border-color: {p['border_strong']};
        background-color: {p['surface_alt']};
    }}
    QComboBox:focus, QComboBox:on {{
        border: 1.5px solid {p['accent']};
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border-left: 1px solid {p['border']};
        border-top-right-radius: 7px;
        border-bottom-right-radius: 7px;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        width: 0px;
        height: 0px;
        border-left: 4px solid transparent;
        border-right: 4px solid transparent;
        border-top: 5px solid {p['muted']};
    }}
    QComboBox QAbstractItemView {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border_strong']};
        border-radius: 7px;
        padding: 4px;
        outline: none;
        selection-background-color: {p['grid_sel']};
        selection-color: {p['ink']};
    }}
    QComboBox QAbstractItemView::item {{
        min-height: 26px;
        padding: 4px 10px;
        border-radius: 5px;
    }}
    QMenu {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border_strong']};
        border-radius: 8px;
        padding: 5px;
    }}
    QMenu::item {{
        padding: 6px 14px;
        border-radius: 5px;
    }}
    QMenu::item:selected {{
        background-color: {p['grid_sel']};
        color: {p['ink']};
    }}
    QMenu::separator {{
        height: 1px;
        background: {p['border']};
        margin: 4px 8px;
    }}
    QCheckBox {{
        spacing: 6px;
        background: transparent;
    }}
    QTabWidget::pane {{
        border: 1px solid {p['border']};
        border-radius: 8px;
        background-color: {p['surface']};
        top: -1px;
    }}
    QTabBar::tab {{
        background-color: {p['surface_alt']};
        color: {p['muted']};
        border: 1px solid {p['border']};
        border-bottom: none;
        padding: 7px 16px;
        margin-right: 4px;
        border-top-left-radius: 7px;
        border-top-right-radius: 7px;
        font-weight: 500;
    }}
    QTabBar::tab:hover {{
        color: {p['ink']};
    }}
    QTabBar::tab:selected {{
        background-color: {p['surface']};
        color: {p['ink']};
        font-weight: 600;
    }}
    QListWidget {{
        background-color: {p['surface']};
        border: none;
        outline: none;
    }}
    QListWidget::item {{
        padding: 6px 8px;
        border-radius: 6px;
        margin: 1px 2px;
    }}
    QListWidget::item:hover {{
        background-color: {p['surface_alt']};
    }}
    QListWidget::item:selected {{
        background-color: {p['grid_sel']};
        color: {p['ink']};
        font-weight: 600;
    }}
    QListWidget#CompactList::item {{
        padding: 3px 6px;
        font-size: 9pt;
        margin: 1px 0px;
    }}
    QTableView, QTableWidget {{
        background-color: {p['surface']};
        alternate-background-color: {p['bg']};
        gridline-color: {p['border']};
        border: 1px solid {p['border']};
        border-radius: 7px;
        selection-background-color: {p['grid_sel']};
        selection-color: {p['ink']};
        outline: none;
    }}
    QTableCornerButton::section {{
        background-color: {p['grid_header']};
        border: none;
        border-right: 1px solid {p['border']};
        border-bottom: 1px solid {p['border']};
    }}
    QHeaderView::section {{
        background-color: {p['grid_header']};
        color: {p['muted']};
        border: none;
        border-right: 1px solid {p['border']};
        border-bottom: 1px solid {p['border']};
        padding: 5px 8px;
        font-weight: 600;
        font-size: 9pt;
    }}
    QHeaderView::section:hover {{
        background-color: {p['surface_alt']};
        color: {p['ink']};
    }}
    QStatusBar {{
        background-color: {p['surface']};
        border-top: 1px solid {p['border']};
    }}
    QSplitter::handle {{
        background-color: transparent;
    }}
    QSplitter::handle:horizontal {{
        width: 5px;
    }}
    QSplitter::handle:vertical {{
        height: 5px;
    }}
    QSplitter::handle:hover {{
        background-color: {p['accent']};
    }}
    QToolTip {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border_strong']};
        border-radius: 6px;
        padding: 5px 8px;
    }}

    /* Modern slim scrollbars — zero legacy arrows or checkerboard corners */
    QScrollBar:vertical {{
        background: {p['scroll_track']};
        width: 10px;
        margin: 0px;
        border: none;
        border-radius: 5px;
    }}
    QScrollBar::handle:vertical {{
        background: {p['scroll_handle']};
        min-height: 28px;
        border-radius: 5px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed {{
        background: {p['scroll_hover']};
    }}
    QScrollBar:horizontal {{
        background: {p['scroll_track']};
        height: 10px;
        margin: 0px;
        border: none;
        border-radius: 5px;
    }}
    QScrollBar::handle:horizontal {{
        background: {p['scroll_handle']};
        min-width: 28px;
        border-radius: 5px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed {{
        background: {p['scroll_hover']};
    }}
    QScrollBar::add-line, QScrollBar::sub-line,
    QScrollBar::up-arrow, QScrollBar::down-arrow,
    QScrollBar::left-arrow, QScrollBar::right-arrow {{
        width: 0px;
        height: 0px;
        background: none;
        border: none;
    }}
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
    }}
    QAbstractScrollArea::corner {{
        background: transparent;
        border: none;
    }}
    """
