"""Script text <-> cards stay in step (Phase 3). Whichever side the editor changed last wins and the other follows;
the .docx is never written, the project file is the truth."""
import copy
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from sample_script import sample_docx_path
from src.core import project_manager as pm
from src.core.database import db
from src.core.parser import parse_docx_file
from src.core.script_sync import (
    apply_script_sync, format_raw_like, plan_script_sync, write_times_into_blocks,
)
from src.core.timecode_engine import apply_times_to_item
from src.ui.window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def doc():
    d = parse_docx_file(sample_docx_path(), fresh=True)
    yield d
    db.delete_overrides(d.file_signature)


def _block_of(doc, item):
    return next(b for b in doc.blocks if b["id"] == item.sync_id)


def _retype(doc, item, old, new):
    """What the editor does in the script editor: change text inside the line (styled spans and plain text)."""
    blocks = copy.deepcopy(doc.blocks)
    b = next(x for x in blocks if x["id"] == item.sync_id)
    assert old in b["text"]
    b["text"] = b["text"].replace(old, new, 1)
    for sp in b["spans"]:
        if old in sp["text"]:
            sp["text"] = sp["text"].replace(old, new, 1)
            break
    return blocks


# -- reading and writing a timestamp in the writer's style ------------------------------------------------------------
def test_a_timestamp_is_written_back_in_the_style_the_writer_used():
    assert format_raw_like(400.0, "6:37", 24) == "6:40"            # no leading zero when the writer had none
    assert format_raw_like(400.0, "06:37", 24) == "06:40"
    assert format_raw_like(3725.0, "6:37", 24) == "1:02:05"        # too long for MM:SS, still no padding
    assert format_raw_like(3725.0, "06:37", 24) == "01:02:05"
    assert format_raw_like(65.0, "0:12:30", 24) == "0:01:05"      # H:MM:SS stays H:MM:SS
    assert format_raw_like(400.5, "6:37", 24) == "00:06:40:12"     # half a second needs the frame part
    assert format_raw_like(400.0, "00:06:37:05", 24) == "00:06:40:00"


def test_frames_in_a_script_timestamp_are_read_as_frames(doc):
    item = doc.items[0]
    blocks = _retype(doc, item, item.raw_timestamp.split(" - ")[0], "00:06:40:12")
    plan = plan_script_sync(doc, blocks, frame_base=24)
    changed = next(i for i in plan.items if i.id == item.id)
    assert changed.start_seconds == pytest.approx(400.5)          # 400 s + 12 frames at 24


# -- cards -> script ---------------------------------------------------------------------------------------------------
def test_editing_a_card_time_rewrites_the_script_line_and_keeps_its_link(doc):
    item = doc.items[0]
    other = doc.items[1]
    other_before = copy.deepcopy(_block_of(doc, other))
    link_before = [s["link"] for s in _block_of(doc, item)["spans"] if s.get("link")]
    apply_times_to_item(item, 400.0, 410.0, 24)
    assert write_times_into_blocks(doc.blocks, item, 24) is True
    b = _block_of(doc, item)
    assert "6:40 - 6:50" in b["text"] and "6:37" not in b["text"]
    assert "".join(s["text"] for s in b["spans"]) == b["text"]
    assert [s["link"] for s in b["spans"] if s.get("link")] == link_before
    assert item.raw_timestamp == "6:40 - 6:50"
    assert _block_of(doc, other) == other_before                  # nothing else is touched


def test_a_card_edit_between_whole_seconds_is_written_with_frames_and_stays_exact(doc):
    item = doc.items[0]
    apply_times_to_item(item, 400.4833, 410.0, 24)
    assert write_times_into_blocks(doc.blocks, item, 24)
    assert "00:06:40:12" in _block_of(doc, item)["text"]          # nearest frame at the project's rate
    plan = plan_script_sync(doc, doc.blocks, frame_base=24)
    kept = next(i for i in plan.items if i.id == item.id)
    assert kept.start_seconds == pytest.approx(400.4833)           # saving again must not round the card's exact time
    assert plan.retimed == []


def test_a_timestamp_that_was_retyped_cannot_be_written_over(doc):
    item = doc.items[0]
    blocks = _retype(doc, item, "6:37", "9:99")                    # not matching what the card remembers any more
    apply_times_to_item(item, 400.0, 410.0, 24)
    assert write_times_into_blocks(blocks, item, 24) is False


