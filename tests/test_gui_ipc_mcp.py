import os
import json
import pytest
from PySide6.QtWidgets import QApplication
from src.core.models import DocumentState, ScriptItem
from src.ui.views.workspace_view import WorkspaceView
from src.core.mcp_server import handle_mcp_request


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def test_live_gui_mcp_simulates_aroll_lock_and_script_diff(qapp, tmp_path):
    from src.core.project_manager import project_manager
    auto_proj_path = project_manager.get_auto_project_path("MCP_Test_Script.docx")
    if os.path.exists(auto_proj_path):
        os.remove(auto_proj_path)

    view = WorkspaceView()
    pipe_name = "knot-test-mcp-pipe"
    view.mcp_ipc_server.stop()
    assert view.mcp_ipc_server.start(pipe_name=pipe_name) is True

    item1 = ScriptItem(
        id="item-vo-1",
        row_index=1,
        raw_timestamp="10:00 - 10:12",
        start_timecode="00:10:00:00",
        start_seconds=600.0,
        end_timecode="00:10:12:00",
        end_seconds=612.0,
        duration_seconds=12.0,
        duration_display="12s",
        text="@editor play 10:00 - 10:12",
        meta="CLIP 1",
        sync_id=1,
        links=["https://drive.google.com/file/d/abcde"],
        is_checked=False,
    )

    blocks = [
        {"id": 0, "text": "He immediately denied owning the blue Ford F-150.", "spans": [{"text": "He immediately denied owning the blue Ford F-150."}], "isEditorLine": False, "isHeader": False, "headerLevel": None},
        {"id": 1, "text": "@editor play 10:00 - 10:12", "spans": [{"text": "@editor play 10:00 - 10:12"}], "isEditorLine": True, "isHeader": False, "headerLevel": None},
        {"id": 2, "text": "Look at how nervous he gets.", "spans": [{"text": "Look at how nervous he gets."}], "isEditorLine": False, "isHeader": False, "headerLevel": None},
    ]

    vo_segments = [
        {"id": 0, "start": 0.5, "end": 4.8, "text": "And right away the guy swears he never had that blue truck."},
        {"id": 1, "start": 5.1, "end": 7.2, "text": "And honestly guys, watch his face here."},
        {"id": 2, "start": 8.0, "end": 11.4, "text": "Look at how nervous he gets."},
    ]

    doc = DocumentState(
        id="doc-mcp-test",
        file_signature="sig-mcp-test-001",
        name="MCP_Test_Script.docx",
        file_path=str(tmp_path / "MCP_Test_Script.docx"),
        raw_html="",
        items=[item1],
        blocks=blocks,
        links=["https://drive.google.com/file/d/abcde"],
        vo_file_path=str(tmp_path / "vo_master.wav"),
        vo_segments=vo_segments,
    )

    view.load_document(doc)
    assert view.current_doc.items[0].is_checked is False

    # 1. Query status via MCP handler
    resp_status = handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_workspace_status", "arguments": {}}},
        pipe_name=pipe_name,
    )
    status_data = json.loads(resp_status["result"]["content"][0]["text"])
    assert status_data["document_name"] == "MCP_Test_Script.docx"
    assert status_data["vo_segment_count"] == 3
    assert status_data["checked_aroll_items"] == 0
    assert "vo_files" in status_data
    assert "vo_files_manifest" in status_data
    assert status_data["vo_files_count"] >= 1

    # Query VO Segments via MCP
    resp_segs = handle_mcp_request(
        {"jsonrpc": "2.0", "id": 101, "method": "tools/call", "params": {"name": "get_vo_segments", "arguments": {"start_id": 0, "end_id": 2}}},
        pipe_name=pipe_name,
    )
    segs_data = json.loads(resp_segs["result"]["content"][0]["text"])
    assert segs_data["returned_segments"] == 3
    assert "vo_files" in segs_data
    assert "files" in segs_data

    # 2. Apply Script VO Highlight (Modified + Ad-lib) via MCP
    resp_diff = handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "apply_script_vo_highlight",
                "arguments": {
                    "diffs": [
                        {
                            "block_id": 0,
                            "vo_segment_ids": [0, 1],
                            "vo_start_sec": 0.5,
                            "vo_end_sec": 7.2,
                            "vo_actual_text": "And right away the guy swears he never had that blue truck. And honestly guys, watch his face here.",
                            "match_type": "ADLIB",
                            "adlib_note": "Added 2.1s lead-in adlib before clip",
                        }
                    ]
                },
            },
        },
        pipe_name=pipe_name,
    )
    diff_res = json.loads(resp_diff["result"]["content"][0]["text"])
    assert diff_res["updated_blocks"] == 1
    assert "0" in view.current_doc.vo_block_diffs

    # 3. Simulate A-Roll Card Lock via MCP -> Verify GUI checkbox was clicked natively!
    resp_lock = handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "simulate_aroll_lock",
                "arguments": {
                    "locks": [
                        {
                            "row_index": 1,
                            "vo_cut_after_sec": 7.2,
                            "vo_resume_sec": 8.0,
                            "vo_lead_in_text": "And honestly guys, watch his face here.",
                            "vo_has_adlib": True,
                            "vo_adlib_note": "Lead-in adlib kept",
                            "vo_status": "LOCKED",
                        }
                    ]
                },
            },
        },
        pipe_name=pipe_name,
    )
    lock_res = json.loads(resp_lock["result"]["content"][0]["text"])
    assert lock_res["locked_rows"] == [1]
    assert view.current_doc.items[0].is_checked is True
    assert view.current_doc.items[0].vo_locked is True
    assert view.current_doc.items[0].vo_cut_after_sec == 7.2
    card = view.timeline_list.card_list[0]
    assert card.cb.isChecked() is True
    assert "VO @ 00:07.2" in card.vo_lock_badge.text()

    # 4. Trigger Assembled XML Export via MCP
    xml_out_path = str(tmp_path / "Assembled_Output.xml")
    resp_xml = handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "trigger_xml_export",
                "arguments": {"output_path": xml_out_path},
            },
        },
        pipe_name=pipe_name,
    )
    xml_res = json.loads(resp_xml["result"]["content"][0]["text"])
    assert os.path.isfile(xml_res["exported_xml_path"])

    view.mcp_ipc_server.stop()
    view.close()
    view.deleteLater()
    qapp.processEvents()
    if os.path.exists(auto_proj_path):
        os.remove(auto_proj_path)


