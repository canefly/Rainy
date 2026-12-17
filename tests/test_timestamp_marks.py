"""The editor's own say over timestamps: "Don't use as A-roll" and hand-made cards (core/timestamp_marks.py)."""
import json
from dataclasses import asdict

import pytest

from src.core import timestamp_marks as marks
from src.core.models import DocumentState
from src.core.parser import build_raw_html
from src.core.project_manager import ProjectData, project_manager
from src.core.script_sync import apply_script_sync, plan_script_sync, _lines_from_blocks
from src.core.parser import extract_script_items

LINK = "https://drive.google.com/file/d/abc123/view"


def _block(bid, text, link=None, editor=False):
    return {"id": bid, "text": text, "isEditorLine": editor, "isHeader": False, "headerLevel": None, "images": [],
            "spans": [{"text": text, "bold": False, "italic": False, "link": link}]}


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _doc():
    blocks = [
        _block(0, "Play clip (2080) 0:42-0:44", link=LINK),
        _block(1, "@editor cut these. Do not use 0:45-0:46", editor=True),
        _block(2, "Some narration."),
        _block(3, "More narration."),
        _block(4, "Even more narration."),
        _block(5, "And more."),
        _block(6, "Later he says it at 1.23 - 1.30 on camera."),
        _block(7, "Play clip 2:00-2:10", link=LINK),
    ]
    items, notes, _, links = extract_script_items(_lines_from_blocks(blocks), None, {}, 30)
    return DocumentState(id="d", file_signature="", name="t", file_path="", raw_html=build_raw_html(blocks, {}),
                         items=items, notes=notes, links=list(links), blocks=blocks)


def _raws(doc):
    return [i.raw_timestamp for i in doc.items]


def test_excluded_card_is_not_counted_and_keeps_numbers():
    doc = _doc()
    rows = [i.row_index for i in doc.items]
    marks.find_item(doc.items, 1, "0:45-0:46").excluded = True
    assert "0:45 - 0:46" not in [i.raw_timestamp for i in doc.active_items()]
    assert [i.row_index for i in doc.items] == rows


def test_manual_card_from_loose_text_takes_next_number_in_script_order():
    doc = _doc()
    before = {i.id: i.row_index for i in doc.items}
    item = marks.add_manual_item(doc, 6, "1.23 - 1.30", 30)
    assert item and item.manual and item.links
    assert (item.start_seconds, item.end_seconds) == (83.0, 90.0)
    assert item.row_index == len(before) + 1
    assert {i.id: i.row_index for i in doc.items if i.id in before} == before
    assert doc.items.index(item) < doc.items.index(marks.find_item(doc.items, 7, "2:00 - 2:10"))
    assert marks.add_manual_item(doc, 6, "1.23 - 1.30", 30) is None           # not twice
    assert marks.add_manual_item(doc, 6, "1.23", 30) is None                  # needs an Out
    assert marks.add_manual_item(doc, 6, "1:30 - 1:23", 30) is None           # backwards


def test_marks_survive_editing_the_script():
    doc = _doc()
    marks.find_item(doc.items, 1, "0:45-0:46").excluded = True
    manual = marks.add_manual_item(doc, 6, "1.23 - 1.30", 30)
    edited = [dict(b) for b in doc.blocks]
    edited[2] = _block(2, "Rewritten narration.")
    apply_script_sync(doc, plan_script_sync(doc, edited, frame_base=30))
    assert marks.find_item(doc.items, 1, "0:45-0:46").excluded
    kept = next(i for i in doc.items if i.id == manual.id)
    assert kept.manual and kept.start_seconds == 83.0
    assert len({i.row_index for i in doc.items}) == len(doc.items)


def test_deleting_the_line_removes_the_manual_card():
    doc = _doc()
    manual = marks.add_manual_item(doc, 6, "1.23 - 1.30", 30)
    edited = [b for b in doc.blocks if b["id"] != 6]
    plan = plan_script_sync(doc, edited, frame_base=30)
    assert [i.id for i in plan.removed] == [manual.id]


def test_marks_round_trip_and_reapply_to_a_fresh_read(tmp_path):
    doc = _doc()
    marks.find_item(doc.items, 1, "0:45-0:46").excluded = True
    marks.add_manual_item(doc, 6, "1.23 - 1.30", 30)
    path = str(tmp_path / "p.rainyproj")
    project_manager.save_project(path, ProjectData(project_name="t", items=[asdict(i) for i in doc.items],
                                                   blocks=doc.blocks, links=doc.links))
    loaded = project_manager.load_project(path)
    assert _raws(loaded.to_document_state()) == _raws(doc)
    assert [i.excluded for i in loaded.to_document_state().items] == [i.excluded for i in doc.items]

    fresh = _doc()
    marks.restore_marks(fresh, loaded.items)
    marks.restore_marks(fresh, loaded.items)                                   # safe to run twice
    assert _raws(fresh) == _raws(doc)
    assert [(i.excluded, i.manual) for i in fresh.items] == [(i.excluded, i.manual) for i in doc.items]


