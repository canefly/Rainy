"""Timeline cues: the AI times a still (V2) or leaves a marker; Rainy turns VO time into the final sequence frame."""
import base64
import json
import os
import sys
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.core import vo_assembly as A
from src.core import vo_cues as C
from src.core.models import DocumentState
from src.core.xml_exporter import generate_assembled_fcp_xml
from tests.test_vo_assembly import LINES, OFFSETS, _doc, _item, _manifest, _save

FPS = 24.0
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


def _with_words(tmp_path, stray=None):
    """The shared VO fixture, with Whisper words spread evenly across every line (part-local time, like a transcript)."""
    m = _manifest(tmp_path)
    for seg, (i, p, a, b, text) in zip(m["segments"], LINES):
        toks = text.split()
        step = (b - 0.08 - (a + 0.04)) / len(toks)
        seg["words"] = [{"w": t, "s": round(a + 0.04 + k * step, 3), "e": round(a + 0.04 + (k + 0.8) * step, 3), "p": 0.9}
                        for k, t in enumerate(toks)]
    if stray:                                  # a word Whisper put inside the deleted silence after line 0
        m["segments"][0]["words"].append({"w": stray[0], "s": stray[1], "e": stray[1] + 0.2, "p": 0.5})
    return m


def _doc_with_words(tmp_path, items, cues=None, stray=None):
    doc = _doc(tmp_path, items, m=_with_words(tmp_path, stray))
    doc.vo_cues = list(cues or [])
    return doc


def _model(doc):
    return A.load_cut_model(doc)


def _word(words, text, nth=0):
    return [w for w in words if w["word"] == text][nth]


def _root(xml):
    return ET.fromstring(xml.split("<!DOCTYPE xmeml>\n", 1)[1])


def _v_tracks(xml):
    return _root(xml).find("sequence").findall("./media/video/track")


def _seq_markers(xml):
    return [{"name": m.find("name").text, "comment": m.find("comment").text, "in": int(m.find("in").text),
             "out": int(m.find("out").text)} for m in _root(xml).find(".//sequence").findall("marker")]


# -- words ------------------------------------------------------------------------------------------------------------
def test_words_come_back_in_vo_time_with_the_part_offset_and_flag_the_cut_ones(tmp_path):
    doc = _doc_with_words(tmp_path, [], stray=("ghost", 4.0))      # 4.0 s is inside the silence between lines 0 and 1
    words = C.vo_words(_model(doc).manifest, _model(doc))
    times = [w["vo_time_sec"] for w in words]
    assert times == sorted(times) and [w["id"] for w in words] == [f"w{i}" for i in range(len(words))]
    assert _word(words, "Three")["vo_time_sec"] > 20.0, "Part 2's words sit on the joined clock (offset 20 s)"
    assert _word(words, "ghost")["kept"] is False and _word(words, "car")["kept"] is True


def test_the_words_reply_lists_lines_leaves_out_cut_words_and_can_be_narrowed(tmp_path):
    doc = _doc_with_words(tmp_path, [], stray=("ghost", 4.0))
    model = _model(doc)
    full = C.words_payload(doc, model.manifest, model)
    assert full["removed_words"] == 1 and "ghost" not in json.dumps(full["lines"])
    assert [l["segment_id"] for l in full["lines"]] == [0, 1, 2, 3, 4, 5]
    wid, word, t = full["lines"][0]["words"][0]
    assert word == "The" and wid == "w0" and 0.9 < t < 1.2
    part = C.words_payload(doc, model.manifest, model, start_id=4, end_id=5)
    assert [l["segment_id"] for l in part["lines"]] == [4, 5]
    found = C.words_payload(doc, model.manifest, model, find="searched")
    assert [l["segment_id"] for l in found["lines"]] == [2]
    assert "VO time" in full["time_clock"] and full["cues"] == []


def test_a_long_reply_is_cut_and_says_where_to_continue(tmp_path, monkeypatch):
    doc = _doc_with_words(tmp_path, [])
    model = _model(doc)
    monkeypatch.setattr(C, "MAX_WORDS_PER_REPLY", 12)
    first = C.words_payload(doc, model.manifest, model)
    assert first["truncated"] is True and 0 < first["returned_lines"] < 6
    rest = C.words_payload(doc, model.manifest, model, start_id=first["next_start_id"])
    assert rest["lines"][0]["segment_id"] == first["next_start_id"]


def test_no_per_word_data_says_so(tmp_path):
    doc = _doc(tmp_path, [])
    model = _model(doc)
    out = C.words_payload(doc, model.manifest, model)
    assert out["total_words"] == 0 and "per-word" in out["note"]


