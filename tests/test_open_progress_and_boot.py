"""Opening something never freezes the window without saying so, and you can back out of it:
  * dropping a file, the Open menu and Re-import all use the same "Reading script" progress window;
  * a project (.rainyproj, or a .docx that already has one) goes through it too;
  * Cancel works while the file is being read, and is greyed out for the last step (building the cards);
  * starting the app does not run ffmpeg or load the speech engine on the main thread.
"""
import os
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QThreadPool, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication

from sample_script import sample_docx_path
from src.core import project_manager as pm
from src.core.parser import DocxParseWorker
from src.ui.window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "PROJECTS_DIR", str(tmp_path / "Projects"))
    monkeypatch.setattr(pm, "AUTOSAVE_DIR", str(tmp_path / "Projects" / ".autosave"))
    pm.project_manager.ensure_directories()
    w = MainWindow()
    w._gated = False
    yield w
    w.workspace_view.close()


def _wait_until(qapp, condition, seconds=25.0):
    end = time.time() + seconds
    while time.time() < end:
        qapp.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    qapp.processEvents()
    return condition()


def _open_sample(window, qapp):
    assert window.load_docx_file(sample_docx_path()) is True
    assert _wait_until(qapp, lambda: not window._parsing)
    return window.current_doc


# -- Cancel ----------------------------------------------------------------------------------------------------------
def test_a_cancelled_parse_worker_reports_nothing_back(qapp):
    worker = DocxParseWorker(sample_docx_path())
    got = []
    worker.signals.finished.connect(lambda d: got.append(d))
    worker.signals.error.connect(lambda e: got.append(e))
    worker.cancel()
    worker.run()                       # stops at its first checkpoint
    qapp.processEvents()
    assert got == []


def test_cancel_while_reading_leaves_what_was_open_exactly_as_it_was(window, qapp, monkeypatch):
    doc = _open_sample(window, qapp)
    started = []
    monkeypatch.setattr(window.thread_pool, "start", lambda w: started.append(w))   # the reader is parked, not run

    assert window.load_docx_file(sample_docx_path()) is True
    dlg = window._parse_dialog
    assert dlg is not None and window._parsing is True and dlg.cancel_btn.isEnabled()
    window._parse_reset = True                                  # as if this was a Re-import
    window._reset_old_signature = "old"

    dlg.cancel_btn.click()                                      # "OOPS no not this one"
    qapp.processEvents()

    assert window._parsing is False and window._parse_dialog is None and dlg.isHidden()
    assert window.current_doc is doc
    assert window._parse_reset is False and window._reset_old_signature == ""
    worker = started[0]
    worker.run()                                                # the reader stops quietly at its next checkpoint
    qapp.processEvents()
    assert window.current_doc is doc and window._parsing is False
    # and a new open works right away
    monkeypatch.undo()
    assert window.load_docx_file(sample_docx_path()) is True
    assert _wait_until(qapp, lambda: not window._parsing)


def test_the_cancel_button_is_greyed_out_for_the_last_step(window, qapp):
    window._begin_parse_ui()
    dlg = window._parse_dialog
    fired = []
    dlg.cancel_requested.connect(lambda: fired.append(1))
    assert dlg.is_cancellable() and dlg.cancel_btn.isEnabled()
    window._enter_build_phase("Building your cards...")
    assert not dlg.cancel_btn.isEnabled() and not dlg.is_cancellable()
    assert not dlg.note_lbl.isHidden() and "can't be cancelled" in dlg.note_lbl.text()
    assert "Building your cards" in dlg.msg_lbl.text()
    dlg._on_cancel_clicked()                                    # even a direct call does nothing now
    assert fired == []
    window._end_parse_ui()


def test_escape_still_does_not_close_the_window(window, qapp):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    window._begin_parse_ui()
    dlg = window._parse_dialog
    dlg.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    dlg.reject()
    assert not dlg.isHidden() and window._parsing
    window._end_parse_ui()


# -- the window stays up until the cards are built --------------------------------------------------------------------
def test_the_progress_window_stays_up_while_the_cards_are_built(window, qapp, monkeypatch):
    seen = {}
    real = window.workspace_view.load_document

    def spy(*a, **k):
        dlg = window._parse_dialog
        seen["dialog_up"] = dlg is not None and not dlg.isHidden()
        seen["parsing"] = window._parsing
        seen["cancel_enabled"] = dlg.cancel_btn.isEnabled() if dlg is not None else None
        return real(*a, **k)

    monkeypatch.setattr(window.workspace_view, "load_document", spy)
    _open_sample(window, qapp)
    assert seen == {"dialog_up": True, "parsing": True, "cancel_enabled": False}
    assert window._parse_dialog is None and window._parsing is False        # and it closes afterwards


# -- projects use the same window -------------------------------------------------------------------------------------
def test_a_project_opens_behind_the_same_progress_window(window, qapp):
    doc = _open_sample(window, qapp)
    window.workspace_view._save_auto_project()
    proj_path = window.workspace_view.current_project_path
    assert proj_path and os.path.isfile(proj_path)

    window.open_file(proj_path)
    assert window._parsing is True and window._parse_dialog is not None            # up at once, no silent freeze
    assert window._parse_dialog.title_lbl.text() == "Opening project"
    assert _wait_until(qapp, lambda: not window._parsing)
    assert window._parse_dialog is None
    assert window.current_doc is not doc and window.current_doc.name == doc.name


def test_a_docx_that_already_has_a_project_opens_behind_the_progress_window_too(window, qapp):
    doc = _open_sample(window, qapp)
    window.workspace_view._save_auto_project()
    window.open_file(sample_docx_path())                  # the project made from it exists, so that one is opened
    assert window._parsing is True and window._parse_dialog.title_lbl.text() == "Opening project"
    assert _wait_until(qapp, lambda: not window._parsing)
    assert window.current_doc is not doc


