"""Application entry point for ExcelLens 3.1 Workbook Intelligence."""
from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication

from src.version import PRODUCT_NAME, PRODUCT_VERSION

from .ui.main_window import MainWindow


def launch(initial_path: str | Path | None = None, lang: str = "en") -> int:
    """Launch the native PySide6 ExcelLens 3.1 Workbook Intelligence desktop app."""
    if sys.platform == "win32":
        from ctypes import windll
        windll.shell32.SetCurrentProcessExplicitAppUserModelID("ExcelLens.Desktop")
    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QApplication(sys.argv[:1])
    app.setApplicationName(PRODUCT_NAME)
    app.setApplicationVersion(PRODUCT_VERSION)

    window = MainWindow(initial_lang=lang)
    app.setWindowIcon(window.windowIcon())
    window.show()
    if initial_path is not None:
        window.open_input(initial_path)

    return app.exec() if owns_app else 0
