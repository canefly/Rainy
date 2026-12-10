"""The clip player / A-roll refiner can be pinned above every other window, and remembers it."""
import ctypes
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="checks the Windows always-on-top style")


def _topmost(window) -> bool:
    from ctypes import wintypes
    get_style = ctypes.windll.user32.GetWindowLongW
    get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    get_style.restype = ctypes.c_long
    return bool(get_style(wintypes.HWND(int(window.winId())), -20) & 0x8)


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_pin_toggles_remembers_and_survives_reshow(qapp):
    if qapp.platformName() != "windows":
        pytest.skip("needs real Windows windows (run without QT_QPA_PLATFORM=offscreen)")
    from src.core.database import db
    from src.ui.components.aroll_trimmer_window import ARollTrimmerWindow

    db.set_setting("clip_player_pinned", "false")
    win = ARollTrimmerWindow()
    win.show()
    qapp.processEvents()
    assert not win.is_pinned() and not _topmost(win)

    win.pin_btn.setChecked(True)
    assert _topmost(win) and db.get_setting("clip_player_pinned", "") == "true"
    win.hide()
    win.show()
    assert _topmost(win)

    win.pin_btn.setChecked(False)
    assert not _topmost(win) and db.get_setting("clip_player_pinned", "") == "false"

    win.pin_btn.setChecked(True)
    win.close()
    again = ARollTrimmerWindow()
    again.show()
    qapp.processEvents()
    assert again.is_pinned() and _topmost(again)
    again.pin_btn.setChecked(False)
    again.close()
