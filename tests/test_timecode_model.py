"""One timecode model: exact seconds are the stored truth; the shown timecode, the clipboard, the trimmer, the MCP and
the XML are all derived from them in one place. What the editor types or trims is the truth (it survives the
auto-conform switch), the XML counts frames at the true rate, and the AI is told whether auto-conform is on."""
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from src.core import item_times
from src.core.database import db
from src.core.models import ScriptItem
from src.core.timecode_engine import (
    ConformInfo, apply_times_to_item, conform_info_from_probe, conform_seconds, format_script_time,
    parse_script_time, premiere_tc_to_script_seconds, resolve_times, seconds_to_frames, shown_to_script_seconds,
    xml_source_seconds,
)
from src.core.xml_exporter import item_source_frames, parse_timecode_to_frames

NTSC = ConformInfo(fps=23.976, nominal=24, offset_sec=0.0, embedded_tc="")
CAM = ConformInfo(fps=29.97, nominal=30, offset_sec=1.0, embedded_tc="01:00:00:00")


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(autouse=True)
def _conform_default():
    db.set_setting("auto_conform_smpte", "true")
    yield
    db.set_setting("auto_conform_smpte", "true")


def _item(start=1252.0, end=1267.0, links=None, single=False):
    return ScriptItem(
        id="m-1", row_index=1, raw_timestamp="20:52 - 21:07", start_timecode="20:52", start_seconds=start,
        end_timecode="" if single else "21:07", end_seconds=end, duration_seconds=end - start, duration_display="15s",
        text="cue", is_single=single, sync_id=1, links=links or ["https://drive.google.com/file/d/1MODELcccccccccc/view"],
    )


def _probe(tmp_path, name="clip.mp4", fps=23.976, start_time=0.0, start_tc=None):
    path = str(tmp_path / name)
    with open(path, "wb") as f:
        f.write(b"0" * 1024)
    st = os.stat(path)
    db.store_local_media_probe(
        file_path=path, file_size=st.st_size, mtime=st.st_mtime, duration_seconds=3600.0, duration_display="1h",
        width=1920, height=1080, resolution="1080p", frame_rate=fps, audio_channels=2, sample_rate=48000,
        video_codec="h264", audio_codec="aac", start_time=start_time, start_timecode=start_tc, is_vfr=False,
        avg_frame_rate=fps,
    )
    return path


# -- the engine -------------------------------------------------------------------------------------------------------
def test_script_time_text_round_trips_exactly():
    for sec in (0.0, 96.0, 96.5, 1252.0, 3601.25):
        assert abs(parse_script_time(format_script_time(sec, 24), 24) - sec) <= 1 / 48
    assert format_script_time(96.0, 24) == "00:01:36:00"
    assert parse_script_time("20:52") == 1252.0 and parse_script_time("nonsense") is None


@pytest.mark.parametrize("info", [NTSC, CAM])
def test_what_the_editor_types_converts_back_to_the_same_script_seconds(info):
    for sec in (0.0, 96.0, 96.5, 500.123, 1252.0, 3601.25):
        shown = conform_seconds(sec, info)
        back = premiere_tc_to_script_seconds(shown, info)
        assert back is not None and abs(back - sec) <= 1.5 / info.fps


def test_shown_form_follows_the_switch_and_the_footage():
    on = resolve_times(1252.0, 1267.0, CAM, True, script_in_text="20:52", script_out_text="21:07")
    assert on.conformed and on.shown_in == conform_seconds(1252.0, CAM) and on.script_in == "20:52"
    off = resolve_times(1252.0, 1267.0, CAM, False, script_in_text="20:52", script_out_text="21:07")
    assert not off.conformed and off.shown_in == "20:52" and off.shown_out == "21:07"
    unlinked = resolve_times(1252.0, 1267.0, None, True, script_in_text="20:52", script_out_text="21:07")
    assert not unlinked.conformed and unlinked.shown_in == "20:52"


def test_typing_is_read_in_the_form_the_editor_sees():
    assert shown_to_script_seconds("00:20:50:45", conform_info_from_probe(SimpleNamespace(
        frame_rate=59.94, start_time=0.0, start_timecode="", is_vfr=False)), True) == pytest.approx(1252.0, abs=0.03)
    assert shown_to_script_seconds("20:52", None, False) == 1252.0
    assert shown_to_script_seconds("not a time", NTSC, True) is None


def test_apply_times_to_item_keeps_exact_seconds_and_derives_the_text():
    it = _item()
    apply_times_to_item(it, 1252.5, 1260.0, nominal=24)
    assert it.start_seconds == 1252.5 and it.end_seconds == 1260.0 and it.duration_seconds == 7.5
    assert it.start_timecode == "00:20:52:12" and it.end_timecode == "00:21:00:00" and it.duration_display == "7s"
    single = _item(single=True)
    apply_times_to_item(single, 10.0, 99.0, nominal=24)
    assert single.end_seconds == 10.0                     # a single timestamp has no Out


