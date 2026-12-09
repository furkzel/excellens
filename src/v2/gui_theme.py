"""Restrained desktop Light and Dark themes for ExcelLens V2 Tkinter/ttk shell."""
from __future__ import annotations

from tkinter import ttk
from typing import Any

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "name": "light",
        "bg": "#f1f5f8",
        "surface": "#ffffff",
        "surface_alt": "#f6f9fb",
        "sidebar_bg": "#102838",
        "sidebar_hover": "#193a50",
        "sidebar_active": "#187383",
        "sidebar_fg": "#d7e7ef",
        "sidebar_fg_active": "#ffffff",
        "navy": "#102838",
        "navy2": "#143447",
        "hdr_btn_bg": "#1d4459",
        "hdr_btn_active": "#275873",
        "teal": "#187383",
        "teal_dark": "#0e5866",
        "teal_soft": "#e5f3f6",
        "border": "#d4e1e8",
        "ink": "#142333",
        "muted": "#4b6273",
        "btn_soft_bg": "#e3edf2",
        "btn_soft_fg": "#102838",
        "entry_bg": "#f8fbfc",
        "ok_bg": "#e3f5ec",
        "ok_fg": "#124d2c",
        "warn_bg": "#ffedcb",
        "warn_fg": "#502b07",
        "err_bg": "#fdecea",
        "err_fg": "#8c2318",
        "danger_bg": "#b43c24",
        "danger_fg": "#ffffff",
        "tree_bg": "#ffffff",
        "tree_fg": "#142333",
        "tree_head_bg": "#e8f0f4",
        "tree_head_fg": "#102838",
        "tree_sel_bg": "#187383",
        "tree_sel_fg": "#ffffff",
    },
    "dark": {
        "name": "dark",
        "bg": "#0f1720",
        "surface": "#16222f",
        "surface_alt": "#1c2a3a",
        "sidebar_bg": "#0a1118",
        "sidebar_hover": "#152332",
        "sidebar_active": "#1f8ea1",
        "sidebar_fg": "#b8cad8",
        "sidebar_fg_active": "#ffffff",
        "navy": "#0c1824",
        "navy2": "#1d384d",
        "hdr_btn_bg": "#1a2c3d",
        "hdr_btn_active": "#243d54",
        "teal": "#1f8ea1",
        "teal_dark": "#156d7d",
        "teal_soft": "#173545",
        "border": "#2a3c4e",
        "ink": "#e6eef5",
        "muted": "#9cb1c2",
        "btn_soft_bg": "#223446",
        "btn_soft_fg": "#e6eef5",
        "entry_bg": "#111b26",
        "ok_bg": "#143828",
        "ok_fg": "#8ce0b3",
        "warn_bg": "#423011",
        "warn_fg": "#ffd88a",
        "err_bg": "#471c19",
        "err_fg": "#ffaba3",
        "danger_bg": "#a83228",
        "danger_fg": "#ffffff",
        "tree_bg": "#16222f",
        "tree_fg": "#e6eef5",
        "tree_head_bg": "#1f3042",
        "tree_head_fg": "#e6eef5",
        "tree_sel_bg": "#1f8ea1",
        "tree_sel_fg": "#ffffff",
    },
}

FONTS: dict[str, tuple[Any, ...]] = {
    "title": ("Segoe UI", 14, "bold"),
    "h1": ("Segoe UI", 12, "bold"),
    "h2": ("Segoe UI", 10, "bold"),
    "body": ("Segoe UI", 9),
    "body_bold": ("Segoe UI", 9, "bold"),
    "small": ("Segoe UI", 8),
    "small_bold": ("Segoe UI", 8, "bold"),
    "mono": ("Consolas", 9),
}


def get_theme(name: str) -> dict[str, str]:
    """Return theme palette dictionary, defaulting to light."""
    return THEMES.get(name, THEMES["light"])


def configure_ttk_theme(style: ttk.Style, theme_name: str = "light") -> dict[str, str]:
    """Apply consistent Light or Dark ttk widget styles without heavy visual noise."""
    p = get_theme(theme_name)
    if "clam" in style.theme_names():
        style.theme_use("clam")

    style.configure("TFrame", background=p["bg"])
    style.configure("Card.TFrame", background=p["surface"])
    style.configure("TLabel", background=p["surface"], foreground=p["ink"], font=FONTS["body"])
    style.configure("TScrollbar", background=p["surface_alt"], troughcolor=p["bg"], bordercolor=p["border"])

    style.configure("TNotebook", background=p["surface"], borderwidth=0)
    style.configure(
        "TNotebook.Tab",
        background=p["btn_soft_bg"],
        foreground=p["btn_soft_fg"],
        padding=(10, 5),
        font=FONTS["small_bold"],
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", p["teal"]), ("active", p["teal_soft"])],
        foreground=[("selected", "#ffffff")],
    )

    style.configure(
        "Treeview",
        background=p["tree_bg"],
        foreground=p["tree_fg"],
        fieldbackground=p["tree_bg"],
        bordercolor=p["border"],
        rowheight=24,
        font=FONTS["small"],
    )
    style.configure(
        "Treeview.Heading",
        background=p["tree_head_bg"],
        foreground=p["tree_head_fg"],
        relief="flat",
        font=FONTS["small_bold"],
    )
    style.map(
        "Treeview",
        background=[("selected", p["tree_sel_bg"])],
        foreground=[("selected", p["tree_sel_fg"])],
    )

    style.configure(
        "TCombobox",
        fieldbackground=p["entry_bg"],
        background=p["btn_soft_bg"],
        foreground=p["ink"],
        bordercolor=p["border"],
    )
    return p