# -- storing cues -----------------------------------------------------------------------------------------------------
def test_adding_cues_by_word_keeps_the_word_and_what_was_heard_around_it(tmp_path):
    doc = _doc_with_words(tmp_path, [])
    model = _model(doc)
    words = C.vo_words(model.manifest, model)
    river = _word(words, "river.")
    out = C.apply_changes(doc, model.manifest, model, {"add": [
        {"kind": "still", "at_word": river["id"], "text": "photo of the river", "duration_sec": 99},
        {"kind": "marker", "at_word": river["id"], "text": "is this the right river?", "marker_type": "unsure"},
        {"kind": "marker", "vo_time_sec": 2.0, "text": "plain note", "marker_type": "nonsense"},
    ]})
    assert not out.get("rejected") and out["total_cues"] == 3 and out["stills"] == 1 and out["markers"] == 2
    by_text = {c["text"]: c for c in doc.vo_cues}
    still = by_text["photo of the river"]
    assert still["vo_time_sec"] == pytest.approx(river["vo_time_sec"] - C.STILL_LEAD_SEC, abs=1e-3), "a photo starts a hair early"
    assert still["duration_sec"] == C.STILL_MAX_SEC and still["word"] == "river." and "searched the river." in still["heard"]
    assert by_text["is this the right river?"]["vo_time_sec"] == river["vo_time_sec"], "a marker sits on the word"
    assert by_text["is this the right river?"]["marker_type"] == "unsure"
    assert by_text["plain note"]["marker_type"] == "note" and by_text["plain note"]["vo_time_sec"] == 2.0
    assert len({c["id"] for c in doc.vo_cues}) == 3 and all(c["author"] == "ai" for c in doc.vo_cues)


def test_bad_cues_are_refused_with_a_reason_and_never_guessed(tmp_path):
    doc = _doc_with_words(tmp_path, [], stray=("ghost", 4.0))
    model = _model(doc)
    words = C.vo_words(model.manifest, model)
    out = C.apply_changes(doc, model.manifest, model, {"add": [
        {"kind": "still", "at_word": "w9999", "text": "x"},
        {"kind": "still", "at_word": _word(words, "ghost")["id"], "text": "x"},
        {"kind": "banner", "at_word": "w1", "text": "x"},
        {"kind": "marker", "at_word": "w1", "text": "   "},
        {"kind": "marker", "text": "no place"},
        {"kind": "marker", "vo_time_sec": 999, "text": "past the end"},
        "not an object",
    ]})
    assert doc.vo_cues == [] and len(out["rejected"]) == 7
    why = " | ".join(r["error"] for r in out["rejected"])
    assert "unknown at_word" in why and "not in the timeline" in why and "kind must be" in why
    assert "text is required" in why and "at_word (preferred)" in why and "outside the voiceover" in why


def test_remove_and_clear_only_touch_the_ai_cues(tmp_path):
    doc = _doc_with_words(tmp_path, [], cues=[{"id": "cue-1", "kind": "marker", "vo_time_sec": 1.0, "text": "mine", "author": "editor"}])
    model = _model(doc)
    C.apply_changes(doc, model.manifest, model, {"add": [{"kind": "marker", "vo_time_sec": 2.0, "text": "a"},
                                                         {"kind": "marker", "vo_time_sec": 3.0, "text": "b"}]})
    assert [c["id"] for c in doc.vo_cues] == ["cue-1", "cue-2", "cue-3"]
    assert C.apply_changes(doc, model.manifest, model, {"remove": ["cue-2", "cue-77"]})["removed"] == ["cue-2"]
    out = C.apply_changes(doc, model.manifest, model, {"clear": True, "add": [{"kind": "marker", "vo_time_sec": 5.0, "text": "c"}]})
    assert out["removed"] == ["cue-3"] and [c["text"] for c in doc.vo_cues] == ["mine", "c"]


# -- the export: VO time -> sequence frame ----------------------------------------------------------------------------
def test_a_cue_after_an_aroll_lands_later_by_the_length_of_that_aroll(tmp_path):
    """VO time 5.2 s is in line 1. The 2 s A-roll slipped in after line 0 pushes it 48 frames later."""
    cue = {"id": "cue-1", "kind": "marker", "vo_time_sec": 5.2, "text": "check this", "author": "ai", "marker_type": "unsure"}
    plain, with_aroll = {}, {}
    xml_plain = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [], cues=[cue]), fps=FPS, report=plain)
    xml_aroll = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [_item(1, 3.3)], cues=[cue]), fps=FPS, report=with_aroll)
    a, b = _seq_markers(xml_plain)[0], _seq_markers(xml_aroll)[0]
    assert b["in"] - a["in"] == 48 and a["out"] == b["out"] == -1
    assert a["name"] == "AI: not sure" and a["comment"] == "check this"
    # independent check of the number: clip 1 starts at 4.96 s (frame floor(119.04) = 119); 5.2 s is frame 125 -> 6 frames in
    assert a["in"] == 51 + 6, "clip 0 is 51 frames long, then clip 1 starts"
    assert with_aroll["timeline_cues"][0]["timeline_frame"] == b["in"]
    assert with_aroll["timeline_cues"][0]["timeline_sec"] == pytest.approx(b["in"] / FPS, abs=1e-3)
    assert with_aroll["timeline_cues"][0]["placed"] == "marker" and "1 marker" in with_aroll["cue_note"]


