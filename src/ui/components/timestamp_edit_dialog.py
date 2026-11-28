"""Edit an A-roll card's In / Out timestamps.

The editor types the numbers they SEE (Premiere timecode when auto-conform is on and the footage is linked, the
script's own time otherwise). Whatever they type is the truth: it is converted back to exact script seconds, so the
edit survives turning auto-conform on or off later.
"""
import os
from typing import Dict, Optional

from qfluentwidgets import BodyLabel, CaptionLabel, LineEdit, MessageBoxBase, SubtitleLabel

from ...core import item_times


class TimestampEditDialog(MessageBoxBase):
    def __init__(self, item, linked_footage: Optional[Dict[str, str]], parent=None):
        super().__init__(parent)
        self.item = item
        self.linked_footage = linked_footage or {}
        self.in_sec: float = float(item.start_seconds or 0.0)
        self.out_sec: float = float(item.end_seconds or self.in_sec)

        resolved = item_times.resolve_item(item, self.linked_footage)
        footage = item_times.footage_path_for_item(item, self.linked_footage)
        self._has_range = bool(item.end_timecode) and not item.is_single

        self.title_lbl = SubtitleLabel("Edit timestamp", self.widget)
        if resolved.conformed:
            basis = (f"These are Premiere timecodes, conformed to {os.path.basename(footage)} "
                     f"(auto-conform is on). What you type is saved as the truth.")
        elif footage:
            basis = "These are the script's own times (auto-conform is off). What you type is saved as the truth."
        else:
            basis = "These are the script's own times (no footage is linked to this card). What you type is saved as the truth."
        self.basis_lbl = CaptionLabel(basis, self.widget)
        self.basis_lbl.setWordWrap(True)

        self.in_edit = LineEdit(self.widget)
        self.in_edit.setText(resolved.shown_in)
        self.in_edit.setPlaceholderText("HH:MM:SS:FF")
        self.out_edit = LineEdit(self.widget)
        self.out_edit.setText(resolved.shown_out if self._has_range else "")
        self.out_edit.setPlaceholderText("HH:MM:SS:FF")
        self.out_edit.setEnabled(self._has_range)

        self.error_lbl = BodyLabel("", self.widget)
        self.error_lbl.setStyleSheet("color: #ef4444;")
        self.error_lbl.hide()

        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.basis_lbl)
        self.viewLayout.addWidget(BodyLabel("In", self.widget))
        self.viewLayout.addWidget(self.in_edit)
        if self._has_range:
            self.viewLayout.addWidget(BodyLabel("Out", self.widget))
            self.viewLayout.addWidget(self.out_edit)
        self.viewLayout.addWidget(self.error_lbl)

        self.yesButton.setText("Save")
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(380)
        self.in_edit.setFocus()

    def validate(self) -> bool:
        result = item_times.parse_shown_pair(self.item, self.linked_footage, self.in_edit.text(), self.out_edit.text())
        if isinstance(result, str):
            self.error_lbl.setText(result)
            self.error_lbl.show()
            return False
        self.in_sec, self.out_sec = result
        return True
