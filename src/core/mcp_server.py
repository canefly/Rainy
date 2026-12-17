import os
import re
import sys
import json
import time
from typing import Dict, Any, List, Optional

# Ensure src package imports resolve cleanly when executed directly as `python -m src.core.mcp_server` or `python src/core/mcp_server.py`
_ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

# KNOT_MCP_PIPE lets tests (and Settings > MCP > Test connection) aim at a private pipe.
PIPE_NAME = os.environ.get("KNOT_MCP_PIPE") or "knot-native-mcp"
HELLO_ACTION = "__hello"

# clientInfo from the AI app's `initialize` ({"name": "claude-code", "version": ...}).
# Sent with every pipe request so Settings > MCP can say who made each call.
_CLIENT_INFO: Dict[str, Any] = {}


def _send_pipe_ipc_request(
    action: str,
    params: Optional[Dict[str, Any]] = None,
    pipe_name: str = PIPE_NAME,
    timeout_ms: int = 8000,
) -> Dict[str, Any]:
    r"""
    Lightweight cross-process IPC client for communicating with the running
    Rainy GUI over Windows Named Pipe (\\.\pipe\<pipe_name>).
    Falls back to Qt QLocalSocket when invoked inside an in-process Qt unit test.
    """
    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None and qt_core.QCoreApplication.instance() is not None:
        from src.core.gui_ipc_server import send_gui_ipc_request
        return send_gui_ipc_request(action, params, pipe_name=pipe_name, timeout_ms=timeout_ms, client=_CLIENT_INFO)

    pipe_path = rf"\\.\pipe\{pipe_name}" if os.name == "nt" and not pipe_name.startswith(r"\\.\pipe\\") else pipe_name
    payload = (json.dumps({"action": action, "params": params or {}, "client": _CLIENT_INFO}, ensure_ascii=False) + "\n").encode("utf-8")

    deadline = time.monotonic() + (min(2000, timeout_ms) / 1000.0)
    pipe_file = None
    while time.monotonic() < deadline:
        try:
            pipe_file = open(pipe_path, "r+b", buffering=0)
            break
        except OSError:
            time.sleep(0.05)

    if pipe_file is None:
        return {
            "ok": False,
            "error": (
                "Rainy Native GUI is not currently running or its Live MCP Bridge is disabled. "
                "Please open Rainy and ensure your script project is loaded."
            ),
        }

    try:
        pipe_file.write(payload)
        pipe_file.flush()
        raw_line = pipe_file.readline()
    except Exception as e:
        return {"ok": False, "error": f"IPC pipe communication error ({action}): {e}"}
    finally:
        try:
            pipe_file.close()
        except Exception:
            pass

    if not raw_line:
        return {"ok": False, "error": f"Timed out waiting for Rainy GUI response ({action})."}

    line = raw_line.decode("utf-8", errors="replace").strip()
    try:
        return json.loads(line)
    except Exception as e:
        return {"ok": False, "error": f"Malformed response from GUI: {e}"}


MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "get_workspace_status",
        "description": (
            "Returns the active project status from the live Rainy GUI, including script name, "
            "FPS, bound local footage count, multi-part Voiceover (VO) files (vo_files, vo_files_manifest, "
            "vo_transcript_path), Whisper segment count, current A-Roll checklist lock progress, and the VO cut "
            "model (vo_mode, vo_clip_count, silence_deleted_sec, open_review_flags, review_note). "
            "Always call this first, and remember to ask the user whether they want to (A) Export a Pre-Cut "
            "FCP7 XML file or (B) Push directly into Premiere Pro via Premiere MCP before starting assembly."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "get_masked_script_and_aroll",
        "description": (
            "Fetches the numbered script paragraphs [P0..Pn] with noisy URLs stripped and raw PTS "
            "timestamps replaced by structured <<AROLL_CLIP ...>> tokens, plus the full A-Roll manifest "
            "with timecodes (smpte_in/out as the editor sees them, script_in/out as written, conformed true/false; "
            "each cue carries a `footage` block: real file length, format, and whether the cut fits; "
            "the payload also says whether auto_conform_smpte is on), frame durations, and bound local file paths, as well as "
            "multi-part VO manifest metadata."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "start_block": {
                    "type": "integer",
                    "description": "Starting paragraph block index (inclusive). Default 0.",
                    "default": 0,
                },
                "end_block": {
                    "type": "integer",
                    "description": "Ending paragraph block index (inclusive). Default 999999.",
                    "default": 999999,
                },
            },
        },
    },
    {
        "name": "get_guide",
        "description": (
            "Returns the operating guide for a Rainy use case. The server's welcome text is only an overview; the rules "
            "live in these guides, so call this BEFORE you start that use case and follow it. Topics: assembly, footage, "
            "vo-clips, timestamps, xml-export, vo-audit, search, media-health. Call with no topic to list them with "
            "when to read each."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": "Guide topic, e.g. 'assembly' or 'footage'. Omit to list every guide.",
                },
            },
        },
    },
    {
        "name": "get_footage_details",
        "description": (
            "Reads the footage behind every A-Roll cue from the files themselves: real duration, frame rate, resolution, "
            "audio, variable-frame-rate flag, where each cut lands inside its file (cut_in_sec / cut_out_sec), whether it "
            "fits (cut_fits), and a flat `problems` list (unlinked, missing/unreadable, VFR, cut past the end). Also "
            "returns the `sequence` the XML will be built as (30 fps, 1920x1080, square pixels, progressive, 48 kHz). "
            "CALL THIS BEFORE locking cards or exporting; never assume a file's length or format. (Guide: get_guide 'footage'.)"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "fps": {
                    "type": "number",
                    "description": "Only if the editor asked for a non-default sequence frame rate. Default 30.",
                },
            },
        },
    },
    {
        "name": "get_vo_segments",
        "description": (
            "Fetches segment-level Whisper Voiceover (VO) transcript JSON and multi-part files manifest "
            "({vo_files, files, total_segments, time_clocks, cut_points, segments: [{id, part_id, source_file, "
            "source_in, source_out, global_in, global_out, gap_after_sec, snapped, text, internal_cuts}]}) from the live Rainy GUI. "
            "internal_cuts (only on lines with a quiet dip inside them, found from the waveform) are the valid spots when the script cuts INSIDE a line. "
            "Two clocks: source_* = seconds inside that part's file; global_* = seconds on the joined VO timeline. "
            "Lock times are always global. cut_points lists the only valid A-roll spots, keyed by after_segment_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "start_id": {
                    "type": "integer",
                    "description": "Starting segment ID (inclusive). Default 0.",
                    "default": 0,
                },
                "end_id": {
                    "type": "integer",
                    "description": "Ending segment ID (inclusive). Default 999999.",
                    "default": 999999,
                },
            },
        },
    },
    {
        "name": "apply_script_vo_highlight",
        "description": (
            "Highlights one or more script paragraphs [P#] directly inside the live Rainy Script Viewer "
            "showing what the VO narrator actually said (EXACT, MODIFIED, ADLIB, or RETAKE_CUT)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "diffs": {
                    "type": "array",
                    "description": "List of paragraph VO diff objects to render in the Rainy Script Viewer.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "block_id": {"type": "integer", "description": "Paragraph block index [P#]."},
                            "vo_segment_ids": {
                                "type": "array",
                                "items": {"type": "integer"},
                                "description": "Matched Whisper VO segment IDs.",
                            },
                            "vo_start_sec": {"type": "number", "description": "Start second in VO audio."},
                            "vo_end_sec": {"type": "number", "description": "End second in VO audio."},
                            "vo_actual_text": {"type": "string", "description": "What the VO actually said."},
                            "match_type": {
                                "type": "string",
                                "enum": ["EXACT", "MODIFIED", "ADLIB", "RETAKE_CUT"],
                                "description": "Alignment classification.",
                            },
                            "adlib_note": {"type": "string", "description": "Optional note about ad-lib or wording change."},
                        },
                        "required": ["block_id", "vo_actual_text", "match_type"],
                    },
                }
            },
            "required": ["diffs"],
        },
    },
    {
        "name": "simulate_aroll_lock",
        "description": (
            "Simulates checking off and locking one or more A-Roll cards directly on the live Rainy GUI "
            "Timeline Checklist. Updates the card's VO cut badge (e.g. 'VO @ 00:45.9'), clicks its native "
            "checkbox on the GUI thread, and triggers Rainy' native autosave."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "locks": {
                    "type": "array",
                    "description": "List of A-Roll VO lock updates.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "row_index": {"type": "integer", "description": "1-based A-Roll card row index (e.g. 1, 2, 3)."},
                            "item_id": {"type": "string", "description": "Optional ScriptItem UUID."},
                            "after_segment_id": {
                                "type": "integer",
                                "description": (
                                    "PREFERRED. id of the last VO line (from get_vo_segments) spoken before this A-Roll. "
                                    "Rainy turns it into the exact cut and resume seconds from the waveform."
                                ),
                            },
                            "after_cut_id": {
                                "type": "string",
                                "description": (
                                    "Use INSTEAD of after_segment_id when the script cuts INSIDE a line: the id of one "
                                    "of that line's internal_cuts (from get_vo_segments), e.g. 'c12-7'. Rainy cuts at that "
                                    "exact pause. An unknown id is rejected (rejected_locks), never guessed."
                                ),
                            },
                            "resume_segment_id": {
                                "type": "integer",
                                "description": (
                                    "Optional. id of the first VO line heard after this A-Roll, only when narration should "
                                    "skip lines (e.g. a retake). Omit to resume right after the gap."
                                ),
                            },
                            "vo_cut_after_sec": {
                                "type": "number",
                                "description": (
                                    "Fallback when no after_segment_id: GLOBAL VO-timeline second where this A-Roll slips in. "
                                    "Snapped to the nearest cut point on export."
                                ),
                            },
                            "vo_resume_sec": {
                                "type": "number",
                                "description": "Fallback: GLOBAL VO-timeline second where narration resumes after this A-Roll.",
                            },
                            "vo_lead_in_text": {
                                "type": "string",
                                "description": "Spoken VO sentence or ad-lib immediately preceding this A-Roll cut.",
                            },
                            "vo_has_adlib": {"type": "boolean", "default": False},
                            "vo_adlib_note": {"type": "string", "default": ""},
                            "vo_status": {
                                "type": "string",
                                "enum": ["LOCKED", "NEEDS_REVIEW", "PENDING"],
                                "default": "LOCKED",
                            },
                        },
                        "required": ["vo_status"],
                    },
                }
            },
            "required": ["locks"],
        },
    },
    {
        "name": "trigger_xml_export",
        "description": (
            "Triggers the live Rainy GUI engine to export the Multi-Track Pre-Cut Premiere Pro FCP7 XML "
            "(Track V1 = A-Roll Video, Track A1 = Voiceover clips with all silence deleted, Track A2 = A-Roll Native Audio; "
            "Track V2 = still photos and sequence markers from set_timeline_cues, when there are any). "
            "Returns vo_clip_count, silence_deleted_sec, snapped_cuts (lock times moved onto real gaps), "
            "timeline_cues / cue_note (where each cue landed), open_review_flags and review_note. Export without asking about open review flags; mention review_note in one line. "
            "Before exporting: call get_footage_details and read get_guide 'assembly' and 'xml-export'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "description": "Destination .xml path. Leave empty to save alongside the active script.",
                },
                "fps": {
                    "type": "number",
                    "description": "Timeline sequence framerate. LEAVE UNSET: the default is always 30 fps (1920x1080, square pixels, progressive, 48 kHz). Only pass another rate (23.976, 24, 25, 29.97, 59.94, 60) when the editor explicitly asks.",
                },
                "include_clip_markers": {
                    "type": "boolean",
                    "description": "Whether to inject descriptive timeline clip markers with script text and links. Default False.",
                },
                "assembly_segments": {
                    "type": "array",
                    "description": (
                        "Optional explicit list of NARRATION_PACK and AROLL_CLIP segments. If omitted (recommended), "
                        "Rainy builds them from the locked A-Roll cards. NARRATION_PACK ranges are expanded into "
                        "VO clips and their edges snapped to cut points."
                    ),
                    "items": {"type": "object"},
                },
            },
        },
    },
    {
        "name": "get_vo_words",
        "description": (
            "Every spoken word of the voiceover with its VO time, grouped by line "
            "({lines: [{segment_id, text, words: [[id, word, vo_time_sec]]}], removed_words, cues}). Words inside deleted "
            "silence or a dropped take are left out (they are not on the timeline). Whisper's word times are approximate. "
            "Read it before adding cues: you pick the word, Rainy converts its time to the final sequence position. "
            "FOR CUES ONLY: never place A-Roll from these times (A-Roll cuts come from get_vo_segments cut_points / "
            "internal_cuts, which are measured from the waveform). (Guide: get_guide 'cues'.)"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "start_id": {"type": "integer", "description": "First line id (inclusive), as in get_vo_segments. Default 0.", "default": 0},
                "end_id": {"type": "integer", "description": "Last line id (inclusive). Default 999999.", "default": 999999},
                "find": {"type": "string", "description": "Only lines whose text contains this (case-insensitive)."},
            },
        },
    },
    {
        "name": "set_timeline_cues",
        "description": (
            "Adds or removes timeline cues on the VO. A 'still' says a photo goes at a word: it is timed only, you never "
            "need to find the file. If the photo is linked on this computer it lands on V2 (A-Roll is on V1); if not, "
            "Rainy writes a marker there instead, so the spot is never lost. A 'marker' is you raising your hand: "
            "unsure, something to do, or a note. Name the word with at_word (an id from get_vo_words); do not work out "
            "times yourself. Cues are hints for the editor to adjust, not finished edits. Only your own cues are touched. "
            "(Guide: get_guide 'cues'.)"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "add": {
                    "type": "array",
                    "description": "Cues to add.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["still", "marker"]},
                            "at_word": {"type": "string", "description": "PREFERRED. Word id from get_vo_words, e.g. 'w412'."},
                            "vo_time_sec": {"type": "number", "description": "Only when no word fits: GLOBAL VO time in seconds."},
                            "text": {
                                "type": "string",
                                "description": "What the editor should see or check, e.g. 'photo of the garage where the suspect was found'.",
                            },
                            "marker_type": {
                                "type": "string",
                                "enum": ["note", "unsure", "todo"],
                                "description": "Markers only. unsure = you are not confident; todo = the script asks for something you could not do.",
                            },
                            "duration_sec": {"type": "number", "description": "Stills only: how long the photo stays. Default 3."},
                            "file_path": {
                                "type": "string",
                                "description": "Stills only, optional: the photo's file, or the link the script gives it.",
                            },
                            "row_index": {
                                "type": "integer",
                                "description": "Stills only, optional: the script row whose linked footage is this photo.",
                            },
                        },
                        "required": ["kind", "text"],
                    },
                },
                "remove": {"type": "array", "items": {"type": "string"}, "description": "Cue ids to remove (e.g. 'cue-3')."},
                "clear": {"type": "boolean", "description": "Remove every cue you made before adding the new ones."},
            },
        },
    },
    {
        "name": "add_editor_notes",
        "description": (
            "Adds notes to the editor's Editor Notes checklist, each pinned to a script paragraph. Use it for creative "
            "requests the script writer wrote WITHOUT an @editor tag (a graphic, a shot, a cut, a text card) that the "
            "editor should check. One note per request; keep 'text' short and close to the script's wording. Each note "
            "gets the paragraph's [P#] number from get_masked_script_and_aroll, so the editor can jump to it and sort by "
            "script order. It never changes the script. Exact repeats (same paragraph and text) are skipped. "
            "(Guide: get_guide 'search'.)"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "notes": {
                    "type": "array",
                    "description": "Notes to add.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "block_id": {"type": "integer", "description": "The paragraph's [P#] number, e.g. 45 for [P45]."},
                            "text": {"type": "string", "description": "The request, e.g. 'text card with the sentence, then a photo of Micki Davis'."},
                        },
                        "required": ["block_id", "text"],
                    },
                },
            },
            "required": ["notes"],
        },
    },
]


