"""Compact dialog for the Reconstruction Blueprint. Every default is already selected."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..reconstruction import EXACT, MAX_RELATED, BlueprintResult
from .extract_dialog import probe_paths, same_path, suggested_path


class BlueprintDialog(QDialog):
    """Choose optional related workbooks and one new ZIP file."""

    def __init__(self, source: Path, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source, self._lang = source, lang
        self.related: list[Path] = []
        self.selected_destination: Path | None = None
        self.setWindowTitle(tr(lang, "bp_title"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        for key, name in (("bp_intro", ""), ("bp_privacy", "Muted")):
            label = QLabel(tr(lang, key))
            label.setWordWrap(True)
            label.setObjectName(name)
            lay.addWidget(label)
        self.related_btn = QPushButton(tr(lang, "bp_related"))
        self.related_btn.clicked.connect(self._add_related)
        self.clear_btn = QPushButton(tr(lang, "bp_related_clear"))
        self.clear_btn.clicked.connect(self._clear_related)
        row = QHBoxLayout()
        row.addWidget(self.related_btn)
        row.addWidget(self.clear_btn)
        row.addStretch(1)
        lay.addLayout(row)
        self.related_list = QListWidget()
        self.related_list.setMaximumHeight(90)
        lay.addWidget(self.related_list)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton(tr(lang, "cancel"))
        cancel.clicked.connect(self.reject)
        self.run_btn = QPushButton(tr(lang, "bp_run"))
        self.run_btn.setObjectName("PrimaryBtn")
        self.run_btn.setDefault(True)
        self.run_btn.clicked.connect(self._choose_destination)
        buttons.addWidget(cancel)
        buttons.addWidget(self.run_btn)
        lay.addLayout(buttons)
        self._show_related()

    def _show_related(self) -> None:
        self.related_list.clear()
        self.related_list.addItems([path.name for path in self.related])
        self.related_list.setVisible(bool(self.related))
        self.clear_btn.setVisible(bool(self.related))

    def _add_related(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(
            self, tr(self._lang, "bp_related"), str(self._source.parent), "Excel (*.xlsx *.xlsm)")
        chosen = [Path(name) for name in names]
        self.related = list(dict.fromkeys([*self.related, *(p for p in chosen if not same_path(self._source, p))]))
        if len(self.related) > MAX_RELATED:
            self.related = self.related[:MAX_RELATED]
            QMessageBox.information(self, tr(self._lang, "bp_title"), tr(self._lang, "bp_related_limit", limit=MAX_RELATED))
        self._show_related()

    def _clear_related(self) -> None:
        self.related = []
        self._show_related()

    def _choose_destination(self) -> None:
        name, _ = QFileDialog.getSaveFileName(
            self, tr(self._lang, "bp_action"), suggested_path("Reconstruction_Blueprint.zip"), "ZIP (*.zip)",
            options=QFileDialog.Option.DontConfirmOverwrite)
        if not name:
            return
        path = Path(name)
        if path.suffix.casefold() != ".zip":
            path = path.with_name(path.name + ".zip")
        if probe_paths(path.exists, path):
            QMessageBox.warning(self, tr(self._lang, "bp_title"), tr(self._lang, "bp_exists"))
            return
        self.selected_destination = path
        self.accept()


def show_blueprint_result(parent: QWidget, lang: str, result: BlueprintResult) -> None:
    text = [tr(lang, "bp_done", path=str(result.output_path)), "",
            tr(lang, "bp_summary", books=result.workbooks, sheets=result.sheets,
               formulas=result.formula_families, relations=result.relationships),
            tr(lang, "bp_status_exact" if result.coverage_status == EXACT else "bp_status_partial")]
    if result.unselected:
        text.append(tr(lang, "bp_unselected", count=result.unselected))
    if result.unlinked:
        text.append(tr(lang, "bp_unlinked", count=result.unlinked))
    if result.limited:
        text.append(tr(lang, "bp_limited"))
    text += ["", tr(lang, "bp_review")]
    box = QMessageBox(QMessageBox.Icon.Information, tr(lang, "bp_title"), "\n".join(text), parent=parent)
    folder = box.addButton(tr(lang, "bp_open_folder"), QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Ok)
    box.exec()
    if box.clickedButton() is folder:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.output_path.parent)))
