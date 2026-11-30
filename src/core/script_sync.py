"""Keeps the script text and the A-roll cards in step (the project file is the truth, the .docx is never written).

Two directions, one rule: whichever you changed last wins, and the other side follows.

  script -> cards   Saving the script editor re-reads every timestamp line (`plan_script_sync`). A card whose
                    timestamp text did not change keeps everything it has (hand edits, trims, checks, VO locks). A card
                    whose timestamp text changed takes the script's new time. Lines deleted in the script remove their
                    card; new timestamp lines add one.
  cards -> script   Editing a card's time (card dialog or the A-roll refiner) rewrites that timestamp in the script
                    line (`write_times_into_blocks`), keeping the writer's style (MM:SS stays MM:SS).

Frames inside a script timestamp (HH:MM:SS:FF) are read and written at the project's frame rate setting.
"""
import copy
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .database import db
from .models import DocumentState, EditorNote, ScriptItem
from .parser import (
    GLOBAL_TIME_REGEX, _frames_fraction, build_raw_html, extract_script_items, fallback_frame_base,
    generate_link_colors, process_time_raw,
)
from .timecode_engine import apply_times_to_item


# ---------------------------------------------------------------------------------------------------------
# cards -> script
# ---------------------------------------------------------------------------------------------------------
def format_raw_like(seconds: float, reference: str, frame_base: int) -> str:
    """Script seconds as a timestamp written in the same style as `reference` (the text the writer used)."""
    frame_base = max(1, int(frame_base))
    total_frames = int(round(max(0.0, float(seconds)) * frame_base))
    ff = total_frames % frame_base
    total_sec = total_frames // frame_base
    h, m, s = total_sec // 3600, (total_sec // 60) % 60, total_sec % 60
    ref_parts = (reference or "").strip().replace("(", "").replace(")", "").split(":")
    if ff:                                              # only a 4-part timestamp can say "and 12 frames"
        return f"{h:02d}:{m:02d}:{s:02d}:{ff:02d}"
    if len(ref_parts) == 4:
        return f"{h:02d}:{m:02d}:{s:02d}:00"
    first_pad = len(ref_parts[0]) >= 2 if ref_parts and ref_parts[0] else True
    if len(ref_parts) == 3 or h > 0 or total_sec // 60 > 99:
        hh = f"{h:02d}" if first_pad else f"{h}"
        return f"{hh}:{m:02d}:{s:02d}"
    mm_total = total_sec // 60
    mm = f"{mm_total:02d}" if first_pad else f"{mm_total}"
    return f"{mm}:{s:02d}"


def _raw_to_seconds(raw: str, frame_base: int) -> float:
    return float(process_time_raw(raw)[1]) + _frames_fraction(raw, frame_base)


def _splice_block(block: Dict[str, Any], start: int, end: int, new: str) -> Optional[Dict[str, Any]]:
    """A copy of `block` with text[start:end] replaced by `new` in both the text and the styled spans.
    None when the timestamp straddles two differently styled runs (rare: the caller leaves the script alone)."""
    text = block.get("text") or ""
    spans = copy.deepcopy(block.get("spans") or [])
    if spans:
        joined = "".join(s.get("text", "") for s in spans)
        # Word often ends a line with an extra span (a lone non-breaking space) that `text` leaves out; offsets
        # inside `text` are still valid for the spans then, so only a real mismatch gives up.
        if joined != text and not joined.startswith(text):
            return None
        pos = 0
        for sp in spans:
            seg = sp.get("text", "")
            if pos <= start and end <= pos + len(seg):
                a, b = start - pos, end - pos
                sp["text"] = seg[:a] + new + seg[b:]
                break
            pos += len(seg)
        else:
            return None
    out = copy.deepcopy(block)
    out["text"] = text[:start] + new + text[end:]
    if spans:
        out["spans"] = spans
    return out


