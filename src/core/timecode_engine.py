import re
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, Any


# Standard broadcast / cinema nominal framerates
STANDARD_RATES = {
    23.976: 24,
    24.0: 24,
    25.0: 25,
    29.97: 30,
    30.0: 30,
    50.0: 50,
    59.94: 60,
    60.0: 60,
}


def parse_timestamp_seconds(timestamp: str) -> float:
    """
    Parses any script or timecode string into elapsed real-world seconds (PTS).
    
    Supported formats:
      - "MM:SS" (e.g. "11:35" -> 695.0s, "15:30.500" -> 930.5s)
      - "HH:MM:SS" (e.g. "01:15:30" -> 4530.0s)
      - "HH:MM:SS:FF" or "HH:MM:SS;FF" (standard SMPTE timecode)
      - "SS" or float/int seconds string (e.g. "695.0")
    """
    if not timestamp or not isinstance(timestamp, str):
        return 0.0

    s = timestamp.strip()
    if not s:
        return 0.0

    # Replace drop-frame semicolon with colon for uniform parsing
    s_clean = s.replace(";", ":")
    parts = s_clean.split(":")

    try:
        if len(parts) == 1:
            return max(0.0, float(parts[0]))
        elif len(parts) == 2:
            # MM:SS or MM:SS.mmm
            m = int(parts[0])
            sec = float(parts[1])
            return max(0.0, m * 60.0 + sec)
        elif len(parts) == 3:
            # HH:MM:SS or HH:MM:SS.mmm
            h = int(parts[0])
            m = int(parts[1])
            sec = float(parts[2])
            return max(0.0, h * 3600.0 + m * 60.0 + sec)
        elif len(parts) == 4:
            # HH:MM:SS:FF (assume default 24fps frame duration for raw float conversion if unspecified)
            h = int(parts[0])
            m = int(parts[1])
            sec = int(parts[2])
            frames = float(parts[3])
            return max(0.0, h * 3600.0 + m * 60.0 + sec + (frames / 24.0))
    except (ValueError, TypeError):
        pass

    # Regex fallback for embedded numbers like "15m 30s"
    m_match = re.search(r"(\d+)\s*m(?:in)?(?:\s*(\d+(?:\.\d+)?)\s*s)?", s, re.I)
    if m_match:
        mins = int(m_match.group(1))
        secs = float(m_match.group(2) or 0)
        return mins * 60.0 + secs

    return 0.0


def analyze_framerate(
    r_fps: float,
    avg_fps: float = 0.0,
    duration_sec: float = 0.0,
) -> Tuple[float, int, bool, bool]:
    """
    Analyzes probed frame rate streams to determine nominal FPS and detect VFR.
    
    Returns:
        (exact_fps, nominal_base_fps, is_vfr, is_standard)
    """
    # Filter out container timebase artifacts (e.g. 40000/1, 90000/1, 1000/1)
    is_vfr = False
    if r_fps > 120.0:
        if avg_fps > 0 and avg_fps <= 120.0:
            raw_fps = avg_fps
            is_vfr = True
        else:
            raw_fps = 29.97
            is_vfr = True
    else:
        raw_fps = r_fps if r_fps > 0 else avg_fps

    if raw_fps <= 0 or raw_fps > 120.0:
        return (23.976, 24, False, True)

    if not is_vfr and r_fps > 0 and avg_fps > 0:
        # Note on MP4/MOV audio-copy muxing:
        # When FFmpeg re-encodes to CFR with `-c:a copy`, the container duration is the max of the
        # video and audio stream durations. If the original audio track had a 1-3s pre-roll or tail
        # overhang, ffprobe computes `avg_frame_rate = nb_frames / container_duration`, which can
        # sit slightly below `r_frame_rate` even on a 100% constant-framerate video stream.
        # Additionally, higher framerates (50/60fps) have proportionally larger absolute FPS deltas
        # for the same 1-2s audio tail overhang than 24fps clips.
        rel_diff = abs(r_fps - avg_fps) / r_fps
        abs_diff = abs(r_fps - avg_fps)

        # Allow up to ~3.5 seconds of audio-stream overhang without false-flagging CFR as VFR
        overhang_tol = (3.5 * r_fps / duration_sec) if duration_sec > 10.0 else 0.0
        effective_abs_tol = max(0.08, r_fps * 0.008, min(1.25, overhang_tol))

        if abs_diff > effective_abs_tol and rel_diff > 0.015:
            is_vfr = True

    # Check for known standard NTSC / ATSC / PAL rates: find closest match
    closest_rate = min(STANDARD_RATES.keys(), key=lambda r: abs(raw_fps - r))
    if abs(raw_fps - closest_rate) <= 0.04:
        return (closest_rate, STANDARD_RATES[closest_rate], is_vfr, True)

    # Integer framerates (e.g. 15 fps security cams, 12 fps animations)
    rounded = round(raw_fps)
    if abs(raw_fps - rounded) <= 0.04 and rounded > 0:
        return (float(rounded), rounded, is_vfr, True)

    # Non-standard / wild VFR rate (e.g. 28.47 fps phone video)
    nom = max(1, round(raw_fps))
    return (raw_fps, nom, True, False)


