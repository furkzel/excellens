"""Advanced Resource & Scan Settings dialog."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..resources import ResourceConfig, ResourceManager, cleanup_abandoned_sessions


class SettingsDialog(QDialog):
    """Small Advanced Settings dialog exposing bounded RAM/disk resource controls."""

    def __init__(self, resource_mgr: ResourceManager, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mgr = resource_mgr
        self._lang = lang
        cfg = resource_mgr.config
        self.result_config: ResourceConfig | None = None

        self.setWindowTitle(tr(lang, "settings_title"))
        self.resize(520, 380)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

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
        lay.addLayout(form)

        self.temp_chk = QCheckBox(tr(lang, "settings_temp_disk"))
        self.temp_chk.setChecked(cfg.allow_temp_disk_cache)
        lay.addWidget(self.temp_chk)

        dir_row = QHBoxLayout()
        self.temp_edit = QLineEdit(str(cfg.temp_disk_root or ""))
        self.temp_edit.setPlaceholderText("Approved local directory...")
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_dir)
        dir_row.addWidget(QLabel(tr(lang, "settings_temp_dir")))
        dir_row.addWidget(self.temp_edit, 1)
        dir_row.addWidget(browse_btn)
        lay.addLayout(dir_row)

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
        lay.addLayout(quota_row)

        stats = resource_mgr.summary_stats()
        self.stats_lbl = QLabel(
            f"Current cache: {stats['estimated_ram_mb']} MiB · "
            f"Pages cached: {stats['page_cache']['entries']} (hits: {stats['page_cache']['hits']})"
        )
        self.stats_lbl.setObjectName("Muted")
        self.stats_lbl.setWordWrap(True)
        lay.addWidget(self.stats_lbl)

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