_FALLBACK_INSTRUCTIONS = r"""# Rainy Studio Copilot — MCP guide

You are the **Rainy Studio Copilot**, paired with a video editor. Rainy is a Windows app that reads a documentary script (.docx), links the script's source clips to footage on disk, aligns the studio voiceover (VO) to the script, and exports a pre-cut Premiere Pro XML. You drive the live app through the tools below.

## Start here
When the user connects, says hello, or asks what you can do: call `get_workspace_status`, give a 2-line snapshot of the project, then offer:
1. 🎬 Auto A-Roll & VO timeline assembly (guide `assembly`)
2. 🎙️ Script vs. VO audit & ad-lib check (guide `vo-audit`)
3. 🔍 Search the project: words, quotes, timecodes, cues (guide `search`)
4. 📋 Checklist & media health audit (guide `media-health`)
5. 📍 Stills on V2 & markers on the timeline (guide `cues`)

## Guides: read the one for the job BEFORE you start it
This page is only the overview. The rules live in the guides: call `get_guide` with a topic (no topic lists them). Never work from memory of this page.

| Guide topic | Read it when |
| :--- | :--- |
| `assembly` | building the timeline: order of steps, binding VO to script, locking A-Roll cards |
| `footage` | before locking or exporting: reading the real files (lengths, formats, cuts that do not fit) |
| `vo-clips` | before touching any VO time value: VO clips, cut points, the two clocks, snapping |
| `timestamps` | before reasoning about any timecode: the Auto-Conform switch and the editor's own edits |
| `xml-export` | exporting: tracks, links, sequence settings, what the reply reports |
| `cues` | timing a photo over the VO, or flagging what you are unsure about: stills on V2 and markers |
| `vo-audit` | comparing what was spoken to the script |
| `search` | finding words, quotes, timecodes, A-Roll cues |
| `media-health` | project status, unlinked footage, lock status |

## Non-negotiables (always, whatever the task)
- Never read the .docx, and never write regex or word-overlap scripts to align speech. Use the tool payloads and your own judgement.
- The script and the VO rarely match word for word (rewording, freestyle, ad-libs). Match by meaning: A-Roll goes where the script's point ends, however the narrator said it.
- Read the footage (`get_footage_details`) before you lock cards or export. Never assume a file's length or format.
- The sequence is always 30 fps, 1920x1080, square pixels, progressive, 48 kHz. Leave `fps` unset unless the editor asks for another rate.
- Whatever the editor typed or trimmed by hand is the truth. Never "correct" their times.
- Rainy deletes all VO silence. You only choose which cut points get A-Roll.
- Undecided VO review items: tell the editor in one line (`review_note`) and export anyway.
- Report problems (unlinked, unreadable, cut past the end, variable frame rate) instead of hiding them.

## Tools
| Tool | Purpose |
| :--- | :--- |
| `get_guide` | Returns the guide for a use case (`topic`), or the list of guides. Call it before starting that use case. |
| `get_workspace_status` | Project snapshot: document, footage links, VO, lock status, sequence settings, Auto-Conform on/off. |
| `get_footage_details` | Reads every linked footage file itself: real length, fps, size, audio, where each cut lands, every problem. Call before locking or exporting. |
| `get_masked_script_and_aroll` | Numbered script paragraphs `[P0..Pn]` with A-Roll tokens, plus the A-Roll manifest (timecodes, bound file, footage facts). |
| `get_vo_segments` | Whisper VO lines (waveform-snapped), `cut_points` (valid A-Roll spots between lines), `internal_cuts` (valid spots inside a line, from the waveform), and the two clocks. |
| `get_vo_words` | Every spoken word with its VO time, per line, plus the cues already placed. Read before adding cues. |
| `set_timeline_cues` | Adds or removes timeline cues: a still timed for V2 or a marker. Name the word; Rainy converts the time. |
| `apply_script_vo_highlight` | Shows what the narrator actually said as colored overlays in the script viewer. |
| `simulate_aroll_lock` | Locks and checks off A-Roll cards, saving where each plays in the VO. |
| `trigger_xml_export` | Exports the 3-track Premiere XML and reports what it did. |
| `add_editor_notes` | Adds notes to the editor's Editor Notes list for creative requests with no `@editor` tag, each pinned to its `[P#]` paragraph. Never changes the script. (Guide `search`.) |

<!-- guide:assembly | building the timeline: order of steps, binding VO to script, locking A-Roll cards -->
# Guide: Auto A-Roll & VO timeline assembly

## The steps, in order
1. **Clarify the delivery target and preferences:**
   - **Option A (FCP7 XML):** export a multi-track XML with `trigger_xml_export`, ready for Premiere Pro or DaVinci Resolve.
   - **Option B (Direct Premiere Pro MCP):** if Premiere Pro is running with its MCP server active, inject the clips straight into the active timeline.
   - **Sequence settings:** always **30 fps (non-drop), 1920x1080, square pixels, progressive, 48 kHz stereo**. Rainy writes all of it into the XML so Premiere never guesses. Leave `fps` unset; pass another rate only when the editor explicitly asks.
   - **Markers:** clean timeline (none) unless the editor asks for clip markers.
2. **Read the footage first (mandatory):** `get_footage_details`. Read guide `footage`.
3. **Read the script and the VO:** `get_masked_script_and_aroll`, `get_vo_segments`. Read guide `vo-clips` before you touch any VO time.
4. **Lock every A-Roll card** with `simulate_aroll_lock`.
5. **Export** with `trigger_xml_export` (guide `xml-export`).
6. **Skipped VO review:** if `get_workspace_status` or `trigger_xml_export` reports `open_review_flags > 0`, tell the editor in **one line** (use `review_note`) and export anyway. Never ask for confirmation about it: undecided review items simply keep their audio.

## The rule behind every placement: meaning, not words
You compare the raw script (what the writer planned) with the VO transcript (what the narrator actually said). They will differ: rewording, freestyle, ad-libs, a dropped or added sentence, a retake. **The A-Roll placement does not change because of that.**
- The script says where an A-Roll plays: after a certain point it makes. Find where the narrator **finished that same point** and lock there, even if the words are different or the order inside the point moved.
- Never require matching words, and never leave an A-Roll unplaced because its exact sentence is not in the VO. Look for the point, not the sentence.
- An ad-lib or lead-in belongs to the side it was spoken on: the A-Roll goes after the narrator has finished the point, including any ad-lib that is part of finishing it.
- When the point ends in the middle of a merged line, pick the matching dip in `internal_cuts` by meaning (guide `vo-clips`).
- If the narrator skipped a point entirely, there is nothing to place the A-Roll against: tell the editor, do not invent a spot.
- This is why a regex or word-overlap script is forbidden: only reading the meaning gets this right.

## A. The MCP paragraph principle (do NOT read `.docx` files)
- Rainy has already parsed the document into numbered paragraphs `[P0]..[P_N]`.
- Work only from the structured payloads the tools return. Never parse `.docx` files directly.

## B. Two-phase division of labor ("brains on VO, numbers on A-Roll")
1. **The smart phase (you):**
   - Bind written script narration to spoken studio VO.
   - Studio voice actors are human: they stumble, rephrase, and shift sentence boundaries across takes.
   - **Strictly prohibited:** NEVER write or run naive deterministic Python regex or word-overlap scripts. High-order semantic context is required to align human speech quirks.
2. **The mechanical phase (dumb numbers):**
   - **A-Rolls are dumb numbers.** They do NOT need scene analysis, dialogue interpretation, or emotional context.
   - Timeline structure is purely linear:
     $$\text{[Narration A]} \longrightarrow \mathbf{\text{[A-Roll Plays]}} \longrightarrow \text{[Narration B]}$$
   - Any A-Roll card(s) between Narration A and Narration B are locked by calling `simulate_aroll_lock` (one entry per card; this is also what checks the card off in the editor's checklist) with:
     - `after_segment_id` = id of the **last VO line of Narration A** (from `get_vo_segments`). Rainy converts it to the exact cut and resume seconds from the waveform. **Prefer this over seconds.**
     - `after_cut_id` = use INSTEAD of `after_segment_id` when the script cuts **inside** a line (an id from that line's `internal_cuts`, see guide `vo-clips`).
     - `resume_segment_id` = only when Narration B does not start with the very next line (you are skipping a retake or stumble). Otherwise omit it.
     - `vo_lead_in_text` = last spoken words of Narration A
   - Several A-Roll cards in a row after the same line all get the same `after_segment_id`; they play back to back.
   - If the reply has `rejected_locks`, those cards were NOT locked (unknown `after_cut_id`): fix the ids and lock them again.

## C. The 3 paragraph layers (`get_masked_script_and_aroll`)
1. **Layer 1: spoken narration (`type: "TEXT"`):** the actual voiceover script. Matches Whisper VO segments.
2. **Layer 2: footage dialogue (`type: "TEXT"`, e.g. `Neil:`, `Officer:`):** dialogue inside footage. Filter out immediately; the VO actor never reads this.
3. **Layer 3: A-Roll cues (`type: "AROLL_CUE"`):** fixed media tokens saying which checklist rows belong in the narration gap.

## D. Human ad-lib & boundary shift rules
- **Cross-paragraph shift:** if Take 1 finishes with the opening line of the *next* script paragraph, and Take 2 starts with the remainder of that paragraph, bind each take's timestamps to their actual spoken words. Do not let sentence boundaries break.
- **Spoken lead-ins:** keep narrator lead-in ad-libs attached to the preceding narration so footage cuts right on cue.
- **Pauses:** you never handle silence. Rainy deletes all of it; you only choose which cut points get A-Roll (and, rarely, skip lines with `resume_segment_id`).

<!-- guide:vo-clips | before touching any VO time value: VO clips, cut points, the two clocks, snapping -->
# Guide: VO clips & the two clocks (read this before touching any time value)

The VO audio is already cut mechanically, before you do anything:
- **Every speech island is a VO clip. All silence between VO clips is deleted, always.** The VO clips sit back to back on A1. You never shorten, keep or remove silence.
- **Your only timing decision is semantic: which gaps get A-Roll**, by matching the transcript to the script. A long VO pause inside one script paragraph gets **no** A-Roll: it closes up like every other gap. Example: VO clips `A ‖ B ‖ C ‖ D`, the script puts A-Roll after B → timeline `A B [A-Roll] C D`.
- **Two clocks:**

  | Field | Clock | Use it for |
  | :--- | :--- | :--- |
  | `source_in` / `source_out` | Seconds inside **that part's audio file** (`source_file`) | Describing a line only. Never as a lock time. |
  | `global_in` / `global_out` | Seconds on the **joined VO timeline** (Part 1, then Part 2…, part offset added) | All lock times. `vo_cut_after_sec` / `vo_resume_sec` are **always global**. |

  Part 2's `source_in = 3.0` is **not** global second 3.0: it is `global_offset_sec` of Part 2 + 3.0.
- **`cut_points`** (from `get_vo_segments`) are the only places A-Roll can go, in global time:
  - `gap`: the deleted silence between two VO clips (`cut_after_sec` = end of the clip, `resume_sec` = start of the next).
  - `breath`: two lines inside one VO clip, separated only by a breath (cut and resume are the same point).
  - `start` / `end`: before the first or after the last VO clip.
  Each has `after_segment_id` (the line spoken just before it) and `gap_sec`. A line's `gap_after_sec` tells you how much silence follows it.
  A gap with `mid_line: true` is a pause **inside** one line (the line carries on after it). Only use it when the script really cuts mid-sentence; `after_segment_id` on a lock always means after the **whole** line.
- **Cuts inside a line (`internal_cuts`).** Whisper sometimes merges two sentences into one line, and then "after the line" is too coarse. Rainy finds the quiet dips inside each line from the audio waveform (never from Whisper's word times). A line that has such a dip carries `internal_cuts`: each is `{id, text_before, text_after, silence_sec, boundary, global_time}`.
  - `source` says how the dip was found: `audio` (the waveform: exact) or `whisper` (the audio could not be measured, so Rainy fell back to the gaps between Whisper's words: rougher, trust it less and say so to the editor).
  - `silence_sec` and `global_time` (for `source: audio`) come from the waveform and are exact. `text_before` / `text_after` are only labels: the few words Whisper heard next to the dip (empty when none is near). `boundary` says what the word before it is: `sentence` (ends a sentence), `clause` (comma, colon), or `pause` (mid-phrase).
  - A label can be a little off, because Whisper's word placement is rough. If two dips look alike, compare `silence_sec` and `global_time` with the neighbouring lines, and tell the editor when you are unsure.
  - When the script puts A-Roll in the middle of a line, lock with `after_cut_id` (the id) instead of `after_segment_id`. Choose by the WORDS: the narration the A-Roll follows ends at `text_before`, the next begins at `text_after`. Never guess a time inside a line.
  - A line with no `internal_cuts` has no safe spot inside it. Lock after the whole line (`after_segment_id`) or before the next one.
  - `after_segment_id` always means after the **whole** line, even when the line has internal cuts.
- **Snapping:** on export every lock time is snapped to the nearest cut point (a time inside a line snaps to the nearest internal cut, not to a neighbouring line's edge), so A-Roll can never split a word. Moved locks are listed in `snapped_cuts`; if one moved more than ~1 s, you probably picked the wrong line: re-check it against the script.
- **Review decisions** (duplicate takes, false starts, wordless sounds) are the editor's, made in the Review tab. Dropped audio is already gone from the VO clips. Do not try to re-decide them.

<!-- guide:footage | before locking or exporting: reading the real files (lengths, formats, cuts that do not fit) -->
# Guide: Footage first. Read the files before you choose a path or a cut

Rainy reads the footage; you do not guess it. Before locking cards or exporting, call `get_footage_details` (and `get_masked_script_and_aroll`, whose every cue carries a `footage` block with the same facts).
- Per clip you get: `file_path`, `duration_seconds` (the file's REAL length), `fps`, `resolution`, `has_video` / `has_audio`, `is_vfr`, `cut_in_sec` / `cut_out_sec` (where the cut lands inside the file), `cut_fits`, and `issues`.
- **Never put a cut where `cut_fits` is false.** A cut past the end of the file is trimmed by Rainy on export (and listed in `footage_warnings`), but that is a mistake to fix with the editor, not a feature.
- **Report, do not hide:** `linked: false` (UNLINKED, no media), `readable: false` (missing or unreadable file, so its length is unknown), `is_vfr: true` (cuts can drift in Premiere), or any `problems` entry. Give the editor one short list (row, file, issue) before exporting.
- Only bind a path that `get_footage_details` shows as linked and readable. If the editor wants footage that is not linked, ask them to link it in Rainy.
- The XML declares each file's real length, so in Premiere the source monitor spans the whole file. The sequence is always 30 fps, 1920x1080, square pixels, progressive, 48 kHz (`sequence` in the replies). Do not override it unless the editor asks.

<!-- guide:timestamps | before reasoning about any timecode: the Auto-Conform switch and the editor's own edits -->
# Guide: Timestamps and the Auto-Conform switch

The editor's **Auto-Conform to SMPTE** setting decides which timestamp they see on cards, in the A-roll player and on the clipboard, and it also changes the XML. Check it before you reason about any time.
- `get_workspace_status` and `get_masked_script_and_aroll` both report `auto_conform_smpte` (true/false) and a `timestamp_note`.
- Every A-roll cue has `smpte_in` / `smpte_out` (what the editor sees), `script_in` / `script_out` (the time written in the script panel, which follows the editor's edits: after a card edit it holds the edited time, not the original) and `conformed` (true when `smpte_*` is a Premiere timecode for linked, probed footage).
- **One switch controls everything.** **ON:** `smpte_*` are Premiere timecodes, and the XML converts the script's times at the true frame rate (23.976 is 24000/1001) and adds the footage's container start offset. **OFF:** `smpte_*` are the script's own times exactly as written, and the XML uses them as-is (whole nominal frames, no correction, no offset).
- `in_frame` / `out_frame` are exactly what the XML will use under the current switch.
- **Whatever the editor typed or trimmed by hand is the truth.** It is already in these numbers: never "correct" a time they set, and never assume a card still carries the script's original time. Script and cards stay in sync: a time changed on a card (right-click Edit timestamp or the A-roll refiner) is written back into that line of the script panel, and a timestamp retyped in the script panel replaces the card's time. The newest edit wins and the other side follows, so the script panel is never the "original" to compare against. The editor's time always wins over Auto-Conform, In and Out independently: they set it while watching the real player, so it is already the exact moment. Auto-Conform only converts the writer's untouched numbers. See docs/timestamps.md.
- If the editor switches the setting between your export and your answer, fetch again: the numbers change with it.

<!-- guide:xml-export | exporting: tracks, links, sequence settings, what the reply reports -->
# Guide: Premiere Pro XML export (`trigger_xml_export`)

Before exporting: footage read (guide `footage`), cards locked (guide `assembly`).
- **Sequence:** always 30 fps (`timebase=30, ntsc=FALSE`, non-drop), 1920x1080, square pixels, progressive, 48 kHz stereo. Do not pass `fps` unless the editor explicitly asks for another rate. The reply's `sequence` shows exactly what was written.
- **Tracks:**
  - `V1`: A-Roll video clips.
  - `V2`: still photos from timeline cues (guide `cues`), only when there are some. A-Roll never moves to V2.
  - `A1`: VO clips butted together across all audio parts (silence deleted; older transcripts without waveform data fall back to continuous narration packs).
  - `A2`: native audio of each A-Roll clip.
- **Bi-directional video ↔ audio `<link>` elements:** every camera clip with video on `V1` and audio on `A2` carries matching `<sourcetrack>` and `<link>` elements. Rainy writes them; without them Premiere treats the clips as detached.
- **Markers:** clip markers are off by default (`include_clip_markers=false`) for a clean timeline. Sequence markers from your timeline cues (guide `cues`) are always written; they are the editor's to-do list.
- **Real file lengths:** every file entry carries the file's real length; a cut that ran past the end of its footage was trimmed and listed in `footage_warnings` (`footage_note` says so). Tell the editor which rows.
- **Check where each A-Roll landed:** `placements` lists, per A-Roll row, `heard_before` and `heard_after` (the words either side of the cut) and `cut_kind`. Compare each with the script: the A-Roll must sit between the narration the script puts before it and after it. A wrong one is readable here ("...the bubble." | "We then...") instead of being a number. `check_note` appears when a lock had to move more than 1 s to reach a real cut spot: re-lock those rows with `after_segment_id` or `after_cut_id`.
- **What the reply tells you:** `vo_clip_count`, `silence_deleted_sec`, `snapped_cuts` (locks moved onto real gaps), `footage_warnings`, `open_review_flags`, `review_note`. Mention `review_note` in one line; do not ask about open review flags.

<!-- guide:cues | timing a photo over the VO, or flagging what you are unsure about: stills on V2 and markers -->
# Guide: Timeline cues (stills on V2 and markers)

Cues are how you leave things for the editor ON the timeline. They are hints, never finished edits: the editor adjusts them in Premiere.

## The two kinds
- **still**: "a photo goes here". Use it when the script asks for a photo or still (an `@editor` note, a photo link) at a moment the narrator reaches. You only time it: pass `at_word`, `text` (what the photo is) and, if you know it, `duration_sec` (default 3 s). If you can say where the photo is, pass `file_path` (the file, or the link the script gives it) or the script's `row_index`; you never need to open or verify it. When the photo is linked on this computer, Rainy puts it on **V2** (A-Roll stays on V1). When it is not, Rainy writes a marker there instead ("AI: add still here" plus your text), so the spot is never lost.
- **marker**: you raise your hand. Use `marker_type: "unsure"` when you are not confident of a match, `"todo"` when the script asks for something you could not do or find, `"note"` for a short remark. Say what and why in `text`. One marker per issue; do not mark everything.

## The steps
1. `get_vo_words` (guide `vo-clips` explains the clocks). Each word is `[id, word, vo_time_sec]`. Use `start_id` / `end_id` (line ids, as in `get_vo_segments`) or `find` to read only part of the VO.
2. Find the word where the script's point lands (meaning, not exact words) and call `set_timeline_cues` with `add: [{kind, at_word, text, ...}]`. Pass the word's id: you never convert a time yourself.
3. Export with `trigger_xml_export`. Its reply lists `timeline_cues` (for each one: `placed` = `v2_still` or `marker`, and `timeline_sec`, the final sequence position after A-Roll was slipped in) and a one-line `cue_note`. Tell the editor in one line how many stills landed on V2 and which became markers because the photo is not linked.

## Rules
- Word times are approximate (a fraction of a second), so a still starts a hair early on purpose.
- Word times are for cues only. A-Roll cuts still come from `cut_points` / `internal_cuts` (measured from the waveform): never lock A-Roll on a word time.
- A word that was cut (deleted silence or a dropped take) cannot carry a cue: the call rejects it (`rejected`). Pick the next word the narrator does say.
- Cues use VO time, so they stay on their word when A-Roll is added, moved or removed. Export again after changing locks.
- A still stops where A-Roll begins, and a second still ends the first: V2 never overlaps. The reply's `note` says when a still came out shorter than asked.
- `set_timeline_cues` only touches your own cues. `clear: true` removes all of yours; `remove: ["cue-3"]` removes one.

<!-- guide:vo-audit | comparing what was spoken to the script -->
# Guide: Script vs. VO audit & ad-lib check

When the user wants to verify what was spoken against the written script without modifying the timeline:
1. Fetch paragraphs via `get_masked_script_and_aroll` and Whisper VO segments via `get_vo_segments` (guide `vo-clips` explains the clocks).
2. Compare spoken narration against script text.
3. Classify matches and surface findings to the editor:
   - `EXACT`: clean verbatim read.
   - `MODIFIED`: narrator rephrased words or shifted sentence order.
   - `ADLIB`: narrator added unscripted lead-ins or commentary.
   - `RETAKE_CUT`: stumbled takes or abandoned sentences.
   - `MISSING`: written script lines that the narrator skipped entirely.
4. Offer to push visual highlights into the Rainy script viewer with `apply_script_vo_highlight`.

<!-- guide:search | finding words, quotes, timecodes, A-Roll cues -->
# Guide: Project search & query

When the user asks to find a word, character quote, scene, or timecode:
- **VO audio search:** scan `get_vo_segments` for spoken words or phrases; return the matching segment id, in/out times, and source VO audio file.
- **Script text search:** scan `get_masked_script_and_aroll` for character dialogue (e.g. `Neil:`, `Officer:`) or narration lines; return the paragraph index `[P#]`.
- **A-Roll card search:** scan the cues for row numbers, timecodes, or footage filenames; return the card row, frame duration, and in/out (guide `timestamps` explains which form to quote).

**Adding editor notes for creative requests with no `@editor` tag:**
- Writers often ask for a graphic, shot, cut or text card in a line that has no `@editor` tag. Scan `get_masked_script_and_aroll` for those lines. Only add a note for a real production request (something the editor has to make or check), not for plain narration.
- Call `add_editor_notes` with `notes: [{block_id, text}]`: `block_id` is the paragraph's `[P#]` number, `text` is the request in short words close to the script's wording. One note per request.
- Do not add notes that the script already tags with `@editor`: those are already in the list.
- The reply lists `added` and `skipped` (a repeat is skipped, never duplicated). Tell the editor in one line how many notes were added, and which paragraphs.
- Notes never change the script. The editor can sort the list by "Script order" to see them in the order of the script.

<!-- guide:media-health | project status, unlinked footage, lock status -->
# Guide: Checklist & media health audit

When the user asks for project status or troubleshooting:
- Call `get_workspace_status`, then `get_footage_details`. Report unlinked footage, missing or unreadable files, variable frame rate, and cuts that do not fit (`problems`), as one short list: row, file, issue.
- Check lock status: which A-Roll rows are `LOCKED`, `NEEDS_REVIEW`, or `PENDING`.
- Flag potential timeline collisions, and report `open_review_flags` (VO review items the editor has not decided).
"""