# -- script -> cards ---------------------------------------------------------------------------------------------------
def test_an_untouched_script_changes_nothing_and_keeps_every_card_edit(doc):
    item = doc.items[2]
    apply_times_to_item(item, 100.0, 110.0, 24)                    # a card edit that was never written to the script
    item.is_checked = True
    plan = plan_script_sync(doc, doc.blocks, frame_base=24)
    assert [i.id for i in plan.items] == [i.id for i in doc.items]
    assert not plan.added and not plan.removed and not plan.retimed
    again = next(i for i in plan.items if i.id == item.id)
    assert again.start_seconds == 100.0 and again.is_checked


def test_retyping_a_time_in_the_script_replaces_the_cards_hand_edit(doc):
    item = doc.items[0]
    apply_times_to_item(item, 100.0, 110.0, 24)
    db.save_override(doc.file_signature, item.id, item.start_timecode, item.end_timecode, start_sec=100.0, end_sec=110.0)
    item.is_checked = True
    start_txt = item.raw_timestamp.split(" - ")[0]
    # the script still says the writer's time; the editor retypes it, so the script's new time is the newer one
    blocks = _retype(doc, item, "6:37", "7:00")
    item.raw_timestamp = "6:37 - 6:43"                             # what the script said when it was parsed
    plan = plan_script_sync(doc, blocks, frame_base=24)
    new = next(i for i in plan.items if i.id == item.id)
    assert plan.retimed and plan.retimed[0].id == item.id
    assert new.start_seconds == 420.0 and new.raw_timestamp.startswith("7:00")
    assert new.is_checked                                          # the card is the same card
    apply_script_sync(doc, plan)
    assert item.id not in db.get_overrides(doc.file_signature)     # the old hand edit must not come back on reload
    assert start_txt


def test_deleting_a_timestamp_line_removes_its_card_and_adding_one_adds_a_card(doc):
    victim = doc.items[1]
    blocks = [b for b in copy.deepcopy(doc.blocks) if b["id"] != victim.sync_id]
    extra_src = _block_of(doc, doc.items[0])
    new_line = copy.deepcopy(extra_src)
    new_line["id"] = None                                          # a paragraph typed in the editor has no id yet
    new_line["text"] = new_line["text"].replace("6:37", "8:01").replace("6:43", "8:09")
    for sp in new_line["spans"]:
        sp["text"] = sp["text"].replace("6:37", "8:01").replace("6:43", "8:09")
    blocks.append(new_line)
    plan = plan_script_sync(doc, blocks, frame_base=24)
    assert [i.id for i in plan.removed] == [victim.id]
    assert len(plan.added) == 1 and plan.added[0].start_seconds == 8 * 60 + 1
    assert [i.row_index for i in plan.items] == list(range(1, len(plan.items) + 1))
    assert "remove 1 card" in plan.summary() and "add 1" in plan.summary()
    assert all(isinstance(b["id"], int) for b in plan.blocks)      # new paragraphs got an id
    assert len(doc.items) == len(plan.items)                       # planning alone changed nothing
    assert doc.items[1].id == victim.id


def test_applying_a_plan_updates_the_document(doc):
    victim = doc.items[1]
    db.save_override(doc.file_signature, victim.id, "00:01:00:00", "00:01:09:00")
    blocks = [b for b in copy.deepcopy(doc.blocks) if b["id"] != victim.sync_id]
    plan = plan_script_sync(doc, blocks, frame_base=24)
    apply_script_sync(doc, plan)
    assert victim.id not in [i.id for i in doc.items]
    assert victim.id not in db.get_overrides(doc.file_signature)
    assert doc.blocks is plan.blocks and doc.raw_html


# -- the workspace -----------------------------------------------------------------------------------------------------
@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "PROJECTS_DIR", str(tmp_path / "Projects"))
    monkeypatch.setattr(pm, "AUTOSAVE_DIR", str(tmp_path / "Projects" / ".autosave"))
    pm.project_manager.ensure_directories()
    w = MainWindow()
    w._gated = False
    yield w
    w.workspace_view.close()


def _open_sample(window, qapp):
    assert window.load_docx_file(sample_docx_path()) is True
    QThreadPool.globalInstance().waitForDone(20000)
    for _ in range(5):
        qapp.processEvents()
    return window.current_doc


def test_editing_a_card_time_updates_the_script_text_in_the_project(window, qapp):
    d = _open_sample(window, qapp)
    wv = window.workspace_view
    item = d.items[0]
    wv._on_item_times_edited(item.id, 400.0, 410.0)
    assert "6:40 - 6:50" in _block_of(d, item)["text"]
    assert item.raw_timestamp == "6:40 - 6:50"
    wv._refresh_script_view()
    assert "6:40" in wv.script_viewer.browser.toPlainText()        # and the viewer shows it


