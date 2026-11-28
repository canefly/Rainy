"""Cut spots INSIDE a VO line, so the AI can put A-roll exactly where the script cuts, even when Whisper glued two
sentences into one line.

Principle (the project's rule): the waveform decides WHERE a cut can go, Whisper only labels what is said around it,
and the AI only picks. Every pause between two words of a line that is at least `candidate_gap_s` long becomes a named
candidate (`inner` cut point, id like "c12-7": line 12, after its word 7). The cut lands on the quietest moment of
that pause (from the cached loudness envelope when there is one), so it can never split a word.

These candidates join the normal cut points, so a lock time that falls inside a merged line now snaps to the nearest
candidate instead of drifting to a neighbouring line's edge (the "A-roll on the wrong clip" bug).
"""
import os
import re
from typing import Any, Dict, List, Optional

import numpy as np

from .vo_islands import HOP_S, _SENTENCE_END, _quietest_point, get_envelope_cache_path

EPS = 1e-6
NEAR_EXISTING_S = 0.06      # a candidate this close to an existing cut spot is that spot, not a new one
CONTEXT_WORDS = 4           # words of context shown on each side of a candidate
_CLAUSE_END = re.compile(r"[,;:—–-][\"'”’)\]]*$")


def boundary_kind(word_text: str) -> str:
    """What the word before the pause says about the pause: a sentence end, a clause end, or just a pause."""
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


def _cached_envelope(path: str) -> Optional[np.ndarray]:
    """The loudness envelope of a VO part if it is already cached (never decodes audio here)."""
    cache = get_envelope_cache_path(path) if path else None
    if cache and os.path.isfile(cache):
        try:
            return np.load(cache)
        except Exception:
            return None
    return None


def inner_cut_points(manifest: Dict[str, Any], clips: List[Dict[str, Any]], existing: List[Dict[str, Any]],
                     candidate_gap_s: float) -> List[Dict[str, Any]]:
    """Cut points inside lines. `clips` are the kept VO ranges (a pause that falls in deleted silence is already a
    'gap' point), `existing` the points found so far (candidates on top of one of those are dropped)."""
    offsets = _offsets(manifest)
    paths = {int(f.get("part_id", 1)): str(f.get("path", "")) for f in manifest.get("files") or []}
    envs: Dict[int, Optional[np.ndarray]] = {}
    out: List[Dict[str, Any]] = []
    for seg in manifest.get("segments") or []:
        words = seg.get("words") or []
        if len(words) < 2:
            continue
        part = int(seg.get("part_id", 1))
        off = offsets.get(part, 0.0)
        if part not in envs:
            envs[part] = _cached_envelope(paths.get(part, ""))
        env = envs[part]
        seg_id = int(seg.get("id", 0))
        for i in range(len(words) - 1):
            a, b = words[i], words[i + 1]
            ae, bs = float(a["e"]), float(b["s"])
            silence = bs - ae
            if silence < candidate_gap_s - EPS:
                continue
            local = _quietest_point(env, ae, bs, HOP_S) if env is not None else (ae + bs) / 2.0
            t = round(local + off, 3)
            if not any(c["global_in"] + EPS < t < c["global_out"] - EPS for c in clips):
                continue                                   # in deleted silence: already a gap point
            if any(p["cut_after_sec"] - NEAR_EXISTING_S <= t <= p["resume_sec"] + NEAR_EXISTING_S for p in existing + out):
                continue
            before = words[max(0, i - CONTEXT_WORDS + 1): i + 1]
            after = words[i + 1: i + 1 + CONTEXT_WORDS]
            out.append({
                "kind": "inner",
                "id": f"c{seg_id}-{i}",
                "inside_segment_id": seg_id,
                "after_segment_id": None,          # a lock "after the line" means after the WHOLE line: use after_cut_id
                "after_word_index": i,
                "cut_after_sec": t,
                "resume_sec": t,
                "gap_sec": 0.0,
                "silence_sec": round(silence, 3),
                "boundary": boundary_kind(_word_text(a)),
                "text_before": " ".join(_word_text(w) for w in before),
                "text_after": " ".join(_word_text(w) for w in after),
            })
    return out


