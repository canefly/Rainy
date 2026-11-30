"""
Timeline cues: what the AI leaves on the timeline for the editor (see docs/script-sync-and-timestamps-plan.md).

  * A STILL is a hint, not a finished edit: "a photo goes here, for about this long". When the photo is linked on this
    computer it lands on V2 (A-roll is on V1). When it is not, Rainy writes a marker there instead, so the spot is never
    lost: "add still here: ...".
  * A MARKER is the AI raising its hand: it was unsure, or the script asks for something it can't do.

Cues are kept in GLOBAL VO time (seconds on the joined voiceover timeline), the same clock as the A-roll locks. That
clock does not move when A-roll is added or the editor drops a take, so a cue stays on its word. Only the export knows
where the word finally sits in the sequence (A-roll is slipped in between VO clips and pushes the rest later), so the
export maps VO time to a sequence frame (to_sequence_frame) when it writes the XML.

The AI never does that math: it reads words with their VO time (words_payload) and names the word (`at_word`).
"""
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

KIND_STILL = "still"
KIND_MARKER = "marker"
KINDS = (KIND_STILL, KIND_MARKER)
MARKER_TYPES = ("note", "unsure", "todo")       # what the AI may choose; "missing_still" is made by the export
MARKER_MISSING_STILL = "missing_still"

STILL_DEFAULT_SEC = 3.0
STILL_MIN_SEC = 0.5
STILL_MAX_SEC = 30.0
STILL_LEAD_SEC = 0.10          # a photo appears just before the word it illustrates (Whisper's word times are rough)
MAX_CUES = 300
MAX_TEXT = 400
CONTEXT_WORDS = 3
MAX_WORDS_PER_REPLY = 1200

VO_TIME_NOTE = (
    "vo_time_sec is GLOBAL VO time (the same clock as the A-roll lock times). Cues use it. Rainy converts it to the final "
    "sequence position when it exports, because A-roll slipped between VO clips pushes everything after it later."
)


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------
def _offsets(manifest: Dict[str, Any]) -> Dict[int, float]:
    return {int(f.get("part_id", 1)): float(f.get("global_offset_sec", 0.0)) for f in manifest.get("files") or []}


def _in_kept(clips: List[Dict[str, Any]], t: float) -> bool:
    return any(float(c["global_in"]) - 1e-6 <= t < float(c["global_out"]) + 1e-6 for c in clips)


def vo_words(manifest: Optional[Dict[str, Any]], model: Any = None) -> List[Dict[str, Any]]:
    """Every spoken word in VO time order: {id, word, vo_time_sec, end_sec, segment_id, kept, p}.
    `kept` is False for a word inside deleted silence or a take the editor dropped (it will not be in the timeline).
    Ids are positions in this list ("w0", "w1", ...), so they are only good for the current transcript."""
    if not manifest:
        return []
    offsets = _offsets(manifest)
    clips = list(getattr(model, "clips", None) or [])
    flat: List[Dict[str, Any]] = []
    for seg in manifest.get("segments") or []:
        off = offsets.get(int(seg.get("part_id", 1)), 0.0)
        for w in seg.get("words") or []:
            text = str(w.get("w", "")).strip()
            if not text:
                continue
            gs = float(w["s"]) + off
            flat.append({
                "word": text, "vo_time_sec": round(gs, 3), "end_sec": round(float(w["e"]) + off, 3),
                "segment_id": int(seg.get("id", -1)), "p": w.get("p"),
            })
    flat.sort(key=lambda x: (x["vo_time_sec"], x["end_sec"]))
    for i, w in enumerate(flat):
        w["id"] = f"w{i}"
        w["kept"] = _in_kept(clips, w["vo_time_sec"]) if clips else True
    return flat


def find_word(words: List[Dict[str, Any]], word_id: Any) -> Optional[Dict[str, Any]]:
    key = str(word_id or "").strip()
    if key.isdigit():
        key = "w" + key
    for w in words:
        if w["id"] == key:
            return w
    return None


def _context(words: List[Dict[str, Any]], w: Dict[str, Any]) -> str:
    i = int(w["id"][1:])
    return " ".join(x["word"] for x in words[max(0, i - CONTEXT_WORDS): i + CONTEXT_WORDS + 1])