def smpte_to_frames(timecode: str, nominal_fps: int = 24) -> int:
    """Parses HH:MM:SS:FF or HH:MM:SS;FF into total integer frames."""
    if not timecode:
        return 0
    clean = timecode.replace(";", ":").strip()
    parts = clean.split(":")
    if len(parts) != 4:
        return 0
    try:
        h, m, s, f = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
        return h * 3600 * nominal_fps + m * 60 * nominal_fps + s * nominal_fps + f
    except (ValueError, TypeError):
        return 0


def seconds_to_frames(seconds: float, exact_fps: float, nominal_fps: int) -> int:
    """Converts elapsed seconds to integer frame count based on exact FPS timing."""
    if seconds <= 0:
        return 0

    if abs(exact_fps - 23.976) < 0.01:
        # NTSC 23.976 (24000 / 1001)
        rate = 24000.0 / 1001.0
        return int(round(seconds * rate))
    elif abs(exact_fps - 29.97) < 0.01:
        # NTSC 29.970 (30000 / 1001)
        rate = 30000.0 / 1001.0
        return int(round(seconds * rate))
    elif abs(exact_fps - 59.94) < 0.01:
        # NTSC 59.940 (60000 / 1001)
        rate = 60000.0 / 1001.0
        return int(round(seconds * rate))
    else:
        return int(round(seconds * exact_fps))