def find_inner(points: List[Dict[str, Any]], cut_id: str) -> Optional[Dict[str, Any]]:
    cut_id = str(cut_id or "").strip()
    return next((p for p in points if p.get("kind") == "inner" and p.get("id") == cut_id), None)


def internal_cuts_by_segment(points: List[Dict[str, Any]]) -> Dict[int, List[Dict[str, Any]]]:
    """What the AI sees on each line (`internal_cuts`), in speaking order."""
    out: Dict[int, List[Dict[str, Any]]] = {}
    for p in sorted((p for p in points if p.get("kind") == "inner"), key=lambda p: p["cut_after_sec"]):
        out.setdefault(int(p["inside_segment_id"]), []).append({
            "id": p["id"],
            "after_word_index": p["after_word_index"],
            "text_before": p["text_before"],
            "text_after": p["text_after"],
            "silence_sec": p["silence_sec"],
            "boundary": p["boundary"],
            "global_time": p["cut_after_sec"],
        })
    return out


def line_words(manifest: Dict[str, Any], seg_id: int, points: List[Dict[str, Any]],
               candidate_gap_s: float) -> Optional[Dict[str, Any]]:
    """Every word of one line with global times and the silence after it (the `get_vo_words` answer)."""
    seg = next((s for s in manifest.get("segments") or [] if int(s.get("id", -1)) == int(seg_id)), None)
    if seg is None:
        return None
    off = _offsets(manifest).get(int(seg.get("part_id", 1)), 0.0)
    words = seg.get("words") or []
    cuts = {p["after_word_index"]: p["id"] for p in points
            if p.get("kind") == "inner" and p.get("inside_segment_id") == int(seg_id)}
    rows = []
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        row = {"i": i, "w": _word_text(w), "start": round(float(w["s"]) + off, 3), "end": round(float(w["e"]) + off, 3),
               "silence_after_sec": round(float(nxt["s"]) - float(w["e"]), 3) if nxt else None}
        if i in cuts:
            row["cut_id"] = cuts[i]
        rows.append(row)
    return {
        "segment_id": int(seg_id), "text": seg.get("text", ""),
        "global_in": seg.get("global_in"), "global_out": seg.get("global_out"),
        "candidate_gap_s": candidate_gap_s, "word_count": len(rows), "words": rows,
    }


def words_around(manifest: Dict[str, Any], cut_sec: float, resume_sec: float, n: int = 6) -> Dict[str, str]:
    """What the viewer hears right before a cut and right after it: the last/first `n` words (or, for a transcript
    without word data, the nearest lines' text). Makes a placement readable: "...bubble." | "We then..."."""
    offsets = _offsets(manifest)
    flat: List[tuple] = []
    for seg in manifest.get("segments") or []:
        off = offsets.get(int(seg.get("part_id", 1)), 0.0)
        for w in seg.get("words") or []:
            flat.append((float(w["s"]) + off, float(w["e"]) + off, _word_text(w)))
    if flat:
        flat.sort()
        before = [t for s, e, t in flat if e <= cut_sec + 0.08][-n:]
        after = [t for s, e, t in flat if s >= resume_sec - 0.08][:n]
        return {"heard_before": " ".join(before), "heard_after": " ".join(after)}
    segs = []
    for seg in manifest.get("segments") or []:
        off = offsets.get(int(seg.get("part_id", 1)), 0.0)
        gi = float(seg.get("global_in", float(seg.get("source_in", 0.0)) + off))
        go = float(seg.get("global_out", float(seg.get("source_out", 0.0)) + off))
        segs.append((gi, go, str(seg.get("text", "")).split()))
    segs.sort()
    before_lines = [ws for gi, go, ws in segs if go <= cut_sec + 0.1]
    after_lines = [ws for gi, go, ws in segs if gi >= resume_sec - 0.1]
    return {"heard_before": " ".join(before_lines[-1][-n:]) if before_lines else "",
            "heard_after": " ".join(after_lines[0][:n]) if after_lines else ""}
