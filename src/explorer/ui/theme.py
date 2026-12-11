"""Minimalist corporate Light and Dark Qt stylesheets and palette tokens."""
from __future__ import annotations

PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#F5F7FA",
        "surface": "#FFFFFF",
        "surface_alt": "#EEF2F6",
        "border": "#D8E0EA",
        "ink": "#162230",
        "muted": "#5A6B7C",
        "accent": "#0F6CBD",
        "accent_hover": "#0C5AA0",
        "accent_soft": "#E6F1FA",
        "teal": "#0E7490",
        "ok_bg": "#E7F6EC",
        "ok_fg": "#14532D",
        "warn_bg": "#FEF3C7",
        "warn_fg": "#78350F",
        "err_bg": "#FEE2E2",
        "err_fg": "#7F1D1D",
        "grid_sel": "#DBEAFE",
        "grid_header": "#F0F4F8",
        "formula_fg": "#0E7490",
        "node_data_bg": "#E8F4F8",
        "node_data_fg": "#0E7490",
        "node_param_bg": "#EEF2FF",
        "node_param_fg": "#3730A3",
        "node_calc_bg": "#E6F1FA",
        "node_calc_fg": "#0F6CBD",
        "node_summary_bg": "#E7F6EC",
        "node_summary_fg": "#14532D",
        "node_pivot_bg": "#F3E8FF",
        "node_pivot_fg": "#6B21A8",
        "node_doc_bg": "#F1F5F9",
        "node_doc_fg": "#475569",
        "node_general_bg": "#F8FAFC",
        "node_general_fg": "#64748B",
        "node_external_bg": "#FEF3C7",
        "node_external_fg": "#92400E",
        "node_restricted_bg": "#FEE2E2",
        "node_restricted_fg": "#991B1B",
        "matrix_low": "#DBEAFE",
        "matrix_mid": "#93C5FD",
        "matrix_high": "#2563EB",
        "health_good_bg": "#E7F6EC",
        "health_good_fg": "#14532D",
        "health_mid_bg": "#FEF3C7",
        "health_mid_fg": "#78350F",
        "health_low_bg": "#FEE2E2",
        "health_low_fg": "#7F1D1D",
        "manual_badge": "#D97706",
    },
    "dark": {
        "bg": "#11161D",
        "surface": "#18202A",
        "surface_alt": "#1F2935",
        "border": "#2D3A4A",
        "ink": "#E6EDF3",
        "muted": "#93A3B5",
        "accent": "#3B9AE1",
        "accent_hover": "#58ACE8",
        "accent_soft": "#1B3248",
        "teal": "#22B8CF",
        "ok_bg": "#133524",
        "ok_fg": "#7CE2A7",
        "warn_bg": "#3A2B12",
        "warn_fg": "#FCD34D",
        "err_bg": "#3E181B",
        "err_fg": "#FCA5A5",
        "grid_sel": "#1F3B57",
        "grid_header": "#1D2632",
        "formula_fg": "#4DD4E8",
        "node_data_bg": "#15323E",
        "node_data_fg": "#38BDF8",
        "node_param_bg": "#23254A",
        "node_param_fg": "#A5B4FC",
        "node_calc_bg": "#1B3248",
        "node_calc_fg": "#58ACE8",
        "node_summary_bg": "#133524",
        "node_summary_fg": "#7CE2A7",
        "node_pivot_bg": "#2E1F42",
        "node_pivot_fg": "#D8B4FE",
        "node_doc_bg": "#222B36",
        "node_doc_fg": "#94A3B8",
        "node_general_bg": "#1E2630",
        "node_general_fg": "#94A3B8",
        "node_external_bg": "#3A2B12",
        "node_external_fg": "#FCD34D",
        "node_restricted_bg": "#3E181B",
        "node_restricted_fg": "#FCA5A5",
        "matrix_low": "#1B3248",
        "matrix_mid": "#1D4ED8",
        "matrix_high": "#3B82F6",
        "health_good_bg": "#133524",
        "health_good_fg": "#7CE2A7",
        "health_mid_bg": "#3A2B12",
        "health_mid_fg": "#FCD34D",
        "health_low_bg": "#3E181B",
        "health_low_fg": "#FCA5A5",
        "manual_badge": "#F59E0B",
    },
}


