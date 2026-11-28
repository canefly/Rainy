"""Modal "Reading script" window shown while a .docx is parsed.

The app can't be used until the parse finishes anyway, so this covers the window with a real progress dialog
(instead of a toast). It has no buttons and ignores Escape; the window closes it when the parse ends.
"""
from PySide6.QtCore import Qt
from qfluentwidgets import BodyLabel, MessageBoxBase, ProgressBar, SubtitleLabel


class ParseProgressDialog(MessageBoxBase):
    def __init__(self, parent=None, title: str = "Reading script"):
        super().__init__(parent)
        self._finished = False

        self.title_lbl = SubtitleLabel(title, self.widget)
        self.msg_lbl = BodyLabel("Starting...", self.widget)
        self.bar = ProgressBar(self.widget)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.widget.setMinimumWidth(420)

        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.msg_lbl)
        self.viewLayout.addWidget(self.bar)

        # Nothing to click: it ends by itself when the parse does
        self.buttonGroup.hide()
        self.yesButton.hide()
        self.cancelButton.hide()

    def set_progress(self, pct: int, msg: str = ""):
        self.bar.setValue(max(0, min(100, int(pct))))
        if msg:
            self.msg_lbl.setText(f"{msg}  ({int(pct)}%)")

    def finish(self):
        self._finished = True
        self.accept()

    def reject(self):          # Escape must not dismiss it mid-parse
        if self._finished:
            super().reject()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and not self._finished:
            event.accept()
            return
        super().keyPressEvent(event)
