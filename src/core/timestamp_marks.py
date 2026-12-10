"""The editor's own say over which timestamps are real.

Two marks live on a card (`ScriptItem`), both off unless the editor sets them, so older projects load unchanged:

  excluded  "Don't use as A-roll". The card stays on screen but is left out of exports, counts and the AI copilot.
  manual    The editor turned a piece of script text into a card. It survives re-reads of the script for as long
            as its line still says that time.

A card made by hand takes the next free number, so no existing card is ever renumbered.
"""
import re
import uuid
from dataclasses import replace
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .models import DocumentState, ScriptItem

# Looser than the parser on purpose: the editor is pointing at it, so "1.23 - 1.30" counts too
_TIME = r"\d{1,2}(?:[:.;]\d{2}){1,3}"
_RANGE = re.compile(rf"({_TIME})\)?\s*(?:[-–—]|to|until)\s*\(?({_TIME})", re.IGNORECASE)


def raw_key(raw: str) -> str:
    """A timestamp as comparable text: '(0:45) – 0:46' and '0:45 - 0:46' are the same one."""
    text = re.sub(r"[\s()]+", "", raw or "").lower()
    return re.sub(r"[–—]|to|until", "-", text)


def parse_range(text: str) -> Optional[Tuple[str, str]]:
    """The first In-Out pair in `text`, as written. None when there is no pair or Out is not after In."""
    m = _RANGE.search(text or "")
    if not m:
        return None
    first, second = m.group(1), m.group(2)
    return (first, second) if _seconds(second, 30) > _seconds(first, 30) else None


def _seconds(raw: str, frame_base: int) -> float:
    from .parser import _frames_fraction, process_time_raw
    clean = re.sub(r"[.;]", ":", raw)
    return float(process_time_raw(clean)[1]) + _frames_fraction(clean, frame_base)


def find_item(items: Iterable[ScriptItem], sync_id: int, raw: str) -> Optional[ScriptItem]:
    key = raw_key(raw)
    return next((i for i in items if i.sync_id == sync_id and raw_key(i.raw_timestamp) == key), None)


def line_says(line_text: str, raw: str) -> bool:
    """Whether a script line still contains both ends of a card's timestamp."""
    return all(part.strip() in (line_text or "") for part in (raw or "").split(" - ")) and bool(raw)


def insert_in_script_order(items: List[ScriptItem], item: ScriptItem, block_ids: List[int]) -> None:
    position = {bid: n for n, bid in enumerate(block_ids)}
    here = position.get(item.sync_id, len(position))
    at = 0
    for n, other in enumerate(items):
        if position.get(other.sync_id, -1) <= here:
            at = n + 1
    items.insert(at, item)


def add_manual_item(doc: DocumentState, block_id: int, selection: str,
                    frame_base: Optional[int] = None) -> Optional[ScriptItem]:
    """Makes a card from `selection` on script line `block_id`. None when it holds no In-Out pair or the card
    already exists."""
    from .parser import fallback_frame_base, find_nearby_link, normalize_link, process_time_raw
    from .script_sync import _lines_from_blocks
    from .timecode_engine import apply_times_to_item

    found = parse_range(selection)
    if not found:
        return None
    raw = f"{found[0]} - {found[1]}"
    if find_item(doc.items, block_id, raw):
        return None
    lines = _lines_from_blocks(doc.blocks or [])
    pivot = next((n for n, line in enumerate(lines) if line["origIndex"] == block_id), None)
    if pivot is None:
        return None

    fb = frame_base or fallback_frame_base()
    link = find_nearby_link(lines, pivot)
    link = normalize_link(link) if link else None
    in_text = process_time_raw(re.sub(r"[.;]", ":", found[0]))[0]
    out_text = process_time_raw(re.sub(r"[.;]", ":", found[1]))[0]
    item = ScriptItem(
        id=str(uuid.uuid4()),
        row_index=max((i.row_index for i in doc.items), default=0) + 1,
        raw_timestamp=raw, start_timecode=in_text, start_seconds=0.0,
        end_timecode=out_text, end_seconds=0.0, duration_seconds=0.0, duration_display="--",
        text=lines[pivot]["text"], meta="Clip", sync_id=block_id,
        links=[link] if link else [], manual=True,
    )
    apply_times_to_item(item, _seconds(found[0], fb), _seconds(found[1], fb), fb)
    insert_in_script_order(doc.items, item, [line["origIndex"] for line in lines])
    if link and link not in doc.links:
        doc.links.append(link)
    return item


def carry_manual_items(new_items: List[ScriptItem], previous: Iterable[ScriptItem],
                       lines: List[Dict[str, Any]]) -> None:
    """After a re-read of the script, puts hand-made cards back (in place in `new_items`). A card whose line no
    longer says its time is left out, like any card whose line was deleted."""
    block_ids = [line["origIndex"] for line in lines]
    next_row = len(new_items) + 1
    for prev in sorted((p for p in previous if p.manual), key=lambda p: p.row_index):
        if any(n.id == prev.id for n in new_items) or find_item(new_items, prev.sync_id, prev.raw_timestamp):
            continue
        line = next((x for x in lines if x["origIndex"] == prev.sync_id and line_says(x["text"], prev.raw_timestamp)), None)
        if line is None:      # paragraphs moved: follow the line by its wording
            line = next((x for x in lines if x["text"] == prev.text and line_says(x["text"], prev.raw_timestamp)), None)
        if line is None:
            continue
        item = replace(prev, sync_id=line["origIndex"], text=line["text"], row_index=next_row,
                       links=list(prev.links), images=list(prev.images))
        next_row += 1
        insert_in_script_order(new_items, item, block_ids)


def restore_marks(doc: DocumentState, saved: Iterable[Dict[str, Any]]) -> None:
    """Re-applies marks from a project file to cards freshly read from the .docx. Safe to run twice, and a no-op
    for projects saved before these marks existed."""
    fields = set(ScriptItem.__dataclass_fields__)
    block_ids = [b.get("id") for b in (doc.blocks or []) if isinstance(b.get("id"), int)]
    for raw_item in saved or []:
        if not isinstance(raw_item, dict) or not (raw_item.get("excluded") or raw_item.get("manual")):
            continue
        sync_id, raw = raw_item.get("sync_id", 0), raw_item.get("raw_timestamp", "")
        current = find_item(doc.items, sync_id, raw)
        if current is not None:
            current.excluded = bool(raw_item.get("excluded"))
        elif raw_item.get("manual"):
            try:
                item = ScriptItem(**{k: v for k, v in raw_item.items() if k in fields})
            except TypeError:
                continue
            item.row_index = max((i.row_index for i in doc.items), default=0) + 1
            insert_in_script_order(doc.items, item, block_ids)
