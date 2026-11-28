"""The question asked when saving the script would remove A-roll cards.

Deleting a timestamp line in the script removes its card, along with that card's check, trims and VO lock, so the
editor is asked first. Adding cards or changing times never asks. Cancel keeps the script editor open with the
edits intact.
"""
from qfluentwidgets import MessageBox

_MAX_LISTED = 6


def removal_message(plan) -> str:
    lines = []
    for it in plan.removed[:_MAX_LISTED]:
        when = it.raw_timestamp or it.start_timecode
        lines.append(f"  •  Card {it.row_index}: {when}" + (f"  ({it.meta})" if it.meta else ""))
    if len(plan.removed) > _MAX_LISTED:
        lines.append(f"  •  and {len(plan.removed) - _MAX_LISTED} more")
    n = len(plan.removed)
    text = (
        f"Saving the script will remove {n} A-roll card{'s' if n != 1 else ''}, "
        "because their timestamp lines are gone from the script:\n\n" + "\n".join(lines)
    )
    other = []
    if plan.added:
        other.append(f"{len(plan.added)} added")
    if plan.retimed:
        other.append(f"{len(plan.retimed)} with a new time")
    if other:
        text += "\n\nAlso: " + ", ".join(other) + "."
    text += "\n\nTheir checks, trims and VO locks go with them. Cancel keeps you in the editor with your edits."
    return text


def confirm_card_removal(plan, parent) -> bool:
    n = len(plan.removed)
    box = MessageBox(f"Remove {n} card{'s' if n != 1 else ''}?", removal_message(plan), parent)
    box.yesButton.setText("Save and remove")
    box.cancelButton.setText("Cancel")
    box.cancelButton.setFocus()
    return bool(box.exec())
