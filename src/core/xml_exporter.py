import os
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Optional, Dict, List, Any
from .models import DocumentState, ScriptItem
from .parser import normalize_link
from .timecode_engine import analyze_framerate, parse_timestamp_seconds, seconds_to_frames, xml_source_seconds
from .database import db
from . import footage_info, item_times

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".aif", ".aiff"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tiff", ".webp"}


def parse_timecode_to_frames(tc_str: str, fps: float = 23.976) -> int:
    """Parses timecode HH:MM:SS:FF or MM:SS to total frames at specified fps."""
    if not tc_str:
        return 0
    clean = str(tc_str).replace(";", ":").strip()
    parts = clean.split(":")
    nominal = round(fps)
    try:
        if len(parts) == 4:
            h, m, s, f = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
            return ((h * 3600) + (m * 60) + s) * nominal + f
        elif len(parts) == 3:
            m, s, f = int(parts[0]), int(parts[1]), int(parts[2])
            return ((m * 60) + s) * nominal + f
        elif len(parts) == 2:
            m = int(parts[0])
            s = float(parts[1])
            return int(round((m * 60.0 + s) * fps))
        else:
            return int(round(float(parts[0]) * fps))
    except Exception:
        return 0


def item_source_frames(item, linked_map: Dict[str, str], exact_fps: float, nominal_base: int, conform_on: bool):
    """(in_frame, out_frame) of an A-roll clip in the media file, for the FCP XML.

    ONE switch decides everything (Auto-conform):
      OFF  the writer's numbers are used exactly as written: 20:52 means timecode 00:20:52:00, counted in whole
           nominal frames (24 per "second" at 23.976). Nothing is corrected, nothing is added.
      ON   the numbers are treated as real seconds: converted at the TRUE frame rate (23.976 is 24000/1001, which
           is 1.25 s earlier than the raw count at 20:52) and the file's container start offset is added.
    """
    r = item_times.resolve_item(item, linked_map, conform_on=conform_on)
    info = item_times.conform_info_for_item(item, linked_map)

    def _frame(sec: float) -> int:
        if not conform_on:
            return int(round(max(0.0, sec) * nominal_base))
        return seconds_to_frames(xml_source_seconds(sec, info, True), exact_fps, nominal_base)

    in_frame = _frame(r.in_sec)
    if item.end_timecode and not item.is_single:
        out_frame = _frame(r.out_sec)
    else:
        out_frame = in_frame + nominal_base * 2
    return in_frame, out_frame