def test_a_still_with_a_linked_photo_goes_on_v2_and_stops_where_the_aroll_starts(tmp_path):
    photo = tmp_path / "garage.png"
    photo.write_bytes(PNG)
    cue = {"id": "cue-1", "kind": "still", "vo_time_sec": 2.5, "text": "the garage", "duration_sec": 3.0,
           "file_path": str(photo), "author": "ai"}
    report = {}
    xml = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [_item(1, 3.3)], cues=[cue]), fps=FPS, report=report)
    tracks = _v_tracks(xml)
    assert len(tracks) == 2, "V1 stays the A-roll track, the still is on V2"
    assert [c.find("name").text for c in tracks[0].findall("clipitem")][0].startswith("[A-ROLL]")
    still = tracks[1].findall("clipitem")
    assert len(still) == 1 and still[0].find("name").text == "[STILL] the garage"
    start, end = int(still[0].find("start").text), int(still[0].find("end").text)
    assert start == 37 and end == 51, "starts at the word, and stops where the 2 s A-roll begins (frame 51)"
    assert (int(still[0].find("in").text), int(still[0].find("out").text)) == (0, 14)
    assert still[0].find("file/pathurl").text.endswith("garage.png")
    assert _seq_markers(xml) == []
    line = report["timeline_cues"][0]
    assert line["placed"] == "v2_still" and line["timeline_frame"] == 37 and "shorter than asked" in line["note"]


def test_a_still_runs_its_full_length_when_the_voice_goes_on(tmp_path):
    photo = tmp_path / "pic.jpg"
    photo.write_bytes(PNG)
    cue = {"id": "cue-1", "kind": "still", "vo_time_sec": 12.5, "text": "pic", "duration_sec": 2.0, "file_path": str(photo), "author": "ai"}
    xml = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [], cues=[cue]), fps=FPS)
    clip = _v_tracks(xml)[1].find("clipitem")
    assert int(clip.find("end").text) - int(clip.find("start").text) == 48


def test_a_still_whose_photo_is_not_there_becomes_a_marker_so_the_spot_is_not_lost(tmp_path):
    cues = [{"id": "cue-1", "kind": "still", "vo_time_sec": 2.5, "text": "suspect in the garage", "author": "ai",
             "file_path": str(tmp_path / "gone.png")},
            {"id": "cue-2", "kind": "still", "vo_time_sec": 9.0, "text": "no file named at all", "author": "ai"}]
    report = {}
    xml = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [], cues=cues), fps=FPS, report=report)
    assert len(_v_tracks(xml)) == 1, "no V2 track when there is nothing to put on it"
    marks = _seq_markers(xml)
    assert [m["name"] for m in marks] == ["AI: add still here"] * 2
    assert "suspect in the garage" in marks[0]["comment"] and "gone.png" in marks[0]["comment"]
    assert [r["placed"] for r in report["timeline_cues"]] == ["marker", "marker"]
    assert "not linked" in report["timeline_cues"][0]["note"] or "missing" in report["timeline_cues"][0]["note"]
    assert "2 still(s) became markers" in report["cue_note"]


def test_the_photo_is_found_through_the_script_row_that_links_it(tmp_path):
    photo = tmp_path / "linked.png"
    photo.write_bytes(PNG)
    item = _item(3, None)                       # a script row that carries the photo's link; not an A-roll lock
    item.links = ["https://example.com/photo-3"]
    cue = {"id": "cue-1", "kind": "still", "vo_time_sec": 15.0, "text": "linked photo", "row_index": 3, "author": "ai"}
    from src.core.parser import normalize_link
    xml = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [item], cues=[cue]), fps=FPS,
                                     linked_footage={normalize_link("https://example.com/photo-3"): str(photo)})
    assert [c.find("name").text for c in _v_tracks(xml)[1].findall("clipitem")] == ["[STILL] linked photo"]


