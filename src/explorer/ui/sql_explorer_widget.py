"""Compact contextual Read-Only Local SQL Explorer dialog for Data Studio."""
from __future__ import annotations

from src.storage import is_network

from .extract_dialog import off_gui, suggested_path

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..diagnostics import classify_runtime_error
from ..export import duckdb_available
from ..i18n import tr
from ..session import RegionDataset
from ..sql_explorer import (
    SqlQueryResult,
    SqlSchemaTable,
    build_example_queries,
    export_sql_result_csv,
    inspect_sql_schema,
)


class SqlExplorerDialog(QDialog):
    """Contextual read-only SQLite / optional DuckDB query tool over authorized ExcelLens datasets or exports."""

    query_requested = Signal(str, str, object, object, int)  # engine, sql, db_path, datasets, max_rows
    cancel_requested = Signal()

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._datasets: dict[str, RegionDataset] = {}
        self._db_path: Path | None = None
        self._schema: list[SqlSchemaTable] = []
        self._last_result: SqlQueryResult | None = None

        self.setWindowTitle(tr(lang, "sql_title"))
        self.resize(940, 620)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        # Header controls
        top = QHBoxLayout()
        self.note_lbl = QLabel(tr(lang, "sql_readonly_note"))
        self.note_lbl.setObjectName("Muted")
        self.note_lbl.setWordWrap(True)

        self.engine_combo = QComboBox()
        self.engine_combo.addItem("SQLite (Read-Only)", "sqlite")
        if duckdb_available():
            self.engine_combo.addItem("DuckDB (Read-Only)", "duckdb")
        self.engine_combo.currentIndexChanged.connect(self._reload_schema)

        self.src_combo = QComboBox()
        self.src_combo.addItem("Active Workbook Datasets", "datasets")
        self.src_combo.currentIndexChanged.connect(self._on_source_changed)

        self.open_db_btn = QPushButton("Open Exported DB...")
        self.open_db_btn.clicked.connect(self._browse_db)

        top.addWidget(self.note_lbl, 1)
        top.addWidget(QLabel("Engine:"))
        top.addWidget(self.engine_combo)
        top.addWidget(self.src_combo)
        top.addWidget(self.open_db_btn)
        lay.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)

        # Left schema tree
        left_card = QFrame()
        left_card.setObjectName("Card")
        llay = QVBoxLayout(left_card)
        llay.setContentsMargins(8, 8, 8, 8)
        llay.addWidget(QLabel("Schema"))
        self.schema_tree = QTreeWidget()
        self.schema_tree.setHeaderLabels(["Table / Column", "Type"])
        self.schema_tree.itemDoubleClicked.connect(self._on_schema_item_dbl)
        llay.addWidget(self.schema_tree, 1)
        split.addWidget(left_card)

        # Right SQL editor + results
        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(6)

        ex_row = QHBoxLayout()
        self.ex_container = ex_row
        self.ex_btns: list[QPushButton] = []
        ex_row.addWidget(QLabel("Examples:"))
        ex_row.addStretch(1)
        rlay.addLayout(ex_row)

        self.sql_edit = QPlainTextEdit()
        self.sql_edit.setObjectName("Mono")
        self.sql_edit.setMaximumHeight(130)
        self.sql_edit.setPlaceholderText("SELECT * FROM ... LIMIT 100;")
        rlay.addWidget(self.sql_edit)

        act_row = QHBoxLayout()
        self.run_btn = QPushButton(tr(lang, "sql_run"))
        self.run_btn.setObjectName("PrimaryBtn")
        self.run_btn.clicked.connect(self._on_run)
        self.cancel_btn = QPushButton(tr(lang, "cancel"))
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        self.export_btn = QPushButton(tr(lang, "sql_export"))
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self._on_export)
        self.status_lbl = QLabel("Ready")
        self.status_lbl.setObjectName("Muted")
        act_row.addWidget(self.run_btn)
        act_row.addWidget(self.cancel_btn)
        act_row.addWidget(self.status_lbl, 1)
        act_row.addWidget(self.export_btn)
        rlay.addLayout(act_row)

        self.res_table = QTableWidget(0, 0)
        self.res_table.setAlternatingRowColors(True)
        self.res_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        rlay.addWidget(self.res_table, 1)

        split.addWidget(right)
        split.setSizes([250, 670])
        lay.addWidget(split, 1)

    def begin_loading(self) -> None:
        self._last_result = None
        self._datasets = {}
        self.res_table.clear()
        self.schema_tree.clear()
        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.export_btn.setEnabled(False)
        self.status_lbl.setText(tr(self._lang, "stage_page"))

    def set_datasets(self, datasets: dict[str, RegionDataset]) -> None:
        self.run_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.status_lbl.setText("En çok 8 veri kümesi · önizleme" if self._lang == "tr"
                                else "Preview · up to 8 datasets, 4 regions per sheet")
        self._datasets = dict(datasets)
        if self.src_combo.currentData() == "datasets":
            self._db_path = None
        self._reload_schema()

    def _browse_db(self) -> None:
        p_str, _ = QFileDialog.getOpenFileName(
            self,
            "Open Exported SQLite/DuckDB",
            "",
            "Databases (*.sqlite *.db *.duckdb)",
        )
        if not p_str:
            return
        p = Path(p_str)
        self._db_path = p
        if p.suffix.lower() == ".duckdb" and duckdb_available():
            idx = self.engine_combo.findData("duckdb")
            if idx >= 0:
                self.engine_combo.setCurrentIndex(idx)
        else:
            idx = self.engine_combo.findData("sqlite")
            if idx >= 0:
                self.engine_combo.setCurrentIndex(idx)
        if self.src_combo.findData("file") < 0:
            self.src_combo.addItem(f"DB: {p.name}", "file")
        else:
            self.src_combo.setItemText(self.src_combo.findData("file"), f"DB: {p.name}")
        self.src_combo.setCurrentIndex(self.src_combo.findData("file"))
        self._reload_schema()

    def _on_source_changed(self) -> None:
        if self.src_combo.currentData() == "datasets":
            self._db_path = None
        self._reload_schema()

    def _reload_schema(self) -> None:
        eng = self.engine_combo.currentData() or "sqlite"
        use_file = self.src_combo.currentData() == "file" and self._db_path is not None
        try:
            self._schema = inspect_sql_schema(
                engine=eng,
                datasets=None if use_file else self._datasets,
                db_path=self._db_path if use_file else None,
            )
        except Exception as exc:
            self.status_lbl.setText(f"Schema error: {type(exc).__name__}")
            self._schema = []

        self.schema_tree.clear()
        for tbl in self._schema:
            t_item = QTreeWidgetItem([f"{tbl.name} ({tbl.row_count or 0:,}r)", "TABLE"])
            t_item.setData(0, Qt.ItemDataRole.UserRole, f'"{tbl.name}"')
            for cname, ctype in tbl.columns:
                c_item = QTreeWidgetItem([cname, ctype])
                c_item.setData(0, Qt.ItemDataRole.UserRole, f'"{cname}"')
                t_item.addChild(c_item)
            self.schema_tree.addTopLevelItem(t_item)
        if self._schema:
            self.schema_tree.expandItem(self.schema_tree.topLevelItem(0))

        # Rebuild starter query buttons
        for b in self.ex_btns:
            self.ex_container.removeWidget(b)
            b.deleteLater()
        self.ex_btns.clear()
        examples = build_example_queries(self._schema)
        for idx, (lbl, sql) in enumerate(examples):
            btn = QPushButton(lbl)
            btn.clicked.connect(lambda _=False, s=sql: self.sql_edit.setPlainText(s))
            self.ex_container.insertWidget(1 + idx, btn)
            self.ex_btns.append(btn)
        if examples and not self.sql_edit.toPlainText().strip():
            self.sql_edit.setPlainText(examples[0][1])

    def _on_schema_item_dbl(self, item: QTreeWidgetItem, _col: int) -> None:
        tok = item.data(0, Qt.ItemDataRole.UserRole)
        if tok:
            self.sql_edit.insertPlainText(str(tok))

    def _on_run(self) -> None:
        sql = self.sql_edit.toPlainText().strip()
        if not sql:
            return
        eng = self.engine_combo.currentData() or "sqlite"
        use_file = self.src_combo.currentData() == "file" and self._db_path is not None
        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.status_lbl.setText("Running query...")
        self.query_requested.emit(
            eng,
            sql,
            self._db_path if use_file else None,
            None if use_file else dict(self._datasets),
            5_000,
        )

    def _on_cancel(self) -> None:
        self.setProperty("stopping", True)
        self.cancel_requested.emit()
        self.cancel_btn.setEnabled(False)
        self.status_lbl.setText("İptal ediliyor…" if self._lang == "tr" else "Cancelling…")

    def set_result(self, res: SqlQueryResult) -> None:
        self._last_result = res
        self.run_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.export_btn.setEnabled(bool(res.columns))
        self.status_lbl.setText(
            f"{res.engine.upper()}: {res.total_returned:,} row(s) in {res.elapsed_ms:.1f} ms"
            + (f" · {res.warning}" if res.warning else "")
        )
        self.res_table.clear()
        self.res_table.setColumnCount(len(res.columns))
        self.res_table.setHorizontalHeaderLabels(list(res.columns))
        self.res_table.setRowCount(len(res.rows))
        for r_i, row_vals in enumerate(res.rows):
            for c_i, val in enumerate(row_vals):
                self.res_table.setItem(r_i, c_i, QTableWidgetItem("" if val is None else str(val)))
        self.res_table.resizeColumnsToContents()

    def set_error(self, msg: str) -> None:
        self.run_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.status_lbl.setText(msg)

    def _on_export(self) -> None:
        if self._last_result is None:
            return
        dest_str, _ = QFileDialog.getSaveFileName(self, tr(self._lang, "sql_export"), suggested_path("query_result.csv"), "CSV (*.csv)")
        if not dest_str:
            return
        dest = Path(dest_str)
        try:
            result = self._last_result
            if is_network(dest):
                off_gui(lambda: export_sql_result_csv(result, dest))
            else:
                export_sql_result_csv(result, dest, allow_overwrite=dest.exists())
            QMessageBox.information(self, tr(self._lang, "sql_title"), f"Exported: {dest}")
        except Exception as exc:
            message = classify_runtime_error(exc, self._lang).summary if is_network(dest) else str(exc)
            QMessageBox.warning(self, tr(self._lang, "sql_title"), message)
