"""Cut spots INSIDE a VO line, so the AI can put A-roll exactly where the script cuts, even when Whisper glued two
sentences into one line.

The rule of this project: the WAVEFORM decides where a cut can go; Whisper only says what is spoken. Whisper's word
times are not trusted for cutting, so nothing here is found from them.

  * The silence detector (the same loudness engine that builds the speech islands) is run again with a finer setting:
    a quiet dip of at least `candidate_gap_s` that sits inside one line is a cut candidate (`inner` cut point, id like
    "c12-1": line 12, its second dip). The cut is the quietest moment of that dip.
  * Whisper's words are used only as LABELS: the few words nearest to the dip, so the AI can tell which dip is which.
    If no word is anywhere near, the label is left empty rather than guessed.

These candidates join the normal cut points, so a lock time inside a merged line snaps to the nearest candidate
instead of drifting to a neighbouring line's edge (the "A-roll on the wrong clip" bug).
"""
import dataclasses
import os
import re
from typing import Any, Dict, List, Optional

import numpy as np

from .vo_islands import (
    HOP_S, _SENTENCE_END, DetectionSettings, _quietest_point, detect_islands, load_or_compute_envelope,
)

EPS = 1e-6
NEAR_EXISTING_S = 0.05      # a dip this close to an existing cut spot is that spot, not a new one
CONTEXT_WORDS = 4           # words of label shown on each side of a candidate
LABEL_MAX_DISTANCE_S = 0.8  # no Whisper word boundary this near the dip: leave the label empty
_CLAUSE_END = re.compile(r"[,;:—–-][\"'”’)\]]*$")


def boundary_kind(word_text: str) -> str:
    """What the last word before the pause says about it (a label): sentence end, clause end, or just a pause."""
    w = (word_text or "").strip()
    if _SENTENCE_END.search(w):
        return "sentence"
    if _CLAUSE_END.search(w):
        return "clause"
    return "pause"


def _word_text(w: Dict[str, Any]) -> str:
    return str(w.get("w", "")).strip()


def _offsets(manifest: Dict[str, Any]) -> Dict[int, float]:
    return {int(f.get("part_id", 1)): float(f.get("global_offset_sec", 0.0)) for f in manifest.get("files") or []}


def _envelope(path: str) -> Optional[np.ndarray]:
    """The loudness envelope of a VO part: from the cache (written when it was transcribed), else decoded once."""
    if not path or not os.path.isfile(path):
        return None
    try:
        env, _ = load_or_compute_envelope(path)
        return env
    except Exception:
        return None


def _nearest_boundary(words: List[Dict[str, Any]], t_local: float):
    """(index k, distance): the gap after word k whose middle is nearest to t. Whisper's times are rough, so this is
    only used to pick LABEL words, never to place a cut."""
    best, best_d = None, None
    for k in range(len(words) - 1):
        mid = (float(words[k]["e"]) + float(words[k + 1]["s"])) / 2.0
        d = abs(mid - t_local)
        if best_d is None or d < best_d:
            best, best_d = k, d
    return best, best_d