def test_cancelling_a_project_open_changes_nothing(window, qapp, monkeypatch):
    doc = _open_sample(window, qapp)
    window.workspace_view._save_auto_project()
    proj_path = window.workspace_view.current_project_path
    started = []
    monkeypatch.setattr(window.thread_pool, "start", lambda w: started.append(w))

    window.open_file(proj_path)
    window._parse_dialog.cancel_btn.click()
    qapp.processEvents()
    assert window._parsing is False and window.current_doc is doc
    started[0].run()                                      # the reader finishes, but nobody is listening any more
    qapp.processEvents()
    assert window.current_doc is doc and window._parsing is False


def test_a_second_open_while_one_runs_is_refused_for_projects_too(window, qapp, monkeypatch):
    _open_sample(window, qapp)
    window.workspace_view._save_auto_project()
    proj_path = window.workspace_view.current_project_path
    started = []
    monkeypatch.setattr(window.thread_pool, "start", lambda w: started.append(w))
    window._parsing = True
    window.open_file(proj_path)
    assert started == []
    window._parsing = False


def test_an_unreadable_project_closes_the_window_and_says_so(window, qapp, tmp_path):
    bad = tmp_path / "broken.rainyproj"
    bad.write_text("{ this is not json", encoding="utf-8")
    window.open_file(str(bad))
    assert _wait_until(qapp, lambda: not window._parsing)
    assert window._parse_dialog is None


# -- dropping a file --------------------------------------------------------------------------------------------------
def test_a_dropped_file_is_handed_over_after_the_drop_has_finished(window, qapp):
    card = window.home_view.drop_card
    got = []
    card.file_selected.connect(got.append)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(sample_docx_path())])
    event = QDropEvent(QPointF(5, 5), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    card.dropEvent(event)
    assert got == []                                       # dropEvent returned first (Explorer is free again)
    assert _wait_until(qapp, lambda: bool(got), seconds=3)
    assert [os.path.normpath(p) for p in got] == [os.path.normpath(sample_docx_path())]


# -- starting the app -------------------------------------------------------------------------------------------------
def test_ffmpeg_and_ffprobe_versions_are_asked_once_per_exe(tmp_path, monkeypatch):
    from src.core import ffmpeg_encoder as fe
    from src.core import media_probe as mp

    class Done:
        stdout = "tool version 9.9 Copyright (c) someone\n"

    for module, getter, path_fn in ((fe, fe.get_ffmpeg_status, "get_ffmpeg_path"),
                                    (mp, mp.get_ffprobe_status, "get_ffprobe_path")):
        exe = tmp_path / f"{path_fn}.exe"
        exe.write_bytes(b"x")
        calls = []
        monkeypatch.setattr(module, path_fn, lambda e=exe: str(e))
        monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: calls.append(1) or Done())
        module._VERSION_CACHE.clear()
        assert getter()[:2] == (True, "tool version 9.9")
        getter()
        getter()
        assert len(calls) == 1                              # remembered
        os.utime(exe, (time.time() + 100, time.time() + 100))
        getter()
        assert len(calls) == 2                              # a changed exe (a new download) is asked again


def test_the_hardware_label_never_waits_for_the_encoder_probe(monkeypatch):
    from src.core import ffmpeg_encoder as fe
    monkeypatch.setattr(fe, "_DETECTED_ENCODERS", None)
    monkeypatch.setattr(fe, "cached_encoders", lambda: None)
    result = []
    fe._ENCODER_LOCK.acquire()                              # the background probe is "running"
    try:
        t = threading.Thread(target=lambda: result.append(fe.get_hardware_status_summary(wait=False)), daemon=True)
        t.start()
        t.join(3)
        assert not t.is_alive(), "the label waited for the probe"
    finally:
        fe._ENCODER_LOCK.release()
    assert result == [("Checking hardware...", "libx264")]


def test_the_settings_window_gathers_engine_facts_off_the_main_thread(qapp, monkeypatch):
    from src.core import engine_manager
    from src.core.vo_engine import WhisperModelManager
    from src.ui.components.preferences_dialog import PreferencesDialog

    main_id = threading.get_ident()
    where = []

    def fake_engine(engine_id):
        where.append(threading.get_ident())
        spec = engine_manager.SUPPORTED_ENGINES[engine_id]
        return {"spec": spec, "installed": True, "status_label": "Ready (test)", "path": "x", "hw_info": "test hw"}

    def fake_whisper():
        where.append(threading.get_ident())
        return {"installed": True, "faster_whisper_version": "9.9", "ctranslate2_version": "8.8", "cuda_available": False,
                "cuda_device_count": 0, "cuda_status_message": "CPU Only", "recommended_device": "cpu",
                "recommended_compute_type": "int8"}

    monkeypatch.setattr(engine_manager, "get_engine_status", fake_engine)
    monkeypatch.setattr(WhisperModelManager, "get_engine_status", staticmethod(fake_whisper))
    dlg = PreferencesDialog(None, initial_tab=0)
    try:
        assert _wait_until(qapp, lambda: not getattr(dlg, "_status_busy", True), seconds=15)
        assert where and all(i != main_id for i in where)            # nothing slow ran on the main thread
        assert [ui["badge"].text().strip() for ui in dlg._engine_ui_map.values()] == ["Ready (test)"] * 3
        assert "9.9" in dlg.whisper_engine_badge.text()
        assert dlg._hw_pill.text().startswith("Hardware:") and "Checking" not in dlg._hw_pill.text()
    finally:
        dlg.close()