def words_payload(doc: Any, manifest: Optional[Dict[str, Any]], model: Any, start_id: int = 0,
                  end_id: int = 999999, find: str = "") -> Dict[str, Any]:
    """The get_vo_words reply: lines (the same ids as get_vo_segments) with their words and VO times, plus the cues
    already on the timeline. Words that will not be in the timeline are left out and counted."""
    words = vo_words(manifest, model)
    by_line: Dict[int, List[Dict[str, Any]]] = {}
    for w in words:
        by_line.setdefault(w["segment_id"], []).append(w)
    seg_text = {int(s.get("id", -1)): str(s.get("text", "")) for s in (manifest or {}).get("segments") or []}
    ids = sorted(i for i in by_line if start_id <= i <= end_id)
    needle = str(find or "").strip().lower()
    if needle:
        ids = [i for i in ids if needle in seg_text.get(i, "").lower()]
    lines, returned, truncated = [], 0, False
    for i in ids:
        kept = [w for w in by_line[i] if w["kept"]]
        if not kept:
            continue
        if returned + len(kept) > MAX_WORDS_PER_REPLY and lines:
            truncated = True
            break
        returned += len(kept)
        lines.append({
            "segment_id": i,
            "text": seg_text.get(i, ""),
            "words": [[w["id"], w["word"], w["vo_time_sec"]] for w in kept],
        })
    out: Dict[str, Any] = {
        "time_clock": VO_TIME_NOTE,
        "how_to_use": "Pick the word a cue belongs to and pass its id as at_word in set_timeline_cues. Each word is "
                      "[id, word, vo_time_sec]. Whisper's word times are approximate (a fraction of a second).",
        "total_words": len(words),
        "removed_words": sum(1 for w in words if not w["kept"]),
        "returned_words": returned,
        "returned_lines": len(lines),
        "lines": lines,
        "cues": list(getattr(doc, "vo_cues", None) or []),
    }
    if truncated:
        out["truncated"] = True
        out["next_start_id"] = ids[len(lines)] if len(lines) < len(ids) else None
    if not words:
        out["note"] = "No per-word timing in this transcript (transcribe the voiceover again to get it)."
    return out


# ---------------------------------------------------------------------------
# Storing cues
# ---------------------------------------------------------------------------
def _next_id(cues: List[Dict[str, Any]]) -> str:
    used = {str(c.get("id")) for c in cues}
    n = len(cues) + 1
    while f"cue-{n}" in used:
        n += 1
    return f"cue-{n}"


def make_cue(spec: Dict[str, Any], words: List[Dict[str, Any]], total_sec: float) -> Tuple[Optional[Dict[str, Any]], str]:
    """One cue from what the AI sent. (cue, "") or (None, why it was refused)."""
    kind = str(spec.get("kind") or "").strip().lower()
    if kind not in KINDS:
        return None, f"kind must be one of {', '.join(KINDS)}"
    text = " ".join(str(spec.get("text") or "").split())[:MAX_TEXT]
    if not text:
        return None, "text is required: say what the editor should see or check"
    word = None
    if spec.get("at_word") not in (None, ""):
        word = find_word(words, spec.get("at_word"))
        if word is None:
            return None, f"unknown at_word {spec.get('at_word')!r}: use an id from get_vo_words"
        if not word["kept"]:
            return None, f"the word {word['word']!r} is not in the timeline (deleted silence or a dropped take)"
        t = float(word["vo_time_sec"])
    elif spec.get("vo_time_sec") is not None:
        try:
            t = float(spec["vo_time_sec"])
        except (TypeError, ValueError):
            return None, "vo_time_sec must be a number"
    else:
        return None, "give at_word (preferred) or vo_time_sec"
    if t < 0 or (total_sec and t > total_sec + 0.5):
        return None, f"time {t:.2f}s is outside the voiceover (0 to {total_sec:.2f}s)"
    cue: Dict[str, Any] = {
        "kind": kind,
        # a photo named by a word starts a hair early; an exact time the AI gave is used as it is
        "vo_time_sec": round(max(0.0, t - STILL_LEAD_SEC) if (kind == KIND_STILL and word is not None) else t, 3),
        "text": text,
        "author": "ai",
        "created": round(time.time(), 1),
    }
    if word is not None:
        cue["word_id"], cue["word"], cue["heard"] = word["id"], word["word"], _context(words, word)
    if kind == KIND_MARKER:
        mt = str(spec.get("marker_type") or "note").strip().lower()
        cue["marker_type"] = mt if mt in MARKER_TYPES else "note"
    else:
        try:
            dur = float(spec.get("duration_sec")) if spec.get("duration_sec") is not None else STILL_DEFAULT_SEC
        except (TypeError, ValueError):
            dur = STILL_DEFAULT_SEC
        cue["duration_sec"] = round(min(STILL_MAX_SEC, max(STILL_MIN_SEC, dur)), 2)
        if spec.get("file_path"):
            cue["file_path"] = str(spec["file_path"])
        if spec.get("row_index") is not None:
            try:
                cue["row_index"] = int(spec["row_index"])
            except (TypeError, ValueError):
                return None, "row_index must be a whole number"
    return cue, ""