def test_project_saved_before_the_marks_loads_unchanged(tmp_path):
    doc = _doc()
    old_items = [{k: v for k, v in asdict(i).items() if k not in ("excluded", "manual")} for i in doc.items]
    path = tmp_path / "old.rainyproj"
    path.write_text(json.dumps({"format_version": 2, "project_name": "old", "items": old_items,
                                "blocks": doc.blocks, "links": doc.links}), encoding="utf-8")
    restored = project_manager.load_project(str(path)).to_document_state()
    assert [asdict(i) for i in restored.items] == [asdict(i) for i in doc.items]
    assert restored.active_items() == restored.items

    fresh = _doc()
    marks.restore_marks(fresh, old_items)
    assert _raws(fresh) == _raws(doc)


def test_excluded_cut_is_left_out_of_the_premiere_xml(tmp_path):
    from src.core.xml_exporter import export_fcp_xml_file
    doc = _doc()

    def count():
        out = tmp_path / "s.xml"
        export_fcp_xml_file(str(out), doc, footage_folder="", linked_footage={})
        return out.read_text(encoding="utf-8").count("<clipitem ")

    all_clips = count()
    marks.find_item(doc.items, 1, "0:45-0:46").excluded = True
    assert 0 < count() < all_clips


def test_card_menu_and_script_menu(qapp):
    from src.ui.components.script_viewer import ScriptViewer
    from src.ui.components.timeline_card import TimelineCueCard

    doc = _doc()
    item = marks.find_item(doc.items, 1, "0:45-0:46")
    card = TimelineCueCard(item)
    asked = []
    card.exclude_requested.connect(lambda i, v: asked.append((i, v)))
    menu = card.build_context_menu()
    assert [a.text() for a in menu.menuActions()] == ["Don't use as A-roll"]
    menu.menuActions()[0].trigger()
    assert asked == [(item.id, True)]
    item.excluded = True
    card.refresh_marks()
    assert card.build_context_menu().menuActions()[0].text() == "Use as A-roll again"

    viewer = ScriptViewer()
    viewer.load_document_state(doc)
    document = viewer.browser.document()
    cursor = document.find("1.23 - 1.30")
    assert not cursor.isNull()
    viewer.browser.setTextCursor(cursor)
    choices = viewer.timestamp_menu_choices(viewer.browser.cursorRect().center() * 0)
    assert [label for label, _ in choices] == ["Use as timestamp: 1.23 - 1.30"]
    added = []
    viewer.use_timestamp_requested.connect(lambda line, text: added.append((line, text)))
    choices[0][1]()
    assert added == [(6, "1.23 - 1.30")]
    struck = document.find("0:45-0:46")
    assert struck.charFormat().fontStrikeOut()


def test_ai_script_withholds_the_text_of_an_excluded_line():
    from src.core.vo_engine import build_masked_script_payload
    doc = _doc()
    marks.find_item(doc.items, 1, "0:45-0:46").excluded = True
    line = next(p for p in build_masked_script_payload(doc)["masked_paragraphs"] if p["block_id"] == 1)
    assert line["type"] == "NOT_AROLL"
    assert "0:45" not in line["text"] and "0:46" not in line["text"]


def test_ai_cannot_export_an_excluded_cut_by_leaving_out_its_id(tmp_path):
    from src.core.xml_exporter import generate_assembled_fcp_xml
    doc = _doc()
    bad = marks.find_item(doc.items, 1, "0:45-0:46")
    bad.links = [LINK]
    for other in doc.items:
        if other is not bad:
            other.links = []
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    from src.core.parser import normalize_link
    linked = {normalize_link(LINK): str(clip)}
    seg = [{"type": "AROLL_CLIP", "matched_footage_path": str(clip), "in_frame": 45 * 30, "out_frame": 46 * 30}]

    def export():
        report = {}
        xml = generate_assembled_fcp_xml(doc, assembly_segments=seg, linked_footage=linked, report=report)
        return "[A-ROLL]" in xml, report.get("skipped_not_aroll")

    assert export() == (True, None)
    bad.excluded = True
    included, skipped = export()
    assert not included and skipped


def test_audio_drift_measure():
    from src.core.audio_timestamps import is_uneven, max_drift
    step = 1024 / 48000
    clean = [i * step for i in range(2000)]
    assert not is_uneven(max_drift(clean))
    holed = [t + (0.128 if i >= 900 else 0) for i, t in enumerate(clean)]
    assert abs(max_drift(holed) - 0.128) < 0.005
    assert is_uneven(max_drift(holed))


def test_ai_tools_never_see_an_excluded_card():
    from src.core.vo_engine import build_masked_script_payload
    from src.core.xml_exporter import build_default_assembly_segments_from_locks, footage_report
    doc = _doc()
    bad = marks.find_item(doc.items, 1, "0:45-0:46")
    bad.vo_cut_after_sec, bad.vo_status = 12.0, "LOCKED"           # even one the AI locked earlier
    marks.find_item(doc.items, 7, "2:00-2:10").vo_cut_after_sec = 30.0

    def rows(payload):
        return [m["row_index"] for m in payload["aroll_manifest"]]

    assert bad.row_index in rows(build_masked_script_payload(doc))
    bad.excluded = True
    payload = build_masked_script_payload(doc)
    assert bad.row_index not in rows(payload)
    assert payload["total_aroll_clips"] == len(doc.items) - 1
    assert all(c["row_index"] != bad.row_index for c in footage_report(doc)["clips"])
    segments = build_default_assembly_segments_from_locks(doc)
    assert all(s.get("script_item_id") != bad.id and s.get("row_index") != bad.row_index
               for s in segments if s.get("type") == "AROLL_CLIP")