def inner_cut_points(manifest: Dict[str, Any], clips: List[Dict[str, Any]], existing: List[Dict[str, Any]],
                     settings: DetectionSettings) -> List[Dict[str, Any]]:
    """Cut points inside lines, found from the waveform. `clips` are the kept VO ranges (a dip in deleted silence is
    already a 'gap' point), `existing` the points found so far (a dip on top of one of those is dropped)."""
    offsets = _offsets(manifest)
    paths = {int(f.get("part_id", 1)): str(f.get("path", "")) for f in manifest.get("files") or []}
    fine = dataclasses.replace(settings, min_gap_s=settings.candidate_gap_s)
    segs_by_part: Dict[int, List[Dict[str, Any]]] = {}
    for s in manifest.get("segments") or []:
        segs_by_part.setdefault(int(s.get("part_id", 1)), []).append(s)

    out: List[Dict[str, Any]] = []
    per_line: Dict[int, int] = {}
    for part, segs in sorted(segs_by_part.items()):
        env = _envelope(paths.get(part, ""))
        off = offsets.get(part, 0.0)
        if env is None:
            # SECOND OPTION: the audio can't be measured (file missing/unreadable), so fall back to the gaps between
            # Whisper's words. Rougher, and marked source "whisper" so the AI knows to trust it less.
            out.extend(_whisper_gap_points(segs, off, clips, existing + out, settings, per_line))
            continue
        islands, _ = detect_islands(env, fine, HOP_S)
        for a, b in zip(islands, islands[1:]):
            dip_in, dip_out = float(a["out"]), float(b["in"])
            silence = dip_out - dip_in
            if silence < settings.candidate_gap_s - EPS:
                continue
            local = _quietest_point(env, dip_in, dip_out, HOP_S)
            t = round(local + off, 3)
            if not any(c["global_in"] + EPS < t < c["global_out"] - EPS for c in clips):
                continue                                   # in deleted silence: already a gap point
            seg = next((s for s in segs if _span(s, off)[0] < t < _span(s, off)[1]), None)
            if seg is None:
                continue                                   # between two lines: that is the existing breath/gap point
            if any(p["cut_after_sec"] - NEAR_EXISTING_S <= t <= p["resume_sec"] + NEAR_EXISTING_S
                   or (dip_in + off - NEAR_EXISTING_S <= p["cut_after_sec"] <= dip_out + off + NEAR_EXISTING_S)
                   for p in existing + out):
                continue
            seg_id = int(seg.get("id", 0))
            n = per_line.get(seg_id, 0)
            per_line[seg_id] = n + 1
            before, after = _labels(seg, local)
            out.append({
                "kind": "inner",
                "id": f"c{seg_id}-{n}",
                "inside_segment_id": seg_id,
                "after_segment_id": None,          # a lock "after the line" always means the WHOLE line: use after_cut_id
                "cut_after_sec": t,
                "resume_sec": t,
                "gap_sec": 0.0,
                "silence_sec": round(silence, 3),
                "source": "audio",
                "boundary": boundary_kind(before[-1]) if before else "pause",
                "text_before": " ".join(before),
                "text_after": " ".join(after),
            })
    return out


def _whisper_gap_points(segs: List[Dict[str, Any]], off: float, clips: List[Dict[str, Any]],
                        existing: List[Dict[str, Any]], settings: DetectionSettings,
                        per_line: Dict[int, int]) -> List[Dict[str, Any]]:
    """The fallback: pauses taken from the gaps between Whisper's words (used only when there is no audio to measure)."""
    out: List[Dict[str, Any]] = []
    for seg in segs:
        words = seg.get("words") or []
        seg_id = int(seg.get("id", 0))
        for i in range(len(words) - 1):
            ae, bs = float(words[i]["e"]), float(words[i + 1]["s"])
            silence = bs - ae
            if silence < settings.candidate_gap_s - EPS:
                continue
            local = (ae + bs) / 2.0
            t = round(local + off, 3)
            if not any(c["global_in"] + EPS < t < c["global_out"] - EPS for c in clips):
                continue
            if any(p["cut_after_sec"] - NEAR_EXISTING_S <= t <= p["resume_sec"] + NEAR_EXISTING_S for p in existing + out):
                continue
            n = per_line.get(seg_id, 0)
            per_line[seg_id] = n + 1
            before = [_word_text(w) for w in words[max(0, i - CONTEXT_WORDS + 1): i + 1]]
            after = [_word_text(w) for w in words[i + 1: i + 1 + CONTEXT_WORDS]]
            out.append({
                "kind": "inner", "id": f"c{seg_id}-{n}", "inside_segment_id": seg_id, "after_segment_id": None,
                "cut_after_sec": t, "resume_sec": t, "gap_sec": 0.0, "silence_sec": round(silence, 3),
                "source": "whisper", "boundary": boundary_kind(before[-1]) if before else "pause",
                "text_before": " ".join(before), "text_after": " ".join(after),
            })
    return out