def test_xml_source_seconds_adds_only_the_container_offset_and_only_when_conforming():
    assert xml_source_seconds(100.0, CAM, True) == 101.0         # embedded timecode is NOT added (the XML has no source TC)
    assert xml_source_seconds(100.0, CAM, False) == 100.0
    assert xml_source_seconds(100.0, None, True) == 100.0


# -- the XML ----------------------------------------------------------------------------------------------------------
def test_xml_conform_on_counts_script_seconds_at_the_true_ntsc_rate():
    """ON: 20:52 is 1252 real seconds. At 23.976 that is frame 30018."""
    it = _item()
    in_frame, out_frame = item_source_frames(it, {}, 23.976, 24, True)
    assert in_frame == seconds_to_frames(1252.0, 23.976, 24) == 30018
    assert out_frame == seconds_to_frames(1267.0, 23.976, 24)


def test_xml_conform_off_uses_the_writers_numbers_exactly_as_written():
    """OFF: 20:52 is read as timecode 00:20:52:00 = frame 30048 (what the old exporter did). Nothing corrected."""
    it = _item()
    in_frame, out_frame = item_source_frames(it, {}, 23.976, 24, False)
    assert in_frame == parse_timecode_to_frames("00:20:52:00", 23.976) == 30048
    assert out_frame == parse_timecode_to_frames("00:21:07:00", 23.976)


def test_xml_follows_the_conform_switch_for_footage_with_a_start_offset(tmp_path):
    path = _probe(tmp_path, start_time=1.0)
    it = _item(links=["https://drive.google.com/file/d/1OFFSETcccccccccc/view"])
    linked = {it.links[0]: path}
    on = item_source_frames(it, linked, 23.976, 24, True)
    off = item_source_frames(it, linked, 23.976, 24, False)
    assert on[0] == seconds_to_frames(1253.0, 23.976, 24)
    assert off[0] == 1252 * 24                                    # raw: no offset, no frame-rate correction
    assert on[0] == seconds_to_frames(1253.0, 23.976, 24)


# -- stored overrides keep exact seconds ----------------------------------------------------------------------------------
def test_overrides_carry_exact_seconds_so_a_reload_cannot_drift():
    db.save_override("sig-model", "m-1", "00:20:52:12", "00:21:00:00", start_sec=1252.5, end_sec=1260.0)
    ov = db.get_overrides("sig-model")["m-1"]
    assert ov["start_sec"] == 1252.5 and ov["end_sec"] == 1260.0 and ov["dur_sec"] == 7.5
    db.delete_overrides("sig-model")


# -- the card ---------------------------------------------------------------------------------------------------------
def test_an_edit_survives_the_conform_switch_and_shows_in_the_form_asked_for(qapp, tmp_path):
    from src.ui.components.timeline_card import TimelineCueCard
    path = _probe(tmp_path, fps=59.94)
    it = _item(links=["https://drive.google.com/file/d/1CARDcccccccccccc/view"])
    linked = {it.links[0]: path}
    card = TimelineCueCard(it)
    card.set_linked_footage(linked)

    # the editor types what they see (a Premiere timecode) and it becomes the truth
    parsed = item_times.parse_shown_pair(it, linked, "00:21:00:00", "00:21:10:00")
    assert not isinstance(parsed, str)
    apply_times_to_item(it, parsed[0], parsed[1], nominal=60)
    card.refresh_times()
    assert card.start_btn.text() == "00:21:00:00"                 # conform on: exactly what they typed

    db.set_setting("auto_conform_smpte", "false")
    card.update_displayed_timecodes()
    assert card.start_btn.text() == it.start_timecode             # conform off: the script-time form of the same moment
    assert abs(it.start_seconds - parsed[0]) < 1e-9               # and the stored truth never moved
    db.set_setting("auto_conform_smpte", "true")
    card.update_displayed_timecodes()
    assert card.start_btn.text() == "00:21:00:00"
    card.close()


def test_the_edit_window_rejects_bad_times(qapp):
    it = _item()
    assert isinstance(item_times.parse_shown_pair(it, {}, "garbage", "21:07"), str)
    assert isinstance(item_times.parse_shown_pair(it, {}, "21:00", "20:00"), str)      # Out before In
    assert item_times.parse_shown_pair(it, {}, "21:00", "21:30") == (1260.0, 1290.0)


