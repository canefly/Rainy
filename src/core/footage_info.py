"""What the app knows about a footage file, in one place.

The FCP XML needs a file's REAL length (otherwise Premiere's source monitor doesn't span the real file), and the AI
must read the footage before it picks a path and cuts. Both ask here, so they always see the same facts.

`probe_media_file` (ffprobe, cached) is the only source. Nothing here guesses a length: when a file can't be read the
answer says so ("probed": False) instead of inventing numbers.
"""
import os
from typing import Any, Dict, List, Optional

from .timecode_engine import _exact_rate

# The sequence every export is built as, unless the editor explicitly asks for another frame rate.
SEQUENCE_FPS = 30.0
SEQUENCE_WIDTH = 1920
SEQUENCE_HEIGHT = 1080
SEQUENCE_AUDIO_RATE = 48000


def sequence_settings(fps: float = SEQUENCE_FPS) -> Dict[str, Any]:
    """The sequence settings the XML declares (the Premiere 'Sequence Settings' dialog, in words)."""
    return {
        "fps": float(fps),
        "width": SEQUENCE_WIDTH,
        "height": SEQUENCE_HEIGHT,
        "pixel_aspect": "square (1.0)",
        "fields": "none (progressive)",
        "audio_sample_rate": SEQUENCE_AUDIO_RATE,
        "audio_channels": 2,
    }


def footage_details(path: str) -> Dict[str, Any]:
    """Facts about one file. Always returns a dict; `issues` lists anything the editor/AI should know about."""
    issues: List[str] = []
    out: Dict[str, Any] = {
        "path": path, "name": os.path.basename(path or ""), "exists": bool(path) and os.path.isfile(path),
        "probed": False, "duration_seconds": 0.0, "fps": 0.0, "width": 0, "height": 0,
        "has_video": False, "has_audio": False, "audio_channels": 0, "sample_rate": 0,
        "is_vfr": False, "is_interlaced": False, "start_offset_sec": 0.0,
        "video_codec": "", "audio_codec": "", "issues": issues,
    }
    if not path:
        issues.append("no local file is linked to this clip")
        return out
    if not out["exists"]:
        issues.append("the linked file is missing on disk (offline media)")
        return out
    try:
        from .media_probe import probe_media_file
        p = probe_media_file(path)
    except Exception:
        p = None
    if p is None:
        issues.append("the file could not be read (ffprobe missing or unreadable file), so its length is unknown")
        return out
    out.update({
        "probed": True,
        "duration_seconds": float(p.duration_seconds or 0.0),
        "fps": float(p.frame_rate or 0.0),
        "width": int(p.width or 0), "height": int(p.height or 0),
        "has_video": bool(p.has_video), "has_audio": bool(p.has_audio),
        "audio_channels": int(p.audio_channels or 0), "sample_rate": int(p.sample_rate or 0),
        "is_vfr": bool(p.is_vfr), "is_interlaced": bool(p.is_interlaced),
        "start_offset_sec": max(0.0, float(p.start_time or 0.0)),
        "video_codec": p.video_codec or "", "audio_codec": p.audio_codec or "",
    })
    if out["duration_seconds"] <= 0:
        issues.append("the file reports no duration")
    if out["is_vfr"]:
        issues.append("variable frame rate: cuts can drift in Premiere (transcode to a constant frame rate)")
    if out["is_interlaced"]:
        issues.append("interlaced footage in a progressive sequence")
    if not out["has_video"] and not out["has_audio"]:
        issues.append("the file has neither video nor audio")
    if out["has_video"] and out["has_audio"]:
        from . import audio_timestamps
        drift = audio_timestamps.drift_seconds(path)
        if audio_timestamps.is_uneven(drift):
            issues.append(audio_timestamps.describe(drift))
    return out


def duration_in_frames(details: Dict[str, Any], exact_fps: float) -> int:
    """The file's real length in sequence frames, rounded DOWN so a cut never runs past the last real frame.
    0 when the length is unknown."""
    sec = float(details.get("duration_seconds") or 0.0)
    if sec <= 0:
        return 0
    return int(sec * _exact_rate(exact_fps))


def fit_cut(in_frame: int, out_frame: int, real_frames: int) -> Optional[Dict[str, Any]]:
    """Checks a cut against the file's real length. None when it fits (or the length is unknown), else
    {"kind": "past_end" | "starts_after_end", "out_frame": clamped out, "over_frames": int}."""
    if real_frames <= 0:
        return None
    if in_frame >= real_frames:
        return {"kind": "starts_after_end", "out_frame": out_frame, "over_frames": in_frame - real_frames + 1}
    if out_frame > real_frames:
        return {"kind": "past_end", "out_frame": real_frames, "over_frames": out_frame - real_frames}
    return None


def describe_fit(fit: Dict[str, Any], nominal_base: int) -> str:
    secs = fit["over_frames"] / max(1, nominal_base)
    if fit["kind"] == "starts_after_end":
        return f"the cut starts {secs:.1f}s after the footage ends"
    return f"the cut runs {secs:.1f}s past the end of the footage and was trimmed to it"
