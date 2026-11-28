"""Item-level glue for the timecode model (see the "One timecode model" block in timecode_engine.py).

Everything that needs an A-roll card's times (cards, clipboard, trimmer, MCP, XML) asks here, so they all see the
same numbers for the same footage and the same auto-conform setting.
"""
import os
from typing import Dict, Optional

from .database import db
from .parser import normalize_link
from .timecode_engine import (
    ConformInfo, ResolvedTimes, apply_times_to_item, conform_info_from_probe, parse_script_time, resolve_times,
    shown_to_script_seconds,
)


def conform_is_on() -> bool:
    return db.get_setting("auto_conform_smpte", "true").lower() == "true"


def fallback_nominal() -> int:
    """Frame base for footage-less items: the project's timeline frame rate setting (default 23.976 -> 24)."""
    try:
        return max(1, int(round(float(db.get_setting("timeline_framerate", "23.976")))))
    except (ValueError, TypeError):
        return 24


def footage_path_for_item(item, linked_footage: Optional[Dict[str, str]]) -> str:
    linked = linked_footage or {}
    for lk in getattr(item, "links", None) or []:
        p = linked.get(normalize_link(lk)) or linked.get(lk)
        if p and os.path.isfile(p):
            return p
    return ""


def conform_info_for_path(path: str) -> Optional[ConformInfo]:
    if not path:
        return None
    from .media_probe import probe_media_file
    try:
        return conform_info_from_probe(probe_media_file(path, use_cache=True))
    except Exception:
        return None


def conform_info_for_item(item, linked_footage: Optional[Dict[str, str]]) -> Optional[ConformInfo]:
    return conform_info_for_path(footage_path_for_item(item, linked_footage))


def resolve_item(item, linked_footage: Optional[Dict[str, str]], conform_on: Optional[bool] = None) -> ResolvedTimes:
    on = conform_is_on() if conform_on is None else conform_on
    info = conform_info_for_item(item, linked_footage)
    nominal = info.nominal if info else fallback_nominal()
    in_sec = float(item.start_seconds or 0.0)
    if not in_sec and item.start_timecode:                      # an item built from text only
        in_sec = parse_script_time(item.start_timecode, nominal) or 0.0
    has_range = bool(item.end_timecode) and not item.is_single
    out_sec = float(item.end_seconds or 0.0)
    if has_range and not out_sec:
        out_sec = parse_script_time(item.end_timecode, nominal) or in_sec
    if not has_range:
        out_sec = in_sec
    return resolve_times(in_sec, out_sec, info, on, fallback_nominal(),
                         script_in_text=item.start_timecode or "",
                         script_out_text=(item.end_timecode or "") if has_range else (item.start_timecode or ""))


def parse_shown_pair(item, linked_footage: Optional[Dict[str, str]], in_text: str, out_text: str):
    """What the editor typed in the Edit-timestamp window -> (in_sec, out_sec) or an error message string."""
    on = conform_is_on()
    info = conform_info_for_item(item, linked_footage)
    fb = fallback_nominal()
    in_sec = shown_to_script_seconds(in_text, info, on, fb)
    if in_sec is None:
        return f"'{in_text.strip()}' isn't a valid In time."
    if item.is_single and not item.end_timecode:
        return in_sec, in_sec
    out_sec = shown_to_script_seconds(out_text, info, on, fb)
    if out_sec is None:
        return f"'{out_text.strip()}' isn't a valid Out time."
    if out_sec <= in_sec:
        return "Out must be after In."
    return in_sec, out_sec


__all__ = [
    "apply_times_to_item", "conform_info_for_item", "conform_info_for_path", "conform_is_on", "fallback_nominal",
    "footage_path_for_item", "parse_shown_pair", "resolve_item",
]