def test_mcp_locks_by_line_and_exports_vo_clips(qapp, tmp_path):
    """Phase 3 over the real pipe: the AI names the line, Rainy supplies the seconds,
    the export deletes the silence and reports skipped review in one note."""
    from src.core.project_manager import project_manager
    from tests.test_vo_assembly import _manifest, _save

    auto_proj_path = project_manager.get_auto_project_path("MCP_VO_Clips.docx")
    if os.path.exists(auto_proj_path):
        os.remove(auto_proj_path)
    view = WorkspaceView()
    pipe_name = "knot-test-mcp-pipe-vo"
    view.mcp_ipc_server.stop()
    assert view.mcp_ipc_server.start(pipe_name=pipe_name) is True

    m = _manifest(tmp_path, breath_part2=True)   # one undecided breath -> one open review item
    item = ScriptItem(
        id="item-vo-clip", row_index=1, raw_timestamp="10:00 - 10:02", start_timecode="00:10:00:00",
        start_seconds=600.0, end_timecode="00:10:02:00", end_seconds=602.0, duration_seconds=2.0,
        duration_display="2s", text="@editor play 10:00 - 10:02", meta="CLIP 1", sync_id=1, links=[],
        is_checked=False,
    )
    doc = DocumentState(
        id="doc-mcp-vo", file_signature="sig-mcp-vo", name="MCP_VO_Clips.docx",
        file_path=str(tmp_path / "MCP_VO_Clips.docx"), raw_html="", items=[item], blocks=[], links=[],
        vo_files=[f["path"] for f in m["files"]], vo_transcript_path=_save(tmp_path, m),
        vo_segments=[{k: v for k, v in s.items()} for s in m["segments"]],
    )
    view.load_document(doc)

    def call(name, args, rid):
        resp = handle_mcp_request({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}}, pipe_name=pipe_name)
        return json.loads(resp["result"]["content"][0]["text"])

    status = call("get_workspace_status", {}, 1)
    assert status["vo_mode"] == "vo_clips" and status["open_review_flags"] == 1
    assert "do not ask" in status["review_note"]

    segs = call("get_vo_segments", {"start_id": 0, "end_id": 5}, 2)
    assert "global_in / global_out" in segs["time_clocks"]
    gap = next(p for p in segs["cut_points"] if p["after_segment_id"] == 3)
    assert (gap["kind"], gap["cut_after_sec"], gap["resume_sec"]) == ("gap", 14.08, 20.96)

    lock = call("simulate_aroll_lock", {"locks": [{"row_index": 1, "after_segment_id": 3, "vo_status": "LOCKED"}]}, 3)
    assert lock["locked_rows"] == [1]
    assert lock["resolved_from_segments"] == [{"row_index": 1, "vo_cut_after_sec": 14.08, "vo_resume_sec": 20.96}]
    assert view.current_doc.items[0].vo_cut_after_sec == 14.08

    out = call("trigger_xml_export", {"output_path": str(tmp_path / "vo_clips.xml"), "fps": 24.0}, 4)
    assert os.path.isfile(out["exported_xml_path"])
    assert out["vo_mode"] == "vo_clips" and out["vo_clip_count"] == 6 and out["snapped_cuts"] == []
    assert out["track_layout"]["A1"].startswith("Voiceover clips")
    assert out["open_review_flags"] == 1 and out["review_note"]

    view.mcp_ipc_server.stop()
    view.close()
    view.deleteLater()
    qapp.processEvents()
    if os.path.exists(auto_proj_path):
        os.remove(auto_proj_path)


