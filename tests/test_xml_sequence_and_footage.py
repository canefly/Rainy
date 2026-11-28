"""The XML sequence is always 30 fps / 1920x1080 / square pixels / progressive / 48 kHz, every footage file in it
carries the file's REAL length (so Premiere's source monitor spans the whole file), cuts past the end of a file are
trimmed and reported, and the AI can read all of it from the files before it chooses a path or a cut."""
import os
import sys
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.core import footage_info
from src.core.database import db
from src.core.models import DocumentState, ScriptItem
from src.core.parser import normalize_link
from src.core.xml_exporter import (
    default_sequence_fps, footage_report, generate_assembled_fcp_xml, generate_fcp_xml,
)

LINK = "https://drive.google.com/file/d/1SEQUENCEcccccccccc/view"
SEGS = [{"type": "AROLL_CLIP", "script_item_id": "seq-1"}]


@pytest.fixture(autouse=True)
def _conform_on():
    db.set_setting("auto_conform_smpte", "true")
    yield
    db.set_setting("auto_conform_smpte", "true")


def _item(row=1, start=100.0, end=110.0, link=LINK):
    return ScriptItem(
        id=f"seq-{row}", row_index=row, raw_timestamp="1:40 - 1:50", start_timecode="00:01:40:00", start_seconds=start,
        end_timecode="00:01:50:00", end_seconds=end, duration_seconds=end - start, duration_display="10s",
        text=f"cue {row}", sync_id=row, links=[link] if link else [],
    )


def _doc(*items):
    return DocumentState(id="d", file_signature="sig-seq", name="Seq Test", file_path="", raw_html="", items=list(items))


def _footage(tmp_path, seconds, name="clip.mp4", fps=23.976, start_time=0.0):
    path = str(tmp_path / name)
    with open(path, "wb") as f:
        f.write(b"0" * 1024)
    st = os.stat(path)
    db.store_local_media_probe(
        file_path=path, file_size=st.st_size, mtime=st.st_mtime, duration_seconds=seconds, duration_display="x",
        width=3840, height=2160, resolution="4k", frame_rate=fps, audio_channels=2, sample_rate=44100,
        video_codec="h264", audio_codec="aac", start_time=start_time, start_timecode=None, is_vfr=False,
        avg_frame_rate=fps,
    )
    return path


def _root(xml: str) -> ET.Element:
    return ET.fromstring(xml.split("<!DOCTYPE xmeml>\n", 1)[1])


def _file_durations(root):
    return [int(f.find("duration").text) for f in root.iter("file") if f.find("duration") is not None]


# -- the sequence settings -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("builder", ["aroll", "assembled"])
def test_the_sequence_is_always_30fps_1080p_square_progressive_48k(builder):
    doc = _doc(_item(link=None))
    xml = generate_fcp_xml(doc) if builder == "aroll" else generate_assembled_fcp_xml(doc)
    seq = _root(xml).find("sequence")
    assert seq.find("rate/timebase").text == "30" and seq.find("rate/ntsc").text == "FALSE"
    tc = seq.find("timecode")
    assert tc.find("displayformat").text == "NDF" and tc.find("string").text == "00:00:00:00"   # "30 fps Timecode"
    sc = seq.find("media/video/format/samplecharacteristics")
    assert sc.find("width").text == "1920" and sc.find("height").text == "1080"
    assert sc.find("pixelaspectratio").text == "square" and sc.find("anamorphic").text == "FALSE"
    assert sc.find("fielddominance").text == "none"                                              # progressive
    assert sc.find("rate/timebase").text == "30"
    a = seq.find("media/audio")
    assert a.find("format/samplecharacteristics/samplerate").text == "48000"
    assert a.find("format/samplecharacteristics/depth").text == "16"
    assert a.find("numOutputChannels").text == "2"


def test_the_default_rate_is_30_unless_the_editor_chose_another(monkeypatch):
    monkeypatch.setattr(db, "get_setting", lambda key, default=None: default)
    assert default_sequence_fps() == 30.0
    monkeypatch.setattr(db, "get_setting", lambda key, default=None: "23.976" if key == "timeline_framerate" else default)
    assert default_sequence_fps() == 23.976
    seq = _root(generate_fcp_xml(_doc(_item(link=None)), fps=default_sequence_fps())).find("sequence")
    assert seq.find("rate/timebase").text == "24" and seq.find("rate/ntsc").text == "TRUE"


# -- real file length ----------------------------------------------------------------------------------------------------
def test_each_file_entry_carries_the_files_real_length(tmp_path):
    path = _footage(tmp_path, 1000.0)                              # a 16m40s file, cut at 1:40-1:50
    doc = _doc(_item())
    xml = generate_fcp_xml(doc, linked_footage={normalize_link(LINK): path})
    assert _file_durations(_root(xml)) == [30000]                  # 1000 s at the sequence's 30 fps, not "last cut + 10 s"
    xml2 = generate_assembled_fcp_xml(doc, assembly_segments=SEGS, linked_footage={normalize_link(LINK): path})
    assert set(_file_durations(_root(xml2))) == {30000}


