"""Initial drop-zone landing screen with drag-and-drop, file picker, and path input."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..models import ErrorReport


class DropZoneWidget(QWidget):
    """Minimalist initial screen centered around workbook drop and path resolution."""

    file_submitted = Signal(object)  # QUrl | str

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self.setAcceptDrops(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 24)
        root.addStretch(1)

        center = QVBoxLayout()
        center.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        center.setSpacing(10)

        self.brand_lbl = QLabel()
        self.brand_lbl.setObjectName("BrandTitle")
        self.brand_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.subtitle_lbl = QLabel()
        self.subtitle_lbl.setObjectName("Muted")
        self.subtitle_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.drop_card = QFrame()
        self.drop_card.setObjectName("DropCard")
        self.drop_card.setFixedWidth(480)
        self.drop_card.setMinimumHeight(230)
        card_lay = QVBoxLayout(self.drop_card)
        card_lay.setContentsMargins(28, 28, 28, 24)
        card_lay.setSpacing(12)
        card_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.drop_prompt_lbl = QLabel()
        self.drop_prompt_lbl.setStyleSheet("font-size: 13pt; font-weight: 600;")
        self.drop_prompt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.drop_hint_lbl = QLabel()
        self.drop_hint_lbl.setObjectName("Muted")
        self.drop_hint_lbl.setWordWrap(True)
        self.drop_hint_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.select_btn = QPushButton()
        self.select_btn.setObjectName("PrimaryBtn")
        self.select_btn.setFixedWidth(180)
        self.select_btn.clicked.connect(self._browse_file)

        card_lay.addWidget(self.drop_prompt_lbl)
        card_lay.addWidget(self.drop_hint_lbl)
        card_lay.addSpacing(4)
        card_lay.addWidget(self.select_btn, alignment=Qt.AlignmentFlag.AlignCenter)

        # Compact paste-path row
        paste_row = QHBoxLayout()
        paste_row.setSpacing(6)
        self.path_input = QLineEdit()
        self.path_input.setFixedWidth(392)
        self.path_input.returnPressed.connect(self._submit_text_path)
        self.open_btn = QPushButton()
        self.open_btn.setFixedWidth(82)
        self.open_btn.clicked.connect(self._submit_text_path)
        paste_row.addWidget(self.path_input)
        paste_row.addWidget(self.open_btn)

        # Inline error banner (hidden until needed)
        self.error_banner = QFrame()
        self.error_banner.setObjectName("ErrorBanner")
        self.error_banner.setFixedWidth(480)
        self.error_banner.setVisible(False)
        err_lay = QVBoxLayout(self.error_banner)
        err_lay.setContentsMargins(14, 10, 14, 10)
        err_lay.setSpacing(6)

        err_hdr = QHBoxLayout()
        self.err_title_lbl = QLabel()
        self.err_title_lbl.setStyleSheet("font-weight: 700;")
        self.err_dismiss_btn = QPushButton()
        self.err_dismiss_btn.setFlat(True)
        self.err_dismiss_btn.clicked.connect(lambda: self.error_banner.setVisible(False))
        err_hdr.addWidget(self.err_title_lbl, 1)
        err_hdr.addWidget(self.err_dismiss_btn)

        self.err_summary_lbl = QLabel()
        self.err_summary_lbl.setWordWrap(True)
        self.err_action_lbl = QLabel()
        self.err_action_lbl.setWordWrap(True)
        self.err_action_lbl.setStyleSheet("font-weight: 600;")

        self.tech_toggle_btn = QPushButton()
        self.tech_toggle_btn.setCheckable(True)
        self.tech_toggle_btn.clicked.connect(self._toggle_tech_details)
        self.tech_box = QTextEdit()
        self.tech_box.setReadOnly(True)
        self.tech_box.setMaximumHeight(68)
        self.tech_box.setVisible(False)

        err_lay.addLayout(err_hdr)
        err_lay.addWidget(self.err_summary_lbl)
        err_lay.addWidget(self.err_action_lbl)
        err_lay.addWidget(self.tech_toggle_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        err_lay.addWidget(self.tech_box)

        self.footer_lbl = QLabel()
        self.footer_lbl.setObjectName("Muted")
        self.footer_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        center.addWidget(self.brand_lbl)
        center.addWidget(self.subtitle_lbl)
        center.addSpacing(12)
        center.addWidget(self.drop_card, alignment=Qt.AlignmentFlag.AlignCenter)
        center.addSpacing(6)
        center.addLayout(paste_row)
        center.addWidget(self.error_banner, alignment=Qt.AlignmentFlag.AlignCenter)
        center.addSpacing(8)
        center.addWidget(self.footer_lbl)

        root.addLayout(center)
        root.addStretch(1)
        self.retranslate(lang)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.brand_lbl.setText(tr(lang, "app_title"))
        self.subtitle_lbl.setText(tr(lang, "app_subtitle"))
        self.drop_prompt_lbl.setText(tr(lang, "drop_prompt"))
        self.drop_hint_lbl.setText(tr(lang, "drop_hint"))
        self.select_btn.setText(tr(lang, "select_file"))
        self.path_input.setPlaceholderText(tr(lang, "paste_placeholder"))
        self.open_btn.setText(tr(lang, "open_btn"))
        self.footer_lbl.setText(tr(lang, "footer_note"))
        self.err_dismiss_btn.setText(tr(lang, "dismiss"))
        self.tech_toggle_btn.setText(tr(lang, "tech_details"))

    def show_error(self, report: ErrorReport) -> None:
        self.err_title_lbl.setText(report.title)
        self.err_summary_lbl.setText(report.summary)
        self.err_action_lbl.setText(report.corrective_action)
        self.tech_box.setPlainText(report.sanitized_details)
        self.tech_box.setVisible(False)
        self.tech_toggle_btn.setChecked(False)
        self.error_banner.setVisible(True)

    def clear_error(self) -> None:
        self.error_banner.setVisible(False)

    def _toggle_tech_details(self, checked: bool) -> None:
        self.tech_box.setVisible(checked)

    def _browse_file(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            tr(self._lang, "select_file"),
            "",
            "Excel Workbooks (*.xlsx *.xlsm);;All Files (*.*)",
        )
        if selected:
            self.file_submitted.emit(selected)

    def _submit_text_path(self) -> None:
        txt = self.path_input.text().strip()
        if txt:
            self.file_submitted.emit(txt)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasText():
            self.drop_card.setProperty("dragActive", True)
            self.drop_card.style().unpolish(self.drop_card)
            self.drop_card.style().polish(self.drop_card)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self.drop_card.setProperty("dragActive", False)
        self.drop_card.style().unpolish(self.drop_card)
        self.drop_card.style().polish(self.drop_card)
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        self.drop_card.setProperty("dragActive", False)
        self.drop_card.style().unpolish(self.drop_card)
        self.drop_card.style().polish(self.drop_card)
        mime = event.mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                self.file_submitted.emit(url)
                event.acceptProposedAction()
                return
        if mime.hasText():
            self.file_submitted.emit(mime.text())
            event.acceptProposedAction()
            return
        event.ignore()