def cue_footage_summary(item, linked_map: Dict[str, str], exact_fps: float, nominal_base: int,
                        in_frame: int, out_frame: int, details_cache: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """What the AI needs to know about the footage behind one A-roll cue, and whether the cut fits inside it."""
    path = ""
    for lk in (item.links or []):
        cand = linked_map.get(normalize_link(lk)) or linked_map.get(lk)
        if cand:
            path = cand
            break
    key = os.path.normpath(path) if path else ""
    if details_cache is not None and key in details_cache:
        d = details_cache[key]
    else:
        d = footage_info.footage_details(path)
        if details_cache is not None:
            details_cache[key] = d
    issues = list(d["issues"])
    real = footage_info.duration_in_frames(d, exact_fps)
    fit = footage_info.fit_cut(in_frame, out_frame, real)
    if fit:
        issues.append(footage_info.describe_fit(fit, nominal_base))
    return {
        "file_path": path,
        "file_name": d["name"] or "UNLINKED",
        "linked": bool(path),
        "readable": bool(d["probed"]),
        "duration_seconds": round(d["duration_seconds"], 3),
        "fps": d["fps"],
        "resolution": f'{d["width"]}x{d["height"]}' if d["width"] else "",
        "has_video": d["has_video"],
        "has_audio": d["has_audio"],
        "is_vfr": d["is_vfr"],
        "start_offset_sec": d["start_offset_sec"],
        "cut_fits": fit is None and bool(path) and bool(d["probed"]),
        "issues": issues,
    }


def footage_report(doc_state: DocumentState, linked_footage: Optional[Dict[str, str]] = None,
                   fps: Optional[float] = None) -> Dict[str, Any]:
    """The footage behind every A-roll cue, read from the files themselves (the `get_footage_details` MCP tool).
    The AI reads this BEFORE it locks anything or exports: real lengths, formats, and every cue that doesn't fit."""
    fps = default_sequence_fps() if fps is None else fps
    exact_fps, nominal_base, _, _ = analyze_framerate(fps)
    conform_on = item_times.conform_is_on()
    linked_map = linked_footage or {}
    cache: Dict[str, Dict[str, Any]] = {}
    clips: List[Dict[str, Any]] = []
    problems: List[Dict[str, Any]] = []
    for item in doc_state.active_items():
        if getattr(item, "is_single", False) or not item.end_timecode:
            continue
        in_f, out_f = item_source_frames(item, linked_map, exact_fps, nominal_base, conform_on)
        info = cue_footage_summary(item, linked_map, exact_fps, nominal_base, in_f, out_f, cache)
        rate = footage_info._exact_rate(exact_fps)
        clip = {"row_index": item.row_index, "item_id": item.id, "in_frame": in_f, "out_frame": out_f,
                "cut_in_sec": round(in_f / rate, 3), "cut_out_sec": round(out_f / rate, 3), **info}
        clips.append(clip)
        for issue in info["issues"]:
            problems.append({"row_index": item.row_index, "file": info["file_name"], "issue": issue})
    return {
        "sequence": footage_info.sequence_settings(fps),
        "auto_conform_smpte": conform_on,
        "clip_count": len(clips),
        "linked_count": sum(1 for c in clips if c["linked"]),
        "problem_count": len(problems),
        "problems": problems,
        "clips": clips,
        "note": (
            "Read this before locking cards or exporting. cut_in_sec/cut_out_sec are where Rainy will cut inside each "
            "file (in_frame/out_frame at the sequence rate); duration_seconds is the file's real length. A clip whose "
            "cut_fits is false must be fixed or reported to the editor, never exported silently."
        ),
    }


def _is_excluded_cut(doc_state: DocumentState, path: str, in_frame: int, out_frame: int,
                     linked_map: Dict[str, str], exact_fps: float, nominal_base: int) -> bool:
    """Whether a cut that names no card is really a card the editor marked "Don't use as A-roll": same file,
    overlapping frames, and no card still in use covers it."""
    def covers(item) -> bool:
        if getattr(item, "is_single", False) or not item.end_timecode:
            return False
        files = (linked_map.get(normalize_link(lk)) or linked_map.get(lk) for lk in (item.links or []))
        matched = next((f for f in files if f), None)
        if not matched or os.path.normcase(os.path.normpath(matched)) != os.path.normcase(os.path.normpath(path)):
            return False
        a, b = item_source_frames(item, linked_map, exact_fps, nominal_base, item_times.conform_is_on())
        return a < out_frame and in_frame < b

    if not path:
        return False
    return (any(it.excluded and covers(it) for it in doc_state.items)
            and not any(covers(it) for it in doc_state.active_items()))


def default_sequence_fps() -> float:
    """The sequence frame rate when nobody asked for one: 30 fps, unless the editor chose another in Preferences."""
    try:
        fps = float(db.get_setting("timeline_framerate", str(footage_info.SEQUENCE_FPS)))
        return fps if fps > 0 else footage_info.SEQUENCE_FPS
    except (TypeError, ValueError):
        return footage_info.SEQUENCE_FPS


def _fit_to_footage(report: Optional[Dict[str, Any]], row_index, f_info: Optional[Dict[str, Any]],
                    in_frame: int, out_frame: int, nominal_base: int) -> int:
    """Trims `out_frame` to the end of the real footage and records a warning in report["footage_warnings"].
    Returns the (possibly trimmed) out frame. Unknown length: nothing to check, nothing changed."""
    if not f_info:
        return out_frame
    fit = footage_info.fit_cut(in_frame, out_frame, int(f_info.get("real_frames") or 0))
    if fit is None:
        return out_frame
    if report is not None:
        report.setdefault("footage_warnings", []).append({
            "row_index": row_index,
            "file": f_info.get("name", ""),
            "issue": footage_info.describe_fit(fit, nominal_base),
        })
    return fit["out_frame"]


def _sequence_head(seq: ET.Element, name: str, nominal_base: int, ntsc_str: str):
    """Writes the sequence's name, frame rate, start timecode, frame size, pixel aspect, field order and audio format.
    Returns the <video> and <audio> elements so the caller can add its tracks.

    This is Premiere's 'Sequence Settings' dialog in XML: 1920x1080, square pixels, no fields (progressive), 48 kHz
    stereo, and non-drop timecode (drop frame only for NTSC 29.97/59.94). Leaving any of it out makes Premiere guess.
    """
    ET.SubElement(seq, "name").text = name
    rate_el = ET.SubElement(seq, "rate")
    ET.SubElement(rate_el, "timebase").text = str(nominal_base)
    ET.SubElement(rate_el, "ntsc").text = ntsc_str

    tc = ET.SubElement(seq, "timecode")
    tc_rate = ET.SubElement(tc, "rate")
    ET.SubElement(tc_rate, "timebase").text = str(nominal_base)
    ET.SubElement(tc_rate, "ntsc").text = ntsc_str
    ET.SubElement(tc, "string").text = "00:00:00:00"
    ET.SubElement(tc, "frame").text = "0"
    ET.SubElement(tc, "displayformat").text = "DF" if (ntsc_str == "TRUE" and nominal_base in (30, 60)) else "NDF"

    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    v_format = ET.SubElement(video, "format")
    sc = ET.SubElement(v_format, "samplecharacteristics")
    v_rate = ET.SubElement(sc, "rate")
    ET.SubElement(v_rate, "timebase").text = str(nominal_base)
    ET.SubElement(v_rate, "ntsc").text = ntsc_str
    ET.SubElement(sc, "width").text = str(footage_info.SEQUENCE_WIDTH)
    ET.SubElement(sc, "height").text = str(footage_info.SEQUENCE_HEIGHT)
    ET.SubElement(sc, "anamorphic").text = "FALSE"
    ET.SubElement(sc, "pixelaspectratio").text = "square"
    ET.SubElement(sc, "fielddominance").text = "none"
    ET.SubElement(sc, "colordepth").text = "24"

    audio = ET.SubElement(media, "audio")
    ET.SubElement(audio, "numOutputChannels").text = "2"
    a_format = ET.SubElement(audio, "format")
    a_sc = ET.SubElement(a_format, "samplecharacteristics")
    ET.SubElement(a_sc, "depth").text = "16"
    ET.SubElement(a_sc, "samplerate").text = str(footage_info.SEQUENCE_AUDIO_RATE)
    return video, audio


def project_title(doc_state: DocumentState) -> str:
    """The script's name without its extension: what the sequence and the default .xml file are called."""
    name = (getattr(doc_state, "name", "") or "").strip()
    stem, ext = os.path.splitext(name)
    if ext.lower() in (".docx", ".doc", ".txt", ".md") and stem.strip():
        name = stem.strip()
    return name or "Rainy Timeline"


BIN_NAMES = ("A-Roll", "VO", "Stills")


def with_project_bins(xml_content: str, title: str) -> str:
    """Wraps a generated sequence in an FCP7 <project> whose media is sorted into bins, so Premiere imports the files
    into A-Roll / VO / Stills instead of loose. Each file is defined once, on its bin's master clip; the sequence's
    clips only reference it by id."""
    root = ET.fromstring(xml_content.encode("utf-8"))
    seq = root.find("sequence")
    if seq is None:
        return xml_content

    definitions: Dict[str, ET.Element] = {}
    bin_of: Dict[str, str] = {}
    master_of: Dict[str, str] = {}
    for clipitem in seq.iter("clipitem"):
        f_el = clipitem.find("file")
        if f_el is None:
            continue
        fid = f_el.get("id")
        if len(f_el) and fid not in definitions:
            definitions[fid] = ET.fromstring(ET.tostring(f_el))
            ext = os.path.splitext(f_el.findtext("name", ""))[1].lower()
            if ext in IMAGE_EXTS:
                bin_of[fid] = "Stills"
            elif clipitem.get("id", "").startswith("vo-clipitem"):
                bin_of[fid] = "VO"
            else:
                bin_of[fid] = "A-Roll"
            master_of[fid] = f"masterclip-{len(definitions)}"
        for child in list(f_el):
            f_el.remove(child)
        f_el.text = None
        if fid in master_of:
            mc = ET.Element("masterclipid")
            mc.text = master_of[fid]
            clipitem.insert(list(clipitem).index(f_el), mc)

    project = ET.Element("project")
    ET.SubElement(project, "name").text = title
    children = ET.SubElement(project, "children")
    for bin_name in BIN_NAMES:
        fids = [fid for fid in definitions if bin_of[fid] == bin_name]
        if not fids:
            continue
        bin_el = ET.SubElement(children, "bin")
        ET.SubElement(bin_el, "name").text = bin_name
        bin_children = ET.SubElement(bin_el, "children")
        for fid in fids:
            definition = definitions[fid]
            mid = master_of[fid]
            clip = ET.SubElement(bin_children, "clip", id=mid)
            ET.SubElement(clip, "masterclipid").text = mid
            ET.SubElement(clip, "ismasterclip").text = "TRUE"
            ET.SubElement(clip, "name").text = definition.findtext("name", "")
            ET.SubElement(clip, "duration").text = definition.findtext("duration", "0")
            clip.append(ET.fromstring(ET.tostring(definition.find("rate"))))
            media = ET.SubElement(clip, "media")
            first = True
            for kind in ("video", "audio"):
                if definition.find(f"media/{kind}") is None:
                    continue
                track = ET.SubElement(ET.SubElement(media, kind), "track")
                item = ET.SubElement(track, "clipitem", id=f"{mid}-{kind}")
                ET.SubElement(item, "masterclipid").text = mid
                ET.SubElement(item, "name").text = definition.findtext("name", "")
                if first:
                    item.append(definition)
                    first = False
                else:
                    ET.SubElement(item, "file", id=fid)
                src = ET.SubElement(item, "sourcetrack")
                ET.SubElement(src, "mediatype").text = kind
                ET.SubElement(src, "trackindex").text = "1"

    root.remove(seq)
    children.append(seq)
    root.append(project)
    xml_str = ET.tostring(root, encoding="utf-8").decode("utf-8")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n{xml_str}'


def _format_file_url(local_path: str) -> str:
    clean_p = os.path.abspath(local_path).replace("\\", "/")
    if not clean_p.startswith("/"):
        clean_p = "/" + clean_p
    encoded_p = urllib.parse.quote(clean_p, safe="/:")
    return f"file://localhost{encoded_p}"


def generate_fcp_xml(
    doc_state: DocumentState,
    footage_folder: str = "",
    fps: float = footage_info.SEQUENCE_FPS,
    linked_footage: Optional[Dict[str, str]] = None,
    include_clip_markers: bool = False,
    report: Optional[Dict[str, Any]] = None,
) -> str:
    """Generates Final Cut Pro 7 XML (xmeml v4) compatible with Adobe Premiere Pro import.
    
    Creates a timeline sequence with clipitems corresponding to the parsed script items,
    along with dialogue markers and metadata annotations.
    """
    linked_map = linked_footage or {}
    conform_on = item_times.conform_is_on()
    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence")
    
    exact_fps, nominal_base, _, _ = analyze_framerate(fps)
    is_ntsc = abs(exact_fps - 23.976) < 0.01 or abs(exact_fps - 29.97) < 0.01 or abs(exact_fps - 59.94) < 0.01
    ntsc_str = "TRUE" if is_ntsc else "FALSE"

    # Sequence settings: always spelled out in full (frame size, square pixels, progressive, timecode, audio) so
    # Premiere never falls back to its own guesses when the XML is imported.
    video, audio = _sequence_head(seq, project_title(doc_state), nominal_base, ntsc_str)
    v_track = ET.SubElement(video, "track")
    a_track = ET.SubElement(audio, "track")

    AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".aif", ".aiff"}
    IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tiff", ".webp"}

    # Pre-scan matched files to establish safe duration metadata
    files_meta: Dict[str, Dict[str, Any]] = {}
    file_id_counter = 1

    for item in doc_state.active_items():
        # Skip single-point timestamps / stray dialogue times without an in-and-out range
        if getattr(item, "is_single", False) or not item.end_timecode:
            continue

        s_frame, e_frame = item_source_frames(item, linked_map, exact_fps, nominal_base, conform_on)
        if e_frame <= s_frame:
            e_frame = s_frame + nominal_base * 2

        matched = None
        for lk in (item.links or []):
            norm_lk = normalize_link(lk)
            cand = linked_map.get(norm_lk) or linked_map.get(lk)
            if cand:
                matched = cand
                break
        if matched:
            norm_p = os.path.normpath(matched)
            ext = os.path.splitext(matched)[1].lower()
            is_pure_audio = ext in AUDIO_EXTS
            
            details = footage_info.footage_details(matched)
            probed = bool(details["probed"])
            has_v = bool(details["has_video"]) if probed else (not is_pure_audio)
            has_a = bool(details["has_audio"]) if probed else is_pure_audio
            v_width = details["width"] or footage_info.SEQUENCE_WIDTH
            v_height = details["height"] or footage_info.SEQUENCE_HEIGHT
            a_channels = details["audio_channels"] or 2
            a_sr = details["sample_rate"] or footage_info.SEQUENCE_AUDIO_RATE

            # The file's REAL length, so Premiere's source monitor spans the whole file. Only a file that can't be
            # read falls back to "just past the last cut" (there is nothing better to say about it).
            real_frames = footage_info.duration_in_frames(details, exact_fps)
            needed_dur = max(e_frame, 1)
            if norm_p not in files_meta:
                files_meta[norm_p] = {
                    "id": f"file-{file_id_counter}",
                    "name": os.path.basename(matched),
                    "pathurl": _format_file_url(matched),
                    "duration": real_frames or needed_dur,
                    "real_frames": real_frames,
                    "is_pure_audio": is_pure_audio,
                    "has_video": has_v,
                    "has_audio": has_a,
                    "width": v_width,
                    "height": v_height,
                    "channels": a_channels,
                    "sample_rate": a_sr,
                }
                file_id_counter += 1
            elif not real_frames and needed_dur > files_meta[norm_p]["duration"]:
                files_meta[norm_p]["duration"] = needed_dur

    seen_file_ids = set()

    def _attach_file_element(parent_el: ET.Element, f_info: Dict[str, Any]):
        fid = f_info["id"]
        f_el = ET.SubElement(parent_el, "file", id=fid)
        if fid not in seen_file_ids:
            seen_file_ids.add(fid)
            ET.SubElement(f_el, "name").text = f_info["name"]
            ET.SubElement(f_el, "pathurl").text = f_info["pathurl"]
            f_rate = ET.SubElement(f_el, "rate")
            ET.SubElement(f_rate, "timebase").text = str(nominal_base)
            ET.SubElement(f_rate, "ntsc").text = ntsc_str
            ET.SubElement(f_el, "duration").text = str(f_info["duration"])
            m_el = ET.SubElement(f_el, "media")
            if f_info.get("has_video", True):
                vm = ET.SubElement(m_el, "video")
                vm_sc = ET.SubElement(vm, "samplecharacteristics")
                ET.SubElement(vm_sc, "width").text = str(f_info.get("width", 1920))
                ET.SubElement(vm_sc, "height").text = str(f_info.get("height", 1080))
            if f_info.get("has_audio", False):
                am = ET.SubElement(m_el, "audio")
                am_sc = ET.SubElement(am, "samplecharacteristics")
                ET.SubElement(am_sc, "depth").text = "16"
                ET.SubElement(am_sc, "samplerate").text = str(f_info.get("sample_rate", 48000))
                ET.SubElement(am, "channelcount").text = str(f_info.get("channels", 2))
    
    curr_track_frame = 0
    clip_counter = 0
    for item in doc_state.active_items():
        # Rule: Only export genuine media cuts with valid IN and OUT ranges
        if getattr(item, "is_single", False) or not item.end_timecode:
            continue

        clip_counter += 1
        start_frame, end_frame = item_source_frames(item, linked_map, exact_fps, nominal_base, conform_on)

        local_matched = None
        for lk in (item.links or []):
            norm_lk = normalize_link(lk)
            cand = linked_map.get(norm_lk) or linked_map.get(lk)
            if cand:
                local_matched = cand
                break

        f_info = files_meta.get(os.path.normpath(local_matched)) if local_matched else None
        is_pure_audio = f_info["is_pure_audio"] if f_info else False

        # A cut can't run past the end of the real file: trim it to the last real frame and say so
        end_frame = _fit_to_footage(report, item.row_index, f_info, start_frame, end_frame, nominal_base)

        # Guard against zero duration: out must strictly exceed in
        if end_frame <= start_frame:
            duration_frames = nominal_base * 2
            end_frame = start_frame + duration_frames
        else:
            duration_frames = end_frame - start_frame

        clip_start = curr_track_frame
        clip_end = curr_track_frame + duration_frames
        curr_track_frame = clip_end

        clip_id = f"clipitem-{clip_counter}"
        clip_name = f"[{'DONE' if item.is_checked else 'AROL'}] {item.text[:30]}".strip()

        if is_pure_audio:
            # Place audio assets on audio track
            a_item = ET.SubElement(a_track, "clipitem", id=clip_id)
            ET.SubElement(a_item, "name").text = clip_name
            ET.SubElement(a_item, "duration").text = str(duration_frames)
            c_rate = ET.SubElement(a_item, "rate")
            ET.SubElement(c_rate, "timebase").text = str(nominal_base)
            ET.SubElement(c_rate, "ntsc").text = ntsc_str
            ET.SubElement(a_item, "start").text = str(clip_start)
            ET.SubElement(a_item, "end").text = str(clip_end)
            ET.SubElement(a_item, "in").text = str(start_frame)
            ET.SubElement(a_item, "out").text = str(end_frame)
            if f_info:
                _attach_file_element(a_item, f_info)

            # Dialogue marker (disabled by default to avoid timeline clutter)
            if include_clip_markers:
                marker = ET.SubElement(a_item, "marker")
                m_comment = ET.SubElement(marker, "comment")
                m_comment.text = f"{item.text}\nLinks: {', '.join(item.links) if item.links else 'None'}"
                if local_matched:
                    m_comment.text += f"\nLocal Footage: {local_matched}"
                ET.SubElement(marker, "in").text = str(start_frame)
                ET.SubElement(marker, "out").text = str(end_frame)
        else:
            # Place video assets on video track
            clipitem = ET.SubElement(v_track, "clipitem", id=clip_id)
            c_name = ET.SubElement(clipitem, "name")
            c_name.text = clip_name
            
            c_duration = ET.SubElement(clipitem, "duration")
            c_duration.text = str(duration_frames)
            
            c_rate = ET.SubElement(clipitem, "rate")
            c_tb = ET.SubElement(c_rate, "timebase")
            c_tb.text = str(nominal_base)
            c_ntsc = ET.SubElement(c_rate, "ntsc")
            c_ntsc.text = ntsc_str
            
            c_start = ET.SubElement(clipitem, "start")
            c_start.text = str(clip_start)
            
            c_end = ET.SubElement(clipitem, "end")
            c_end.text = str(clip_end)
            
            c_in = ET.SubElement(clipitem, "in")
            c_in.text = str(start_frame)
            
            c_out = ET.SubElement(clipitem, "out")
            c_out.text = str(end_frame)
            
            if f_info:
                _attach_file_element(clipitem, f_info)

            # Dialogue marker (disabled by default to avoid timeline clutter)
            if include_clip_markers:
                marker = ET.SubElement(clipitem, "marker")
                m_comment = ET.SubElement(marker, "comment")
                m_comment.text = f"{item.text}\nLinks: {', '.join(item.links) if item.links else 'None'}"
                if local_matched:
                    m_comment.text += f"\nLocal Footage: {local_matched}"
                m_in = ET.SubElement(marker, "in")
                m_in.text = str(start_frame)
                m_out = ET.SubElement(marker, "out")
                m_out.text = str(end_frame)

            # Corresponding audio on A1 track if media is linked AND file actually has audio
            if f_info and f_info.get("has_audio"):
                a_item = ET.SubElement(a_track, "clipitem", id=f"{clip_id}-a1")
                ET.SubElement(a_item, "name").text = f"{clip_name} (Audio)"
                ET.SubElement(a_item, "duration").text = str(duration_frames)
                ac_rate = ET.SubElement(a_item, "rate")
                ET.SubElement(ac_rate, "timebase").text = str(nominal_base)
                ET.SubElement(ac_rate, "ntsc").text = ntsc_str
                ET.SubElement(a_item, "start").text = str(clip_start)
                ET.SubElement(a_item, "end").text = str(clip_end)
                ET.SubElement(a_item, "in").text = str(start_frame)
                ET.SubElement(a_item, "out").text = str(end_frame)
                _attach_file_element(a_item, f_info)

    # Sequence duration
    seq_dur = ET.SubElement(seq, "duration")
    seq_dur.text = str(curr_track_frame)
    
    xml_str = ET.tostring(xmeml, encoding="utf-8")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n{xml_str.decode("utf-8")}'


