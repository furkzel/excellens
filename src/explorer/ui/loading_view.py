"""Professional staged workbook loading screen with truthful progress and responsive cancellation."""
from __future__ import annotations

import time
from html import escape
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr

_STAGE_ORDER: tuple[str, ...] = (
    "verify",
    "authorize",
    "scan",
    "analyze",
    "studio",
    "finalize",
)


class LoadingScreenWidget(QWidget):
    """Centered Precision Bento card showing staged unified workbook analysis and cancellation."""

    cancel_requested = Signal()

    def __init__(self, lang: str = "en", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = lang
        self._theme = "light"
        self._file_name = ""
        self._file_size_bytes: int | None = None
        self._backend = "python"
        self._backend_reason = ""
        self._stage_id = "verify"
        self._stage_index = 0
        self._percent = 0
        self._detail = ""
        self._sheet_done = 0
        self._sheet_total = 0
        self._cancelling = False
        self._started_ts = 0.0
        self._io = False
        self._last_progress_ts = 0.0

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(200)
        self._elapsed_timer.timeout.connect(self._update_elapsed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(self.scroll)
        content = QWidget()
        self.scroll.setWidget(content)
        outer = QVBoxLayout(content)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.addStretch(1)

        self.card = QFrame()
        self.card.setObjectName("LoadingCard")
        self.card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(20, 16, 20, 16)
        card_lay.setSpacing(8)

        # Header row: Workbook filename + size + Backend badge
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.file_lbl = QLabel("—")
        self.file_lbl.setObjectName("LoadingTitle")
        self.file_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.file_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.meta_lbl = QLabel("")
        self.meta_lbl.setObjectName("Muted")
        self.meta_lbl.setTextFormat(Qt.TextFormat.PlainText)
        title_col.addWidget(self.file_lbl)
        title_col.addWidget(self.meta_lbl)

        self.backend_badge = QLabel("")
        self.backend_badge.setObjectName("BackendBadge")
        self.backend_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.addLayout(title_col, 1)
        hdr.addWidget(self.backend_badge, 0, Qt.AlignmentFlag.AlignTop)
        card_lay.addLayout(hdr)

        # Progress bar + percent + elapsed row
        prog_hdr = QHBoxLayout()
        prog_hdr.setSpacing(8)
        self.active_stage_lbl = QLabel("")
        self.active_stage_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.active_stage_lbl.setWordWrap(True)
        self.pct_lbl = QLabel("0%")
        self.pct_lbl.setObjectName("Mono")
        prog_hdr.addWidget(self.active_stage_lbl, 1)
        prog_hdr.addWidget(self.pct_lbl)
        card_lay.addLayout(prog_hdr)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("LoadingProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        card_lay.addWidget(self.progress_bar)

        detail_row = QHBoxLayout()
        detail_row.setSpacing(8)
        self.detail_lbl = QLabel("")
        self.detail_lbl.setObjectName("Muted")
        self.detail_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.elapsed_lbl = QLabel("")
        self.elapsed_lbl.setObjectName("Muted")
        self.elapsed_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        detail_row.addWidget(self.detail_lbl, 1)
        detail_row.addWidget(self.elapsed_lbl)
        card_lay.addLayout(detail_row)

        # Truthful 6-step unified stage checklist
        self.stages_box = QFrame()
        self.stages_box.setObjectName("SubCard")
        st_lay = QVBoxLayout(self.stages_box)
        st_lay.setContentsMargins(14, 12, 14, 12)
        st_lay.setSpacing(5)

        self._stage_rows: dict[str, tuple[QLabel, QLabel, QLabel]] = {}
        for sid in _STAGE_ORDER:
            row_w = QWidget()
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(10)

            icon_lbl = QLabel("○")
            icon_lbl.setFixedWidth(18)
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon_lbl.setObjectName("StagePending")

            txt_col = QVBoxLayout()
            txt_col.setSpacing(1)
            name_lbl = QLabel()
            name_lbl.setWordWrap(True)
            name_lbl.setTextFormat(Qt.TextFormat.PlainText)
            name_lbl.setObjectName("StagePending")
            desc_lbl = QLabel()
            desc_lbl.setTextFormat(Qt.TextFormat.PlainText)
            desc_lbl.setObjectName("Muted")
            desc_lbl.setWordWrap(True)
            desc_lbl.setVisible(False)
            txt_col.addWidget(name_lbl)
            txt_col.addWidget(desc_lbl)

            row_l.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
            row_l.addLayout(txt_col, 1)
            st_lay.addWidget(row_w)
            self._stage_rows[sid] = (icon_lbl, name_lbl, desc_lbl)

        card_lay.addWidget(self.stages_box)

        # Footer row: local read-only guarantee + prominent responsive Cancel
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.footer_note = QLabel()
        self.footer_note.setWordWrap(True)
        self.footer_note.setObjectName("Muted")
        self.cancel_btn = QPushButton()
        self.cancel_btn.setProperty("variant", "danger")
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        foot.addWidget(self.footer_note, 1)
        foot.addWidget(self.cancel_btn)
        card_lay.addLayout(foot)

        outer.addWidget(self.card, 0, Qt.AlignmentFlag.AlignCenter)
        outer.addStretch(1)

        self._detail_text = ""
        self._fit = QTimer(self)
        self._fit.setSingleShot(True)
        self._fit.timeout.connect(self._fit_labels)
        self.retranslate(lang)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_fit"):
            self._fit.start(0)

    def _fit_labels(self):
        # Measure from the font, never from a previous minimum height. Reserve the
        # same space for every stage, including whichever description is visible.
        width = max(260, min(600, self.scroll.viewport().width() - 24))
        self.card.setFixedWidth(width)
        inner = width - 44

        def wrapped(label, texts, room):
            fm = label.fontMetrics()
            return max(fm.boundingRect(0, 0, max(1, room), 10000,
                                       Qt.TextFlag.TextWordWrap, text).height() for text in texts) + 3

        pct = self.pct_lbl.fontMetrics().horizontalAdvance("100%") + 6
        self.pct_lbl.setFixedWidth(pct)
        names = [v[1].text() for v in self._stage_rows.values()]
        self.active_stage_lbl.setFixedHeight(wrapped(self.active_stage_lbl,
            names + [tr(self._lang, "loading_cancelling")], inner - pct - 12))
        room = inner - 58
        lines = [v[2].text() for v in self._stage_rows.values()]
        for _, name, desc in self._stage_rows.values():
            name.setFixedHeight(wrapped(name, [name.text()], room))
            desc.setFixedHeight(wrapped(desc, lines, room))
        self.footer_note.setFixedHeight(wrapped(self.footer_note, [self.footer_note.text()],
                                               inner - self.cancel_btn.sizeHint().width() - 16))
        self.elapsed_lbl.setFixedWidth(self.elapsed_lbl.fontMetrics().horizontalAdvance(
            tr(self._lang, "loading_elapsed", secs="9999.9")) + 4)
        self.card.layout().activate()
        self._elide()
        self.card.adjustSize()
        self.card.updateGeometry()

    def _elide(self):
        for label, text in ((self.file_lbl, self._file_name or "—"), (self.detail_lbl, self._detail_text)):
            label.setToolTip(f"<qt>{escape(text)}</qt>")
            label.setText(label.fontMetrics().elidedText(text.replace("\n", " "),
                                                        Qt.TextElideMode.ElideMiddle, max(1, label.width() - 4)))

    def _on_cancel_clicked(self) -> None:
        if not self._cancelling:
            self.set_cancelling()
            self.cancel_requested.emit()

    def begin(
        self,
        file_name: str,
        file_size_bytes: int | None = None,
        *,
        backend: str = "python",
        backend_reason: str = "",
        resume: bool = False,
    ) -> None:
        """resume keeps the elapsed time of the shared-folder check that preceded this open."""
        self._file_name = file_name
        self._file_size_bytes = file_size_bytes
        self._backend = backend
        self._backend_reason = backend_reason
        self._stage_id = "verify"
        self._stage_index = 0
        self._percent = 0
        self._detail = file_name
        self._sheet_done = 0
        self._sheet_total = 0
        self._cancelling = False
        self._io = False
        self._last_progress_ts = time.monotonic()
        if not resume:
            self._started_ts = self._last_progress_ts

        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setText(tr(self._lang, "cancel"))
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self._elapsed_timer.start()
        self._refresh_display()

    def stop(self) -> None:
        self._elapsed_timer.stop()

    def set_cancelling(self) -> None:
        self._cancelling = True
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText(tr(self._lang, "loading_cancelling"))
        self.active_stage_lbl.setText(tr(self._lang, "loading_cancelling"))
        self._detail_text = self._cancelling_text()
        self._fit.start(0)

    def _cancelling_text(self) -> str:
        return tr(self._lang, "loading_cancelling_io" if self._io else "loading_cancelling_detail")

    def update_progress(self, payload: dict[str, Any]) -> None:
        if self._cancelling or not isinstance(payload, dict):
            return
        self._stage_id = str(payload.get("stage_id") or self._stage_id)
        self._stage_index = int(payload.get("stage_index", self._stage_index))
        self._percent = max(0, min(100, int(payload.get("percent", self._percent))))
        self._detail = str(payload.get("detail") or "")
        self._io = bool(payload.get("io"))
        self._last_progress_ts = time.monotonic()
        self._backend = str(payload.get("backend") or self._backend)
        self._backend_reason = str(payload.get("backend_reason") or self._backend_reason)
        self._sheet_done = int(payload.get("sheet_done", 0))
        self._sheet_total = int(payload.get("sheet_total", 0))
        self._refresh_display()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self._fit.start(0)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.footer_note.setText(tr(lang, "footer_note"))
        self.cancel_btn.setText(
            tr(lang, "loading_cancelling") if self._cancelling else tr(lang, "cancel")
        )
        self._refresh_display()

    def _update_elapsed(self) -> None:
        if self._started_ts <= 0:
            self.elapsed_lbl.setText("")
            return
        secs = max(0.0, time.monotonic() - self._started_ts)
        self.elapsed_lbl.setText(tr(self._lang, "loading_elapsed", secs=f"{secs:.1f}"))
        silent = time.monotonic() - self._last_progress_ts
        if self._io and not self._cancelling and silent >= 2.0:
            self._detail_text = tr(self._lang, "loading_io_waiting", detail=self._detail, secs=f"{silent:.0f}")
            self._elide()

    def _refresh_display(self) -> None:
        if self._file_size_bytes is not None:
            if self._file_size_bytes >= 1024 * 1024:
                sz = f"{self._file_size_bytes / (1024 * 1024):.2f} MB"
            else:
                sz = f"{self._file_size_bytes / 1024:.1f} KB"
            self.meta_lbl.setText(sz)
        else:
            self.meta_lbl.setText("")

        b_key = "loading_backend_native" if self._backend == "native" else "loading_backend_python"
        self.backend_badge.setText(tr(self._lang, b_key))
        self.backend_badge.setToolTip(self._backend_reason or self._backend)

        self.progress_bar.setValue(self._percent)
        self.pct_lbl.setText(f"{self._percent}%")
        if self._cancelling:
            self.active_stage_lbl.setText(tr(self._lang, "loading_cancelling"))
            self._detail_text = self._cancelling_text()
        else:
            self.active_stage_lbl.setText(tr(self._lang, f"loading_stage_{self._stage_id}"))
            if self._sheet_total > 0 and self._stage_id in ("scan", "analyze"):
                counter = f"{min(self._sheet_done, self._sheet_total)} / {self._sheet_total}"
                det = f"{counter} — {self._detail}" if self._detail else counter
                self._detail_text = det
            else:
                self._detail_text = self._detail

        for idx, sid in enumerate(_STAGE_ORDER):
            icon_lbl, name_lbl, desc_lbl = self._stage_rows[sid]
            name_lbl.setText(tr(self._lang, f"loading_stage_{sid}"))
            desc_lbl.setText(tr(self._lang, f"loading_desc_{sid}"))
            if idx < self._stage_index:
                icon_lbl.setText("✓")
                icon_lbl.setObjectName("StageDone")
                name_lbl.setObjectName("StageDone")
                desc_lbl.setVisible(False)
            elif idx == self._stage_index:
                icon_lbl.setText("■" if self._cancelling else "◉")
                icon_lbl.setObjectName("StageActive")
                name_lbl.setObjectName("StageActive")
                desc_lbl.setVisible(True)
            else:
                icon_lbl.setText("○")
                icon_lbl.setObjectName("StagePending")
                name_lbl.setObjectName("StagePending")
                desc_lbl.setVisible(False)
            for lbl in (icon_lbl, name_lbl):
                lbl.style().unpolish(lbl)
                lbl.style().polish(lbl)

        self._fit.start(0)

        self._update_elapsed()
