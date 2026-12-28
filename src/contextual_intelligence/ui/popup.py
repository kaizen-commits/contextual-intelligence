"""Frameless near-cursor popup window for Contextual Lookup."""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from contextual_intelligence.models import ContextPayload, MAX_LOOKUP_CHARS
from contextual_intelligence.ui.positioning import clamp_to_screen, position_near_cursor
from contextual_intelligence.ui.worker import LookupWorker

log = logging.getLogger(__name__)

STYLESHEET = """
QFrame#CardFrame {
    background-color: #18181b;
    border: 1px solid #3f3f46;
    border-radius: 8px;
}
QLabel {
    font-family: "Segoe UI", "Inter", sans-serif;
}
QLabel#TitleLabel {
    color: #818cf8;
    font-size: 13pt;
    font-weight: bold;
}
QLabel#DefLabel, QLabel#DefinitionLabel {
    color: #f4f4f5;
    font-size: 11pt;
}
QLabel#CtxLabel {
    color: #d4d4d8;
    font-size: 10pt;
    font-style: italic;
}
QLabel#SynLabel {
    color: #a1a1aa;
    font-size: 10pt;
}
QLabel#StatusLabel {
    color: #a1a1aa;
    font-size: 11pt;
}
QPushButton#CloseBtn {
    background: transparent;
    color: #a1a1aa;
    border: none;
    font-size: 13pt;
    font-weight: bold;
    padding: 2px 6px;
}
QPushButton#CloseBtn:hover {
    color: #ef4444;
}
"""


