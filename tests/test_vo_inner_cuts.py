"""Phase 4: cut spots INSIDE a VO line. Whisper sometimes glues two sentences into one line; the quiet dips inside it
become named cut candidates, so the AI can put A-roll exactly where the script cuts and a lock inside a merged line no
longer snaps to a neighbouring line (the "A-roll on the wrong clip" bug).

The rule these tests protect: THE AUDIO ENGINE finds the dips. Whisper's word times are not trusted for cutting: they
only label each dip with nearby words, and are a fallback when the audio cannot be measured."""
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
from src.core.vo_islands import get_envelope_cache_path
from src.core.xml_exporter import generate_assembled_fcp_xml
from tests.test_vo_assembly import _doc, _item, _manifest, _save

# Lines 1 and 2 of the standard test transcript, merged into ONE Whisper line. The narrator pauses 0.25 s (6.50-6.75)
# between the two sentences; Whisper's own word times roughly agree here.
W = [("Nobody", 5.00, 5.40), ("had", 5.40, 5.60), ("seen", 5.60, 5.90), ("the", 5.90, 6.00), ("driver.", 6.00, 6.50),
     ("Police", 6.75, 7.10), ("searched", 7.10, 7.70), ("the", 7.70, 7.80), ("river.", 7.80, 9.00)]


def _words(items):
    return [{"w": w, "s": s, "e": e} for w, s, e in items]


def _merged(tmp_path, with_words=True, words=W):
    m = _manifest(tmp_path)
    segs = [s for s in m["segments"] if s["id"] not in (1, 2)]
    merged = {"id": 1, "part_id": 1, "source_in": 4.96, "source_out": 9.08, "global_in": 4.96, "global_out": 9.08,
              "whisper_in": 4.96, "whisper_out": 9.08, "snapped": True,
              "text": "Nobody had seen the driver. Police searched the river."}
    if with_words:
        merged["words"] = _words(words)
    segs.append(merged)
    m["segments"] = sorted(segs, key=lambda s: s["global_in"])
    return m


def _audio(m, dips=((6.5, 6.75),)):
    """Part 1's audio as the engine sees it: a cached loudness envelope with speech where the islands are and quiet dips
    where given (the file itself is a stub; only the cache is read)."""
    path = m["files"][0]["path"]
    with open(path, "wb") as f:
        f.write(b"0")
    env = np.full(2000, -70.0, dtype=np.float32)
    for a, b in ((1.0, 3.0), (5.0, 9.0), (12.0, 14.0)):
        env[int(a * 100):int(b * 100)] = -20.0
    for a, b in dips:
        env[int(round(a * 100)):int(round(b * 100))] = -70.0
    np.save(get_envelope_cache_path(path), env)


def _inner(model):
    return [p for p in model.points if p["kind"] == "inner"]


@pytest.fixture(autouse=True)
def _private_envelope_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOT_VO_ENVELOPE_DIR", str(tmp_path / "env"))


# -- the audio engine finds the dips -----------------------------------------------------------------------------------
def test_the_audio_finds_a_quiet_dip_between_two_sentences_inside_one_line(tmp_path):
    m = _merged(tmp_path)
    _audio(m)
    (p,) = _inner(A.build_cut_model(m))
    assert p["id"] == "c1-0" and p["inside_segment_id"] == 1 and p["source"] == "audio"
    assert p["cut_after_sec"] == p["resume_sec"] == pytest.approx(6.625, abs=0.02)      # the middle of the quiet dip
    assert p["silence_sec"] == pytest.approx(0.25, abs=0.02) and p["boundary"] == "sentence"
    assert p["text_before"] == "had seen the driver." and p["text_after"] == "Police searched the river."
    assert p["after_segment_id"] is None                       # "after the line" always means the WHOLE line


