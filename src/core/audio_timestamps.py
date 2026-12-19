"""Uneven audio timestamps: the reason a cut can be right in Rainy and shifted in Premiere.

Some files (bodycam exports, some interview extractions) store AAC packets whose timestamps don't add up to the number
of samples in them: holes, or packets stretched and shrunk. mpv follows the timestamps; Premiere plays the samples back
to back, so its audio slides against the picture, more and more further into the file.

`drift_seconds` measures that. `FIX_AUDIO_ARGS` is what ffmpeg needs to rebuild the audio so samples and timestamps
agree (silence in the holes, resampled where packets were stretched).
"""
import os
import subprocess
from statistics import median
from typing import Iterable, List, Optional

from .database import db
from .logger import get_logger

logger = get_logger("AudioTimestamps")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

UNEVEN_SEC = 0.05                 # ~1.5 frames at 30 fps. Less than that isn't visible on a cut.
FIX_AUDIO_ARGS = ["-af", "aresample=async=1000:min_hard_comp=0.01:first_pts=0", "-c:a", "aac", "-b:a", "320k"]

_MEMORY: dict = {}


def max_drift(pts_seconds: Iterable[float]) -> float:
    """The furthest any packet's timestamp gets from where counting equal-sized packets would put it, in seconds."""
    pts: List[float] = list(pts_seconds)
    if len(pts) < 3:
        return 0.0
    step = median(b - a for a, b in zip(pts, pts[1:]))
    return max(abs((p - pts[0]) - step * i) for i, p in enumerate(pts))


def max_drift_ticks(pts_ticks: Iterable[int], sample_rate: int) -> float:
    """Same as max_drift, on the file's own integer timestamps (1 tick = 1 sample). Seconds rounded to six decimals add
    up on a long file (a 50 minute file reads 0.05 s "uneven" with perfect audio), whole ticks do not."""
    pts: List[int] = list(pts_ticks)
    if len(pts) < 3 or sample_rate <= 0:
        return 0.0
    step = median(b - a for a, b in zip(pts, pts[1:]))
    return max(abs((p - pts[0]) - step * i) for i, p in enumerate(pts)) / sample_rate


def _key(path: str) -> Optional[str]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return f"audio_drift:v2:{os.path.normcase(os.path.abspath(path))}|{st.st_size}|{int(st.st_mtime)}"


def _measure(path: str) -> Optional[float]:
    from .media_probe import get_ffprobe_path
    ffprobe = get_ffprobe_path()
    if not ffprobe:
        return None

    def run(entries: str) -> Optional[str]:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", entries, "-of", "csv=p=0", path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180.0, creationflags=CREATE_NO_WINDOW,
        )
        return proc.stdout if proc.returncode == 0 else None

    try:
        stream = run("stream=codec_name,sample_rate,time_base")
        if stream is None:
            return None
        if not stream.strip():
            return 0.0                                  # no audio
        fields = stream.strip().splitlines()[0].strip(",").split(",")
        # Only AAC on a sample-accurate clock. A millisecond clock (mkv) rounds every packet and would look uneven.
        if len(fields) < 3 or fields[0] != "aac" or fields[2] != f"1/{fields[1]}":
            return 0.0
        packets = run("packet=pts")
        if packets is None:
            return None
        pts = []
        for line in packets.splitlines():
            try:
                pts.append(int(line.strip().strip(",")))
            except ValueError:
                continue
        return round(max_drift_ticks(sorted(pts), int(fields[1])), 3)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not check audio timestamps of '%s': %s", os.path.basename(path), exc)
        return None


def cached_drift(path: str) -> Optional[float]:
    """The drift already measured for this exact file, or None. Never starts ffprobe, so the UI can call it."""
    key = _key(path)
    if key is None:
        return None
    if key in _MEMORY:
        return _MEMORY[key]
    try:
        raw = db.get_setting(key)
        value = float(raw) if raw else None
    except (TypeError, ValueError):
        return None
    if value is not None:
        _MEMORY[key] = value
    return value


def drift_seconds(path: str) -> Optional[float]:
    """Seconds of audio timestamp drift in the file (0.0 = fine), or None if it can't be checked. Cached per file."""
    known = cached_drift(path)
    if known is not None:
        return known
    key = _key(path)
    value = _measure(path) if key else None
    if key and value is not None:
        _MEMORY[key] = value
        db.set_setting(key, str(value))
    return value


def is_uneven(drift: Optional[float]) -> bool:
    return drift is not None and drift >= UNEVEN_SEC


def describe(drift: float) -> str:
    return (f"uneven audio timestamps (off by up to {drift:.2f}s): cuts will look shifted in Premiere. "
            "Run 'Fix uneven audio' on this file in the footage library before cutting")