def write_times_into_blocks(blocks: List[Dict[str, Any]], item: ScriptItem, frame_base: Optional[int] = None,
                            shown_in: Optional[str] = None, shown_out: Optional[str] = None) -> bool:
    """Rewrites `item`'s timestamp inside its script line (in place in `blocks`) so the script says what the card says.

    shown_in / shown_out are the card's own text (the Premiere timecode the editor is looking at when Auto-Conform
    is on). A side the editor changed is written exactly as the card shows it, so no conform is applied on top of
    the editor's choice; a side they didn't touch keeps the writer's text. Without them the script clock is used.

    Also updates item.raw_timestamp. Returns True when the script now matches the card, False when the timestamp
    couldn't be found (the script text was changed, or it sits across differently styled runs)."""
    fb = frame_base or fallback_frame_base()
    raw = (item.raw_timestamp or "").strip()
    if not raw:
        return False
    is_range = (" - " in raw) and not item.is_single
    start_ref, end_ref = (raw.split(" - ", 1) + [""])[:2] if is_range else (raw, "")

    anchor = next((i for i, b in enumerate(blocks) if b.get("id") == item.sync_id), None)
    if anchor is None:
        return False
    for off in (0, -1, 1, 2, 3, 4, -2, -3):
        k = anchor + off
        if not 0 <= k < len(blocks):
            continue
        block = blocks[k]
        text = block.get("text") or ""
        for m in GLOBAL_TIME_REGEX.finditer(text):
            g1, g2, g3 = m.groups()
            if is_range and (g1, g2) != (start_ref, end_ref):
                continue
            if not is_range and not (g3 == start_ref or (g1 == start_ref and not g2)):
                continue
            edits = []    # (span_start, span_end, new_text, new_ref)
            if is_range:
                new_start = start_ref if round(_raw_to_seconds(g1, fb) * fb) == round(item.start_seconds * fb) \
                    else (shown_in or format_raw_like(item.start_seconds, g1, fb))
                new_end = end_ref if round(_raw_to_seconds(g2, fb) * fb) == round(item.end_seconds * fb) \
                    else (shown_out or format_raw_like(item.end_seconds, g2, fb))
                edits = [(*m.span(2), new_end), (*m.span(1), new_start)]       # end first so offsets stay valid
                new_raw = f"{new_start} - {new_end}"
            else:
                new_start = start_ref if round(_raw_to_seconds(g3, fb) * fb) == round(item.start_seconds * fb) \
                    else (shown_in or format_raw_like(item.start_seconds, g3, fb))
                edits = [(*m.span(3), new_start)]
                new_raw = new_start
            work = block
            for a, b, new in edits:
                work = _splice_block(work, a, b, new)
                if work is None:
                    return False
            blocks[k] = work
            item.raw_timestamp = new_raw
            return True
    return False


# ---------------------------------------------------------------------------------------------------------
# script -> cards
# ---------------------------------------------------------------------------------------------------------
@dataclass
class SyncPlan:
    blocks: List[Dict[str, Any]]
    items: List[ScriptItem]
    notes: List[EditorNote]
    headings: List[Dict[str, Any]]
    links: List[str]
    link_colors: Dict[str, str]
    raw_html: str
    added: List[ScriptItem] = field(default_factory=list)
    removed: List[ScriptItem] = field(default_factory=list)
    retimed: List[ScriptItem] = field(default_factory=list)
    stale_diff_blocks: List[int] = field(default_factory=list)

    @property
    def changes_cards(self) -> bool:
        return bool(self.added or self.removed or self.retimed)

    def summary(self) -> str:
        bits = []
        if self.removed:
            bits.append(f"remove {len(self.removed)} card{'s' if len(self.removed) != 1 else ''}")
        if self.added:
            bits.append(f"add {len(self.added)}")
        if self.retimed:
            bits.append(f"change the time on {len(self.retimed)}")
        return ", ".join(bits)


def _assign_block_ids(blocks: List[Dict[str, Any]]) -> None:
    used = [b["id"] for b in blocks if isinstance(b.get("id"), int)]
    nxt = (max(used) + 1) if used else 0
    for b in blocks:
        if not isinstance(b.get("id"), int):
            b["id"] = nxt
            nxt += 1


