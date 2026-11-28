"""The wall in front of Re-import / Refresh.

Re-importing throws away everything that was built from the script and recomputes it from the .docx, so it must
never happen by accident: both destructive buttons stay disabled until the editor ticks the acknowledgement,
and Cancel is the default button.
"""
import os
from typing import Optional

from PySide6.QtCore import Qt
from qfluentwidgets import CheckBox, MessageBox, PushButton

CHOICE_REPARSE = "reparse"   # wipe, then re-read the script file this project was made from
CHOICE_PICK = "pick"         # wipe, then let the editor choose a different .docx


class ReimportWallDialog(MessageBox):
    def __init__(self, linked_file: str = "", parent=None):
        """linked_file: the script file the project points at, or '' when it is missing on disk."""
        self.linked_file = linked_file
        name = os.path.basename(linked_file) if linked_file else ""
        super().__init__(
            "Re-import will wipe your script work",
            (f"Script file: {name}\n\n" if name else "")
            + "Everything built from the script is thrown away and recomputed from the .docx, back to a clean start:\n\n"
            "  •  A-roll cards, checked items, trims and timestamp edits\n"
            "  •  A-roll locks, note and link checks\n"
            "  •  Any edits you made to the script text\n\n"
            "Kept: linked footage and the voiceover transcript and review.\n"
            "The .docx is only read, never changed. A backup of the current project is saved first.",
            parent,
        )
        self.choice: Optional[str] = None

        self.ack = CheckBox("I understand this resets my script work", self)
        self.textLayout.addWidget(self.ack, 0, Qt.AlignTop)

        self.yesButton.setText("Wipe and re-import" if name else "Wipe and choose a .docx...")
        self.cancelButton.setText("Cancel")

        self.pick_btn = PushButton("Choose another .docx...", self.buttonGroup)
        if name:
            self.buttonLayout.insertWidget(1, self.pick_btn, 1, Qt.AlignVCenter)
        else:
            self.pick_btn.hide()   # the main button already opens the picker

        self.yesButton.clicked.connect(self._on_yes)
        self.pick_btn.clicked.connect(self._on_pick)
        self.ack.toggled.connect(self._sync_enabled)
        self._sync_enabled(False)
        self.cancelButton.setFocus()   # Enter must never confirm a wipe

    def _sync_enabled(self, ticked: bool):
        self.yesButton.setEnabled(bool(ticked))
        self.pick_btn.setEnabled(bool(ticked))

    def _on_yes(self):
        self.choice = CHOICE_REPARSE if self.linked_file else CHOICE_PICK

    def _on_pick(self):
        self.choice = CHOICE_PICK
        self.accept()
