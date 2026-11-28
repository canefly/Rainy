"""Phase 4: cut spots INSIDE a VO line. Whisper sometimes glues two sentences into one line; the pauses inside it become
named cut candidates, so the AI can put A-roll exactly where the script cuts and a lock inside a merged line no longer
snaps to a neighbouring line (the "A-roll on the wrong clip" bug)."""
import copy
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from src.core import vo_assembly as A
from src.core import vo_inner_cuts as IC
from src.core.models import DocumentState, ScriptItem
from src.core.xml_exporter import generate_assembled_fcp_xml
from tests.test_vo_assembly import _doc, _item, _manifest, _save

# Line 1 + 2 of the standard test transcript, merged into ONE Whisper line with a 0.25 s dip between the sentences
W = [("Nobody", 5.00, 5.40), ("had", 5.40, 5.60), ("seen", 5.60, 5.90), ("the", 5.90, 6.00), ("driver.", 6.00, 6.50),
     ("Police", 6.75, 7.10), ("searched", 7.10, 7.70), ("the", 7.70, 7.80), ("river.", 7.80, 9.00)]


def _words(items):
    return [{"w": w, "s": s, "e": e} for w, s, e in items]


def _merged(tmp_path, with_words=True):
    m = _manifest(tmp_path)
    segs = [s for s in m["segments"] if s["id"] not in (1, 2)]
    merged = {"id": 1, "part_id": 1, "source_in": 4.96, "source_out": 9.08, "global_in": 4.96, "global_out": 9.08,
              "whisper_in": 4.96, "whisper_out": 9.08, "snapped": True,
              "text": "Nobody had seen the driver. Police searched the river."}
    if with_words:
        merged["words"] = _words(W)
    segs.append(merged)
    m["segments"] = sorted(segs, key=lambda s: s["global_in"])
    return m


@pytest.fixture(autouse=True)
def _no_real_envelope_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOT_VO_ENVELOPE_DIR", str(tmp_path / "env"))


# -- finding the candidates ----------------------------------------------------------------------------------------------
def test_a_pause_between_two_sentences_inside_one_line_becomes_a_named_cut_candidate(tmp_path):
    model = A.build_cut_model(_merged(tmp_path))
    inner = [p for p in model.points if p["kind"] == "inner"]
    assert len(inner) == 1
    p = inner[0]
    assert p["id"] == "c1-4" and p["inside_segment_id"] == 1 and p["after_word_index"] == 4
    assert p["cut_after_sec"] == p["resume_sec"] == pytest.approx(6.625, abs=0.001)    # no envelope: middle of the pause
    assert p["silence_sec"] == 0.25 and p["boundary"] == "sentence"
    assert p["text_before"] == "had seen the driver." and p["text_after"] == "Police searched the river."
    assert p["after_segment_id"] is None                       # "after the line" always means the whole line


def test_short_pauses_and_pauses_that_are_already_gaps_are_not_candidates(tmp_path):
    m = _merged(tmp_path)
    w = copy.deepcopy(W)
    w[1] = ("had", 5.45, 5.60)                                # 0.05 s between words: ordinary speech, not a cut spot
    w[2] = ("seen", 5.72, 5.90)                               # 0.12 s: still under the 0.15 s threshold
    next(s for s in m["segments"] if s["id"] == 1)["words"] = _words(w)
    # a 1.9 s deleted silence inside line 0's range is the existing 'gap' spot, never a second candidate
    next(s for s in m["segments"] if s["id"] == 0)["words"] = _words([("The", 1.0, 1.5), ("car.", 1.6, 2.9)])
    model = A.build_cut_model(m)
    inner = [p["id"] for p in model.points if p["kind"] == "inner"]
    assert inner == ["c1-4"]                                  # only the real sentence pause


def test_the_threshold_is_a_setting_stored_with_the_transcript(tmp_path):
    m = _merged(tmp_path)
    m["detection"]["candidate_gap_s"] = 0.30                   # stricter: the 0.25 s pause no longer counts
    assert not [p for p in A.build_cut_model(m).points if p["kind"] == "inner"]
    m["detection"]["candidate_gap_s"] = 0.05
    assert [p for p in A.build_cut_model(m).points if p["kind"] == "inner"]