def test_v2_never_overlaps_one_still_ends_where_the_next_begins(tmp_path):
    photo = tmp_path / "p.png"
    photo.write_bytes(PNG)
    cues = [{"id": f"cue-{i}", "kind": "still", "vo_time_sec": t, "text": f"s{i}", "duration_sec": 3.0, "file_path": str(photo), "author": "ai"}
            for i, t in enumerate([5.2, 5.7, 5.7], 1)]
    report = {}
    xml = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [], cues=cues), fps=FPS, report=report)
    clips = _v_tracks(xml)[1].findall("clipitem")
    spans = [(int(c.find("start").text), int(c.find("end").text)) for c in clips]
    assert len(spans) == 2 and spans[0][1] == spans[1][0], "the first still is cut short where the second starts"
    marks = _seq_markers(xml)
    assert len(marks) == 1 and "another still is already here" in marks[0]["comment"], "same frame: the extra one is kept as a marker"
    assert sorted(r["placed"] for r in report["timeline_cues"]) == ["marker", "v2_still", "v2_still"]


def test_a_cue_in_deleted_silence_sits_where_the_voice_next_speaks(tmp_path):
    cue = {"id": "cue-1", "kind": "marker", "vo_time_sec": 4.0, "text": "in the gap", "author": "ai"}     # gap 3.08 - 4.96
    report = {}
    xml = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [], cues=[cue]), fps=FPS, report=report)
    assert _seq_markers(xml)[0]["in"] == 51, "the start of the clip that follows the gap"
    assert "cut" in report["timeline_cues"][0]["note"]


def test_no_cues_means_the_export_is_exactly_as_before(tmp_path):
    report = {}
    xml = generate_assembled_fcp_xml(_doc_with_words(tmp_path, [_item(1, 3.3)]), fps=FPS, report=report)
    assert len(_v_tracks(xml)) == 1 and _seq_markers(xml) == []
    assert "timeline_cues" not in report and "cue_note" not in report


# -- saved with the project -------------------------------------------------------------------------------------------
def test_cues_survive_save_and_load(tmp_path, monkeypatch):
    from src.core import project_manager as pm
    from src.core.project_manager import ProjectData, project_manager
    monkeypatch.setattr(pm, "PROJECTS_DIR", str(tmp_path / "Projects"))
    monkeypatch.setattr(pm, "AUTOSAVE_DIR", str(tmp_path / "Projects" / ".autosave"))
    project_manager.ensure_directories()
    cues = [{"id": "cue-1", "kind": "marker", "vo_time_sec": 2.0, "text": "keep me", "author": "ai", "marker_type": "todo"}]
    path = str(tmp_path / "t.rainyproj")
    assert project_manager.save_project(path, ProjectData(project_name="T", vo_cues=cues))
    back = project_manager.load_project(path)
    assert back.vo_cues == cues
    assert ProjectData(project_name="old").vo_cues == [], "a project saved before cues existed loads with none"


# -- through the MCP --------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(sys.argv)


def test_the_two_mcp_tools_work_end_to_end_and_the_cues_are_saved(qapp, tmp_path, monkeypatch):
    from src.core import project_manager as pm
    from src.core.mcp_server import handle_mcp_request
    from src.ui.views.workspace_view import WorkspaceView
    monkeypatch.setattr(pm, "PROJECTS_DIR", str(tmp_path / "Projects"))
    monkeypatch.setattr(pm, "AUTOSAVE_DIR", str(tmp_path / "Projects" / ".autosave"))
    pm.project_manager.ensure_directories()

    view = WorkspaceView()
    pipe = "knot-test-cues-pipe"
    view.mcp_ipc_server.stop()
    assert view.mcp_ipc_server.start(pipe_name=pipe) is True
    doc = _doc_with_words(tmp_path, [_item(1, 3.3)])
    doc.name = "Cues_Test.docx"
    view.load_document(doc)

    def call(name, args):
        resp = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}}, pipe_name=pipe)
        return resp["result"]["isError"], json.loads(resp["result"]["content"][0]["text"])

    err, words = call("get_vo_words", {"find": "searched"})
    assert not err and words["lines"][0]["segment_id"] == 2
    river = next(w for w in words["lines"][0]["words"] if w[1] == "river.")
    err, added = call("set_timeline_cues", {"add": [
        {"kind": "still", "at_word": river[0], "text": "photo of the river"},
        {"kind": "marker", "at_word": "w99999", "text": "will be refused"},
    ]})
    assert not err and added["total_cues"] == 1 and len(added["rejected"]) == 1
    err, status = call("get_workspace_status", {})
    assert not err and status["timeline_cues"] == 1

    out = str(tmp_path / "out.xml")
    err, exported = call("trigger_xml_export", {"output_path": out})
    assert not err and exported["track_layout"]["V2"] and exported["timeline_cues"][0]["placed"] == "marker"
    assert "became markers" in exported["cue_note"]
    assert _seq_markers(open(out, encoding="utf-8").read())[0]["name"] == "AI: add still here"

    view.flush_save()
    saved = pm.project_manager.load_project(view.current_project_path)
    assert [c["text"] for c in saved.vo_cues] == ["photo of the river"]

    view.mcp_ipc_server.stop()
    view.close()
    view.deleteLater()
    qapp.processEvents()