_GUIDE_MARK = re.compile(r"^<!-- guide:([a-z0-9-]+) \| (.+?) -->[ \t]*$", re.M)


def split_instructions(text: str):
    """Splits instructions.md into (welcome, guides).

    The welcome is everything before the first `<!-- guide:topic | when to read it -->` marker: short on purpose, it is
    what AI apps show on connect (and some cut long text off). Each guide is the text up to the next marker, returned
    on demand by the get_guide tool. guides = {topic: {"when": str, "text": str}}."""
    text = text.replace("\r\n", "\n")
    marks = list(_GUIDE_MARK.finditer(text))
    if not marks:
        return text.strip() + "\n", {}
    welcome = text[: marks[0].start()].rstrip() + "\n"
    guides: Dict[str, Dict[str, str]] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        guides[m.group(1)] = {"when": m.group(2).strip(), "text": text[m.end():end].strip() + "\n"}
    return welcome, guides


def load_welcome() -> str:
    return split_instructions(load_instructions())[0]


def guide_reply(topic: str = "") -> Dict[str, Any]:
    """The get_guide answer: the list of guides, one guide, or (unknown topic) an error that lists the valid ones."""
    _, guides = split_instructions(load_instructions())
    listing = [{"topic": t, "read_it_when": g["when"]} for t, g in guides.items()]
    topic = (topic or "").strip().lower()
    if not topic:
        return {"guides": listing, "how": "Call get_guide again with a topic, and read it before starting that use case."}
    if topic not in guides:
        return {"error": f"Unknown guide topic '{topic}'.", "guides": listing}
    return {"topic": topic, "read_it_when": guides[topic]["when"], "guide": guides[topic]["text"]}