def export_fcp_xml_file(
    file_path: str,
    doc_state: DocumentState,
    footage_folder: str = "",
    linked_footage: Optional[Dict[str, str]] = None,
    fps: Optional[float] = None,
    include_clip_markers: bool = False,
    report: Optional[Dict[str, Any]] = None,
) -> None:
    """Exports DocumentState to Premiere Pro FCP XML file with local footage links."""
    if fps is None:
        fps = default_sequence_fps()

    xml_content = generate_fcp_xml(
        doc_state,
        footage_folder=footage_folder,
        fps=fps,
        linked_footage=linked_footage,
        include_clip_markers=include_clip_markers,
        report=report,
    )
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(with_project_bins(xml_content, project_title(doc_state)))


def build_default_assembly_segments_from_locks(
    doc_state: DocumentState,
    fps: float = footage_info.SEQUENCE_FPS,
    linked_footage: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """
    Constructs a linear list of NARRATION_PACK and AROLL_CLIP segments from the
    VO locks stored on doc_state.items and doc_state.vo_segments, accurately conforming
    and slicing narration across multi-part VO files.

    With a waveform-snapped transcript (version 2) the narration is the VO clips, butted
    together (all silence deleted), and each lock's cut/resume time is snapped onto a
    real gap or breath point so A-roll never splits a word. Older transcripts keep the
    continuous narration ranges.
    """
    linked_map = linked_footage or {}
    exact_fps, nominal_base, _, _ = analyze_framerate(fps)

    from .vo_assembly import cut_distance, load_cut_model, narration_clips, snap_cut, snap_resume
    from .vo_engine import get_vo_manifest, slice_narration_pack_across_parts
    model = load_cut_model(doc_state)
    vo_manifest = get_vo_manifest(doc_state)
    files_manifest = vo_manifest.get("files", [])
    vo_total_sec = float(vo_manifest.get("total_duration_sec", 0.0))

    if vo_total_sec <= 0.0 and getattr(doc_state, "vo_segments", None):
        try:
            vo_total_sec = max(float(s.get("global_out", s.get("end", 0.0))) for s in doc_state.vo_segments)
        except Exception:
            vo_total_sec = 0.0

    locked_items = [
        it for it in doc_state.active_items()
        if getattr(it, "vo_cut_after_sec", None) is not None
    ]
    locked_items.sort(key=lambda x: float(x.vo_cut_after_sec or 0.0))

    segments: List[Dict[str, Any]] = []
    cursor_sec = 0.0
    seg_idx = 1

    def _narration(a: float, b: float, **meta) -> List[Dict[str, Any]]:
        if model is not None:
            return narration_clips(model, a, b, **meta)
        return slice_narration_pack_across_parts(a, b, files_manifest=files_manifest, **meta)

    for item in locked_items:
        requested_cut = float(item.vo_cut_after_sec or cursor_sec)
        cut_kind = ""
        cut_shift = 0.0
        if model is not None:
            # Consecutive cards in one gap snap to the same spot and play back to back.
            spot = snap_cut(requested_cut, model.points)
            cut_kind = spot["kind"]
            cut_shift = cut_distance(requested_cut, spot)
            cut_sec = max(cursor_sec, spot["cut_after_sec"])
            snapped_resume = max(cut_sec, spot["resume_sec"])
        else:
            cut_sec = max(cursor_sec, requested_cut)
            snapped_resume = cut_sec
        if cut_sec - cursor_sec > 0.04:
            pack_slices = _narration(
                cursor_sec,
                cut_sec,
                has_adlib=bool(getattr(item, "vo_has_adlib", False)),
                adlib_note=getattr(item, "vo_adlib_note", ""),
                lead_in_text=getattr(item, "vo_lead_in_text", ""),
            )
            for ps in pack_slices:
                ps["index"] = seg_idx
                segments.append(ps)
                seg_idx += 1

        in_frame, out_frame = item_source_frames(item, linked_map, exact_fps, nominal_base, item_times.conform_is_on())
        dur_frames = max(nominal_base, out_frame - in_frame)

        local_matched = ""
        for lk in (item.links or []):
            norm_lk = normalize_link(lk)
            cand = linked_map.get(norm_lk) or linked_map.get(lk)
            if cand:
                local_matched = cand
                break

        segments.append({
            "index": seg_idx,
            "type": "AROLL_CLIP",
            "script_item_id": item.id,
            "row_index": item.row_index,
            "meta": item.meta,
            "text": item.text,
            "smpte_in": item.start_timecode,
            "smpte_out": item.end_timecode or item.start_timecode,
            "in_frame": in_frame,
            "out_frame": out_frame,
            "duration_frames": dur_frames,
            "matched_footage_path": local_matched,
            "vo_cut_requested_sec": round(requested_cut, 3),
            "vo_cut_sec": round(cut_sec, 3),
            "vo_cut_kind": cut_kind,
            "vo_cut_shift_sec": round(cut_shift, 3),
        })
        seg_idx += 1

        resume_sec = getattr(item, "vo_resume_sec", None)
        if model is not None:
            # A resume past the gap means the AI skips VO there (e.g. a retake): snap it too.
            if resume_sec is not None and float(resume_sec) > snapped_resume + 0.05:
                cursor_sec = snap_resume(float(resume_sec), model.points, snapped_resume)
            else:
                cursor_sec = snapped_resume
            segments[-1]["vo_resume_sec"] = round(cursor_sec, 3)
        else:
            cursor_sec = float(resume_sec) if (resume_sec is not None and float(resume_sec) >= cut_sec) else cut_sec

    if model is not None:
        vo_total_sec = max(vo_total_sec, model.total_sec)
    if vo_total_sec > cursor_sec + 0.05:
        pack_slices = _narration(
            cursor_sec,
            vo_total_sec,
            has_adlib=False,
            adlib_note="",
            lead_in_text="Outro Narration",
        )
        for ps in pack_slices:
            ps["index"] = seg_idx
            segments.append(ps)
            seg_idx += 1

    return segments


def generate_assembled_fcp_xml(
    doc_state: DocumentState,
    vo_file_path: str = "",
    assembly_segments: Optional[List[Dict[str, Any]]] = None,
    linked_footage: Optional[Dict[str, str]] = None,
    fps: float = footage_info.SEQUENCE_FPS,
    include_clip_markers: bool = False,
    report: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Generates a Multi-Track Final Cut Pro 7 XML (xmeml v4) rough-cut assembly for Premiere Pro:
      - V1 (Video Track 1): Bound A-Roll Video Clips at rippled timeline positions.
      - A1 (Audio Track 1): Contiguous Voiceover Narration Packs (sliced around A-Roll cuts across multi-part VO).
      - A2 (Audio Track 2): Native A-Roll Audio Clips aligned beneath V1 A-Roll Video.
      - V2 (only when timeline cues exist): still photos the AI timed over the VO (core/vo_cues.py). Sequence markers
        carry the AI's other cues, and any still whose photo is not linked.
    """
    linked_map = linked_footage or {}
    vo_path = vo_file_path or getattr(doc_state, "vo_file_path", "")
    exact_fps, nominal_base, _, _ = analyze_framerate(fps)
    is_ntsc = abs(exact_fps - 23.976) < 0.01 or abs(exact_fps - 29.97) < 0.01 or abs(exact_fps - 59.94) < 0.01
    ntsc_str = "TRUE" if is_ntsc else "FALSE"

    from .vo_assembly import clip_frames, expand_narration_pack, load_cut_model
    from .vo_engine import get_vo_manifest, slice_narration_pack_across_parts
    vo_manifest = get_vo_manifest(doc_state)
    files_manifest = vo_manifest.get("files", [])
    cut_model = load_cut_model(doc_state)

    raw_segments = assembly_segments
    if not raw_segments:
        raw_segments = getattr(doc_state, "timeline_assembly", None) or build_default_assembly_segments_from_locks(
            doc_state, fps=exact_fps, linked_footage=linked_map
        )

    # Normalize narration segments so any multi-part audio is cleanly sliced and bound
    segments: List[Dict[str, Any]] = []
    seg_idx = 1
    for seg in (raw_segments or []):
        s_type = (seg.get("type") or "").upper()
        if s_type == "NARRATION_PACK" and cut_model is not None:
            # Waveform-snapped VO: the narration is the VO clips, silence deleted
            for sl in expand_narration_pack(seg, cut_model):
                sl = dict(sl)
                sl["index"] = seg_idx
                segments.append(sl)
                seg_idx += 1
        elif s_type == "NARRATION_PACK":
            src_file = seg.get("source_file", "")
            # If no source_file or source_file missing from disk and we have multi-part manifest:
            if (not src_file or not os.path.isfile(src_file)) and files_manifest:
                # Re-slice on the joined VO timeline (global time), never the part-local one
                s_in = float(seg.get("global_in_sec", seg.get("source_in_sec", 0.0)))
                s_out = float(seg.get("global_out_sec", seg.get("source_out_sec", 0.0)))
                slices = slice_narration_pack_across_parts(
                    s_in,
                    s_out,
                    files_manifest=files_manifest,
                    has_adlib=bool(seg.get("has_adlib", False)),
                    adlib_note=seg.get("adlib_note", ""),
                    lead_in_text=seg.get("lead_in_text", ""),
                )
                for sl in slices:
                    sl["index"] = seg_idx
                    segments.append(sl)
                    seg_idx += 1
            else:
                seg_copy = dict(seg)
                seg_copy["index"] = seg_idx
                segments.append(seg_copy)
                seg_idx += 1
        else:
            seg_copy = dict(seg)
            seg_copy["index"] = seg_idx
            segments.append(seg_copy)
            seg_idx += 1

    items_by_id = {it.id: it for it in doc_state.items}
    items_by_row = {it.row_index: it for it in doc_state.items}

    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence")

    # Sequence settings: always spelled out in full (see _sequence_head)
    video, audio = _sequence_head(seq, project_title(doc_state), nominal_base, ntsc_str)
    # Video Section (Track V1 = A-Roll Video)
    v1_track = ET.SubElement(video, "track")
    # Audio Section (Track A1 = Voiceover, Track A2 = A-Roll Native Audio)
    a1_vo_track = ET.SubElement(audio, "track")
    a2_aroll_track = ET.SubElement(audio, "track")

    seen_file_ids = set()
    files_meta_cache: Dict[str, Dict[str, Any]] = {}

    def _get_assembled_file_info(fpath: str) -> Dict[str, Any]:
        norm_p = os.path.normpath(fpath)
        if norm_p in files_meta_cache:
            return files_meta_cache[norm_p]
        ext = os.path.splitext(norm_p)[1].lower()
        is_pure_audio = ext in AUDIO_EXTS
        is_image = ext in IMAGE_EXTS
        details = footage_info.footage_details(norm_p)
        if details["probed"]:
            has_v = bool(details["has_video"])
            has_a = bool(details["has_audio"])
            if not has_v and not has_a:
                has_v = not is_pure_audio
                has_a = is_pure_audio or (not is_image)
            w = details["width"] or footage_info.SEQUENCE_WIDTH
            h = details["height"] or footage_info.SEQUENCE_HEIGHT
            sr = details["sample_rate"] or footage_info.SEQUENCE_AUDIO_RATE
            ch = details["audio_channels"] or 2
            dur_f = footage_info.duration_in_frames(details, exact_fps)     # the file's real length, rounded down
        else:
            has_v = not is_pure_audio
            has_a = is_pure_audio or (not is_image)
            w, h = footage_info.SEQUENCE_WIDTH, footage_info.SEQUENCE_HEIGHT
            sr, ch = footage_info.SEQUENCE_AUDIO_RATE, 2
            dur_f = 0

        file_id = f"file-media-{abs(hash(norm_p)) % 1000000}"
        meta = {
            "id": file_id,
            "name": os.path.basename(fpath),
            "pathurl": _format_file_url(fpath),
            "has_video": has_v,
            "has_audio": has_a,
            "width": w,
            "height": h,
            "sample_rate": sr,
            "channels": ch,
            "duration_frames": dur_f,
            "real_frames": dur_f,
        }
        files_meta_cache[norm_p] = meta
        return meta

    def _attach_assembled_file(parent_el: ET.Element, f_info: Dict[str, Any], needed_dur: int):
        fid = f_info["id"]
        f_el = ET.SubElement(parent_el, "file", id=fid)
        if fid not in seen_file_ids:
            seen_file_ids.add(fid)
            ET.SubElement(f_el, "name").text = f_info["name"]
            ET.SubElement(f_el, "pathurl").text = f_info["pathurl"]
            f_rate = ET.SubElement(f_el, "rate")
            ET.SubElement(f_rate, "timebase").text = str(nominal_base)
            ET.SubElement(f_rate, "ntsc").text = ntsc_str
            # the real length when known; only an unreadable file falls back to "just past the last cut"
            ET.SubElement(f_el, "duration").text = str(f_info.get("duration_frames") or needed_dur)
            m_el = ET.SubElement(f_el, "media")
            if f_info.get("has_video", True):
                vm = ET.SubElement(m_el, "video")
                vm_sc = ET.SubElement(vm, "samplecharacteristics")
                ET.SubElement(vm_sc, "width").text = str(f_info.get("width", 1920))
                ET.SubElement(vm_sc, "height").text = str(f_info.get("height", 1080))
            if f_info.get("has_audio", False):
                am = ET.SubElement(m_el, "audio")
                am_sc = ET.SubElement(am, "samplecharacteristics")
                ET.SubElement(am_sc, "depth").text = "16"
                ET.SubElement(am_sc, "samplerate").text = str(f_info.get("sample_rate", 48000))
                ET.SubElement(am, "channelcount").text = str(f_info.get("channels", 2))

    curr_timeline_frame = 0
    vo_clip_counter = 0
    aroll_clip_counter = 0
    vo_spans: List[Dict[str, Any]] = []     # where every VO clip landed, so VO time can be turned into a sequence frame

    for seg in segments:
        seg_type = (seg.get("type") or "").upper()

        if seg_type == "NARRATION_PACK":
            if seg.get("vo_clip"):
                in_frame, out_frame = clip_frames(seg, exact_fps)
            else:
                src_in_sec = float(seg.get("source_in_sec", 0.0))
                src_out_sec = float(seg.get("source_out_sec", 0.0))
                in_frame = max(0, int(round(src_in_sec * exact_fps)))
                out_frame = max(in_frame + 1, int(round(src_out_sec * exact_fps)))
            dur_frames = out_frame - in_frame

            tl_start = curr_timeline_frame
            tl_end = curr_timeline_frame + dur_frames
            curr_timeline_frame = tl_end
            vo_clip_counter += 1
            if seg.get("global_in_sec") is not None:
                vo_spans.append({
                    "gi": float(seg["global_in_sec"]), "go": float(seg.get("global_out_sec", seg["global_in_sec"])),
                    "src_in": float(seg.get("source_in_sec", 0.0)), "in_frame": in_frame,
                    "tl_start": tl_start, "tl_end": tl_end,
                })

            a1_item = ET.SubElement(a1_vo_track, "clipitem", id=f"vo-clipitem-{vo_clip_counter}")
            part_suffix = f" (Part {seg['part_id']})" if seg.get("part_id") else ""
            label_suffix = " [AD-LIB]" if seg.get("has_adlib") else ""
            kind = "VO Clip" if seg.get("vo_clip") else "VO Pack"
            ET.SubElement(a1_item, "name").text = f"{kind} {vo_clip_counter}{part_suffix}{label_suffix}"
            ET.SubElement(a1_item, "duration").text = str(dur_frames)

            c_rate = ET.SubElement(a1_item, "rate")
            ET.SubElement(c_rate, "timebase").text = str(nominal_base)
            ET.SubElement(c_rate, "ntsc").text = ntsc_str

            ET.SubElement(a1_item, "start").text = str(tl_start)
            ET.SubElement(a1_item, "end").text = str(tl_end)
            ET.SubElement(a1_item, "in").text = str(in_frame)
            ET.SubElement(a1_item, "out").text = str(out_frame)

            clip_vo = seg.get("source_file") or vo_path
            if clip_vo:
                vo_info = _get_assembled_file_info(clip_vo)
                vo_info["has_video"] = False
                vo_info["has_audio"] = True
                _attach_assembled_file(a1_item, vo_info, out_frame)

            if seg.get("has_adlib") or seg.get("adlib_note"):
                marker = ET.SubElement(a1_item, "marker")
                ET.SubElement(marker, "name").text = "VO Ad-lib / Modification"
                ET.SubElement(marker, "comment").text = str(seg.get("adlib_note") or seg.get("lead_in_text") or "Modified VO")
                ET.SubElement(marker, "in").text = str(in_frame)
                ET.SubElement(marker, "out").text = str(out_frame)

        elif seg_type == "AROLL_CLIP":
            item_obj = items_by_id.get(seg.get("script_item_id", "")) or items_by_row.get(seg.get("row_index", -1))
            if item_obj is not None and item_obj.excluded:
                continue            # "Don't use as A-roll" also beats a saved or AI-supplied assembly

            if "in_frame" in seg and "out_frame" in seg:
                in_frame = int(seg["in_frame"])
                out_frame = int(seg["out_frame"])
            elif item_obj:
                in_frame, out_frame = item_source_frames(
                    item_obj, linked_map, exact_fps, nominal_base, item_times.conform_is_on())
            else:
                in_frame = parse_timecode_to_frames(seg.get("smpte_in", "00:00:00:00"), exact_fps)
                out_frame = parse_timecode_to_frames(seg.get("smpte_out", "00:00:02:00"), exact_fps)

            local_matched = seg.get("matched_footage_path", "")
            if not local_matched and item_obj:
                for lk in (item_obj.links or []):
                    norm_lk = normalize_link(lk)
                    cand = linked_map.get(norm_lk) or linked_map.get(lk)
                    if cand:
                        local_matched = cand
                        break

            if item_obj is None and _is_excluded_cut(doc_state, local_matched, in_frame, out_frame,
                                                     linked_map, exact_fps, nominal_base):
                if report is not None:
                    report.setdefault("skipped_not_aroll", []).append({
                        "file": os.path.basename(local_matched),
                        "reason": "the editor marked this clip 'Don't use as A-roll'",
                    })
                continue

            f_info = _get_assembled_file_info(local_matched) if local_matched else None

            # A cut can't run past the end of the real file: trim it to the last real frame and say so
            if f_info is not None:
                out_frame = _fit_to_footage(report, item_obj.row_index if item_obj else seg.get("row_index"),
                                            f_info, in_frame, out_frame, nominal_base)

            if out_frame <= in_frame:
                dur_frames = nominal_base * 2
                out_frame = in_frame + dur_frames
            else:
                dur_frames = out_frame - in_frame
            tl_start = curr_timeline_frame
            tl_end = curr_timeline_frame + dur_frames
            curr_timeline_frame = tl_end
            aroll_clip_counter += 1

            clip_title = seg.get("meta") or (item_obj.meta if item_obj else f"CLIP {aroll_clip_counter}")
            clip_text = seg.get("text") or (item_obj.text if item_obj else "")

            has_v = f_info["has_video"] if f_info else True
            has_a = f_info["has_audio"] if f_info else False
            if not has_v and not has_a:
                has_v = True
            needed_dur = max(out_frame, dur_frames)

            # 1. V1 Track ClipItem (A-Roll Video) - placed ONLY if asset has video
            v1_item = None
            v1_id = f"v1-aroll-{aroll_clip_counter}"
            if has_v:
                v1_item = ET.SubElement(v1_track, "clipitem", id=v1_id)
                ET.SubElement(v1_item, "name").text = f"[A-ROLL] {clip_title} {clip_text[:28]}".strip()
                ET.SubElement(v1_item, "duration").text = str(dur_frames)
                v_rate = ET.SubElement(v1_item, "rate")
                ET.SubElement(v_rate, "timebase").text = str(nominal_base)
                ET.SubElement(v_rate, "ntsc").text = ntsc_str
                ET.SubElement(v1_item, "start").text = str(tl_start)
                ET.SubElement(v1_item, "end").text = str(tl_end)
                ET.SubElement(v1_item, "in").text = str(in_frame)
                ET.SubElement(v1_item, "out").text = str(out_frame)

                if f_info:
                    _attach_assembled_file(v1_item, f_info, needed_dur)

                v_src = ET.SubElement(v1_item, "sourcetrack")
                ET.SubElement(v_src, "mediatype").text = "video"
                ET.SubElement(v_src, "trackindex").text = "1"

                if include_clip_markers:
                    v_marker = ET.SubElement(v1_item, "marker")
                    ET.SubElement(v_marker, "name").text = clip_title
                    ET.SubElement(v_marker, "comment").text = clip_text
                    ET.SubElement(v_marker, "in").text = str(in_frame)
                    ET.SubElement(v_marker, "out").text = str(out_frame)

            # 2. A2 Track ClipItem (A-Roll Native Audio) - placed ONLY if asset has native audio
            a2_item = None
            a2_id = f"a2-aroll-{aroll_clip_counter}"
            if has_a:
                a2_item = ET.SubElement(a2_aroll_track, "clipitem", id=a2_id)
                ET.SubElement(a2_item, "name").text = f"[A-ROLL AUDIO] {clip_title}"
                ET.SubElement(a2_item, "duration").text = str(dur_frames)
                a_rate = ET.SubElement(a2_item, "rate")
                ET.SubElement(a_rate, "timebase").text = str(nominal_base)
                ET.SubElement(a_rate, "ntsc").text = ntsc_str
                ET.SubElement(a2_item, "start").text = str(tl_start)
                ET.SubElement(a2_item, "end").text = str(tl_end)
                ET.SubElement(a2_item, "in").text = str(in_frame)
                ET.SubElement(a2_item, "out").text = str(out_frame)

                if f_info:
                    _attach_assembled_file(a2_item, f_info, needed_dur)

                a_src = ET.SubElement(a2_item, "sourcetrack")
                ET.SubElement(a_src, "mediatype").text = "audio"
                ET.SubElement(a_src, "trackindex").text = "1"

                if include_clip_markers and not v1_item:
                    a_marker = ET.SubElement(a2_item, "marker")
                    ET.SubElement(a_marker, "name").text = clip_title
                    ET.SubElement(a_marker, "comment").text = clip_text
                    ET.SubElement(a_marker, "in").text = str(in_frame)
                    ET.SubElement(a_marker, "out").text = str(out_frame)

            # 3. Synchronized Link Definition between V1 and A2
            # Explicitly links the video and audio clipitems so Premiere Pro treats them as connected clips
            if v1_item is not None and a2_item is not None:
                v1_clip_idx = len(v1_track.findall("clipitem"))
                a2_clip_idx = len(a2_aroll_track.findall("clipitem"))

                # Link definitions inside V1 clipitem
                v_link1 = ET.SubElement(v1_item, "link")
                ET.SubElement(v_link1, "linkclipref").text = v1_id
                ET.SubElement(v_link1, "mediatype").text = "video"
                ET.SubElement(v_link1, "trackindex").text = "1"
                ET.SubElement(v_link1, "clipindex").text = str(v1_clip_idx)

                v_link2 = ET.SubElement(v1_item, "link")
                ET.SubElement(v_link2, "linkclipref").text = a2_id
                ET.SubElement(v_link2, "mediatype").text = "audio"
                ET.SubElement(v_link2, "trackindex").text = "2"
                ET.SubElement(v_link2, "clipindex").text = str(a2_clip_idx)
                ET.SubElement(v_link2, "groupindex").text = "1"

                # Link definitions inside A2 clipitem
                a_link1 = ET.SubElement(a2_item, "link")
                ET.SubElement(a_link1, "linkclipref").text = v1_id
                ET.SubElement(a_link1, "mediatype").text = "video"
                ET.SubElement(a_link1, "trackindex").text = "1"
                ET.SubElement(a_link1, "clipindex").text = str(v1_clip_idx)

                a_link2 = ET.SubElement(a2_item, "link")
                ET.SubElement(a_link2, "linkclipref").text = a2_id
                ET.SubElement(a_link2, "mediatype").text = "audio"
                ET.SubElement(a_link2, "trackindex").text = "2"
                ET.SubElement(a_link2, "clipindex").text = str(a2_clip_idx)
                ET.SubElement(a_link2, "groupindex").text = "1"

    ET.SubElement(seq, "duration").text = str(curr_timeline_frame)

    # Timeline cues the AI left: stills on V2 (A-roll sits on V1), everything else as sequence markers.
    cue_report: List[Dict[str, Any]] = []
    cues = [c for c in (getattr(doc_state, "vo_cues", None) or []) if isinstance(c, dict)]
    if cues:
        from . import vo_cues as cue_engine

        def _still_file(cue: Dict[str, Any]) -> str:
            named = str(cue.get("file_path") or "")
            if named and os.path.isfile(named):
                return named
            if named:       # the AI may name the photo by the link the script gives it
                cand = linked_map.get(normalize_link(named)) or linked_map.get(named)
                if cand:
                    return cand
            row_item = items_by_row.get(cue.get("row_index"))
            for lk in ((row_item.links if row_item is not None else None) or []):
                cand = linked_map.get(normalize_link(lk)) or linked_map.get(lk)
                if cand:
                    return cand
            return named

        stills, cue_markers, cue_report = cue_engine.plan_cues(cues, vo_spans, exact_fps, curr_timeline_frame, _still_file)
        if stills:
            v2_track = ET.SubElement(video, "track")
            for n, still in enumerate(stills, 1):
                dur = max(1, still["end"] - still["start"])
                f_info = dict(_get_assembled_file_info(still["file"]))
                f_info.update({"has_video": True, "has_audio": False, "duration_frames": 0})   # a photo has no length
                v2_item = ET.SubElement(v2_track, "clipitem", id=f"v2-still-{n}")
                ET.SubElement(v2_item, "name").text = still["name"]
                ET.SubElement(v2_item, "duration").text = str(dur)
                s_rate = ET.SubElement(v2_item, "rate")
                ET.SubElement(s_rate, "timebase").text = str(nominal_base)
                ET.SubElement(s_rate, "ntsc").text = ntsc_str
                ET.SubElement(v2_item, "start").text = str(still["start"])
                ET.SubElement(v2_item, "end").text = str(still["end"])
                ET.SubElement(v2_item, "in").text = "0"
                ET.SubElement(v2_item, "out").text = str(dur)
                _attach_assembled_file(v2_item, f_info, nominal_base * 600)
                s_src = ET.SubElement(v2_item, "sourcetrack")
                ET.SubElement(s_src, "mediatype").text = "video"
                ET.SubElement(s_src, "trackindex").text = "1"
        for m in cue_markers:
            seq_marker = ET.SubElement(seq, "marker")
            ET.SubElement(seq_marker, "name").text = m["name"]
            ET.SubElement(seq_marker, "comment").text = m["comment"]
            ET.SubElement(seq_marker, "in").text = str(m["frame"])
            ET.SubElement(seq_marker, "out").text = "-1"

    if report is not None:
        report.update(_assembly_report(segments, cut_model, exact_fps, curr_timeline_frame))
        if cue_report:
            from . import vo_cues as cue_engine
            report["timeline_cues"] = cue_report
            report["cue_note"] = cue_engine.cue_summary(cue_report)
    xml_str = ET.tostring(xmeml, encoding="utf-8")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n{xml_str.decode("utf-8")}'


def _assembly_report(segments: List[Dict[str, Any]], cut_model: Any, fps: float, total_frames: int) -> Dict[str, Any]:
    """What the export did with the VO, for the MCP reply."""
    vo = [s for s in segments if (s.get("type") or "").upper() == "NARRATION_PACK"]
    arolls = [s for s in segments if (s.get("type") or "").upper() == "AROLL_CLIP"]
    moved = []
    for a in arolls:
        req, got = a.get("vo_cut_requested_sec"), a.get("vo_cut_sec")
        if req is not None and got is not None and float(a.get("vo_cut_shift_sec") or 0.0) >= 0.01:
            moved.append({"row_index": a.get("row_index"), "requested_sec": req, "snapped_to_sec": got,
                          "moved_sec": a.get("vo_cut_shift_sec"), "kind": a.get("vo_cut_kind", ""),
                          "resume_sec": a.get("vo_resume_sec")})
    placements = []
    if cut_model is not None:
        from .vo_inner_cuts import words_around
        for a in arolls:
            cut = a.get("vo_cut_sec")
            if cut is None:
                continue
            resume = a.get("vo_resume_sec")
            placements.append({
                "row_index": a.get("row_index"),
                "cut_kind": a.get("vo_cut_kind", ""),
                **words_around(cut_model.manifest, float(cut), float(resume if resume is not None else cut)),
            })
    far = [m["row_index"] for m in moved if float(m.get("moved_sec") or 0.0) > 1.0]
    out: Dict[str, Any] = {
        "placements": placements,
        "vo_mode": "vo_clips" if cut_model is not None else "continuous",
        "vo_clip_count": len(vo),
        "aroll_clip_count": len(arolls),
        "timeline_duration_sec": round(total_frames / fps, 3) if fps else 0.0,
        "snapped_cuts": moved,
    }
    if cut_model is not None:
        out["silence_deleted_sec"] = cut_model.summary.get("silence_deleted_sec", 0.0)
        out["dropped_by_review_sec"] = cut_model.summary.get("dropped_sec", 0.0)
        out["open_review_flags"] = cut_model.open_flags
    if far:
        out["check_note"] = (
            f"Row(s) {', '.join(str(r) for r in far)} moved more than 1 s to reach a real cut spot, so the A-roll probably "
            "sits on the wrong line. Read `placements` (heard_before / heard_after) and re-lock with after_segment_id "
            "or after_cut_id."
        )
    return out


def export_assembled_fcp_xml_file(
    file_path: str,
    doc_state: DocumentState,
    vo_file_path: str = "",
    assembly_segments: Optional[List[Dict[str, Any]]] = None,
    linked_footage: Optional[Dict[str, str]] = None,
    fps: Optional[float] = None,
    include_clip_markers: bool = False,
    report: Optional[Dict[str, Any]] = None,
) -> str:
    """Writes the multi-track (V1/A2 A-Roll + A1 Voiceover) FCP7 XML file to disk.
    Pass a dict as `report` to get what the export did with the VO (clips, snapped cuts)."""
    if fps is None:
        fps = default_sequence_fps()

    xml_content = generate_assembled_fcp_xml(
        doc_state=doc_state,
        vo_file_path=vo_file_path,
        assembly_segments=assembly_segments,
        linked_footage=linked_footage,
        fps=fps,
        include_clip_markers=include_clip_markers,
        report=report,
    )
    os.makedirs(os.path.dirname(os.path.abspath(file_path)), exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(with_project_bins(xml_content, project_title(doc_state)))
    return os.path.abspath(file_path)