def test_whisper_word_times_are_not_needed_to_find_the_dip(tmp_path):
    """The point of the engine: Whisper's word gaps are untrustworthy. Here Whisper reports NO gap at all (words run
    back to back), yet the audio has the dip, so the candidate is found at the same place."""
    contiguous = [("Nobody", 5.0, 5.4), ("had", 5.4, 5.6), ("seen", 5.6, 5.9), ("the", 5.9, 6.0), ("driver.", 6.0, 6.7),
                  ("Police", 6.7, 7.1), ("searched", 7.1, 7.7), ("the", 7.7, 7.8), ("river.", 7.8, 9.0)]
    m = _merged(tmp_path, words=contiguous)
    _audio(m)
    (p,) = _inner(A.build_cut_model(m))
    assert p["source"] == "audio" and p["cut_after_sec"] == pytest.approx(6.625, abs=0.02)
    assert p["text_before"].endswith("driver.") and p["text_after"].startswith("Police")     # the label is still sensible


def test_a_dip_the_audio_does_not_have_is_not_invented_from_whisper_gaps(tmp_path):
    """Whisper claims a 0.4 s gap at 8.0-8.4, but the audio is continuous there: no candidate. Audio wins."""
    w = [("Nobody", 5.0, 5.4), ("had", 5.4, 5.6), ("seen", 5.6, 5.9), ("the", 5.9, 6.0), ("driver.", 6.0, 6.5),
         ("Police", 6.75, 7.1), ("searched", 7.1, 7.7), ("the", 7.7, 8.0), ("river.", 8.4, 9.0)]
    m = _merged(tmp_path, words=w)
    _audio(m)
    cuts = _inner(A.build_cut_model(m))
    assert [round(p["cut_after_sec"], 1) for p in cuts] == [6.6] and all(p["source"] == "audio" for p in cuts)


def test_short_dips_are_ignored_and_the_threshold_is_a_stored_setting(tmp_path):
    m = _merged(tmp_path)
    _audio(m, dips=((6.5, 6.6),))                              # a 0.10 s dip: ordinary speech, under 0.15 s
    assert not _inner(A.build_cut_model(m))
    m2 = _merged(tmp_path)
    _audio(m2)
    m2["detection"]["candidate_gap_s"] = 0.30                  # stricter: the 0.25 s dip no longer counts
    assert not _inner(A.build_cut_model(m2))
    m2["detection"]["candidate_gap_s"] = 0.05
    assert _inner(A.build_cut_model(m2))


def test_a_label_is_left_empty_when_no_whisper_word_is_anywhere_near(tmp_path):
    far = [("Hello", 1.0, 1.4)]                                # Whisper puts its only words nowhere near the dip
    m = _merged(tmp_path, words=far)
    _audio(m)
    (p,) = _inner(A.build_cut_model(m))
    assert p["source"] == "audio" and p["text_before"] == "" and p["text_after"] == ""


# -- Whisper is only the second option --------------------------------------------------------------------------------
def test_when_the_audio_cannot_be_measured_whisper_word_gaps_are_the_fallback_and_say_so(tmp_path):
    m = _merged(tmp_path)                                      # no audio file at all
    (p,) = _inner(A.build_cut_model(m))
    assert p["source"] == "whisper" and p["cut_after_sec"] == pytest.approx(6.625, abs=0.001)
    assert p["text_before"] == "had seen the driver."
    assert A.internal_cuts_for_lines(A.build_cut_model(m), [{"id": 1}])[0]["internal_cuts"][0]["source"] == "whisper"


def test_without_audio_and_without_words_there_is_nothing_to_offer(tmp_path):
    model = A.build_cut_model(_merged(tmp_path, with_words=False))
    assert not _inner(model) and A.review_status_payload(model)["vo_inner_cut_count"] == 0


# -- what the AI sees ---------------------------------------------------------------------------------------------------
def test_lines_carry_their_internal_cuts_and_the_between_line_list_does_not(tmp_path):
    m = _merged(tmp_path)
    _audio(m)
    model = A.build_cut_model(m)
    lines = [{"id": 0}, {"id": 1}, {"id": 3}]
    shown = A.internal_cuts_for_lines(model, lines)
    assert "internal_cuts" not in shown[0] and "internal_cuts" not in shown[2]
    cut = shown[1]["internal_cuts"][0]
    assert cut["id"] == "c1-0" and cut["source"] == "audio" and cut["global_time"] == pytest.approx(6.625, abs=0.02)
    assert "word" not in " ".join(cut) and cut["text_before"].endswith("driver.")        # no per-word timestamps
    assert all(p["kind"] != "inner" for p in A.cut_points_for_segments(model, lines))
    status = A.review_status_payload(model)
    assert status["vo_inner_cut_count"] == 1 and status["vo_cut_point_count"] == len(model.points) - 1