def test_a_cut_past_the_end_of_the_file_is_trimmed_and_reported(tmp_path):
    path = _footage(tmp_path, 104.0)                               # the file ends at 1:44, the cut says 1:40-1:50
    doc = _doc(_item())
    for build in ("aroll", "assembled"):
        report = {}
        link = {normalize_link(LINK): path}
        xml = (generate_fcp_xml(doc, linked_footage=link, report=report) if build == "aroll"
               else generate_assembled_fcp_xml(doc, assembly_segments=SEGS, linked_footage=link, report=report))
        clip = next(_root(xml).iter("clipitem"))
        assert int(clip.find("out").text) == 104 * 30            # trimmed to the last real frame
        assert int(clip.find("in").text) == 100 * 30
        assert _file_durations(_root(xml)) == [104 * 30]
        w = report["footage_warnings"][0]
        assert w["row_index"] == 1 and "past the end" in w["issue"]


def test_an_unreadable_file_is_reported_not_guessed(tmp_path):
    d = footage_info.footage_details(str(tmp_path / "gone.mp4"))
    assert d["exists"] is False and d["probed"] is False and "missing" in d["issues"][0]
    assert footage_info.duration_in_frames(d, 30.0) == 0           # unknown stays unknown: nothing is invented
    assert "no local file" in footage_info.footage_details("")["issues"][0]


def test_a_files_length_is_rounded_down_and_the_fit_check_is_exact():
    d = {"duration_seconds": 10.99}
    assert footage_info.duration_in_frames(d, 30.0) == 329         # never a frame past the real end
    assert footage_info.fit_cut(0, 329, 329) is None
    assert footage_info.fit_cut(0, 330, 329)["kind"] == "past_end"
    assert footage_info.fit_cut(329, 400, 329)["kind"] == "starts_after_end"
    assert footage_info.fit_cut(0, 400, 0) is None                 # unknown length: nothing to check


# -- the AI reads the footage first --------------------------------------------------------------------------------------
def test_the_footage_report_reads_the_files_and_lists_every_problem(tmp_path):
    ok = _footage(tmp_path, 1000.0, "ok.mp4")
    short = _footage(tmp_path, 104.0, "short.mp4")
    l_ok, l_short, l_none = LINK, LINK.replace("SEQUENCE", "SHORTSEQ"), None
    doc = _doc(_item(1, link=l_ok), _item(2, link=l_short), _item(3, link=l_none))
    linked = {normalize_link(l_ok): ok, normalize_link(l_short): short}
    rep = footage_report(doc, linked)
    assert rep["sequence"]["fps"] == 30.0 and rep["sequence"]["width"] == 1920 and rep["sequence"]["pixel_aspect"].startswith("square")
    by_row = {c["row_index"]: c for c in rep["clips"]}
    assert by_row[1]["cut_fits"] is True and by_row[1]["duration_seconds"] == 1000.0 and by_row[1]["resolution"] == "3840x2160"
    assert by_row[1]["cut_in_sec"] == 100.0 and by_row[1]["cut_out_sec"] == 110.0
    assert by_row[2]["cut_fits"] is False and any("past the end" in i for i in by_row[2]["issues"])
    assert by_row[3]["linked"] is False and by_row[3]["file_name"] == "UNLINKED"
    assert rep["problem_count"] == len(rep["problems"]) == 2
    assert {p["row_index"] for p in rep["problems"]} == {2, 3}


def test_the_script_payload_carries_each_cues_footage(tmp_path):
    from src.core.vo_engine import build_masked_script_payload
    path = _footage(tmp_path, 1000.0)
    doc = _doc(_item())
    doc.blocks = [{"id": 1, "text": "cue", "spans": []}]
    payload = build_masked_script_payload(doc, linked_footage={normalize_link(LINK): path})
    f = payload["aroll_manifest"][0]["footage"]
    assert f["duration_seconds"] == 1000.0 and f["cut_fits"] is True and f["linked"] and f["readable"]
    assert payload["fps"] == 30.0                                    # the default sequence, not 23.976


def test_the_mcp_exposes_get_footage_details_and_tells_the_ai_to_read_footage_first():
    from src.core.mcp_server import MCP_TOOLS
    names = [t["name"] for t in MCP_TOOLS]
    assert "get_footage_details" in names
    text = open(os.path.join(os.path.dirname(__file__), "..", "src", "core", "instructions.md"), encoding="utf-8").read()
    assert "get_footage_details" in text and "Footage first" in text and "30 fps" in text
    from src.core.mcp_activity import summarize
    assert "2 clips" in summarize("get_footage_details", {}, True, {"clip_count": 2, "problem_count": 0})
    assert "1 problem" in summarize("get_footage_details", {}, True, {"clip_count": 2, "problem_count": 1})