def test_bundled_sop_fallback_matches_instructions_md():
    """The fallback copy in mcp_server.py ships when instructions.md is missing: keep them in sync."""
    from src.core import mcp_server
    md_path = os.path.join(os.path.dirname(mcp_server.__file__), "instructions.md")
    with open(md_path, encoding="utf-8") as f:
        assert mcp_server._FALLBACK_INSTRUCTIONS == f.read()


def test_footage_details_over_the_real_bridge(qapp, tmp_path, monkeypatch):
    """The AI reads the footage from the files before it cuts: tool is listed, answers over the pipe, flags a cut that
    runs past the end of its file, and the export trims it, reports it, and writes the real file length."""
    import xml.etree.ElementTree as ET
    from src.core.database import db
    from src.core.parser import normalize_link
    from src.core.project_manager import project_manager

    real_get = db.get_setting
    monkeypatch.setattr(db, "get_setting", lambda key, default=None: default if key == "timeline_framerate" else real_get(key, default))

    auto_proj_path = project_manager.get_auto_project_path("MCP_Footage.docx")
    if os.path.exists(auto_proj_path):
        os.remove(auto_proj_path)
    view = WorkspaceView()
    pipe_name = "knot-test-mcp-pipe-footage"
    view.mcp_ipc_server.stop()
    assert view.mcp_ipc_server.start(pipe_name=pipe_name) is True

    link = "https://drive.google.com/file/d/1BRIDGEFOOTAGEcccccccc/view"
    path = str(tmp_path / "short.mp4")
    with open(path, "wb") as f:
        f.write(b"0" * 1024)
    st = os.stat(path)
    db.store_local_media_probe(
        file_path=path, file_size=st.st_size, mtime=st.st_mtime, duration_seconds=104.0, duration_display="1:44",
        width=3840, height=2160, resolution="4k", frame_rate=23.976, audio_channels=2, sample_rate=44100,
        video_codec="h264", audio_codec="aac", start_time=0.0, start_timecode=None, is_vfr=False, avg_frame_rate=23.976,
    )
    item = ScriptItem(
        id="item-footage", row_index=1, raw_timestamp="1:40 - 1:50", start_timecode="00:01:40:00", start_seconds=100.0,
        end_timecode="00:01:50:00", end_seconds=110.0, duration_seconds=10.0, duration_display="10s",
        text="@editor play 1:40 - 1:50", meta="CLIP 1", sync_id=1, links=[link],
    )
    doc = DocumentState(
        id="doc-mcp-footage", file_signature="sig-mcp-footage", name="MCP_Footage.docx",
        file_path=str(tmp_path / "MCP_Footage.docx"), raw_html="", items=[item], blocks=[], links=[link],
    )
    view.load_document(doc)
    view.linked_footage = {normalize_link(link): path}

    def rpc(method, params, rid):
        return handle_mcp_request({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, pipe_name=pipe_name)

    def call(name, args, rid):
        return json.loads(rpc("tools/call", {"name": name, "arguments": args}, rid)["result"]["content"][0]["text"])

    listed = {t["name"]: t for t in rpc("tools/list", {}, 0)["result"]["tools"]}
    assert "get_footage_details" in listed and "BEFORE" in listed["get_footage_details"]["description"]

    rep = call("get_footage_details", {}, 1)
    assert rep["sequence"]["fps"] == 30.0 and rep["sequence"]["width"] == 1920 and rep["sequence"]["height"] == 1080
    clip = rep["clips"][0]
    assert clip["duration_seconds"] == 104.0 and clip["resolution"] == "3840x2160" and clip["linked"] and clip["readable"]
    assert clip["cut_fits"] is False and rep["problem_count"] == 1 and "past the end" in rep["problems"][0]["issue"]

    masked = call("get_masked_script_and_aroll", {}, 2)
    f = masked["aroll_manifest"][0]["footage"]
    assert f["duration_seconds"] == 104.0 and f["cut_fits"] is False
    assert call("get_workspace_status", {}, 3)["sequence"]["pixel_aspect"].startswith("square")

    call("simulate_aroll_lock", {"locks": [{"row_index": 1, "vo_cut_after_sec": 0.0, "vo_resume_sec": 0.0, "vo_status": "LOCKED"}]}, 4)
    out = call("trigger_xml_export", {"output_path": str(tmp_path / "footage.xml")}, 5)
    assert out["sequence"]["fps"] == 30.0
    assert out["footage_warnings"][0]["row_index"] == 1 and "trimmed" in out["footage_note"]
    xml = open(out["exported_xml_path"], encoding="utf-8").read().split("<!DOCTYPE xmeml>\n", 1)[1]
    root = ET.fromstring(xml)
    assert root.find("project/children/sequence/rate/timebase").text == "30"
    assert {int(x.find("duration").text) for x in root.iter("file") if x.find("duration") is not None} == {104 * 30}

    view.mcp_ipc_server.stop()
    view.close()
    view.deleteLater()
    qapp.processEvents()
    if os.path.exists(auto_proj_path):
        os.remove(auto_proj_path)
