"""Modal "Reading script" window shown while a .docx is parsed or a project is opened.

The app can't be used until the work finishes anyway, so this covers the window with a real progress dialog
(instead of a toast). One window for every way of opening something: dropping a file, the Open menu, Re-import.

It has a Cancel button for the "oops, not this one" moment. Cancel only works while the file is being read
(a background step). The last step builds the cards on the screen and cannot be interrupted, so the button is
greyed out with a short note during it. Escape never dismisses it (too easy to hit by accident); the window
closes it when the work ends.
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout
from qfluentwidgets import BodyLabel, CaptionLabel, MessageBoxBase, ProgressBar, PushButton, SubtitleLabel


class ParseProgressDialog(MessageBoxBase):
    cancel_requested = Signal()

    def __init__(self, parent=None, title: str = "Reading script"):
        super().__init__(parent)
        self._finished = False
        self._cancellable = True

        self.title_lbl = SubtitleLabel(title, self.widget)
        self.msg_lbl = BodyLabel("Starting...", self.widget)
        self.bar = ProgressBar(self.widget)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.note_lbl = CaptionLabel("", self.widget)
        self.note_lbl.hide()
        self.cancel_btn = PushButton("Cancel", self.widget)
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        self.widget.setMinimumWidth(420)

        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.msg_lbl)
        self.viewLayout.addWidget(self.bar)
        self.viewLayout.addWidget(self.note_lbl)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.cancel_btn)
        self.viewLayout.addLayout(row)

        # The built-in Yes/Cancel row is not used: our own Cancel button above does the one thing that is allowed
        self.buttonGroup.hide()
        self.yesButton.hide()
        self.cancelButton.hide()

    # --- what it shows ---
    def set_title(self, title: str):
        self.title_lbl.setText(title)

    def set_progress(self, pct: int, msg: str = ""):
        self.bar.setValue(max(0, min(100, int(pct))))
        if msg:
            self.msg_lbl.setText(f"{msg}  ({int(pct)}%)")

    def set_cancellable(self, cancellable: bool, note: str = ""):
        """False for the last step (building the cards on screen), which cannot be stopped half way."""
        self._cancellable = bool(cancellable)
        self.cancel_btn.setEnabled(self._cancellable)
        self.note_lbl.setText(note)
        self.note_lbl.setVisible(bool(note))

    def is_cancellable(self) -> bool:
        return self._cancellable and not self._finished

    # --- what it does ---
    def _on_cancel_clicked(self):
        if self.is_cancellable():
            self.cancel_btn.setEnabled(False)        # one click is enough
            self.cancel_requested.emit()

    def finish(self):
        self._finished = True
        self.accept()

    def reject(self):          # Escape must not dismiss it mid-work
        if self._finished:
            super().reject()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and not self._finished:
            event.accept()
            return
        super().keyPressEvent(event)