def _lines_from_blocks(blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    lines = []
    for b in blocks:
        spans = b.get("spans") or []
        hidden = []
        for sp in spans:
            lk = sp.get("link")
            if lk and lk not in hidden:
                hidden.append(lk)
        lines.append({
            "text": (b.get("text") or "").strip(),
            "spans": spans,
            "hiddenLinks": hidden,
            "extractedImages": b.get("images") or [],
            "origIndex": b["id"],
            "isEditorLine": bool(b.get("isEditorLine")),
            "isHeader": bool(b.get("isHeader")),
            "headerLevel": b.get("headerLevel"),
        })
    return lines


def plan_script_sync(
    doc: DocumentState,
    edited_blocks: List[Dict[str, Any]],
    nominal_for: Optional[Callable[[ScriptItem], int]] = None,
    frame_base: Optional[int] = None,
) -> SyncPlan:
    """What saving `edited_blocks` would do to the cards. Changes nothing: show it, then `apply_script_sync`."""
    fb = frame_base or fallback_frame_base()
    blocks = copy.deepcopy(edited_blocks)
    _assign_block_ids(blocks)
    lines = _lines_from_blocks(blocks)

    new_items, new_notes, _warnings, links_set = extract_script_items(lines, doc, {}, fb)

    prev_by_id = {i.id: i for i in doc.items}
    final: List[ScriptItem] = []
    added: List[ScriptItem] = []
    retimed: List[ScriptItem] = []
    for row, new in enumerate(new_items, start=1):
        prev = prev_by_id.get(new.id)
        if prev is None:
            new.row_index = row
            added.append(new)
            final.append(new)
            continue
        it = copy.deepcopy(prev)
        it.row_index = row
        it.sync_id = new.sync_id
        it.text = new.text
        it.meta = new.meta or it.meta
        it.links = list(new.links)
        it.is_checked = bool(prev.is_checked or new.is_checked)
        if (prev.raw_timestamp or "") != (new.raw_timestamp or ""):
            # the script's timestamp was retyped: the script's new time replaces the card's
            it.raw_timestamp = new.raw_timestamp
            it.is_single = new.is_single
            it.end_timecode = new.end_timecode
            nominal = nominal_for(it) if nominal_for else fb
            apply_times_to_item(it, new.start_seconds, new.end_seconds if not new.is_single else new.start_seconds, nominal)
            retimed.append(it)
        final.append(it)

    kept_ids = {i.id for i in final}
    removed = [p for p in doc.items if p.id not in kept_ids]

    headings = [
        {"id": b["id"], "text": (b.get("text") or "").strip(), "level": b.get("headerLevel") or 1}
        for b in blocks if b.get("isHeader")
    ]
    links = list(links_set)
    generated = generate_link_colors(links)
    link_colors = {lk: (doc.link_colors.get(lk) or generated.get(lk)) for lk in links}
    raw_html = build_raw_html(blocks, link_colors)

    old_text = {b.get("id"): re.sub(r"\s+", " ", (b.get("text") or "").strip()) for b in (doc.blocks or [])}
    stale = [
        b["id"] for b in blocks
        if str(b["id"]) in (doc.vo_block_diffs or {})
        and old_text.get(b["id"]) != re.sub(r"\s+", " ", (b.get("text") or "").strip())
    ]
    stale += [bid for bid in old_text if isinstance(bid, int) and str(bid) in (doc.vo_block_diffs or {})
              and bid not in {b["id"] for b in blocks}]

    return SyncPlan(
        blocks=blocks, items=final, notes=new_notes, headings=headings, links=links, link_colors=link_colors,
        raw_html=raw_html, added=added, removed=removed, retimed=retimed, stale_diff_blocks=sorted(set(stale)),
    )


def apply_script_sync(doc: DocumentState, plan: SyncPlan) -> None:
    """Make `doc` match the plan: new blocks and cards, and forget the stored time edits of cards that no longer
    follow the card (removed ones, and ones whose time the script just replaced)."""
    for it in list(plan.removed) + list(plan.retimed):
        if doc.file_signature:
            db.delete_override(doc.file_signature, it.id)
    doc.blocks = plan.blocks
    doc.items = plan.items
    doc.notes = plan.notes
    doc.headings = plan.headings
    doc.links = plan.links
    doc.link_colors = plan.link_colors
    doc.raw_html = plan.raw_html
    for bid in plan.stale_diff_blocks:
        doc.vo_block_diffs.pop(str(bid), None)