def frames_to_smpte(total_frames: int, nominal_fps: int, drop_frame: bool = False) -> str:
    """
    Formats an integer frame count into a standard Premiere Pro SMPTE string.
    
    If drop_frame is True and nominal_fps == 30:
        Implements SMPTE 12M drop-frame timecode (drops frames :00 and :01 every minute except %10).
    Otherwise:
        Standard Non-Drop Frame (NDF) with colons HH:MM:SS:FF.
    """
    total_frames = max(0, int(total_frames))
    fps = max(1, int(nominal_fps))

    if drop_frame and fps == 30:
        # SMPTE 12M Drop Frame calculation for 29.97 fps (30 nominal)
        # Drops frames :00 and :01 every minute except every 10th minute (0, 10, 20...)
        frames_per_10m = 17982 # 1800 + 9 * 1798 frames
        d = total_frames // frames_per_10m
        m = total_frames % frames_per_10m

        if m >= 1800:
            dropped_in_block = 2 * ((m - 1800) // 1798 + 1)
        else:
            dropped_in_block = 0

        calc_frames = total_frames + 18 * d + dropped_in_block

        ff = calc_frames % 30
        ss = (calc_frames // 30) % 60
        mm = (calc_frames // 1800) % 60
        hh = calc_frames // 108000
        return f"{hh:02}:{mm:02}:{ss:02};{ff:02}"

    # Non-Drop Frame (Universal NLE Default)
    ff = total_frames % fps
    total_sec = total_frames // fps
    ss = total_sec % 60
    mm = (total_sec // 60) % 60
    hh = total_sec // 3600
    return f"{hh:02}:{mm:02}:{ss:02}:{ff:02}"


def conform_timestamp_for_clip(
    script_timestamp: str,
    probed_fps: float = 0.0,
    container_start_time: float = 0.0,
    embedded_timecode: str = "",
    is_vfr: bool = False,
    fallback_fps: float = 23.976,
    drop_frame: bool = False
) -> Tuple[str, Dict[str, Any]]:
    """
    Converts a scriptwriter's Google Drive elapsed timestamp (PTS) into an exact
    Premiere Pro SMPTE timecode (HH:MM:SS:FF) conformed to the linked footage.
    
    Compensates for:
      1. Container audio/video multiplex delays (start_time offset, e.g. +4.32s)
      2. Native file FPS vs sequence timeline FPS
      3. Embedded camera/broadcast start timecode tracks (e.g. 01:00:00:00)
    
    Returns:
        (smpte_timecode, metadata_dict)
    """
    raw_sec = parse_timestamp_seconds(script_timestamp)

    # 1. Determine active framerate
    target_fps = probed_fps if probed_fps > 0 else fallback_fps
    exact_fps, nominal_base, vfr_flag, is_standard = analyze_framerate(target_fps)
    if is_vfr:
        vfr_flag = True

    # 2. Factor in container start_time delay (e.g. audio pre-roll of 4.320s)
    # If the file has a non-zero start_time, the video in Premiere is shifted by that amount.
    compensated_sec = max(0.0, raw_sec + max(0.0, float(container_start_time)))

    # 3. Calculate frame count at target framerate
    frames = seconds_to_frames(compensated_sec, exact_fps, nominal_base)

    # 4. Factor in embedded clip timecode offset if present
    if embedded_timecode:
        emb_frames = smpte_to_frames(embedded_timecode, nominal_base)
        frames += emb_frames

    # 5. Format to SMPTE timecode
    smpte = frames_to_smpte(frames, nominal_base, drop_frame=drop_frame)

    meta = {
        "script_timestamp": script_timestamp,
        "raw_seconds": round(raw_sec, 3),
        "compensated_seconds": round(compensated_sec, 3),
        "start_time_offset": round(container_start_time, 3),
        "exact_fps": exact_fps,
        "nominal_fps": nominal_base,
        "is_vfr": vfr_flag,
        "is_standard": is_standard,
        "embedded_timecode": embedded_timecode,
        "total_frames": frames,
        "smpte": smpte
    }

    return smpte, meta


# ---------------------------------------------------------------------------------------------------------
# One timecode model
#
# A card's time exists in three forms. Exact SECONDS are the only thing stored; everything else is derived:
#
#   script seconds   what the item stores (ScriptItem.start_seconds / end_seconds): the time the writer meant,
#                    which is also the time the A-roll player seeks to
#   shown timecode   what the editor sees on cards, in the trimmer and on the clipboard:
#                    Premiere timecode (conformed) when auto-conform is on and the footage is probed,
#                    otherwise script time as HH:MM:SS:FF
#   XML source time  what the FCP XML needs, see xml_source_seconds()
#
# Whatever the editor types or trims is taken in the "shown" form and converted back to script seconds
# (shown_to_script_seconds), so an edit stays the truth no matter how the conform switch is set later.
# ---------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ConformInfo:
    fps: float            # exact frame rate of the linked footage
    nominal: int          # frame base used for timecode labels (24, 25, 30, 60...)
    offset_sec: float     # container start_time that Premiere adds on top of script time
    embedded_tc: str      # camera start timecode ("" when none)
    is_vfr: bool = False


def conform_info_from_probe(probed) -> Optional[ConformInfo]:
    """ConformInfo for a probed media item, or None when the file can't be conformed (not probed / no frame rate)."""
    if probed is None or float(getattr(probed, "frame_rate", 0.0) or 0.0) <= 0:
        return None
    exact, nominal, vfr, _ = analyze_framerate(float(probed.frame_rate))
    return ConformInfo(
        fps=exact,
        nominal=nominal,
        offset_sec=max(0.0, float(getattr(probed, "start_time", 0.0) or 0.0)),
        embedded_tc=str(getattr(probed, "start_timecode", "") or ""),
        is_vfr=bool(getattr(probed, "is_vfr", False)) or vfr,
    )


def _exact_rate(exact_fps: float) -> float:
    """The true frames-per-second behind a nominal rate (23.976 is really 24000/1001)."""
    for approx, rate in ((23.976, 24000.0 / 1001.0), (29.97, 30000.0 / 1001.0), (59.94, 60000.0 / 1001.0)):
        if abs(exact_fps - approx) < 0.01:
            return rate
    return float(exact_fps) if exact_fps > 0 else 24000.0 / 1001.0


def format_script_time(seconds: float, nominal: int = 24) -> str:
    """Script time as HH:MM:SS:FF, wall-clock based: 96.0 s is always 00:01:36:00, 96.5 s at 24 is 00:01:36:12."""
    seconds = max(0.0, float(seconds))
    nominal = max(1, int(nominal))
    total_frames = int(round(seconds * nominal))
    ff = total_frames % nominal
    total_sec = total_frames // nominal
    return f"{total_sec // 3600:02d}:{(total_sec // 60) % 60:02d}:{total_sec % 60:02d}:{ff:02d}"


def parse_script_time(text: str, nominal: int = 24) -> Optional[float]:
    """Inverse of format_script_time. Also takes MM:SS, HH:MM:SS and plain seconds. None if it isn't a time."""
    t = (text or "").strip().replace(";", ":")
    if not t:
        return None
    parts = t.split(":")
    try:
        if len(parts) == 4:
            h, m, s, f = (int(x) for x in parts)
            return h * 3600 + m * 60 + s + f / max(1, int(nominal))
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        if len(parts) == 1:
            return float(parts[0])
    except ValueError:
        return None
    return None


def conform_seconds(script_sec: float, info: ConformInfo) -> str:
    """Script seconds -> Premiere timecode (HH:MM:SS:FF) for a probed clip."""
    comp = max(0.0, float(script_sec) + info.offset_sec)
    frames = seconds_to_frames(comp, info.fps, info.nominal)
    if info.embedded_tc:
        frames += smpte_to_frames(info.embedded_tc, info.nominal)
    return frames_to_smpte(frames, info.nominal)


def premiere_tc_to_script_seconds(tc: str, info: ConformInfo) -> Optional[float]:
    """Inverse of conform_seconds. Accepts a 4-part timecode (frames at the file's base) or a lenient MM:SS."""
    t = (tc or "").strip().replace(";", ":")
    parts = t.split(":")
    if len(parts) == 4:
        try:
            frames = sum(int(p) * m for p, m in zip(parts, (3600 * info.nominal, 60 * info.nominal, info.nominal, 1)))
        except ValueError:
            return None
    else:
        sec = parse_script_time(t, info.nominal)
        if sec is None:
            return None
        frames = int(round(sec * info.nominal))
    if info.embedded_tc:
        frames -= smpte_to_frames(info.embedded_tc, info.nominal)
    return max(0.0, frames / _exact_rate(info.fps) - info.offset_sec)


@dataclass(frozen=True)
class ResolvedTimes:
    in_sec: float                 # script seconds
    out_sec: float
    conformed: bool               # shown_* is a Premiere timecode (auto-conform on AND footage probed)
    shown_in: str
    shown_out: str
    script_in: str                # script time as HH:MM:SS:FF
    script_out: str
    nominal: int
    offset_sec: float = 0.0
    embedded_tc: str = ""
    is_vfr: bool = False


def resolve_times(
    in_sec: float,
    out_sec: float,
    info: Optional[ConformInfo],
    conform_on: bool,
    fallback_nominal: int = 24,
    script_in_text: str = "",
    script_out_text: str = "",
) -> ResolvedTimes:
    """The numbers every part of the app agrees on for one item: cards, clipboard, trimmer, MCP and XML.

    script_in_text / script_out_text are the item's stored script text (e.g. "20:52"). When the time is not
    conformed that text is shown exactly as the script author wrote it.
    """
    nominal = info.nominal if info else max(1, int(fallback_nominal))
    script_in = script_in_text or format_script_time(in_sec, nominal)
    script_out = script_out_text or format_script_time(out_sec, nominal)
    conformed = bool(conform_on and info is not None)
    if conformed:
        shown_in, shown_out = conform_seconds(in_sec, info), conform_seconds(out_sec, info)
    else:
        shown_in, shown_out = script_in, script_out
    return ResolvedTimes(
        in_sec=float(in_sec), out_sec=float(out_sec), conformed=conformed,
        shown_in=shown_in, shown_out=shown_out, script_in=script_in, script_out=script_out,
        nominal=nominal, offset_sec=info.offset_sec if info else 0.0, embedded_tc=info.embedded_tc if info else "",
        is_vfr=bool(info.is_vfr) if info else False,
    )


def shown_to_script_seconds(
    text: str,
    info: Optional[ConformInfo],
    conform_on: bool,
    fallback_nominal: int = 24,
) -> Optional[float]:
    """What an editor typed in the 'shown' form -> script seconds (None when it isn't a valid time)."""
    if conform_on and info is not None:
        return premiere_tc_to_script_seconds(text, info)
    nominal = info.nominal if info else max(1, int(fallback_nominal))
    return parse_script_time(text, nominal)


def xml_source_seconds(script_sec: float, info: Optional[ConformInfo], conform_on: bool) -> float:
    """Where in the media file the FCP XML should start a clip.

    The XML's file entries carry no source-timecode element, so an in-point is "seconds from the start of the file".
    That makes the container start offset relevant (it shifts where Premiere finds the picture) and a camera's
    embedded timecode NOT (adding it would move a clip by hours). With auto-conform off, or footage not probed,
    the script time is used untouched.
    """
    if conform_on and info is not None:
        return max(0.0, float(script_sec) + info.offset_sec)
    return max(0.0, float(script_sec))


def duration_display_for(seconds: float) -> str:
    """'2s', '44s', '1m 15s' (the card's duration text); '--' for zero."""
    seconds = max(0.0, float(seconds))
    if seconds >= 60:
        mins, secs = int(seconds // 60), int(seconds % 60)
        return f"{mins}m {secs}s" if secs else f"{mins}m"
    if seconds >= 1:
        return f"{int(seconds)}s"
    return "--"


def apply_times_to_item(item, in_sec: float, out_sec: float, nominal: int = 24) -> None:
    """The ONE way a card's times change (card edit, trimmer, MCP): exact seconds first, text derived from them."""
    in_sec = max(0.0, float(in_sec))
    has_range = (not getattr(item, "is_single", False)) or bool(getattr(item, "end_timecode", ""))
    out_sec = max(in_sec, float(out_sec)) if has_range else in_sec
    item.start_seconds = in_sec
    item.end_seconds = out_sec
    item.duration_seconds = max(0.0, out_sec - in_sec)
    item.duration_display = duration_display_for(item.duration_seconds)
    item.start_timecode = format_script_time(in_sec, nominal)
    if has_range:
        item.end_timecode = format_script_time(out_sec, nominal)