def test_old_transcripts_without_word_data_get_no_candidates_and_nothing_changes(tmp_path):
    model = A.build_cut_model(_merged(tmp_path, with_words=False))
    assert not [p for p in model.points if p["kind"] == "inner"]
    assert A.review_status_payload(model)["vo_inner_cut_count"] == 0


def test_the_cut_lands_on_the_quietest_moment_of_the_pause_when_an_envelope_is_cached(tmp_path):
    m = _merged(tmp_path)
    audio = m["files"][0]["path"]
    open(audio, "wb").write(b"0")
    env = np.full(1000, -30.0, dtype=np.float32)
    env[654:657] = -80.0                                       # the quiet breath sits at 6.54-6.57, not in the middle
    np.save(IC.get_envelope_cache_path(audio), env)
    p = next(p for p in A.build_cut_model(m).points if p["kind"] == "inner")
    assert p["cut_after_sec"] == pytest.approx(6.555, abs=0.02)


# -- what the AI sees ---------------------------------------------------------------------------------------------------
def test_lines_carry_their_internal_cuts_and_the_between_line_list_does_not(tmp_path):
    model = A.build_cut_model(_merged(tmp_path))
    lines = [{"id": 0}, {"id": 1}, {"id": 3}]
    shown = A.internal_cuts_for_lines(model, lines)
    assert "internal_cuts" not in shown[0] and "internal_cuts" not in shown[2]
    cut = shown[1]["internal_cuts"][0]
    assert cut["id"] == "c1-4" and cut["global_time"] == pytest.approx(6.625, abs=0.001)
    assert cut["text_before"].endswith("driver.") and cut["boundary"] == "sentence"
    assert all(p["kind"] != "inner" for p in A.cut_points_for_segments(model, lines))
    status = A.review_status_payload(model)
    assert status["vo_inner_cut_count"] == 1 and status["vo_cut_point_count"] == len(model.points) - 1


def test_get_vo_words_lists_every_word_with_times_silence_and_the_candidate(tmp_path):
    m = _merged(tmp_path)
    model = A.build_cut_model(m)
    reply = IC.line_words(m, 1, model.points, 0.15)
    assert reply["word_count"] == 9 and reply["candidate_gap_s"] == 0.15
    w4 = reply["words"][4]
    assert w4["w"] == "driver." and w4["silence_after_sec"] == 0.25 and w4["cut_id"] == "c1-4"
    assert reply["words"][3]["silence_after_sec"] == 0.0 and "cut_id" not in reply["words"][3]
    assert reply["words"][-1]["silence_after_sec"] is None
    assert IC.line_words(m, 99, model.points, 0.15) is None


# -- locking ------------------------------------------------------------------------------------------------------------
def test_a_time_inside_a_merged_line_snaps_to_its_candidate_not_a_neighbouring_line(tmp_path):
    with_cands = A.build_cut_model(_merged(tmp_path))
    without = A.build_cut_model(_merged(tmp_path, with_words=False))
    assert A.snap_cut(6.4, with_cands.points)["kind"] == "inner"
    far = A.snap_cut(6.4, without.points)
    assert far["kind"] != "inner" and abs(far["cut_after_sec"] - 6.4) > 2.0      # the old bug: lands on another clip


def test_after_cut_id_resolves_to_the_exact_pause_and_unknown_ids_are_not_guessed(tmp_path):
    model = A.build_cut_model(_merged(tmp_path))
    cut, res = A.resolve_lock_times({"after_cut_id": "c1-4"}, model)
    assert cut == res == pytest.approx(6.625, abs=0.001)
    # a whole-line lock is still after the WHOLE line, even though the line has an internal cut
    cut, _ = A.resolve_lock_times({"after_segment_id": 1}, model)
    assert cut == pytest.approx(9.08, abs=0.001)
    assert A.resolve_lock_times({"after_cut_id": "c9-9"}, model) == (None, None)


def test_the_export_splits_the_vo_clip_at_the_candidate_and_reports_where_the_aroll_landed(tmp_path):
    m = _merged(tmp_path)
    model = A.build_cut_model(m)
    cut, res = A.resolve_lock_times({"after_cut_id": "c1-4"}, model)
    doc = _doc(tmp_path, [_item(1, cut, res)], m)
    report = {}
    xml = generate_assembled_fcp_xml(doc, report=report)
    assert xml
    p = report["placements"][0]
    assert p["row_index"] == 1 and p["cut_kind"] == "inner"
    assert p["heard_before"].endswith("the driver.") and p["heard_after"].startswith("Police searched")
    assert "check_note" not in report and report["snapped_cuts"] == []