def test_right_clicking_a_card_timestamp_asks_to_edit_it(qapp, monkeypatch):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from src.ui.components.timeline_card import TimelineCueCard
    opened = []
    monkeypatch.setattr(TimelineCueCard, "_on_edit_timestamp", lambda self: opened.append(self.item.id))   # no real dialog
    card = TimelineCueCard(_item())
    for btn in (card.start_btn, card.end_btn):
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(2, 2), Qt.RightButton, Qt.RightButton, Qt.NoModifier)
        btn.mousePressEvent(ev)
    assert opened == ["m-1", "m-1"]
    # a left click still copies, it never opens the editor
    left = QMouseEvent(QEvent.MouseButtonPress, QPointF(2, 2), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    card.start_btn.mousePressEvent(left)
    assert opened == ["m-1", "m-1"]
    card.close()


def test_the_edit_dialog_saves_what_was_typed_as_script_seconds(qapp):
    from src.ui.components.timestamp_edit_dialog import TimestampEditDialog
    from PySide6.QtWidgets import QWidget
    host = QWidget()
    host.resize(900, 600)
    it = _item()
    dlg = TimestampEditDialog(it, {}, host)
    assert dlg.in_edit.text() == "20:52" and dlg.out_edit.text() == "21:07"      # no footage: the script's own times
    dlg.in_edit.setText("21:00")
    dlg.out_edit.setText("21:30")
    assert dlg.validate() is True and (dlg.in_sec, dlg.out_sec) == (1260.0, 1290.0)
    dlg.out_edit.setText("20:00")
    assert dlg.validate() is False and not dlg.error_lbl.isHidden()
    host.close()


# -- the trimmer follows the same logic ---------------------------------------------------------------------------------
def test_the_trimmer_shows_and_stores_times_like_the_cards(qapp):
    from src.ui.components.aroll_trimmer_window import ARollTrimmerWindow
    win = ARollTrimmerWindow()
    it = _item(start=1252.0, end=1267.0)
    win.load_item(it, footage_path=None, doc_signature="sig-trim-model")
    win.probed_media = SimpleNamespace(frame_rate=59.94, start_time=0.0, start_timecode="", is_vfr=False)
    win._nominal_fps = 59.94
    win._in_seconds, win._out_seconds = 1252.0, 1267.0

    win._update_in_out_displays()
    assert win.in_tc_lbl.text() == "00:20:50:45" and win.out_tc_lbl.text() == "00:21:05:44"     # conformed, like the card
    db.set_setting("auto_conform_smpte", "false")
    win.refresh_conform_display()
    assert win.in_tc_lbl.text() == "00:20:52:00" and win.out_tc_lbl.text() == "00:21:07:00"      # the script time, like the card
    db.set_setting("auto_conform_smpte", "true")

    # trimming stores exact seconds (not text) and persists them with the override
    win._on_in_changed_direct(1253.5)
    assert it.start_seconds == 1253.5
    win.flush_trim_overrides()
    ov = db.get_overrides("sig-trim-model")[it.id]
    assert ov["start_sec"] == 1253.5 and ov["end_sec"] == 1267.0
    db.delete_overrides("sig-trim-model")
    win.close()


# -- the MCP ----------------------------------------------------------------------------------------------------------
def test_the_ai_is_told_whether_auto_conform_is_on_and_sees_both_times(qapp, tmp_path):
    from sample_script import sample_docx_path
    from src.core.parser import parse_docx_file
    from src.core.vo_engine import build_masked_script_payload
    doc = parse_docx_file(sample_docx_path())
    on = build_masked_script_payload(doc, linked_footage={}, fps=23.976)
    assert on["auto_conform_smpte"] is True and "ON" in on["timestamp_note"]
    cue = on["aroll_manifest"][0]
    assert {"smpte_in", "smpte_out", "script_in", "script_out", "conformed", "in_frame", "out_frame"} <= set(cue)
    assert cue["conformed"] is False                     # nothing linked, so nothing to conform
    db.set_setting("auto_conform_smpte", "false")
    off = build_masked_script_payload(doc, linked_footage={}, fps=23.976)
    assert off["auto_conform_smpte"] is False and "OFF" in off["timestamp_note"]
    assert 'tc="script"' in " ".join(p["text"] for p in off["masked_paragraphs"] if p["type"] == "AROLL_CUE")


def test_the_ai_sees_an_edited_time_in_the_form_it_asked_for(qapp, tmp_path):
    from sample_script import sample_docx_path
    from src.core.parser import parse_docx_file
    from src.core.vo_engine import build_masked_script_payload
    doc = parse_docx_file(sample_docx_path())
    first = doc.items[0]
    apply_times_to_item(first, 700.0, 710.0, nominal=24)
    payload = build_masked_script_payload(doc, linked_footage={}, fps=23.976)
    cue = next(c for c in payload["aroll_manifest"] if c["item_id"] == first.id)
    assert cue["script_in"] == "00:11:40:00" and cue["in_frame"] == seconds_to_frames(700.0, 23.976, 24)
