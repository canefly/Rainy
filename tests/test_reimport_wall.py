"""Re-import / Refresh is a wall: the .docx is only ever read, the project file is the editor's state, and re-importing
wipes everything built from the script (footage links and the voiceover transcript/review are kept). It cannot be
started twice, and it cannot be confirmed by accident."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QWidget

from sample_script import sample_docx_path
from src.core import project_manager as pm
from src.core.database import db
from src.core.parser import parse_docx_file
from src.ui.components.reimport_wall import CHOICE_PICK, CHOICE_REPARSE, ReimportWallDialog
from src.ui.window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    # project files go to a temp folder, never the real Documents\Rainy\Projects
    monkeypatch.setattr(pm, "PROJECTS_DIR", str(tmp_path / "Projects"))
    monkeypatch.setattr(pm, "AUTOSAVE_DIR", str(tmp_path / "Projects" / ".autosave"))
    pm.project_manager.ensure_directories()
    w = MainWindow()
    w._gated = False
    yield w
    w.workspace_view.close()


def _drain(qapp):
    QThreadPool.globalInstance().waitForDone(20000)
    for _ in range(5):
        qapp.processEvents()


# -- the parser -------------------------------------------------------------------------------------------------------
def test_a_fresh_parse_reconciles_nothing_from_an_earlier_state():
    path = sample_docx_path()
    first = parse_docx_file(path)
    first.checked_links = {lk: True for lk in first.links}
    kept = parse_docx_file(path, previous_doc=first)                 # the normal re-parse carries state over
    assert kept.items[0].id == first.items[0].id and kept.items[0].is_checked
    fresh = parse_docx_file(path, previous_doc=first, fresh=True)    # Re-import: a clean start
    assert fresh.items[0].id != first.items[0].id
    assert not any(i.is_checked for i in fresh.items)
    assert fresh.checked_links == {}


def test_a_fresh_parse_ignores_saved_trims():
    path = sample_docx_path()
    seed = parse_docx_file(path)
    sig = seed.file_signature
    db.save_override(sig, seed.items[0].id, "00:09:00:00", "00:09:05:00")
    assert db.get_overrides(sig)
    fresh = parse_docx_file(path, fresh=True)
    assert fresh.items[0].start_timecode != "00:09:00:00"
    db.delete_overrides(sig)
    assert db.get_overrides(sig) == {}


# -- the wall dialog ---------------------------------------------------------------------------------------------------
@pytest.fixture
def host(qapp):
    w = QWidget()
    w.resize(900, 600)
    yield w
    w.close()


def test_the_wall_keeps_both_wipe_buttons_off_until_the_warning_is_acknowledged(host):
    dlg = ReimportWallDialog("C:/scripts/Episode 4.docx", host)
    assert not dlg.yesButton.isEnabled() and not dlg.pick_btn.isEnabled()
    assert "Episode 4.docx" in dlg.contentLabel.text() and "Episode" not in dlg.yesButton.text()
    dlg.ack.setChecked(True)
    assert dlg.yesButton.isEnabled() and dlg.pick_btn.isEnabled()
    dlg.ack.setChecked(False)
    assert not dlg.yesButton.isEnabled() and not dlg.pick_btn.isEnabled()
    assert dlg.choice is None


def test_the_wall_reports_which_way_the_editor_chose(host):
    dlg = ReimportWallDialog("C:/scripts/Episode 4.docx", host)
    dlg.ack.setChecked(True)
    dlg.yesButton.click()
    assert dlg.choice == CHOICE_REPARSE
    dlg2 = ReimportWallDialog("C:/scripts/Episode 4.docx", host)
    dlg2.ack.setChecked(True)
    dlg2.pick_btn.click()
    assert dlg2.choice == CHOICE_PICK


def test_without_a_linked_file_the_main_button_opens_the_picker(host):
    dlg = ReimportWallDialog("", host)
    assert dlg.pick_btn.isHidden()
    dlg.ack.setChecked(True)
    dlg.yesButton.click()
    assert dlg.choice == CHOICE_PICK


# -- the window ---------------------------------------------------------------------------------------------------------
def _open_sample(window, qapp):
    assert window.load_docx_file(sample_docx_path()) is True
    _drain(qapp)
    return window.current_doc


def test_a_second_import_while_one_is_running_is_refused(window, qapp, monkeypatch):
    window._parsing = True
    started = []
    monkeypatch.setattr(window.thread_pool, "start", lambda w: started.append(w))
    assert window.load_docx_file(sample_docx_path()) is False
    assert started == []
    window._parsing = False


def test_the_busy_flag_clears_after_an_import_and_after_a_failure(window, qapp):
    doc = _open_sample(window, qapp)
    assert doc is not None and window._parsing is False and window._parse_dialog is None
    window._begin_parse_ui()
    assert window._parsing is True
    window._on_parse_error("boom")
    assert window._parsing is False and window._parse_dialog is None


def test_cancelling_the_wall_changes_nothing(window, qapp, monkeypatch):
    doc = _open_sample(window, qapp)
    doc.items[0].is_checked = True

    class Cancelled(ReimportWallDialog):
        def exec(self):
            return 0
    monkeypatch.setattr("src.ui.components.reimport_wall.ReimportWallDialog", Cancelled)
    window._on_menu_reimport_script()
    _drain(qapp)
    assert window.current_doc is doc and doc.items[0].is_checked and window._parsing is False


def test_confirming_the_wall_wipes_script_work_but_keeps_footage_and_voiceover(window, qapp, monkeypatch, tmp_path):
    doc = _open_sample(window, qapp)
    wv = window.workspace_view
    # script work: a checked card, a link check, an A-roll lock and a trim
    doc.items[0].is_checked = True
    doc.items[1].vo_status = "LOCKED"
    doc.items[1].vo_cut_after_sec = 12.5
    first_link = doc.links[0]
    doc.checked_links[first_link] = True
    db.save_override(doc.file_signature, doc.items[0].id, "00:09:00:00", "00:09:05:00")
    # project work: footage links and a voiceover transcript
    wv.footage_folder = str(tmp_path / "footage")
    wv.linked_footage = {first_link: str(tmp_path / "footage" / "a.mp4")}
    doc.vo_file_path = str(tmp_path / "vo.wav")
    doc.vo_segments = [{"id": 0, "text": "hello", "source_in": 0.0, "source_out": 1.0}]
    wv._save_auto_project()
    old_sig = doc.file_signature

    class Confirmed(ReimportWallDialog):
        def exec(self):
            self.choice = CHOICE_REPARSE
            return 1
    monkeypatch.setattr("src.ui.components.reimport_wall.ReimportWallDialog", Confirmed)
    window._on_menu_reimport_script()
    _drain(qapp)

    new = window.current_doc
    assert new is not doc and window._parsing is False
    # wiped
    assert not any(i.is_checked for i in new.items)
    assert not any(getattr(i, "vo_cut_after_sec", None) is not None for i in new.items)
    assert new.checked_links == {}
    assert db.get_overrides(old_sig) == {}
    # kept
    assert wv.linked_footage == {first_link: str(tmp_path / "footage" / "a.mp4")}
    assert wv.footage_folder == str(tmp_path / "footage")
    assert new.vo_file_path == str(tmp_path / "vo.wav")
    assert new.vo_segments and new.vo_segments[0]["text"] == "hello"
    # the wiped state is what is on disk now, and a backup of the old project was written first
    proj_path = wv.current_project_path
    assert os.path.isfile(proj_path + ".before-reimport.bak")
    reloaded = pm.project_manager.load_project(proj_path)
    assert reloaded.checked_items == [] and reloaded.linked_footage and reloaded.vo_file_path == new.vo_file_path


def test_the_script_save_button_says_it_saves_to_the_project_and_never_the_docx(window, qapp):
    _open_sample(window, qapp)
    sv = window.workspace_view.script_viewer
    assert ".docx" not in sv.save_btn.text()
    assert "read-only" in sv.save_btn.toolTip()
    sv.set_edit_mode(True)
    assert ".docx" not in sv.save_btn.text()


def test_reading_the_script_shows_a_modal_progress_window_that_escape_cannot_dismiss(window, qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtCore import QEvent
    window._begin_parse_ui()
    dlg = window._parse_dialog
    assert dlg is not None and not dlg.isHidden()
    window._on_parse_progress(40, "Parsing paragraph 12 of 30...")
    assert dlg.bar.value() == 40 and "paragraph 12" in dlg.msg_lbl.text()
    dlg.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    dlg.reject()
    assert not dlg.isHidden()                    # still up: it only ends when the parse does
    window._end_parse_ui()
    qapp.processEvents()
    assert window._parse_dialog is None and dlg.isHidden()