def _span(seg: Dict[str, Any], off: float) -> tuple:
    gi = seg.get("global_in")
    go = seg.get("global_out")
    return (float(gi) if gi is not None else float(seg.get("source_in", 0.0)) + off,
            float(go) if go is not None else float(seg.get("source_out", 0.0)) + off)


def _labels(seg: Dict[str, Any], t_local: float):
    """The few words just before and after a dip, from Whisper's text only (empty when none is near)."""
    words = seg.get("words") or []
    if len(words) < 2:
        return [], []
    k, dist = _nearest_boundary(words, t_local)
    if k is None or dist is None or dist > LABEL_MAX_DISTANCE_S:
        return [], []
    before = [_word_text(w) for w in words[max(0, k - CONTEXT_WORDS + 1): k + 1]]
    after = [_word_text(w) for w in words[k + 1: k + 1 + CONTEXT_WORDS]]
    return before, after


def find_inner(points: List[Dict[str, Any]], cut_id: str) -> Optional[Dict[str, Any]]:
    cut_id = str(cut_id or "").strip()
    return next((p for p in points if p.get("kind") == "inner" and p.get("id") == cut_id), None)


def internal_cuts_by_segment(points: List[Dict[str, Any]]) -> Dict[int, List[Dict[str, Any]]]:
    """What the AI sees on each line (`internal_cuts`), in speaking order."""
    out: Dict[int, List[Dict[str, Any]]] = {}
    for p in sorted((p for p in points if p.get("kind") == "inner"), key=lambda p: p["cut_after_sec"]):
        out.setdefault(int(p["inside_segment_id"]), []).append({
            "id": p["id"],
            "text_before": p["text_before"],
            "text_after": p["text_after"],
            "silence_sec": p["silence_sec"],
            "source": p.get("source", "audio"),
            "boundary": p["boundary"],
            "global_time": p["cut_after_sec"],
        })
    return out


def words_around(manifest: Dict[str, Any], cut_sec: float, resume_sec: float, n: int = 6) -> Dict[str, str]:
    """What the viewer hears right before a cut and right after it (the last/first `n` words), so a placement can be
    read: "...the bubble." | "We then...". Labels only: the cut itself came from the waveform. The word boundary
    nearest the cut is used (Whisper's times are rough); for a transcript without word data, the nearest lines' text."""
    offsets = _offsets(manifest)
    t = (float(cut_sec) + float(resume_sec)) / 2.0
    flat: List[tuple] = []
    for seg in manifest.get("segments") or []:
        off = offsets.get(int(seg.get("part_id", 1)), 0.0)
        for w in seg.get("words") or []:
            flat.append((float(w["s"]) + off, float(w["e"]) + off, _word_text(w)))
    if len(flat) >= 2:
        flat.sort()
        k = min(range(len(flat) - 1), key=lambda i: abs((flat[i][1] + flat[i + 1][0]) / 2.0 - t))
        return {"heard_before": " ".join(x[2] for x in flat[: k + 1][-n:]),
                "heard_after": " ".join(x[2] for x in flat[k + 1:][:n])}
    segs = []
    for seg in manifest.get("segments") or []:
        gi, go = _span(seg, offsets.get(int(seg.get("part_id", 1)), 0.0))
        segs.append((gi, go, str(seg.get("text", "")).split()))
    segs.sort()
    before_lines = [ws for gi, go, ws in segs if go <= cut_sec + 0.1]
    after_lines = [ws for gi, go, ws in segs if gi >= resume_sec - 0.1]
    return {"heard_before": " ".join(before_lines[-1][-n:]) if before_lines else "",
            "heard_after": " ".join(after_lines[0][:n]) if after_lines else ""}
