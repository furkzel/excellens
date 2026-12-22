"""Contextual Extract Data dialog for CSV, SQLite, and optional DuckDB."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading
from typing import Any

from PySide6.QtCore import QEventLoop, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from src.storage import authorized_path, is_network, local_scratch, publish_new

from ..diagnostics import classify_runtime_error
from ..export import ExtractionTarget, _sanitize_name, duckdb_available, xlsx_available
from ..i18n import fmt_int, tr
from ..models import SheetSummary, WorkbookOverview
from ..working_view import WorkingViewState


def suggested_path(filename: str) -> str:
    """Offer a location outside the installation without creating any file."""
    from PySide6.QtCore import QStandardPaths
    documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return str((Path(documents) if documents else Path.home()) / Path(filename).name)


def off_gui(fn: Callable[[], Any]) -> Any:
    """Run a blocking share operation on a thread while the window keeps painting."""
    loop = QEventLoop()
    relay = _Relay()
    relay.done.connect(loop.quit, Qt.ConnectionType.QueuedConnection)
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = fn()
        except Exception as exc:
            outcome["error"] = exc
        finally:
            relay.done.emit()

    threading.Thread(target=run, daemon=True).start()
    loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


class _Relay(QObject):
    done = Signal()


def probe_paths(fn: Callable[[], Any], *paths: Path) -> Any:
    """Local checks stay direct. Checks that touch a share leave the GUI thread."""
    return off_gui(fn) if any(is_network(path) for path in paths) else fn()


def same_path(source: Path, destination: Path) -> bool:
    return probe_paths(
        lambda: destination.resolve(strict=False) == source.resolve(strict=False), source, destination,
    )


def save_picture(parent: QWidget, lang: str, destination: Path, write: Callable[[Path], None]) -> None:
    """Write a map or chart. A share receives only a new, complete file."""
    if not is_network(destination):
        write(destination)
        return
    try:
        with local_scratch() as scratch:
            staged = scratch / destination.name
            write(staged)

            def publish() -> None:
                authorized_path(destination)
                publish_new([(staged, destination)])

            off_gui(publish)
    except Exception as exc:
        err = classify_runtime_error(exc, lang)
        QMessageBox.warning(parent, err.title, f"{err.summary}\n\n{err.corrective_action}")


class ExtractDialog(QDialog):
    """Modal dialog collecting explicit sheet/region selection, format, and safety options."""

    def __init__(self, overview: WorkbookOverview, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._overview = overview
        self._lang = lang
        self.selected_targets: list[ExtractionTarget] = []
        self.blueprint_requested = False
        self.selected_format: str = "csv"
        self.selected_destination: Path | None = None
        self.allow_overwrite: bool = False
        self.escape_csv_formulas: bool = True

        self.setWindowTitle(tr(lang, "ext_title"))
        self.resize(560, 520)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        note = QLabel(tr(lang, "ext_scope_note"))
        note.setWordWrap(True)
        lay.addWidget(note)

        self.target_list = QListWidget()
        for sh in overview.sheets:
            if not sh.accessible:
                item = QListWidgetItem(f"{sh.name} — [{sh.restriction_reason}]")
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.target_list.addItem(item)
                continue
            item = QListWidgetItem(f"{sh.name} (Full sheet)")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if sh.index == 0 else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, ExtractionTarget(sheet=sh, region=None))
            self.target_list.addItem(item)
            for reg in sh.regions:
                r_item = QListWidgetItem(f"  ↳ {sh.name} / {reg.name} [{reg.cell_range}]")
                r_item.setFlags(r_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                r_item.setCheckState(Qt.CheckState.Unchecked)
                r_item.setData(Qt.ItemDataRole.UserRole, ExtractionTarget(sheet=sh, region=reg))
                self.target_list.addItem(r_item)
        lay.addWidget(self.target_list, 1)

        fmt_box = QGroupBox(tr(lang, "ext_format"))
        fmt_lay = QVBoxLayout(fmt_box)
        self.rb_csv = QRadioButton(tr(lang, "ext_csv"))
        self.rb_sqlite = QRadioButton(tr(lang, "ext_sqlite"))
        has_duckdb = duckdb_available()
        self.rb_duckdb = QRadioButton(tr(lang, "ext_duckdb" if has_duckdb else "ext_duckdb_unavail"))
        self.rb_duckdb.setEnabled(has_duckdb)
        self.rb_csv.setChecked(True)
        fmt_lay.addWidget(self.rb_csv)
        fmt_lay.addWidget(self.rb_sqlite)
        fmt_lay.addWidget(self.rb_duckdb)
        lay.addWidget(fmt_box)

        self.escape_csv_chk = QCheckBox(tr(lang, "ext_escape_csv"))
        self.escape_csv_chk.setChecked(True)
        self.escape_csv_chk.setToolTip(tr(lang, "ext_escape_csv_tip"))
        self.rb_csv.toggled.connect(self.escape_csv_chk.setEnabled)
        lay.addWidget(self.escape_csv_chk)

        self.schema_note_lbl = QLabel(tr(lang, "ext_schema_note"))
        self.schema_note_lbl.setObjectName("Muted")
        self.schema_note_lbl.setWordWrap(True)
        lay.addWidget(self.schema_note_lbl)

        self.confirm_chk = QCheckBox(tr(lang, "ext_confirm"))
        self.confirm_chk.toggled.connect(self._update_btn)
        lay.addWidget(self.confirm_chk)

        btn_row = QHBoxLayout()
        self.blueprint_btn = QPushButton(tr(lang, "bp_action") + "…")
        self.blueprint_btn.setToolTip(tr(lang, "bp_intro"))
        self.blueprint_btn.clicked.connect(self._on_blueprint)
        btn_row.addWidget(self.blueprint_btn)
        btn_row.addStretch(1)
        cancel_btn = QPushButton(tr(lang, "cancel"))
        cancel_btn.clicked.connect(self.reject)
        self.run_btn = QPushButton(tr(lang, "ext_run"))
        self.run_btn.setObjectName("PrimaryBtn")
        self.run_btn.setEnabled(False)
        self.run_btn.clicked.connect(self._on_run)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.run_btn)
        lay.addLayout(btn_row)

    def _on_blueprint(self) -> None:
        self.blueprint_requested = True
        self.reject()

    def _update_btn(self, checked: bool) -> None:
        self.run_btn.setEnabled(checked)

    def _on_run(self) -> None:
        targets: list[ExtractionTarget] = []
        for idx in range(self.target_list.count()):
            item = self.target_list.item(idx)
            if item.checkState() == Qt.CheckState.Checked:
                tgt = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(tgt, ExtractionTarget):
                    targets.append(tgt)
        if not targets:
            QMessageBox.warning(self, tr(self._lang, "ext_title"), tr(self._lang, "ext_none_selected"))
            return

        if self.rb_sqlite.isChecked():
            fmt = "sqlite"
            dest_str, _ = QFileDialog.getSaveFileName(
                self,
                tr(self._lang, "ext_run"),
                suggested_path(f"{Path(self._overview.file_name).stem}_extracted.sqlite"),
                "SQLite Database (*.sqlite)",
            )
        elif self.rb_duckdb.isChecked():
            fmt = "duckdb"
            dest_str, _ = QFileDialog.getSaveFileName(
                self,
                tr(self._lang, "ext_run"),
                suggested_path(f"{Path(self._overview.file_name).stem}_extracted.duckdb"),
                "DuckDB Database (*.duckdb)",
            )
        else:
            fmt = "csv"
            dest_str = QFileDialog.getExistingDirectory(self, tr(self._lang, "ext_run"))

        if not dest_str:
            return
        dest_path = Path(dest_str)
        if same_path(self._overview.source_path, dest_path):
            QMessageBox.warning(self, tr(self._lang, "ext_title"), tr(self._lang, "ext_source_collision"))
            return

        allow_replace = False
        exists = probe_paths(dest_path.exists, dest_path)
        if is_network(dest_path):
            if exists and fmt != "csv":
                QMessageBox.warning(self, tr(self._lang, "ext_title"), tr(self._lang, "ext_network_exists"))
                return
        elif fmt in ("sqlite", "duckdb") and exists:
            ans = QMessageBox.question(
                self,
                tr(self._lang, "ext_title"),
                tr(self._lang, "ext_overwrite_confirm", path=dest_path.name),
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            allow_replace = True
        elif fmt == "csv" and exists:
            used: set[str] = set()
            conflicts: list[str] = []
            for idx, tgt in enumerate(targets, start=1):
                base = _sanitize_name(tgt.label, f"sheet_{idx}")
                fname = f"{base}.csv"
                while fname.lower() in used:
                    fname = f"{base}_{idx}.csv"
                used.add(fname.lower())
                if (dest_path / fname).exists():
                    conflicts.append(fname)
            if conflicts:
                ans = QMessageBox.question(
                    self,
                    tr(self._lang, "ext_title"),
                    tr(self._lang, "ext_overwrite_confirm", path=", ".join(conflicts[:4])),
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                allow_replace = True

        self.selected_targets = targets
        self.selected_format = fmt
        self.selected_destination = dest_path
        self.allow_overwrite = allow_replace
        self.escape_csv_formulas = self.escape_csv_chk.isChecked()
        self.accept()


class ExportViewDialog(QDialog):
    """Explicit Export Current Working View dialog (CSV, Values-Only XLSX, SQLite, optional DuckDB)."""

    def __init__(
        self,
        overview: WorkbookOverview,
        sheet: SheetSummary,
        state: WorkingViewState,
        matched_rows: int,
        inspected_rows: int,
        scope_truncated: bool,
        lang: str = "en",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._overview = overview
        self._sheet = sheet
        self._state = state
        self._lang = lang
        self.selected_format: str = "csv"
        self.selected_destination: Path | None = None
        self.include_source_row: bool = True
        self.allow_overwrite: bool = False
        self.escape_csv_formulas: bool = True

        self.setWindowTitle(tr(lang, "ev_title"))
        self.resize(520, 440)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        note = QLabel(tr(lang, "ev_scope_note"))
        note.setWordWrap(True)
        lay.addWidget(note)

        scope_str = (
            f"{sheet.name} · {fmt_int(lang, matched_rows)} / {fmt_int(lang, inspected_rows)} rows"
            if lang != "tr"
            else f"{sheet.name} · {fmt_int(lang, matched_rows)} / {fmt_int(lang, inspected_rows)} satır"
        )
        if scope_truncated:
            scope_str += " (" + tr(lang, "wv_truncated_note", limit=fmt_int(lang, inspected_rows)) + ")"
        scope_lbl = QLabel(scope_str)
        scope_lbl.setObjectName("Muted")
        scope_lbl.setWordWrap(True)
        lay.addWidget(scope_lbl)

        fmt_box = QGroupBox(tr(lang, "ext_format"))
        fmt_lay = QVBoxLayout(fmt_box)
        self.rb_csv = QRadioButton(tr(lang, "ext_csv"))
        self.rb_xlsx = QRadioButton(tr(lang, "ev_xlsx_values"))
        has_xlsx = xlsx_available()
        self.rb_xlsx.setEnabled(has_xlsx)
        self.rb_sqlite = QRadioButton(tr(lang, "ext_sqlite"))
        has_duck = duckdb_available()
        self.rb_duck = QRadioButton(tr(lang, "ext_duckdb" if has_duck else "ext_duckdb_unavail"))
        self.rb_duck.setEnabled(has_duck)
        self.rb_csv.setChecked(True)
        fmt_lay.addWidget(self.rb_csv)
        fmt_lay.addWidget(self.rb_xlsx)
        fmt_lay.addWidget(self.rb_sqlite)
        fmt_lay.addWidget(self.rb_duck)
        lay.addWidget(fmt_box)

        self.prov_chk = QCheckBox(tr(lang, "ev_include_row_col"))
        self.prov_chk.setChecked(True)
        lay.addWidget(self.prov_chk)

        self.escape_csv_chk = QCheckBox(tr(lang, "ext_escape_csv"))
        self.escape_csv_chk.setChecked(True)
        self.rb_csv.toggled.connect(self.escape_csv_chk.setEnabled)
        lay.addWidget(self.escape_csv_chk)

        self.confirm_chk = QCheckBox(tr(lang, "ev_confirm"))
        self.confirm_chk.toggled.connect(lambda ch: self.run_btn.setEnabled(ch))
        lay.addWidget(self.confirm_chk)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton(tr(lang, "cancel"))
        cancel_btn.clicked.connect(self.reject)
        self.run_btn = QPushButton(tr(lang, "ev_run"))
        self.run_btn.setObjectName("PrimaryBtn")
        self.run_btn.setEnabled(False)
        self.run_btn.clicked.connect(self._on_run)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.run_btn)
        lay.addLayout(btn_row)

    def _on_run(self) -> None:
        stem = _sanitize_name(f"{Path(self._overview.file_name).stem}_{self._sheet.name}_view", "working_view")
        if self.rb_xlsx.isChecked():
            fmt = "xlsx"
            dest_str, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ev_run"), suggested_path(f"{stem}.xlsx"), "Excel Values (*.xlsx)")
        elif self.rb_sqlite.isChecked():
            fmt = "sqlite"
            dest_str, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ev_run"), suggested_path(f"{stem}.sqlite"), "SQLite Database (*.sqlite)")
        elif self.rb_duck.isChecked():
            fmt = "duckdb"
            dest_str, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ev_run"), suggested_path(f"{stem}.duckdb"), "DuckDB Database (*.duckdb)")
        else:
            fmt = "csv"
            dest_str, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "ev_run"), suggested_path(f"{stem}.csv"), "CSV (*.csv)")

        if not dest_str:
            return
        dest_path = Path(dest_str)
        if same_path(self._overview.source_path, dest_path):
            QMessageBox.warning(self, tr(self._lang, "ev_title"), tr(self._lang, "ext_source_collision"))
            return

        allow_replace = False
        if probe_paths(dest_path.exists, dest_path):
            if is_network(dest_path):
                QMessageBox.warning(self, tr(self._lang, "ev_title"), tr(self._lang, "ext_network_exists"))
                return
            ans = QMessageBox.question(
                self,
                tr(self._lang, "ev_title"),
                tr(self._lang, "ext_overwrite_confirm", path=dest_path.name),
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            allow_replace = True

        self.selected_format = fmt
        self.selected_destination = dest_path
        self.include_source_row = self.prov_chk.isChecked()
        self.allow_overwrite = allow_replace
        self.escape_csv_formulas = self.escape_csv_chk.isChecked()
        self.accept()