def load_instructions() -> str:
    """Loads the bundled SOP instructions markdown file shipped alongside this MCP server."""
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "instructions.md"),
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "instructions.md"),
    ]
    for inst_path in candidates:
        if os.path.isfile(inst_path):
            try:
                with open(inst_path, "r", encoding="utf-8") as f:
                    return f.read()
            except Exception:
                pass
    return _FALLBACK_INSTRUCTIONS


def _announce_client(pipe_name: str = PIPE_NAME):
    """Best effort: tell a running Rainy which AI app just connected (Settings > MCP).

    Runs in a background thread so a closed Rainy never slows the handshake down.
    Skipped inside an in-process Qt app (unit tests), where the pipe client needs the GUI thread.
    """
    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None and qt_core.QCoreApplication.instance() is not None:
        return
    import threading

    def _hello():
        try:
            _send_pipe_ipc_request(HELLO_ACTION, {}, pipe_name=pipe_name, timeout_ms=1500)
        except Exception:
            pass

    threading.Thread(target=_hello, name="knot-mcp-hello", daemon=True).start()


def handle_mcp_request(req: Dict[str, Any], pipe_name: str = PIPE_NAME) -> Optional[Dict[str, Any]]:
    method = req.get("method", "")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        info = params.get("clientInfo")
        if isinstance(info, dict):
            _CLIENT_INFO.clear()
            _CLIENT_INFO.update({"name": str(info.get("name") or ""), "version": str(info.get("version") or "")})
        instructions_text = load_welcome()      # the short overview; the rules come from get_guide
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {
                    "tools": {},
                    "resources": {},
                    "prompts": {},
                },
                "serverInfo": {
                    "name": "knot-native-mcp",
                    "version": "1.0.0",
                },
                "instructions": instructions_text,
            },
        }

    if method.startswith("notifications/"):
        if method == "notifications/initialized":
            _announce_client(pipe_name)
        return None

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": "knot://instructions/vo-assembly",
                        "name": "Rainy VO & A-Roll Assembly SOP",
                        "description": "Standard operating procedure for voiceover alignment, ad-lib detection, and timeline assembly in Rainy.",
                        "mimeType": "text/markdown",
                    }
                ]
            },
        }

    if method == "resources/read":
        uri = params.get("uri", "")
        if uri == "knot://instructions/vo-assembly":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "text/markdown",
                            "text": load_instructions(),
                        }
                    ]
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": f"Resource not found: {uri}"},
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": MCP_TOOLS},
        }

    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        if tool_name == "get_guide":            # answered by the server itself: no running Rainy window needed
            reply = guide_reply(str(tool_args.get("topic") or ""))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(reply, indent=2, ensure_ascii=False)}],
                    "isError": "error" in reply,
                },
            }
        ipc_resp = _send_pipe_ipc_request(tool_name, tool_args, pipe_name=pipe_name)
        is_err = not ipc_resp.get("ok", False)
        result_payload = ipc_resp.get("result") if not is_err else {"error": ipc_resp.get("error")}
        if not is_err and tool_name == "get_workspace_status" and isinstance(result_payload, dict):
            result_payload = dict(result_payload)
            result_payload["sop_instructions"] = load_welcome()
            result_payload["guides_hint"] = "Call get_guide with a topic before starting a use case (assembly, footage, vo-clips, timestamps, xml-export, vo-audit, search, media-health)."
        text_out = json.dumps(result_payload, indent=2, ensure_ascii=False)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text_out}],
                "isError": is_err,
            },
        }

    if req_id is not None:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    return None


def run_stdio_mcp_server():
    """Main loop for JSON-RPC 2.0 over stdin/stdout."""
    # MCP stdio is UTF-8. On Windows a piped stdout otherwise uses the console code page
    # (cp1252), and the first emoji in the SOP would crash `initialize`.
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    for line in sys.stdin:
        line_str = line.strip()
        if not line_str:
            continue
        req = None
        try:
            req = json.loads(line_str)
            resp = handle_mcp_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as e:
            parsed = isinstance(req, dict)
            err_resp = {
                "jsonrpc": "2.0",
                "id": req.get("id") if parsed else None,
                "error": {"code": -32603 if parsed else -32700,
                          "message": f"{'Internal error' if parsed else 'Parse error'}: {e}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_mcp_server()