def test_a_card_edit_made_while_the_script_editor_is_open_is_written_when_you_save(window, qapp):
    d = _open_sample(window, qapp)
    wv = window.workspace_view
    item = d.items[0]
    wv.script_viewer.set_edit_mode(True)
    wv._on_item_times_edited(item.id, 400.0, 410.0)
    assert "6:37" in _block_of(d, item)["text"] and item.id in wv._writeback_pending      # held back, not lost
    wv._on_save_requested(copy.deepcopy(d.blocks))
    assert "6:40 - 6:50" in _block_of(d, item)["text"]
    assert next(i for i in d.items if i.id == item.id).start_seconds == 400.0
    assert not wv._writeback_pending


def test_saving_the_script_updates_the_cards_and_asks_before_removing_any(window, qapp, monkeypatch):
    d = _open_sample(window, qapp)
    wv = window.workspace_view
    sv = wv.script_viewer
    victim = d.items[1]
    gone = [b for b in copy.deepcopy(d.blocks) if b["id"] != victim.sync_id]
    count = len(d.items)

    asked = []
    monkeypatch.setattr("src.ui.components.sync_confirm.confirm_card_removal", lambda plan, parent: asked.append(plan) or False)
    sv.set_edit_mode(True)
    monkeypatch.setattr(sv, "extract_edited_blocks", lambda: copy.deepcopy(gone))
    sv.save_edits()
    assert asked and len(asked[0].removed) == 1
    assert sv.is_edit_mode and len(d.items) == count               # Cancel: still editing, nothing changed

    monkeypatch.setattr("src.ui.components.sync_confirm.confirm_card_removal", lambda plan, parent: True)
    sv.save_edits()
    assert not sv.is_edit_mode
    assert len(window.current_doc.items) == count - 1
    assert victim.id not in [i.id for i in window.current_doc.items]
    assert len(wv.timeline_list.card_widgets) == count - 1          # the cards on screen followed


def test_retyping_a_card_time_in_the_script_shows_on_the_card_without_asking(window, qapp, monkeypatch):
    d = _open_sample(window, qapp)
    wv = window.workspace_view
    item = d.items[0]
    monkeypatch.setattr("src.ui.components.sync_confirm.confirm_card_removal", lambda plan, parent: pytest.fail("asked"))
    wv.script_viewer.set_edit_mode(True)
    blocks = _retype(d, item, "6:37", "7:00")
    wv.script_viewer.pre_save_check(blocks)
    wv._on_save_requested(blocks)
    now = next(i for i in window.current_doc.items if i.id == item.id)
    assert now.start_seconds == 420.0
    assert wv.timeline_list.card_widgets[item.id].item.start_seconds == 420.0


def test_a_line_with_a_trailing_nbsp_span_still_gets_its_time_written_back():
    """Word ends some lines with a lone non-breaking-space span that block['text'] doesn't contain."""
    from types import SimpleNamespace
    from src.core.script_sync import write_times_into_blocks
    text = "Play Star Bork 1 - Trim 8.mp4 14:53 -15:13"
    blocks = [{"id": 191, "text": text, "spans": [{"text": text, "link": "https://x"}, {"text": " "}]}]
    item = SimpleNamespace(raw_timestamp="14:53 - 15:13", is_single=False, sync_id=191,
                           start_seconds=14 * 60 + 51 + 9 / 24, end_seconds=15 * 60 + 15 + 2 / 24)
    assert write_times_into_blocks(blocks, item, 24)
    assert blocks[0]["text"] == "Play Star Bork 1 - Trim 8.mp4 00:14:51:09 -00:15:15:02"
    assert "".join(s["text"] for s in blocks[0]["spans"]) == blocks[0]["text"] + " "
    assert blocks[0]["spans"][0]["link"] == "https://x"


def test_a_side_the_editor_changed_is_written_as_the_card_shows_it_and_the_other_side_is_left_alone():
    from types import SimpleNamespace
    from src.core.script_sync import write_times_into_blocks
    blocks = [{"id": 5, "text": "Play x.mp4 14:53 - 15:13", "spans": [{"text": "Play x.mp4 14:53 - 15:13"}]}]
    item = SimpleNamespace(raw_timestamp="14:53 - 15:13", is_single=False, sync_id=5,
                           start_seconds=891.9, end_seconds=913.0)          # only the In was moved
    assert write_times_into_blocks(blocks, item, 30, shown_in="00:14:52:00", shown_out="00:15:13:02")
    assert blocks[0]["text"] == "Play x.mp4 00:14:52:00 - 15:13"           # Out untouched: the writer's text stays