class LookupPopupWindow(QWidget):
    """Compact dictionary card overlay: title `{term} (part of speech)`,
    contextual explanation, context domain line, synonyms, and optional
    general Definition (AI) shown on completion."""

    def __init__(self, parent: Any | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setStyleSheet(STYLESHEET)
        self.resize(400, 150)
        self.setMinimumWidth(380)
        self.setMaximumWidth(480)
        self.setMaximumHeight(350)

        self._worker: LookupWorker | None = None
        self._buffer: str = ""
        self._drag_pos = None
        self._selected_chars_len: int = 0
        self._selected_text: str = ""

        self._setup_ui()

    def _setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.card_frame = QFrame(self)
        self.card_frame.setObjectName("CardFrame")
        main_layout.addWidget(self.card_frame)

        card_layout = QVBoxLayout(self.card_frame)
        card_layout.setContentsMargins(14, 12, 14, 14)
        card_layout.setSpacing(8)

        # Top bar: status/header + close button
        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        self.status_label = QLabel("⏳ Analyzing context...", self.card_frame)
        self.status_label.setObjectName("StatusLabel")
        self.status_label.setWordWrap(True)
        top_bar.addWidget(self.status_label, 1)

        self.close_btn = QPushButton("✕", self.card_frame)
        self.close_btn.setObjectName("CloseBtn")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.close)
        top_bar.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        card_layout.addLayout(top_bar)

        # Content labels (four live contextual lines plus completion-only definition)
        self.title_label = QLabel("", self.card_frame)
        self.title_label.setObjectName("TitleLabel")
        self.title_label.setWordWrap(True)
        self.title_label.hide()

        self.def_label = QLabel("", self.card_frame)
        self.def_label.setObjectName("DefLabel")
        self.def_label.setWordWrap(True)
        self.def_label.hide()

        self.ctx_label = QLabel("", self.card_frame)
        self.ctx_label.setObjectName("CtxLabel")
        self.ctx_label.setWordWrap(True)
        self.ctx_label.hide()

        self.syn_label = QLabel("", self.card_frame)
        self.syn_label.setObjectName("SynLabel")
        self.syn_label.setWordWrap(True)
        self.syn_label.hide()

        self.definition_label = QLabel("", self.card_frame)
        self.definition_label.setObjectName("DefinitionLabel")
        self.definition_label.setWordWrap(True)
        self.definition_label.hide()

        self._answer_labels = (
            self.title_label,
            self.def_label,
            self.ctx_label,
            self.syn_label,
            self.definition_label,
        )
        for label in (self.status_label, *self._answer_labels):
            label.setTextFormat(Qt.TextFormat.PlainText)

        self._scroll = QScrollArea(self.card_frame)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; }")
        self._scroll.viewport().setAutoFillBackground(False)
        self._body = QWidget()
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(8)
        for label in self._answer_labels:
            body_layout.addWidget(label)
        self._scroll.setWidget(self._body)
        self._body.setAutoFillBackground(False)
        self._scroll.hide()
        card_layout.addWidget(self._scroll)

    def _resize_to_content(self) -> None:
        """Resize to fit content, honouring word-wrap.

        adjustSize() alone under-sizes wrapped QLabels: the window height comes
        from a layout cache that setText() only invalidates via a posted event,
        so a long single-shot status message clips until the next layout pass.
        Ask each visible label directly (heightForWidth is computed fresh) and
        grow the window by the shortfall now.
        """
        rows = [label for label in self._answer_labels if not label.isHidden()]
        self._scroll.setVisible(bool(rows))
        if rows:
            body_layout = self._body.layout()
            body_layout.invalidate()
            card = self.card_frame.layout()
            margins = card.contentsMargins()
            border = 2 * self.card_frame.frameWidth()
            reserve = self._scroll.verticalScrollBar().sizeHint().width()
            usable = self.width() - margins.left() - margins.right() - border - reserve
            width = max(usable, body_layout.minimumSize().width())
            height = max(body_layout.totalHeightForWidth(width), body_layout.minimumSize().height())
            self._body.resize(width, height)
            chrome = (
                margins.top() + margins.bottom() + border + card.spacing()
                + self.close_btn.sizeHint().height()
            )
            if width > usable + reserve:
                chrome += self._scroll.horizontalScrollBar().sizeHint().height()
            self.resize(self.width(), min(self.maximumHeight(), chrome + height))
            return
        self.adjustSize()
        layout = self.layout()
        if layout is None or not self.isVisible():
            return
        layout.activate()
        shortfall = 0
        for lbl in (self.status_label, *self._answer_labels):
            if not lbl.isHidden() and lbl.wordWrap() and lbl.width() > 0:
                shortfall += max(0, lbl.heightForWidth(lbl.width()) - lbl.height())
        if shortfall > 0:
            needed = min(self.height() + shortfall, self.maximumHeight())
            if needed > self.height():
                self.resize(self.width(), needed)

    def start_lookup(self, worker: LookupWorker) -> None:
        if self._worker is not None and self._worker.isRunning():
            # No replacement while a worker lives: the shared orchestrator and
            # clipboard-fallback state machine are not re-entrant.
            log.warning("Lookup already in progress, ignoring trigger")
            worker.deleteLater()
            if self._worker.was_cancelled:
                # Retiring worker (e.g. popup closed mid-stream): make the
                # rejection visible rather than silently doing nothing.
                self._clear_answer()
                self.status_label.setText("⏳ Finishing previous request…")
                self.status_label.show()
                if not self.isVisible():
                    position_near_cursor(self)
                    self.show()
                self._resize_to_content()
            return

        if self._worker is not None:
            # Disconnect all signals from the old worker to prevent late callbacks from clobbering the UI
            try:
                self._worker.disconnect(self)
            except Exception:
                pass
            # Schedule safe deletion or delete immediately if already finished
            if self._worker.isFinished():
                self._worker.deleteLater()
            else:
                self._worker.finished.connect(self._worker.deleteLater)

        self._worker = worker
        self._worker.started_capture.connect(self._on_started)
        self._worker.capture_succeeded.connect(self._on_capture_succeeded)
        self._worker.token_received.connect(self._on_token)
        self._worker.finished_lookup.connect(self._on_finished)
        self._worker.error_occurred.connect(self._on_error)

        self._clear_answer()
        self.status_label.setText("⏳ Analyzing context...")
        self.status_label.show()
        position_near_cursor(self)
        self.show()
        self._worker.start()

    def cancel_lookup(self, timeout_ms: int = 2000) -> bool:
        """Cancel the active worker and wait for it to exit (bounded wait).

        On timeout the worker reference is retained (never dropped while the
        thread lives); `start_lookup` keeps rejecting replacements until it
        finishes, and the tray's shutdown gate waits on it.
        """
        if self._worker is not None and self._worker.isRunning():
            log.info("cancelling active worker thread")
            self._worker.cancel()
            return self._worker.wait(timeout_ms)
        return True

    def request_cancel(self) -> None:
        """Signal cancellation without waiting (shutdown path)."""
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()

    def live_workers(self) -> list[LookupWorker]:
        """Workers that have not finished; the tray's shutdown gate consumes this."""
        return [w for w in (self._worker,) if w is not None and not w.isFinished()]

    def _stale_signal(self) -> bool:
        """True when a queued signal from a superseded worker arrives after
        disconnect — Qt still delivers already-queued cross-thread signals."""
        sender = self.sender()
        return sender is not None and sender is not self._worker

    def _ignore_answer(self) -> bool:
        return self._stale_signal() or (self._worker is not None and self._worker.was_cancelled)

    def _lines(self) -> list[str]:
        return [s.strip() for s in self._buffer.splitlines() if s.strip()]

    def _clear_answer(self) -> None:
        self._buffer = ""
        self._selected_chars_len = 0
        self._selected_text = ""
        self._scroll.hide()
        self._scroll.verticalScrollBar().setValue(0)
        self._scroll.horizontalScrollBar().setValue(0)
        for label in self._answer_labels:
            label.clear()
            label.hide()

    def _show_definition(self) -> None:
        lines = self._lines()
        result = "General definition unavailable."
        if (len(lines) == 5 and lines[2].casefold().startswith("context:")
                and lines[3].casefold().startswith("synonyms:")):
            key, sep, body = lines[4].partition(":")
            body = body.strip()
            value = body.casefold().rstrip(".")
            if (sep and key.strip().casefold() == "definition"
                    and 1 <= len(body) <= 160 and body.endswith(".")
                    and not body.endswith("..") and body.isprintable()
                    and any(c.isalpha() for c in body)
                    and value not in {"none", "n/a", "unknown", "[unknown]", "unavailable"}
                    and value != lines[1].casefold().rstrip(".")):
                result = f"Definition (AI): {body}"
        self.definition_label.setText(result)
        self.definition_label.show()

    def _on_started(self) -> None:
        if self._ignore_answer():
            return
        self._clear_answer()
        self.status_label.setText("⏳ Analyzing context...")
        self.status_label.show()
        self._resize_to_content()
        clamp_to_screen(self)

    def _on_capture_succeeded(self, payload: ContextPayload) -> None:
        if self._ignore_answer():
            return
        from contextual_intelligence.models import CaptureTier
        app = payload.app_name or "unknown app"
        if payload.tier == CaptureTier.CLIPBOARD:
            app = f"{app} (captured via clipboard fallback)"
        self._selected_chars_len = len(payload.selected_text)
        self._selected_text = " ".join(payload.selected_text.split())
        display_text = payload.selected_text
        if len(display_text) > 40:
            display_text = (
                display_text[:40].rsplit(" ", 1)[0] or display_text[:40]
            ) + "..."
        self.status_label.setText(f"⏳ Defining '{display_text}' ({app})...")
        self._resize_to_content()
        clamp_to_screen(self)

    def _on_token(self, chunk: str) -> None:
        if self._ignore_answer():
            return
        self._buffer += chunk
        lines = self._lines()

        # Hide loading status only once visible content has arrived; a
        # whitespace-only stream must not blank the card.
        if lines:
            self.status_label.hide()

        if len(lines) >= 1:
            raw = lines[0]
            original = self._selected_text
            head, sep, pos = raw.rpartition(" (")
            term = head if sep and pos.endswith(")") else raw
            title_text = raw if len(raw) <= 100 else (raw[:100].rsplit(" ", 1)[0] or raw[:100]) + "..."
            if original and len(lines) == 1:
                title_text = original
            elif original and term.casefold() != original.casefold():
                suggestion = (
                    title_text[9:] if title_text.casefold().startswith("possibly ") else title_text
                )
                title_text = f"{original} — possibly {suggestion}"
            self.title_label.setText(title_text)
            self.title_label.show()
        if len(lines) >= 2 and not lines[1].casefold().startswith(
            ("definition:", "context:", "synonyms:")
        ):
            def_text = lines[1]
            if len(def_text) > 300:
                def_text = def_text[:300].rsplit(" ", 1)[0] + "..."
            self.def_label.setText(def_text)
            self.def_label.show()
        else:
            self.def_label.clear()
            self.def_label.hide()
        if len(lines) >= 3 and lines[2].casefold().startswith("context:"):
            ctx_text = lines[2]
            if len(ctx_text) > 200:
                ctx_text = ctx_text[:200].rsplit(" ", 1)[0] + "..."
            self.ctx_label.setText(ctx_text)
            self.ctx_label.show()
        if len(lines) >= 4 and lines[3].casefold().startswith("synonyms:"):
            syn_text = lines[3]
            if len(syn_text) > 200:
                syn_text = syn_text[:200].rsplit(" ", 1)[0] + "..."
            self.syn_label.setText(syn_text)
            self.syn_label.show()

        self._resize_to_content()
        clamp_to_screen(self)

    def _on_finished(self) -> None:
        if self._ignore_answer():
            return
        if self._buffer.strip():
            if self.def_label.isHidden() or not any(c.isalnum() for c in self.def_label.text()):
                self._on_error("Select a word or short phrase for a clearer answer.")
                return
            self.status_label.hide()
            self._show_definition()
        else:
            log.warning("lookup finished with empty model response")
            if self._selected_chars_len > MAX_LOOKUP_CHARS:
                msg = (
                    f"❌ You selected {self._selected_chars_len:,} chars — "
                    f"Contextual Lookup is designed for individual words or short phrases (up to {MAX_LOOKUP_CHARS} chars). "
                    "For summarizing or rewriting paragraphs, please use Smart Paste (Ctrl+Alt+V)."
                )
            else:
                msg = (
                    "❌ Model returned an empty response. Contextual Lookup is designed for words and short phrases "
                    f"(up to {MAX_LOOKUP_CHARS} chars). Please re-select a specific term and try again."
                )
            self.status_label.setText(msg)
            self.status_label.show()
        self._resize_to_content()
        clamp_to_screen(self)

    def _on_error(self, msg: str) -> None:
        if self._stale_signal():
            return
        self._clear_answer()
        self.status_label.setText(f"❌ {msg}")
        self.status_label.show()
        self._resize_to_content()
        clamp_to_screen(self)

    def keyPressEvent(self, event: Any) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def closeEvent(self, event: Any) -> None:
        self.cancel_lookup()
        super().closeEvent(event)
