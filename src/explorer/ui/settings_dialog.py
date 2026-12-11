"""Advanced Resource, Scan Settings & Local Performance Diagnostics dialog."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..resources import ResourceConfig, ResourceManager, cleanup_abandoned_sessions


class SettingsDialog(QDialog):
    """Advanced Settings dialog exposing bounded RAM/disk controls and sanitized performance diagnostics."""

    def __init__(
        self,
        resource_mgr: ResourceManager,
        lang: str = "en",
        parent: QWidget | None = None,
        diagnostics_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._mgr = resource_mgr
        self._lang = lang
        self._diag_provider = diagnostics_provider
        cfg = resource_mgr.config
        self.result_config: ResourceConfig | None = None

        self.setWindowTitle(tr(lang, "settings_title"))
        self.resize(560, 440)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)

        # Tab 0: Resources & Budgets
        res_tab = QWidget()
        res_lay = QVBoxLayout(res_tab)
        res_lay.setSpacing(8)

        form = QFormLayout()
        self.ram_spin = QSpinBox()
        self.ram_spin.setRange(64, 2048)
        self.ram_spin.setValue(cfg.ram_budget_mb)

        self.page_spin = QSpinBox()
        self.page_spin.setRange(4, 128)
        self.page_spin.setValue(cfg.page_cache_max_entries)

        self.adaptive_sheet_spin = QSpinBox()
        self.adaptive_sheet_spin.setRange(5_000, 1_000_000)
        self.adaptive_sheet_spin.setSingleStep(25_000)
        self.adaptive_sheet_spin.setValue(cfg.adaptive_cells_per_sheet)

        self.deep_sheet_spin = QSpinBox()
        self.deep_sheet_spin.setRange(50_000, 5_000_000)
        self.deep_sheet_spin.setSingleStep(100_000)
        self.deep_sheet_spin.setValue(cfg.deep_scan_cells_per_sheet)

        form.addRow(tr(lang, "settings_ram_mb"), self.ram_spin)
        form.addRow(tr(lang, "settings_page_entries"), self.page_spin)
        form.addRow("Adaptive sheet cell budget", self.adaptive_sheet_spin)
        form.addRow("Deep scan sheet cell budget", self.deep_sheet_spin)
        res_lay.addLayout(form)

        self.temp_chk = QCheckBox(tr(lang, "settings_temp_disk"))
        self.temp_chk.setChecked(cfg.allow_temp_disk_cache)
        res_lay.addWidget(self.temp_chk)

        dir_row = QHBoxLayout()
        self.temp_edit = QLineEdit(str(cfg.temp_disk_root or ""))
        self.temp_edit.setPlaceholderText("Approved local directory...")
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_dir)
        dir_row.addWidget(QLabel(tr(lang, "settings_temp_dir")))
        dir_row.addWidget(self.temp_edit, 1)
        dir_row.addWidget(browse_btn)
        res_lay.addLayout(dir_row)

        quota_row = QHBoxLayout()
        self.quota_spin = QSpinBox()
        self.quota_spin.setRange(16, 1024)
        self.quota_spin.setValue(cfg.disk_quota_mb)
        self.clean_btn = QPushButton(tr(lang, "settings_clean_abandoned"))
        self.clean_btn.clicked.connect(self._clean_abandoned)
        quota_row.addWidget(QLabel(tr(lang, "settings_disk_quota")))
        quota_row.addWidget(self.quota_spin)
        quota_row.addStretch(1)
        quota_row.addWidget(self.clean_btn)
        res_lay.addLayout(quota_row)
        res_lay.addStretch(1)
        self.tabs.addTab(res_tab, tr(lang, "settings_tab_resources"))

        # Tab 1: Performance Diagnostics (sanitized, zero workbook values or personal paths)
        diag_tab = QWidget()
        diag_lay = QVBoxLayout(diag_tab)
        diag_lay.setSpacing(8)
        self.diag_box = QPlainTextEdit()
        self.diag_box.setObjectName("Mono")
        self.diag_box.setReadOnly(True)
        diag_lay.addWidget(self.diag_box, 1)
        diag_hdr = QHBoxLayout()
        refresh_btn = QPushButton(tr(lang, "diag_refresh"))
        refresh_btn.clicked.connect(self._refresh_diagnostics)
        diag_hdr.addWidget(QLabel("Sanitized local runtime metrics (no workbook values, no personal paths, zero telemetry)."))
        diag_hdr.addStretch(1)
        diag_hdr.addWidget(refresh_btn)
        diag_lay.addLayout(diag_hdr)
        self.tabs.addTab(diag_tab, tr(lang, "settings_tab_diag"))

        self._refresh_diagnostics()

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton(tr(lang, "cancel"))
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Apply")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._apply)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        lay.addLayout(btn_row)

    def _refresh_diagnostics(self) -> None:
        snap = self._diag_provider() if self._diag_provider is not None else self._mgr.summary_stats()
        rss = snap.get("measured_rss_mb")
        rss_txt = f"{rss} MiB" if rss is not None else "Unavailable"
        pc = snap.get("page_cache", {})
        oc = snap.get("observation_cache", {})
        xc = snap.get("xray_cache", {})
        ac = snap.get("ast_cache", {})
        lines = [
            f"Processing Stage       : {snap.get('current_stage', 'n/a')} (gen={snap.get('session_gen', 0)})",
            f"Active / Pending Tasks : {snap.get('active_tasks', 0)} {snap.get('active_lanes', {})}",
            f"Last Operation         : {snap.get('last_op_name', 'none')} ({snap.get('last_op_duration_ms', 0.0)} ms)",
            f"Off-GUI Threading      : {'Verified' if snap.get('off_gui_verified', True) else 'Warning'}",
            f"Cancellations          : {snap.get('cancelled_count', 0)}",
            f"Analysis Coverage      : {snap.get('coverage_summary', 'n/a')}",
            "",
            f"Estimated Cache RAM    : {snap.get('estimated_ram_mb', 0.0)} MiB / {snap.get('ram_budget_mb', 0)} MiB budget",
            f"Measured Process RSS   : {rss_txt} (OS working set)",
            f"Page Cache             : {pc.get('entries', 0)} entries · hits={pc.get('hits', 0)} · misses={pc.get('misses', 0)} · evictions={pc.get('evictions', 0)}",
            f"Observation Cache      : {oc.get('entries', 0)} entries · hits={oc.get('hits', 0)} · misses={oc.get('misses', 0)}",
            f"X-Ray / AST Cache      : X-Ray={xc.get('entries', 0)} · AST={ac.get('entries', 0)}",
            f"Temporary Disk Store   : {'Active' if snap.get('temp_disk_active') else 'Disabled'} ({snap.get('temp_disk_bytes', 0):,} bytes)",
        ]
        self.diag_box.setPlainText("\n".join(lines))

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, tr(self._lang, "settings_temp_dir"))
        if chosen:
            self.temp_edit.setText(chosen)

    def _clean_abandoned(self) -> None:
        raw = self.temp_edit.text().strip()
        if not raw:
            return
        warns = cleanup_abandoned_sessions(Path(raw))
        msg = "\n".join(warns) if warns else "Abandoned session cleanup checked successfully (standard filesystem deletion)."
        QMessageBox.information(self, tr(self._lang, "settings_title"), msg)

    def _apply(self) -> None:
        raw_dir = self.temp_edit.text().strip()
        temp_root = Path(raw_dir) if raw_dir else None
        self.result_config = ResourceConfig(
            ram_budget_mb=self.ram_spin.value(),
            page_cache_max_entries=self.page_spin.value(),
            allow_temp_disk_cache=self.temp_chk.isChecked() and temp_root is not None,
            temp_disk_root=temp_root,
            disk_quota_mb=self.quota_spin.value(),
            adaptive_cells_per_sheet=self.adaptive_sheet_spin.value(),
            deep_scan_cells_per_sheet=self.deep_sheet_spin.value(),
        )
        self.accept()