def test_a_lock_that_had_to_move_far_is_flagged_instead_of_silently_landing_on_a_neighbour(tmp_path):
    for with_words, flagged in ((False, True), (True, False)):
        m = _merged(tmp_path, with_words=with_words)
        doc = _doc(tmp_path, [_item(1, 6.4, 6.4)], m)             # the AI asked for "somewhere in the middle"
        report = {}
        generate_assembled_fcp_xml(doc, report=report)
        assert ("check_note" in report) is flagged
        if flagged:
            assert "Row(s) 1" in report["check_note"] and report["snapped_cuts"][0]["moved_sec"] > 1.0


# -- over the real bridge ---------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


def test_the_ai_can_see_and_lock_a_cut_inside_a_line_over_the_bridge(qapp, tmp_path):
    from src.core.mcp_server import MCP_TOOLS, handle_mcp_request
    from src.core.project_manager import project_manager
    from src.ui.views.workspace_view import WorkspaceView

    auto = project_manager.get_auto_project_path("MCP_Inner.docx")
    if os.path.exists(auto):
        os.remove(auto)
    view = WorkspaceView()
    pipe = "knot-test-mcp-pipe-inner"
    view.mcp_ipc_server.stop()
    assert view.mcp_ipc_server.start(pipe_name=pipe) is True

    m = _merged(tmp_path)
    item = ScriptItem(
        id="inner-1", row_index=1, raw_timestamp="10:00 - 10:02", start_timecode="00:10:00:00", start_seconds=600.0,
        end_timecode="00:10:02:00", end_seconds=602.0, duration_seconds=2.0, duration_display="2s",
        text="@editor play 10:00 - 10:02", meta="CLIP 1", sync_id=1, links=[], is_checked=False,
    )
    doc = DocumentState(
        id="doc-inner", file_signature="sig-inner", name="MCP_Inner.docx", file_path=str(tmp_path / "MCP_Inner.docx"),
        raw_html="", items=[item], blocks=[], links=[], vo_files=[f["path"] for f in m["files"]],
        vo_transcript_path=_save(tmp_path, m),
        vo_segments=[{k: v for k, v in s.items() if k != "words"} for s in m["segments"]],
    )
    view.load_document(doc)

    def call(name, args, rid):
        resp = handle_mcp_request({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}}, pipe_name=pipe)
        return json.loads(resp["result"]["content"][0]["text"])

    assert "get_vo_words" in {t["name"] for t in MCP_TOOLS}
    segs = call("get_vo_segments", {}, 1)
    line = next(s for s in segs["segments"] if s["id"] == 1)
    assert line["internal_cuts"][0]["id"] == "c1-4" and "words" not in line          # candidates yes, word dicts no
    assert all(p["kind"] != "inner" for p in segs["cut_points"])

    words = call("get_vo_words", {"segment_id": 1}, 2)
    assert words["word_count"] == 9 and words["words"][4]["cut_id"] == "c1-4"
    assert "error" in call("get_vo_words", {"segment_id": 99}, 3)

    bad = call("simulate_aroll_lock", {"locks": [{"row_index": 1, "after_cut_id": "c9-9", "vo_status": "LOCKED"}]}, 4)
    assert bad["locked_rows"] == [] and bad["rejected_locks"][0]["after_cut_id"] == "c9-9"
    assert view.current_doc.items[0].vo_cut_after_sec is None                   # never locked on a made-up id

    ok = call("simulate_aroll_lock", {"locks": [{"row_index": 1, "after_cut_id": "c1-4", "vo_status": "LOCKED"}]}, 5)
    assert ok["locked_rows"] == [1]
    assert view.current_doc.items[0].vo_cut_after_sec == pytest.approx(6.625, abs=0.001)

    out = call("trigger_xml_export", {"output_path": str(tmp_path / "inner.xml")}, 6)
    pl = out["placements"][0]
    assert pl["heard_before"].endswith("the driver.") and pl["heard_after"].startswith("Police")
    assert "check_note" not in out

    view.mcp_ipc_server.stop()
    view.close()
    view.deleteLater()
    qapp.processEvents()
    if os.path.exists(auto):
        os.remove(auto)