# -- locking ------------------------------------------------------------------------------------------------------------
def test_a_time_inside_a_merged_line_snaps_to_its_candidate_not_a_neighbouring_line(tmp_path):
    m = _merged(tmp_path)
    _audio(m)
    with_cands = A.build_cut_model(m)
    without = A.build_cut_model(_merged(tmp_path / "nowhere", with_words=False))      # no audio, no words: no candidates
    assert A.snap_cut(6.4, with_cands.points)["kind"] == "inner"
    far = A.snap_cut(6.4, without.points)
    assert far["kind"] != "inner" and abs(far["cut_after_sec"] - 6.4) > 2.0      # the old bug: lands on another clip


def test_after_cut_id_resolves_to_the_exact_dip_and_unknown_ids_are_not_guessed(tmp_path):
    m = _merged(tmp_path)
    _audio(m)
    model = A.build_cut_model(m)
    cut, res = A.resolve_lock_times({"after_cut_id": "c1-0"}, model)
    assert cut == res == pytest.approx(6.625, abs=0.02)
    cut, _ = A.resolve_lock_times({"after_segment_id": 1}, model)                # still after the WHOLE line
    assert cut == pytest.approx(9.08, abs=0.001)
    assert A.resolve_lock_times({"after_cut_id": "c9-9"}, model) == (None, None)


def test_the_export_splits_the_vo_clip_at_the_dip_and_reports_where_the_aroll_landed(tmp_path):
    m = _merged(tmp_path)
    _audio(m)
    cut, res = A.resolve_lock_times({"after_cut_id": "c1-0"}, A.build_cut_model(m))
    doc = _doc(tmp_path, [_item(1, cut, res)], m)
    report = {}
    assert generate_assembled_fcp_xml(doc, report=report)
    p = report["placements"][0]
    assert p["row_index"] == 1 and p["cut_kind"] == "inner"
    assert p["heard_before"].endswith("the driver.") and p["heard_after"].startswith("Police searched")
    assert "check_note" not in report and report["snapped_cuts"] == []


def test_a_lock_that_had_to_move_far_is_flagged_instead_of_silently_landing_on_a_neighbour(tmp_path):
    for with_audio, flagged in ((False, True), (True, False)):
        m = _merged(tmp_path, with_words=with_audio)
        if with_audio:
            _audio(m)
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
    _audio(m)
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

    # Per-word times exist for the AI now, but only for timeline cues (stills / markers): a cut is never placed from them.
    tools = {t["name"]: t for t in MCP_TOOLS}
    assert "FOR CUES ONLY" in tools["get_vo_words"]["description"]
    lock_props = tools["simulate_aroll_lock"]["inputSchema"]["properties"]["locks"]["items"]["properties"]
    assert "at_word" not in lock_props, "A-roll locks take lines / waveform cut ids, never a word"
    segs = call("get_vo_segments", {}, 1)
    line = next(s for s in segs["segments"] if s["id"] == 1)
    assert line["internal_cuts"][0]["id"] == "c1-0" and line["internal_cuts"][0]["source"] == "audio"
    assert "words" not in line and all(p["kind"] != "inner" for p in segs["cut_points"])

    bad = call("simulate_aroll_lock", {"locks": [{"row_index": 1, "after_cut_id": "c9-9", "vo_status": "LOCKED"}]}, 4)
    assert bad["locked_rows"] == [] and bad["rejected_locks"][0]["after_cut_id"] == "c9-9"
    assert view.current_doc.items[0].vo_cut_after_sec is None                   # never locked on a made-up id

    ok = call("simulate_aroll_lock", {"locks": [{"row_index": 1, "after_cut_id": "c1-0", "vo_status": "LOCKED"}]}, 5)
    assert ok["locked_rows"] == [1]
    assert view.current_doc.items[0].vo_cut_after_sec == pytest.approx(6.625, abs=0.02)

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