def build_qss(theme_name: str) -> str:
    """Return a clean, high-DPI-friendly QSS stylesheet for Light or Dark mode."""
    p = PALETTES.get(theme_name, PALETTES["light"])
    return f"""
    QWidget {{
        background-color: {p['bg']};
        color: {p['ink']};
        font-family: "Segoe UI", "Inter", system-ui, sans-serif;
        font-size: 9.5pt;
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
        border-radius: 8px;
    }}
    QFrame#DropCard {{
        border: 2px dashed {p['border']};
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
    QFrame#DisclaimerBanner {{
        background-color: {p['surface_alt']};
        border: 1px solid {p['border']};
        border-radius: 6px;
    }}
    QLabel {{
        background: transparent;
    }}
    QLabel#Muted {{
        color: {p['muted']};
    }}
    QLabel#BrandTitle {{
        font-size: 22pt;
        font-weight: 700;
        letter-spacing: -0.5px;
    }}
    QLabel#TopBrand {{
        font-size: 11.5pt;
        font-weight: 700;
    }}
    QLabel#VersionPill {{
        background-color: {p['accent_soft']};
        color: {p['accent']};
        border-radius: 4px;
        padding: 2px 7px;
        font-size: 8.5pt;
        font-weight: 600;
    }}
    QLabel#SectionTitle {{
        font-size: 11pt;
        font-weight: 600;
    }}
    QLabel#KpiValue {{
        font-size: 15pt;
        font-weight: 700;
    }}
    QLabel#KpiLabel {{
        font-size: 8.5pt;
        color: {p['muted']};
    }}
    QPushButton {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        padding: 6px 12px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {p['surface_alt']};
    }}
    QPushButton:disabled {{
        color: {p['muted']};
        background-color: {p['bg']};
    }}
    QPushButton#PrimaryBtn {{
        background-color: {p['accent']};
        color: #FFFFFF;
        border: 1px solid {p['accent']};
        font-weight: 600;
        padding: 7px 16px;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {p['accent_hover']};
    }}
    QPushButton#PrimaryBtn:disabled {{
        background-color: {p['surface_alt']};
        color: {p['muted']};
        border-color: {p['border']};
    }}
    QLineEdit, QComboBox, QTextEdit {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        padding: 5px 8px;
    }}
    QLineEdit:focus, QComboBox:focus {{
        border-color: {p['accent']};
    }}
    QTabWidget::pane {{
        border: 1px solid {p['border']};
        border-radius: 6px;
        background-color: {p['surface']};
        top: -1px;
    }}
    QTabBar::tab {{
        background-color: {p['surface_alt']};
        color: {p['muted']};
        border: 1px solid {p['border']};
        border-bottom: none;
        padding: 7px 16px;
        margin-right: 3px;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        font-weight: 500;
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
        padding: 7px 8px;
        border-radius: 5px;
        margin: 1px 4px;
    }}
    QListWidget::item:selected {{
        background-color: {p['accent_soft']};
        color: {p['ink']};
        font-weight: 600;
    }}
    QTableView, QTableWidget {{
        background-color: {p['surface']};
        alternate-background-color: {p['bg']};
        gridline-color: {p['border']};
        border: 1px solid {p['border']};
        selection-background-color: {p['grid_sel']};
        selection-color: {p['ink']};
    }}
    QHeaderView::section {{
        background-color: {p['grid_header']};
        color: {p['muted']};
        border: none;
        border-right: 1px solid {p['border']};
        border-bottom: 1px solid {p['border']};
        padding: 4px 6px;
        font-weight: 600;
        font-size: 8.5pt;
    }}
    QStatusBar {{
        background-color: {p['surface']};
        border-top: 1px solid {p['border']};
    }}
    QSplitter::handle {{
        background-color: {p['border']};
    }}
    """
