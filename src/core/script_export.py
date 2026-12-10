"""Exports the script (with the editor's refined timestamps) as .txt, .md or .docx.

This is a fresh document built from the project's script lines, not a copy of the original .docx.
Every line already carries the editor's times (card edits are written into the script, see script_sync.py). On top
of that, each card's time is re-applied to a throw-away copy of the lines before writing, so a write-back that
silently missed can't leak an old time into the export. The project itself is never touched.

No checked/pending status, no cards, no footage: only the script as it reads now.
"""
import copy
import re
from typing import Any, Callable, Dict, List, Optional

from .models import DocumentState
from .script_sync import write_times_into_blocks

FORMATS = ("txt", "md", "docx")


def synced_blocks(doc: DocumentState, linked_footage: Optional[Dict[str, str]] = None,
                  resolver: Optional[Callable[..., Any]] = None) -> List[Dict[str, Any]]:
    """A copy of the script lines in which every card's timestamp says what the card says."""
    blocks = copy.deepcopy(doc.blocks or [])
    if resolver is None:
        from . import item_times
        resolver = item_times.resolve_item
    for item in doc.active_items():
        work = copy.copy(item)                      # write_times_into_blocks edits raw_timestamp: keep the real card as is
        try:
            r = resolver(work, linked_footage or {})
            if getattr(r, "conformed", False):
                write_times_into_blocks(blocks, work, shown_in=r.shown_in, shown_out=r.shown_out or None)
            else:
                write_times_into_blocks(blocks, work)
        except Exception:
            continue                                # the line keeps whatever it already says
    return blocks


def _spans(block: Dict[str, Any]) -> List[Dict[str, Any]]:
    spans = block.get("spans") or []
    if not spans:
        return [{"text": block.get("text", ""), "bold": False, "italic": False, "link": None}]
    # `text` can be shorter than the spans (a trailing non-breaking space Word adds): keep the spans, drop that tail.
    text = block.get("text") or ""
    joined = "".join(s.get("text", "") for s in spans)
    if joined != text and joined.startswith(text) and text:
        out, left = [], len(text)
        for s in spans:
            seg = s.get("text", "")[:left]
            left -= len(seg)
            if seg:
                out.append({**s, "text": seg})
            if left <= 0:
                break
        return out
    return spans


def _plain(block: Dict[str, Any]) -> str:
    return "".join(s.get("text", "") for s in _spans(block)).replace(" ", " ").rstrip()


def _md_escape(s: str) -> str:
    return re.sub(r"([\\`*_\[\]])", r"\\\1", s)


def _md_line(block: Dict[str, Any]) -> str:
    parts = []
    for s in _spans(block):
        t = s.get("text", "").replace(" ", " ")
        if not t:
            continue
        if not t.strip():
            parts.append(t)
            continue
        lead, core, trail = t[:len(t) - len(t.lstrip())], t.strip(), t[len(t.rstrip()):]
        core = _md_escape(core)
        if s.get("link"):
            core = f"[{core}]({s['link']})"
        if s.get("bold") and s.get("italic"):
            core = f"***{core}***"
        elif s.get("bold"):
            core = f"**{core}**"
        elif s.get("italic"):
            core = f"*{core}*"
        parts.append(lead + core + trail)
    return "".join(parts).rstrip()


def to_text(blocks: List[Dict[str, Any]]) -> str:
    return "\n".join(_plain(b) for b in blocks).rstrip() + "\n"


def to_markdown(blocks: List[Dict[str, Any]]) -> str:
    out = []
    for b in blocks:
        line = _md_line(b)
        if b.get("isHeader") and line.strip():
            level = min(max(int(b.get("headerLevel") or 1), 1), 6)
            line = "#" * level + " " + _plain(b)
        out.append(line)
        out.append("")                              # blank line between paragraphs, so markdown keeps them apart
    return "\n".join(out).rstrip() + "\n"


def write_docx(blocks: List[Dict[str, Any]], path: str, title: str = "") -> None:
    from docx import Document
    d = Document()
    for b in blocks:
        text = _plain(b)
        if b.get("isHeader") and text.strip():
            d.add_heading(text, level=min(max(int(b.get("headerLevel") or 1), 1), 9))
            continue
        p = d.add_paragraph()
        for s in _spans(b):
            t = s.get("text", "").replace(" ", " ")
            if not t:
                continue
            run = p.add_run(t)
            run.bold = bool(s.get("bold")) or None
            run.italic = bool(s.get("italic")) or None
    if title:
        d.core_properties.title = title
    d.save(path)


def export_script(doc: DocumentState, path: str, linked_footage: Optional[Dict[str, str]] = None,
                  fmt: Optional[str] = None, resolver: Optional[Callable[..., Any]] = None) -> str:
    """Writes the script to `path`. The format comes from `fmt` or the file extension. Returns the format used."""
    fmt = (fmt or path.rsplit(".", 1)[-1]).lower().lstrip(".")
    if fmt not in FORMATS:
        raise ValueError(f"Can't export a script as .{fmt} (use .txt, .md or .docx)")
    blocks = synced_blocks(doc, linked_footage, resolver)
    if fmt == "docx":
        write_docx(blocks, path, title=doc.name or "")
    else:
        body = to_text(blocks) if fmt == "txt" else to_markdown(blocks)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
    return fmt