def apply_changes(doc: Any, manifest: Optional[Dict[str, Any]], model: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """The set_timeline_cues reply. Mutates doc.vo_cues: remove ids, clear the AI's cues, add new ones."""
    cues: List[Dict[str, Any]] = list(getattr(doc, "vo_cues", None) or [])
    words = vo_words(manifest, model)
    total = float(getattr(model, "total_sec", 0.0) or 0.0)
    removed: List[str] = []
    if params.get("clear"):
        removed += [str(c.get("id")) for c in cues if c.get("author") == "ai"]
        cues = [c for c in cues if c.get("author") != "ai"]
    for cid in params.get("remove") or []:
        keep = [c for c in cues if str(c.get("id")) != str(cid)]
        if len(keep) != len(cues):
            removed.append(str(cid))
        cues = keep
    added, rejected = [], []
    for i, spec in enumerate(params.get("add") or []):
        if not isinstance(spec, dict):
            rejected.append({"index": i, "error": "each cue must be an object"})
            continue
        if len(cues) >= MAX_CUES:
            rejected.append({"index": i, "error": f"at most {MAX_CUES} cues"})
            continue
        cue, why = make_cue(spec, words, total)
        if cue is None:
            rejected.append({"index": i, "error": why})
            continue
        cue["id"] = _next_id(cues)
        cues.append(cue)
        added.append(cue)
    cues.sort(key=lambda c: float(c.get("vo_time_sec", 0.0)))
    doc.vo_cues = cues
    out: Dict[str, Any] = {
        "added": added, "removed": removed, "total_cues": len(cues),
        "stills": sum(1 for c in cues if c.get("kind") == KIND_STILL),
        "markers": sum(1 for c in cues if c.get("kind") == KIND_MARKER),
    }
    if rejected:
        out["rejected"] = rejected
    return out


# ---------------------------------------------------------------------------
# Export: VO time -> sequence frame
# ---------------------------------------------------------------------------
def to_sequence_frame(spans: List[Dict[str, Any]], g: float, fps: float) -> Optional[Dict[str, Any]]:
    """Where VO time `g` sits in the sequence. `spans` are the narration clips as the export placed them:
    {gi, go (global VO time), src_in (seconds inside the part file), in_frame (source frame), tl_start, tl_end}.
    A time inside deleted silence (or a skipped stretch) lands at the start of the next clip: the picture then shows
    when the voice next speaks. None when there is no narration at all."""
    if not spans:
        return None
    ordered = sorted(spans, key=lambda s: s["gi"])
    for i, s in enumerate(ordered):
        if s["gi"] - 1e-6 <= g < s["go"]:
            src_frame = int(round((g - s["gi"] + s["src_in"]) * fps))
            off = min(max(0, src_frame - int(s["in_frame"])), max(0, s["tl_end"] - s["tl_start"] - 1))
            return {"frame": int(s["tl_start"]) + off, "span": i, "moved": False, "spans": ordered}
    for i, s in enumerate(ordered):
        if s["gi"] > g:
            return {"frame": int(s["tl_start"]), "span": i, "moved": True, "spans": ordered}
    last = ordered[-1]
    return {"frame": max(int(last["tl_start"]), int(last["tl_end"]) - 1), "span": len(ordered) - 1, "moved": True,
            "spans": ordered}


def _run_end(ordered: List[Dict[str, Any]], idx: int) -> int:
    """End frame of the unbroken narration that contains span idx (no A-roll between its clips)."""
    end = int(ordered[idx]["tl_end"])
    for s in ordered[idx + 1:]:
        if int(s["tl_start"]) == end:
            end = int(s["tl_end"])
        else:
            break
    return end


def _marker_name(cue: Dict[str, Any], missing: bool = False) -> str:
    if missing:
        return "AI: add still here"
    return {"unsure": "AI: not sure", "todo": "AI: to do"}.get(str(cue.get("marker_type")), "AI: note")


def plan_cues(cues: List[Dict[str, Any]], spans: List[Dict[str, Any]], fps: float, total_frames: int,
              resolve_file: Callable[[Dict[str, Any]], str]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]],
                                                                     List[Dict[str, Any]]]:
    """(stills, markers, report) for the export.
      stills:  {cue, name, start, end, file}   one clip each on V2, never overlapping
      markers: {cue, name, comment, frame}     sequence markers
      report:  one line per cue: where it ended up and why
    A still whose photo is not linked (or is not an image) becomes a marker, so the spot is not lost."""
    from .footage_matcher import is_still_media

    stills: List[Dict[str, Any]] = []
    markers: List[Dict[str, Any]] = []
    report: List[Dict[str, Any]] = []

    def line(cue, placed, frame=None, note=""):
        out = {"id": cue.get("id"), "kind": cue.get("kind"), "placed": placed, "text": cue.get("text", "")}
        if frame is not None:
            out["timeline_frame"] = int(frame)
            out["timeline_sec"] = round(frame / fps, 3) if fps else 0.0
        if note:
            out["note"] = note
        report.append(out)

    for cue in cues:
        pos = to_sequence_frame(spans, float(cue.get("vo_time_sec", 0.0)), fps)
        if pos is None:
            line(cue, "skipped", note="no voiceover on the timeline")
            continue
        frame = min(pos["frame"], max(0, total_frames - 1))
        moved = " The word was cut, so it sits where the voice next speaks." if pos["moved"] else ""
        if cue.get("kind") == KIND_MARKER:
            markers.append({"cue": cue, "name": _marker_name(cue), "comment": cue.get("text", ""), "frame": frame})
            line(cue, "marker", frame, moved.strip())
            continue
        path = resolve_file(cue) or ""
        usable = bool(path) and os.path.isfile(path) and is_still_media(path)
        if not usable:
            why = ("the photo is not linked on this computer" if not path else
                   "the photo file is missing" if not os.path.isfile(path) else "the file is not an image")
            comment = cue.get("text", "") + (f"  [{os.path.basename(path)}]" if path else "")
            markers.append({"cue": cue, "name": _marker_name(cue, True), "comment": comment.strip(), "frame": frame})
            line(cue, "marker", frame, f"Still became a marker: {why}.{moved}")
            continue
        dur = max(1, int(round(float(cue.get("duration_sec", STILL_DEFAULT_SEC)) * fps)))
        end = min(frame + dur, _run_end(pos["spans"], pos["span"]), total_frames)
        if end <= frame:
            end = frame + 1
        stills.append({"cue": cue, "name": f"[STILL] {cue.get('text', '')[:40]}".strip(), "start": frame, "end": end,
                       "file": path, "moved": pos["moved"]})

    # V2 holds one clip at a time: a still stops where the next one starts; two on the same frame leave a marker.
    stills.sort(key=lambda s: (s["start"], s["end"]))
    kept: List[Dict[str, Any]] = []
    for s in stills:
        if kept and s["start"] < kept[-1]["end"]:
            if s["start"] == kept[-1]["start"]:
                markers.append({"cue": s["cue"], "name": "AI: add still here", "frame": s["start"],
                                "comment": s["cue"].get("text", "") + "  [another still is already here]"})
                line(s["cue"], "marker", s["start"], "Another still starts on the same frame, so this one became a marker.")
                continue
            kept[-1]["end"] = s["start"]
            kept[-1]["trimmed"] = True
        kept.append(s)
    for s in kept:
        note = []
        if s.get("trimmed"):
            note.append("shortened: the next still starts here")
        if s["end"] - s["start"] < int(round(float(s["cue"].get("duration_sec", STILL_DEFAULT_SEC)) * fps)):
            note.append("shorter than asked (A-roll or the end of the timeline follows)")
        if s.get("moved"):
            note.append("the word was cut, so it sits where the voice next speaks")
        line(s["cue"], "v2_still", s["start"], "; ".join(note))
    markers.sort(key=lambda m: m["frame"])
    report.sort(key=lambda r: r.get("timeline_frame", 10 ** 12))
    return kept, markers, report


def cue_summary(report: List[Dict[str, Any]]) -> str:
    """One line for the export reply."""
    if not report:
        return ""
    placed = sum(1 for r in report if r["placed"] == "v2_still")
    marks = sum(1 for r in report if r["placed"] == "marker")
    skipped = sum(1 for r in report if r["placed"] == "skipped")
    bits = []
    if placed:
        bits.append(f"{placed} still{'s' if placed != 1 else ''} on V2")
    if marks:
        bits.append(f"{marks} marker{'s' if marks != 1 else ''}")
    if skipped:
        bits.append(f"{skipped} skipped")
    missing = [r for r in report if r["placed"] == "marker" and r["kind"] == KIND_STILL]
    tail = f" {len(missing)} still(s) became markers because the photo is not linked: tell the editor." if missing else ""
    return "Timeline cues: " + ", ".join(bits) + "." + tail
